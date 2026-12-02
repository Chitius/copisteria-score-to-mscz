"""Shared raster, staff-band, beam, stem, and meter geometry helpers for OMR hooks."""

from __future__ import annotations

from typing import Any

import numpy as np


def parse_meter_beats(meter: Any, default: float = 4.0) -> float:
    """Return quarter-note beats per measure for a copisteria meter token value."""
    if not meter or not isinstance(meter, str):
        return default
    text = meter.strip()
    if text in ("C", "common", "cut", "C|"):
        return 4.0
    if "/" in text:
        num_s, _, den_s = text.partition("/")
        try:
            num = int(num_s)
            den = int(den_s)
        except ValueError:
            return default
        if num > 0 and den > 0:
            return num * 4.0 / den
    return default


def active_bar_beats(rd: Any, staff: int, bar: int, default: float = 4.0) -> float:
    """Resolve the active measure length in quarter-note beats at ``(staff, bar)``."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or tok is None:
        return default
    active = default
    staves = lay.staves
    for sy in getattr(lay, "systems", ()):
        sy_staves = list(getattr(sy, "staves", ()))
        if not sy_staves:
            continue
        in_target_system = staff in sy_staves
        probe_staff = staff if in_target_system else sy_staves[0]
        bars = staves[probe_staff].bars
        limit = bar + 1 if in_target_system else len(bars)
        for j in range(min(limit, len(bars))):
            rec = tok.get(bars[j])
            if isinstance(rec, dict):
                t_val = (rec.get("time") or {}).get("v")
                if t_val is not None:
                    active = parse_meter_beats(t_val, active)
        if in_target_system:
            break
    return active


def staff_band(syms: list[Any], staff: Any, x: float) -> tuple[int, float, float, float]:
    """Return ``(bar_idx, y0, y1, sp)`` for ``staff`` at horizontal coordinate ``x``."""
    best = 0
    best_dist = float("inf")
    for j, bar_sym_idx in enumerate(staff.bars):
        box = syms[bar_sym_idx].box
        dist = 0.0 if box[0] <= x <= box[2] else min(abs(x - box[0]), abs(x - box[2]))
        if dist < best_dist:
            best, best_dist = j, dist
    bar_sym = syms[staff.bars[best]]
    if getattr(bar_sym, "synthetic", False):
        return best, float(staff.y0), float(staff.y1), float(staff.sp)
    box = bar_sym.box
    return best, float(box[1]), float(box[3]), max(1.0, (float(box[3]) - float(box[1])) / 4.0)


def count_beam_bars(gray: np.ndarray, box: list[float] | tuple[float, ...], sp: float) -> int:
    """Count horizontal beam bars inside ``box`` from dark vertical cross-sections."""
    if gray.ndim != 2 or sp <= 0:
        return 0
    h_img, w_img = gray.shape
    x0 = max(0, int(round(box[0])))
    y0 = max(0, int(round(box[1])))
    x1 = min(w_img, int(round(box[2])))
    y1 = min(h_img, int(round(box[3])))
    if x1 - x0 < 6 or y1 - y0 < 4:
        return 0
    crop = gray[y0:y1, x0:x1] < 160
    _, w = crop.shape
    min_thick = max(2, int(round(0.22 * sp)))
    n_cols = min(15, max(5, w // 6))
    lo = int(w * 0.12)
    hi = max(lo, int(w * 0.88))
    counts: list[int] = []
    for cx in np.linspace(lo, hi, n_cols).astype(int):
        col = crop[:, cx]
        runs = 0
        run_len = 0
        for dark in col:
            if dark:
                run_len += 1
            else:
                if run_len >= min_thick:
                    runs += 1
                run_len = 0
        if run_len >= min_thick:
            runs += 1
        if runs > 0:
            counts.append(runs)
    if not counts:
        return 0
    counts.sort()
    return counts[len(counts) // 2]


def has_stem_to_beam(
    gray: np.ndarray,
    note_box: list[float] | tuple[float, ...],
    beam_box: list[float] | tuple[float, ...],
    sp: float,
) -> bool:
    """True when vertical stem ink connects ``note_box`` to ``beam_box``."""
    if gray.ndim != 2 or sp <= 0:
        return False
    nx0, ny0, nx1, ny1 = note_box
    bx0, by0, bx1, by1 = beam_box
    ncx = 0.5 * (nx0 + nx1)
    ncy = 0.5 * (ny0 + ny1)
    h_img, w_img = gray.shape
    ix0 = max(0, int(round(nx0 - 0.35 * sp)))
    ix1 = min(w_img, int(round(nx1 + 0.35 * sp)))
    if ix1 <= ix0:
        return False
    bx_probe = int(round(min(max(ncx, bx0 + 2), bx1 - 2)))
    py0 = max(0, int(by0))
    py1 = min(h_img, int(by1))
    px0 = max(0, bx_probe - 2)
    px1 = min(w_img, bx_probe + 3)
    if py1 <= py0 or px1 <= px0:
        return False
    b_col = gray[py0:py1, px0:px1] < 160
    ys = np.where(b_col.any(axis=1))[0]
    if len(ys) == 0:
        return False
    b_top = py0 + int(ys[0])
    b_bot = py0 + int(ys[-1])
    if ncy > b_bot:
        sy0, sy1 = b_bot, int(round(ny0))
    elif ncy < b_top:
        sy0, sy1 = int(round(ny1)), b_top
    else:
        return True
    if sy1 - sy0 < 3:
        return True
    strip = gray[max(0, sy0) : min(h_img, sy1), ix0:ix1] < 180
    if strip.size == 0:
        return False
    return float(strip.mean(axis=0).max()) >= 0.72
