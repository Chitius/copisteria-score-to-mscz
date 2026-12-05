"""Read-only views of a finished score: directions, element streams, spanners, tuplets.

The page tools answer "what does the scan look like"; these answer "what does the file say".  A
review needs both, because neither is enough on its own: a direction's printed offset is what the
importer may drop, an element's cursor position is what the importer keeps, and a spanner's length
is stored as a measure count plus a fraction rather than as a tick.

Every function reads a parsed document and returns plain dictionaries, so a caller can print a
table or hand the same rows to JSON.
"""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree
import zipfile

from .core.directions import direction_onsets
from .core.document import Document
from .core.mscx import MsxcDocument
from .core.mscx_invariants import iter_measures_with_meter
from .core.musescore_ticks import TICKS_PER_WHOLE, element_written, fraction_ticks
from .review_excerpt import page_measure_ranges

#: Elements that describe the measure rather than play in it: they carry no cursor position.
_STRUCTURAL_TAGS = frozenset({"attributes", "print", "sound", "barline"})

#: Display elements counted per score in :func:`count_elements`: the marks a delivery note lists.
_ELEMENT_TAGS = (
    "RehearsalMark",
    "Tempo",
    "StaffText",
    "SystemText",
    "Dynamic",
    "TextLine",
    "Fermata",
    "Tuplet",
    "Arpeggio",
    "Tremolo",
)
#: ``<Spanner type="...">`` values reported by type.  A spanner is written twice in an ``.mscx``
#: (a start carrying ``<next>`` and an end carrying ``<prev>``), so counting the raw tag doubles
#: every hairpin, tie and slur; only the starts are counted here.
_SPANNER_TYPES = (
    "HairPin",
    "Ottava",
    "Tie",
    "Slur",
    "GradualTempoChange",
    "Pedal",
    "TextLine",
    "Trill",
)


def count_elements(doc: MsxcDocument) -> dict:
    """How many of each printed element the delivered ``.mscx`` really contains.

    A hand-written delivery summary counts from memory, and its numbers drift -- especially
    for spanners, which an ``.mscx`` writes twice (a start and an end).  These counts come from
    the file the user opens and are counted per element, so they can be read instead of
    recalled.  Ties count ``Tie`` spanners, which include the ties MuseScore infers inside chords.
    """
    element_counts: dict[str, int] = {tag: 0 for tag in _ELEMENT_TAGS}
    spanner_counts: dict[str, int] = {kind: 0 for kind in _SPANNER_TYPES}
    notes = 0
    rests = 0
    measures = 0
    for element in doc.root.iter():
        tag = element.tag
        # A spanner's start carries a same-named inner element (``<Spanner type="HairPin"><HairPin>``):
        # counting that inner tag as well would double every spanner again.
        if tag in _SPANNER_TYPES:
            continue
        if tag in element_counts:
            element_counts[tag] += 1
        elif tag == "Spanner":
            if element.find("next") is not None:
                kind = element.get("type")
                if kind in spanner_counts:
                    spanner_counts[kind] += 1
        elif tag == "Measure":
            measures += 1
        elif tag == "Note":
            notes += 1
        elif tag == "Rest":
            rests += 1
    # ``TextLine`` is both a stand-alone element name and a spanner type; keep the spanner count,
    # which is the number of printed cresc./rit. lines.
    element_counts.pop("TextLine", None)
    counts = {**element_counts, **spanner_counts}
    counts["notes"] = notes
    counts["rests"] = rests
    # Every staff writes its own ``<Measure>``, so this is measures x staves, not a per-staff count.
    counts["measure_nodes"] = measures
    return counts


def count_mscz_elements(path) -> dict | None:
    """:func:`count_elements` for a ``.mscz`` file; ``None`` when it cannot be read."""
    from .core.mscz import MsczArchive

    try:
        return count_elements(MsczArchive.open(path).document)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, ElementTree.ParseError):
        return None


#: How much of an element's flattened XML :func:`find_mscx_elements` shows around a match.
_CONTEXT_CHARS = 120


