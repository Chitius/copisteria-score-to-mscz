"""Merge the voices of one staff into a single line, as the old skill's aggressive pass did.

OMR splits one printed line across voices whose durations drift. When the voices do not disagree on
notehead fill (a whole note is not the same line as a quarter-note run), the measure is rebuilt as
one line: notes sharing an onset become a chord, each chord lasts until the next onset, and gaps
become rests. Ties and slurs are restored afterwards by the page passes.
"""

from __future__ import annotations

from fractions import Fraction
from xml.etree import ElementTree

from ..core.directions import direction_onsets, set_direction_offset
from ..core.document import Document
from ..core.measure_edit import (
    attributes_staff,
    block_staffs,
    insert_at_onset,
    insert_grace_at_onset,
    onset_of,
    preserved_extras,
)
from ..core.musescore_ticks import TICKS_PER_WHOLE, duration_parts, legal_ticks_parts
from ..core.note_values import DURATION_TYPE_BEATS, dot_multiplier
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from ..core.pitch import pitch_parts

#: The written values ``_notated_duration`` trusts a note's ``<type>`` for; anything else is
#: unjudged, as before.
_NOTATED_BEATS = {
    name: DURATION_TYPE_BEATS[name]
    for name in ("whole", "half", "quarter", "eighth", "16th", "32nd", "64th")
}


