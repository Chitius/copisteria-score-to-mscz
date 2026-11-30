"""Remove a voice whose every note is already sounded by another voice on the same staff.

OMR sometimes leaves a second voice that merely repeats notes from the first one (one scan, m27: the
bass line's second voice duplicated G3/E4 an octave below the melody). The duplicate voice is not
music; it makes MuseScore store cross-staff notes (``<staffMove>1</staffMove>``) that appear to
belong to the other staff.

This module also owns the shared **measure-cursor surgery** used by every structural pass that
deletes notes: MusicXML walks one cursor through the measure in document order (``<note>`` and
``<forward>`` advance it, ``<backup>`` rewinds it, ``<chord/>`` members inherit the previous
onset).  A deletion that does not give the removed time back re-times every following voice, and a
rewind that no longer matches its own block goes negative.  ``xml_junk_voices``, ``xml_merge``,
``xml_duplicates`` and ``xml_overflow`` import the helpers below instead of re-deriving that rule.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.directions import direction_insertion_index, direction_onsets, set_direction_offset
from ..core.pitch import pitch_key, unpitched_key
from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase

#: Elements that move the measure cursor.  Deleting one of them re-times everything after it
#: unless the removal is compensated by :func:`remove_cursor_span`.
CURSOR_TAGS = ("note", "forward", "backup")

#: Measure-level elements that carry no time.  They may stand in front of a measure's first cursor
#: element or behind its last one; one of them *inside* a stream means the block boundaries are
#: not voice boundaries.
FURNITURE_TAGS = ("attributes", "print", "sound", "barline")


class DropRedundantVoices:
    spec = PassSpec(
        name="drop_redundant_voices",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("redundant-voices",),
        description="drop a secondary voice whose notes are all duplicated by the primary voice",
        measure="voices that only repeat another voice",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, _part, _number, measure in doc.iter_part_measures():
            by_staff: dict[str, dict[str, list]] = {}
            all_by_staff: dict[str, dict[str, list]] = {}
            for event in doc.events(measure):
                all_by_staff.setdefault(event.staff, {}).setdefault(event.voice, []).append(event)
                if event.rest:
                    continue
                by_staff.setdefault(event.staff, {}).setdefault(event.voice, []).append(event)
            for staff, all_voices in all_by_staff.items():
                sounding = by_staff.get(staff, {})
                if not sounding:
                    continue
                for voice, events in all_voices.items():
                    if voice in sounding:
                        continue
                    if not events or not all(event.rest for event in events):
                        continue
                    if _remove_voice(measure, events):
                        changed += 1
            for _staff, voices in by_staff.items():
                if len(voices) < 2:
                    continue
                primary_voice = max(
                    voices,
                    key=lambda voice: (
                        len(voices[voice]),
                        -int(voice) if voice.isdigit() else 0,
                    ),
                )
                primary = voices[primary_voice]
                for voice, events in voices.items():
                    if voice == primary_voice:
                        continue
                    if not _redundant(events, primary):
                        continue
                    if _remove_voice(measure, events):
                        changed += 1
        return PassResult(changed=changed)


def _redundant(events: list, primary: list) -> bool:
    for event in events:
        pitch = _pitch(event.element)
        if pitch is None:
            return False
        matches = sorted(
            (
                other
                for other in primary
                if _pitch(other.element) == pitch and other.end > event.onset - 1e-6
            ),
            key=lambda other: other.onset,
        )
        covered_until = event.onset
        for other in matches:
            if other.onset > covered_until + 1e-6:
                break
            covered_until = max(covered_until, other.end)
            if covered_until >= event.end - 1e-6:
                break
        if covered_until < event.end - 1e-6:
            return False
    return True


def _pitch(note) -> str | None:
    """Pitched notes compare by step/alter/octave; percussion by its display position.

    Unlike the plain :func:`scorepipe.core.pitch.pitch_key` this also accepts an ``<unpitched>``
    note (a drum voice in a redundant layer is still redundant), which is why the fallback lives
    here instead of in the shared helper.
    """
    return pitch_key(note) or unpitched_key(note)


def _remove_voice(measure, events: list) -> bool:
    """Delete the voice block that holds ``events``, or leave the measure alone.

    The block is validated first (:func:`block_is_deletable`): a block that also carries another
    voice's note is not a voice block, and deleting it would take the primary voice with it.
    """
    elements = {id(event.element) for event in events}
    children = list(measure)
    for start, end in measure_segments(measure):
        segment = children[start:end]
        if not any(child.tag == "note" and id(child) in elements for child in segment):
            continue
        if not block_is_deletable(measure, segment, start, elements):
            return False
        return delete_voice_block(measure, start, end, elements)
    return False


# ---------------------------------------------------------------------------
# Shared measure-cursor surgery (imported by xml_junk_voices / xml_merge /
# xml_duplicates / xml_overflow).
# ---------------------------------------------------------------------------


def measure_segments(measure) -> list[tuple[int, int]]:
    """``[start, end)`` child-index pairs of the voice blocks in ``measure``.

    A block runs up to the ``<backup>`` that rewinds the cursor for the *next* voice, so that
    backup belongs to the preceding block's boundary and is never part of a block's own range.
    """
    children = list(measure)
    starts = [0] + [index + 1 for index, child in enumerate(children) if child.tag == "backup"]
    ends = [index for index, child in enumerate(children) if child.tag == "backup"] + [len(children)]
    return [(start, end) for start, end in zip(starts, ends) if start < end]


def span_ticks(elements) -> int:
    """Net cursor advance (in ``<divisions>`` ticks) of ``elements`` in document order."""
    total = 0
    for child in elements:
        if child.tag == "backup":
            total -= _ticks(child)
        elif child.tag == "forward":
            total += _ticks(child)
        elif child.tag == "note" and child.find("chord") is None:
            total += _ticks(child)
    return total


def block_is_deletable(measure, segment: list, start: int, elements: set[int]) -> bool:
    """True when ``segment`` may be removed without collateral damage.

    ``elements`` holds ``id()`` of the notes that belong to the voice being dropped.  A block that
    also carries another voice's note, or a structural element in the middle of its own stream, is
    not a voice block: deleting it would take the other voice (or the measure's structure) with
    it, so the caller must leave the document unchanged.
    """
    children = list(measure)
    cursor_indices = [index for index, child in enumerate(children) if child.tag in CURSOR_TAGS]
    head_end = cursor_indices[0] if cursor_indices else 0
    tail_start = cursor_indices[-1] + 1 if cursor_indices else 0
    for offset, child in enumerate(segment):
        if child.tag == "note":
            if id(child) not in elements:
                return False
        elif child.tag in FURNITURE_TAGS and head_end <= start + offset < tail_start:
            return False
    return True


def delete_voice_block(measure, start: int, end: int, elements: set[int]) -> bool:
    """Delete ``children[start:end]`` and keep every later onset in the measure where it was.

    Refuses (and leaves ``measure`` untouched) when the block is not a pure voice block; see
    :func:`block_is_deletable`.  ``<direction>`` elements inside the block are printed information,
    not voice content: they are moved to the measure head with their original onset stamped as
    ``<offset>``, exactly as before.
    """
    children = list(measure)
    segment = children[start:end]
    if not segment or not block_is_deletable(measure, segment, start, elements):
        return False
    onsets = direction_onsets(measure)
    rescued: list[ElementTree.Element] = []
    for child in segment:
        if child.tag != "direction":
            continue
        _drop(measure, child)
        set_direction_offset(child, onsets.get(id(child), 0))
        rescued.append(child)
    remove_cursor_span(measure, [child for child in segment if child.tag in CURSOR_TAGS])
    if rescued:
        insert_at = direction_insertion_index(measure)
        measure[insert_at:insert_at] = rescued
    return True


def remove_cursor_span(measure, removed) -> int:
    """Delete ``removed`` from ``measure`` and give the removed time back to the cursor.

    Only ``<note>``/``<backup>``/``<forward>`` are deleted; ``<attributes>``, ``<print>``,
    ``<sound>``, ``<barline>`` and ``<direction>`` in ``removed`` stay (the caller rescues
    directions itself).

    The contract is that the cursor position at the first surviving cursor element *after* the
    removed span is unchanged, so every following onset stays put.  With ``T`` the net advance of
    the removed elements, the repair is:

    * the closing ``<backup>`` of the block shrinks by ``T`` — it measured exactly that block, so
      it usually disappears (``T == D``); a negative remainder turns into a ``<forward>``;
    * a following ``<forward>`` grows by ``T`` (a negative remainder turns into a ``<backup>``);
    * when the next element is a note of the same stream, ``<forward T>`` is inserted in front of
      it, keeping that note (and any ``<direction>`` between) where it was.

    When nothing cursor-bearing follows, no later onset depends on the cursor; the vestigial
    rewind in front of the removed span is dropped instead.
    """
    children = list(measure)
    positions = {id(child): index for index, child in enumerate(children)}
    span = [child for child in removed if child.tag in CURSOR_TAGS and id(child) in positions]
    if not span:
        return 0
    span.sort(key=lambda child: positions[id(child)])
    ticks = span_ticks(span)
    first_index = positions[id(span[0])]
    tail = children[positions[id(span[-1])] + 1:]
    for child in span:
        _drop(measure, child)
    if not any(child.tag in CURSOR_TAGS for child in tail):
        if ticks > 0:
            _drop_vestigial_rewind(measure, children, first_index)
        return len(span)
    current = list(measure)
    insert_at = len(current)
    for index, child in enumerate(current):
        if any(child is candidate for candidate in tail):
            insert_at = index
            break
    anchor = next(child for child in tail if child.tag in CURSOR_TAGS)
    _keep_direction_onsets(measure, insert_at, anchor, ticks)
    if anchor.tag in ("backup", "forward"):
        _retune(measure, anchor, ticks, insert_at)
    else:
        _insert_gap(measure, insert_at, ticks, anchor)
    return len(span)


def replace_note_with_gap(measure, note) -> None:
    """Swap a removed base note for a ``<forward>`` of the same length.

    Used when a block is shared with notes that must not move: replacing the note keeps the cursor
    (and therefore every other staff/voice onset) exactly where it was, while the deleted voice
    stops sounding.  Chord members carry no time of their own and are simply removed.
    """
    ticks = _ticks(note)
    if ticks <= 0 or note.find("chord") is not None:
        _drop(measure, note)
        return
    children = list(measure)
    index = next((position for position, child in enumerate(children) if child is note), None)
    if index is None:
        return
    forward = ElementTree.Element("forward")
    ElementTree.SubElement(forward, "duration").text = str(ticks)
    for tag in ("voice", "staff"):
        value = note.findtext(tag)
        if value:
            ElementTree.SubElement(forward, tag).text = value
    measure.insert(index, forward)
    _drop(measure, note)


def _drop(measure, element) -> None:
    """Remove ``element`` if it is still a child of ``measure`` (identity comparison)."""
    if any(child is element for child in measure):
        measure.remove(element)


def _drop_vestigial_rewind(measure, children, first_index: int) -> None:
    """Drop the block-opening ``<backup>`` when the deleted block was the measure's last one."""
    if first_index == 0:
        return
    rewind = children[first_index - 1]
    if rewind.tag != "backup":
        return
    for child in children[first_index:]:
        if child.tag in CURSOR_TAGS or child.tag in FURNITURE_TAGS:
            continue
        return  # a direction (or anything else) behind the block still reads the cursor
    _drop(measure, rewind)


def _keep_direction_onsets(measure, insert_at: int, anchor, ticks: int) -> None:
    """``<direction>`` between the deleted span and its repair anchor keeps its absolute onset."""
    current = list(measure)
    stop = next((index for index, child in enumerate(current) if child is anchor), len(current))
    for child in current[insert_at:stop]:
        if child.tag == "direction":
            set_direction_offset(child, _offset(child) + ticks)


def _retune(measure, anchor, ticks: int, insert_at: int) -> None:
    """Give ``ticks`` back through the ``<backup>``/``<forward>`` that follows the deletion.

    With ``D`` the anchor's own displacement, the span removal only keeps the later onsets fixed
    when the anchor's new displacement is ``X = ticks + D``.  A zero remainder means the anchor
    existed only for the deleted block and goes away; a remainder that changes sign becomes the
    other element type.
    """
    if anchor.tag == "backup":
        remaining = _ticks(anchor) - ticks
        required = -remaining
    else:
        remaining = _ticks(anchor) + ticks
        required = remaining
    if remaining > 0:
        _set_ticks(anchor, remaining)
        return
    _drop(measure, anchor)
    _insert_gap(measure, insert_at, required)


def _insert_gap(measure, index: int, displacement: int, anchor=None) -> None:
    """Insert ``<forward>`` (``displacement > 0``) or ``<backup>`` of that many ticks at ``index``."""
    if displacement == 0:
        return
    if displacement < 0:
        element = ElementTree.Element("backup")
        ElementTree.SubElement(element, "duration").text = str(-displacement)
    else:
        element = ElementTree.Element("forward")
        ElementTree.SubElement(element, "duration").text = str(displacement)
        if anchor is not None:
            for tag in ("voice", "staff"):
                value = anchor.findtext(tag)
                if value:
                    ElementTree.SubElement(element, tag).text = value
    measure.insert(index, element)


def _ticks(element) -> int:
    text = element.findtext("duration")
    if text is None:
        return 0
    try:
        return int(text)
    except ValueError:
        return 0


def _set_ticks(element, value: int) -> None:
    duration = element.find("duration")
    if duration is None:
        duration = ElementTree.SubElement(element, "duration")
    duration.text = str(value)


def _offset(direction) -> int:
    text = (direction.findtext("offset") or "").strip()
    try:
        return int(text) if text else 0
    except ValueError:
        return 0


DROP_REDUNDANT_VOICES = DropRedundantVoices()