def mscx_root(path) -> ElementTree.Element:
    """The root element of the main ``.mscx`` inside a ``.mscz`` archive.

    The three wrong paths -- a file that is not a zip, an archive without a score, and an
    ``.mscx`` that does not parse -- are reported as ``ValueError`` naming the path, so a CLI can
    print one line instead of raising ``BadZipFile``/``KeyError`` at the user.
    """
    from .core.mscz import MsczArchive

    archive = Path(path)
    if not archive.is_file():
        raise ValueError(f"score archive not found: {archive}")
    try:
        return MsczArchive.open(archive).document.root
    except zipfile.BadZipFile as exc:
        raise ValueError(f"not a zip file (not a MuseScore .mscz): {archive}") from exc
    except ElementTree.ParseError as exc:
        raise ValueError(f"cannot parse the .mscx in {archive}: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"{archive}: {exc}") from exc


def find_mscx_elements(path, needle: str, limit: int = 5) -> list[dict]:
    """Up to ``limit`` elements of a ``.mscz``'s ``.mscx`` that ``needle`` identifies.

    An element matches when the needle is a case-insensitive substring of its tag or of the text
    it holds directly (``Allegro`` finds the ``<Tempo>`` whose ``<text>`` says so), and a match
    stops the walk into that element: a patch anchor names the outermost element, not the
    ``<text>`` inside it.  ``context`` is the element's XML flattened to one line and cut to the
    120 characters around the match, so two ``<Tempo>`` elements can be told apart.  An empty
    needle or a limit below 1 is a ``ValueError``; the caller prints the message.
    """
    text = str(needle or "").strip()
    if not text:
        raise ValueError("find_mscx_elements needs a non-empty needle")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit!r}")
    wanted = text.lower()
    rows: list[dict] = []

    def visit(element) -> None:
        if len(rows) >= limit:
            return
        tag = element.tag if isinstance(element.tag, str) else ""
        held = " ".join([element.text or ""] + [child.text or "" for child in element])
        if wanted in tag.lower() or wanted in held.lower():
            rows.append({"tag": tag, "context": _match_context(element, wanted)})
            return
        for child in element:
            visit(child)
            if len(rows) >= limit:
                return

    visit(mscx_root(path))
    return rows


