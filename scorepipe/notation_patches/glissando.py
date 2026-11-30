"""Glissando notation patch validation, application, verification, and inspection."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from .common import (
    GLISSANDO_LINE_TYPES,
    _anchor_point,
    _find_base_events_at,
    _insert_notation_child,
    _next_direction_number,
    _overlaps_range,
    _positive_integer,
    _resolve_patch_part,
    _validate_anchor,
)


def _validate_glissando(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    if require_acceptance and patch.get("status") not in (None, "accepted"):
        problems.append(f"{prefix}: glissando patch must be accepted before apply")
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    if not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
    if patch.get("voice") is not None and (
        not isinstance(patch.get("voice"), str) or not patch["voice"].strip()
    ):
        problems.append(f"{prefix}: voice must be a non-empty string")
    if patch.get("line_type") not in (None, *GLISSANDO_LINE_TYPES):
        problems.append(f"{prefix}: line_type must be wavy/solid/dashed/dotted")
    if patch.get("text") is not None and not isinstance(patch.get("text"), str):
        problems.append(f"{prefix}: text must be a string")

    start = patch.get("start")
    end = patch.get("end")
    problems.extend(_validate_anchor(start, prefix, "start", measure_count))
    problems.extend(_validate_anchor(end, prefix, "end", measure_count))
    valid_bounds = (
        isinstance(start, dict)
        and isinstance(end, dict)
        and isinstance(start.get("measure"), int)
        and isinstance(end.get("measure"), int)
        and isinstance(start.get("beat"), (int, float))
        and isinstance(end.get("beat"), (int, float))
    )
    if valid_bounds and (end["measure"], float(end["beat"])) <= (
        start["measure"],
        float(start["beat"]),
    ):
        problems.append(f"{prefix}: end must be strictly after start")
    if doc is not None and part is not None and valid_bounds and _positive_integer(patch.get("staff")):
        measures = doc.part_measures(part)
        if 1 <= start["measure"] <= len(measures):
            if not _find_base_events_at(
                doc,
                measures[start["measure"] - 1],
                part,
                staff=str(patch["staff"]),
                beat=float(start["beat"]),
                voice=patch.get("voice"),
            ):
                problems.append(
                    f"{prefix}: no pitched note at start m{start['measure']} beat {start['beat']} staff {patch['staff']}"
                )
        if 1 <= end["measure"] <= len(measures):
            if not _find_base_events_at(
                doc,
                measures[end["measure"] - 1],
                part,
                staff=str(patch["staff"]),
                beat=float(end["beat"]),
                voice=patch.get("voice"),
            ):
                problems.append(
                    f"{prefix}: no pitched note at end m{end['measure']} beat {end['beat']} staff {patch['staff']}"
                )
    if not (patch.get("page") or patch.get("bbox") or patch.get("crop")):
        problems.append(f"{prefix}: page/bbox evidence is required")
    if not isinstance(patch.get("evidence"), str) or not patch["evidence"].strip():
        problems.append(f"{prefix}: evidence is required")
    return problems


def _next_glissando_number(doc: Document, part_id: str) -> int:
    return _next_direction_number(doc, "glissando", part_id)


def _apply_glissando(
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
    voice = patch.get("voice")
    mode = patch.get("mode") or "add"
    line_type = patch.get("line_type") or "wavy"
    text = patch.get("text")
    changed = 0

    if mode in ("replace", "remove"):
        changed += remove_glissandos(
            doc, staff, part_id=part_id, start=start, end=end, trace=trace
        )
    if mode == "remove":
        return changed, next_number

    start_events = _find_base_events_at(
        doc,
        measures[start["measure"] - 1],
        part,
        staff=staff,
        beat=float(start["beat"]),
        voice=voice,
    )
    end_events = _find_base_events_at(
        doc,
        measures[end["measure"] - 1],
        part,
        staff=staff,
        beat=float(end["beat"]),
        voice=voice,
    )
    if not start_events or not end_events:
        return changed, next_number

    number = str(next_number)
    start_el = ElementTree.Element(
        "glissando", {"line-type": line_type, "number": number, "type": "start"}
    )
    if text:
        start_el.text = text
    _insert_notation_child(start_events[0].element, start_el)

    stop_el = ElementTree.Element(
        "glissando", {"line-type": line_type, "number": number, "type": "stop"}
    )
    _insert_notation_child(end_events[0].element, stop_el)
    return changed + 2, next_number + 1


def _glissando_spans(
    doc: Document, part_id: str | None = None, staff: str | None = None
) -> list[dict]:
    """Pair start/stop glissando notations into spanners with honest ``(measure, beat)`` bounds.

    ``end`` stays ``None`` for a start that was never stopped (the line then extends to the end of
    the part).  The private keys keep the note and the ``<glissando>`` element so the caller can
    retract exactly these lines.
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
        for event in doc.events(measure, divisions):
            if staff is not None and event.staff != staff:
                continue
            for gliss in event.element.findall("notations/glissando"):
                key = gliss.get("number") or "1"
                point = {"measure": number, "beat": round(event.onset, 4)}
                if gliss.get("type") == "stop":
                    span = open_spans.pop(key, None)
                    if span is None:
                        # A stop with no start: keep it removable, as a zero-length span.
                        spans.append(
                            {
                                "part": current_part,
                                "staff": event.staff,
                                "number": key,
                                "start": point,
                                "end": point,
                                "_start_note": None,
                                "_start_element": None,
                                "_stop_note": event.element,
                                "_stop_element": gliss,
                            }
                        )
                        continue
                    span["end"] = point
                    span["_stop_note"] = event.element
                    span["_stop_element"] = gliss
                    spans.append(span)
                else:
                    open_spans[key] = {
                        "part": current_part,
                        "staff": event.staff,
                        "number": key,
                        "start": point,
                        "end": None,
                        "_start_note": event.element,
                        "_start_element": gliss,
                        "_stop_note": None,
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


def remove_glissandos(
    doc: Document,
    staff: str,
    *,
    part_id: str | None = None,
    start: dict | None = None,
    end: dict | None = None,
    trace: list | None = None,
) -> int:
    """Remove glissando notations on one staff; returns notations removed.

    With ``start``/``end`` anchors only the lines that overlap that range are retracted, so a
    ``remove`` for one passage leaves the other glissandi of the same staff alone.  Every removed
    span is written to ``trace`` before it is dropped.
    """
    spans = _glissando_spans(doc, part_id=part_id, staff=staff)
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
                    "op": "glissando",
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
    for note_key, element_key in (
        ("_start_note", "_start_element"),
        ("_stop_note", "_stop_element"),
    ):
        note = span.get(note_key)
        element = span.get(element_key)
        if note is None or element is None:
            continue
        notations = note.find("notations")
        if notations is not None and element in list(notations):
            notations.remove(element)
            removed += 1
            if len(notations) == 0:
                note.remove(notations)
    return removed


def _verify_glissando(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    staff = str(patch.get("staff"))
    start = patch["start"]
    end = patch["end"]
    items = [item for item in list_glissandos(doc, part_id=part_id) if item["staff"] == staff]
    if patch.get("mode") == "remove":
        bounds = _patch_bounds(patch)
        remaining = [
            span
            for span in _glissando_spans(doc, part_id=part_id, staff=staff)
            if bounds is None
            or _overlaps_range(span["start"], span["end"], bounds[0], bounds[1])
        ]
        if remaining:
            return [
                f"{prefix}: glissando still present in m{start['measure']}..m{end['measure']} "
                f"staff {staff}"
            ]
        return []
    starts = {
        item["number"]: item
        for item in items
        if item["type"] == "start"
        and item["measure"] == start["measure"]
        and abs(item["beat"] - float(start["beat"])) <= 1e-3
    }
    stops = {
        item["number"]: item
        for item in items
        if item["type"] == "stop"
        and item["measure"] == end["measure"]
        and abs(item["beat"] - float(end["beat"])) <= 1e-3
    }
    if not (set(starts) & set(stops)):
        return [
            f"{prefix}: glissando m{start['measure']}:{start['beat']}->m{end['measure']}:{end['beat']} missing"
        ]
    return []


def list_glissandos(doc: Document, part_id: str | None = None) -> list[dict]:
    """Read back glissando notations with measure/beat/staff positions."""
    result = []
    for current_part, part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        divisions = doc.effective_divisions(measure, part)
        for event in doc.events(measure, divisions):
            if event.chord or event.rest:
                continue
            for gliss in event.element.findall("notations/glissando"):
                result.append(
                    {
                        "part": current_part,
                        "measure": number,
                        "beat": round(event.onset, 4),
                        "staff": event.staff,
                        "voice": event.voice,
                        "type": gliss.get("type"),
                        "number": gliss.get("number"),
                        "line_type": gliss.get("line-type") or "wavy",
                        "text": (gliss.text or "").strip() or None,
                    }
                )
    return result
