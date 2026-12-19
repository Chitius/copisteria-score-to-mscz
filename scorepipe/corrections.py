"""Constrained corrections: apply human-accepted pitch/octave/duration fixes at unique anchors."""

from __future__ import annotations

import copy
import json
import math
import re
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree

from .core.document import Document
from .core.note_values import set_written_type
from .notation_patches.common import (
    NOTE_TYPE_BEATS,
    _pitch_name,
    _positive_integer,
    _resolve_patch_part,
)

CORRECTION_KINDS = {
    "pitch",
    "octave",
    "duration",
    "delete",
    "add",
    "measure-replace",
    "span-replace",
}
_PITCH_RE = re.compile(r"^([A-Ga-g])(#{1,2}|b{1,2})?(-?\d+)$")
_DURATION_RE = re.compile(r"^([A-Za-z0-9]+)(\.*)$")
_TUPLET_RE = re.compile(r"^(\d+)\s*:\s*(\d+)$")
_VALID_ACCIDENTALS = {"sharp", "flat", "natural", "double-sharp", "flat-flat"}
_VALID_TIES = {"start", "stop", "both"}
_MAX_DIVISIONS = 20160
_ACCIDENTAL_TEXT = {
    -2: "flat-flat",
    -1: "flat",
    0: None,
    1: "sharp",
    2: "double-sharp",
}

#: MusicXML ``<note>`` children that must follow ``<accidental>``.
#:
#: ``<accidental>`` sits after ``<type>``/``<dot>`` and before the tail group; appending it with
#: ``SubElement`` writes a note that a schema-validating reader rejects (measured against the
#: bundled MusicXML XSD): ``Element 'accidental': This element is not expected. Expected is one of
#: ( beam, notations, lyric, play, listen )``.  OMR notes normally carry ``<staff>``, so the
#: appended form was the common case, not an edge case.
_NOTE_AFTER_ACCIDENTAL = frozenset(
    {
        "time-modification",
        "stem",
        "notehead",
        "notehead-text",
        "staff",
        "beam",
        "notations",
        "lyric",
        "play",
        "listen",
    }
)

#: MusicXML ``<note>`` children that follow ``<duration>`` (used when a note lost that element).
_NOTE_AFTER_DURATION = frozenset(
    {
        "tie",
        "instrument",
        "footnote",
        "level",
        "voice",
        "type",
        "dot",
        "accidental",
        "time-modification",
        "stem",
        "notehead",
        "notehead-text",
        "staff",
        "beam",
        "notations",
        "lyric",
        "play",
        "listen",
    }
)

#: Cursor children the rebuild re-emits itself; the originals must be dropped, never preserved.
_CURSOR_TAGS = frozenset({"backup", "forward"})


def _place_note_child(
    note: ElementTree.Element, element: ElementTree.Element, following: frozenset[str]
) -> None:
    """Move or insert ``element`` so it precedes every ``<note>`` child tagged in ``following``."""
    if element in list(note):
        note.remove(element)
    index = len(note)
    for position, child in enumerate(list(note)):
        if child.tag in following:
            index = position
            break
    note.insert(index, element)


def _set_accidental(note: ElementTree.Element, text: str | None) -> None:
    """Write ``<accidental>`` in MusicXML element order, or drop it when ``text`` is ``None``."""
    element = note.find("accidental")
    if text is None:
        if element is not None:
            note.remove(element)
        return
    if element is None:
        element = ElementTree.Element("accidental")
    element.text = text
    _place_note_child(note, element, _NOTE_AFTER_ACCIDENTAL)


def _ensure_duration(note: ElementTree.Element) -> ElementTree.Element:
    """The note's ``<duration>``, inserted in MusicXML order when it is missing."""
    element = note.find("duration")
    if element is None:
        element = ElementTree.Element("duration")
        _place_note_child(note, element, _NOTE_AFTER_DURATION)
    return element


def load_corrections(path: str | Path) -> tuple[list[dict], dict | None]:
    """Load corrections from either a list file or a facts/envelope object."""
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(payload, list):
        return payload, None
    if isinstance(payload, dict):
        items = payload.get("corrections")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise ValueError("corrections field must be a JSON array")
        return items, payload
    raise ValueError("corrections file must be a JSON array or object")


def save_corrections(path: str | Path, corrections: list[dict], envelope: dict | None = None) -> None:
    if envelope is not None:
        updated = dict(envelope)
        updated["corrections"] = corrections
        data = updated
    else:
        data = corrections
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _parse_pitch(value) -> tuple[str, int, int] | None:
    if not isinstance(value, str):
        return None
    match = _PITCH_RE.match(value.strip())
    if not match:
        return None
    step = match.group(1).upper()
    acc = match.group(2) or ""
    alter = acc.count("#") - acc.count("b")
    octave = int(match.group(3))
    return step, alter, octave


def _format_pitch(step: str, alter: int, octave: int) -> str:
    if alter > 0:
        acc = "#" * alter
    elif alter < 0:
        acc = "b" * -alter
    else:
        acc = ""
    return f"{step}{acc}{octave}"


def _parse_duration(value) -> tuple[str, int, Fraction] | None:
    if not isinstance(value, str):
        return None
    match = _DURATION_RE.match(value.strip().lower())
    if not match:
        return None
    note_type = match.group(1)
    dots = len(match.group(2))
    base = NOTE_TYPE_BEATS.get(note_type)
    if base is None:
        return None
    multiplier = Fraction(2) - Fraction(1, 2**dots)
    return note_type, dots, base * multiplier


def _parse_tuplet(value) -> tuple[int, int] | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    match = _TUPLET_RE.match(value.strip())
    if not match:
        return None
    actual, normal = int(match.group(1)), int(match.group(2))
    if actual < 2 or normal < 1:
        return None
    return actual, normal


def _event_quarters(event: dict, expected_quarters: Fraction) -> Fraction | None:
    if event.get("grace"):
        return Fraction(0)
    raw_dur = event.get("duration")
    if isinstance(raw_dur, str) and raw_dur.strip().lower() == "measure":
        if not event.get("rest"):
            return None
        return expected_quarters
    parsed = _parse_duration(raw_dur)
    if parsed is None:
        return None
    quarters = parsed[2]
    if event.get("tuplet") is not None:
        ratio = _parse_tuplet(event.get("tuplet"))
        if ratio is None:
            return None
        quarters = quarters * Fraction(ratio[1], ratio[0])
    return quarters


