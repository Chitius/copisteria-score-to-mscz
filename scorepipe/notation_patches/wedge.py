"""Wedge (crescendo/diminuendo hairpin) notation patch validation, application, and verification."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.directions import direction_onsets
from ..core.document import Document
from .common import (
    WEDGE_SUBTYPES,
    _anchor_point,
    _chord_run_end,
    _direction_insertion_index,
    _next_direction_number,
    _overlaps_range,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_anchor,
    _validate_evidence,
)


def _validate_wedge(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(
            patch, prefix, op="wedge", require_acceptance=require_acceptance
        )
    )
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    if patch.get("subtype") not in WEDGE_SUBTYPES:
        problems.append(f"{prefix}: subtype must be crescendo or diminuendo")
    if not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
    if patch.get("placement") not in (None, "above", "below"):
        problems.append(f"{prefix}: placement must be above/below")
    if patch.get("niente") is not None and not isinstance(patch.get("niente"), bool):
        problems.append(f"{prefix}: niente must be a boolean")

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

    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _apply_wedge(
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
    placement = patch.get("placement") or "below"
    niente = bool(patch.get("niente", False))
    changed = 0
    if mode in ("replace", "remove"):
        changed += remove_wedges(doc, staff, part_id=part_id, start=start, end=end, trace=trace)
    if mode == "remove":
        return changed, next_number

    number = str(patch.get("number") or next_number)
    next_number += 1

    start_measure = measures[start["measure"] - 1]
    end_measure = measures[end["measure"] - 1]
    start_el = _wedge_direction(staff, subtype, number, placement, niente=niente)
    stop_el = _wedge_direction(staff, "stop", number, placement, niente=False)

    start_beat = float(start.get("beat") or 0)
    end_beat = float(end.get("beat") or 0)
    start_index = _direction_insertion_index(
        start_measure, start_beat, staff, doc.effective_divisions(start_measure, part)
    )
    if start["measure"] == end["measure"] and abs(end_beat - start_beat) <= 1e-6:
        # A same-beat hairpin brackets one sonority: the stop belongs *after* the whole chord run,
        # never between the base note and its <chord/> members (that orphans every member).
        stop_index = _chord_run_end(start_measure, start_index)
        start_measure.insert(stop_index, stop_el)
        start_measure.insert(start_index, start_el)
    else:
        start_measure.insert(start_index, start_el)
        end_index = _direction_insertion_index(
            end_measure, end_beat, staff, doc.effective_divisions(end_measure, part)
        )
        end_measure.insert(end_index, stop_el)
    return changed + 2, next_number


def _wedge_direction(
    staff: str, wedge_type: str, number: str, placement: str, *, niente: bool
) -> ElementTree.Element:
    direction_el = ElementTree.Element("direction", {"placement": placement})
    direction_type = ElementTree.SubElement(direction_el, "direction-type")
    attrs = {"type": wedge_type, "number": number}
    if niente:
        attrs["niente"] = "yes"
    ElementTree.SubElement(direction_type, "wedge", attrs)
    ElementTree.SubElement(direction_el, "staff").text = staff
    return direction_el


def _verify_wedge(doc: Document, patch: dict, prefix: str) -> list[str]:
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
            for span in _wedge_spans(doc, part_id=part_id, staff=staff)
            if bounds is None
            or _overlaps_range(span["start"], span["end"], bounds[0], bounds[1])
        ]
        return (
            [f"{prefix}: wedge directions still present in m{start_measure}..m{end_measure}"]
            if remaining
            else []
        )

    wedges = list_wedges(doc, part_id=part_id)
    subtype = patch.get("subtype")
    starts = [
        (index, w)
        for index, w in enumerate(wedges)
        if w["staff"] == staff and w["type"] == subtype and w["measure"] == start_measure
    ]
    if not starts:
        return [f"{prefix}: wedge {subtype} start missing at m{start_measure} staff {staff}"]
    if not any(
        any(
            stop_index > start_index
            and stop["staff"] == staff
            and stop["type"] == "stop"
            and stop["number"] == start["number"]
            and stop["measure"] == end_measure
            for stop_index, stop in enumerate(wedges)
        )
        for start_index, start in starts
    ):
        return [f"{prefix}: wedge stop missing or does not match its start"]
    return []


def _wedge_spans(
    doc: Document, part_id: str | None = None, staff: str | None = None
) -> list[dict]:
    """Pair wedge directions into hairpin spanners with honest ``(measure, beat)`` bounds.

    MusicXML writes a hairpin as **two** ``<direction>`` elements -- a ``<wedge
    type="crescendo">``/``type="diminuendo"`` start and a ``<wedge type="stop">`` -- and the pair is
    what a ``replace``/``remove`` patch has to retract, not "every wedge direction in these
    measures" (that made two non-overlapping hairpins in one bar overwrite each other).

    Pairing strategy (MusicXML's ``number`` is optional):

    * numbered spanners pair with the ``stop`` of the same ``number`` on the same staff/part;
    * an unnumbered start pairs with the **most recent unmatched** unnumbered ``stop`` on the same
      staff -- "only one unnumbered spanner of a kind is open at a time", so this is the same as
      in-order pairing, and it is the only reading that keeps two sequential hairpins apart;
    * a ``stop`` with no start stays removable as a zero-length span at its own point;
    * a start that is never stopped has ``end`` ``None`` and therefore runs to the end of the part.

    ``_elements`` keeps every direction of the span (start and stop) so the caller can retract
    exactly these elements.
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
            wedge = direction.find("direction-type/wedge")
            if wedge is None:
                continue
            note_staff = direction.findtext("staff") or "1"
            if staff is not None and note_staff != staff:
                continue
            point = {
                "measure": number,
                "beat": round(onsets.get(id(direction), 0) / divisions, 4),
            }
            key = wedge.get("number")
            if wedge.get("type") == "stop":
                span = None
                if key:
                    span = open_numbered.pop((note_staff, key), None)
                else:
                    stack = open_unnumbered.get(note_staff) or []
                    if stack:
                        span = stack.pop()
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
                span["end"] = point
                span["_elements"].append((measure, direction))
                spans.append(span)
                continue
            span = {
                "part": current_part,
                "staff": note_staff,
                "number": key or "1",
                "start": point,
                "end": None,
                "_elements": [(measure, direction)],
            }
            if key:
                # Two starts with one number (illegal, but OMR writes it): the earlier one can never
                # be stopped any more, so it becomes an unterminated span instead of being dropped.
                previous = open_numbered.pop((note_staff, key), None)
                if previous is not None:
                    spans.append(previous)
                open_numbered[(note_staff, key)] = span
            else:
                open_unnumbered.setdefault(note_staff, []).append(span)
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


def remove_wedges(
    doc: Document,
    staff: str,
    part_id: str | None = None,
    *,
    start: dict | None = None,
    end: dict | None = None,
    trace: list | None = None,
) -> int:
    """Remove wedge directions on one staff; returns directions removed.

    With ``start``/``end`` anchors only the hairpins that overlap that range are retracted, so two
    non-overlapping ``replace`` patches on the same staff no longer overwrite each other.  Every
    removed spanner is written to ``trace`` (range and staff/number included) before it is dropped.
    """
    spans = _wedge_spans(doc, part_id=part_id, staff=staff)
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
                    "op": "wedge",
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


def list_wedges(doc: Document, part_id: str | None = None) -> list[dict]:
    """Read back wedge directions in document order."""
    result = []
    for current_part, _part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        for direction in measure.findall("direction"):
            wedge = direction.find("direction-type/wedge")
            if wedge is None:
                continue
            result.append(
                {
                    "part": current_part,
                    "measure": number,
                    "staff": direction.findtext("staff") or "1",
                    "type": wedge.get("type"),
                    "number": wedge.get("number") or "1",
                }
            )
    return result


def _next_wedge_number(doc: Document, part_id: str | None = None) -> int:
    return _next_direction_number(doc, "wedge", part_id)
