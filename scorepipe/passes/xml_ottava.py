"""Give every octave-shift start/stop pair the pairing ``number`` MusicXML requires.

MusicXML pairs an octave-shift start (``type="up"`` / ``type="down"``) with its
stop (``type="stop"``) through the ``number`` attribute.  When several spans are
open at the same time -- an 8va on one staff and an 8vb on another, which is the
normal case in piano scores with cross-staff passages -- a pair without a number
has no identity of its own, and the MuseScore importer can match a start with the
stop of a different staff.  The spanner then covers the wrong staff, and the
imported ``.mscx`` carries that staff transposed by an octave from the first
affected bar to the end of the score, while the MusicXML master stays correct.

The pass only writes an attribute: notes, durations, staves and onsets are never
touched.  Pairs that already carry a number are left alone, so the pass is
idempotent and never renumbers a span that a patch or the OMR already numbered.
A stray stop (no matching start on the same staff) gets an unused number instead
of borrowing an open one, so a pair this pass numbers never collides with
another.
"""

from __future__ import annotations

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


def _shift_of(direction):
    """The octave-shift element of a direction, if it has one."""
    for child in direction.findall("direction-type"):
        shift = child.find("octave-shift")
        if shift is not None:
            return shift
    return None


def _staff_of(direction) -> str:
    return direction.findtext("staff") or "1"


class NumberOctaveShifts:
    spec = PassSpec(
        name="number_octave_shifts",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("octave-shifts",),
        description="give every octave-shift start/stop pair a matching pairing number",
        measure="unnumbered octave-shift directions",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        # MuseScore pairs spans across the whole score, so numbers stay unique per document.
        taken: set[str] = set()
        next_number = 1
        for _part_id, part in doc.iter_parts():
            measures = doc.part_measures(part)
            for measure in measures:
                for direction in measure.findall("direction"):
                    shift = _shift_of(direction)
                    if shift is not None and shift.get("number"):
                        taken.add(shift.get("number"))

            def allocate() -> str:
                nonlocal next_number
                while str(next_number) in taken:
                    next_number += 1
                number = str(next_number)
                taken.add(number)
                next_number += 1
                return number

            # A staff can carry a 15ma inside an 8va, so the open spans stack.
            open_by_staff: dict[str, list[str]] = {}
            for measure in measures:
                for direction in measure.findall("direction"):
                    shift = _shift_of(direction)
                    if shift is None or shift.get("number"):
                        continue
                    staff = _staff_of(direction)
                    stack = open_by_staff.setdefault(staff, [])
                    if shift.get("type") == "stop":
                        number = stack.pop() if stack else allocate()
                    else:
                        number = allocate()
                        stack.append(number)
                    shift.set("number", number)
                    changed += 1
        return PassResult(changed=changed)


NUMBER_OCTAVE_SHIFTS = NumberOctaveShifts()