def _validate_measure_replace_spec(
    correction: dict,
    prefix: str,
    doc: Document | None,
    part: ElementTree.Element | None,
) -> list[str]:
    """Validate structured voices/events and enforce exact beat conservation."""
    problems: list[str] = []
    if correction.get("from") is not None or correction.get("to") is not None:
        problems.append(f"{prefix}: measure-replace uses voices, not from/to")
    voices = correction.get("voices")
    if not isinstance(voices, list) or not voices:
        problems.append(f"{prefix}: measure-replace requires a non-empty voices array")
        return problems

    expected_quarters: Fraction | None = None
    old_divisions: int | None = None
    if doc is not None and part is not None:
        measures = doc.part_measures(part)
        m_num = correction.get("measure")
        if _positive_integer(m_num) and 1 <= m_num <= len(measures):
            measure_el = measures[m_num - 1]
            beats, beat_type = doc.effective_time_signature(measure_el, part)
            if beats > 0 and beat_type > 0:
                expected_quarters = Fraction(int(round(beats)) * 4, int(round(beat_type)))
            old_divisions = max(1, int(round(doc.effective_divisions(measure_el, part))))

    seen_voices: set[str] = set()
    needed_denoms: list[int] = []
    for v_idx, v_obj in enumerate(voices):
        v_pref = f"{prefix}.voices[{v_idx}]"
        if not isinstance(v_obj, dict):
            problems.append(f"{v_pref}: must be an object")
            continue
        vid = v_obj.get("voice")
        if isinstance(vid, bool) or not isinstance(vid, (int, str)) or not str(vid).strip():
            problems.append(f"{v_pref}: voice must be a positive integer or non-empty string")
            continue
        vid_str = str(vid).strip()
        if vid_str in seen_voices:
            problems.append(f"{v_pref}: duplicate voice {vid_str!r}")
        seen_voices.add(vid_str)
        events = v_obj.get("events")
        if not isinstance(events, list) or not events:
            problems.append(f"{v_pref}: events must be a non-empty array")
            continue

        voice_total = Fraction(0)
        voice_valid = True
        for e_idx, ev in enumerate(events):
            e_pref = f"{v_pref}.events[{e_idx}]"
            if not isinstance(ev, dict):
                problems.append(f"{e_pref}: must be an object")
                voice_valid = False
                continue
            is_rest = bool(ev.get("rest"))
            has_pitch = ev.get("pitch") is not None
            has_pitches = ev.get("pitches") is not None
            modes = int(is_rest) + int(has_pitch) + int(has_pitches)
            if modes != 1:
                problems.append(f"{e_pref}: specify exactly one of rest=true, pitch, or pitches")
                voice_valid = False
            elif has_pitch and _parse_pitch(ev.get("pitch")) is None:
                problems.append(f"{e_pref}: invalid pitch {ev.get('pitch')!r}")
                voice_valid = False
            elif has_pitches:
                plist = ev.get("pitches")
                if not isinstance(plist, list) or not plist or any(_parse_pitch(p) is None for p in plist):
                    problems.append(f"{e_pref}: pitches must be a non-empty array of valid pitches")
                    voice_valid = False
            if ev.get("tuplet") is not None and _parse_tuplet(ev.get("tuplet")) is None:
                problems.append(f"{e_pref}: tuplet must be 'actual:normal' like '5:4'")
                voice_valid = False
            if ev.get("accidental") is not None and ev.get("accidental") not in _VALID_ACCIDENTALS:
                problems.append(f"{e_pref}: unsupported accidental {ev.get('accidental')!r}")
                voice_valid = False
            if ev.get("tie") is not None and ev.get("tie") not in _VALID_TIES:
                problems.append(f"{e_pref}: tie must be start/stop/both")
                voice_valid = False

            raw_dur = ev.get("duration")
            if ev.get("grace"):
                if raw_dur is not None and _parse_duration(raw_dur) is None:
                    problems.append(f"{e_pref}: invalid grace duration {raw_dur!r}")
                    voice_valid = False
            elif isinstance(raw_dur, str) and raw_dur.strip().lower() == "measure":
                if not is_rest:
                    problems.append(f"{e_pref}: duration='measure' is only valid for rests")
                    voice_valid = False
                elif expected_quarters is not None:
                    voice_total += expected_quarters
                    needed_denoms.append(expected_quarters.denominator)
            else:
                q = _event_quarters(ev, expected_quarters or Fraction(4))
                if q is None or q <= 0:
                    problems.append(f"{e_pref}: invalid duration {raw_dur!r}")
                    voice_valid = False
                else:
                    voice_total += q
                    needed_denoms.append(q.denominator)

        if voice_valid and expected_quarters is not None and not correction.get("allow_incomplete"):
            if voice_total != expected_quarters:
                diff = voice_total - expected_quarters
                diff_str = f"+{diff}" if diff > 0 else str(diff)
                problems.append(
                    f"{v_pref}: voice {vid_str!r} totals {voice_total} quarter(s), "
                    f"expected {expected_quarters} (diff {diff_str})"
                )

    if old_divisions is not None and needed_denoms and not problems:
        factor = 1
        for denom in needed_denoms:
            tick_frac = Fraction(old_divisions * factor, denom)
            if tick_frac.denominator != 1:
                factor *= tick_frac.denominator
        if old_divisions * factor > _MAX_DIVISIONS:
            problems.append(
                f"{prefix}: required divisions {old_divisions * factor} exceeds limit {_MAX_DIVISIONS}"
            )
    return problems


def _required_divisions_factor(
    voices: list[dict], old_divisions: int, expected_quarters: Fraction
) -> int:
    factor = 1
    for v_obj in voices:
        for ev in v_obj.get("events") or []:
            q = _event_quarters(ev, expected_quarters)
            if q is None or q == 0:
                continue
            ticks = q * old_divisions * factor
            if ticks.denominator != 1:
                factor *= ticks.denominator
    return factor


def _scale_divisions_text(element: ElementTree.Element | None, factor: int) -> None:
    """Multiply one divisions-valued ``<offset>``/``<duration>`` in place, ignoring unparsable text."""
    if element is None or not element.text:
        return
    try:
        element.text = str(int(element.text.strip()) * factor)
    except ValueError:
        return


def _scale_measure_divisions(
    doc: Document,
    part: ElementTree.Element,
    measure_idx: int,
    old_divisions: int,
    factor: int,
) -> int:
    """Multiply local ``measure`` divisions by ``factor`` while preserving subsequent measures."""
    if factor <= 1:
        return old_divisions
    measures = doc.part_measures(part)
    measure = measures[measure_idx]
    new_divisions = old_divisions * factor

    for child in measure:
        if child.tag in ("note", "backup", "forward"):
            _scale_divisions_text(child.find("duration"), factor)
        elif child.tag == "direction":
            _scale_divisions_text(child.find("offset"), factor)
        elif child.tag == "figured-bass":
            # A figure's own ``<duration>`` is written in divisions as well; leaving it unscaled made
            # it last ``factor`` times too long after a grid bump.
            _scale_divisions_text(child.find("duration"), factor)
        elif child.tag == "harmony":
            _scale_divisions_text(child.find("offset"), factor)

    attrs = measure.find("attributes")
    if attrs is None:
        attrs = ElementTree.Element("attributes")
        measure.insert(0, attrs)
    div_el = attrs.find("divisions")
    if div_el is None:
        div_el = ElementTree.Element("divisions")
        attrs.insert(0, div_el)
    div_el.text = str(new_divisions)

    if measure_idx + 1 < len(measures):
        next_measure = measures[measure_idx + 1]
        if next_measure.find("attributes/divisions") is None:
            next_attrs = next_measure.find("attributes")
            if next_attrs is None:
                next_attrs = ElementTree.Element("attributes")
                next_measure.insert(0, next_attrs)
            next_div = ElementTree.Element("divisions")
            next_div.text = str(old_divisions)
            next_attrs.insert(0, next_div)

    doc.invalidate()
    return new_divisions


