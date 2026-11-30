"""Clean up OMR junk voices and orphan tuplet modifiers that block voice merging."""

from __future__ import annotations

from fractions import Fraction

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from .xml_redundant_voices import (
    delete_voice_block,
    measure_segments,
    replace_note_with_gap,
)

_NOTE_TYPE_BEATS = {
    "maxima": Fraction(32),
    "long": Fraction(16),
    "breve": Fraction(8),
    "whole": Fraction(4),
    "half": Fraction(2),
    "quarter": Fraction(1),
    "eighth": Fraction(1, 2),
    "16th": Fraction(1, 4),
    "32nd": Fraction(1, 8),
    "64th": Fraction(1, 16),
    "128th": Fraction(1, 32),
    "256th": Fraction(1, 64),
    "512th": Fraction(1, 128),
    "1024th": Fraction(1, 256),
}


class StripOrphanTupletModifiers:
    spec = PassSpec(
        name="strip_orphan_tuplet_modifiers",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("orphan-time-modification",),
        description=(
            "strip an isolated orphan time-modification when a secondary voice note fills "
            "a forward/open gap in another voice on the same staff"
        ),
        measure="isolated orphan time-modification blocking staff voice merge",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        notes: list[str] = []
        for _part_id, part, number, measure in doc.iter_part_measures():
            divisions = doc.effective_divisions(measure, part)
            events = doc.events(measure, divisions)
            if not events:
                continue
            by_staff_voice: dict[tuple[str, str], list] = {}
            by_staff: dict[str, list] = {}
            for event in events:
                by_staff_voice.setdefault((event.staff, event.voice), []).append(event)
                by_staff.setdefault(event.staff, []).append(event)

            forwards_by_staff = _forwards_by_staff(measure, divisions)
            for (staff, voice), voice_events in sorted(by_staff_voice.items()):
                if len({e.voice for e in by_staff[staff]}) < 2:
                    continue
                if any(e.element.find("notations/tuplet") is not None for e in voice_events):
                    continue
                pitched_groups = _group_pitched_onsets(voice_events)
                tm_groups = [
                    group
                    for group in pitched_groups
                    if any(ev.element.find("time-modification") is not None for ev in group)
                ]
                if len(tm_groups) != 1:
                    continue
                group = tm_groups[0]
                base = group[0]
                mod = base.element.find("time-modification")
                if mod is None:
                    continue
                actual = _int_text(mod, "actual-notes")
                normal = _int_text(mod, "normal-notes")
                if not actual or not normal or actual == normal:
                    continue
                nominal = _nominal_beats(base.element)
                if nominal is None:
                    continue
                nominal_float = float(nominal)
                if abs(base.duration - nominal_float) < 1e-6:
                    continue
                other_pitched = [
                    ev
                    for ev in by_staff[staff]
                    if ev.voice != voice and not ev.rest
                ]
                if not other_pitched:
                    continue
                onset = base.onset
                if any(
                    ev.onset <= onset + 1e-6 and ev.end > onset + 1e-6
                    for ev in other_pitched
                ):
                    continue
                if any(
                    onset + 1e-6 < ev.onset < onset + nominal_float - 1e-6
                    for ev in other_pitched
                ):
                    continue
                has_matching_forward = any(
                    f_start <= onset + 1e-6 and f_end >= onset + nominal_float - 1e-6
                    for f_voice, f_start, f_end in forwards_by_staff.get(staff, [])
                    if f_voice != voice
                )
                if not has_matching_forward:
                    continue

                new_ticks = int(round(divisions * nominal_float))
                old_ticks = int(round(divisions * base.duration))
                delta = new_ticks - old_ticks
                for ev in group:
                    el = ev.element
                    for tm in list(el.findall("time-modification")):
                        el.remove(tm)
                    dur_el = el.find("duration")
                    if dur_el is not None:
                        dur_el.text = str(new_ticks)
                _adjust_following_padding_rest(measure, base.element, staff, voice, delta)
                changed += 1
                notes.append(
                    f"m{number} staff {staff} voice {voice}: stripped orphan {actual}:{normal} "
                    f"time-modification at beat {onset:g} ({old_ticks}->{new_ticks} ticks)"
                )
        return PassResult(changed=changed, notes=notes)


class DropJunkVoices:
    spec = PassSpec(
        name="drop_junk_voices",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("junk-voices",),
        description=(
            "drop OMR junk voices containing a whole-measure rest plus stray notes or "
            "overfull rest padding exceeding the bar"
        ),
        measure="junk voices with measure rests or overfull rest padding plus isolated notes",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        notes: list[str] = []
        for _part_id, part, number, measure in doc.iter_part_measures():
            divisions = doc.effective_divisions(measure, part)
            meter = doc.effective_time_signature(measure, part)
            bar = meter[0] * 4.0 / meter[1]
            events = doc.events(measure, divisions)
            if not events:
                continue
            by_staff_voice: dict[tuple[str, str], list] = {}
            by_staff_pitched: dict[str, set[str]] = {}
            for event in events:
                by_staff_voice.setdefault((event.staff, event.voice), []).append(event)
                if not event.rest:
                    by_staff_pitched.setdefault(event.staff, set()).add(event.voice)

            for (staff, voice), voice_events in sorted(by_staff_voice.items()):
                other_pitched_voices = by_staff_pitched.get(staff, set()) - {voice}
                if not other_pitched_voices:
                    continue
                pitched = [e for e in voice_events if not e.rest]
                rests = [e for e in voice_events if e.rest]
                if not rests:
                    continue
                pitched_onsets = _group_pitched_onsets(voice_events)
                if not pitched_onsets or len(pitched_onsets) > 2:
                    continue
                has_measure_rest = any(
                    (rest_el := e.element.find("rest")) is not None
                    and rest_el.get("measure") == "yes"
                    for e in rests
                )
                total_duration = sum(e.duration for e in voice_events if not e.chord)
                rest_duration = sum(e.duration for e in rests if not e.chord)
                is_junk = (
                    (has_measure_rest and total_duration > bar + 1e-6)
                    or (
                        total_duration >= bar * 1.5 - 1e-6
                        and rest_duration >= bar - 1e-6
                        and not _fills_other_voice_gap(events, staff, voice, pitched_onsets)
                    )
                )
                if not is_junk:
                    continue
                dropped_pitches = [
                    _pitch_label(ev.element)
                    for ev in pitched
                ]
                if _remove_voice_events(measure, staff, voice, voice_events):
                    changed += 1
                    notes.append(
                        f"m{number} staff {staff} voice {voice}: dropped junk voice "
                        f"({total_duration:g} beats > {bar:g}; notes: {', '.join(dropped_pitches)})"
                    )
        return PassResult(changed=changed, notes=notes)


def _forwards_by_staff(measure, divisions: float) -> dict[str, list[tuple[str, float, float]]]:
    out: dict[str, list[tuple[str, float, float]]] = {}
    cursor = 0
    for child in measure:
        if child.tag == "backup":
            cursor -= int(child.findtext("duration") or 0)
        elif child.tag == "forward":
            dur = int(child.findtext("duration") or 0)
            staff = child.findtext("staff") or "1"
            voice = child.findtext("voice") or "1"
            out.setdefault(staff, []).append((voice, cursor / divisions, (cursor + dur) / divisions))
            cursor += dur
        elif child.tag == "note" and child.find("chord") is None:
            cursor += int(child.findtext("duration") or 0)
    return out


def _group_pitched_onsets(voice_events: list) -> list[list]:
    groups: list[list] = []
    for ev in voice_events:
        if ev.rest:
            continue
        if ev.chord and groups and abs(groups[-1][0].onset - ev.onset) < 1e-6:
            groups[-1].append(ev)
        else:
            groups.append([ev])
    return groups


def _int_text(element, tag: str) -> int | None:
    text = element.findtext(tag)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _nominal_beats(note) -> Fraction | None:
    note_type = (note.findtext("type") or "").strip()
    base = _NOTE_TYPE_BEATS.get(note_type)
    if base is None:
        return None
    dots = len(note.findall("dot"))
    return base * (Fraction(2) - Fraction(1, 2**dots))


def _adjust_following_padding_rest(
    measure, anchor_note, staff: str, voice: str, delta: int
) -> None:
    """Keep the voice's cursor balanced if an untimed padding rest follows the modified note."""
    if delta == 0:
        return
    children = list(measure)
    try:
        start = children.index(anchor_note) + 1
    except ValueError:
        return
    for child in children[start:]:
        if child.tag == "backup":
            break
        if child.tag != "note":
            continue
        if (child.findtext("staff") or "1") != staff or (child.findtext("voice") or "1") != voice:
            continue
        if (
            child.find("rest") is not None
            and child.find("type") is None
            and child.find("duration") is not None
        ):
            dur_el = child.find("duration")
            try:
                old_rest = int(dur_el.text or 0)
            except ValueError:
                return
            new_rest = old_rest - delta
            if new_rest <= 0:
                measure.remove(child)
            else:
                dur_el.text = str(new_rest)
            return
        if child.find("chord") is None:
            return


def _fills_other_voice_gap(all_events: list, staff: str, voice: str, pitched_onsets: list[list]) -> bool:
    others = [ev for ev in all_events if ev.staff == staff and ev.voice != voice and not ev.rest]
    if not others:
        return False
    for group in pitched_onsets:
        onset = group[0].onset
        covered = any(ev.onset <= onset + 1e-6 and ev.end > onset + 1e-6 for ev in others)
        if not covered:
            return True
    return False


def _pitch_label(note) -> str:
    step = note.findtext("pitch/step")
    octave = note.findtext("pitch/octave")
    if not step or not octave:
        return "note"
    alter_text = note.findtext("pitch/alter") or "0"
    try:
        alter = int(float(alter_text))
    except ValueError:
        alter = 0
    acc = "#" * alter if alter > 0 else ("b" * -alter if alter < 0 else "")
    return f"{step}{acc}{octave}"


def _remove_voice_events(measure, staff: str, voice: str, events: list) -> bool:
    """Delete the junk voice, keeping every other staff/voice onset exactly where it was.

    A block that holds only the junk voice is deleted whole (shared cursor surgery in
    :mod:`scorepipe.passes.xml_redundant_voices`, which also refuses a block that carries another
    voice's notes).  When the block is shared with other staves, only the junk voice's notes go and
    each base note leaves a ``<forward>`` of its own length behind, so nothing else moves.

    Blocks are collected first and deleted from the last one backwards, so the child indices of the
    earlier blocks stay valid while the measure changes.
    """
    elements = {id(event.element) for event in events}
    children = list(measure)
    blocks = []
    for start, end in measure_segments(measure):
        segment = children[start:end]
        matching = [child for child in segment if child.tag == "note" and id(child) in elements]
        if not matching:
            continue
        mixed = [
            child
            for child in segment
            if child.tag == "note"
            and ((child.findtext("staff") or "1") != staff or (child.findtext("voice") or "1") != voice)
        ]
        blocks.append((start, end, matching, bool(mixed)))
    removed_any = False
    for start, end, matching, mixed in reversed(blocks):
        if mixed:
            for child in matching:
                replace_note_with_gap(measure, child)
                removed_any = True
        elif delete_voice_block(measure, start, end, elements):
            removed_any = True
    return removed_any


STRIP_ORPHAN_TUPLET_MODIFIERS = StripOrphanTupletModifiers()
DROP_JUNK_VOICES = DropJunkVoices()