def _match_context(element, wanted: str) -> str:
    """The element's XML on one line, cut to 120 characters around the first match."""
    flattened = " ".join(ElementTree.tostring(element, encoding="unicode").split())
    index = flattened.lower().find(wanted)
    start = max(0, (index if index >= 0 else 0) - _CONTEXT_CHARS // 2)
    end = min(len(flattened), start + _CONTEXT_CHARS)
    return flattened[max(0, end - _CONTEXT_CHARS) : end]


def parse_measure_spec(spec: str | None) -> set[int] | None:
    """``"3"`` or ``"3-7"`` to a set of measure numbers; ``None`` for every measure."""
    if not spec:
        return None
    text = str(spec).strip()
    if "-" in text:
        left, right = text.split("-", 1)
        return set(range(int(left), int(right) + 1))
    return {int(text)}


def list_directions(
    doc: Document, measures: set[int] | None = None, kind: str | None = None
) -> list[dict]:
    """Every ``<direction>`` with the tick it plays at, its staff and its pairing number.

    ``onset`` is the cursor plus the direction's own ``<offset>``, in beats: that is where the
    mark belongs musically, which is not always where the element sits in the stream.
    """
    rows: list[dict] = []
    for part_id, part, number, measure in doc.iter_part_measures():
        if measures is not None and number not in measures:
            continue
        divisions = doc.effective_divisions(measure, part) or 1
        onsets = direction_onsets(measure)
        for direction in measure.findall("direction"):
            element = _first_direction_type(direction)
            if element is None or (kind is not None and element.tag != kind):
                continue
            rows.append(
                {
                    "part": part_id,
                    "measure": number,
                    "staff": direction.findtext("staff") or "1",
                    "voice": direction.findtext("voice"),
                    "placement": direction.get("placement"),
                    "kind": element.tag,
                    "type": element.get("type"),
                    "number": element.get("number"),
                    "size": element.get("size"),
                    "text": (element.text or "").strip() or None,
                    "offset": _int(direction.findtext("offset")),
                    "onset": onsets.get(id(direction), 0) / divisions,
                }
            )
    rows.sort(key=lambda row: (row["part"], row["measure"], row["onset"]))
    return rows


def measure_events(doc: Document, number: int) -> list[dict]:
    """One measure of the element stream, in document order, with the cursor each element sits at.

    The stream is what the importer reads: ``backup``/``forward`` move the cursor, chord members
    share a position with their head, and a direction plays at the cursor it is written at.  Two
    voices of the same staff therefore appear as two runs of ``at`` values.
    """
    for _part_id, part, current, measure in doc.iter_part_measures():
        if current != number:
            continue
        divisions = doc.effective_divisions(measure, part) or 1
        cursor = 0
        events: list[dict] = []
        for child in measure:
            if child.tag in ("backup", "forward"):
                beats = _duration(child) / divisions
                events.append({"kind": child.tag, "at": cursor / divisions, "beats": beats})
                cursor += -_duration(child) if child.tag == "backup" else _duration(child)
                continue
            if child.tag == "direction":
                element = _first_direction_type(child)
                events.append(
                    {
                        "kind": "direction",
                        "at": cursor / divisions,
                        "type": element.tag if element is not None else None,
                        "shift": element.get("type") if element is not None else None,
                        "number": element.get("number") if element is not None else None,
                        "staff": child.findtext("staff") or "1",
                        "offset": _int(child.findtext("offset")),
                    }
                )
                continue
            if child.tag != "note":
                if child.tag in _STRUCTURAL_TAGS:
                    continue
                events.append({"kind": child.tag, "at": cursor / divisions})
                continue
            duration = _duration(child)
            is_chord = child.find("chord") is not None
            at = cursor - duration if is_chord else cursor
            events.append(
                {
                    "kind": "rest" if child.find("rest") is not None else "note",
                    "at": at / divisions,
                    "beats": duration / divisions,
                    "pitch": _pitch(child),
                    "staff": child.findtext("staff") or "1",
                    "voice": child.findtext("voice") or "1",
                    "chord": is_chord,
                }
            )
            if not is_chord:
                cursor += duration
        return events
    raise ValueError(f"measure {number} is not in this score")


def list_spanners(doc: MsxcDocument, measures: set[int] | None = None) -> list[dict]:
    """Every spanner of an ``.mscx`` with the span it covers, in measures and beats.

    MuseScore stores a spanner end as ``<measures>`` plus a ``<fractions>`` remainder relative to
    where the spanner starts, so the two numbers only mean something together: a negative
    remainder pulls the end back inside the starting measure.
    """
    lengths = _measure_lengths(doc)
    offsets = _measure_offsets(lengths)
    rows: list[dict] = []
    for staff, index, measure, meter in iter_measures_with_meter(doc):
        if measures is not None and index not in measures:
            continue
        staff_id = _staff_id(staff)
        start_of_measure = offsets.get((staff_id, index), 0)
        for voice in doc.voices(measure):
            tick = 0
            for child in voice:
                if child.tag == "Spanner":
                    location = child.find("next/location")
                    if location is not None:
                        rows.append(
                            _spanner_row(
                                child,
                                location,
                                staff_id,
                                index,
                                tick,
                                start_of_measure,
                                lengths,
                                offsets,
                            )
                        )
                    continue
                if child.tag in ("Chord", "Rest"):
                    written = element_written(child, meter)
                    if written is not None:
                        tick += fraction_ticks(written)
    return rows


def tuplet_ratios(doc: MsxcDocument) -> dict:
    """How many tuplets of each ratio the score contains, and where they are."""
    ratios: Counter[str] = Counter()
    per_measure: dict[int, Counter[str]] = {}
    for _staff, index, measure in doc.iter_measures():
        for tuplet in measure.iter("Tuplet"):
            actual = tuplet.findtext("actualNotes") or "?"
            normal = tuplet.findtext("normalNotes") or "?"
            base = tuplet.findtext("baseNote") or "?"
            key = f"{actual}:{normal} ({base})"
            ratios[key] += 1
            per_measure.setdefault(index, Counter())[key] += 1
    return {
        "total": sum(ratios.values()),
        "ratios": dict(ratios.most_common()),
        "measures": {index: dict(counts) for index, counts in sorted(per_measure.items())},
    }


def _spanner_row(child, location, staff, index, tick, measure_start, lengths, offsets) -> dict:
    measures = _int(location.findtext("measures"))
    fractions = Fraction(location.findtext("fractions") or "0")
    delta = fraction_ticks(fractions)
    for step in range(measures):
        delta += lengths.get((staff, index + step), 0)
    end_measure, end_tick = _position(
        offsets, lengths, staff, measure_start + tick + delta
    )
    start_beat = tick / TICKS_PER_WHOLE * 4
    end_beat = end_tick / TICKS_PER_WHOLE * 4 if end_measure is not None else None
    backwards = (
        end_measure is not None
        and end_beat is not None
        and (end_measure, end_beat) < (index, start_beat)
    )
    return {
        "staff": staff,
        "kind": child.get("type"),
        "subtype": _spanner_subtype(child),
        "start_measure": index,
        "start": start_beat,
        "end_measure": end_measure,
        "end": end_beat,
        "measures": measures,
        "fractions": f"{fractions.numerator}/{fractions.denominator}",
        "backwards": backwards,
    }


def _spanner_subtype(child) -> str | None:
    for node in child:
        if node.tag in ("next", "prev"):
            continue
        for text in node.iter("subtype"):
            return (text.text or "").strip() or None
        return node.tag
    return None


def _measure_lengths(doc: MsxcDocument) -> dict[tuple[int, int], int]:
    lengths: dict[tuple[int, int], int] = {}
    for staff, index, measure, meter in iter_measures_with_meter(doc):
        declared = measure.get("len")
        length = Fraction(declared) if declared else meter
        lengths[(_staff_id(staff), index)] = fraction_ticks(length)
    return lengths


def _measure_offsets(lengths: dict[tuple[int, int], int]) -> dict[tuple[int, int], int]:
    offsets: dict[tuple[int, int], int] = {}
    running: dict[int, int] = {}
    for staff, index in sorted(lengths):
        offsets[(staff, index)] = running.get(staff, 0)
        running[staff] = running.get(staff, 0) + lengths[(staff, index)]
    return offsets


def _position(offsets, lengths, staff: int, absolute: int):
    for (member, index), start in sorted(offsets.items()):
        if member != staff:
            continue
        if start <= absolute < start + lengths.get((staff, index), 0):
            return index, absolute - start
    return None, 0


def _staff_id(staff) -> int:
    text = staff.get("id") or ""
    return int(text) if str(text).isdigit() else 0


def _first_direction_type(direction):
    node = direction.find("direction-type")
    if node is None:
        return None
    return next(iter(node), None)


def _pitch(note) -> str | None:
    if note.find("rest") is not None:
        return None
    step = note.findtext("pitch/step")
    octave = note.findtext("pitch/octave")
    if step is None or octave is None:
        return None
    alter = _int(note.findtext("pitch/alter"))
    accidental = {1: "#", 2: "##", -1: "b", -2: "bb"}.get(alter, "")
    return f"{step}{accidental}{octave}"


def _duration(element) -> int:
    text = element.findtext("duration")
    if text is None or not text.strip().isdigit():
        return 0
    return int(text)


def _int(text) -> int:
    if text is None:
        return 0
    try:
        return int(str(text).strip())
    except ValueError:
        return 0


_OCTAVE_SUBTYPE_NAMES = {
    ("down", "8"): "8va",
    ("up", "8"): "8vb",
    ("down", "15"): "15ma",
    ("up", "15"): "15mb",
}


def score_survey(
    doc: Document,
    *,
    pages_dir: str | Path | None = None,
    part_id: str | None = None,
) -> dict:
    """Return a compact whole-score overview: parts, meters, keys, clefs, directions, tuplets."""
    part_rows: list[dict] = []
    for pid, part_el in doc.iter_parts():
        part_name = ""
        score_part = doc.root.find(f"./part-list/score-part[@id='{pid}']")
        if score_part is not None:
            part_name = (score_part.findtext("part-name") or "").strip()
        part_rows.append(
            {
                "id": pid,
                "name": part_name,
                "measures": len(doc.part_measures(part_el)),
                "staves": doc.staff_count(part_el),
            }
        )

    part = doc.part_by_id(part_id)
    selected_part_id = part.get("id") or "P1"
    measures = doc.part_measures(part)
    staves = doc.staff_count(part)
    pages = page_measure_ranges(pages_dir) if pages_dir is not None else None

    time_signatures: list[dict] = []
    last_time: tuple[str, str, str | None] | None = None
    key_signatures: list[dict] = []
    last_key: tuple[int, str | None] | None = None
    clefs: list[dict] = []
    last_clefs: dict[str, tuple[str, str | None]] = {}

    direction_total = 0
    by_kind: Counter[str] = Counter()
    dynamics_count = 0
    words_list: list[dict] = []
    octave_shifts: list[dict] = []
    open_octaves: dict[tuple[str, str], dict] = {}

    measures_with_brackets: list[int] = []
    measures_with_tm: list[int] = []
    bracket_ratios: Counter[str] = Counter()
    modified_note_count = 0

    for number, measure in enumerate(measures, start=1):
        divisions = doc.effective_divisions(measure, part) or 1
        for attributes in measure.findall("attributes"):
            time_el = attributes.find("time")
            if time_el is not None:
                beats = (time_el.findtext("beats") or "").strip()
                beat_type = (time_el.findtext("beat-type") or "").strip()
                symbol = time_el.get("symbol")
                sig = (beats, beat_type, symbol)
                if beats and beat_type and sig != last_time:
                    time_signatures.append(
                        {
                            "measure": number,
                            "beats": beats,
                            "beat_type": beat_type,
                            "symbol": symbol,
                        }
                    )
                    last_time = sig
            key_el = attributes.find("key")
            if key_el is not None:
                fifths_text = (key_el.findtext("fifths") or "").strip()
                if fifths_text.lstrip("-").isdigit():
                    fifths = int(fifths_text)
                    mode = (key_el.findtext("mode") or "").strip() or None
                    ksig = (fifths, mode)
                    if ksig != last_key:
                        key_signatures.append({"measure": number, "fifths": fifths, "mode": mode})
                        last_key = ksig
            for clef_el in attributes.findall("clef"):
                c_staff = (clef_el.get("number") or "1").strip() or "1"
                sign = (clef_el.findtext("sign") or "").strip()
                line = (clef_el.findtext("line") or "").strip() or None
                csig = (sign, line)
                if sign and last_clefs.get(c_staff) != csig:
                    clefs.append({"measure": number, "staff": c_staff, "sign": sign, "line": line})
                    last_clefs[c_staff] = csig

        onsets = direction_onsets(measure)
        for direction in sorted(measure.findall("direction"), key=lambda d: onsets.get(id(d), 0)):
            direction_total += 1
            staff = direction.findtext("staff") or "1"
            onset = round(onsets.get(id(direction), 0) / divisions, 4)
            for dt in direction.findall("direction-type"):
                for child in dt:
                    by_kind[child.tag] += 1
                    if child.tag == "dynamics":
                        dynamics_count += len(list(child))
                    elif child.tag == "words":
                        txt = (child.text or "").strip()
                        if txt:
                            words_list.append(
                                {"measure": number, "staff": staff, "beat": onset, "text": txt}
                            )
                    elif child.tag == "octave-shift":
                        s_type = (child.get("type") or "").strip()
                        s_num = (child.get("number") or "1").strip() or "1"
                        s_size = str(child.get("size") or "8")
                        key = (staff, s_num)
                        if s_type == "stop":
                            opened = open_octaves.pop(key, None)
                            if opened is not None:
                                opened["end"] = {"measure": number, "beat": onset}
                                octave_shifts.append(opened)
                        elif s_type in ("up", "down"):
                            subtype = _OCTAVE_SUBTYPE_NAMES.get((s_type, s_size), f"{s_type}:{s_size}")
                            open_octaves[key] = {
                                "staff": staff,
                                "subtype": subtype,
                                "number": s_num,
                                "start": {"measure": number, "beat": onset},
                                "end": None,
                            }

        has_bracket = False
        has_tm = False
        for note_el in measure.findall("note"):
            tm = note_el.find("time-modification")
            if tm is not None:
                has_tm = True
                modified_note_count += 1
            for tup in note_el.findall("notations/tuplet"):
                if tup.get("type") == "start":
                    has_bracket = True
                    if tm is not None:
                        actual = (tm.findtext("actual-notes") or "?").strip()
                        normal = (tm.findtext("normal-notes") or "?").strip()
                        bracket_ratios[f"{actual}:{normal}"] += 1
        if has_bracket:
            measures_with_brackets.append(number)
        if has_tm:
            measures_with_tm.append(number)

    for unclosed in open_octaves.values():
        octave_shifts.append(unclosed)
    octave_shifts.sort(
        key=lambda row: (row["start"]["measure"], row["start"]["beat"], row["staff"], row["number"])
    )

    return {
        "parts": part_rows,
        "part": selected_part_id,
        "measure_count": len(measures),
        "staves": staves,
        "pages": pages,
        "time_signatures": time_signatures,
        "key_signatures": key_signatures,
        "clefs": clefs,
        "directions": {
            "total": direction_total,
            "by_kind": dict(sorted(by_kind.items())),
            "dynamics_count": dynamics_count,
            "octave_shifts": octave_shifts,
            "words": words_list,
        },
        "tuplets": {
            "measures_with_brackets": measures_with_brackets,
            "measures_with_time_modification": measures_with_tm,
            "bracket_ratios": dict(bracket_ratios.most_common()),
            "modified_note_count": modified_note_count,
        },
    }
