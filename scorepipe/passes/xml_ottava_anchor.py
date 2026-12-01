"""Place octave-shift directions at the cursor position of their real onset.

MuseScore honours ``<offset>`` on an octave-shift **start** but ignores it on the
**stop**: the stop stays where the element sits in the stream, i.e. at the measure
cursor of that point.  A pair written as "both directions before the first note,
positioned with <offset>" therefore imports as a spanner whose end lands *before*
its start, and MuseScore keeps the shift applied from the start bar to the next
stop: a two-beat 8va then transposes every following bar by an octave while no
bracket is printed there.

The pass rewrites such a direction into the form the importer reads correctly: the
element moves to the position where the cursor already equals its onset, and its
``<offset>`` is dropped.  A direction whose onset does not coincide with a note of
its own staff is left untouched, because moving it to a different beat would
change what it covers.

Measured on MuseScore 4.6: a start at beat 1 written with ``<offset>24</offset>``
and a stop at beat 3 with ``<offset>72</offset>`` import as a ``+1/4``-beat span;
the same pair written at the cursor positions imports as ``+1/2``.
"""

from __future__ import annotations

from ..core.document import Document
from ..core.directions import direction_onsets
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
                divisions = doc.effective_divisions(measure, part)
                if divisions:
                    changed += _anchor_measure(measure, divisions)
        return PassResult(changed=changed)


def _anchor_measure(measure, divisions: int) -> int:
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
            target = onsets[id(child)] / divisions
            placement = _onset_index(measure, target, _staff_of(child), divisions)
            if placement is None:
                continue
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


def _onset_index(measure, target: float, staff: str, divisions: int) -> int | None:
    """Index of the first note on ``staff`` that starts exactly at ``target`` beats."""
    cursor = 0.0
    for index, child in enumerate(measure):
        if child.tag == "backup":
            cursor -= int(child.findtext("duration") or 0) / divisions
            continue
        if child.tag == "forward":
            cursor += int(child.findtext("duration") or 0) / divisions
            continue
        if child.tag != "note" or child.find("chord") is not None:
            continue
        if abs(cursor - target) < 1e-6 and _staff_of(child) == staff:
            return index
        cursor += int(child.findtext("duration") or 0) / divisions
    return None


ANCHOR_OCTAVE_SHIFTS = AnchorOctaveShifts()