def _build_voice_notes(
    voice_spec: dict,
    *,
    staff: str,
    divisions: int,
    expected_quarters: Fraction,
) -> tuple[list[ElementTree.Element], int]:
    """Compile one structured voice into MusicXML ``<note>`` elements and total tick length."""
    voice_id = str(voice_spec["voice"]).strip()
    events = list(voice_spec["events"])
    elements: list[ElementTree.Element] = []
    total_ticks = 0

    for idx, ev in enumerate(events):
        is_grace = bool(ev.get("grace"))
        is_rest = bool(ev.get("rest"))
        tuplet_ratio = _parse_tuplet(ev.get("tuplet"))
        raw_dur = ev.get("duration")
        is_measure_rest = is_rest and isinstance(raw_dur, str) and raw_dur.strip().lower() == "measure"

        if is_grace:
            ticks = 0
            parsed_dur = _parse_duration(raw_dur) if raw_dur else ("eighth", 0, Fraction(1, 2))
        else:
            quarters = _event_quarters(ev, expected_quarters)
            if quarters is None:
                raise ValueError(
                    f"event duration {raw_dur!r} is not a readable note value; validate the correction first"
                )
            ticks_frac = quarters * divisions
            if ticks_frac.denominator != 1:
                raise ValueError(
                    f"event duration {raw_dur!r} does not fit the {divisions}-division grid; "
                    "the required divisions factor has to be applied first"
                )
            ticks = int(ticks_frac)
            parsed_dur = None if is_measure_rest else _parse_duration(raw_dur)

        # Infer tuplet start/stop from contiguous equal-ratio runs unless explicitly flagged.
        tuplet_start = bool(ev.get("tuplet_start"))
        tuplet_stop = bool(ev.get("tuplet_stop"))
        if tuplet_ratio is not None and not is_grace:
            prev_ratio = _parse_tuplet(events[idx - 1].get("tuplet")) if idx > 0 else None
            prev_stopped = bool(events[idx - 1].get("tuplet_stop")) if idx > 0 else False
            next_ratio = _parse_tuplet(events[idx + 1].get("tuplet")) if idx + 1 < len(events) else None
            next_started = bool(events[idx + 1].get("tuplet_start")) if idx + 1 < len(events) else False
            if prev_ratio != tuplet_ratio or prev_stopped:
                tuplet_start = True
            if next_ratio != tuplet_ratio or next_started:
                tuplet_stop = True

        if is_rest:
            note = ElementTree.Element("note")
            rest_el = ElementTree.SubElement(note, "rest")
            if is_measure_rest:
                rest_el.set("measure", "yes")
            ElementTree.SubElement(note, "duration").text = str(ticks)
            ElementTree.SubElement(note, "voice").text = voice_id
            if parsed_dur is not None:
                ElementTree.SubElement(note, "type").text = parsed_dur[0]
                for _ in range(parsed_dur[1]):
                    ElementTree.SubElement(note, "dot")
            if tuplet_ratio is not None:
                tm = ElementTree.SubElement(note, "time-modification")
                ElementTree.SubElement(tm, "actual-notes").text = str(tuplet_ratio[0])
                ElementTree.SubElement(tm, "normal-notes").text = str(tuplet_ratio[1])
            ElementTree.SubElement(note, "staff").text = staff
            if tuplet_start or tuplet_stop:
                notations = ElementTree.SubElement(note, "notations")
                if tuplet_start:
                    ElementTree.SubElement(notations, "tuplet", {"type": "start", "number": "1"})
                if tuplet_stop:
                    ElementTree.SubElement(notations, "tuplet", {"type": "stop", "number": "1"})
            elements.append(note)
            total_ticks += ticks
            continue

        pitches = list(ev["pitches"]) if ev.get("pitches") is not None else [ev["pitch"]]
        tie_mode = ev.get("tie")
        acc_text = ev.get("accidental")
        for p_idx, pitch_str in enumerate(pitches):
            parsed_pitch = _parse_pitch(pitch_str)
            if parsed_pitch is None:
                raise ValueError(f"invalid pitch {pitch_str!r}; validate the correction first")
            note = ElementTree.Element("note")
            if is_grace:
                ElementTree.SubElement(note, "grace")
            if p_idx > 0:
                ElementTree.SubElement(note, "chord")
            pitch_el = ElementTree.SubElement(note, "pitch")
            ElementTree.SubElement(pitch_el, "step").text = parsed_pitch[0]
            if parsed_pitch[1]:
                ElementTree.SubElement(pitch_el, "alter").text = str(parsed_pitch[1])
            ElementTree.SubElement(pitch_el, "octave").text = str(parsed_pitch[2])
            if not is_grace:
                ElementTree.SubElement(note, "duration").text = str(ticks)
            if tie_mode in ("stop", "both"):
                ElementTree.SubElement(note, "tie", {"type": "stop"})
            if tie_mode in ("start", "both"):
                ElementTree.SubElement(note, "tie", {"type": "start"})
            ElementTree.SubElement(note, "voice").text = voice_id
            if parsed_dur is not None:
                ElementTree.SubElement(note, "type").text = parsed_dur[0]
                for _ in range(parsed_dur[1]):
                    ElementTree.SubElement(note, "dot")
            if acc_text and p_idx == 0:
                ElementTree.SubElement(note, "accidental").text = acc_text
            if tuplet_ratio is not None and not is_grace:
                tm = ElementTree.SubElement(note, "time-modification")
                ElementTree.SubElement(tm, "actual-notes").text = str(tuplet_ratio[0])
                ElementTree.SubElement(tm, "normal-notes").text = str(tuplet_ratio[1])
            ElementTree.SubElement(note, "staff").text = staff
            need_notations = bool(tie_mode) or (p_idx == 0 and (tuplet_start or tuplet_stop))
            if need_notations:
                notations = ElementTree.SubElement(note, "notations")
                if tie_mode in ("stop", "both"):
                    ElementTree.SubElement(notations, "tied", {"type": "stop"})
                if tie_mode in ("start", "both"):
                    ElementTree.SubElement(notations, "tied", {"type": "start"})
                if p_idx == 0 and tuplet_start:
                    ElementTree.SubElement(notations, "tuplet", {"type": "start", "number": "1"})
                if p_idx == 0 and tuplet_stop:
                    ElementTree.SubElement(notations, "tuplet", {"type": "stop", "number": "1"})
            elements.append(note)
        total_ticks += ticks

    return elements, total_ticks


def _apply_measure_replace(
    doc: Document,
    part: ElementTree.Element,
    correction: dict,
) -> None:
    """Replace all note/rest voices on one target staff of one measure, preserving sibling staves."""
    measure_idx = int(correction["measure"]) - 1
    measures = doc.part_measures(part)
    measure = measures[measure_idx]
    target_staff = str(correction["staff"])
    beats, beat_type = doc.effective_time_signature(measure, part)
    expected_quarters = Fraction(int(round(beats)) * 4, int(round(beat_type)))
    old_divisions = max(1, int(round(doc.effective_divisions(measure, part))))

    factor = _required_divisions_factor(correction["voices"], old_divisions, expected_quarters)
    divisions = _scale_measure_divisions(doc, part, measure_idx, old_divisions, factor)

    # One view of the bar for both rebuild primitives; anything it does not classify is preserved
    # rather than dropped (see ``_collect_measure_parts``).
    (
        leading_meta,
        trailing_barlines,
        mid_attributes,
        directions,
        timelines,
        preserved,
    ) = _collect_measure_parts(measure, divisions)

    # Build sequential voice blocks: (staff_str, voice_str, elements, end_ticks)
    blocks: list[tuple[str, str, list[ElementTree.Element], int]] = []
    for v_spec in correction["voices"]:
        vid = str(v_spec["voice"]).strip()
        elems, end_ticks = _build_voice_notes(
            v_spec,
            staff=target_staff,
            divisions=divisions,
            expected_quarters=expected_quarters,
        )
        blocks.append((target_staff, vid, elems, end_ticks))

    for (p_staff, p_voice), items in timelines.items():
        if p_staff == target_staff:
            # The correction replaces this staff's voices; keeping them would double the notes.
            continue
        blocks.append(_timeline_block(p_staff, p_voice, items, divisions))

    blocks.sort(key=_block_sort_key)
    _reattach_measure_extras(blocks, mid_attributes, directions, preserved, divisions)

    _serialize_measure(
        doc,
        measure,
        leading_meta=leading_meta,
        trailing_barlines=trailing_barlines,
        blocks=blocks,
    )


def _serialize_measure(
    doc: Document,
    measure: ElementTree.Element,
    *,
    leading_meta: list,
    trailing_barlines: list,
    blocks: list,
) -> None:
    """Rewrite one measure as sequential voice blocks with one ``<backup>`` between them.

    MusicXML is a single cursor stream: every voice after the first is reached by backing up over
    the previous voice's length.  A builder that changes a voice's contents therefore has to
    re-emit the whole measure, which is what this does for both ``measure-replace`` and the
    narrower ``span-replace``.
    """
    for child in list(measure):
        measure.remove(child)
    for elem in leading_meta:
        measure.append(elem)
    prev_ticks = 0
    for idx, (_staff, _voice, elems, end_ticks) in enumerate(blocks):
        if idx > 0 and prev_ticks > 0:
            backup = ElementTree.Element("backup")
            ElementTree.SubElement(backup, "duration").text = str(prev_ticks)
            measure.append(backup)
        for elem in elems:
            measure.append(elem)
        prev_ticks = end_ticks
    for elem in trailing_barlines:
        measure.append(elem)
    doc.invalidate()


def _timeline_block(
    staff: str, voice: str, items: list[tuple[float, ElementTree.Element]], divisions: int
) -> tuple[str, str, list[ElementTree.Element], int]:
    """One voice of a measure as a block: its elements with a ``<forward>`` for every gap."""
    from .core.measure_edit import duration_beats

    seq: list[ElementTree.Element] = []
    cursor = 0
    for onset_beats, element in items:
        target_tick = int(round(onset_beats * divisions))
        is_chord = element.find("chord") is not None
        is_grace = element.find("grace") is not None
        if not is_chord and target_tick > cursor:
            fwd = ElementTree.Element("forward")
            ElementTree.SubElement(fwd, "duration").text = str(target_tick - cursor)
            ElementTree.SubElement(fwd, "voice").text = voice
            ElementTree.SubElement(fwd, "staff").text = staff
            seq.append(fwd)
            cursor = target_tick
        seq.append(element)
        if not is_chord and not is_grace:
            cursor += int(round(duration_beats(element, float(divisions)) * divisions))
    return staff, voice, seq, cursor


