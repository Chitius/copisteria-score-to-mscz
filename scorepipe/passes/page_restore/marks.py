"""Page-level pedal, wedge, arpeggio, and articulation restoration passes."""

from __future__ import annotations

from xml.etree import ElementTree

from ...core.document import Document
from ...core.directions import direction_insertion_index, set_direction_offset
from ...core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from .common import (
    PageRestoreMixin,
    _merged_index,
    _merged_onset_index,
    _offsets,
    _page_events,
    _page_parts,
    _pitch_name,
    page_root,
)


_RELEASE_TYPES = frozenset({"stop"})


def _int_text(text: str | None) -> int:
    try:
        return int(text or 0)
    except (TypeError, ValueError):
        return 0


def _direction_entries(measure, xpath: str, divisions: float) -> list[dict]:
    """Every ``<direction>`` carrying ``xpath``, with its onset in whole notes.

    The onset is the **cursor position** at the direction plus its own ``<offset>``: MusicXML
    writes a direction where it sounds, so a ``<pedal>`` after three beats sits on beat 4 with no
    ``<offset>`` at all.  Reading the offset alone (as this comparison used to) made every such
    direction look like a downbeat mark, so a page-accurate direction was rewritten over and over
    while a genuinely misplaced one was accepted as correct.
    """
    cursor = 0
    entries: list[dict] = []
    for item in measure:
        if item.tag in ("backup", "forward"):
            # AGENTS.md "循环变量作用域": a direction cursor must cover note, backup *and* forward.
            value = _int_text(item.findtext("duration"))
            cursor += -value if item.tag == "backup" else value
            continue
        if item.tag == "note":
            if item.find("chord") is None:
                cursor += _int_text(item.findtext("duration"))
            continue
        if item.tag != "direction":
            continue
        target = item.find(xpath)
        if target is None:
            continue
        onset = cursor + _int_text(item.findtext("offset"))
        entries.append(
            {
                "type": target.get("type"),
                "staff": item.findtext("staff") or "1",
                "onset": onset / divisions if divisions else 0.0,
                "number": target.get("number") or "1",
                "placement": item.get("placement") or "below",
            }
        )
    return entries


def _restore_page_directions(doc: Document, model, direction_tag: str) -> PassResult:
    """Replace ``direction-type/<direction_tag>`` elements with the page-accurate ones."""
    offsets = _offsets(model)
    parts_by_id = dict(doc.iter_parts())
    measures_by_part = {part_id: doc.part_measures(part) for part_id, part in parts_by_id.items()}
    desired: list[dict] = []
    xpath = f"direction-type/{direction_tag}"
    for page_index, path in enumerate(model.pages):
        root = page_root(model, path)
        fallback_divisions = float(root.findtext(".//divisions") or 10080)
        for part_id, part in _page_parts(root):
            divisions = float(part.findtext(".//divisions") or fallback_divisions)
            for measure_index, measure in enumerate(part.findall("measure"), start=1):
                declared = measure.findtext("attributes/divisions")
                if declared:
                    try:
                        value = float(declared)
                    except ValueError:
                        value = 0.0
                    if value > 0:
                        divisions = value
                for entry in _direction_entries(measure, xpath, divisions):
                    desired.append(
                        {
                            "part_id": part_id,
                            "measure": offsets[page_index] + measure_index,
                            **entry,
                        }
                    )
    if direction_tag == "pedal":
        from ..xml_pedals import normalize_pedal_entries

        normalized_desired: list[dict] = []
        by_part: dict[str, list[dict]] = {}
        for entry in desired:
            by_part.setdefault(entry["part_id"], []).append(entry)
        for part_entries in by_part.values():
            part_entries.sort(
                key=lambda entry: (
                    entry["measure"],
                    round(entry["onset"], 4),
                    0 if entry["type"] in _RELEASE_TYPES else 1,
                )
            )
            normalized_desired.extend(normalize_pedal_entries(part_entries))
        desired = normalized_desired
    changed = 0
    by_measure: dict[tuple[str, int], list[dict]] = {}
    for entry in desired:
        by_measure.setdefault((entry["part_id"], entry["measure"]), []).append(entry)
    for (part_id, measure_number), entries in by_measure.items():
        measures = measures_by_part.get(part_id)
        if not measures or not 0 < measure_number <= len(measures):
            continue
        part = parts_by_id[part_id]
        measure = measures[measure_number - 1]
        divisions = doc.effective_divisions(measure, part)
        # Write the marks in playing order.  The page keeps them in engraving order (one voice at a
        # time), so two pedal changes inside one bar would otherwise reach the score as
        # ``start, stop, stop, start``: the verifier reads that stream as a stop with no active
        # pedal followed by an overlapping start.  At one onset a release is written before the
        # next press (``*Ped.`` is one printed column), which is what MuseScore's own pedal
        # changes look like.  The comparison is *ordered* on purpose: an already-correct set of
        # marks in the wrong document order is exactly the state this pass has to rewrite.
        ordered_entries = sorted(
            entries,
            key=lambda entry: (round(entry["onset"], 4), 0 if entry["type"] in _RELEASE_TYPES else 1),
        )
        wanted = [
            (entry["type"], entry["staff"], round(entry["onset"], 4), entry["number"])
            for entry in ordered_entries
        ]
        existing = [
            (entry["type"], entry["staff"], round(entry["onset"], 4), entry["number"])
            for entry in _direction_entries(measure, xpath, divisions)
        ]
        if wanted == existing:
            continue
        for direction in list(measure.findall("direction")):
            if direction.find(xpath) is not None:
                measure.remove(direction)
                changed += 1
        for entry in ordered_entries:
            direction = ElementTree.Element("direction", {"placement": entry["placement"]})
            direction_type = ElementTree.SubElement(direction, "direction-type")
            ElementTree.SubElement(
                direction_type, direction_tag, {"type": entry["type"], "number": entry["number"]}
            )
            ElementTree.SubElement(direction, "staff").text = entry["staff"]
            # Cursor 0 plus an <offset> is the only position that survives a measure whose first
            # beat is padded by a <forward> (a pickup bar): inserting in front of the first note
            # would put the mark *after* the padding and no round could ever settle.
            set_direction_offset(direction, int(round(entry["onset"] * divisions)))
            measure.insert(direction_insertion_index(measure), direction)
            changed += 1
    return PassResult(changed=changed)


