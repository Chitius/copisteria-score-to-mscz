"""Give every octave-shift start/stop pair a pairing ``number`` MuseScore can track.

MusicXML pairs an octave-shift start (``type="up"`` / ``type="down"``) with its stop
(``type="stop"``) through the ``number`` attribute.  Several spans can be open at once -- an 8va on
one staff and an 8vb on another in a score with cross-staff passages, or a 15ma inside an 8va --
and a pair without a number has no identity of its own: the MuseScore importer then matches a start
with the stop of another staff and applies the shift to the wrong one.

``number`` is only a pairing key; MusicXML gives it no musical meaning and a score may carry as
many octave lines as it likes.  MuseScore 4.6.5 does not: it keeps the open shifts in a fixed table
of :data:`~scorepipe.core.invariants.OCTAVE_SHIFT_NUMBER_LIMIT` entries, and a start numbered above
it is ignored *silently* -- the ``<Ottava>`` spanner is still built, so the bracket prints and the
log stays quiet, while the importer never folds ``<Note><pitch>`` back by the octave (measured on
4.6.5: an isolated 8va folds for ``number`` 1..16 and stops folding at 17; ``stop`` must also carry
``size``, see ``core.invariants``).  The score then shows the notes one octave too high and plays
them two octaves above the printed pitch -- and no verifier notices, because the MusicXML itself is
correct.

That is why this pass *recycles* numbers instead of continuing a global counter: every span gets the
lowest slot that is free where it starts, and the slot is released again at its stop, so a score
with 40 octave lines still hands the importer numbers 1..3.  A start at the same instant as another
span's stop is numbered before that stop releases, so abutting spans never share a slot.

The pass only writes an attribute: notes, durations, staves and onsets are never touched.  The
assignment is recomputed from scratch on every run, so a second run writes nothing and the fixed
point is reached after one round.  A stray stop (no start it could belong to) is moved into a slot
that is closed at its own position, so it can never close a span that is still open.

Directions are paired in *musical* order within a measure, not document order: a measure rewrite may
leave a stop at the bar head with an ``<offset>`` while its start still sits at its note, and
reading the stop first would pair it with nothing and leave the start open.
"""

from __future__ import annotations

import heapq

from ..core.directions import direction_onsets
from ..core.document import Document
from ..core.invariants import OCTAVE_SHIFT_NUMBER_LIMIT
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
        owns=("octave-shift-numbers",),
        description=(
            "pair every octave-shift start/stop and recycle its number inside MuseScore's table"
        ),
        measure="octave-shift numbers outside MuseScore's pairing slots",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        notes: list[str] = []
        counters = {"spans": 0, "renumbered": 0, "unpaired_stops": 0}
        changed = 0
        for _part_id, part in doc.iter_parts():
            changed += _number_part(doc, part, notes, counters)
        return PassResult(changed=changed, notes=notes, counters=counters)


def _number_part(doc: Document, part, notes: list[str], counters: dict[str, int]) -> int:
    items = []
    for index, measure in enumerate(doc.part_measures(part), start=1):
        onsets = direction_onsets(measure)
        for order, direction in enumerate(measure.findall("direction")):
            shift = _shift_of(direction)
            if shift is None:
                continue
            items.append((index, onsets.get(id(direction), 0), order, direction, shift))

    items.sort(key=lambda item: (item[0], item[1], 0 if item[4].get("type") == "stop" else 1, item[2]))
    spans, unpaired = _pair_spans(items, counters)
    counters["spans"] += len(spans)

    _assign_slots(spans, notes)
    changed = _write_slots(spans, counters)
    changed += _number_unpaired(unpaired, spans, counters)
    return changed


def _pair_spans(items, counters: dict[str, int]):
    """Pair each stop with its start: by ``number`` when it carries one, else by the staff's stack."""
    spans: list[dict] = []
    unpaired: list[tuple] = []
    open_by_key: dict[tuple[str, str], dict] = {}
    open_by_staff: dict[str, list[dict]] = {}

    def detach(span: dict) -> None:
        key = span.get("key")
        if key is not None and open_by_key.get(key) is span:
            del open_by_key[key]
        stack = open_by_staff.get(span["staff"]) or []
        for position, candidate in enumerate(stack):
            if candidate is span:
                del stack[position]
                break
        span["key"] = None

    for item in items:
        _index, _ticks, _order, direction, shift = item
        staff = _staff_of(direction)
        number = (shift.get("number") or "").strip()
        if shift.get("type") == "stop":
            # An explicit number is authoritative: a stop whose number matches no open span is a
            # stray, and must not inherit the span another staff left open.
            span = open_by_key.get((staff, number)) if number else None
            if span is None and not number:
                stack = open_by_staff.get(staff) or []
                if stack:
                    span = stack[-1]
            if span is None:
                unpaired.append(item)
                counters["unpaired_stops"] += 1
                continue
            detach(span)
            span["stop"] = item
            continue
        key = (staff, number) if number else None
        span = {"start": item, "stop": None, "staff": staff, "key": key, "number": number}
        spans.append(span)
        open_by_staff.setdefault(staff, []).append(span)
        if key is not None:
            open_by_key[key] = span
    return spans, unpaired