def _span_bounds(correction: dict) -> tuple[Fraction, Fraction] | None:
    """``(start_beat, end_beat)`` of a ``span-replace``, or ``None`` when unusable."""
    try:
        start = Fraction(str(correction.get("start_beat")))
        end = Fraction(str(correction.get("end_beat")))
    except (ValueError, TypeError, ZeroDivisionError):
        return None
    if start < 0 or end <= start:
        return None
    return start, end


def _measure_meter(
    doc: Document | None, part: ElementTree.Element | None, correction: dict
) -> tuple[Fraction | None, int | None]:
    """The measure length in quarters and its divisions, when the document is available."""
    if doc is None or part is None:
        return None, None
    measures = doc.part_measures(part)
    number = correction.get("measure")
    if not _positive_integer(number) or not 1 <= int(number) <= len(measures):
        return None, None
    measure = measures[int(number) - 1]
    beats, beat_type = doc.effective_time_signature(measure, part)
    length = None
    if beats > 0 and beat_type > 0:
        length = Fraction(int(round(beats)) * 4, int(round(beat_type)))
    divisions = max(1, int(round(doc.effective_divisions(measure, part))))
    return length, divisions


def _validate_span_replace_spec(
    correction: dict,
    prefix: str,
    doc: Document | None,
    part: ElementTree.Element | None,
) -> list[str]:
    """Validate one staff/voice beat span and enforce exact sounding-duration conservation.

    The point of ``span-replace`` over ``measure-replace`` is that a printed fast run -- eleven
    sixteenths in the space of eight, say -- can be rewritten without retyping the whole bar: the
    events fill exactly the span they replace, so the measure's own cursor geometry is untouched.
    """
    problems: list[str] = []
    if correction.get("voices") is not None or correction.get("from") is not None or correction.get("to") is not None:
        problems.append(
            f"{prefix}: span-replace uses events with start_beat/end_beat, not voices/from/to"
        )
    bounds = _span_bounds(correction)
    if bounds is None:
        problems.append(f"{prefix}: span-replace needs start_beat and end_beat, with end > start")
        return problems
    start, end = bounds
    events = correction.get("events")
    if not isinstance(events, list) or not events:
        problems.append(f"{prefix}: span-replace requires a non-empty events array")
        return problems

    length, old_divisions = _measure_meter(doc, part, correction)
    expected_quarters = length or Fraction(4)
    if length is not None and end > length:
        problems.append(
            f"{prefix}: span ends at beat {float(end):g} but the measure holds {float(length):g}"
        )

    total = Fraction(0)
    for e_idx, event in enumerate(events):
        e_pref = f"{prefix}.events[{e_idx}]"
        if not isinstance(event, dict):
            problems.append(f"{e_pref}: must be an object")
            continue
        is_rest = bool(event.get("rest"))
        has_pitch = event.get("pitch") is not None
        has_pitches = event.get("pitches") is not None
        if int(is_rest) + int(has_pitch) + int(has_pitches) != 1:
            problems.append(f"{e_pref}: specify exactly one of rest=true, pitch, or pitches")
        elif has_pitch and _parse_pitch(event.get("pitch")) is None:
            problems.append(f"{e_pref}: invalid pitch {event.get('pitch')!r}")
        elif has_pitches:
            plist = event.get("pitches")
            if not isinstance(plist, list) or not plist or any(_parse_pitch(p) is None for p in plist):
                problems.append(f"{e_pref}: pitches must be a non-empty array of valid pitches")
        if event.get("tuplet") is not None and _parse_tuplet(event.get("tuplet")) is None:
            problems.append(f"{e_pref}: tuplet must be 'actual:normal' like '5:4'")
        if event.get("accidental") is not None and event.get("accidental") not in _VALID_ACCIDENTALS:
            problems.append(f"{e_pref}: unsupported accidental {event.get('accidental')!r}")
        if event.get("tie") is not None and event.get("tie") not in _VALID_TIES:
            problems.append(f"{e_pref}: tie must be start/stop/both")
        raw_dur = event.get("duration")
        if event.get("grace") and raw_dur is not None and _parse_duration(raw_dur) is None:
            problems.append(f"{e_pref}: invalid grace duration {raw_dur!r}")
            continue
        if isinstance(raw_dur, str) and raw_dur.strip().lower() == "measure":
            problems.append(f"{e_pref}: a span event cannot be a measure rest")
            continue
        quarters = _event_quarters(event, expected_quarters)
        # A grace note is written but consumes no time; span-replace still has to carry it
        # when the rewritten slice starts on one (the builder emits a zero-duration <grace>).
        if quarters is None or (quarters <= 0 and not event.get("grace")):
            problems.append(f"{e_pref}: invalid duration {raw_dur!r}")
            continue
        total += quarters

    span = end - start
    if total != span:
        problems.append(
            f"{prefix}: events sound {float(total):g} beat(s) but the span is {float(span):g}; "
            "a span-replace must fill it exactly"
        )
    if old_divisions is not None:
        factor = _required_divisions_factor([{"voice": "1", "events": events}], old_divisions, expected_quarters)
        divisions = old_divisions * factor
        for e_idx, event in enumerate(events):
            quarters = _event_quarters(event, expected_quarters)
            if quarters is None:
                continue
            ticks = quarters * divisions
            if ticks.denominator != 1:
                problems.append(
                    f"{prefix}.events[{e_idx}]: duration needs a divisions grid this score cannot reach"
                )
    return problems


def _collect_measure_parts(
    measure: ElementTree.Element, divisions: int
) -> tuple[list, list, list, list, dict[tuple[str, str], list[tuple[float, ElementTree.Element]]], list]:
    """Split a measure into meta, cursor-anchored extras and voice timelines.

    ``measure-replace`` rebuilds the whole measure, ``span-replace`` rewrites one voice's slice of
    it; both need the same view of what stands where, so it lives here once.

    Nothing is dropped by omission: an element this split does not recognise is preserved too.  A
    whitelist with no ``else`` deleted ``<harmony>``, ``<figured-bass>``, ``<link>`` and
    ``<bookmark>`` whenever a rebuild touched the bar, and a ``<barline location="middle">`` was
    moved to the end of the measure (which is where MuseScore reads a right barline, not a repeat).
    """
    from .core.measure_edit import onset_of, preserved_extras

    onsets = onset_of(measure, float(divisions))
    preserved = preserved_extras(measure, float(divisions))
    preserved_ids = {id(element) for _onset, _staff, element in preserved}
    leading_meta: list = []
    trailing_barlines: list = []
    mid_attributes: list = []
    directions: list = []
    timelines: dict[tuple[str, str], list[tuple[float, ElementTree.Element]]] = {}
    for child in list(measure):
        onset = onsets.get(id(child), 0.0)
        if child.tag in _CURSOR_TAGS or id(child) in preserved_ids:
            # The rebuild re-emits its own cursor stream and re-attaches ``preserved`` itself.
            continue
        if child.tag in ("print", "sound"):
            leading_meta.append(child)
        elif child.tag == "barline":
            # ``location="middle"`` never reaches here: it is part of ``preserved``.
            if (child.get("location") or "right") == "left":
                leading_meta.append(child)
            else:
                trailing_barlines.append(child)
        elif child.tag == "attributes":
            if onset <= 1e-6:
                leading_meta.append(child)
            else:
                mid_attributes.append((onset, child))
        elif child.tag == "direction":
            directions.append((onset, (child.findtext("staff") or "1").strip(), child))
        elif child.tag == "note":
            staff = (child.findtext("staff") or "1").strip()
            voice = (child.findtext("voice") or "1").strip()
            timelines.setdefault((staff, voice), []).append((onset, child))
        else:
            # ``<link>``, ``<bookmark>``, ``<grouping>``, … carry no cursor position of their own;
            # keeping them with the header is lossless and cannot disturb the rebuilt stream.
            leading_meta.append(child)
    return leading_meta, trailing_barlines, mid_attributes, directions, timelines, preserved


