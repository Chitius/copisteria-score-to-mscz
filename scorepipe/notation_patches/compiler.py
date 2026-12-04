"""Patch validation, application, and post-pipeline verification."""

from __future__ import annotations

from ..core.document import Document
from .arpeggio import _apply_arpeggio, _next_arpeggio_number, _validate_arpeggio, _verify_arpeggio
from .chord import _apply_chord, _validate_chord, _verify_chord
from .clef import _apply_clef, _validate_clef, _verify_clef
from .keysig import _apply_key, _validate_key, _verify_key
from .common import (
    OTTAVA_SIZES,
    OTTAVA_SUBTYPES,
    _overlaps_range,
    _resolve_patch_part,
)
from .dynamic import _apply_dynamic, _validate_dynamic, _verify_dynamic
from .fermata import _apply_fermata, _validate_fermata, _verify_fermata
from .glissando import _apply_glissando, _next_glissando_number, _validate_glissando, _verify_glissando
from .harmony import _apply_harmony, _validate_harmony, _verify_harmony
from .lyric import _apply_lyric, _validate_lyric, _verify_lyric
from .navigation import _apply_navigation, _validate_navigation, _verify_navigation
from .ornament import _apply_ornament, _validate_ornament, _verify_ornament
from .ottava import _apply_ottava, _next_octave_number, _patch_bounds, _validate_ottava, _verify_ottava
from .parentheses import _apply_parentheses, _validate_parentheses, _verify_parentheses
from .pedal import _apply_pedal, _next_pedal_number, _validate_pedal, _verify_pedal
from .repeat import _apply_repeat, _validate_repeat, _verify_repeat
from .slurs import _apply_slur, _validate_slur, _verify_slur
from .ties import _apply_tie, _validate_tie, _verify_tie
from .tuplet import _apply_tuplet, _select_tuplet, _validate_tuplet, _verify_tuplet
from .volta import _apply_volta, _validate_volta, _verify_volta
from .wedge import _apply_wedge, _next_wedge_number, _validate_wedge, _verify_wedge


