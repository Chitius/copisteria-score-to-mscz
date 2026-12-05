"""Did MuseScore actually fold the octave shifts when it imported the MusicXML?

``export_and_display`` hands the repaired MusicXML to MuseScore and keeps working on the ``.mscx``
MuseScore hands back.  The two agree about everything the pipeline can check *inside* the MusicXML,
and disagree about one thing it cannot: an ``<octave-shift>`` is a playback/engraving instruction
whose pitch fold happens **inside the importer**.  When that fold does not happen, MusicXML stays
correct -- right direction, right ``size``, paired start and stop, ``verify_patches`` green -- and the
delivery still shows the notes an octave too high (and plays them two octaves above the printed
pitch, because the ``<Ottava>`` spanner adds its own octave on top of the unfolded one).

Measured causes so far: ``number`` above MuseScore 4.6.5's 16-slot table (see
``core.invariants.OCTAVE_SHIFT_NUMBER_LIMIT``; ``passes/xml_ottava`` now recycles numbers) and a
``stop`` element without ``size``.  Both are silent.  So the boundary is checked instead of trusted:
for every octave-shift span in the MusicXML, the notes of each bar the span covers completely must
sit in the imported ``.mscx`` exactly one for one, shifted by the span's octave.

Bars the span only partly covers are counted as unchecked rather than guessed at: the fold is
per-note, and splitting a bar by onset would re-derive the very timing the importer just rewrote.
"""

from __future__ import annotations

from .directions import direction_onsets
from .document import Document
from .invariants import Violation
from .mscx import MsxcDocument
from .pitch import midi

#: ``size`` attribute -> octaves the bracket moves the written pitch.
_SIZE_OCTAVES = {8: 1, 15: 2, 22: 3}


def _split_shift(direction):
    for child in direction.findall("direction-type"):
        shift = child.find("octave-shift")
        if shift is not None:
            return shift
    return None


def musicxml_pitches(document: Document) -> dict[tuple[int, int], list[int]]:
    """``{(measure, global staff): sorted MIDI pitches}`` of the MusicXML that is about to ship."""
    offsets = document.part_staff_offsets()
    buckets: dict[tuple[int, int], list[int]] = {}
    for part_id, _part, number, measure in document.iter_part_measures():
        offset = offsets.get(part_id, 0)
        for note in measure.findall("note"):
            if note.find("rest") is not None:
                continue
            pitch = midi(note)
            if pitch is None:
                continue
            staff_text = (note.findtext("staff") or "1").strip() or "1"
            staff = offset + (int(staff_text) if staff_text.isdigit() else 1)
            buckets.setdefault((number, staff), []).append(pitch)
    for pitches in buckets.values():
        pitches.sort()
    return buckets


def mscx_pitches(mscx: MsxcDocument) -> dict[tuple[int, int], list[int]]:
    """``{(measure, staff): sorted pitches}`` of the imported MuseScore document."""
    buckets: dict[tuple[int, int], list[int]] = {}
    for position, staff_element in enumerate(mscx.staves(), start=1):
        staff_text = (staff_element.get("id") or "").strip()
        staff = int(staff_text) if staff_text.isdigit() else position
        for index, measure in enumerate(staff_element.findall("Measure"), start=1):
            for chord in measure.iter("Chord"):
                for note in chord.findall("Note"):
                    text = (note.findtext("pitch") or "").strip()
                    if not text.lstrip("-").isdigit():
                        continue
                    buckets.setdefault((index, staff), []).append(int(text))
    for pitches in buckets.values():
        pitches.sort()
    return buckets


def octave_shift_spans(document: Document) -> list[dict]:
    """The octave-shift spans of the MusicXML as ``{staff, start, stop, semitones}`` points.

    ``start``/``stop`` are ``(measure, beat)``; ``semitones`` is the shift the importer is expected
    to apply to ``<Note><pitch>``, negative for an 8va (the written note sits one octave lower than
    the sounding pitch it was written with).
    """
    offsets = document.part_staff_offsets()
    spans: list[dict] = []
    open_by_key: dict[tuple[int, str], dict] = {}
    for part_id, part in document.iter_parts():
        offset = offsets.get(part_id, 0)
        open_by_key.clear()
        for index, measure in enumerate(document.part_measures(part), start=1):
            onsets = direction_onsets(measure)
            divisions = document.effective_divisions(measure, part) or 1
            for direction in measure.findall("direction"):
                shift = _split_shift(direction)
                if shift is None:
                    continue
                staff_text = (direction.findtext("staff") or "1").strip() or "1"
                staff = offset + (int(staff_text) if staff_text.isdigit() else 1)
                key = (staff, (shift.get("number") or "1").strip() or "1")
                point = (index, round(onsets.get(id(direction), 0) / divisions, 4))
                if shift.get("type") == "stop":
                    span = open_by_key.pop(key, None)
                    if span is not None:
                        span["stop"] = point
                    continue
                try:
                    size = int(shift.get("size") or 8)
                except ValueError:
                    size = 8
                octaves = _SIZE_OCTAVES.get(size, 0)
                # type="down" is 8va (the print is above the staff): written = sounding - octave.
                sign = -1 if shift.get("type") == "down" else 1
                span = {"staff": staff, "start": point, "stop": None, "semitones": sign * 12 * octaves}
                spans.append(span)
                open_by_key[key] = span
    return [span for span in spans if span["stop"] is not None]