class MergeStaffVoices:
    spec = PassSpec(
        name="merge_staff_voices",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("staff-line",),
        description="rebuild a multi-voice staff as one retimed line (skips fill conflicts)",
        measure="multi-voice staves whose durations drift",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        done = ctx.options.setdefault("merge_staff_done", set())
        for part_id, part, number, measure in doc.iter_part_measures():
            key = (part_id, number)
            if key in done:
                continue
            if _merge(doc, measure, allow_sustained=True, part=part):
                changed += 1
                done.add(key)
        return PassResult(changed=changed)


def _merge(doc: Document, measure, allow_sustained: bool = True, part=None) -> bool:
    divisions = doc.effective_divisions(measure, part)
    events = doc.events(measure, divisions)
    if not events:
        return False
    by_staff: dict[str, list] = {}
    for event in events:
        by_staff.setdefault(event.staff, []).append(event)
    targets = {
        staff: staff_events
        for staff, staff_events in by_staff.items()
        if len({event.voice for event in staff_events}) > 1
    }
    if not targets:
        return False

    meter = doc.effective_time_signature(measure, part)
    bar = meter[0] * 4.0 / meter[1]
    # An anacrusis is short by design: retime and pad its voices to the music that is there, not
    # to the printed metre (that would stretch the pickup into a full bar).
    limit = min(bar, max(event.end for event in events)) if measure.get("implicit") == "yes" else bar
    rebuilt = False
    for staff, staff_events in targets.items():
        if any(not event.rest and event.element.find("pitch") is None for event in staff_events):
            continue
        notes = [event for event in staff_events if not event.rest and event.element.find("pitch") is not None]
        if not notes:
            continue
        all_onsets = _unique_onsets(staff_events)
        if all_onsets[0] < -1e-6 or all_onsets[-1] >= limit - 1e-6:
            continue
        protected = _protected_notes(notes, all_onsets, limit, allow_sustained)
        active = [event for event in notes if id(event.element) not in protected]
        if not active:
            continue
        active_onsets = _unique_onsets(active)
        sequence: list[ElementTree.Element] = []
        cursor = 0.0
        try:
            for onset in active_onsets:
                if onset > cursor + 1e-6:
                    sequence.extend(_rests_for_gap(cursor, onset, divisions, staff, staff_events))
                boundary = next((value for value in all_onsets if value > onset + 1e-6), limit)
                pitches = []
                for event in active:
                    if abs(event.onset - onset) > 1e-6:
                        continue
                    pitch = _pitch(event.element)
                    if pitch and pitch not in [item[0] for item in pitches]:
                        pitches.append((pitch, event))
                duration = _slot_duration(pitches, boundary - onset)
                for _pitch_val, event in pitches:
                    if _is_tuplet_note(event.element) and abs(event.duration - duration) > 1e-6:
                        raise ValueError("cannot retime a tuplet note")
                pitches.sort(
                    key=lambda item: (
                        item[1].element.find("notations/tuplet") is None,
                        item[1].element.find("time-modification") is None,
                    )
                )
                primary_has_tuplet = bool(
                    pitches and _is_tuplet_note(pitches[0][1].element)
                )
                for position, (pitch, event) in enumerate(pitches):
                    if primary_has_tuplet and abs(event.duration - duration) > 1e-6:
                        raise ValueError("cannot merge mismatched duration into a tuplet chord")
                    source = event.element if abs(event.duration - duration) < 1e-6 else None
                    sequence.append(
                        _note(pitch, duration, divisions, staff, chord=position > 0, source=source)
                    )
                cursor = onset + duration
            if cursor < limit - 1e-6:
                sequence.extend(_rests_for_gap(cursor, limit, divisions, staff, staff_events))
            extras = _protected_blocks(
                [event for event in notes if id(event.element) in protected], limit, divisions, staff
            )
        except ValueError:
            # A proposed slot/gap cannot be represented cleanly (e.g. a non-binary rest or a
            # tuplet note whose duration would change); leave the source voices intact.
            continue
        input_voices = len({event.voice for event in staff_events})
        output_voices = 1 + len(extras)
        if output_voices > input_voices:
            continue
        if output_voices == input_voices and _is_clean_staff(staff_events, limit):
            continue
        _replace_staff(doc, measure, staff, sequence, extras, divisions)
        rebuilt = True
    return rebuilt


def _unique_onsets(events) -> list[float]:
    values: list[float] = []
    for onset in sorted(event.onset for event in events):
        if not values or abs(onset - values[-1]) > 1e-6:
            values.append(onset)
    return values


def _slot_duration(pitches: list, span: float) -> float:
    """Return ``span`` when it is a legal single note value; otherwise preserve the onset's shorter note duration."""
    if not pitches:
        return span
    if duration_parts(Fraction(span).limit_denominator(256) / 4) is not None:
        return span
    candidate = max(event.duration for _, event in pitches)
    if candidate >= span - 1e-6 or candidate <= 1e-6:
        return span
    if duration_parts(Fraction(candidate).limit_denominator(256) / 4) is not None:
        return candidate
    if all(_is_tuplet_note(event.element) and abs(event.duration - candidate) <= 1e-6 for _, event in pitches):
        return candidate
    return span


def _protected_notes(notes, all_onsets: list[float], limit: float, allow_sustained: bool = True) -> set[int]:
    """Notes whose proposed duration would cross the filled/hollow boundary.

    The proposal is measured against **all** original onsets, including notes that are themselves
    protected. A protected note keeps its slot as a gap, so it cannot stretch its neighbours (m29:
    protecting the A2 halves used to turn the beat-2 quarter into a half and protect that too).

    A second, directional guard protects a genuinely notated sustained note when merging would
    shorten it into a run in another voice. OMR durations alone are not trusted: the note's
    ``<type>`` must agree with its duration (m5: the voice-2 D4 quarter was being compressed to a
    sixteenth because voice 1 has a run there). This is not applied to notes without a matching
    type, so ordinary OMR duration drift can still be normalised.
    """
    protected: set[int] = set()
    for index, onset in enumerate(all_onsets):
        following = all_onsets[index + 1] if index + 1 < len(all_onsets) else limit
        duration = following - onset
        for event in notes:
            if abs(event.onset - onset) > 1e-6:
                continue
            if (event.duration >= 2.0 - 1e-6) != (duration >= 2.0 - 1e-6):
                protected.add(id(event.element))
            elif allow_sustained and _would_shrink_notated_note(event, duration):
                protected.add(id(event.element))
    return protected


def _is_tuplet_note(element) -> bool:
    return (
        element.find("time-modification") is not None
        or element.find("notations/tuplet") is not None
    )


def _would_shrink_notated_note(event, proposed: float) -> bool:
    if proposed >= event.duration - 1e-6:
        return False
    notated = _notated_duration(event.element)
    if notated is None or abs(notated - event.duration) > 1e-6:
        return False
    return True


def _notated_duration(note_element) -> float | None:
    note_type = (note_element.findtext("type") or "").strip()
    base = _NOTATED_BEATS.get(note_type)
    if base is None:
        return None
    dots = len(note_element.findall("dot"))
    if dots:
        base *= float(dot_multiplier(dots))
    modification = note_element.find("time-modification")
    if modification is not None:
        try:
            actual = int(modification.findtext("actual-notes") or 0)
            normal = int(modification.findtext("normal-notes") or 0)
        except ValueError:
            return None
        if actual > 0 and normal > 0:
            base *= normal / actual
    return base


def _is_clean_staff(staff_events: list, limit: float) -> bool:
    """True when every voice on the staff already tiles ``[0, limit]`` without gaps or overlaps."""
    by_voice: dict[str, list] = {}
    for event in staff_events:
        if event.chord:
            continue
        by_voice.setdefault(event.voice, []).append(event)
    if not by_voice:
        return False
    for voice_events in by_voice.values():
        ordered = sorted(voice_events, key=lambda event: event.onset)
        cursor = 0.0
        for event in ordered:
            if abs(event.onset - cursor) > 1e-6:
                return False
            cursor = event.end
        if abs(cursor - limit) > 1e-6:
            return False
    return True


def _protected_blocks(events: list, limit: float, divisions: float, staff: str) -> list[list]:
    """Pack protected notes into non-overlapping voice blocks, keeping original voices intact when possible."""
    if not events:
        return []
    by_voice: dict[str, list] = {}
    for event in events:
        by_voice.setdefault(event.voice, []).append(event)

    layers: list[list[tuple[float, float, list]]] = []
    for voice in sorted(by_voice, key=lambda value: (-len(by_voice[value]), value)):
        spans = _voice_spans(by_voice[voice])
        if _spans_disjoint(spans):
            target = next((layer for layer in layers if _layer_fits(layer, spans)), None)
            if target is not None:
                target.extend(spans)
            else:
                layers.append(list(spans))
            continue
        for span in spans:
            target = next((layer for layer in layers if _layer_fits(layer, [span])), None)
            if target is not None:
                target.append(span)
            else:
                layers.append([span])

    blocks: list[list] = []
    for position, layer in enumerate(layers, start=2):
        block: list[ElementTree.Element] = []
        cursor = 0.0
        for onset, _end, group in sorted(layer, key=lambda item: item[0]):
            if onset > cursor + 1e-6:
                forward = ElementTree.Element("forward")
                ElementTree.SubElement(forward, "duration").text = str(
                    int(round((onset - cursor) * divisions))
                )
                block.append(forward)
            length = 0.0
            for chord_position, event in enumerate(group):
                pitch = _pitch(event.element)
                if pitch is None:
                    continue
                element = _note(
                    pitch,
                    event.duration,
                    divisions,
                    staff,
                    chord=chord_position > 0,
                    source=event.element,
                    voice=str(position),
                )
                block.append(element)
                length = max(length, event.duration)
            cursor = onset + length
        if cursor < limit - 1e-6:
            block.extend(_rests(limit - cursor, divisions, staff, voice=str(position)))
        blocks.append(block)
    return blocks


def _voice_spans(voice_events: list) -> list[tuple[float, float, list]]:
    ordered = sorted(voice_events, key=lambda event: event.onset)
    spans: list[tuple[float, float, list]] = []
    index = 0
    while index < len(ordered):
        onset = ordered[index].onset
        group = []
        while index < len(ordered) and abs(ordered[index].onset - onset) < 1e-6:
            group.append(ordered[index])
            index += 1
        end = onset + max(event.duration for event in group)
        spans.append((onset, end, group))
    return spans


def _spans_disjoint(spans: list[tuple[float, float, list]]) -> bool:
    for first, second in zip(spans, spans[1:]):
        if second[0] < first[1] - 1e-6:
            return False
    return True


def _layer_fits(
    layer: list[tuple[float, float, list]],
    spans: list[tuple[float, float, list]],
) -> bool:
    return all(
        not (start < other_end - 1e-6 and end > other_start + 1e-6)
        for start, end, _group in spans
        for other_start, other_end, _other_group in layer
    )


def _replace_staff(
    doc: Document,
    measure,
    staff: str,
    sequence: list,
    extras: list[list] | None = None,
    divisions: float = 4.0,
) -> None:
    onsets = direction_onsets(measure)
    graces = _staff_graces(measure, staff)
    preserved = preserved_extras(measure, divisions)
    children = list(measure)
    positions = onset_of(measure, divisions)
    deferred = [
        (positions[id(child)], child)
        for child in children
        if child.tag == "attributes" and positions.get(id(child), 0.0) > 1e-6
    ]
    moved = {id(child) for _onset, child in deferred}
    segments: list[tuple[list, ElementTree.Element | None]] = []
    current: list = []
    for child in children:
        if child.tag == "backup":
            segments.append((current, child))
            current = []
        else:
            current.append(child)
    segments.append((current, None))

    leading_tags = ("attributes", "print", "sound", "barline")
    # A right <barline> must be the last element of music-data (XSD); putting it first makes
    # MuseScore reject the measure or drop the barline.
    head = [
        child
        for child in children
        if _is_head_element(child) and id(child) not in moved
    ]
    tail = [child for child in children if _is_right_barline(child)]
    rescued_directions: list[ElementTree.Element] = []
    other_blocks: list[list] = []
    for position, (segment, _following_backup) in enumerate(segments):
        staffs = {child.findtext("staff") or "1" for child in segment if child.tag == "note"}
        for child in segment:
            if child.tag == "direction":
                set_direction_offset(child, onsets.get(id(child), 0))
                rescued_directions.append(child)
        if not staffs or staffs == {staff}:
            continue
        block = _other_staff_content(segment, staff, leading_tags)
        if not block:
            continue
        preceding_backup = segments[position - 1][1] if position else None
        if (
            other_blocks
            and preceding_backup is not None
            and block_staffs(other_blocks[-1]) == staffs
        ):
            # The source split one staff's stream on a backup of its own (an overlapping rest).
            # Re-inserting the halves as separate blocks moves that rest to the barline; keep the
            # backup so the rest stays where the OMR put it (one scan, m16).
            other_blocks[-1].append(ElementTree.fromstring(ElementTree.tostring(preceding_backup)))
            other_blocks[-1].extend(block)
            continue
        other_blocks.append(block)

    rebuilt_blocks = [sequence] + list(extras or [])
    _attach_graces(graces, rebuilt_blocks, divisions)
    blocks = rebuilt_blocks + other_blocks
    for onset, attributes in sorted(deferred, key=lambda item: item[0]):
        # A clef or key change inside the bar applies from its own beat on; in the header it would
        # also apply to the notes before that beat.
        target_staff = attributes_staff(attributes)
        target = blocks[0]
        if target_staff is not None and target_staff != staff:
            target = next(
                (block for block in other_blocks if target_staff in block_staffs(block)),
                blocks[0],
            )
        insert_at_onset(target, attributes, onset, divisions)

    # Chord symbols, figured bass and a mid-bar repeat barline are not notes and not cursor
    # elements: the rebuilt stream would drop them.  Put each one back on the block that owns its
    # staff (the first block when the element names no staff), exactly where the bar had it.
    for onset, extra_staff, element in preserved:
        host = blocks[0]
        if extra_staff is not None:
            host = next((block for block in blocks if extra_staff in block_staffs(block)), blocks[0])
        insert_at_onset(host, element, onset, divisions)

    for child in children:
        measure.remove(child)
    for child in head:
        measure.append(child)
    for child in rescued_directions:
        measure.append(child)
    for index, block in enumerate(blocks):
        if index:
            ticks = _block_ticks(blocks[index - 1])
            if ticks > 0:
                backup = ElementTree.Element("backup")
                ElementTree.SubElement(backup, "duration").text = str(ticks)
                measure.append(backup)
        for child in block:
            measure.append(child)
    for child in tail:
        measure.append(child)


def _is_right_barline(child: ElementTree.Element) -> bool:
    # MusicXML's default barline location is "right", so a barline without @location is a right
    # barline and must stay the last element of music-data.
    return child.tag == "barline" and child.get("location", "right") != "left"


def _is_head_element(child: ElementTree.Element) -> bool:
    if child.tag in ("attributes", "print", "sound"):
        return True
    return child.tag == "barline" and not _is_right_barline(child)


def _other_staff_content(segment: list, staff: str, leading_tags: tuple[str, ...]) -> list:
    """The content of a mixed segment that belongs to the other staves, written exactly once.

    A segment can hold notes of two staves (the source did not put a backup between them). The
    rebuilt staff's content is already in ``sequence``, so keeping its notes here would double
    them; the cursor they occupied is kept with a silent ``<forward>`` so the other staff's onsets
    do not move.
    """
    block: list[ElementTree.Element] = []
    for child in segment:
        if child.tag in leading_tags or child.tag == "direction":
            continue
        if child.tag == "note" and (child.findtext("staff") or "1") == staff:
            if child.find("chord") is not None:
                continue  # a chord member goes with the base note the rebuild owns now
            forward = _gap_forward(child, staff)
            if forward is not None:
                block.append(forward)
            continue
        block.append(child)
    return block


def _gap_forward(note: ElementTree.Element, staff: str) -> ElementTree.Element | None:
    text = (note.findtext("duration") or "").strip()
    if not text.isdigit() or int(text) <= 0:
        return None
    element = ElementTree.Element("forward")
    ElementTree.SubElement(element, "duration").text = text
    voice = note.findtext("voice")
    if voice:
        ElementTree.SubElement(element, "voice").text = voice
    ElementTree.SubElement(element, "staff").text = staff
    return element


def _block_ticks(block: list) -> int:
    """Net advance of a block over the block's own stream.

    A kept block may contain a source backup (a staff whose stream was split on an overlapping
    rest), so backups subtract; constructed blocks never contain one.
    """
    total = 0
    for child in block:
        if child.tag == "backup":
            text = child.findtext("duration")
            if text:
                total -= int(text)
            continue
        if child.tag == "note" and child.find("chord") is not None:
            continue
        if child.tag in ("note", "forward"):
            text = child.findtext("duration")
            if text:
                total += int(text)
    return total


def _element_beats(element: ElementTree.Element, divisions: float) -> float:
    """How far one child advances the cursor (chord members and non-notes do not)."""
    if element.tag not in ("note", "forward"):
        return 0.0
    if element.tag == "note" and element.find("chord") is not None:
        return 0.0
    text = (element.findtext("duration") or "").strip()
    if not text.isdigit():
        return 0.0
    return int(text) / divisions


def _block_onsets(block: list, divisions: float) -> list[tuple[ElementTree.Element, float]]:
    out: list[tuple[ElementTree.Element, float]] = []
    cursor = 0.0
    for element in block:
        out.append((element, cursor))
        cursor += _element_beats(element, divisions)
    return out


def _staff_graces(measure, staff: str) -> list[tuple[ElementTree.Element, int]]:
    """Grace notes of ``staff`` with their onset in ticks; they carry no duration, so no event."""
    out: list[tuple[ElementTree.Element, int]] = []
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
            if child.find("grace") is not None and (child.findtext("staff") or "1") == staff:
                out.append((child, cursor))
            continue
        if child.find("chord") is None and text.isdigit():
            cursor += int(text)
    return out


def _attach_graces(graces, blocks: list[list], divisions: float) -> None:
    """Put every grace note back in front of the host note that starts at its onset.

    Grace notes take no time, so a rebuild that only copies ``Document.events`` silently drops
    them (they have no ``<duration>`` and are not events).
    """
    if not graces or not blocks:
        return
    onsets = {id(block): _block_onsets(block, divisions) for block in blocks}
    for element, onset_ticks in graces:
        onset = onset_ticks / divisions
        target = next(
            (
                block
                for block in blocks
                if any(
                    candidate.tag == "note"
                    and candidate.find("grace") is None
                    and candidate.find("chord") is None
                    and abs(start - onset) < 1e-6
                    for candidate, start in onsets[id(block)]
                )
            ),
            blocks[0],
        )
        _insert_grace(target, element, onset, divisions)


def _insert_grace(block: list, element: ElementTree.Element, onset: float, divisions: float) -> None:
    insert_grace_at_onset(block, element, onset, divisions)


def _pitch(note_element) -> tuple[str, str, str] | None:
    """``(step, alter, octave)``, or ``None`` when the note cannot be re-written.

    Stricter than :func:`scorepipe.core.pitch.pitch_parts`: a note without a step **and** an
    octave is not a pitch this pass may copy into a new ``<note>``, so it is left out of the merge
    instead of being rebuilt from empty fields.
    """
    parts = pitch_parts(note_element)
    if parts is None or not parts[0] or not parts[2]:
        return None
    return parts


def _note(
    pitch,
    duration: float,
    divisions: float,
    staff: str,
    *,
    chord: bool,
    source=None,
    voice: str = "1",
) -> ElementTree.Element:
    if source is not None:
        # keep tie/slur/articulation/accidental/beam children when the duration did not change;
        # a retimed note must drop them (the old skill restored ties separately)
        element = ElementTree.fromstring(ElementTree.tostring(source))
        chord_tag = element.find("chord")
        if chord and chord_tag is None:
            element.insert(0, ElementTree.Element("chord"))
        elif not chord and chord_tag is not None:
            element.remove(chord_tag)
        if chord:
            notations = element.find("notations")
            if notations is not None:
                for tuplet in list(notations.findall("tuplet")):
                    notations.remove(tuplet)
                if len(notations) == 0:
                    element.remove(notations)
        duration_element = element.find("duration")
        if duration_element is not None:
            duration_element.text = str(int(round(duration * divisions)))
        voice_element = element.find("voice")
        if voice_element is None:
            voice_element = ElementTree.SubElement(element, "voice")
        voice_element.text = voice
        staff_element = element.find("staff")
        if staff_element is None:
            staff_element = ElementTree.SubElement(element, "staff")
        staff_element.text = staff
        return element
    element = ElementTree.Element("note")
    if chord:
        ElementTree.SubElement(element, "chord")
    pitch_element = ElementTree.SubElement(element, "pitch")
    step, alter, octave = pitch
    ElementTree.SubElement(pitch_element, "step").text = step
    if alter and float(alter) != 0:
        ElementTree.SubElement(pitch_element, "alter").text = alter
    ElementTree.SubElement(pitch_element, "octave").text = octave
    ElementTree.SubElement(element, "duration").text = str(int(round(duration * divisions)))
    ElementTree.SubElement(element, "voice").text = voice
    note_type, dots = _type_for(duration)
    ElementTree.SubElement(element, "type").text = note_type
    for _ in range(dots):
        ElementTree.SubElement(element, "dot")
    ElementTree.SubElement(element, "staff").text = staff
    return element


def _rests_for_gap(
    start: float,
    end: float,
    divisions: float,
    staff: str,
    staff_events: list,
    *,
    voice: str = "1",
) -> list[ElementTree.Element]:
    try:
        return _rests(end - start, divisions, staff, voice=voice)
    except ValueError:
        preserved = _matching_tuplet_rests(start, end, staff, staff_events, voice=voice)
        if preserved is not None:
            return preserved
        raise


def _matching_tuplet_rests(
    start: float,
    end: float,
    staff: str,
    staff_events: list,
    *,
    voice: str = "1",
) -> list[ElementTree.Element] | None:
    """Reuse contiguous tuplet rests from ``staff_events`` that tile ``[start, end]``."""
    rest_events = sorted(
        (
            event
            for event in staff_events
            if event.rest
            and _is_tuplet_note(event.element)
            and event.onset >= start - 1e-6
            and event.end <= end + 1e-6
        ),
        key=lambda event: event.onset,
    )
    if not rest_events:
        return None
    cursor = start
    copied: list[ElementTree.Element] = []
    for event in rest_events:
        if abs(event.onset - cursor) > 1e-6:
            continue
        clone = ElementTree.fromstring(ElementTree.tostring(event.element))
        voice_el = clone.find("voice")
        if voice_el is None:
            voice_el = ElementTree.SubElement(clone, "voice")
        voice_el.text = voice
        staff_el = clone.find("staff")
        if staff_el is None:
            staff_el = ElementTree.SubElement(clone, "staff")
        staff_el.text = staff
        copied.append(clone)
        cursor = event.end
        if abs(cursor - end) <= 1e-6:
            return copied
    return None


def _rests(
    duration: float, divisions: float, staff: str, *, voice: str = "1"
) -> list[ElementTree.Element]:
    """Split a gap into exact legal rest values instead of mislabelling its type."""
    whole = Fraction(duration).limit_denominator(256) / 4
    ticks = whole * TICKS_PER_WHOLE
    if ticks.denominator != 1:
        raise ValueError(f"cannot represent generated MusicXML rest exactly: {duration}")
    parts = legal_ticks_parts(int(ticks))
    if sum(part[2] for part in parts) != ticks:
        raise ValueError(f"cannot represent generated MusicXML rest exactly: {duration}")
    return [
        _rest(float(Fraction(part_ticks, TICKS_PER_WHOLE) * 4), divisions, staff, voice=voice)
        for _name, _dots, part_ticks in parts
    ]


def _rest(duration: float, divisions: float, staff: str, *, voice: str = "1") -> ElementTree.Element:
    element = ElementTree.Element("note")
    ElementTree.SubElement(element, "rest")
    ElementTree.SubElement(element, "duration").text = str(int(round(duration * divisions)))
    ElementTree.SubElement(element, "voice").text = voice
    note_type, dots = _type_for(duration)
    ElementTree.SubElement(element, "type").text = note_type
    for _ in range(dots):
        ElementTree.SubElement(element, "dot")
    ElementTree.SubElement(element, "staff").text = staff
    return element


def _type_for(duration: float) -> tuple[str, int]:
    values = duration_parts(Fraction(duration).limit_denominator(256) / 4)
    if values is None:
        # MuseScore's MusicXML reader follows <type> when it disagrees with
        # <duration>; never emit a plausible-looking but rhythmically wrong note.
        raise ValueError(f"cannot represent generated MusicXML duration exactly: {duration}")
    return values


MERGE_STAFF_VOICES = MergeStaffVoices()
