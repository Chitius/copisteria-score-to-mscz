"""Evidence-backed add/replace/remove of one slur between two exact note anchors."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from ..core.pairing import Endpoint, pair_endpoints
from .common import (
    _insert_notation_child,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_anchor,
    _validate_evidence,
)
from .ties import _anchor_matches, _select_note_pair, _valid_pitch, _valid_point


def _validate_slur(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(patch, prefix, op="slur", require_acceptance=require_acceptance)
    )
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    staff = patch.get("staff")
    if not _positive_integer(staff):
        problems.append(f"{prefix}: staff must be a positive integer")

    start = patch.get("start")
    end = patch.get("end")
    for label, anchor in (("start", start), ("end", end)):
        problems.extend(_validate_anchor(anchor, prefix, label, measure_count))
        if not _valid_pitch(anchor):
            problems.append(f"{prefix}: {label}.pitch is required")
    if _valid_point(start) and _valid_point(end):
        if (end["measure"], float(end["beat"])) <= (
            start["measure"],
            float(start["beat"]),
        ):
            problems.append(f"{prefix}: end must be strictly after start")

    if doc is not None and part is not None and _positive_integer(staff):
        for label, anchor in (("start", start), ("end", end)):
            if not _valid_point(anchor) or not _valid_pitch(anchor):
                continue
            if anchor["measure"] > measure_count:
                continue
            _matches, anchor_problems = _anchor_matches(
                doc, part, str(staff), anchor, label, prefix
            )
            problems.extend(anchor_problems)
    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _exact_slur_pair(selected) -> tuple[str, ElementTree.Element, ElementTree.Element] | None:
    start_note, stop_note = selected
    starts = [
        slur
        for slur in start_note.findall("notations/slur")
        if slur.get("type") == "start"
    ]
    stops = [
        slur
        for slur in stop_note.findall("notations/slur")
        if slur.get("type") == "stop"
    ]
    shared = {slur.get("number") or "1" for slur in starts} & {
        slur.get("number") or "1" for slur in stops
    }
    if len(shared) != 1:
        return None
    number = shared.pop()
    matching_starts = [slur for slur in starts if (slur.get("number") or "1") == number]
    matching_stops = [slur for slur in stops if (slur.get("number") or "1") == number]
    if len(matching_starts) != 1 or len(matching_stops) != 1:
        return None
    return number, matching_starts[0], matching_stops[0]


def _remove_slur_pair(
    part_id: str,
    patch: dict,
    selected,
    pair,
    trace: list | None,
) -> int:
    number, start_slur, stop_slur = pair
    for note, slur in zip(selected, (start_slur, stop_slur)):
        notations = note.find("notations")
        notations.remove(slur)
        if len(notations) == 0:
            note.remove(notations)
    if trace is not None:
        trace.append(
            {
                "op": "slur",
                "action": "remove-span",
                "part": part_id,
                "staff": str(patch["staff"]),
                "number": number,
                "start": dict(patch["start"]),
                "end": dict(patch["end"]),
            }
        )
    return 2


def _add_slur_pair(doc: Document, part_id: str, selected) -> int:
    used = {
        slur.get("number") or "1"
        for slur in doc.part_by_id(part_id).iter("slur")
    }
    number = 1
    while str(number) in used:
        number += 1
    number = str(number)
    for note, kind in zip(selected, ("start", "stop")):
        _insert_notation_child(
            note, ElementTree.Element("slur", {"type": kind, "number": number})
        )
    return 2


def _apply_slur(
    doc: Document,
    part_id: str,
    part: ElementTree.Element,
    patch: dict,
    trace: list | None = None,
) -> int:
    selected = _select_note_pair(doc, part, patch)
    if selected is None:
        return 0
    pair = _exact_slur_pair(selected)
    has_start = any(
        slur.get("type") == "start"
        for slur in selected[0].findall("notations/slur")
    )
    has_stop = any(
        slur.get("type") == "stop"
        for slur in selected[1].findall("notations/slur")
    )
    if pair is None and (has_start or has_stop):
        # Do not turn one side of another phrase into the requested pair.
        return 0

    mode = patch.get("mode") or "add"
    if mode == "remove":
        if pair is None:
            return 0
        return _remove_slur_pair(part_id, patch, selected, pair, trace)
    if mode == "add" and pair is not None:
        return 0

    changed = 0
    if mode == "replace" and pair is not None:
        changed += _remove_slur_pair(part_id, patch, selected, pair, trace)
    changed += _add_slur_pair(doc, part_id, selected)
    return changed


def _slur_partners(doc: Document, part: ElementTree.Element) -> dict:
    endpoints = []
    for measure_number, measure in enumerate(doc.part_measures(part), start=1):
        divisions = doc.effective_divisions(measure, part)
        for event in doc.events(measure, divisions):
            for slur in event.element.findall("notations/slur"):
                kind = slur.get("type")
                if kind not in ("start", "stop"):
                    continue
                endpoints.append(
                    Endpoint(
                        key=(slur.get("number") or "1"),
                        position=(measure_number, round(event.onset, 4)),
                        kind=kind,
                        payload=slur,
                    )
                )
    endpoints.sort(key=lambda endpoint: (endpoint.position, 0 if endpoint.kind == "stop" else 1))
    partners = {}
    for start, stop in pair_endpoints(endpoints).pairs:
        partners[start.payload] = stop.payload
        partners[stop.payload] = start.payload
    return partners


def _verify_slur(doc: Document, patch: dict, prefix: str) -> list[str]:
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    selected = _select_note_pair(doc, part, patch)
    if selected is None:
        return [f"{prefix}: slur anchor notes must each match exactly one pitched note"]
    pair = _exact_slur_pair(selected)
    if (patch.get("mode") or "add") == "remove":
        target_starts = {
            slur
            for slur in selected[0].findall("notations/slur")
            if slur.get("type") == "start"
        }
        target_stops = {
            slur
            for slur in selected[1].findall("notations/slur")
            if slur.get("type") == "stop"
        }
        partners = _slur_partners(doc, part)
        residual_start = any(
            partners.get(slur) is None or partners[slur] in target_stops
            for slur in target_starts
        )
        residual_stop = any(
            partners.get(slur) is None or partners[slur] in target_starts
            for slur in target_stops
        )
        if residual_start or residual_stop:
            return [
                f"{prefix}: slur still present at m{patch['start']['measure']} "
                f"beat {patch['start']['beat']} staff {patch.get('staff')}"
            ]
        return []
    if pair is None:
        return [
            f"{prefix}: slur missing at m{patch['start']['measure']} beat "
            f"{patch['start']['beat']} -> m{patch['end']['measure']} beat "
            f"{patch['end']['beat']} staff {patch.get('staff')}"
        ]
    return []