def _block_sort_key(item: tuple[str, str, list, int]) -> tuple[int, int, str]:
    """Order voice blocks by numeric staff, numeric voice, then the raw voice id."""
    staff_value = int(item[0]) if item[0].isdigit() else 999
    voice_value = int(item[1]) if item[1].isdigit() else 999
    return (staff_value, voice_value, item[1])


def _reattach_measure_extras(
    blocks: list,
    mid_attributes: list,
    directions: list,
    preserved: list,
    divisions: int,
) -> None:
    """Put back what a rebuild does not generate: mid-bar attributes, directions, chord symbols."""
    from .core.measure_edit import insert_at_onset

    for onset, attr_el in mid_attributes:
        if blocks:
            insert_at_onset(blocks[0][2], attr_el, onset, float(divisions))
    for onset, dir_staff, dir_el in directions:
        host = next((blk for blk in blocks if blk[0] == dir_staff), blocks[0] if blocks else None)
        if host is not None:
            insert_at_onset(host[2], dir_el, onset, float(divisions))
    for onset, staff, element in preserved:
        host = None
        if staff is not None:
            host = next((blk for blk in blocks if blk[0] == staff), None)
        if host is None and blocks:
            host = blocks[0]
        if host is not None:
            insert_at_onset(host[2], element, onset, float(divisions))


def _apply_span_replace(
    doc: Document,
    part: ElementTree.Element,
    correction: dict,
) -> None:
    """Replace one staff/voice beat span of one measure, leaving every other voice in place."""
    from .core.measure_edit import duration_beats

    measure_idx = int(correction["measure"]) - 1
    measure = doc.part_measures(part)[measure_idx]
    target_staff = str(correction["staff"])
    target_voice = str(correction.get("voice") or "1").strip()
    bounds = _span_bounds(correction)
    if bounds is None:
        raise ValueError("span-replace needs start_beat and end_beat, with end > start")
    start, end = bounds
    events = list(correction["events"])

    length, old_divisions = _measure_meter(doc, part, correction)
    expected_quarters = length or Fraction(4)
    if old_divisions is None:
        raise ValueError(
            f"correction m{correction.get('measure')}: cannot read the measure's divisions"
        )
    factor = _required_divisions_factor(
        [{"voice": target_voice, "events": events}], old_divisions, expected_quarters
    )
    divisions = _scale_measure_divisions(doc, part, measure_idx, old_divisions, factor)

    (
        leading_meta,
        trailing_barlines,
        mid_attributes,
        directions,
        timelines,
        preserved,
    ) = _collect_measure_parts(measure, divisions)
    old_items = timelines.get((target_staff, target_voice), [])
    kept = [
        (onset, element)
        for onset, element in old_items
        if not (float(start) - 1e-9 <= onset < float(end) - 1e-9)
    ]

    built, _ticks = _build_voice_notes(
        {"voice": target_voice, "events": events},
        staff=target_staff,
        divisions=divisions,
        expected_quarters=expected_quarters,
    )
    new_items: list[tuple[float, ElementTree.Element]] = []
    cursor = float(start)
    for element in built:
        is_chord = element.find("chord") is not None
        new_items.append((cursor, element))
        if not is_chord and element.find("grace") is None:
            cursor += duration_beats(element, float(divisions))

    merged: list[tuple[float, ElementTree.Element]] = []
    inserted = False
    for onset, element in kept:
        if not inserted and onset >= float(start) - 1e-9:
            merged.extend(new_items)
            inserted = True
        merged.append((onset, element))
    if not inserted:
        merged.extend(new_items)
    timelines[(target_staff, target_voice)] = merged

    blocks = [_timeline_block(staff, voice, items, divisions) for (staff, voice), items in timelines.items()]
    blocks.sort(key=_block_sort_key)
    _reattach_measure_extras(blocks, mid_attributes, directions, preserved, divisions)

    _serialize_measure(
        doc,
        measure,
        leading_meta=leading_meta,
        trailing_barlines=trailing_barlines,
        blocks=blocks,
    )


def _resolve_kind(correction: dict) -> str | None:
    kind = correction.get("kind")
    if kind is not None:
        return kind if kind in CORRECTION_KINDS else None
    if correction.get("voices") is not None:
        return "measure-replace"
    if correction.get("events") is not None and correction.get("start_beat") is not None:
        return "span-replace"
    if _parse_pitch(correction.get("from")) and _parse_pitch(correction.get("to")):
        return "pitch"
    if _parse_duration(correction.get("from")) and _parse_duration(correction.get("to")):
        return "duration"
    return None


def _note_duration_beats(note: ElementTree.Element, divisions: float) -> Fraction | None:
    note_type = note.findtext("type")
    if note_type and note_type in NOTE_TYPE_BEATS:
        dots = len(note.findall("dot"))
        base = NOTE_TYPE_BEATS[note_type]
        return base * (Fraction(2) - Fraction(1, 2**dots))
    text = note.findtext("duration")
    if text is None or not divisions:
        return None
    try:
        return Fraction(int(text) / divisions).limit_denominator(128)
    except ValueError:
        return None


def _find_targets(
    correction: dict,
    doc: Document,
    *,
    match_value: str,
    kind: str,
    include_voice: bool = True,
) -> tuple[list[ElementTree.Element], ElementTree.Element | None, float]:
    _part_id, part, part_problems = _resolve_patch_part(correction, doc, "correction")
    if part_problems or part is None:
        return [], None, 0.0
    measures = doc.part_measures(part)
    measure_num = correction["measure"]
    if not (1 <= measure_num <= len(measures)):
        return [], None, 0.0
    measure = measures[measure_num - 1]
    divisions = doc.effective_divisions(measure, part)
    beat = float(correction["beat"])
    staff = str(correction["staff"])
    voice = str(correction["voice"]) if include_voice and correction.get("voice") is not None else None

    expected_pitch = _parse_pitch(match_value) if kind in ("pitch", "octave", "delete") else None
    expected_pitch_name = _format_pitch(*expected_pitch) if expected_pitch else None
    expected_duration = _parse_duration(match_value) if kind == "duration" else None

    matches: list[ElementTree.Element] = []
    for event in doc.events(measure, divisions):
        if event.rest:
            continue
        if event.staff != staff:
            continue
        if voice is not None and event.voice != voice:
            continue
        if abs(event.onset - beat) > 1e-6:
            continue
        if kind in ("pitch", "octave", "delete"):
            if _pitch_name(event.element) == expected_pitch_name:
                matches.append(event.element)
        elif kind == "duration" and expected_duration is not None:
            actual_beats = _note_duration_beats(event.element, divisions)
            if actual_beats is not None and abs(float(actual_beats) - float(expected_duration[2])) < 1e-6:
                matches.append(event.element)
    return matches, part, divisions


