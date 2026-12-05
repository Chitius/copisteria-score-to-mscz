"""Harmony (chord symbol) notation patch validation, application, verification, and inspection."""

from __future__ import annotations

import re
from xml.etree import ElementTree

from ..core.document import Document
from ..core.measure_edit import onset_of
from .common import (
    HARMONY_KINDS,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_evidence,
)

_STEP_ALTER_RE = re.compile(r"^([A-Ga-g])(#{1,2}|b{1,2})?$")


def _parse_step_alter(value) -> tuple[str, int] | None:
    if not isinstance(value, str):
        return None
    match = _STEP_ALTER_RE.match(value.strip())
    if not match:
        return None
    step = match.group(1).upper()
    acc = match.group(2) or ""
    alter = acc.count("#") - acc.count("b")
    return step, alter


def _format_step_alter(step: str, alter: int) -> str:
    if alter > 0:
        return f"{step}{'#' * alter}"
    if alter < 0:
        return f"{step}{'b' * -alter}"
    return step


def _validate_harmony(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(patch, prefix, op="harmony", require_acceptance=require_acceptance)
    )
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    mode = patch.get("mode") or "add"
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    measure_num = patch.get("measure")
    if not _positive_integer(measure_num):
        problems.append(f"{prefix}: measure must be a positive integer")
    elif measure_count is not None and measure_num > measure_count:
        problems.append(f"{prefix}: measure exceeds {measure_count}")
    beat = patch.get("beat")
    if isinstance(beat, bool) or not isinstance(beat, (int, float)) or beat < 0:
        problems.append(f"{prefix}: beat must be non-negative")
    if patch.get("staff") is not None and not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
    if mode != "remove":
        if _parse_step_alter(patch.get("root")) is None:
            problems.append(f"{prefix}: root must be a pitch class like C, F#, or Bb")
        if patch.get("kind") not in (None, *HARMONY_KINDS):
            problems.append(f"{prefix}: unsupported harmony kind {patch.get('kind')!r}")
        if patch.get("bass") is not None and _parse_step_alter(patch.get("bass")) is None:
            problems.append(f"{prefix}: bass must be a pitch class like G or Eb")
        if patch.get("text") is not None and not isinstance(patch.get("text"), str):
            problems.append(f"{prefix}: text must be a string")
    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _harmony_matches_slot(
    harmony: ElementTree.Element,
    onset: float,
    *,
    beat: float,
    staff: str | None,
) -> bool:
    if abs(onset - beat) > 1e-3:
        return False
    h_staff = harmony.findtext("staff")
    if staff is not None and h_staff is not None and h_staff.strip() != staff:
        return False
    return True


def _insert_harmony_at_beat(
    measure: ElementTree.Element,
    harmony: ElementTree.Element,
    *,
    beat: float,
    divisions: float,
    staff: str | None,
) -> None:
    onsets = onset_of(measure, divisions)
    children = list(measure)
    for idx, child in enumerate(children):
        if child.tag not in ("note", "forward"):
            continue
        if staff is not None and child.tag == "note":
            note_staff = (child.findtext("staff") or "1").strip()
            if note_staff != staff:
                continue
        if child.tag == "note" and child.find("chord") is not None:
            continue
        if onsets.get(id(child), 0.0) >= beat - 1e-4:
            measure.insert(idx, harmony)
            return
    # Fallback: insert before trailing barline if any, else append.
    for idx, child in enumerate(children):
        if child.tag == "barline" and child.get("location") != "left":
            measure.insert(idx, harmony)
            return
    measure.append(harmony)


