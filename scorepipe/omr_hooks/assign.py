"""Inside-staff assignment guard for ``copisteria.front._assign``."""

from __future__ import annotations

from typing import Any


def fix_inside_staff_assignments(
    syms: list[Any],
    staves: list[Any],
    band_fn: Any,
    only: list[Any] | None = None,
) -> int:
    """Restore notes sitting inside a staff that were pulled to a distant staff."""
    targets = syms if only is None else only
    changed = 0
    for s in targets:
        if getattr(s, "fam", None) != "note" or getattr(s, "staff", -1) < 0:
            continue
        attrs = getattr(s, "attrs", None) or {}
        pos_raw = attrs.get("staff_position")
        if pos_raw in (None, "<na>"):
            continue
        try:
            pos = int(pos_raw)
        except (TypeError, ValueError):
            continue
        attr_p = getattr(s, "attr_p", None) or {}
        ap = float(attr_p.get("staff_position", 1.0))
        if abs(pos) < 12 and ap >= 0.85:
            continue
        _, ay0, ay1, asp = band_fn(syms, staves[s.staff], s.cx)
        d_assigned = max(0.0, ay0 - s.cy, s.cy - ay1) / max(1.0, float(asp))
        if d_assigned < 2.0:
            continue
        for k, st in enumerate(staves):
            if k == s.staff:
                continue
            j, y0, y1, sp = band_fn(syms, st, s.cx)
            if y0 - 0.25 * sp <= s.cy <= y1 + 0.25 * sp:
                s.staff, s.bar = k, j
                if isinstance(attrs, dict):
                    attrs["staff_position"] = "<na>"
                if isinstance(attr_p, dict):
                    attr_p.pop("staff_position", None)
                changed += 1
                break
    return changed


def fix_inside_staff_positions(rd: Any, band_fn: Any = None) -> int:
    """Snap inside-staff note ``pos`` values that deviate by >= 4 half-spaces from geometry."""
    from .geometry import staff_band

    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or tok is None:
        return 0
    resolve_band = band_fn or staff_band
    changed = 0
    for s in lay.syms:
        if getattr(s, "fam", None) != "note" or not (0 <= getattr(s, "staff", -1) < len(lay.staves)):
            continue
        rec = tok.get(s.i)
        if not isinstance(rec, dict):
            continue
        pos_rec = rec.get("pos")
        if not isinstance(pos_rec, dict) or pos_rec.get("v") is None:
            continue
        try:
            pos_val = int(pos_rec["v"])
        except (TypeError, ValueError):
            continue
        _, y0, y1, sp = resolve_band(lay.syms, lay.staves[s.staff], s.cx)
        if not (y0 - 0.5 * sp <= s.cy <= y1 + 0.5 * sp):
            continue
        implied = int(round(((y0 + y1) / 2.0 - s.cy) / (sp / 2.0)))
        if abs(pos_val - implied) >= 4:
            rec["pos"] = {**pos_rec, "v": implied, "p": 0.95}
            changed += 1
    return changed
