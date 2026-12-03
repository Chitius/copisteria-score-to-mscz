"""Ottava (8va/8vb/15ma/15mb) notation patch validation, application, and verification."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from .common import (
    OTTAVA_SUBTYPES,
    OTTAVA_SIZES,
    UNSUPPORTED_OTTAVA_SUBTYPES,
    _anchor_point,
    _chord_run_end,
    _direction_insertion_index,
    _measure_slots,
    _overlaps_range,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_evidence,
)


_OTTAVA_OCTAVE_DELTAS = {"8va": 1, "8vb": -1, "15ma": 2, "15mb": -2}


def _validate_ottava(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(
            patch, prefix, op="ottava", require_acceptance=require_acceptance
        )
    )
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    if patch.get("subtype") not in OTTAVA_SUBTYPES:
        reason = UNSUPPORTED_OTTAVA_SUBTYPES.get(patch.get("subtype"))
        if reason:
            problems.append(f"{prefix}: subtype {patch.get('subtype')!r} is not supported: {reason}")
        else:
            problems.append(f"{prefix}: subtype must be one of {sorted(OTTAVA_SUBTYPES)}")
    if not isinstance(patch.get("staff"), int) or patch["staff"] < 1:
        problems.append(f"{prefix}: staff must be a positive integer")
    if "shift_pitch" in patch and not isinstance(patch["shift_pitch"], bool):
        problems.append(f"{prefix}: shift_pitch must be a boolean")
    if patch.get("shift_pitch") and patch.get("mode") == "remove":
        problems.append(f"{prefix}: shift_pitch cannot be used with mode='remove'")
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
    problems.extend(_validate_evidence(patch, prefix))
    if (
        not problems
        and doc is not None
        and part is not None
        and (patch.get("mode") or "add") == "add"
    ):
        expected_type = OTTAVA_SUBTYPES[patch["subtype"]]
        expected_size = str(OTTAVA_SIZES[patch["subtype"]])
        bounds = _patch_bounds(patch)
        if bounds is not None:
            for span in _octave_shift_spans(doc, part_id=_part_id, staff=str(patch["staff"])):
                if (
                    span.get("type") == expected_type
                    and span.get("size") == expected_size
                    and _overlaps_range(span["start"], span["end"], bounds[0], bounds[1])
                ):
                    s = span["start"]
                    e = span["end"]
                    end_str = f"m{e['measure']}b{e['beat']:g}" if e else "end"
                    problems.append(
                        f"{prefix}: overlapping {patch['subtype']} already exists on staff {patch['staff']} "
                        f"(m{s['measure']}b{s['beat']:g}..{end_str}); use mode='replace' or omit duplicate add"
                    )
                    break
    return problems


def _apply_ottava(
    doc: Document,
    part_id: str,
    part: ElementTree.Element,
    patch: dict,
    next_number: int,
    trace: list | None = None,
) -> tuple[int, int]:
    measures = doc.part_measures(part)
    start = patch["start"]
    end = patch["end"]
    subtype = patch["subtype"]
    staff = str(patch["staff"])
    mode = patch.get("mode") or "add"
    changed = 0
    if mode in ("replace", "remove"):
        changed += remove_octave_shifts(
            doc, staff, part_id=part_id, start=start, end=end, trace=trace
        )
    if mode == "remove":
        return changed, next_number
    number = str(patch.get("number") or next_number)
    next_number += 1
    start_measure = measures[start["measure"] - 1]
    end_measure = measures[end["measure"] - 1]
    start_beat = float(start.get("beat") or 0)
    end_beat = float(end.get("beat") or 0)
    way = OTTAVA_SUBTYPES[subtype]
    size = OTTAVA_SIZES[subtype]
    if start["measure"] == end["measure"] and abs(end_beat - start_beat) <= 1e-6:
        divisions = doc.effective_divisions(start_measure, part)
        start_index = _direction_insertion_index(start_measure, start_beat, staff, divisions)
        stop_index = _chord_run_end(start_measure, start_index)
        start_measure.insert(stop_index, _octave_direction(staff, "stop", way, number, size))
        start_measure.insert(start_index, _octave_direction(staff, "start", way, number, size))
        shifted = (
            _shift_span_octaves(doc, part, staff, start, end, _OTTAVA_OCTAVE_DELTAS[subtype])
            if patch.get("shift_pitch")
            else 0
        )
        return changed + 2 + shifted, next_number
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
    shifted = (
        _shift_span_octaves(doc, part, staff, start, end, _OTTAVA_OCTAVE_DELTAS[subtype])
        if patch.get("shift_pitch")
        else 0
    )
    return changed + 2 + shifted, next_number


def _shift_span_octaves(
    doc: Document,
    part: ElementTree.Element,
    staff: str,
    start: dict,
    end: dict,
    delta_octaves: int,
) -> int:
    """Shift ``<pitch><octave>`` for pitched notes inside ``[start, end)`` on ``staff``."""
    measures = doc.part_measures(part)
    start_m, start_b = int(start["measure"]), float(start.get("beat") or 0)
    end_m, end_b = int(end["measure"]), float(end.get("beat") or 0)
    same_point = start_m == end_m and abs(end_b - start_b) <= 1e-6
    shifted = 0
    for m_num in range(start_m, end_m + 1):
        measure = measures[m_num - 1]
        divisions = doc.effective_divisions(measure, part)
        for event in doc.events(measure, divisions):
            if event.rest or event.staff != staff:
                continue
            if same_point:
                if abs(event.onset - start_b) > 1e-6:
                    continue
            else:
                if m_num == start_m and event.onset < start_b - 1e-6:
                    continue
                if m_num == end_m and event.onset >= end_b - 1e-6:
                    continue
            oct_el = event.element.find("pitch/octave")
            if oct_el is None or not (oct_el.text or "").strip().lstrip("-").isdigit():
                continue
            oct_el.text = str(int(oct_el.text.strip()) + delta_octaves)
            shifted += 1
    return shifted


def _verify_ottava(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    staff = str(patch.get("staff"))
    start_measure = (patch.get("start") or {}).get("measure")
    end_measure = (patch.get("end") or {}).get("measure")
    if patch.get("mode") == "remove":
        spans = _octave_shift_spans(doc, part_id=part_id, staff=staff)
        bounds = _patch_bounds(patch)
        remaining = [
            span
            for span in spans
            if bounds is None
            or _overlaps_range(span["start"], span["end"], bounds[0], bounds[1])
        ]
        return (
            [f"{prefix}: octave shift still present in m{start_measure}..m{end_measure}"]
            if remaining
            else []
        )
    shifts = list_octave_shifts(doc, part_id=part_id)
    expected_type = OTTAVA_SUBTYPES.get(patch.get("subtype"))
    expected_size = str(OTTAVA_SIZES.get(patch.get("subtype")))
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


def _octave_shift_spans(
    doc: Document, part_id: str | None = None, staff: str | None = None
) -> list[dict]:
    """Pair start/stop octave-shift directions into spanners with honest bounds.

    ``start``/``end`` are ``{"measure": n, "beat": b}`` points; ``end`` stays ``None`` for a start
    that was never stopped (the spanner then extends to the end of the part).  The private keys
    keep the element and its measure so the caller can retract exactly these directions.
    """
    spans: list[dict] = []
    open_spans: dict[str, dict] = {}
    active_part = None
    for current_part, part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        if active_part is not None and current_part != active_part:
            # Spanner numbers are per part; never pair a start with another part's stop.
            spans.extend(open_spans.values())
            open_spans.clear()
        active_part = current_part
        divisions = doc.effective_divisions(measure, part)
        slots = _measure_slots(measure)
        children = list(measure)
        for index, child in enumerate(children):
            if child.tag != "direction":
                continue
            shift = child.find("direction-type/octave-shift")
            if shift is None:
                continue
            note_staff = child.findtext("staff") or "1"
            if staff is not None and note_staff != staff:
                continue
            key = shift.get("number") or "1"
            point = {"measure": number, "beat": round(slots[index][1] / divisions, 4)}
            if shift.get("type") == "stop":
                span = open_spans.pop(key, None)
                if span is None:
                    # A stop with no start: keep it removable, as a zero-length span at its point.
                    spans.append(
                        {
                            "part": current_part,
                            "staff": note_staff,
                            "number": key,
                            "start": point,
                            "end": point,
                            "_start_measure": None,
                            "_start_element": None,
                            "_stop_measure": measure,
                            "_stop_element": child,
                        }
                    )
                    continue
                span["end"] = point
                span["_stop_measure"] = measure
                span["_stop_element"] = child
                spans.append(span)
            else:
                open_spans[key] = {
                    "part": current_part,
                    "staff": note_staff,
                    "number": key,
                    "type": shift.get("type"),
                    "size": str(shift.get("size") or "8"),
                    "start": point,
                    "end": None,
                    "_start_measure": measure,
                    "_start_element": child,
                    "_stop_measure": None,
                    "_stop_element": None,
                }
    spans.extend(open_spans.values())
    return spans


def _patch_bounds(patch: dict) -> tuple[tuple[int, float], tuple[int, float]] | None:
    start = patch.get("start")
    end = patch.get("end")
    if not isinstance(start, dict) or not isinstance(end, dict):
        return None
    if not isinstance(start.get("measure"), int) or not isinstance(end.get("measure"), int):
        return None
    return _anchor_point(start), _anchor_point(end)


def remove_octave_shifts(
    doc: Document,
    staff: str,
    part_id: str | None = None,
    *,
    start: dict | None = None,
    end: dict | None = None,
    trace: list | None = None,
) -> int:
    """Remove octave-shift directions on one staff; returns directions removed.

    With ``start``/``end`` anchors only the spanners that overlap that range go away, so two
    non-overlapping ``replace`` patches on the same staff no longer overwrite each other.  Every
    removed spanner is written to ``trace`` (range included) before it is dropped.
    """
    spans = _octave_shift_spans(doc, part_id=part_id, staff=staff)
    bounds = None
    if isinstance(start, dict) and isinstance(end, dict):
        bounds = (_anchor_point(start), _anchor_point(end))
    removed = 0
    for span in spans:
        if bounds is not None and not _overlaps_range(span["start"], span["end"], *bounds):
            continue
        if trace is not None:
            trace.append(
                {
                    "op": "ottava",
                    "action": "remove-span",
                    "staff": span["staff"],
                    "number": span["number"],
                    "start": dict(span["start"]),
                    "end": dict(span["end"]) if span["end"] else None,
                }
            )
        removed += _drop_span(span)
    return removed


def _drop_span(span: dict) -> int:
    removed = 0
    for measure_key, element_key in (
        ("_start_measure", "_start_element"),
        ("_stop_measure", "_stop_element"),
    ):
        measure = span.get(measure_key)
        element = span.get(element_key)
        if measure is not None and element is not None:
            measure.remove(element)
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
    # rule with size 15 / 22.  MuseScore 4.6.5 requires `size` on BOTH start and stop: omitting
    # `size` on stop still creates the <Ottava> spanner, but fails to subtract the octave offset
    # from <Note><pitch>, leaving every note inside the bracket one octave too high on the staff.
    placement = "below" if direction == "up" else "above"
    direction_element = ElementTree.Element("direction", {"placement": placement})
    direction_type = ElementTree.SubElement(direction_element, "direction-type")
    attributes = {
        "type": direction if kind == "start" else "stop",
        "number": number,
        "size": str(size),
    }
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
    index = _direction_insertion_index(measure, beat, staff, divisions)
    measure.insert(index, direction_element)


def _next_octave_number(doc: Document, part_id: str | None = None) -> int:
    used = []
    scope = doc.part_by_id(part_id) if part_id is not None else doc.root
    for element in scope.iter("octave-shift"):
        value = element.get("number")
        if value and value.isdigit():
            used.append(int(value))
    return max(used, default=0) + 1