def _apply_harmony(
    doc: Document,
    part_id: str,
    part: ElementTree.Element,
    patch: dict,
) -> int:
    measure = doc.part_measures(part)[patch["measure"] - 1]
    divisions = doc.effective_divisions(measure, part)
    beat = float(patch["beat"])
    staff = str(patch["staff"]) if patch.get("staff") is not None else None
    mode = patch.get("mode") or "add"

    onsets = onset_of(measure, divisions)
    changed = 0
    if mode in ("replace", "remove"):
        for child in list(measure.findall("harmony")):
            if _harmony_matches_slot(child, onsets.get(id(child), 0.0), beat=beat, staff=staff):
                measure.remove(child)
                changed += 1
    if mode == "remove":
        return changed

    parsed_root = _parse_step_alter(patch["root"])
    if parsed_root is None:
        raise ValueError(f"harmony patch: invalid root {patch['root']!r}")
    kind = patch.get("kind") or "major"
    parsed_bass = _parse_step_alter(patch["bass"]) if patch.get("bass") is not None else None
    text = patch.get("text")

    # Idempotence check at this slot.
    onsets = onset_of(measure, divisions)
    for existing in measure.findall("harmony"):
        if not _harmony_matches_slot(existing, onsets.get(id(existing), 0.0), beat=beat, staff=staff):
            continue
        e_step = (existing.findtext("root/root-step") or "").strip().upper()
        e_alter = int(float((existing.findtext("root/root-alter") or "0").strip()))
        e_kind = (existing.findtext("kind") or "").strip()
        e_bass_step = existing.findtext("bass/bass-step")
        e_bass_alter = int(float((existing.findtext("bass/bass-alter") or "0").strip())) if e_bass_step else 0
        e_bass = (e_bass_step.strip().upper(), e_bass_alter) if e_bass_step else None
        if (e_step, e_alter) == parsed_root and e_kind == kind and e_bass == parsed_bass:
            return changed

    harmony_el = ElementTree.Element("harmony")
    root_el = ElementTree.SubElement(harmony_el, "root")
    ElementTree.SubElement(root_el, "root-step").text = parsed_root[0]
    if parsed_root[1]:
        ElementTree.SubElement(root_el, "root-alter").text = str(parsed_root[1])
    kind_attrib = {"text": text} if text is not None else {}
    ElementTree.SubElement(harmony_el, "kind", kind_attrib).text = kind
    if parsed_bass is not None:
        bass_el = ElementTree.SubElement(harmony_el, "bass")
        ElementTree.SubElement(bass_el, "bass-step").text = parsed_bass[0]
        if parsed_bass[1]:
            ElementTree.SubElement(bass_el, "bass-alter").text = str(parsed_bass[1])
    if staff is not None:
        ElementTree.SubElement(harmony_el, "staff").text = staff

    _insert_harmony_at_beat(measure, harmony_el, beat=beat, divisions=divisions, staff=staff)
    return changed + 1


def list_harmonies(doc: Document, *, part_id: str | None = None) -> list[dict]:
    """List every ``<harmony>`` chord symbol in ``doc``."""
    found: list[dict] = []
    for pid, part, measure_num, measure in doc.iter_part_measures():
        if part_id is not None and pid != part_id:
            continue
        divisions = doc.effective_divisions(measure, part)
        onsets = onset_of(measure, divisions)
        for harmony in measure.findall("harmony"):
            r_step = (harmony.findtext("root/root-step") or "").strip().upper()
            r_alter = int(float((harmony.findtext("root/root-alter") or "0").strip())) if r_step else 0
            b_step = (harmony.findtext("bass/bass-step") or "").strip().upper()
            b_alter = int(float((harmony.findtext("bass/bass-alter") or "0").strip())) if b_step else 0
            kind_el = harmony.find("kind")
            found.append(
                {
                    "part": pid,
                    "measure": measure_num,
                    "beat": round(float(onsets.get(id(harmony), 0.0)), 4),
                    "staff": (harmony.findtext("staff") or "").strip() or None,
                    "root": _format_step_alter(r_step, r_alter) if r_step else None,
                    "kind": (kind_el.text or "").strip() if kind_el is not None else None,
                    "text": kind_el.get("text") if kind_el is not None else None,
                    "bass": _format_step_alter(b_step, b_alter) if b_step else None,
                }
            )
    return found


def _verify_harmony(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    mode = patch.get("mode") or "add"
    measure = patch.get("measure")
    beat = float(patch.get("beat", 0))
    staff = str(patch["staff"]) if patch.get("staff") is not None else None
    rows = [
        row
        for row in list_harmonies(doc, part_id=part_id)
        if row["measure"] == measure
        and abs(row["beat"] - beat) <= 1e-3
        and (staff is None or row["staff"] in (None, staff))
    ]
    if mode == "remove":
        if rows:
            return [f"{prefix}: harmony still present at m{measure} beat {beat}"]
        return []
    parsed_root = _parse_step_alter(patch.get("root"))
    wanted_root = _format_step_alter(*parsed_root) if parsed_root else None
    wanted_kind = patch.get("kind") or "major"
    if not any(row["root"] == wanted_root and row["kind"] == wanted_kind for row in rows):
        return [f"{prefix}: harmony {wanted_root} {wanted_kind} missing at m{measure} beat {beat}"]
    return []
