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
