"""SVG vector barline parsing and mapping to cropped/collapsed render panels."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

from PIL import Image

from .models import (
    SVG_BARLINE,
    SVG_CLASS,
    SVG_MATRIX,
    SVG_MIN_CELL,
    SVG_MUSIC_CLASSES,
    SVG_PATH,
    SVG_VIEWBOX,
    SVG_X_TOLERANCE,
)


def parse_svg_glyphs(svg_path: Path) -> list[tuple[float, float]]:
    """Where the export draws its notes and rests, in SVG units.

    MuseScore writes each glyph as ``<path class="Note" transform="matrix(a,b,c,d,e,f)">`` with the
    outline in local coordinates, so ``e``/``f`` place it.  An empty list means the file carries no
    glyph this reader recognises -- another renderer's class names -- and callers fall back to
    ignoring the evidence rather than treating every cell as empty.
    """
    text = Path(svg_path).read_text(encoding="utf-8", errors="replace")
    glyphs: list[tuple[float, float]] = []
    for attributes in SVG_PATH.findall(text):
        classes = SVG_CLASS.search(attributes)
        if classes is None or not (SVG_MUSIC_CLASSES & set(classes.group(1).split())):
            continue
        matrix = SVG_MATRIX.search(attributes)
        if matrix is None:
            continue
        try:
            glyphs.append((float(matrix.group(5)), float(matrix.group(6))))
        except ValueError:
            continue
    return glyphs


def parse_svg_measures(svg_path: Path) -> dict:
    """Barlines, systems and measure cells from MuseScore's SVG, in SVG units.

    The export draws each staff's barline as a vertical ``polyline``; the two staves of a grand
    staff produce two segments whose y ranges overlap (the upper one reaches the lower staff's top
    line), so grouping the segments by overlap recovers the systems without any pixel heuristic.
    """
    text = Path(svg_path).read_text(encoding="utf-8", errors="replace")
    view = SVG_VIEWBOX.search(text)
    width = float(view.group(3)) if view else 0.0
    height = float(view.group(4)) if view else 0.0
    segments: list[tuple[float, float, float]] = []
    for points in SVG_BARLINE.findall(text):
        try:
            pts = [tuple(float(value) for value in pair.split(",")) for pair in points.split()]
        except ValueError:
            continue
        if len(pts) < 2:
            continue
        if len({round(point[0], 1) for point in pts}) != 1:
            continue  # not a vertical line
        segments.append((pts[0][0], min(p[1] for p in pts), max(p[1] for p in pts)))
    if not segments:
        raise RuntimeError(f"{Path(svg_path).name}: no <polyline class='BarLine'> geometry")

    systems = []
    for top, bottom, xs in _group_barline_systems(segments):
        unique: list[float] = []
        for x in sorted(xs):
            if not unique or x - unique[-1] > SVG_X_TOLERANCE:
                unique.append(x)
        cells = [
            (unique[index], top, unique[index + 1], bottom)
            for index in range(len(unique) - 1)
            if unique[index + 1] - unique[index] > SVG_MIN_CELL
        ]
        cells = _merge_svg_slivers(cells)
        if cells:
            systems.append({"top": top, "bottom": bottom, "cells": cells})
    return {
        "width": width,
        "height": height,
        "systems": systems,
        "glyphs": parse_svg_glyphs(svg_path),
    }


def _merge_svg_slivers(
    cells: Sequence[tuple[float, float, float, float]], fraction: float = 0.2
) -> list[tuple[float, float, float, float]]:
    """Fold a double-barline sliver into the cell on its left; keep the first and last cell.

    MuseScore draws a final/repeat barline as two polylines a few units apart, which would show up
    as a 14-unit "measure" between 350-unit neighbours.  A real short bar (pickup, fermata bar) is
    far wider than 20% of the system median, so the threshold cannot eat one.
    """
    if len(cells) < 3:
        return list(cells)
    widths = sorted(cell[2] - cell[0] for cell in cells)
    median = widths[len(widths) // 2] or 1
    merged = [cells[0]]
    for cell in cells[1:-1]:
        if (cell[2] - cell[0]) < median * fraction:
            merged[-1] = (merged[-1][0], merged[-1][1], cell[2], merged[-1][3])
        else:
            merged.append(cell)
    merged.append(cells[-1])
    return merged


def _group_barline_systems(
    segments: Sequence[tuple[float, float, float]],
) -> list[tuple[float, float, list[float]]]:
    """Group barline segments into systems by y-overlap (both staves of a system overlap)."""
    bands: list[dict] = []
    for x, top, bottom in sorted(segments, key=lambda item: (item[1], item[0])):
        for band in bands:
            if top <= band["bottom"] + 0.5 and bottom >= band["top"] - 0.5:
                band["top"] = min(band["top"], top)
                band["bottom"] = max(band["bottom"], bottom)
                band["xs"].append(x)
                break
        else:
            bands.append({"top": top, "bottom": bottom, "xs": [x]})
    merged: list[dict] = []
    for band in sorted(bands, key=lambda item: item["top"]):
        if merged and band["top"] <= merged[-1]["bottom"] + 0.5:
            merged[-1]["bottom"] = max(merged[-1]["bottom"], band["bottom"])
            merged[-1]["xs"].extend(band["xs"])
        else:
            merged.append(band)
    return [(band["top"], band["bottom"], band["xs"]) for band in merged]


def render_atlas(render_dir, *, pages_dir=None) -> dict:
    """Measure cells of a delivered render, addressed by measure number.

    The proof sheets render the delivered score once, with the scan's page and system breaks,
    into ``<stem>_svg-N.svg`` beside ``<stem>_render-N.png`` (``render._render`` / ``_render_svg``).
    The SVG carries every barline exactly, so this pairs the two files and numbers the cells
    across the pages in order, giving each measure the box it occupies in the PNG.  A reviewer
    who wants to see measure 80 of the *delivered* score reads that box instead of guessing a
    window on a 30-inch page.

    ``pages_dir`` (the per-page MusicXML) checks each page's cell count against the measures its
    file declares; a page that disagrees is reported, and its measures keep their running number
    with ``count_ok: false``.
    """
    from ..bbox_probe import image_dpi
    from ..review_excerpt import page_measure_ranges
    from .models import RENDER_DPI

    root = Path(render_dir)
    svgs = sorted(root.glob("*_svg-*.svg"), key=_page_number)
    if not svgs:
        raise RuntimeError(
            f"no '*_svg-N.svg' in {root} (render the score with review_sheet.py first)"
        )
    ranges = {entry["page"]: entry for entry in page_measure_ranges(pages_dir)} if pages_dir else {}
    measures: list[dict] = []
    pages: list[dict] = []
    number = 1
    for svg in svgs:
        page = _page_number(svg)
        png = svg.with_name(svg.name.replace("_svg-", "_render-")).with_suffix(".png")
        if not png.is_file():
            raise RuntimeError(f"{png.name} is missing beside {svg.name}")
        geometry = parse_svg_measures(svg)
        with Image.open(png) as opened:
            width, height = opened.size
            dpi = image_dpi(opened, fallback=RENDER_DPI)
        scale = width / geometry["width"] if geometry.get("width") else 1.0
        points = 72.0 / dpi
        cells = [
            (index, cell)
            for index, system in enumerate(geometry["systems"], start=1)
            for cell in system["cells"]
        ]
        expected = ranges.get(page, {}).get("measure_count") if ranges else None
        count_ok = None if expected is None else len(cells) == expected
        first = number
        for system_index, (x0, y0, x1, y1) in cells:
            box_px = [round(value * scale, 1) for value in (x0, y0, x1, y1)]
            row = {
                "measure": number,
                "page": page,
                "system": system_index,
                "image": str(png),
                "bbox_px": box_px,
                "bbox_pt": [round(value * points, 1) for value in box_px],
                "bbox_space": "image-px",
            }
            if count_ok is False:
                # A barline the SVG drew twice (or not at all) makes the running number a guess:
                # keep it under a name that says so, as the page layout does for untrusted cells.
                row["unverified_measure"] = number
                row["measure"] = None
            measures.append(row)
            number += 1
        if count_ok is False and expected is not None:
            number = first + expected
        pages.append(
            {
                "page": page,
                "image": str(png),
                "svg": str(svg),
                "size_px": [width, height],
                "dpi": dpi,
                "svg_units_to_px": round(scale, 4),
                "measures": [first, number - 1] if cells and count_ok is not False else None,
                "cells": len(cells),
                "expected": expected,
                "count_ok": count_ok,
            }
        )
    return {"render_dir": str(root), "pages": pages, "measures": measures}


def _page_number(path) -> int:
    match = re.search(r"-(\d+)\.svg$", Path(path).name)
    return int(match.group(1)) if match else 0


def _collapsed_y(y: float, removed: Sequence[tuple[int, int]], margin: int = 12) -> float:
    """Map a y from the cropped page to the band-collapsed page.

    :func:`collapse_blank_bands` cuts every blank run longer than the threshold except its
    ``margin`` rows; the same cut has to be applied to the coordinates that come from the SVG.
    """
    shift = 0
    for start, end in removed:
        cut_from, cut_to = start + margin, end - margin
        if cut_to <= cut_from:
            continue
        if y >= cut_to:
            shift += cut_to - cut_from
        elif y > cut_from:
            shift += y - cut_from
    return y - shift


def svg_rows_to_panel(
    geometry: dict,
    image_size: tuple[int, int],
    crop_box: tuple[int, int, int, int],
    removed: Sequence[tuple[int, int]],
) -> list[list[tuple[float, float, float, float]]]:
    """Scale SVG measure cells into the panel, keeping one list per system."""
    width, height = image_size
    scale_x = width / geometry["width"] if geometry.get("width") else 1.0
    scale_y = height / geometry["height"] if geometry.get("height") else 1.0
    origin_x, origin_y = crop_box[0], crop_box[1]
    rows: list[list[tuple[float, float, float, float]]] = []
    for system in geometry["systems"]:
        rows.append(
            [
                (
                    x0 * scale_x - origin_x,
                    _collapsed_y(y0 * scale_y - origin_y, removed),
                    x1 * scale_x - origin_x,
                    _collapsed_y(y1 * scale_y - origin_y, removed),
                )
                for x0, y0, x1, y1 in system["cells"]
            ]
        )
    return rows


def svg_cells_to_panel(
    geometry: dict,
    image_size: tuple[int, int],
    crop_box: tuple[int, int, int, int],
    removed: Sequence[tuple[int, int]],
) -> list[tuple[float, float, float, float]]:
    """Scale SVG measure cells into the cropped, band-collapsed PNG of the same page."""
    return [
        cell
        for row in svg_rows_to_panel(geometry, image_size, crop_box, removed)
        for cell in row
    ]


def svg_glyphs_to_panel(
    geometry: dict,
    image_size: tuple[int, int],
    crop_box: tuple[int, int, int, int],
    removed: Sequence[tuple[int, int]],
) -> list[tuple[float, float]]:
    """Every note/rest glyph in the panel's pixel space, so a cell can be asked whether it holds one."""
    width, height = image_size
    scale_x = width / geometry["width"] if geometry.get("width") else 1.0
    scale_y = height / geometry["height"] if geometry.get("height") else 1.0
    origin_x, origin_y = crop_box[0], crop_box[1]
    return [
        (x * scale_x - origin_x, _collapsed_y(y * scale_y - origin_y, removed))
        for x, y in geometry.get("glyphs") or ()
    ]
