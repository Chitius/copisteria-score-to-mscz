"""Shared raster, staff-band, beam, stem, and meter geometry helpers for OMR hooks."""

from __future__ import annotations

from typing import Any

import numpy as np

from ..core.note_values import dot_multiplier


def synthetic_token(cls_name: str, *, p: float = 0.99) -> dict:
    """Reading record for a symbol a hook synthesized itself.

    Upstream ``copisteria.read.changes()`` compares the detector and final values on both the
    ``real`` and ``cls`` records. A synthesized symbol *is* its own detection, so the ``det``
    fields must equal the reads; omitting them makes the page HTML writer raise ``KeyError``.
    Building these records in one place keeps every future synthetic symbol aligned with that
    contract.
    """
    return {
        "real": {"v": 1, "det": 1, "p": p},
        "cls": {"v": cls_name, "det": cls_name, "p": p},
    }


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


_METER_DURATION_BEATS: dict[str, float] = {
    "note_whole": 4.0,
    "note_half": 2.0,
    "note_quarter": 1.0,
    "note_eighth": 0.5,
    "note_16th": 0.25,
    "note_32nd": 0.125,
    "note_64th": 0.0625,
    "rest_half": 2.0,
    "rest_quarter": 1.0,
    "rest_eighth": 0.5,
    "rest_16th": 0.25,
    "rest_32nd": 0.125,
    "rest_64th": 0.0625,
}


def _infer_page_bar_beats(rd: Any, default: float = 4.0) -> float:
    """Infer measure length in quarter-note beats from bar onset spans on continuation pages."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or tok is None:
        return default
    bar_ends: dict[tuple[int, int], float] = {}
    for s in getattr(lay, "syms", ()):
        if s.staff < 0 or s.bar < 0 or s.i not in tok:
            continue
        rec = tok[s.i]
        if not isinstance(rec, dict):
            continue
        if ((rec.get("grace") or {}).get("v") or "none") != "none":
            continue
        if ((rec.get("tup") or {}).get("v") or "none") != "none":
            continue
        on = rec.get("onset")
        if on is None:
            continue
        cls_val = (rec.get("cls") or {}).get("v") or s.cls
        base = _METER_DURATION_BEATS.get(cls_val)
        if base is None:
            continue
        try:
            dots = int((rec.get("dots") or {}).get("v") or 0)
        except (TypeError, ValueError):
            dots = 0
        dur = base * float(dot_multiplier(dots))
        end = float(on) + dur
        key = (s.staff, s.bar)
        if end > bar_ends.get(key, 0.0):
            bar_ends[key] = end
    counts: dict[float, int] = {}
    for end in bar_ends.values():
        q = round(end * 2.0) / 2.0
        if 1.0 <= q <= 6.0:
            counts[q] = counts.get(q, 0) + 1
    if sum(counts.values()) < 3:
        return default
    return max(counts.items(), key=lambda kv: (kv[1], -abs(kv[0] - default)))[0]


def active_bar_beats(rd: Any, staff: int, bar: int, default: float = 4.0) -> float:
    """Resolve the active measure length in quarter-note beats at ``(staff, bar)``."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or tok is None:
        return default
    active: float | None = None
    staves = lay.staves
    for sy in getattr(lay, "systems", ()):
        sy_staves = list(getattr(sy, "staves", ()))
        if not sy_staves:
            continue
        in_target_system = staff in sy_staves
        probe_staves = [staff] + [st for st in sy_staves if st != staff] if in_target_system else sy_staves
        max_bars = max((len(staves[st].bars) for st in probe_staves), default=0)
        limit = min(bar + 1, max_bars) if in_target_system else max_bars
        for j in range(limit):
            for st in probe_staves:
                bars = staves[st].bars
                if j >= len(bars):
                    continue
                rec = tok.get(bars[j])
                if isinstance(rec, dict):
                    t_val = (rec.get("time") or {}).get("v")
                    if t_val is not None:
                        active = parse_meter_beats(t_val, active if active is not None else default)
                        break
        if in_target_system:
            break
    if active is not None:
        return active
    return _infer_page_bar_beats(rd, default=default)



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


