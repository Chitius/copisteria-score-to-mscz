"""Image/ink geometry: staff detection, barline detection, cropping, and blank-band collapsing."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from ..core.ink import PAGE_INK, ROW_INK
from .models import (
    BLANK_BAND_FRACTION,
    COVER_FRAC,
    DETECT_WIDTH,
    MIN_CELL_FRACTION,
    SIDE_CLEARANCE,
    SIDE_FRAC,
    _numpy,
)


def ink_mask(image, max_width: int = DETECT_WIDTH):
    """A boolean ink mask plus the scale from mask pixels back to the original image."""
    from PIL import Image

    numpy = _numpy()
    scale = 1.0
    if image.width > max_width:
        scale = max_width / image.width
        image = image.resize((max_width, max(1, round(image.height * scale))), Image.LANCZOS)
    return numpy.asarray(image.convert("L")) < PAGE_INK, 1.0 / scale


#: A page whose staff lines are not level needs this much shear before the row-ink bands can see
#: them.  ``staff_bands`` wants one row to be ink across 45% of the page, and a staff line tilted
#: by ``a`` degrees leaves each row only ``thickness / tan(a)`` pixels of it: at 0.75 degrees a
#: 1500 px mask walks ~20 px, so no row ever reaches the threshold (measured on a real 300 dpi
#: scan: ``page_probe.py measures`` reported 0 systems and the proof sheets could not tint 9 of
#: its 20 pages).  Below ``MIN_SKEW`` the page is level enough to leave untouched.
MIN_SKEW = 0.0015
MAX_SKEW_DEG = 3.0


def _shrink(ink, factor: int):
    """Block-max downsample: a one-pixel staff line survives it, unlike an average."""
    if factor <= 1:
        return ink
    height, width = ink.shape
    height -= height % factor
    width -= width % factor
    if not height or not width:
        return ink
    block = ink[:height, :width].reshape(height // factor, factor, width // factor, factor)
    return block.any(axis=(1, 3))


def _shear_row_sums(ink, shear: float):
    """Row ink sums after moving column ``x`` by ``round(shear * x)`` rows (no resampling)."""
    numpy = _numpy()
    height, width = ink.shape
    offsets = numpy.rint(shear * numpy.arange(width, dtype=numpy.float64)).astype(numpy.int64)
    rows = numpy.arange(height, dtype=numpy.int64)[:, None] - offsets[None, :]
    valid = (rows >= 0) & (rows < height)
    weights = ink[valid].astype(numpy.float64)
    return numpy.bincount(rows[valid], weights=weights, minlength=height)


def estimate_skew(
    ink, *, max_deg: float = MAX_SKEW_DEG, coarse_deg: float = 0.25, fine_deg: float = 0.05
) -> float:
    """The shear that levels the page, as ``y = shear * x``; ``0.0`` when it is level enough.

    The score is how concentrated the row ink becomes: a level staff line puts all of its ink in
    one row, a tilted one spreads it over ``thickness / tan(a)`` rows, so the squared row sums peak
    at the angle that levels the staves.  Searched coarse to fine on a downscaled mask (a staff
    line survives ``_shrink``), and reported as ``0.0`` unless the level page is beaten by 2 %,
    which keeps a page with no staff lines from inventing an angle.
    """
    if ink.size == 0 or ink.shape[0] < 8 or ink.shape[1] < 8:
        return 0.0
    small = _shrink(ink, 2 if ink.shape[1] > 700 else 1)
    if small.shape[0] < 8:
        return 0.0

    def score(shear: float) -> float:
        counts = _shear_row_sums(small, shear)
        total = float(counts.sum())
        return float((counts ** 2).sum()) / (total * total) if total else 0.0

    base = score(0.0)
    best, best_score = 0.0, base
    steps = max(1, int(round(max_deg / coarse_deg)))
    for index in range(-steps, steps + 1):
        shear = math.tan(math.radians(index * coarse_deg))
        value = score(shear)
        if value > best_score:
            best, best_score = shear, value
    if best == 0.0:
        return 0.0
    centre_deg = math.degrees(math.atan(best))
    fine_steps = max(1, int(round(coarse_deg / fine_deg)))
    for index in range(-fine_steps, fine_steps + 1):
        shear = math.tan(math.radians(centre_deg + index * fine_deg))
        value = score(shear)
        if value > best_score:
            best, best_score = shear, value
    if best_score <= base * 1.02 or abs(best) < MIN_SKEW:
        return 0.0
    return best


def level_mask(ink):
    """The mask to measure on, the shear that produced it, and its padding.

    Levelling is applied **only when it actually uncovers more staves than the row test finds on
    the raw page**.  That is what keeps the fix from changing anything on a page that was already
    readable: a level page estimates 0, a page tilted by a tenth of a degree gains no band and
    keeps its old geometry, and a small system crop (298 px wide, where a wrong estimate smears a
    one-pixel line across the 45 % row test) is left alone instead of losing the one band it had.
    """
    shear = estimate_skew(ink)
    if not shear:
        return ink, 0.0, 0
    levelled, pad = shear_mask(ink, shear)
    if len(staff_bands(levelled, levelled.shape[1])) <= len(staff_bands(ink, ink.shape[1])):
        return ink, 0.0, 0
    return levelled, shear, pad


def shear_mask(ink, shear: float):
    """Level a mask by a vertical shear; returns the mask and the padding added on top.

    Column ``x`` moves by ``round(shear * x)`` rows; the returned padding keeps the page whole
    and the caller can map a result back with :func:`unshear_box`.  A shear is exact here (integer
    row shifts, no resampling of the ink test): the band and barline tests only need the rows
    aligned, not the glyphs interpolated.
    """
    numpy = _numpy()
    height, width = ink.shape
    if not shear:
        return ink, 0
    offsets = numpy.rint(shear * numpy.arange(width, dtype=numpy.float64)).astype(numpy.int64)
    pad = int(numpy.abs(offsets).max()) + 1
    out = numpy.zeros((height + 2 * pad, width), dtype=bool)
    for x in range(width):
        start = pad - int(offsets[x])
        out[start : start + height, x] = ink[:, x]
    return out, pad


def unshear_box(box, shear: float, pad: int) -> tuple[float, float, float, float]:
    """The upright box that holds a sheared ``(x0, y0, x1, y1)`` box over its own x range.

    A sheared box is a parallelogram; callers promise upright boxes (system bands, tinted cells),
    so this returns their bounding hull -- never smaller than the music, at most ``shear * width``
    taller.  With ``shear``/``pad`` at 0 it is the identity.
    """
    x0, y0, x1, y1 = box
    left, right = shear * x0, shear * x1
    low, high = (left, right) if left <= right else (right, left)
    return (x0, y0 - pad + low, x1, y1 - pad + high)


def _group_consecutive_rows(rows) -> list[list[int]]:
    if len(rows) == 0:
        return []
    groups = [[int(rows[0])]]
    for row in rows[1:]:
        if row - groups[-1][-1] <= 2:
            groups[-1].append(int(row))
        else:
            groups.append([int(row)])
    return groups


def _longest_horizontal_run(row_bool) -> int:
    """Longest contiguous True run in a 1D boolean mask."""
    numpy = _numpy()
    if not row_bool.any():
        return 0
    padded = numpy.concatenate(([False], row_bool, [False]))
    diffs = numpy.diff(padded.astype(numpy.int8))
    starts = numpy.nonzero(diffs == 1)[0]
    ends = numpy.nonzero(diffs == -1)[0]
    return int((ends - starts).max()) if len(starts) else 0


def _group_staves_from_lines(lines: list[int], typical: int) -> list[list[int]]:
    staves = [[lines[0]]]
    for previous, current in zip(lines, lines[1:]):
        if current - previous > typical * 2.2:  # a gap of two staff spaces: a new staff
            staves.append([current])
        else:
            staves[-1].append(current)
    return staves


def staff_bands(ink, width: int) -> list[tuple[int, int]]:
    """Rows that are mostly ink are staff lines; consecutive ones group into staves.

    Pass 1 catches full-width staves (>45% page width) and establishes the typical staff-line
    spacing.  Pass 2 recovers short staves (such as a final 2-bar coda system at ~30-40% width)
    by requiring thin rows, a contiguous horizontal run >= 16% of page width, and 4-6 evenly
    spaced lines.
    """
    numpy = _numpy()
    row_sums = ink.sum(axis=1)
    groups = _group_consecutive_rows(numpy.nonzero(row_sums > width * 0.45)[0])
    lines = [(group[0] + group[-1]) // 2 for group in groups]
    bands: list[tuple[int, int]] = []
    typical: int | None = None
    if len(lines) >= 2:
        gaps = sorted(b - a for a, b in zip(lines, lines[1:]))
        typical = gaps[len(gaps) // 2] or 1
        staves = _group_staves_from_lines(lines, typical)
        bands = [
            (staff[0], staff[-1])
            for staff in staves
            if staff[-1] - staff[0] >= typical * 2
        ]

    # Pass 2: recover short staves missed by the 0.45 full-width threshold.
    min_run = width * 0.16
    max_thick = max(4, round(typical * 0.45)) if typical is not None else max(4, round(ink.shape[0] * 0.004))
    cand_groups = _group_consecutive_rows(numpy.nonzero(row_sums > width * 0.20)[0])
    short_lines: list[int] = []
    for group in cand_groups:
        if group[-1] - group[0] + 1 > max_thick:
            continue
        mid = (group[0] + group[-1]) // 2
        if typical is not None and any(top - typical <= mid <= bottom + typical for top, bottom in bands):
            continue
        if any(_longest_horizontal_run(ink[r]) >= min_run for r in range(group[0], group[-1] + 1)):
            short_lines.append(mid)

    if len(short_lines) >= 4:
        if typical is None:
            raw_gaps = [b - a for a, b in zip(short_lines, short_lines[1:])]
            max_line_gap = max(40, ink.shape[0] // 20)
            local_gaps = sorted(g for g in raw_gaps if g <= max_line_gap) or sorted(raw_gaps)
            typical = local_gaps[len(local_gaps) // 2] or 1
        for staff in _group_staves_from_lines(short_lines, typical):
            if not (4 <= len(staff) <= 6):
                continue
            if staff[-1] - staff[0] < typical * 2:
                continue
            staff_gaps = [b - a for a, b in zip(staff, staff[1:])]
            even_gaps = sum(1 for g in staff_gaps if 0.55 * typical <= g <= 1.55 * typical)
            if even_gaps >= 3 and even_gaps == len(staff_gaps):
                bands.append((staff[0], staff[-1]))

    return sorted(bands)


def _fit_five_staff_lines(lines: list[float], typical: float) -> list[float] | None:
    """Normalize a staff's detected horizontal line centers to 5 ordered lines (top to bottom).

    Returns ``None`` when the candidate group does not match regular five-line staff spacing.
    """
    ordered = sorted(float(y) for y in lines)
    if len(ordered) == 5:
        gaps = [b - a for a, b in zip(ordered, ordered[1:])]
        if min(gaps) > 0 and max(gaps) / min(gaps) <= 1.75:
            return ordered
        return None
    if len(ordered) > 5:
        best: list[float] | None = None
        best_var = float("inf")
        for start in range(len(ordered) - 4):
            window = ordered[start : start + 5]
            gaps = [b - a for a, b in zip(window, window[1:])]
            if min(gaps) <= 0 or max(gaps) / min(gaps) > 1.75:
                continue
            mean_gap = sum(gaps) / 4.0
            variance = sum((g - mean_gap) ** 2 for g in gaps) + (mean_gap - typical) ** 2
            if variance < best_var:
                best_var = variance
                best = window
        return best
    if len(ordered) == 4:
        gaps = [b - a for a, b in zip(ordered, ordered[1:])]
        if min(gaps) <= 0:
            return None
        # Recover a single missing inner line when one gap is ~2x the typical spacing.
        double_idxs = [i for i, g in enumerate(gaps) if 1.65 * typical <= g <= 2.35 * typical]
        normal_idxs = [i for i, g in enumerate(gaps) if 0.65 * typical <= g <= 1.35 * typical]
        if len(double_idxs) == 1 and len(normal_idxs) == 2:
            idx = double_idxs[0]
            mid = (ordered[idx] + ordered[idx + 1]) / 2.0
            return ordered[: idx + 1] + [mid] + ordered[idx + 1 :]
    return None


def staff_line_positions(ink, width: int, *, min_coverage: float = 0.35) -> list[list[float]]:
    """Detect the 5 individual staff-line y-coordinates (top to bottom) for each staff in ``ink``.

    Read-only geometry helper used for visual staff-line guide overlays; does not modify
    :func:`staff_bands` or page measure-cell slicing.
    """
    numpy = _numpy()
    if ink.size == 0 or width <= 0:
        return []
    row_sums = ink.sum(axis=1)
    groups = _group_consecutive_rows(numpy.nonzero(row_sums > width * min_coverage)[0])
    if len(groups) < 4:
        min_run = width * max(0.16, min_coverage * 0.5)
        cand_groups = _group_consecutive_rows(numpy.nonzero(row_sums > width * 0.20)[0])
        groups = [
            g
            for g in cand_groups
            if any(_longest_horizontal_run(ink[r]) >= min_run for r in range(g[0], g[-1] + 1))
        ]
    if len(groups) < 4:
        return []

    raw_centers = [(g[0] + g[-1]) / 2.0 for g in groups]
    raw_gaps = sorted(b - a for a, b in zip(raw_centers, raw_centers[1:]) if b > a)
    if not raw_gaps:
        return []
    # Staff spacing is the dense cluster of small gaps, not inter-staff gaps.
    small_gaps = [g for g in raw_gaps if g <= max(60.0, ink.shape[0] * 0.08)] or raw_gaps
    typical = float(small_gaps[len(small_gaps) // 2])
    if typical < 2.0:
        return []

    max_thick = max(4.0, typical * 0.55)
    thin_centers: list[float] = []
    for g in groups:
        if (g[-1] - g[0] + 1) <= max_thick:
            thin_centers.append((g[0] + g[-1]) / 2.0)
    if len(thin_centers) < 4:
        return []

    staves: list[list[float]] = [[thin_centers[0]]]
    for prev, curr in zip(thin_centers, thin_centers[1:]):
        if curr - prev > typical * 2.2:
            staves.append([curr])
        else:
            staves[-1].append(curr)

    result: list[list[float]] = []
    for staff in staves:
        fitted = _fit_five_staff_lines(staff, typical)
        if fitted is not None:
            result.append(fitted)
    return result


def longest_run(columns):
    """Longest vertical run of ink per column; a barline spans a system, a stem does not."""
    numpy = _numpy()
    height, width = columns.shape
    best = numpy.zeros(width, dtype=numpy.int32)
    current = numpy.zeros(width, dtype=numpy.int32)
    for row in range(height):
        current = (current + 1) * columns[row]
        best = numpy.maximum(best, current)
    return best


def systems_from_ink(ink, bands: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Group staves into systems by what connects them: a barline drawn across the gap."""
    if not bands:
        return []
    groups = [[bands[0]]]
    for previous, current in zip(bands, bands[1:]):
        gap = current[0] - previous[1]
        if gap <= 0:
            groups[-1].append(current)
            continue
        strip = ink[max(0, previous[1] - 2) : current[0] + 3, :]
        runs = longest_run(strip)
        connected = bool((runs >= strip.shape[0] * 0.85).any())
        if connected:
            groups[-1].append(current)
        else:
            groups.append([current])
    return [(group[0][0], group[-1][1]) for group in groups]