def _add_anchor(
    correction: dict, doc: Document
) -> tuple[list[ElementTree.Element], ElementTree.Element | None, float, list[str]]:
    """What an ``add`` correction acts on: ``(events, part, divisions, problems)``.

    Two printed shapes need a new note, and both are pinned to what the score already holds so
    the bar's timing never moves.  ``chord: true`` adds a member to the chord printed at the
    anchor, so a pitched note must stand there and the pitch must not be in that chord yet.
    Otherwise the new note takes the place of a rest of the same written duration in the same
    staff and voice (the OMR wrote a rest where the print has a note); a rest of another length
    is refused rather than split, and a pitched note at the same onset is refused too.
    """
    _part_id, part, part_problems = _resolve_patch_part(correction, doc, "correction")
    if part_problems or part is None:
        return [], None, 0.0, list(part_problems)
    measures = doc.part_measures(part)
    measure_num = correction["measure"]
    if not (1 <= measure_num <= len(measures)):
        return [], None, 0.0, [f"measure {measure_num} exceeds {len(measures)}"]
    measure = measures[measure_num - 1]
    divisions = doc.effective_divisions(measure, part)
    beat, staff = float(correction["beat"]), str(correction["staff"])
    voice = str(correction.get("voice")) if correction.get("voice") is not None else None
    pitch = _format_pitch(*_parse_pitch(correction["pitch"]))
    here = [
        event
        for event in doc.events(measure, divisions)
        if event.staff == staff and abs(event.onset - beat) <= 1e-6
    ]
    if voice is not None:
        here = [event for event in here if event.voice == voice]
    notes = [event for event in here if not event.rest]
    rests = [event for event in here if event.rest]
    problems: list[str] = []
    duration = _parse_duration(correction.get("duration")) if correction.get("duration") else None
    forwards = _forwards_at(measure, divisions, beat, voice, duration) if duration else []
    if correction.get("chord"):
        if not notes:
            problems.append(f"no note stands at m{measure_num} beat {beat} staff {staff} to add a chord member to")
        elif any(_pitch_name(event.element) == pitch for event in notes):
            problems.append(f"{pitch} is already in the chord at m{measure_num} beat {beat} staff {staff}")
        elif duration is not None and any(
            abs(float(event.duration) - float(duration[2])) > 1e-6 for event in notes
        ):
            problems.append(
                f"chord member {pitch} must share the chord's duration; asked for {correction['duration']!r}"
            )
        return [event.element for event in notes], part, divisions, problems
    if voice is None:
        problems.append("an added note that replaces a rest must name its voice")
    if notes:
        problems.append(f"a note already stands at m{measure_num} beat {beat} staff {staff}; use chord: true to add a member")
    if duration is None:
        problems.append("an added note that replaces a rest must name its duration")
    elif forwards:
        # a silent gap (<forward>) of exactly this length: the note takes its place
        return [forwards[0]], part, divisions, []
    elif not rests:
        problems.append(f"no rest or silent gap stands at m{measure_num} beat {beat} staff {staff} to replace")
    elif not any(abs(float(event.duration) - float(duration[2])) <= 1e-6 for event in rests):
        written = ", ".join(f"{float(event.duration):g} beat(s)" for event in rests)
        problems.append(
            f"the rest at m{measure_num} beat {beat} staff {staff} lasts {written}; "
            f"an added note must have exactly that duration"
        )
    if problems:
        return [], part, divisions, problems
    return [next(event.element for event in rests if abs(float(event.duration) - float(duration[2])) <= 1e-6)], part, divisions, []


def _apply_add(
    targets: list[ElementTree.Element], correction: dict, measure: ElementTree.Element
) -> None:
    """Turn the rest into the note, or append a chord member copied from its base note."""
    pitch = _parse_pitch(correction["pitch"])
    if pitch is None:
        raise ValueError(f"invalid pitch {correction['pitch']!r} in an add correction")

    def set_pitch(note: ElementTree.Element) -> None:
        for tag in ("pitch", "accidental"):
            for old in note.findall(tag):
                note.remove(old)
        element = ElementTree.Element("pitch")
        ElementTree.SubElement(element, "step").text = pitch[0]
        if pitch[1]:
            ElementTree.SubElement(element, "alter").text = str(pitch[1])
        ElementTree.SubElement(element, "octave").text = str(pitch[2])
        note.insert(1 if note.find("chord") is not None else 0, element)

    if correction.get("chord"):
        base = next((note for note in targets if note.find("chord") is None), targets[0])
        member = copy.deepcopy(base)
        for tag in ("chord", "notations", "tie", "lyric", "grace", "stem", "accidental", "pitch"):
            for old in member.findall(tag):
                member.remove(old)
        member.insert(0, ElementTree.Element("chord"))
        set_pitch(member)
        children = list(measure)
        last = base
        position = children.index(base)
        while (
            position + 1 < len(children)
            and children[position + 1].tag == "note"
            and children[position + 1].find("chord") is not None
        ):
            position += 1
            last = children[position]
        measure.insert(children.index(last) + 1, member)
        return
    (rest,) = targets
    if rest.tag == "forward":
        # A silent gap: the note is built from the gap's own duration and voice.
        note = ElementTree.Element("note")
        set_pitch(note)
        for tag in ("duration", "voice"):
            if rest.find(tag) is not None:
                note.append(copy.deepcopy(rest.find(tag)))
        _add_written_value(note, correction["duration"])
        staff = ElementTree.SubElement(note, "staff")
        staff.text = str(correction["staff"])
        children = list(measure)
        measure.insert(children.index(rest), note)
        measure.remove(rest)
        return
    set_pitch(rest)
    for old in rest.findall("rest"):
        rest.remove(old)
    # The rest may be an invisible padding rest of the OMR (no written value, not printed); the
    # note that replaces it is printed, with the value the correction names.
    rest.attrib.pop("print-object", None)
    if rest.find("type") is None and correction.get("duration"):
        for tag in ("type", "dot"):
            for old in rest.findall(tag):
                rest.remove(old)
        _add_written_value(rest, correction["duration"])
        # MusicXML order: pitch, duration, voice, type, dot, ..., staff
        staff = rest.find("staff")
        written = [child for child in rest if child.tag in ("type", "dot")]
        for child in written:
            rest.remove(child)
        position = list(rest).index(staff) if staff is not None else len(rest)
        for offset, child in enumerate(written):
            rest.insert(position + offset, child)


def _add_written_value(note: ElementTree.Element, duration: str) -> None:
    """Append the ``<type>`` and ``<dot>`` elements of a written duration such as ``eighth.``."""
    parsed = _parse_duration(duration)
    if parsed is None:
        raise ValueError(f"unsupported written duration {duration!r}")
    ElementTree.SubElement(note, "type").text = parsed[0]
    for _ in range(parsed[1]):
        ElementTree.SubElement(note, "dot")


def _forwards_at(
    measure: ElementTree.Element, divisions: float, beat: float, voice: str | None, duration
) -> list[ElementTree.Element] | None:
    """``<forward>`` gaps in ``voice`` that start at ``beat``; with ``duration``, only those of
    exactly that length.  ``None`` when ``duration`` is unknown."""
    from .core.document import measure_slots

    found = []
    for index, onset, tag, _staff, _chord in measure_slots(measure):
        if tag != "forward" or abs(float(onset) / divisions - beat) > 1e-6:
            continue
        element = measure[index]
        if voice is not None and element.findtext("voice") not in (None, voice):
            continue
        if duration is not None:
            text = element.findtext("duration")
            try:
                length = int(text) / divisions if text else None
            except ValueError:
                length = None
            if length is None or abs(float(length) - float(duration[2])) > 1e-6:
                continue
        found.append(element)
    return found if duration is not None else None


