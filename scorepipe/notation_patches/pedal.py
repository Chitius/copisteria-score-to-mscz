"""Pedal notation patch validation, application, verification, and inspection."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.directions import direction_onsets
from ..core.document import Document
from .common import (
    _anchor_point,
    _direction_insertion_index,
    _next_direction_number,
    _overlaps_range,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_anchor,
    _validate_evidence,
)


def _validate_pedal(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(
            patch, prefix, op="pedal", require_acceptance=require_acceptance
        )
    )
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    if not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
    if patch.get("placement") not in (None, "above", "below"):
        problems.append(f"{prefix}: placement must be above/below")
    if patch.get("line") is not None and not isinstance(patch.get("line"), bool):
        problems.append(f"{prefix}: line must be a boolean")

    start = patch.get("start")
    end = patch.get("end")
    problems.extend(_validate_anchor(start, prefix, "start", measure_count))
    problems.extend(_validate_anchor(end, prefix, "end", measure_count))
    if (
        isinstance(start, dict)
        and isinstance(end, dict)
        and isinstance(start.get("measure"), int)
        and isinstance(end.get("measure"), int)
        and isinstance(start.get("beat"), (int, float))
        and isinstance(end.get("beat"), (int, float))
        and (end["measure"], float(end["beat"])) < (start["measure"], float(start["beat"]))
    ):
        problems.append(f"{prefix}: end must not be before start")

    changes = patch.get("changes")
    if changes is not None:
        if not isinstance(changes, list):
            problems.append(f"{prefix}: changes must be an array")
        else:
            for index, change in enumerate(changes):
                problems.extend(
                    _validate_anchor(change, prefix, f"changes[{index}]", measure_count)
                )
                if (
                    isinstance(change, dict)
                    and isinstance(start, dict)
                    and isinstance(end, dict)
                    and isinstance(change.get("measure"), int)
                    and isinstance(start.get("measure"), int)
                    and isinstance(end.get("measure"), int)
                    and isinstance(change.get("beat"), (int, float))
                    and isinstance(start.get("beat"), (int, float))
                    and isinstance(end.get("beat"), (int, float))
                ):
                    point = (change["measure"], float(change["beat"]))
                    start_pt = (start["measure"], float(start["beat"]))
                    end_pt = (end["measure"], float(end["beat"]))
                    if not (start_pt < point < end_pt):
                        problems.append(
                            f"{prefix}: changes[{index}] must fall strictly between start and end"
                        )

    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _apply_pedal(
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
    staff = str(patch["staff"])
    mode = patch.get("mode") or "add"
    placement = patch.get("placement") or "below"
    use_line = patch.get("line", True)
    changed = 0
    if mode in ("replace", "remove"):
        changed += remove_pedals(doc, staff, part_id=part_id, start=start, end=end, trace=trace)
    if mode == "remove":
        return changed, next_number

    number = str(patch.get("number") or next_number)
    next_number += 1

    events: list[tuple[dict, str]] = [(start, "start")]
    for change in patch.get("changes") or []:
        events.append((change, "change"))
    events.append((end, "stop"))

    for anchor, kind in events:
        measure = measures[anchor["measure"] - 1]
        divisions = doc.effective_divisions(measure, part)
        direction_el = _pedal_direction(staff, kind, number, placement, use_line)
        index = _direction_insertion_index(measure, float(anchor.get("beat") or 0), staff, divisions)
        measure.insert(index, direction_el)
        changed += 1
    return changed, next_number


def _pedal_direction(
    staff: str, kind: str, number: str, placement: str, use_line: bool
) -> ElementTree.Element:
    direction_el = ElementTree.Element("direction", {"placement": placement})
    direction_type = ElementTree.SubElement(direction_el, "direction-type")
    attrs = {
        "type": kind,
        "number": number,
        "line": "yes" if use_line else "no",
        "sign": "no" if use_line else "yes",
    }
    ElementTree.SubElement(direction_type, "pedal", attrs)
    ElementTree.SubElement(direction_el, "staff").text = staff
    return direction_el


def _verify_pedal(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    staff = str(patch.get("staff"))
    start_measure = (patch.get("start") or {}).get("measure")
    end_measure = (patch.get("end") or {}).get("measure")
    if patch.get("mode") == "remove":
        bounds = _patch_bounds(patch)
        remaining = [
            span
            for span in _pedal_spans(doc, part_id=part_id, staff=staff)
            if bounds is None
            or _overlaps_range(span["start"], span["end"], bounds[0], bounds[1])
        ]
        return (
            [f"{prefix}: pedal directions still present in m{start_measure}..m{end_measure}"]
            if remaining
            else []
        )

    pedals = list_pedals(doc, part_id=part_id)

    starts = [
        (index, p)
        for index, p in enumerate(pedals)
        if p["staff"] == staff and p["type"] == "start" and p["measure"] == start_measure
    ]
    if not starts:
        return [f"{prefix}: pedal start missing at m{start_measure} staff {staff}"]
    for start_index, start_p in starts:
        stops = [
            stop_index
            for stop_index, stop_p in enumerate(pedals)
            if stop_index > start_index
            and stop_p["staff"] == staff
            and stop_p["type"] == "stop"
            and stop_p["number"] == start_p["number"]
            and stop_p["measure"] == end_measure
        ]
        if not stops:
            continue
        stop_index = stops[0]
        between = pedals[start_index + 1 : stop_index]
        missing_change = False
        for change in patch.get("changes") or []:
            if not any(
                p["staff"] == staff
                and p["type"] == "change"
                and p["number"] == start_p["number"]
                and p["measure"] == change["measure"]
                for p in between
            ):
                missing_change = True
                break
        if not missing_change:
            return []
    return [f"{prefix}: pedal stop/change missing or does not match its start"]


def _pedal_spans(
    doc: Document, part_id: str | None = None, staff: str | None = None
) -> list[dict]:
    """Pair pedal directions into pedal spans with honest ``(measure, beat)`` bounds.

    MusicXML writes a pedal as a series of ``<direction>`` elements: ``<pedal type="start">``,
    optional ``type="change"``/``type="continue"``/``type="resume"``/``type="discontinue"``, and
    ``<pedal type="stop">``.  A ``replace``/``remove`` patch has to retract the whole series -- an
    orphaned ``change`` with no pedal down is exactly the defect that motivated the span model.

    Pairing strategy (MusicXML's ``number`` is optional):

    * numbered spans pair with the ``stop`` of the same ``number`` on the same staff/part;
    * unnumbered pedals pair with the **most recent unmatched** unnumbered pedal on that staff --
      one unnumbered pedal is down at a time, so in-order pairing and this agree for the common
      ``start ... stop`` case and it keeps two sequential pedals in one bar apart;
    * ``change``/``continue``/``resume``/``discontinue`` join the open span on their staff; with
      nothing open they stay removable as a zero-length span at their own point;
    * a ``stop`` with no start stays removable as a zero-length span;
    * a start that is never stopped has ``end`` ``None`` and runs to the end of the part.

    ``_elements`` keeps every direction of the span so the caller can retract exactly these
    elements.
    """
    spans: list[dict] = []
    open_numbered: dict[tuple[str, str], dict] = {}
    open_unnumbered: dict[str, list[dict]] = {}
    active_part = None
    for current_part, part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        if active_part is not None and current_part != active_part:
            # Spanner numbers are per part; never pair a start with another part's stop.
            spans.extend(open_numbered.values())
            open_numbered.clear()
            for stack in open_unnumbered.values():
                spans.extend(stack)
            open_unnumbered.clear()
        active_part = current_part
        divisions = doc.effective_divisions(measure, part) or 1
        onsets = direction_onsets(measure)
        for direction in measure.findall("direction"):
            pedal = direction.find("direction-type/pedal")
            if pedal is None:
                continue
            note_staff = direction.findtext("staff") or "1"
            if staff is not None and note_staff != staff:
                continue
            point = {
                "measure": number,
                "beat": round(onsets.get(id(direction), 0) / divisions, 4),
            }
            kind = pedal.get("type")
            key = pedal.get("number")
            if kind == "start":
                span = {
                    "part": current_part,
                    "staff": note_staff,
                    "number": key or "1",
                    "start": point,
                    "end": None,
                    "_elements": [(measure, direction)],
                }
                if key:
                    # Two starts with one number (illegal, but OMR writes it): the earlier one can
                    # never be stopped any more, so it becomes an unterminated span.
                    previous = open_numbered.pop((note_staff, key), None)
                    if previous is not None:
                        spans.append(previous)
                    open_numbered[(note_staff, key)] = span
                else:
                    open_unnumbered.setdefault(note_staff, []).append(span)
                continue
            if key:
                span = open_numbered.get((note_staff, key))
            else:
                stack = open_unnumbered.get(note_staff) or []
                span = stack[-1] if stack else None
            if span is None:
                spans.append(
                    {
                        "part": current_part,
                        "staff": note_staff,
                        "number": key or "1",
                        "start": point,
                        "end": point,
                        "_elements": [(measure, direction)],
                    }
                )
                continue
            span["_elements"].append((measure, direction))
            if kind != "stop":
                continue
            span["end"] = point
            if key:
                open_numbered.pop((note_staff, key), None)
            else:
                stack = open_unnumbered.get(note_staff) or []
                if stack and stack[-1] is span:
                    stack.pop()
            spans.append(span)
    spans.extend(open_numbered.values())
    for stack in open_unnumbered.values():
        spans.extend(stack)
    return spans


def _patch_bounds(patch: dict) -> tuple[tuple[int, float], tuple[int, float]] | None:
    start = patch.get("start")
    end = patch.get("end")
    if not isinstance(start, dict) or not isinstance(end, dict):
        return None
    if not isinstance(start.get("measure"), int) or not isinstance(end.get("measure"), int):
        return None
    return _anchor_point(start), _anchor_point(end)


def remove_pedals(
    doc: Document,
    staff: str,
    part_id: str | None = None,
    *,
    start: dict | None = None,
    end: dict | None = None,
    trace: list | None = None,
) -> int:
    """Remove pedal directions on one staff; returns directions removed.

    With ``start``/``end`` anchors only the pedals that overlap that range are retracted (start,
    change(s) and stop together), so a ``remove`` for one passage leaves a neighbouring pedal in
    the same bar alone.  Every removed span is written to ``trace`` before it is dropped.
    """
    spans = _pedal_spans(doc, part_id=part_id, staff=staff)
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
                    "op": "pedal",
                    "action": "remove-span",
                    "staff": span["staff"],
                    "number": span["number"],
                    "start": dict(span["start"]),
                    "end": dict(span["end"]) if span["end"] else None,
                }
            )
        for measure, element in span["_elements"]:
            measure.remove(element)
            removed += 1
    return removed


def list_pedals(doc: Document, part_id: str | None = None) -> list[dict]:
    """Read back pedal directions in document order."""
    result = []
    for current_part, _part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        for direction in measure.findall("direction"):
            pedal = direction.find("direction-type/pedal")
            if pedal is None:
                continue
            result.append(
                {
                    "part": current_part,
                    "measure": number,
                    "staff": direction.findtext("staff") or "1",
                    "type": pedal.get("type"),
                    "number": pedal.get("number") or "1",
                    "line": pedal.get("line"),
                }
            )
    return result


def _next_pedal_number(doc: Document, part_id: str | None = None) -> int:
    return _next_direction_number(doc, "pedal", part_id)
