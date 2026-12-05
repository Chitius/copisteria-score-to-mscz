"""Normalize the written type of every member of one chord.

OMR can write a chord whose members disagree on ``<type>``/``<dot>`` while carrying a single
``<duration>`` -- an eighth head beside a 32nd member, or a dotted member beside an undotted one.
The bar still sounds the same, but MuseScore draws the chord with mixed flags and the bar's written
length stops reconciling with what the notes say at import time (``chord-member-mismatch``).

This patch sets one written ``note_type``/``dots`` on all members of the chord at an anchor.  It
never retimes: a member whose ``<duration>`` would change is refused with both numbers in the
message, so a mistyped anchor or the wrong note value cannot silently move a note.

``voice`` is optional.  A patch may instead carry ``pitches`` (the chord's written spellings, e.g.
``["F#3", "C#3"]``): the anchor is then resolved by onset + pitch set, so a page whose voices are
renumbered between patch validation and application still applies the patch to the right chord.
"""

from __future__ import annotations

from fractions import Fraction

from ..core.document import Document
from ..core.note_values import dot_multiplier
from .common import (
    NOTE_TYPE_BEATS,
    _pitch_name,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_evidence,
    set_written_type,
)

#: Two beats closer than this are the same onset; anything wider risks normalizing the wrong chord.
ONSET_TOLERANCE = 0.01


def _wanted_pitches(patch: dict) -> list[str]:
    return [str(pitch).strip() for pitch in patch.get("pitches") or []]


def _resolve_members(doc: Document, part, patch: dict) -> tuple[list, float, float]:
    """The events of the chord at the anchor, its measure divisions, and the nearest onset.

    With ``pitches`` the events are filtered to that written set, which is what makes the anchor
    independent of the voice numbering the structural passes may have rewritten in the meantime.
    """
    measure = doc.part_measures(part)[patch["measure"] - 1]
    divisions = doc.effective_divisions(measure, part)
    staff = str(patch["staff"])
    voice = patch.get("voice")
    events = [
        event
        for event in doc.events(measure, divisions)
        if not event.rest and event.staff == staff and (voice is None or event.voice == voice)
    ]
    beat = float(patch["beat"])
    nearest = min((abs(event.onset - beat) for event in events), default=None)
    chosen = [event for event in events if abs(event.onset - beat) <= ONSET_TOLERANCE]
    wanted = _wanted_pitches(patch)
    if wanted:
        chosen = [event for event in chosen if _pitch_name(event.element) in wanted]
    return chosen, divisions, nearest if nearest is not None else -1.0


def _expected_ticks(note, note_type: str, dots: int, divisions: float) -> Fraction:
    """The ``<duration>`` a note of this written value must carry at this resolution."""
    nominal = Fraction(str(NOTE_TYPE_BEATS[note_type])) * dot_multiplier(dots)
    modification = note.find("time-modification")
    if modification is not None:
        try:
            actual = int(modification.findtext("actual-notes") or 0)
            normal = int(modification.findtext("normal-notes") or 0)
        except (TypeError, ValueError):
            actual = normal = 0
        if actual > 0 and normal > 0:
            nominal = nominal * normal / actual
    return Fraction(str(divisions)) * nominal