def _bg_level(gray: np.ndarray, region: np.ndarray | None = None) -> float:
    """Estimate local/page paper brightness (90th percentile), clamped to a sane floor."""
    sample = region if (region is not None and region.size >= 64) else gray
    # Subsample large pages for O(1) percentile cost.
    if sample.size > 4096:
        step = max(1, int((sample.size // 4096) ** 0.5))
        sample = sample[::step, ::step]
    bg = float(np.percentile(sample, 90))
    return max(120.0, min(255.0, bg))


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
    bg = _bg_level(gray)
    ink_thr = bg * 0.65
    crop = gray[y0:y1, x0:x1] < ink_thr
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
    bg = _bg_level(gray)
    ink_thr = bg * 0.65
    stem_thr = bg * 0.72
    b_col = gray[py0:py1, px0:px1] < ink_thr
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
    strip = gray[max(0, sy0) : min(h_img, sy1), ix0:ix1] < stem_thr
    if strip.size == 0:
        return False
    return float(strip.mean(axis=0).max()) >= 0.72


_CLEF_MIDDLE_LINE_DIATONIC: dict[str, int] = {
    "G2": 4 * 7 + 6,  # B4 on middle line (treble)
    "F4": 3 * 7 + 1,  # D3 on middle line (bass) -> 12 diatonic steps below G2
    "C3": 4 * 7 + 0,  # C4 on middle line (alto)
    "C4": 3 * 7 + 5,  # A3 on middle line (tenor)
}


def _normalize_clef_name(raw: Any) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("clef_"):
        text = text[5:]
    if text in _CLEF_MIDDLE_LINE_DIATONIC:
        return text
    if text == "G":
        return "G2"
    if text == "F":
        return "F4"
    return None


def active_clef(rd: Any, staff: int, bar: int, x: float) -> str | None:
    """Resolve the active clef (e.g. ``'G2'``, ``'F4'``) on ``staff`` at ``(bar, x)``."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or tok is None or not (0 <= staff < len(lay.staves)):
        return None
    # Locate staff position within its system so we inherit across preceding systems too.
    systems = list(getattr(lay, "systems", ()))
    target_sys = -1
    staff_slot = 0
    for sy_i, sy in enumerate(systems):
        sy_staves = list(getattr(sy, "staves", ()))
        if staff in sy_staves:
            target_sys = sy_i
            staff_slot = sy_staves.index(staff)
            break
    if target_sys < 0:
        return None

    current: str | None = None
    for sy_i in range(target_sys + 1):
        sy_staves = list(getattr(systems[sy_i], "staves", ()))
        if staff_slot >= len(sy_staves):
            continue
        st_idx = sy_staves[staff_slot]
        st = lay.staves[st_idx]
        bar_limit = bar + 1 if sy_i == target_sys else len(st.bars)
        clef_syms = sorted(
            (s for s in lay.syms if s.staff == st_idx and s.fam == "clef"),
            key=lambda s: (s.bar, s.cx),
        )
        for j in range(min(bar_limit, len(st.bars))):
            rec = tok.get(st.bars[j])
            if isinstance(rec, dict):
                bar_clef = _normalize_clef_name((rec.get("clef") or {}).get("v"))
                if bar_clef is not None:
                    current = bar_clef
            for cs in clef_syms:
                if cs.bar != j:
                    continue
                if sy_i == target_sys and j == bar and cs.cx > x:
                    continue
                sym_clef = _normalize_clef_name(cs.cls)
                if sym_clef is not None:
                    current = sym_clef
    return current


def clef_step_offset(from_clef: str | None, to_clef: str | None) -> int | None:
    """Diatonic staff-position delta to keep sounding pitch identical when moving between clefs."""
    if not from_clef or not to_clef:
        return None
    if from_clef not in _CLEF_MIDDLE_LINE_DIATONIC or to_clef not in _CLEF_MIDDLE_LINE_DIATONIC:
        return None
    return _CLEF_MIDDLE_LINE_DIATONIC[from_clef] - _CLEF_MIDDLE_LINE_DIATONIC[to_clef]


def is_hollow_notehead(gray: np.ndarray, box: list[float] | tuple[float, ...]) -> bool:
    """True when the interior of ``box`` is bright (open/hollow half or whole notehead)."""
    if gray.ndim != 2:
        return False
    h_img, w_img = gray.shape
    x0, y0, x1, y1 = (float(v) for v in box)
    dx = (x1 - x0) * 0.28
    dy = (y1 - y0) * 0.28
    ix0 = max(0, int(round(x0 + dx)))
    iy0 = max(0, int(round(y0 + dy)))
    ix1 = min(w_img, max(ix0 + 1, int(round(x1 - dx))))
    iy1 = min(h_img, max(iy0 + 1, int(round(y1 - dy))))
    core = gray[iy0:iy1, ix0:ix1]
    if core.size == 0:
        return False
    bg = _bg_level(gray)
    return float(core.mean()) >= bg * 0.36 and float(core.max()) >= bg * 0.78


def has_adjacent_dot(syms: list[Any], note: Any, sp: float) -> bool:
    """True when a detected augmentation dot sits immediately to the right of ``note``."""
    for s in syms:
        if (
            s.fam == "dots"
            and s.staff == note.staff
            and s.bar == note.bar
            and note.cx + 0.3 * sp <= s.cx <= note.cx + 2.4 * sp
            and abs(s.cy - note.cy) <= 1.2 * sp
        ):
            return True
    return False


def measure_number_for(lay: Any, staff: int, bar: int) -> tuple[int, int] | None:
    """Return 1-based ``(page_measure_number, staff_in_system)`` for ``(staff, bar)``."""
    running = 0
    for sy in getattr(lay, "systems", ()):
        sy_staves = list(getattr(sy, "staves", ()))
        if not sy_staves:
            continue
        if staff in sy_staves:
            return running + bar + 1, sy_staves.index(staff) + 1
        running += len(lay.staves[sy_staves[0]].bars)
    return None
