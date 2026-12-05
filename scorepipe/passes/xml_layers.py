"""Rebuild fragmented measures into clean voices.

copisteria sometimes writes one chord as several consecutive blocks with backups, and sometimes
puts a short note at the same onset as a long chord. Both are fine as XML but MuseScore resolves
them by merging the blocks into one chord, which loses durations and ties.

For such a measure this pass rebuilds the staff as non-overlapping layers: notes that share an
onset and duration form one chord, each layer goes into the first voice that is free at that onset,
and gaps become rests. Durations, ties and notations are preserved.
"""

from __future__ import annotations

from fractions import Fraction
from xml.etree import ElementTree

from ..core.directions import direction_onsets, set_direction_offset
from ..core.document import Document
from ..core.measure_edit import (
    attributes_staff,
    insert_at_onset,
    insert_grace_at_onset,
    onset_of,
    preserved_extras,
)
from ..core.musescore_ticks import TICKS_PER_WHOLE, legal_ticks_parts
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class RebuildVoiceLayers:
    spec = PassSpec(
        name="rebuild_voice_layers",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("voice-layers",),
        description="rebuild a fragmented measure as non-overlapping voices, keeping durations and ties",
        measure="fragmented measures MuseScore would coerce",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part, _number, measure in doc.iter_part_measures():
            if _needs_rebuild(doc, measure):
                if _rebuild(doc, measure, part):
                    changed += 1
        return PassResult(changed=changed)


def _needs_rebuild(doc: Document, measure) -> bool:
    seen: set[tuple] = set()
    events = doc.events(measure)
    for event in events:
        if event.rest or event.chord:
            continue
        key = (event.staff, event.voice, round(event.onset, 4))
        if key in seen:
            return True
        seen.add(key)
    by_voice: dict[tuple, list] = {}
    for event in events:
        # Rests occupy voice time too. A backup that rewinds into a rest creates
        # the same MuseScore-hostile overlap as two overlapping notes.
        if event.chord:
            continue
        by_voice.setdefault((event.staff, event.voice), []).append(event)
    for voice_events in by_voice.values():
        voice_events.sort(key=lambda event: event.onset)
        end = -1.0
        for event in voice_events:
            if event.onset < end - 1e-6:
                return True
            end = max(end, event.end)
    return False


def _rebuild(doc: Document, measure, part=None) -> bool:
    divisions = doc.effective_divisions(measure, part)
    events = doc.events(measure, divisions)
    if not events or not any(not event.rest for event in events):
        return False
    limit = _measure_limit(doc, measure, part, events)
    onsets = direction_onsets(measure)
    graces = _grace_notes(measure)
    preserved = preserved_extras(measure, divisions)
    preserved_ids = {id(element) for _onset, _staff, element in preserved}
    leading: list[ElementTree.Element] = []
    trailing: list[ElementTree.Element] = []
    deferred: list[tuple[float, ElementTree.Element]] = []
    positions = onset_of(measure, divisions)
    for child in list(measure):
        if id(child) in preserved_ids:
            # A ``location="middle"`` barline is re-attached at its own beat below; classifying it
            # as a trailing (right) barline would emit the same element twice.
            continue
        if child.tag == "barline" and child.get("location", "right") != "left":
            # ``<barline location="right">`` must be the last element of music-data (XSD); putting
            # it first makes MuseScore reject the measure or drop the barline.
            trailing.append(child)
        elif child.tag in ("attributes", "print", "direction", "sound", "barline"):
            if child.tag == "direction":
                set_direction_offset(child, onsets.get(id(child), 0))
            elif child.tag == "attributes" and positions.get(id(child), 0.0) > 1e-6:
                # A clef or key change inside the bar applies from its own beat on; keeping it in
                # the header would apply it to the notes before that beat as well.
                deferred.append((positions[id(child)], child))
                continue
            leading.append(child)
    by_staff: dict[str, list] = {}
    for event in events:
        # A rest is music too: dropping it turned a printed quarter rest into an invisible
        # ``<forward>`` and took its ``<notations>`` (a fermata, a tie) with it.  ``_staff_blocks``
        # gives rests their own slot so they never become chord members.
        by_staff.setdefault(event.staff, []).append(event)

    contents: list[list[ElementTree.Element]] = []
    by_staff_blocks: dict[str, list[list[ElementTree.Element]]] = {}
    block_of: dict[int, list[ElementTree.Element]] = {}
    for staff in sorted(by_staff):
        staff_blocks = _staff_blocks(by_staff[staff], staff, limit, divisions, block_of)
        by_staff_blocks[staff] = staff_blocks
        contents.extend(staff_blocks)
    _attach_graces(graces, by_staff, block_of, divisions)

    for onset, attributes in sorted(deferred, key=lambda item: item[0]):
        target_staff = attributes_staff(attributes)
        staff_blocks = by_staff_blocks.get(target_staff) if target_staff else None
        target = staff_blocks[0] if staff_blocks else (contents[0] if contents else None)
        if target is not None:
            insert_at_onset(target, attributes, onset, divisions)
        else:
            leading.append(attributes)

    # Chord symbols, figured bass and a mid-bar repeat barline are not part of the cursor stream,
    # so the rebuild has to put them back itself; a whitelist that forgets them ships a bar without
    # its printed content.  Insert before ``children`` is assembled: it holds the same block lists.
    for onset, extra_staff, element in preserved:
        staff_blocks = by_staff_blocks.get(extra_staff) if extra_staff else None
        host = staff_blocks[0] if staff_blocks else (contents[0] if contents else None)
        if host is not None:
            insert_at_onset(host, element, onset, divisions)

    for event in events:
        element = event.element
        if element in list(measure):
            measure.remove(element)
    for child in list(measure):
        if child.tag in ("backup", "forward"):
            measure.remove(child)
    children = list(leading)
    previous: list[ElementTree.Element] | None = None
    for block in contents:
        if previous is not None:
            # The backup must rewind exactly what the previous voice advanced: a layer can end
            # past the metre (an overfull voice), so a hard-coded full-bar backup would start the
            # next voice before the barline (negative cursor) and move its notes.
            ticks = _block_ticks(previous)
            if ticks > 0:
                backup = ElementTree.Element("backup")
                ElementTree.SubElement(backup, "duration").text = str(ticks)
                children.append(backup)
        children.extend(block)
        previous = block
    children.extend(trailing)
    measure[:] = children
    return True


def _measure_limit(doc: Document, measure, part, events) -> float:
    """The length a rebuilt voice is aligned to: the metre, or the real length of a pickup bar."""
    meter = doc.effective_time_signature(measure, part)
    bar = meter[0] * 4.0 / meter[1]
    if measure.get("implicit") != "yes":
        return bar
    # An anacrusis is short by design; padding its voices to the printed metre would stretch the
    # pickup into a full measure.
    return min(bar, max(event.end for event in events))


def _staff_blocks(
    staff_events: list,
    staff: str,
    limit: float,
    divisions: float,
    block_of: dict[int, list[ElementTree.Element]],
) -> list[list[ElementTree.Element]]:
    """Build the non-overlapping voice layers of one staff and remember where each note landed.

    Rests are placed first at their own onset and never share a layer with a chord: a rest is not a
    chord member, and a note standing at the same onset belongs to a different voice.
    """
    layers: dict[tuple, list] = {}
    for event in staff_events:
        layers.setdefault((round(event.onset, 4), round(event.duration, 4)), []).append(event)
    voices: list[dict] = []
    for (onset, duration), group in sorted(layers.items()):
        for chunk in (
            [event for event in group if event.rest],
            [event for event in group if not event.rest],
        ):
            if not chunk:
                continue
            slot = next(
                (voice for voice in voices if voice["end"] <= onset + 1e-6),
                None,
            )
            if slot is None:
                slot = {"end": 0.0, "elements": []}
                voices.append(slot)
            elements = slot["elements"]
            if onset > slot["end"] + 1e-6:
                forward = ElementTree.Element("forward")
                ElementTree.SubElement(forward, "duration").text = str(
                    int(round((onset - slot["end"]) * divisions))
                )
                elements.append(forward)
            for position, event in enumerate(chunk):
                element = event.element
                chord = element.find("chord")
                if event.rest:
                    if chord is not None:
                        element.remove(chord)
                elif position == 0 and chord is not None:
                    element.remove(chord)
                elif position > 0 and chord is None:
                    element.insert(0, ElementTree.Element("chord"))
                elements.append(element)
                block_of[id(element)] = elements
            slot["end"] = onset + duration
    for number, voice in enumerate(voices, start=1):
        for element in voice["elements"]:
            if element.tag != "note":
                continue
            voice_element = element.find("voice")
            if voice_element is None:
                voice_element = ElementTree.SubElement(element, "voice")
            voice_element.text = str(number)
    for index, voice in enumerate(voices):
        if voice["end"] < limit - 1e-6:
            # The rest belongs to this staff/voice block; MusicXML would inherit both from
            # the preceding note, but scorepipe's own readers default a missing <staff> to
            # "1", so an explicit staff/voice keeps the file self-describing (one scan,
            # m82: the unattributed rest was read as staff 1 and later trimmed into a
            # stray <forward>, giving MuseScore a 3.25-beat bar).
            voice["elements"].extend(
                _padding_rests(limit - voice["end"], divisions, staff, str(index + 1))
            )
    return [voice["elements"] for voice in voices]


def _padding_rests(
    gap: float, divisions: float, staff: str, voice: str
) -> list[ElementTree.Element]:
    """Split a gap into exact legal rest values rather than one unrepresentable rest.

    A 2.5-beat padding rest written as ``<duration>10</duration>`` with no ``<type>`` cannot be
    read back exactly (MuseScore follows a note value, and ``tuplet-structure`` flags it as an
    unrepresentable rest), so the gap becomes e.g. a half rest plus an eighth rest.
    """
    whole = Fraction(gap).limit_denominator(256) / 4
    ticks = whole * TICKS_PER_WHOLE
    parts = legal_ticks_parts(int(ticks)) if ticks.denominator == 1 else []
    if not parts or sum(part[2] for part in parts) != ticks:
        return [_rest(gap, divisions, staff, voice)]
    return [
        _rest(
            float(Fraction(part_ticks, TICKS_PER_WHOLE) * 4),
            divisions,
            staff,
            voice,
            note_type=name,
            dots=dots,
        )
        for name, dots, part_ticks in parts
    ]


def _rest(
    duration: float,
    divisions: float,
    staff: str,
    voice: str,
    *,
    note_type: str | None = None,
    dots: int = 0,
) -> ElementTree.Element:
    element = ElementTree.Element("note")
    ElementTree.SubElement(element, "rest")
    ElementTree.SubElement(element, "duration").text = str(int(round(duration * divisions)))
    ElementTree.SubElement(element, "voice").text = voice
    if note_type is not None:
        ElementTree.SubElement(element, "type").text = note_type
        for _ in range(dots):
            ElementTree.SubElement(element, "dot")
    ElementTree.SubElement(element, "staff").text = staff
    return element


def _block_ticks(block: list[ElementTree.Element]) -> int:
    total = 0
    for element in block:
        if element.tag == "backup":
            text = (element.findtext("duration") or "").strip()
            if text.isdigit():
                total -= int(text)
            continue
        text = (element.findtext("duration") or "").strip()
        if not text.isdigit():
            continue
        if element.tag == "note" and element.find("chord") is not None:
            continue
        if element.tag in ("note", "forward"):
            total += int(text)
    return total


def _grace_notes(measure) -> list[tuple[ElementTree.Element, str, str, int]]:
    """Grace notes carry no ``<duration>``: they never advance the cursor and are not events."""
    out: list[tuple[ElementTree.Element, str, str, int]] = []
    cursor = 0
    for child in measure:
        text = (child.findtext("duration") or "").strip()
        if child.tag in ("backup", "forward"):
            if text.isdigit():
                cursor += -int(text) if child.tag == "backup" else int(text)
            continue
        if child.tag != "note":
            continue
        if not text:
            if child.find("grace") is not None:
                out.append(
                    (
                        child,
                        child.findtext("staff") or "1",
                        child.findtext("voice") or "1",
                        cursor,
                    )
                )
            continue
        if child.find("chord") is None and text.isdigit():
            cursor += int(text)
    return out


def _attach_graces(graces, by_staff, block_of, divisions: float) -> None:
    """Put every grace note back in front of the host note that starts at its onset."""
    grouped: dict[int, tuple[list, list]] = {}
    for element, staff, voice, ticks in graces:
        onset = ticks / divisions
        host = _grace_host(by_staff.get(staff, []), voice, onset)
        block = block_of.get(id(host.element)) if host is not None else None
        if block is None:
            staff_events = by_staff.get(staff) or []
            block = block_of.get(id(staff_events[0].element)) if staff_events else None
            onset = 0.0
        if block is None:
            continue
        entry = grouped.setdefault(id(block), (block, []))
        entry[1].append((element, onset))
    for block, items in grouped.values():
        _insert_graces(block, items, divisions)


def _grace_host(events, voice: str, onset: float):
    same_onset = [event for event in events if abs(event.onset - onset) < 1e-6]
    if same_onset:
        return next(
            (event for event in same_onset if event.voice == voice), same_onset[0]
        )
    later = [event for event in events if event.onset > onset + 1e-6]
    return min(later, key=lambda event: event.onset) if later else None


def _insert_graces(block, items, divisions: float) -> None:
    for element, onset in items:
        insert_grace_at_onset(block, element, onset, divisions)


REBUILD_VOICE_LAYERS = RebuildVoiceLayers()
