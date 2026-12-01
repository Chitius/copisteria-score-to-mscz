"""Evidence-backed add/replace/remove of one tie between two exact note anchors."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from .common import (
    _insert_notation_child,
    _pitch_name,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_anchor,
    _validate_evidence,
)


def _valid_point(anchor) -> bool:
    return (
        isinstance(anchor, dict)
        and _positive_integer(anchor.get("measure"))
        and not isinstance(anchor.get("beat"), bool)
        and isinstance(anchor.get("beat"), (int, float))
        and anchor["beat"] >= 0
    )


def _valid_pitch(anchor) -> bool:
    return (
        isinstance(anchor, dict)
        and isinstance(anchor.get("pitch"), str)
        and len(anchor["pitch"].strip()) >= 2
    )


def _matching_notes(
    doc: Document,
    measure: ElementTree.Element,
    part: ElementTree.Element,
    *,
    staff: str,
    anchor: dict,
) -> list:
    divisions = doc.effective_divisions(measure, part)
    return [
        event
        for event in doc.events(measure, divisions)
        if not event.rest
        and event.staff == staff
        and abs(event.onset - float(anchor["beat"])) <= 1e-3
        and _pitch_name(event.element) == anchor["pitch"].strip()
    ]


def _anchor_matches(
    doc: Document,
    part: ElementTree.Element,
    staff: str,
    anchor: dict,
    label: str,
    prefix: str,
) -> tuple[list, list[str]]:
    measures = doc.part_measures(part)
    measure_number = anchor["measure"]
    if measure_number > len(measures):
        return [], [f"{prefix}: {label} anchor must match exactly one pitched note"]
    matches = _matching_notes(
        doc,
        measures[measure_number - 1],
        part,
        staff=staff,
        anchor=anchor,
    )
    if len(matches) != 1:
        return matches, [f"{prefix}: {label} anchor must match exactly one pitched note"]
    return matches, []


def _validate_tie(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(patch, prefix, op="tie", require_acceptance=require_acceptance)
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
    if _valid_pitch(start) and _valid_pitch(end):
        if start["pitch"].strip() != end["pitch"].strip():
            problems.append(f"{prefix}: start and end pitches must match")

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
        if (patch.get("mode") or "add") != "remove":
            selected = _select_note_events(doc, part, patch)
            if selected is not None and selected[0].voice != selected[1].voice:
                problems.append(f"{prefix}: tie endpoints must be in the same voice")
    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _select_note_events(doc: Document, part: ElementTree.Element, patch: dict):
    selected = []
    for label in ("start", "end"):
        anchor = patch.get(label)
        if not _valid_point(anchor) or not _valid_pitch(anchor):
            return None
        measures = doc.part_measures(part)
        if anchor["measure"] > len(measures):
            return None
        matches = _matching_notes(
            doc,
            measures[anchor["measure"] - 1],
            part,
            staff=str(patch["staff"]),
            anchor=anchor,
        )
        if len(matches) != 1:
            return None
        selected.append(matches[0])
    return selected[0], selected[1]


def _select_note_pair(
    doc: Document, part: ElementTree.Element, patch: dict
) -> tuple[ElementTree.Element, ElementTree.Element] | None:
    selected = _select_note_events(doc, part, patch)
    if selected is None:
        return None
    return selected[0].element, selected[1].element


def _target_elements(note: ElementTree.Element, kind: str) -> tuple[list, list]:
    ties = [tie for tie in note.findall("tie") if tie.get("type") == kind]
    tieds = [tied for tied in note.findall("notations/tied") if tied.get("type") == kind]
    return ties, tieds


def _remove_tie_pair(part_id: str, patch: dict, selected, trace: list | None) -> int:
    start_ties, start_tieds = _target_elements(selected[0], "start")
    end_ties, end_tieds = _target_elements(selected[1], "stop")
    removals = [(selected[0], element) for element in (*start_ties, *start_tieds)]
    removals.extend((selected[1], element) for element in (*end_ties, *end_tieds))
    for note, element in removals:
        parent = note if element.tag == "tie" else note.find("notations")
        parent.remove(element)
    for note in selected:
        notations = note.find("notations")
        if notations is not None and len(notations) == 0:
            note.remove(notations)
    if trace is not None:
        trace.append(
            {
                "op": "tie",
                "action": "remove-span",
                "part": part_id,
                "staff": str(patch["staff"]),
                "pitch": patch["start"]["pitch"].strip(),
                "start": dict(patch["start"]),
                "end": dict(patch["end"]),
            }
        )
    return len(removals)


def _add_tie_endpoint(note: ElementTree.Element, kind: str) -> int:
    changed = 0
    if not any(tie.get("type") == kind for tie in note.findall("tie")):
        duration = note.find("duration")
        position = list(note).index(duration) + 1 if duration is not None else 0
        note.insert(position, ElementTree.Element("tie", {"type": kind}))
        changed += 1
    if not any(tied.get("type") == kind for tied in note.findall("notations/tied")):
        _insert_notation_child(note, ElementTree.Element("tied", {"type": kind}))
        changed += 1
    return changed


def _apply_tie(
    doc: Document,
    part_id: str,
    part: ElementTree.Element,
    patch: dict,
    trace: list | None = None,
) -> int:
    events = _select_note_events(doc, part, patch)
    if events is None:
        return 0
    mode = patch.get("mode") or "add"
    if mode != "remove" and events[0].voice != events[1].voice:
        return 0
    selected = (events[0].element, events[1].element)
    start_ties, start_tieds = _target_elements(selected[0], "start")
    end_ties, end_tieds = _target_elements(selected[1], "stop")
    complete = bool(start_ties and end_ties)
    partial = bool(start_ties or start_tieds or end_ties or end_tieds) and not complete
    if partial:
        # Never complete or replace one side of what may be a different, longer tie.
        return 0
    if mode == "remove":
        # Both semantic endpoints must exist before either note is touched. A missing tied
        # engraving element is harmless and is cleaned up when present.
        if not complete:
            return 0
        return _remove_tie_pair(part_id, patch, selected, trace)

    changed = 0
    if mode == "replace" and complete:
        changed += _remove_tie_pair(part_id, patch, selected, trace)
    changed += _add_tie_endpoint(selected[0], "start")
    changed += _add_tie_endpoint(selected[1], "stop")
    return changed


def _verify_tie(doc: Document, patch: dict, prefix: str) -> list[str]:
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    problems: list[str] = []
    expected = (patch.get("mode") or "add") != "remove"
    if expected:
        selected = _select_note_events(doc, part, patch)
        if selected is not None and selected[0].voice != selected[1].voice:
            problems.append(f"{prefix}: tie endpoints must be in the same voice")
    for label, kind in (("start", "start"), ("end", "stop")):
        anchor = patch.get(label)
        if not _valid_point(anchor) or not _valid_pitch(anchor):
            problems.append(f"{prefix}: {label} anchor note missing after pipeline")
            continue
        matches, anchor_problems = _anchor_matches(
            doc, part, str(patch.get("staff")), anchor, label, prefix
        )
        if anchor_problems:
            problems.extend(anchor_problems)
            continue
        ties, tieds = _target_elements(matches[0].element, kind)
        if expected and (not ties or not tieds):
            problems.append(
                f"{prefix}: tie {kind} missing at m{anchor['measure']} "
                f"beat {anchor['beat']} staff {patch.get('staff')}"
            )
        elif not expected and (ties or tieds):
            problems.append(
                f"{prefix}: tie {kind} still present at m{anchor['measure']} "
                f"beat {anchor['beat']} staff {patch.get('staff')}"
            )
    return problems