def barline_columns(ink, band: tuple[int, int], height: int) -> list[int]:
    """Columns of a system that look like barlines.

    A barline is not a *continuous* run here: engravers and MuseScore both break it between the
    staves of a system, so the old "run spans 80% of the system" test finds nothing on a
    vocal-plus-piano page (measured: 0 cells on the Schubert page).  What survives the breaks is
    the combination of "tall here" and "empty just beside it": a stem or a beam has ink on both
    sides, a barline does not.  With that test the page yields 4+7+9+7+6 = 33 measures, exactly
    what the page MusicXML declares.
    """
    numpy = _numpy()
    top, bottom = band
    sub = ink[max(0, top - 2) : min(height, bottom + 3), :]
    rows = sub.shape[0]
    if rows == 0:
        return []
    cover = sub.sum(axis=0)
    left = numpy.roll(cover, SIDE_CLEARANCE)
    right = numpy.roll(cover, -SIDE_CLEARANCE)
    candidate = (
        (cover >= rows * COVER_FRAC)
        & (left <= rows * SIDE_FRAC)
        & (right <= rows * SIDE_FRAC)
    )
    columns = numpy.nonzero(candidate)[0]
    groups: list[list[int]] = []
    for column in columns:
        if groups and column - groups[-1][-1] <= 4:
            groups[-1].append(int(column))
        else:
            groups.append([int(column)])
    return [(group[0] + group[-1]) // 2 for group in groups]


def _cells_from_barlines(
    xs: Sequence[int],
    top: int,
    bottom: int,
    *,
    narrow_filter: bool = False,
) -> list[tuple[int, int, int, int]]:
    row = [
        (xs[index], top, xs[index + 1], bottom)
        for index in range(len(xs) - 1)
        if xs[index + 1] - xs[index] > 12
    ]
    return _merge_narrow_cells(row) if narrow_filter else row


def measure_cells(
    ink, systems: Sequence[tuple[int, int]], *, narrow_filter: bool = False
) -> list[list[tuple[int, int, int, int]]]:
    """Per system, the cells between barlines detected from ink: ``(x0, y0, x1, y1)``."""
    height = ink.shape[0]
    cells: list[list[tuple[int, int, int, int]]] = []
    for top, bottom in systems:
        xs = _merge(barline_columns(ink, (top, bottom), height))
        cells.append(_cells_from_barlines(xs, top, bottom, narrow_filter=narrow_filter))
    return cells


def _merge_narrow_cells(
    cells: Sequence[tuple[int, int, int, int]], fraction: float = MIN_CELL_FRACTION
) -> list[tuple[int, int, int, int]]:
    """Fold an interior sliver into the cell on its left; a stem read as a barline makes exactly that.

    The first and last cell of a system are never merged: they are often short for real (a pickup
    and a final bar), and merging them cost a correct bar on the measured page (36 detected cells
    merged down to 31 instead of 32).
    """
    if len(cells) < 3:
        return list(cells)
    widths = sorted(cell[2] - cell[0] for cell in cells)
    median = widths[len(widths) // 2]
    if not median:
        return list(cells)
    merged: list[tuple[int, int, int, int]] = [cells[0]]
    for cell in cells[1:-1]:
        if (cell[2] - cell[0]) < median * fraction:
            merged[-1] = (merged[-1][0], merged[-1][1], cell[2], merged[-1][3])
        else:
            merged.append(cell)
    merged.append(cells[-1])
    return merged


def barline_columns_from_dets(
    detections: Sequence[dict], systems: Sequence[tuple[int, int]], scale: float
) -> list[list[int]]:
    """Barlines per system from copisteria's own detections (``barLine_*`` boxes).

    The detections are exact where they exist -- a double barline is two boxes, a final barline is
    its own class -- so this is tried before the ink heuristic.  A barline the detections missed
    is recovered by the union in :func:`detect_measures`.
    """
    bars = [item for item in detections if str(item.get("cls", "")).lower().startswith("barline")]
    result: list[list[int]] = []
    for top, bottom in systems:
        y0, y1 = top * scale, bottom * scale
        xs = sorted(
            {
                round((item["xyxy"][0] + item["xyxy"][2]) / 2)
                for item in bars
                if len(item.get("xyxy") or ()) == 4
                and y0 - 10 <= (item["xyxy"][1] + item["xyxy"][3]) / 2 <= y1 + 10
            }
        )
        result.append(xs)
    return result


def _merge(xs: Iterable[int], tolerance: int = 8) -> list[int]:
    merged: list[int] = []
    for x in sorted(xs):
        if merged and x - merged[-1] <= tolerance:
            continue
        merged.append(int(x))
    return merged


def detect_rows(
    image,
    detections: Sequence[dict] | None = None,
    max_width: int = DETECT_WIDTH,
    *,
    narrow_filter: bool = False,
    deskew: bool = True,
    skew: float | None = None,
) -> tuple[list[list[tuple[int, int, int, int]]], list[tuple[int, int]], float]:
    """Measure cells per system (image coordinates), the systems, and the mask-to-image scale.

    A slightly rotated scan first has its staff lines levelled (:func:`estimate_skew`,
    :func:`shear_mask`), because the row-ink test cannot see a line that walks across the page;
    every box this function returns is sheared back to image coordinates
    (:func:`unshear_box`), so callers keep working in the page's own space.  A level page takes
    the exact same path as before: the shear is 0 and the padding is 0.

    ``skew`` lets a caller that already levelled the mask pass its own estimate, so a page is not
    measured twice; ``None`` estimates it here (and only keeps the shear when it uncovers more
    staves, see :func:`level_mask`).
    """
    ink, mask_to_image = ink_mask(image, max_width)
    shear, pad = 0.0, 0
    if deskew:
        if skew is None:
            ink, shear, pad = level_mask(ink)
        else:
            shear = float(skew)
            if shear:
                ink, pad = shear_mask(ink, shear)
    bands = staff_bands(ink, ink.shape[1])
    systems = systems_from_ink(ink, bands)
    scale = mask_to_image
    # The bars are read in the levelled mask, but the detections and every caller live in image
    # space, so the bands are sheared back before either branch uses them.
    upright = []
    for top, bottom in systems:
        _x0, y0, _x1, y1 = unshear_box((0, top, ink.shape[1] - 1, bottom), shear, pad)
        upright.append((y0, y1))
    systems_scaled = [tuple(round(value * scale) for value in band) for band in upright]
    if detections:
        # The detections are the reader's own barlines: use them *instead of* the ink guess, not
        # merged with it.  Merging double-counts every stem the ink test happens to like (measured:
        # 32 -> 37 cells on one page, which then fails the count check for the wrong reason).
        rows = barline_columns_from_dets(detections, upright, scale)
        cells = [
            _cells_from_barlines(xs, top, bottom, narrow_filter=narrow_filter)
            for (top, bottom), xs in zip(systems_scaled, rows)
        ]
    else:
        # ``measure_cells`` runs on the downscaled mask, so its barlines and cell edges are in
        # *mask* pixels while this function promises image coordinates -- exactly what the
        # detections branch already fixes for its systems.  Without this scaling a 300 dpi scan
        # (or an SVG fallback page) came back with every tinted cell squeezed into the top-left
        # ``DETECT_WIDTH / image.width`` share of the page.
        cells = [
            [
                tuple(round(value * scale) for value in unshear_box(cell, shear, pad))
                for cell in row
            ]
            for row in measure_cells(ink, systems, narrow_filter=narrow_filter)
        ]
    return cells, systems_scaled, scale



def detect_measures(
    image,
    detections: Sequence[dict] | None = None,
    max_width: int = DETECT_WIDTH,
    *,
    narrow_filter: bool = False,
) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int]], float]:
    """Measure boxes in reading order, the systems, and the scale from detection space to pixels."""
    rows, systems, scale = detect_rows(image, detections, max_width, narrow_filter=narrow_filter)
    flat = [cell for row in rows for cell in row]
    return flat, systems, scale