class RestorePagePedals(PageRestoreMixin):
    spec = PassSpec(
        name="restore_page_pedals",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("page-pedals",),
        description="replace pedal directions with the page-accurate ones",
        measure="pedal directions that differ from the page",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        model = self._model(ctx)
        if model is None:
            return PassResult()
        return _restore_page_directions(doc, model, "pedal")


class RestorePageWedges(PageRestoreMixin):
    spec = PassSpec(
        name="restore_page_wedges",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("page-wedges",),
        description="replace wedge (crescendo/diminuendo) directions with the page-accurate ones",
        measure="wedge directions that differ from the page",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        model = self._model(ctx)
        if model is None:
            return PassResult()
        return _restore_page_directions(doc, model, "wedge")


class RestorePageArpeggios(PageRestoreMixin):
    spec = PassSpec(
        name="restore_page_arpeggios",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("page-arpeggios",),
        description="re-attach arpeggiate / non-arpeggiate marks written on the pages",
        measure="page arpeggio marks missing from the merged score",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        model = self._model(ctx)
        if model is None:
            return PassResult()
        offsets = _offsets(model)
        # An arpeggio belongs to a chord, not to one note. Page marks are collapsed per position,
        # then written once on the merged chord's base note; a single-note fragment that inherited
        # the mark (one scan, m1 F6 after voice protection) loses it.
        page_marks: dict[tuple, tuple[ElementTree.Element, set[str]]] = {}
        for page_index, path in enumerate(model.pages):
            root = page_root(model, path)
            for part_id, measure_index, staff, _voice, onset, _duration, pitch, element in _page_events(root):
                marks = element.findall("notations/arpeggiate") + element.findall(
                    "notations/non-arpeggiate"
                )
                if not marks:
                    continue
                key = (part_id, offsets[page_index] + measure_index, staff, round(onset, 4))
                entry = page_marks.get(key)
                if entry is None:
                    page_marks[key] = (marks[0], {pitch} if pitch else set())
                elif pitch:
                    entry[1].add(pitch)

        notes_at: dict[tuple, list] = {}
        for part_id, _part, number, measure in doc.iter_part_measures():
            for event in doc.events(measure):
                if event.rest:
                    continue
                notes_at.setdefault((part_id, number, event.staff, round(event.onset, 4)), []).append(event)

        # Unify cross-staff arpeggiate numbers at the same (part, measure, onset) so MuseScore
        # renders a single grand-staff arpeggio instead of disconnected per-staff strokes.
        onset_arpeggios: dict[tuple[str, int, float], list[tuple[tuple, ElementTree.Element]]] = {}
        for key, (mark, _marked_pitches) in page_marks.items():
            if mark.tag == "arpeggiate":
                part_id, measure_number, _staff, onset = key
                onset_arpeggios.setdefault((part_id, measure_number, onset), []).append((key, mark))
        shared_numbers: dict[tuple, str] = {}
        for (_part_id, _measure_number, _onset), items in onset_arpeggios.items():
            if len({key[2] for key, _mark in items}) <= 1:
                continue
            chosen = next(
                (mark.get("number") for _key, mark in items if mark.get("number")),
                "1",
            )
            for key, _mark in items:
                shared_numbers[key] = chosen

        restored = 0
        for key, (mark, marked_pitches) in page_marks.items():
            events = notes_at.get(key)
            if not events:
                continue
            groups: dict[str, list] = {}
            for event in events:
                groups.setdefault(event.voice, []).append(event)
            chord_groups = [group for group in groups.values() if len(group) >= 2]
            target = None
            if chord_groups:
                target = max(
                    chord_groups,
                    key=lambda group: (
                        len(group),
                        len({_pitch_name(event.element.find("pitch")) for event in group} & marked_pitches),
                    ),
                )
            desired_mark = mark
            shared_number = shared_numbers.get(key)
            if shared_number is not None and mark.get("number") != shared_number:
                desired_mark = ElementTree.fromstring(ElementTree.tostring(mark))
                desired_mark.set("number", shared_number)

            if target is None:
                affected = events
                desired: list[tuple] = []
            else:
                base = next((event for event in target if event.element.find("chord") is None), target[0])
                # single-note voices at this onset are split chord fragments, not independent chords
                affected = list(target) + [
                    event for event in events if event.voice not in groups or len(groups[event.voice]) < 2
                ]
                desired = [(id(base.element), desired_mark.tag, _mark_attributes(desired_mark))]

            current = [
                (id(event.element), child.tag, tuple(sorted(child.attrib.items())))
                for event in affected
                for notations in event.element.findall("notations")
                for child in notations
                if child.tag in ("arpeggiate", "non-arpeggiate")
            ]
            if sorted(current) == sorted(desired):
                continue
            for event in affected:
                _remove_arpeggio_marks(event.element)
            if target is not None:
                _add_notation(base.element, desired_mark)
            restored += 1
        return PassResult(changed=restored)


class RestorePageArticulations(PageRestoreMixin):
    spec = PassSpec(
        name="restore_page_articulations",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("page-articulations",),
        description="re-attach staccato/accent/tenuto and other page articulations",
        measure="page articulations missing from the merged score",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        model = self._model(ctx)
        if model is None:
            return PassResult()
        index = _merged_index(doc)
        onset_index = _merged_onset_index(doc)
        offsets = _offsets(model)
        restored = 0
        for page_index, path in enumerate(model.pages):
            root = page_root(model, path)
            for part_id, measure_index, staff, _voice, onset, _duration, pitch, element in _page_events(root):
                global_measure = offsets[page_index] + measure_index
                for mark in element.findall("notations/articulations/*"):
                    note = index.get((part_id, global_measure, staff, onset, pitch)) if pitch else None
                    if note is None:
                        note = onset_index.get((part_id, global_measure, staff, onset))
                    if note is None:
                        continue
                    if _add_articulation(note, mark):
                        restored += 1
        return PassResult(changed=restored)


def _mark_attributes(mark) -> tuple:
    return tuple(sorted(mark.attrib.items()))


def _remove_arpeggio_marks(note) -> None:
    notations = note.find("notations")
    if notations is None:
        return
    for child in list(notations):
        if child.tag in ("arpeggiate", "non-arpeggiate"):
            notations.remove(child)
    if len(notations) == 0:
        note.remove(notations)


def _add_notation(note, mark) -> bool:
    notations = note.find("notations")
    if notations is None:
        notations = ElementTree.SubElement(note, "notations")
    for existing in notations:
        if existing.tag == mark.tag and dict(existing.attrib) == dict(mark.attrib):
            return False
    notations.append(ElementTree.fromstring(ElementTree.tostring(mark)))
    return True


def _add_articulation(note, mark) -> bool:
    notations = note.find("notations")
    if notations is None:
        notations = ElementTree.SubElement(note, "notations")
    articulations = notations.find("articulations")
    if articulations is None:
        articulations = ElementTree.SubElement(notations, "articulations")
    for existing in articulations:
        if existing.tag == mark.tag and dict(existing.attrib) == dict(mark.attrib):
            return False
    articulations.append(ElementTree.fromstring(ElementTree.tostring(mark)))
    return True