def _validate_chord(patch: dict, doc: Document | None, prefix: str) -> list[str]:
    problems: list[str] = []
    problems.extend(_validate_acceptance(patch, prefix, op="chord-normalize", always=True))
    problems.extend(_validate_evidence(patch, prefix))
    note_type = patch.get("note_type")
    if note_type not in NOTE_TYPE_BEATS:
        problems.append(f"{prefix}: note_type must be one of {sorted(NOTE_TYPE_BEATS)}")
    dots = patch.get("dots", 0)
    if isinstance(dots, bool) or not isinstance(dots, int) or not 0 <= dots <= 4:
        problems.append(f"{prefix}: dots must be an integer 0..4")
    beat = patch.get("beat")
    if isinstance(beat, bool) or not isinstance(beat, (int, float)) or beat < 0:
        problems.append(f"{prefix}: beat must be non-negative")
    if "voice" in patch and (not isinstance(patch["voice"], str) or not patch["voice"]):
        problems.append(f"{prefix}: voice must be a non-empty string")
    pitches = patch.get("pitches")
    if pitches is not None and (
        not isinstance(pitches, list)
        or len(pitches) < 2
        or any(not isinstance(item, str) or not item.strip() for item in pitches)
    ):
        problems.append(
            f"{prefix}: pitches must be a list of at least two written pitch names (e.g. ['F#3', 'C#3'])"
        )

    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    if problems or doc is None or part is None:
        return problems
    measure_count = len(doc.part_measures(part))
    if not _positive_integer(patch.get("measure")):
        problems.append(f"{prefix}: measure must be a positive integer")
        return problems
    if patch["measure"] > measure_count:
        problems.append(f"{prefix}: measure exceeds {measure_count}")
        return problems
    if not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
        return problems

    members, divisions, nearest = _resolve_members(doc, part, patch)
    if not members:
        where = (
            f"the nearest onset on that staff is {nearest:.3f} beats away"
            if nearest >= 0
            else "that staff has no pitched note at all"
        )
        problems.append(
            f"{prefix}: no chord at m{patch['measure']} beat {float(beat):g} staff {patch['staff']} "
            f"({where}); anchor the patch on a real onset"
        )
        return problems
    wanted = _wanted_pitches(patch)
    if wanted:
        found = {_pitch_name(event.element) for event in members}
        missing = [pitch for pitch in wanted if pitch not in found]
        if missing:
            problems.append(
                f"{prefix}: no note with pitch(es) {', '.join(missing)} starts at that anchor; "
                "pitches must be spelled the way the score writes them"
            )
            return problems
    elif len(members) < 2:
        problems.append(
            f"{prefix}: only one note starts at that anchor; chord-normalize needs at least two"
        )
        return problems
    for event in members:
        note = event.element
        expected = _expected_ticks(note, note_type, dots, divisions)
        if expected.denominator != 1:
            problems.append(f"{prefix}: {note_type} does not fit this resolution ({expected} ticks)")
            continue
        current = note.findtext("duration")
        try:
            ticks = int(current or "")
        except ValueError:
            problems.append(f"{prefix}: a chord member has no integer <duration>")
            continue
        if ticks != int(expected):
            problems.append(
                f"{prefix}: a member carries <duration>{ticks}</duration> but as {note_type}"
                f"{'.' * dots} it would be {int(expected)} ticks; this patch never retimes, so "
                "pick the note value that bar already uses"
            )
    return problems


def _apply_chord(doc: Document, part_id: str, part, patch: dict) -> int:
    members, _divisions, _nearest = _resolve_members(doc, part, patch)
    dots = int(patch.get("dots") or 0)
    for event in members:
        set_written_type(event.element, patch["note_type"], dots)
    return len(members)


def _verify_chord(doc: Document, patch: dict, prefix: str) -> list[str]:
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    measure_count = len(doc.part_measures(part))
    if not isinstance(patch.get("measure"), int) or not 1 <= patch["measure"] <= measure_count:
        return [f"{prefix}: measure missing after pipeline"]
    members, _divisions, _nearest = _resolve_members(doc, part, patch)
    if not members:
        return [f"{prefix}: no chord at the anchor after pipeline"]
    wanted = _wanted_pitches(patch)
    if wanted:
        found = {_pitch_name(event.element) for event in members}
        missing = [pitch for pitch in wanted if pitch not in found]
        if missing:
            return [f"{prefix}: pitch(es) {', '.join(missing)} missing from the chord after pipeline"]
    dots = int(patch.get("dots") or 0)
    for event in members:
        note = event.element
        found_type = note.findtext("type")
        found_dots = len(note.findall("dot"))
        if found_type != patch["note_type"] or found_dots != dots:
            return [
                f"{prefix}: a member still reads {found_type or 'no type'}"
                f"{'.' * found_dots} instead of {patch['note_type']}{'.' * dots}"
            ]
    return []