def collapse_blank_bands(
    image,
    *,
    min_fraction: float = BLANK_BAND_FRACTION,
    margin: int = 12,
    target_height: int | None = None,
):
    """Remove page-layout gaps taller than ``min_fraction`` of the page height.

    A tall-page render spreads the systems over 30 inches, so the sheet was mostly white.  Removing
    the gaps (keeping a margin around the music) makes the two columns comparable at one glance
    without touching the notation.  When ``target_height`` is given, trim only enough whitespace
    proportionally so the left column matches the scan column's aspect ratio instead of bunching
    at the top.
    """
    numpy = _numpy()
    from PIL import Image

    gray = numpy.asarray(image.convert("L"))
    ink_rows = (gray < ROW_INK).any(axis=1)
    height = len(ink_rows)
    if height == 0 or not ink_rows.any():
        return image, []
    if target_height is not None and height <= target_height:
        return image, []
    runs: list[tuple[int, int]] = []
    start = None
    for y, has_ink in enumerate(ink_rows):
        if not has_ink and start is None:
            start = y
        elif has_ink and start is not None:
            runs.append((start, y))
            start = None
    if start is not None:
        runs.append((start, height))
    candidates = [(a, b) for a, b in runs if (b - a) > height * min_fraction]
    if not candidates:
        return image, []

    keep = numpy.ones(height, dtype=bool)
    if target_height is None:
        removed = candidates
        for a, b in removed:
            keep[a + margin : b - margin] = False
    else:
        caps = [max(0, (b - a) - 2 * margin) for a, b in candidates]
        total_cap = sum(caps)
        if total_cap == 0:
            return image, []
        excess = height - target_height
        if total_cap <= excess:
            cuts = list(caps)
        else:
            cuts = [(excess * cap) // total_cap for cap in caps]
            remainder = excess - sum(cuts)
            order = sorted(
                (i for i in range(len(candidates)) if cuts[i] < caps[i]),
                key=lambda i: ((excess * caps[i]) % total_cap, caps[i]),
                reverse=True,
            )
            for i in order[:remainder]:
                cuts[i] += 1
        removed = []
        for (a, b), cut in zip(candidates, cuts):
            if cut <= 0:
                continue
            pad = ((b - a) - cut) // 2
            cut_from = a + pad
            cut_to = cut_from + cut
            keep[cut_from:cut_to] = False
            removed.append((cut_from - margin, cut_to + margin))
        if not removed:
            return image, []

    rows = numpy.nonzero(keep)[0]
    segments: list[tuple[int, int]] = []
    segment_start = int(rows[0])
    previous = int(rows[0])
    for y in rows[1:]:
        if int(y) != previous + 1:
            segments.append((segment_start, previous + 1))
            segment_start = int(y)
        previous = int(y)
    segments.append((segment_start, previous + 1))
    total = sum(b - a for a, b in segments)
    canvas = Image.new(image.mode, (image.width, total), (255, 255, 255))
    top = 0
    for a, b in segments:
        canvas.paste(image.crop((0, a, image.width, b)), (0, top))
        top += b - a
    return canvas, removed


def ink_crop_box(image, margin: int = 26) -> tuple[int, int, int, int]:
    """The box that :func:`crop_to_ink` would cut; callers need it to shift detection coordinates."""
    from PIL import ImageOps

    gray = image.convert("L")
    box = ImageOps.invert(gray).getbbox()
    if not box:
        return (0, 0, image.width, image.height)
    left, top, right, bottom = box
    return (
        max(0, left - margin),
        max(0, top - margin),
        min(image.width, right + margin),
        min(image.height, bottom + margin),
    )


def crop_to_ink(image, margin: int = 26):
    """Trim the white margin so both columns start at the music."""
    return image.crop(ink_crop_box(image, margin))