def _assign_slots(spans: list[dict], notes: list[str]) -> None:
    """Give each span the lowest slot free where it starts; release it again at the stop."""
    events = []
    for span in spans:
        start, stop = span["start"], span["stop"]
        if start is not None:
            events.append(((start[0], start[1], 1, start[2]), "open", span))
        if stop is not None:
            # A span that stops mid-bar keeps its slot until that bar is over: MuseScore places a
            # direction whose onset is a mid-bar `<offset>` a little differently from the XML, and
            # two spans numbered alike then overlap in its importer even though the MusicXML has
            # them back to back -- the pair is matched across staves and one bracket disappears
            # (measured: an 8vb ending at beat 1/2 and an 8va starting at beat 1 of the same bar).
            # A span that stops on a barline releases there, so consecutive whole-bar brackets keep
            # reusing one slot.
            release = (stop[0] + 1, 0.0) if stop[1] > 0 else (stop[0], 0.0)
            # A close sorts before an open at the same instant, so a span that starts on the
            # barline its predecessor released at reuses that slot.
            events.append(((release[0], release[1], 0, stop[2]), "close", span))
    events.sort(key=lambda entry: entry[0])

    free = list(range(1, OCTAVE_SHIFT_NUMBER_LIMIT + 1))
    overflow = OCTAVE_SHIFT_NUMBER_LIMIT
    for _position, kind, span in events:
        if kind == "close":
            slot = span.get("slot")
            if slot is not None:
                heapq.heappush(free, slot)
            continue
        if free:
            span["slot"] = heapq.heappop(free)
        else:
            # More spans open at once than MuseScore can track.  Numbering past the table keeps
            # the file valid MusicXML and lets the verifier name the score instead of silently
            # shipping notes an octave high.
            overflow += 1
            span["slot"] = overflow
            note = (
                f"{overflow - OCTAVE_SHIFT_NUMBER_LIMIT} octave-shift span(s) could not be "
                f"numbered inside MuseScore's {OCTAVE_SHIFT_NUMBER_LIMIT} slots: too many are open "
                "at once"
            )
            if note not in notes:
                notes.append(note)


def _write_slots(spans: list[dict], counters: dict[str, int]) -> int:
    changed = 0
    for span in spans:
        slot = span.get("slot")
        if slot is None:
            continue
        text = str(slot)
        for item in (span["start"], span["stop"]):
            if item is None:
                continue
            shift = item[4]
            if shift.get("number") != text:
                shift.set("number", text)
                changed += 1
                counters["renumbered"] += 1
    return changed


def _number_unpaired(unpaired: list[tuple], spans: list[dict], counters: dict[str, int]) -> int:
    """Give a stop with no start a slot that no span holds where the stop sits.

    A stray stop closes *the* open span whose number it carries, so it must never borrow a slot
    that is open at its own position.  Picking the lowest slot closed there keeps the number inside
    MuseScore's table, which is all this attribute has to satisfy.
    """
    if not unpaired:
        return 0
    held = [
        (span["slot"], span["start"][0], span["stop"][0])
        for span in spans
        if span.get("slot") is not None and span["start"] is not None and span["stop"] is not None
    ]
    changed = 0
    for item in unpaired:
        measure = item[0]
        busy = {slot for slot, first, last in held if first <= measure <= last}
        slot = next(
            (candidate for candidate in range(1, OCTAVE_SHIFT_NUMBER_LIMIT + 1) if candidate not in busy),
            1,
        )
        shift = item[4]
        if shift.get("number") != str(slot):
            shift.set("number", str(slot))
            changed += 1
            counters["renumbered"] += 1
    return changed


NUMBER_OCTAVE_SHIFTS = NumberOctaveShifts()