def _continuous(point: tuple[int, float], lengths: dict[int, float]) -> float:
    measure, beat = point
    span = lengths.get(measure) or 4.0
    return measure + (beat / span if span else 0.0)


def mscx_ottava_starts(mscx: MsxcDocument) -> list[tuple[int, int]]:
    """``(staff, measure)`` of every octave spanner that survived the import."""
    starts: list[tuple[int, int]] = []
    for position, staff_element in enumerate(mscx.staves(), start=1):
        staff_text = (staff_element.get("id") or "").strip()
        staff = int(staff_text) if staff_text.isdigit() else position
        for index, measure in enumerate(staff_element.findall("Measure"), start=1):
            for spanner in measure.iter("Spanner"):
                if spanner.get("type") != "Ottava":
                    continue
                if spanner.find("Ottava") is None:
                    continue
                starts.append((staff, index))
    return starts


def _lost_spans(document: Document, mscx: MsxcDocument, spans: list[dict]) -> list[tuple[int, int]]:
    """``(staff, measure)`` of brackets that are in the MusicXML but not in the import.

    A span whose start never became an ``Ottava`` spanner is a bracket the delivery does not show,
    and the note comparison below cannot see it: such a bar is only partly covered by the bracket,
    so it is skipped as unjudged rather than compared.  Measured: an 8va sharing a number with a
    nearby 8vb on the other staff is matched to that 8vb's stop and disappears.
    """
    expected: dict[tuple[int, int], int] = {}
    for span in spans:
        key = (span["staff"], span["start"][0])
        expected[key] = expected.get(key, 0) + 1
    for key in mscx_ottava_starts(mscx):
        if expected.get(key):
            expected[key] -= 1
    lost: list[tuple[int, int]] = []
    for key, count in sorted(expected.items()):
        lost.extend([key] * count)
    return lost


def _missing_span(staff: int, measure: int) -> Violation:
    return Violation(
        "octave-shift-span-missing",
        measure,
        f"staff {staff}: the octave bracket at m{measure} is in the MusicXML but no Ottava "
        "spanner survived the import",
    )


def fold_violations(
    document: Document, mscx: MsxcDocument
) -> tuple[list[Violation], list[str]]:
    """Notes MuseScore left unfolded, plus the bars this check could not judge."""
    expected = musicxml_pitches(document)
    actual = mscx_pitches(mscx)
    spans = octave_shift_spans(document)
    if not spans:
        return [], []

    violations: list[Violation] = [
        _missing_span(staff, measure) for staff, measure in _lost_spans(document, mscx, spans)
    ]

    lengths: dict[int, float] = {}
    for _part_id, part in document.iter_parts():
        for index, measure in enumerate(document.part_measures(part), start=1):
            beats, beat_type = document.effective_time_signature(measure)
            lengths[index] = beats * 4.0 / beat_type if beat_type else 4.0

    unchecked: list[str] = []
    covered: dict[tuple[int, int], int] = {}
    partial: set[tuple[int, int]] = set()
    for span in spans:
        staff = span["staff"]
        start = _continuous(span["start"], lengths)
        stop = _continuous(span["stop"], lengths)
        first = int(start) if abs(start - round(start)) < 1e-6 else int(start) + 1
        last = int(stop) if abs(stop - round(stop)) < 1e-6 else int(stop)
        for measure in range(first, last + 1):
            # A span that ends on a barline (or starts on one) does not touch the next bar.
            if stop <= measure + 1e-9 or start >= measure + 1 - 1e-9:
                continue
            key = (measure, staff)
            if start <= measure and stop >= measure + 1:
                covered[key] = covered.get(key, 0) + span["semitones"]
            else:
                partial.add(key)

    for (measure, staff), semitones in sorted(covered.items()):
        if (measure, staff) in partial:
            # Another span only covers part of this bar; the notes it does not cover would make
            # the multiset comparison wrong, so the bar is reported as unjudged instead.
            unchecked.append(f"staff {staff} m{measure}: the brackets cover only part of the bar")
            continue
        wanted = [pitch + semitones for pitch in expected.get((measure, staff), [])]
        got = actual.get((measure, staff), [])
        if not wanted and not got:
            continue
        if len(wanted) != len(got):
            unchecked.append(
                f"staff {staff} m{measure}: {len(wanted)} MusicXML note(s) vs {len(got)} in the "
                "imported score"
            )
            continue
        if wanted == got:
            continue
        deltas = sorted(b - a for a, b in zip(wanted, got))
        violations.append(
            Violation(
                "octave-shift-fold-mismatch",
                measure,
                f"staff {staff}: MuseScore did not fold the octave shift "
                f"({_describe(deltas)}); the bracket prints but the notes keep their "
                "sounding octave",
            )
        )

    for measure, staff in sorted(partial):
        if (measure, staff) not in covered:
            unchecked.append(f"staff {staff} m{measure}: the brackets cover only part of the bar")
    if not covered and not unchecked:
        unchecked.append("no bar is fully under an octave bracket; nothing was compared")
    return violations, unchecked


def _describe(deltas: list[int]) -> str:
    unique = sorted(set(deltas))
    if len(unique) == 1:
        value = unique[0]
        return f"{value:+d} semitones above where they belong on {len(deltas)} note(s)"
    return f"{len(unique)} different offsets on {len(deltas)} note(s), e.g. {deltas[0]:+d}"
