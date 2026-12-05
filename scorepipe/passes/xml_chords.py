"""Give every member of one chord the written value its shared ``<duration>`` implies.

OMR sometimes writes a chord whose members disagree on ``<type>``/``<dot>`` while carrying a single
``<duration>`` -- an eighth head beside a printed quarter, a half chord with one member left as an
eighth.  The bar still sounds the same, but MuseScore draws mixed flags and the importer reports
``chord-member-mismatch``, which blocks a delivery even though the correction is not a musical
decision: the shared ``<duration>`` *is* the written value.

This pass only touches a group whose members already agree on their sounding duration and on their
tuplet ratio, so the value it writes cannot retime a note.  Groups with genuinely different durations
are left alone -- those need a human decision (a separate voice, or a correction), and the verifier
keeps reporting them.
"""

from __future__ import annotations

from fractions import Fraction

from ..core.document import Document
from ..core.note_values import NOTE_TYPE_BEATS, set_written_type
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase

#: Dots a written value may carry; matches the notation-patch schema's ``dots`` bound.
MAX_DOTS = 4


class NormalizeChordMemberTypes:
    spec = PassSpec(
        name="normalize_chord_member_types",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("chord-written-type",),
        description="members of one chord share one written value: the one their <duration> implies",
        measure="chords whose members disagree on <type>/<dots>",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part, _number, measure in doc.iter_part_measures():
            divisions = Fraction(str(doc.effective_divisions(measure, part)))
            if divisions <= 0:
                continue
            groups: dict[tuple, list] = {}
            for event in doc.events(measure, float(divisions)):
                if event.rest:
                    continue
                groups.setdefault((event.staff, event.voice, round(event.onset, 6)), []).append(event)
            for events in groups.values():
                if len(events) < 2:
                    continue
                ticks = {_ticks(event.element) for event in events}
                if len(ticks) != 1 or 0 in ticks:
                    continue
                ratios = {_tuplet_ratio(event.element) for event in events}
                if len(ratios) != 1:
                    continue
                written = _written_value(ticks.pop(), ratios.pop(), divisions)
                if written is None:
                    continue
                note_type, dots = written
                if all(_already_written(event.element, note_type, dots) for event in events):
                    continue
                for event in events:
                    set_written_type(event.element, note_type, dots)
                changed += len(events)
        return PassResult(changed=changed)


def _ticks(note) -> int:
    text = note.findtext("duration")
    try:
        return int(text) if text is not None else 0
    except ValueError:
        return 0


def _tuplet_ratio(note) -> Fraction:
    """``<time-modification>`` actual/normal as a fraction (``1`` when the note is not a tuplet)."""
    modification = note.find("time-modification")
    if modification is None:
        return Fraction(1)
    try:
        actual = int(modification.findtext("actual-notes") or 0)
        normal = int(modification.findtext("normal-notes") or 0)
    except ValueError:
        return Fraction(1)
    if actual <= 0 or normal <= 0:
        return Fraction(1)
    return Fraction(actual, normal)


def _written_value(ticks: int, ratio: Fraction, divisions: Fraction) -> tuple[str, int] | None:
    """The (``type``, dots) whose written length is ``ticks`` at this resolution, or ``None``.

    ``ticks`` is the sounding duration; the written length is ``ticks * actual/normal`` for a tuplet.
    """
    written = Fraction(ticks) * ratio
    for note_type, beats in NOTE_TYPE_BEATS.items():
        base = beats * divisions
        for dots in range(MAX_DOTS + 1):
            if base * (2 - Fraction(1, 2**dots)) == written:
                return note_type, dots
    return None


def _already_written(note, note_type: str, dots: int) -> bool:
    return note.findtext("type") == note_type and len(note.findall("dot")) == dots


NORMALIZE_CHORD_TYPES = NormalizeChordMemberTypes()