def validate_corrections(
    corrections: list[dict],
    doc: Document | None = None,
    *,
    require_acceptance: bool = False,
) -> list[str]:
    """Validate correction entries and verify exact unique note anchors when ``doc`` is given."""
    problems: list[str] = []
    if not isinstance(corrections, list):
        return ["corrections must be an array"]

    for index, correction in enumerate(corrections):
        prefix = f"corrections[{index}]"
        # Track this entry's own problems: the anchor check below reads ``correction["from"]`` and
        # must only run for an entry whose fields were actually usable.  A module-wide ``not
        # problems`` skipped the anchor check for *every* later entry once one entry was bad.
        first_problem = len(problems)
        if not isinstance(correction, dict):
            problems.append(f"{prefix}: must be an object")
            continue
        status = correction.get("status")
        if status not in (None, "proposed", "accepted", "rejected"):
            problems.append(f"{prefix}: status must be proposed/accepted/rejected")
            continue
        if require_acceptance and status != "accepted":
            problems.append(f"{prefix}: correction must be accepted before apply")
            continue
        if status == "rejected":
            continue

        _part_id, part, part_problems = _resolve_patch_part(correction, doc, prefix)
        problems.extend(part_problems)

        measure = correction.get("measure")
        if not _positive_integer(measure):
            problems.append(f"{prefix}: measure must be a positive integer")
        elif doc is not None and part is not None and measure > len(doc.part_measures(part)):
            problems.append(f"{prefix}: measure {measure} exceeds {len(doc.part_measures(part))}")

        beat = correction.get("beat")
        if beat is None and _resolve_kind(correction) == "span-replace":
            # A span's anchor is ``start_beat``; repeating it as ``beat`` would be one more field to
            # get wrong, so the span carries it under the name it uses and the validator reads it.
            beat = correction.get("start_beat")
        if (
            isinstance(beat, bool)
            or not isinstance(beat, (int, float))
            or not math.isfinite(beat)
            or beat < 0
        ):
            problems.append(f"{prefix}: beat must be a non-negative number")

        staff = correction.get("staff")
        if not _positive_integer(staff):
            problems.append(f"{prefix}: staff must be a positive integer")

        voice = correction.get("voice")
        if voice is not None and (
            isinstance(voice, bool)
            or (not isinstance(voice, (int, str)))
            or (isinstance(voice, str) and not voice.strip())
            or (isinstance(voice, int) and voice < 1)
        ):
            problems.append(f"{prefix}: voice must be a positive integer or non-empty string")

        raw_kind = correction.get("kind")
        if raw_kind is not None and raw_kind not in CORRECTION_KINDS:
            problems.append(
                f"{prefix}: kind must be one of {sorted(CORRECTION_KINDS)}"
            )
        kind = _resolve_kind(correction)
        if kind is None:
            problems.append(
                f"{prefix}: from/to must be valid pitches (for pitch/octave) or note types (for duration)"
            )
        else:
            if kind == "measure-replace":
                problems.extend(_validate_measure_replace_spec(correction, prefix, doc, part))
            elif kind == "span-replace":
                problems.extend(_validate_span_replace_spec(correction, prefix, doc, part))
            elif kind == "add":
                if _parse_pitch(correction.get("pitch")) is None:
                    problems.append(f"{prefix}: add correction needs pitch, e.g. D3")
                if not correction.get("chord") and _parse_duration(correction.get("duration")) is None:
                    problems.append(
                        f"{prefix}: an added note that replaces a rest needs duration, e.g. quarter"
                    )
                if correction.get("from") is not None or correction.get("to") is not None:
                    problems.append(f"{prefix}: add correction names pitch, not from/to")
            elif kind in ("pitch", "octave"):
                from_p = _parse_pitch(correction.get("from"))
                to_p = _parse_pitch(correction.get("to"))
                if from_p is None or to_p is None:
                    problems.append(f"{prefix}: from and to must be valid pitches like C4 or F#5")
                elif from_p == to_p:
                    problems.append(f"{prefix}: from and to are identical")
                elif kind == "octave" and (from_p[0], from_p[1]) != (to_p[0], to_p[1]):
                    problems.append(f"{prefix}: octave correction must preserve step and accidental")
            elif kind == "duration":
                from_d = _parse_duration(correction.get("from"))
                to_d = _parse_duration(correction.get("to"))
                if from_d is None or to_d is None:
                    problems.append(f"{prefix}: from and to must be valid note types like quarter or eighth.")
                elif from_d == to_d:
                    problems.append(f"{prefix}: from and to are identical")
            elif kind == "delete":
                if _parse_pitch(correction.get("from")) is None:
                    problems.append(f"{prefix}: from must be a valid pitch like F1")
                if correction.get("to") is not None:
                    problems.append(f"{prefix}: delete correction must not specify to")

        if not _positive_integer(correction.get("page")):
            problems.append(f"{prefix}: page must be a positive integer")
        if not (correction.get("bbox") or correction.get("crop")):
            problems.append(f"{prefix}: bbox or crop evidence is required")
        if not isinstance(correction.get("evidence"), str) or not correction["evidence"].strip():
            problems.append(f"{prefix}: evidence is required")

        if doc is not None and len(problems) == first_problem:
            if kind in ("measure-replace", "span-replace"):
                continue
            if kind == "add":
                _matches, _part, _divisions, add_problems = _add_anchor(correction, doc)
                problems.extend(f"{prefix}: {problem}" for problem in add_problems)
                continue
            matches, _part, _divisions = _find_targets(
                correction, doc, match_value=correction["from"], kind=kind, include_voice=True
            )
            if len(matches) == 0:
                problems.append(
                    f"{prefix}: anchor matched no note at m{measure} beat {beat} staff {staff} from {correction['from']!r}"
                )
            elif len(matches) > 1:
                problems.append(
                    f"{prefix}: ambiguous anchor matched {len(matches)} notes at m{measure} beat {beat} staff {staff}; specify voice"
                )
    return problems


def apply_corrections(doc: Document, corrections: list[dict]) -> int:
    """Apply accepted corrections to ``doc``; refuses non-unique anchors."""
    accepted = [item for item in corrections if item.get("status") == "accepted"]
    if not accepted:
        return 0
    # ``add`` entries are checked one at a time below: a chord member may join a note that an
    # earlier entry of this list writes, which the tree does not hold yet.
    others = [
        item
        for item in accepted
        if _resolve_kind(item) not in ("add", "measure-replace", "span-replace")
    ]
    problems = validate_corrections(others, doc, require_acceptance=True)
    if problems:
        raise ValueError("; ".join(problems))

    changed = 0
    for correction in accepted:
        kind = _resolve_kind(correction)
        if kind is None:
            raise ValueError(
                f"correction m{correction.get('measure')}: cannot tell what it does "
                "(no kind, voices, events or from/to)"
            )
        if kind == "measure-replace":
            problems = validate_corrections([correction], doc, require_acceptance=True)
            if problems:
                raise ValueError("; ".join(problems))
            _part_id, part, part_problems = _resolve_patch_part(correction, doc, "correction")
            if part is None:
                raise ValueError("; ".join(part_problems) or "cannot resolve the part of this correction")
            _apply_measure_replace(doc, part, correction)
            changed += 1
            continue
        if kind == "span-replace":
            problems = validate_corrections([correction], doc, require_acceptance=True)
            if problems:
                raise ValueError("; ".join(problems))
            _part_id, part, part_problems = _resolve_patch_part(correction, doc, "correction")
            if part is None:
                raise ValueError("; ".join(part_problems) or "cannot resolve the part of this correction")
            _apply_span_replace(doc, part, correction)
            changed += 1
            continue
        if kind == "add":
            # Validated again on the tree as it is now: a chord member may be added to a note an
            # earlier entry of this list has just written.
            problems = validate_corrections([correction], doc, require_acceptance=True)
            if problems:
                raise ValueError("; ".join(problems))
            targets, part, _divisions, _problems = _add_anchor(correction, doc)
            measure = doc.part_measures(part)[correction["measure"] - 1]
            _apply_add(targets, correction, measure)
            changed += 1
            continue
        matches, part, divisions = _find_targets(
            correction, doc, match_value=correction["from"], kind=kind, include_voice=True
        )
        if len(matches) != 1 or part is None:
            raise ValueError(
                f"correction at m{correction['measure']} beat {correction['beat']} matched {len(matches)} notes"
            )
        note = matches[0]
        if kind in ("pitch", "octave"):
            _apply_pitch(note, correction["to"], _key_fifths(doc, part, correction["measure"]))
        elif kind == "duration":
            _apply_duration(note, correction["to"], divisions)
        else:
            measure = doc.part_measures(part)[correction["measure"] - 1]
            _apply_delete(measure, note, doc, divisions)
        changed += 1
    return changed


def _reindex_correction_problem(problem: str, index: int) -> str:
    """Replace the single-entry validator's ``corrections[0]`` with the real list index."""
    prefix = "corrections[0]: "
    if problem.startswith(prefix):
        problem = problem[len(prefix) :]
    return f"corrections[{index}]: {problem}"


def check_corrections_in_order(corrections: list[dict], doc: Document) -> list[str]:
    """Validate the accepted corrections the way they will apply: one at a time, in order.

    Entries may depend on each other -- a chord is deleted so that a printed note can take its
    beats, members are then added to a note an earlier entry wrote -- so checking every entry
    against the untouched score reports the later ones as broken.  Each entry is validated
    against a working copy that already carries the entries before it.
    """
    accepted = [item for item in corrections if item.get("status") == "accepted"]
    if not accepted:
        return []
    working = Document(copy.deepcopy(doc.root))
    problems: list[str] = []
    for index, correction in enumerate(accepted):
        found = validate_corrections([correction], working, require_acceptance=True)
        if found:
            problems.extend(_reindex_correction_problem(problem, index) for problem in found)
            continue
        try:
            apply_corrections(working, [correction])
        except ValueError as error:
            problems.append(_reindex_correction_problem(str(error), index))
    return problems