def validate_patches(
    payload: dict, doc: Document | None = None, *, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    patches = payload.get("patches")
    if not isinstance(patches, list):
        return ["patches must be an array"]
    tuplet_plans: list[tuple[int, dict]] = []
    added_dynamics: dict[tuple[str | None, int, float, str], int] = {}
    added_ottavas: list[tuple[int, str | None, str, str, str, tuple, tuple]] = []
    for index, patch in enumerate(patches):
        prefix = f"patches[{index}]"
        if not isinstance(patch, dict):
            problems.append(f"{prefix}: must be an object")
            continue
        op = patch.get("op")
        if op == "ottava":
            p_errs = _validate_ottava(patch, doc, prefix, require_acceptance)
            problems.extend(p_errs)
            if not p_errs:
                mode = patch.get("mode") or "add"
                part_id = _resolve_patch_part(patch, doc, prefix)[0]
                staff = str(patch["staff"])
                subtype = patch["subtype"]
                way = OTTAVA_SUBTYPES[subtype]
                size = str(OTTAVA_SIZES[subtype])
                bounds = _patch_bounds(patch)
                if mode in ("remove", "replace") and bounds is not None:
                    added_ottavas = [
                        item
                        for item in added_ottavas
                        if not (
                            item[1] == part_id
                            and item[2] == staff
                            and _overlaps_range(item[5], item[6], bounds[0], bounds[1])
                        )
                    ]
                if mode in ("add", "replace") and bounds is not None:
                    if mode == "add":
                        for prev_idx, p_part, p_staff, p_way, p_size, p_start, p_end in added_ottavas:
                            if (
                                p_part == part_id
                                and p_staff == staff
                                and p_way == way
                                and p_size == size
                                and _overlaps_range(p_start, p_end, bounds[0], bounds[1])
                            ):
                                problems.append(
                                    f"{prefix}: overlapping {subtype} add collides with patches[{prev_idx}]"
                                )
                                break
                    added_ottavas.append((index, part_id, staff, way, size, bounds[0], bounds[1]))
            continue
        if op == "pedal":
            problems.extend(_validate_pedal(patch, doc, prefix, require_acceptance))
            continue
        if op == "wedge":
            problems.extend(_validate_wedge(patch, doc, prefix, require_acceptance))
            continue
        if op == "dynamic":
            p_errs = _validate_dynamic(patch, doc, prefix, require_acceptance)
            problems.extend(p_errs)
            if not p_errs:
                mode = patch.get("mode") or "add"
                part_id = _resolve_patch_part(patch, doc, prefix)[0]
                dyn_key = (
                    part_id,
                    int(patch["measure"]),
                    round(float(patch["beat"]), 3),
                    str(patch["staff"]),
                )
                if mode in ("remove", "replace"):
                    added_dynamics.pop(dyn_key, None)
                if mode in ("add", "replace"):
                    if mode == "add" and dyn_key in added_dynamics:
                        problems.append(
                            f"{prefix}: duplicate dynamic add collides with patches[{added_dynamics[dyn_key]}]"
                        )
                    else:
                        added_dynamics[dyn_key] = index
            continue
        if op == "repeat":
            problems.extend(_validate_repeat(patch, doc, prefix, require_acceptance))
            continue
        if op == "volta":
            problems.extend(_validate_volta(patch, doc, prefix, require_acceptance))
            continue
        if op == "fermata":
            problems.extend(_validate_fermata(patch, doc, prefix, require_acceptance))
            continue
        if op == "navigation":
            problems.extend(_validate_navigation(patch, doc, prefix, require_acceptance))
            continue
        if op == "ornament":
            problems.extend(_validate_ornament(patch, doc, prefix, require_acceptance))
            continue
        if op == "glissando":
            problems.extend(_validate_glissando(patch, doc, prefix, require_acceptance))
            continue
        if op == "arpeggio":
            problems.extend(_validate_arpeggio(patch, doc, prefix, require_acceptance))
            continue
        if op == "parentheses":
            problems.extend(_validate_parentheses(patch, doc, prefix, require_acceptance))
            continue
        if op == "tie":
            problems.extend(_validate_tie(patch, doc, prefix, require_acceptance))
            continue
        if op == "slur":
            problems.extend(_validate_slur(patch, doc, prefix, require_acceptance))
            continue
        if op == "lyric":
            problems.extend(_validate_lyric(patch, doc, prefix, require_acceptance))
            continue
        if op == "harmony":
            problems.extend(_validate_harmony(patch, doc, prefix, require_acceptance))
            continue
        if op == "clef":
            problems.extend(_validate_clef(patch, doc, prefix))
            continue
        if op == "key":
            problems.extend(_validate_key(patch, doc, prefix))
            continue
        if op == "chord-normalize":
            problems.extend(_validate_chord(patch, doc, prefix))
            continue
        if op != "tuplet":
            problems.append(f"{prefix}: unsupported op {op!r}")
            continue
        plan, patch_problems = _validate_tuplet(patch, doc, prefix)
        problems.extend(patch_problems)
        if plan is None:
            continue
        for other_index, other in tuplet_plans:
            if plan["measure"] is other["measure"] and not (
                plan["end_index"] < other["start_index"]
                or plan["start_index"] > other["end_index"]
            ):
                problems.append(f"{prefix}: overlaps patches[{other_index}]")
                break
        else:
            tuplet_plans.append((index, plan))
    return problems


def apply_patches(doc: Document, payload: dict, *, trace: list | None = None) -> int:
    """Apply validated patches and return their reported change count.

    ``trace`` (optional) receives one entry per spanner that a ``replace``/``remove`` patch
    retracts, so a delivery can state exactly which existing marks it deleted.
    """
    next_number_by_part: dict[str, dict[str, int]] = {}
    patches = payload.get("patches") or []
    # Select every range before deleting forwards or changing durations shifts later onsets.
    tuplet_plans = {
        index: _select_tuplet(patch, doc, f"patches[{index}]")[0]
        for index, patch in enumerate(patches)
        if patch.get("op") == "tuplet"
    }
    changed = 0
    for index, patch in enumerate(patches):
        op = patch.get("op")
        if op == "tuplet":
            plan = tuplet_plans.get(index)
            if plan is None:
                # The tuplet check refused this span (e.g. the following <backup> cannot absorb
                # the new duration); applying it would move the next voice, so nothing is written.
                continue
            _apply_tuplet(plan)
            changed += 1
        elif op == "clef":
            changed += _apply_clef(doc, patch)
        elif op == "key":
            changed += _apply_key(doc, patch)
        elif op == "chord-normalize":
            part_id, part, _problems = _resolve_patch_part(patch, doc, f"patches[{index}]")
            assert part is not None and part_id is not None
            changed += _apply_chord(doc, part_id, part, patch)
        elif op in ("tie", "slur"):
            part_id, part, _problems = _resolve_patch_part(patch, doc, f"patches[{index}]")
            assert part is not None and part_id is not None
            if op == "tie":
                changed += _apply_tie(doc, part_id, part, patch, trace)
            else:
                changed += _apply_slur(doc, part_id, part, patch, trace)
        elif op in ("dynamic", "repeat", "volta", "fermata", "navigation", "ornament", "parentheses", "lyric", "harmony"):
            part_id, part, _problems = _resolve_patch_part(patch, doc, f"patches[{index}]")
            assert part is not None and part_id is not None
            if op == "dynamic":
                changed += _apply_dynamic(doc, part_id, part, patch)
            elif op == "repeat":
                changed += _apply_repeat(doc, part_id, part, patch)
            elif op == "volta":
                changed += _apply_volta(doc, part_id, part, patch)
            elif op == "fermata":
                changed += _apply_fermata(doc, part_id, part, patch)
            elif op == "navigation":
                changed += _apply_navigation(doc, part_id, part, patch)
            elif op == "ornament":
                changed += _apply_ornament(doc, part_id, part, patch)
            elif op == "lyric":
                changed += _apply_lyric(doc, part_id, part, patch)
            elif op == "harmony":
                changed += _apply_harmony(doc, part_id, part, patch)
            else:
                changed += _apply_parentheses(doc, part_id, part, patch)
        elif op in ("ottava", "pedal", "wedge", "glissando", "arpeggio"):
            part_id, part, _problems = _resolve_patch_part(patch, doc, f"patches[{index}]")
            assert part is not None and part_id is not None
            part_counters = next_number_by_part.setdefault(part_id, {})
            if op == "ottava":
                next_number = part_counters.get("ottava") or _next_octave_number(doc, part_id)
                delta, next_number = _apply_ottava(doc, part_id, part, patch, next_number, trace)
                part_counters["ottava"] = next_number
            elif op == "pedal":
                next_number = part_counters.get("pedal") or _next_pedal_number(doc, part_id)
                delta, next_number = _apply_pedal(doc, part_id, part, patch, next_number, trace)
                part_counters["pedal"] = next_number
            elif op == "wedge":
                next_number = part_counters.get("wedge") or _next_wedge_number(doc, part_id)
                delta, next_number = _apply_wedge(doc, part_id, part, patch, next_number, trace)
                part_counters["wedge"] = next_number
            elif op == "glissando":
                next_number = part_counters.get("glissando") or _next_glissando_number(doc, part_id)
                delta, next_number = _apply_glissando(doc, part_id, part, patch, next_number, trace)
                part_counters["glissando"] = next_number
            else:
                next_number = part_counters.get("arpeggio") or _next_arpeggio_number(doc, part_id)
                delta, next_number = _apply_arpeggio(doc, part_id, part, patch, next_number)
                part_counters["arpeggio"] = next_number
            changed += delta
    return changed


def verify_patches(doc: Document, payload: dict) -> list[str]:
    """Check that applied patches still have their target notes/shifts after the pipeline."""
    problems: list[str] = []
    for index, patch in enumerate(payload.get("patches") or []):
        prefix = f"patches[{index}]"
        op = patch.get("op")
        if op == "ottava":
            problems.extend(_verify_ottava(doc, patch, prefix))
        elif op == "pedal":
            problems.extend(_verify_pedal(doc, patch, prefix))
        elif op == "wedge":
            problems.extend(_verify_wedge(doc, patch, prefix))
        elif op == "dynamic":
            problems.extend(_verify_dynamic(doc, patch, prefix))
        elif op == "repeat":
            problems.extend(_verify_repeat(doc, patch, prefix))
        elif op == "volta":
            problems.extend(_verify_volta(doc, patch, prefix))
        elif op == "fermata":
            problems.extend(_verify_fermata(doc, patch, prefix))
        elif op == "navigation":
            problems.extend(_verify_navigation(doc, patch, prefix))
        elif op == "ornament":
            problems.extend(_verify_ornament(doc, patch, prefix))
        elif op == "glissando":
            problems.extend(_verify_glissando(doc, patch, prefix))
        elif op == "arpeggio":
            problems.extend(_verify_arpeggio(doc, patch, prefix))
        elif op == "parentheses":
            problems.extend(_verify_parentheses(doc, patch, prefix))
        elif op == "tie":
            problems.extend(_verify_tie(doc, patch, prefix))
        elif op == "slur":
            problems.extend(_verify_slur(doc, patch, prefix))
        elif op == "lyric":
            problems.extend(_verify_lyric(doc, patch, prefix))
        elif op == "harmony":
            problems.extend(_verify_harmony(doc, patch, prefix))
        elif op == "clef":
            problems.extend(_verify_clef(doc, patch, prefix))
        elif op == "key":
            problems.extend(_verify_key(doc, patch, prefix))
        elif op == "chord-normalize":
            problems.extend(_verify_chord(doc, patch, prefix))
        elif op == "tuplet":
            problems.extend(_verify_tuplet(doc, patch, prefix))
        else:
            problems.append(f"{prefix}: unsupported op {op!r}")
    return problems


def validate_patch_bboxes(
    payload: dict,
    *,
    page_images: dict | None = None,
    detections: dict | None = None,
    detection_image_sizes: dict[int, tuple[int, int]] | None = None,
    dpi: float | None = None,
) -> list[str]:
    """Warn when notation patch bboxes fall on blank space or miss OMR detections.

    ``dpi`` is the page-image resolution a ``pdf-points`` bbox is converted with; ``None``
    reads it from each page image's pHYs metadata (150 when the image carries none).
    """
    from ..bbox_probe import check_bbox_alignment

    if not page_images and not detections:
        return []
    items = [
        (f"patches[{index}]", patch)
        for index, patch in enumerate(payload.get("patches") or [])
        if isinstance(patch, dict)
    ]
    return check_bbox_alignment(
        items,
        page_images=page_images,
        detections=detections,
        detection_image_sizes=detection_image_sizes,
        dpi=dpi,
    )
