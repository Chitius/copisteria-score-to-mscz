"""Assignment guards for ``copisteria.front._assign``.

Notes pulled off their own staff, and ottava brackets whose printed side contradicts the staff
they were attached to, are corrected here before the writer reads the layout.
"""

from __future__ import annotations

from math import inf
from typing import Any

#: Printed side of each explicit ottava class: an 8va/15ma is engraved above the staff it
#: applies to, an 8vb/15mb below it.
OTTAVA_SIDES = {"8a": "above", "15a": "above", "8b": "below", "15b": "below"}

#: Farthest an ottava may sit from the staff it belongs to, in staff spaces.  A bracket is
#: engraved within a few spaces of its staff; anything farther is another staff's symbol.
MAX_OTTAVA_GAP_SP = 8.0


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


def ottava_side(cls: Any) -> str | None:
    """``"above"``/``"below"`` for an explicit ottava class, ``None`` for anything else."""
    name = str(cls or "").strip().lower()
    if not name.startswith("octave"):
        return None
    return OTTAVA_SIDES.get(name.rsplit("_", 1)[-1])


def fix_ottava_staff_assignments(
    syms: list[Any],
    staves: list[Any],
    band_fn: Any,
    only: list[Any] | None = None,
) -> int:
    """Re-attach an ottava bracket assigned to the staff on the wrong side of it.

    ``front._assign`` gives a symbol the staff whose band is nearest, measured as a plain
    vertical gap.  An ottava is engraved above the staff it applies to (8va/15ma) or below it
    (8vb/15mb), which the distance rule does not know: a bracket printed in the gap between
    two systems can be nearer the staff above, so it lands on that staff and on the last bar
    of its system -- the wrong staff and the wrong bar.

    The printed side is part of what the symbol means, so it is a hard constraint: a bracket
    lying entirely past the wrong side of its assigned staff cannot belong there.  For those
    the guard picks the nearest staff that lies entirely beyond the bracket on that side, and
    takes the bar from the chosen staff at the bracket's x.

    The generic ``octave_8`` class is left alone: the writer derives its side from the staff
    it is attached to, so re-assigning it would change the symbol rather than its position.
    A bracket that overlaps its staff is left alone too; the side is not readable there.
    """
    targets = syms if only is None else only
    changed = 0
    for symbol in targets:
        side = ottava_side(getattr(symbol, "cls", ""))
        if side is None or getattr(symbol, "staff", -1) < 0:
            continue
        box = getattr(symbol, "box", None)
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        _bar, y0, y1, _sp = band_fn(syms, staves[symbol.staff], symbol.cx)
        wrong_side = box[1] >= y1 if side == "above" else box[3] <= y0
        if not wrong_side:
            continue
        best, best_gap, best_bar = -1, inf, 0
        for k, staff in enumerate(staves):
            if k == symbol.staff:
                continue
            bar, cand_y0, cand_y1, cand_sp = band_fn(syms, staff, symbol.cx)
            beyond = cand_y0 >= box[3] if side == "above" else cand_y1 <= box[1]
            if not beyond:
                continue
            gap = (cand_y0 - box[3]) if side == "above" else (box[1] - cand_y1)
            gap /= max(1.0, float(cand_sp))
            if gap < best_gap:
                best, best_gap, best_bar = k, gap, bar
        if best < 0 or best_gap > MAX_OTTAVA_GAP_SP:
            continue
        symbol.staff, symbol.bar = best, best_bar
        changed += 1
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
