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
from .notation_patches.common import (
    NOTE_TYPE_BEATS,
    _pitch_name,
    _positive_integer,
    _resolve_patch_part,
)

CORRECTION_KINDS = {"pitch", "octave", "duration", "delete", "add"}
_PITCH_RE = re.compile(r"^([A-Ga-g])(#{1,2}|b{1,2})?(-?\d+)$")
_DURATION_RE = re.compile(r"^([A-Za-z0-9]+)(\.*)$")
_ACCIDENTAL_TEXT = {
    -2: "flat-flat",
    -1: "flat",
    0: None,
    1: "sharp",
    2: "double-sharp",
}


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


def _resolve_kind(correction: dict) -> str | None:
    kind = correction.get("kind")
    if kind is not None:
        return kind if kind in CORRECTION_KINDS else None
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
    assert pitch is not None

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
    assert parsed is not None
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
            problems.append(f"{prefix}: kind must be pitch/octave/duration/delete/add")
        kind = _resolve_kind(correction)
        if kind is None:
            problems.append(
                f"{prefix}: from/to must be valid pitches (for pitch/octave) or note types (for duration)"
            )
        else:
            if kind == "add":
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
    others = [item for item in accepted if _resolve_kind(item) != "add"]
    problems = validate_corrections(others, doc, require_acceptance=True)
    if problems:
        raise ValueError("; ".join(problems))

    changed = 0
    for correction in accepted:
        kind = _resolve_kind(correction)
        assert kind is not None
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
            _apply_pitch(note, correction["to"])
        elif kind == "duration":
            _apply_duration(note, correction["to"], divisions)
        else:
            measure = doc.part_measures(part)[correction["measure"] - 1]
            _apply_delete(measure, note, doc, divisions)
        changed += 1
    return changed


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
            problems.extend(f"corrections[{index}]: {problem}" for problem in found)
            continue
        try:
            apply_corrections(working, [correction])
        except ValueError as error:
            problems.append(f"corrections[{index}]: {error}")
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


def _apply_pitch(note: ElementTree.Element, target: str) -> None:
    parsed = _parse_pitch(target)
    assert parsed is not None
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

    accidental_el = note.find("accidental")
    accidental_name = _ACCIDENTAL_TEXT.get(alter)
    if accidental_name is not None:
        if accidental_el is None:
            accidental_el = ElementTree.SubElement(note, "accidental")
        accidental_el.text = accidental_name
    elif accidental_el is not None:
        note.remove(accidental_el)


def _apply_duration(note: ElementTree.Element, target: str, divisions: float) -> None:
    parsed = _parse_duration(target)
    assert parsed is not None
    note_type, dots, beats = parsed
    ticks = int(round(float(beats) * divisions))
    duration_el = note.find("duration")
    if duration_el is None:
        duration_el = ElementTree.SubElement(note, "duration")
    duration_el.text = str(ticks)

    type_el = note.find("type")
    if type_el is None:
        type_el = ElementTree.SubElement(note, "type")
    type_el.text = note_type

    for existing_dot in list(note.findall("dot")):
        note.remove(existing_dot)
    if dots:
        type_idx = list(note).index(type_el) + 1
        for offset in range(dots):
            note.insert(type_idx + offset, ElementTree.Element("dot"))


__all__ = [
    "CORRECTION_KINDS",
    "apply_corrections",
    "load_corrections",
    "save_corrections",
    "validate_corrections",
    "verify_corrections",
]