def verify_corrections(doc: Document, corrections: list[dict]) -> list[str]:
    """Verify that accepted corrections are present at their anchors after the pipeline."""
    problems: list[str] = []
    for index, correction in enumerate(corrections):
        if correction.get("status") != "accepted":
            continue
        prefix = f"corrections[{index}]"
        kind = _resolve_kind(correction)
        if kind is None:
            problems.append(f"{prefix}: unsupported correction kind")
            continue
        if kind in ("measure-replace", "span-replace"):
            _part_id, part, part_problems = _resolve_patch_part(correction, doc, prefix)
            if part_problems or part is None:
                problems.extend(part_problems)
                continue
            measures = doc.part_measures(part)
            m_num = correction["measure"]
            if not (1 <= m_num <= len(measures)):
                problems.append(f"{prefix}: measure {m_num} exceeds {len(measures)}")
                continue
            measure = measures[m_num - 1]
            divisions = doc.effective_divisions(measure, part)
            target_staff = str(correction["staff"])
            start, end = _span_bounds(correction) if kind == "span-replace" else (None, None)
            target_voice = str(correction.get("voice") or "1").strip()
            actual_pitches = {
                _pitch_name(ev.element)
                for ev in doc.events(measure, divisions)
                if not ev.rest
                and ev.staff == target_staff
                and (
                    start is None
                    or (
                        str(ev.voice) == target_voice
                        and float(start) - 1e-6 <= ev.onset < float(end) - 1e-6
                    )
                )
            }
            expected_pitches: set[str] = set()
            if kind == "measure-replace":
                event_specs = [
                    ev
                    for v_spec in correction.get("voices") or []
                    for ev in v_spec.get("events") or []
                ]
            else:
                event_specs = list(correction.get("events") or [])
            for ev in event_specs:
                # ``Document.events`` does not expose grace notes (they consume no time), so a
                # grace carried by a span-replace cannot be an expected sounding-pitch anchor.
                if ev.get("rest") or ev.get("grace"):
                    continue
                for p in (ev.get("pitches") or [ev.get("pitch")]):
                    parsed = _parse_pitch(p)
                    if parsed is not None:
                        expected_pitches.add(_format_pitch(*parsed))
            missing = sorted(expected_pitches - actual_pitches)
            if missing:
                problems.append(
                    f"{prefix}: {kind} pitches {missing} missing at m{m_num} staff {target_staff}"
                )
            continue
        if kind == "delete":
            matches, _part, _divisions = _find_targets(
                correction, doc, match_value=correction["from"], kind="delete", include_voice=False
            )
            if matches:
                problems.append(
                    f"{prefix}: deleted note {correction['from']!r} still present at "
                    f"m{correction['measure']} beat {correction['beat']} staff {correction['staff']}"
                )
            continue
        if kind == "add":
            matches, _part, _divisions = _find_targets(
                correction, doc, match_value=correction["pitch"], kind="delete", include_voice=False
            )
            if not matches:
                problems.append(
                    f"{prefix}: added note {correction['pitch']!r} missing at m{correction['measure']} beat {correction['beat']} staff {correction['staff']}"
                )
            continue
        matches, _part, _divisions = _find_targets(
            correction, doc, match_value=correction["to"], kind=kind, include_voice=False
        )
        if not matches:
            problems.append(
                f"{prefix}: corrected note {correction['to']!r} missing at m{correction['measure']} beat {correction['beat']} staff {correction['staff']}"
            )
    return problems


def _apply_delete(
    measure: ElementTree.Element,
    note: ElementTree.Element,
    doc: Document,
    divisions: float,
) -> None:
    """Remove a confirmed ghost note cleanly without disturbing bar timing or cursors."""
    events = doc.events(measure, divisions)
    target_event = next((ev for ev in events if ev.element is note), None)

    if note.find("chord") is not None:
        measure.remove(note)
        return

    children = list(measure)
    note_idx = children.index(note)
    next_note = None
    for child in children[note_idx + 1 :]:
        if child.tag in ("backup", "forward"):
            break
        if child.tag == "note":
            next_note = child
            break
    if next_note is not None:
        next_chord = next_note.find("chord")
        if next_chord is not None:
            next_note.remove(next_chord)
            measure.remove(note)
            return

    if target_event is not None and any(
        not ev.rest
        and ev.element is not note
        and ev.staff == target_event.staff
        and ev.voice == target_event.voice
        and abs(ev.onset - target_event.onset) <= 1e-6
        for ev in events
    ):
        dur_text = (note.findtext("duration") or "").strip()
        try:
            dur_val = int(round(float(dur_text))) if dur_text else 0
        except ValueError:
            dur_val = 0
        measure.remove(note)
        if dur_val > 0:
            forward = ElementTree.Element("forward")
            ElementTree.SubElement(forward, "duration").text = str(dur_val)
            measure.insert(note_idx, forward)
        return

    # Standalone note: convert in-place to an equal-duration <rest/> preserving timing tags.
    keep_tags = {"duration", "voice", "type", "dot", "time-modification", "staff"}
    for child in list(note):
        if child.tag not in keep_tags:
            note.remove(child)
    note.insert(0, ElementTree.Element("rest"))


_SHARP_ORDER = ("F", "C", "G", "D", "A", "E", "B")
_FLAT_ORDER = ("B", "E", "A", "D", "G", "C", "F")


def _key_fifths(doc: Document, part: ElementTree.Element, measure_number: int) -> int:
    """The key signature in force at ``measure_number`` (0 when none is written)."""
    fifths = 0
    for measure in doc.part_measures(part)[:measure_number]:
        for key in measure.findall("attributes/key"):
            text = key.findtext("fifths")
            try:
                fifths = int((text or "").strip())
            except (TypeError, ValueError):
                continue
    return fifths


def _key_alter(step: str, fifths: int) -> int:
    """The accidental the key signature already gives ``step`` (sharp/flat)."""
    if fifths > 0 and step in _SHARP_ORDER[:fifths]:
        return 1
    if fifths < 0 and step in _FLAT_ORDER[:-fifths]:
        return -1
    return 0


def _apply_pitch(note: ElementTree.Element, target: str, key_fifths: int = 0) -> None:
    parsed = _parse_pitch(target)
    if parsed is None:
        raise ValueError(f"invalid pitch {target!r} in a pitch correction")
    step, alter, octave = parsed
    pitch_el = note.find("pitch")
    if pitch_el is None:
        raise ValueError("cannot apply pitch correction to unpitched note")
    step_el = pitch_el.find("step")
    if step_el is None:
        step_el = ElementTree.SubElement(pitch_el, "step")
    step_el.text = step

    alter_el = pitch_el.find("alter")
    if alter != 0:
        if alter_el is None:
            alter_el = ElementTree.Element("alter")
            children = list(pitch_el)
            oct_idx = next((i for i, c in enumerate(children) if c.tag == "octave"), len(children))
            pitch_el.insert(oct_idx, alter_el)
        alter_el.text = str(alter)
    elif alter_el is not None:
        pitch_el.remove(alter_el)

    octave_el = pitch_el.find("octave")
    if octave_el is None:
        octave_el = ElementTree.SubElement(pitch_el, "octave")
    octave_el.text = str(octave)

    key_alter = _key_alter(step, key_fifths)
    if alter == key_alter:
        accidental_name = None
    elif alter == 0:
        accidental_name = "natural"
    else:
        accidental_name = _ACCIDENTAL_TEXT.get(alter)
    _set_accidental(note, accidental_name)


def _apply_duration(note: ElementTree.Element, target: str, divisions: float) -> None:
    parsed = _parse_duration(target)
    if parsed is None:
        raise ValueError(f"cannot apply duration correction {target!r}")
    note_type, dots, beats = parsed
    ticks = int(round(float(beats) * divisions))
    _ensure_duration(note).text = str(ticks)
    # ``set_written_type`` is the one place that knows where ``<type>``/``<dot>`` belong; writing
    # them by hand here appended a missing ``<type>`` after ``<staff>``.
    set_written_type(note, note_type, dots)


__all__ = [
    "CORRECTION_KINDS",
    "apply_corrections",
    "load_corrections",
    "save_corrections",
    "validate_corrections",
    "verify_corrections",
]
