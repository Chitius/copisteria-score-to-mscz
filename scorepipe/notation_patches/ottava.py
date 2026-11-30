"""Ottava (8va/8vb/15ma/15mb) notation patch validation, application, and verification."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from .common import OTTAAVA_SUBTYPES, OTTAVA_SIZES, UNSUPPORTED_OTTAVA_SUBTYPES, _resolve_patch_part


def _validate_ottava(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    if require_acceptance:
        status = patch.get("status")
        if status not in (None, "accepted"):
            problems.append(f"{prefix}: ottava patch must be accepted before apply")
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    if patch.get("subtype") not in OTTAAVA_SUBTYPES:
        reason = UNSUPPORTED_OTTAVA_SUBTYPES.get(patch.get("subtype"))
        if reason:
            problems.append(f"{prefix}: subtype {patch.get('subtype')!r} is not supported: {reason}")
        else:
            problems.append(f"{prefix}: subtype must be one of {sorted(OTTAAVA_SUBTYPES)}")
    if not isinstance(patch.get("staff"), int) or patch["staff"] < 1:
        problems.append(f"{prefix}: staff must be a positive integer")
    start = patch.get("start") or {}
    end = patch.get("end") or {}
    for label, anchor in (("start", start), ("end", end)):
        if not isinstance(anchor, dict):
            problems.append(f"{prefix}: {label} must be an object")
            continue
        if not isinstance(anchor.get("measure"), int) or anchor["measure"] < 1:
            problems.append(f"{prefix}: {label}.measure must be positive")
        if measure_count is not None and anchor.get("measure", 0) > measure_count:
            problems.append(f"{prefix}: {label}.measure exceeds {measure_count}")
        if not isinstance(anchor.get("beat"), (int, float)) or anchor["beat"] < 0:
            problems.append(f"{prefix}: {label}.beat must be non-negative")
    if (
        isinstance(start.get("measure"), int)
        and isinstance(end.get("measure"), int)
        and (end["measure"], float(end.get("beat") or 0))
        < (start["measure"], float(start.get("beat") or 0))
    ):
        problems.append(f"{prefix}: end must not be before start")
    if not (patch.get("page") or patch.get("bbox") or patch.get("crop")):
        problems.append(f"{prefix}: page/bbox evidence is required")
    return problems


def _apply_ottava(
    doc: Document,
    part_id: str,
    part: ElementTree.Element,
    patch: dict,
    next_number: int,
) -> tuple[int, int]:
    measures = doc.part_measures(part)
    start = patch["start"]
    end = patch["end"]
    subtype = patch["subtype"]
    staff = str(patch["staff"])
    mode = patch.get("mode") or "add"
    changed = 0
    if mode in ("replace", "remove"):
        changed += remove_octave_shifts(doc, staff, part_id=part_id)
    if mode == "remove":
        return changed, next_number
    number = str(patch.get("number") or next_number)
    next_number += 1
    start_measure = measures[start["measure"] - 1]
    end_measure = measures[end["measure"] - 1]
    start_beat = float(start.get("beat") or 0)
    end_beat = float(end.get("beat") or 0)
    way = OTTAAVA_SUBTYPES[subtype]
    size = OTTAVA_SIZES[subtype]
    if start["measure"] == end["measure"] and abs(end_beat - start_beat) <= 1e-6:
        divisions = doc.effective_divisions(start_measure, part)
        start_index = _insertion_index(start_measure, start_beat, staff, divisions)
        stop_index = _chord_end_index(start_measure, start_index, staff)
        start_measure.insert(stop_index, _octave_direction(staff, "stop", way, number, size))
        start_measure.insert(start_index, _octave_direction(staff, "start", way, number, size))
        return changed + 2, next_number
    _insert_octave(
        start_measure,
        start_beat,
        staff,
        "start",
        way,
        number,
        doc.effective_divisions(start_measure, part),
        size,
    )
    _insert_octave(
        end_measure,
        end_beat,
        staff,
        "stop",
        way,
        number,
        doc.effective_divisions(end_measure, part),
        size,
    )
    return changed + 2, next_number


def _verify_ottava(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    if patch.get("mode") == "remove":
        return []
    shifts = list_octave_shifts(doc, part_id=part_id)
    staff = str(patch.get("staff"))
    expected_type = OTTAAVA_SUBTYPES.get(patch.get("subtype"))
    expected_size = str(OTTAVA_SIZES.get(patch.get("subtype")))
    start_measure = (patch.get("start") or {}).get("measure")
    end_measure = (patch.get("end") or {}).get("measure")
    starts = [
        (index, shift)
        for index, shift in enumerate(shifts)
        if shift["staff"] == staff
        and shift["type"] == expected_type
        and shift["size"] == expected_size
        and shift["measure"] == start_measure
    ]
    if not starts:
        return [f"{prefix}: ottava start missing or has the wrong type/size/measure"]
    if not any(
        any(
            stop_index > start_index
            and stop["staff"] == staff
            and stop["type"] == "stop"
            and stop["number"] == start["number"]
            and stop["measure"] == end_measure
            for stop_index, stop in enumerate(shifts)
        )
        for start_index, start in starts
    ):
        return [f"{prefix}: ottava stop missing or does not match its start"]
    return []


def remove_octave_shifts(doc: Document, staff: str, part_id: str | None = None) -> int:
    """Remove all octave-shift directions on one staff; returns directions removed."""
    removed = 0
    for measure in doc.measures(part_id):
        for direction in list(measure.findall("direction")):
            if direction.find("direction-type/octave-shift") is None:
                continue
            if (direction.findtext("staff") or "1") != staff:
                continue
            measure.remove(direction)
            removed += 1
    return removed


def list_octave_shifts(doc: Document, part_id: str | None = None) -> list[dict]:
    """Read back the octave shifts so a review can compare them with the page."""
    result = []
    for current_part, _part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        for direction in measure.findall("direction"):
            shift = direction.find("direction-type/octave-shift")
            if shift is None:
                continue
            result.append(
                {
                    "part": current_part,
                    "measure": number,
                    "staff": direction.findtext("staff") or "1",
                    "type": shift.get("type"),
                    "size": shift.get("size"),
                    "number": shift.get("number"),
                }
            )
    return result


def _octave_direction(
    staff: str, kind: str, direction: str, number: str, size: int = 8
) -> ElementTree.Element:
    # In MusicXML 4.0 (and MuseScore 4), 8vb uses type="up" and prints below the staff;
    # 8va uses type="down" and prints above the staff.  15ma/15mb/22ma/22mb follow the same
    # rule with size 15 / 22.
    placement = "below" if direction == "up" else "above"
    direction_element = ElementTree.Element("direction", {"placement": placement})
    direction_type = ElementTree.SubElement(direction_element, "direction-type")
    attributes = {"type": direction if kind == "start" else "stop", "number": number}
    if kind == "start":
        attributes["size"] = str(size)
    ElementTree.SubElement(direction_type, "octave-shift", attributes)
    ElementTree.SubElement(direction_element, "staff").text = staff
    return direction_element


def _insert_octave(
    measure,
    beat: float,
    staff: str,
    kind: str,
    direction: str,
    number: str,
    divisions: float,
    size: int = 8,
) -> None:
    direction_element = _octave_direction(staff, kind, direction, number, size)
    index = _insertion_index(measure, beat, staff, divisions)
    measure.insert(index, direction_element)


def _chord_end_index(measure, start_index: int, staff: str) -> int:
    """Return the index immediately after the note/chord starting at ``start_index``."""
    children = list(measure)
    if start_index >= len(children):
        return len(children)
    index = start_index + 1
    while index < len(children):
        child = children[index]
        if child.tag != "note" or child.find("chord") is None:
            break
        if (child.findtext("staff") or "1") != staff:
            break
        index += 1
    return index


def _insertion_index(measure, beat: float, staff: str, divisions: float) -> int:
    target = beat * divisions
    cursor = 0.0
    previous = None
    children = list(measure)
    for index, child in enumerate(children):
        if child.tag in ("backup", "forward"):
            value = int(child.findtext("duration") or 0)
            cursor += -value if child.tag == "backup" else value
            previous = None
            continue
        if child.tag != "note":
            continue
        text = child.findtext("duration")
        if text is None:
            continue
        duration = int(text)
        chord = child.find("chord") is not None
        onset = previous if chord and previous is not None else cursor
        if not chord:
            cursor += duration
        previous = onset
        note_staff = child.findtext("staff") or "1"
        if note_staff == staff and onset >= target - 1e-6:
            return index
    return len(children)


def _next_octave_number(doc: Document, part_id: str | None = None) -> int:
    used = []
    scope = doc.part_by_id(part_id) if part_id is not None else doc.root
    for element in scope.iter("octave-shift"):
        value = element.get("number")
        if value and value.isdigit():
            used.append(int(value))
    return max(used, default=0) + 1
