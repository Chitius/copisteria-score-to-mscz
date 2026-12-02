"""Place octave-shift directions at the cursor position of their onset.

A direction plays at its measure cursor plus ``<offset>``.  The MuseScore
importer applies that offset to an octave-shift start but positions a stop at the
element's cursor alone, so a stop written with ``<offset>`` lands at the wrong
beat and the spanner can end before it starts or overshoot the bars it covers.

The pass rewrites a stop into the form the importer reads: the element moves to the first
note of its own staff at or after the stop's tick and the ``<offset>`` is dropped.  A stop is
the first tick outside the octave, so the note there is not shifted: moving the stop back onto
the last shifted note would drop that note from the span.  A start needs no such shift -- the
importer applies a start's offset itself -- so it is only relocated when a note starts exactly
on its tick, where dropping the offset changes nothing.  A chord member never anchors either
kind: the sonority starts at the same tick and must not be split.
"""

from __future__ import annotations

from ..core.directions import direction_onsets
from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


def _shift_of(direction):
    for child in direction.findall("direction-type"):
        shift = child.find("octave-shift")
        if shift is not None:
            return shift
    return None


def _staff_of(element) -> str:
    return element.findtext("staff") or "1"


def _offset_ticks(direction) -> int:
    text = (direction.findtext("offset") or "").strip()
    if not text:
        return 0
    try:
        return int(text)
    except ValueError:
        return 0


class AnchorOctaveShifts:
    spec = PassSpec(
        name="anchor_octave_shifts",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("octave-shift-anchors",),
        description="move an offset octave-shift direction to the cursor position the importer uses",
        measure="octave-shift directions placed with an offset",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part in doc.iter_parts():
            for measure in doc.part_measures(part):
                changed += _anchor_measure(measure)
        return PassResult(changed=changed)


def _anchor_measure(measure) -> int:
    """Move offset-placed octave shifts to their onset; returns the number moved."""
    changed = 0
    while True:
        onsets = direction_onsets(measure)
        moved = False
        for index, child in enumerate(list(measure)):
            if child.tag != "direction":
                continue
            if _shift_of(child) is None or _offset_ticks(child) == 0:
                continue
            raw = onsets[id(child)]
            if raw <= 0 and _offset_ticks(child) < 0:
                # The onset resolves before the measure: not a position this pass may move it to.
                continue
            shift = _shift_of(child)
            staff = _staff_of(child)
            voice = _voice_before(measure, index)
            placement = None
            if shift.get("type") == "stop":
                cursor = raw - _offset_ticks(child)
                if cursor > 0:
                    # The writer emits a stop before the element that follows the last covered
                    # note and uses the offset to push it to that note's end.  The element's own
                    # position is where the bracket is drawn to, so it is the better end: the
                    # page prints the bracket over that note, not over the rest of its value.
                    placement = index
                else:
                    # Nothing follows the covered note in this bar (the stop sits at the bar head
                    # with a long offset), so the end has to come from the offset itself: take the
                    # boundary that ends the octave closest to it without dropping a shifted note.
                    found = _stop_index(measure, raw, staff, voice)
                    if found is not None:
                        placement = found[0]
            else:
                # The importer applies a start's offset itself, so it already sits on the right
                # tick; only an exact note onset can be expressed without the offset.
                placement = _exact_note_index(measure, raw, staff, voice)
            if placement is None:
                continue
            if placement != index:
                measure.remove(child)
                if index < placement:
                    placement -= 1
                measure.insert(min(placement, len(measure)), child)
            offset = child.find("offset")
            if offset is not None:
                child.remove(offset)
            changed += 1
            moved = True
            break
        if not moved:
            return changed


def _voice_before(measure, index: int, default: str = "1") -> str:
    """The voice a direction at ``index`` plays with: the one of the note before it."""
    voice = default
    for position, child in enumerate(list(measure)[:index]):
        if child.tag == "note" and child.find("chord") is None:
            voice = child.findtext("voice") or voice
    return voice


def _elements(measure, staff: str, voice: str | None):
    """Yield ``(index, ticks, is_rest, length)`` for the element boundaries of ``staff``.

    ``voice`` limits the walk to one voice; ``None`` walks every voice of the staff, which is
    what finds the note a bracket covers when the start and that note sit in different voices.
    """
    cursor = 0
    current_staff = "1"
    current_voice = "1"
    for index, child in enumerate(measure):
        if child.tag == "backup":
            cursor -= _duration(child)
            continue
        if child.tag == "forward":
            cursor += _duration(child)
            continue
        if child.tag != "note":
            continue
        current_staff = child.findtext("staff") or current_staff
        current_voice = child.findtext("voice") or current_voice
        if child.find("chord") is not None:
            continue
        length = _duration(child)
        if current_staff == staff and (voice is None or current_voice == voice):
            yield index, cursor, child.find("rest") is not None, length
        cursor += length


def _exact_note_index(measure, target_ticks: int, staff: str, voice: str) -> int | None:
    """Index of the first note on ``staff``/``voice`` that starts exactly at ``target_ticks``."""
    for index, ticks, is_rest, _length in _elements(measure, staff, voice):
        if not is_rest and ticks == target_ticks:
            return index
    return None


def _stop_index(measure, target_ticks: int, staff: str, voice: str):
    """Placement for a stop: ``(index, ticks)`` of the boundary where the bracket ends.

    MusicXML has no way to say "end halfway through this note", so the writer records the end of
    the last covered note instead of the bracket's own end.  The bracket is drawn over the
    *attacks* it covers, so the end belongs on the first boundary after that note began -- the
    next note is then the first one outside the octave, which is what the page shows.

    When the recorded tick is not inside a note (the bar's end, or a boundary itself) the nearest
    boundary is used instead: the first at or after it, unless a rest before it is nearer and no
    note starts in between, which keeps the span from running past the printed end.
    """
    elements = list(_elements(measure, staff, voice))
    covered = next(
        (
            ticks
            for _index, ticks, is_rest, length in _elements(measure, staff, None)
            if not is_rest and ticks < target_ticks <= ticks + length
        ),
        None,
    )
    if covered is not None:
        after = next((item for item in elements if item[1] > covered), None)
        if after is not None:
            return after[0], after[1]

    candidate: tuple[int, int, int] | None = None
    before: tuple[int, int, int] | None = None
    for index, ticks, is_rest, _length in elements:
        distance = abs(ticks - target_ticks)
        if ticks >= target_ticks:
            if candidate is None:
                candidate = (distance, index, ticks)
        elif is_rest:
            before = (distance, index, ticks)
    if candidate is None:
        # Nothing starts at or after the tick (it is the bar's end): no boundary can end the
        # spanner there, so the direction keeps the offset it came with.
        return None
    chosen = before if before is not None and before[0] <= candidate[0] else candidate
    return chosen[1], chosen[2]


def _duration(element) -> int:
    text = element.findtext("duration")
    if text is None or not text.strip().isdigit():
        return 0
    return int(text)


ANCHOR_OCTAVE_SHIFTS = AnchorOctaveShifts()






