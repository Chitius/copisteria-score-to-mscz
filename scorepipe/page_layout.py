"""Where a point on a page sits in the score: the systems, the measure cells, and the bar a
coordinate falls in.

Facts and patches are anchored by ``measure`` and ``beat``, but a word box from the text layer
and a detection box are page coordinates.  Bridging the two by hand -- grouping barline boxes per
system, folding double barlines, numbering the cells -- is where review time goes and where the
numbering silently drifts by a bar.  This module does that bridge once, with the same cell
detection the proof sheets use, so ``page_probe.py measures`` prints the cell table of a page and
``page_probe.py place`` answers "which bar is this box in".

Nothing here edits a score.  The beat a point maps to is an estimate from its horizontal share of
the bar (engraving is not linear in time), so it is reported as ``beat_estimate`` and is meant to
pick the right anchor to look at, not to be copied into a fact unchecked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence
from xml.etree import ElementTree

from .bbox_probe import (
    discover_detection_image_sizes,
    discover_detection_paths,
    image_dpi,
    load_detections,
    px_per_pt,
)
from .core.ink import SYSTEM_INK
from .core.page_order import page_sort_key
from .proof_sheet.alignment import reconcile_scan_rows
from .proof_sheet.geometry import (
    detect_rows,
    ink_crop_box,
    ink_mask,
    level_mask,
    staff_bands,
    unshear_box,
)
from .proof_sheet.models import _numpy


def page_measure_ranges(pages_dir, pattern: str = "*.musicxml") -> list[dict]:
    """Global measure range of each per-page MusicXML file, in page order.

    Delegates to :func:`scorepipe.review_excerpt.page_measure_ranges` so the page-ordering rule
    (``score_p10`` sorts after ``score_p2``, not between ``p1`` and ``p2``) lives in one place;
    the file path is re-attached here because the layout needs the file itself, not only its
    range.
    """
    from .review_excerpt import page_measure_ranges as _ranges

    root = Path(pages_dir)
    return [{**entry, "path": str(root / entry["file"])} for entry in _ranges(root, pattern)]


def measure_lengths_in_quarters(path) -> list[float]:
    """Metre length of every measure of a MusicXML file, in quarter notes.

    Only ``<time>`` changes are read, so a short pickup keeps the printed metre; the estimate
    for a point in it is relative to the cell and does not need the pickup's real length.
    """
    root = ElementTree.parse(str(path)).getroot()
    part = root.find("part")
    if part is None:
        return []
    beats_per_quarter = 4.0
    lengths: list[float] = []
    for measure in part.findall("measure"):
        time = measure.find("attributes/time")
        if time is not None:
            try:
                beats = int(time.findtext("beats", "4"))
                beat_type = int(time.findtext("beat-type", "4"))
            except ValueError:
                beats, beat_type = 4, 4
            beats_per_quarter = 4.0 / beat_type if beat_type else 4.0
        lengths.append(beats * beats_per_quarter)
    return lengths


def _scaled_detections(dets_path, origin, factor: float) -> list[dict]:
    """Detection boxes moved into the cropped working image's pixel space.

    The boxes are pixels of the OMR raster and ``origin`` is the working image's crop origin in
    *page* pixels, so the boxes are scaled first and the origin is subtracted afterwards.  When
    the raster is not the page image (300 dpi detections read on a 150 dpi ``page-N.png``) the
    other order shifts every box by ``origin * (1 - factor)``: measured on a real page, every
    barline landed 15.6 pt right of the paper and the mark placed from it went to the wrong bar.
    """
    scaled = []
    for item in load_detections(dets_path):
        x0, y0, x1, y1 = (float(value) for value in item["xyxy"])
        scaled.append(
            {
                **item,
                "xyxy": [
                    x0 * factor - origin[0],
                    y0 * factor - origin[1],
                    x1 * factor - origin[0],
                    y1 * factor - origin[1],
                ],
            }
        )
    return scaled


def page_cells(
    image_path,
    *,
    dets_path=None,
    detection_size: tuple[int, int] | None = None,
    dpi: float | None = None,
    first_measure: int = 1,
    expected: int | None = None,
    measure_lengths: Sequence[float] | None = None,
    reading=None,
) -> dict:
    """Lay a page image out into systems and numbered measure cells.

    ``detections`` boxes are in the OMR raster's pixels, which is usually not this image's
    resolution; they are rescaled by the raster width before use.  Without them the barlines are
    read from ink.  ``reading`` is the OMR reading JSON of the page; when a barline was missed it
    lets the cells be reconciled with the count the page declares.  Coordinates in the result are
    page pixels (``_px``) and PDF points (``_pt``).
    """
    from PIL import Image

    with Image.open(image_path) as opened:
        image = opened.convert("RGB")
    resolved = image_dpi(image, fallback=150.0) if dpi is None else float(dpi)
    points = px_per_pt(resolved)
    origin_x, origin_y, _right, _bottom = ink_crop_box(image)
    crop = image.crop((origin_x, origin_y, image.width, image.height))
    detections = None
    if dets_path is not None:
        width = detection_size[0] if detection_size else None
        if width:
            detections = _scaled_detections(
                dets_path, (origin_x, origin_y), image.width / float(width)
            )
    # One levelling decision for the whole page: the systems, the staff bands and the query
    # normalisation in :func:`locate` must all use the same shear, or a cell and the staff it sits
    # on disagree by the page's drift.
    ink, mask_scale = ink_mask(crop)
    levelled, shear, pad = level_mask(ink)
    rows, systems, _ = detect_rows(crop, detections, skew=shear)
    # The bands come from the *levelled* mask, exactly like the systems above, so ``staves`` is
    # the printed staff count instead of 0 on a scan that is a little rotated.  Two lists are
    # kept: ``bands`` is the upright hull of every staff (a superset, what a mark can belong to)
    # and ``levelled`` is the exact band at ``x = origin`` in the sheared frame, which
    # :func:`locate` compares against after normalising the query point.
    raw_bands = staff_bands(levelled, levelled.shape[1])
    bands = []
    levelled_bands = []
    for top, bottom in raw_bands:
        _x0, y0, _x1, y1 = unshear_box((0, top, ink.shape[1] - 1, bottom), shear, pad)
        bands.append((round(y0 * mask_scale) + origin_y, round(y1 * mask_scale) + origin_y))
        levelled_bands.append(
            (
                round((top - pad) * mask_scale) + origin_y,
                round((bottom - pad) * mask_scale) + origin_y,
            )
        )

    warnings: list[str] = []
    inferred_flat: set[int] = set()
    if reading is not None and expected is not None and sum(len(row) for row in rows) != expected:
        # The same repair the proof sheets apply: the reader's own change records say which
        # system lost a barline, so one missed detection does not shift every later number.
        numpy = _numpy()
        crop_ink = numpy.asarray(crop.convert("L")) < SYSTEM_INK
        right_edges = []
        for top, bottom in systems:
            band = crop_ink[max(0, top) : bottom + 1]
            columns = numpy.nonzero(band.any(axis=0))[0]
            right_edges.append(int(columns[-1]) if len(columns) else crop.width)
        try:
            rows, inferred, notes = reconcile_scan_rows(
                rows, systems, expected, reading, origin=(origin_x, origin_y), right_edges=right_edges
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            notes = [f"could not reconcile the cells with the reading: {error}"]
            inferred = []
        warnings.extend(notes)
        inferred_flat = set(inferred)

    numbered: list[dict] = []
    system_rows: list[dict] = []
    measure = int(first_measure)
    flat_index = 0
    for index, ((top, bottom), cells) in enumerate(zip(systems, rows), start=1):
        top_px, bottom_px = top + origin_y, bottom + origin_y
        staves = [band for band in bands if top_px - 4 <= band[0] and band[1] <= bottom_px + 4]
        levelled_staves = [
            band for band in levelled_bands if top_px - 4 <= band[0] and band[1] <= bottom_px + 4
        ]
        entry_cells: list[dict] = []
        for x0, y0, x1, y1 in cells:
            record = {
                "measure": measure,
                "printed_measure": measure,
                "system": index,
                "bbox_px": [x0 + origin_x, y0 + origin_y, x1 + origin_x, y1 + origin_y],
            }
            if flat_index in inferred_flat:
                record["inferred"] = True
            flat_index += 1
            record["bbox_pt"] = [round(value / points, 2) for value in record["bbox_px"]]
            if measure_lengths and 0 <= measure - int(first_measure) < len(measure_lengths):
                record["metre_quarters"] = measure_lengths[measure - int(first_measure)]
            numbered.append(record)
            entry_cells.append(record)
            measure += 1
        system_row = {
            "system": index,
            "bbox_px": [origin_x, top_px, origin_x + crop.width, bottom_px],
            "bbox_pt": [
                round(origin_x / points, 2),
                round(top_px / points, 2),
                round((origin_x + crop.width) / points, 2),
                round(bottom_px / points, 2),
            ],
            "staves": len(staves),
            "staff_bands_px": [list(band) for band in staves],
            "measures": [entry_cells[0]["measure"], entry_cells[-1]["measure"]]
            if entry_cells
            else None,
            "cells": entry_cells,
        }
        if shear:
            system_row["staff_bands_leveled_px"] = [list(band) for band in levelled_staves]
        system_rows.append(system_row)
    if not numbered:
        warnings.append("no staff system was detected on this page")
    if expected is not None and len(numbered) != expected:
        warnings.append(
            f"detected {len(numbered)} measure cell(s) but the page MusicXML declares {expected}; "
            "measure numbers after the first system whose count differs may be shifted"
        )
    layout = {
        "image": str(image_path),
        "width_px": image.width,
        "height_px": image.height,
        "dpi": resolved,
        "first_measure": int(first_measure),
        "expected": expected,
        "count_ok": None if expected is None else len(numbered) == expected,
        "count": len(numbered),
        "systems": system_rows,
        "warnings": warnings,
    }
    if shear:
        # Where the page's own level frame is: :func:`locate` normalises a query point with it, so
        # a mark far to the right is compared against its own staff line and not the page's drift.
        layout["deskew"] = {
            "shear": round(shear, 6),
            "pad_px": int(pad),
            "origin_px": [origin_x, origin_y],
            "scale": round(mask_scale, 6),
        }
    return layout


def locate(
    x: float,
    y: float,
    layout: dict,
    *,
    bbox_space: str = "pdf-points",
    placement: str | None = None,
    box_right: float | None = None,
    prefer_nearest_staff: bool = False,
) -> dict:
    """The system, staff and measure cell a page point falls in.

    ``x``/``y`` may be in PDF points or page pixels.  A point outside every cell is still
    answered with the nearest cell and ``inside: false`` so the caller can see how far off it is.
    A point in the gap between two systems belongs to the nearer one by default; pass
    ``placement="above"`` for a mark printed above a system (rehearsal marks, tempo words) or
    ``"below"`` for one printed under it, and the other neighbour is dropped.  ``box_right`` is
    the right edge of the box ``x``/``y`` came from, when there is one: a mark whose box ends
    just before a barline anchors to the bar that barline starts.

    A point between the staves of one system is attributed to the upper staff by default, which
    is how an expression mark printed in the gap is usually anchored.  Noteheads need the nearer
    staff instead: pass ``prefer_nearest_staff=True``.  The result also reports
    ``staff_ambiguous`` when the point is close to both staves, so a caller can label the
    attribution as low-confidence instead of treating it as a certain pitch.

    On a page that had to be levelled (:func:`scorepipe.proof_sheet.geometry.estimate_skew`) the
    point is sheared into the page's own level frame first, so a mark printed far to the right is
    compared against the staff line it actually sits on instead of the drift accumulated from the
    left edge.
    """
    if bbox_space not in ("pdf-points", "image-px"):
        raise ValueError(f"unsupported bbox_space {bbox_space!r}")
    factor = px_per_pt(layout["dpi"]) if bbox_space == "pdf-points" else 1.0
    px, py = x * factor, y * factor
    deskew = layout.get("deskew") or {}
    shear = float(deskew.get("shear") or 0.0)
    if shear:
        origin_x = float((deskew.get("origin_px") or [0.0])[0])
        py = py - shear * (px - origin_x)
    systems = layout["systems"]
    if not systems:
        return {"inside": False, "system": None, "measure": None, "reason": "no system detected"}

    ordered = sorted(systems, key=lambda system: system["bbox_px"][1])
    containing = [system for system in ordered if system["bbox_px"][1] <= py <= system["bbox_px"][3]]
    between = None
    if containing:
        system = containing[0]
    else:
        above = [system for system in ordered if system["bbox_px"][3] < py]
        below = [system for system in ordered if system["bbox_px"][1] > py]
        if placement == "above" and below:
            system = below[0]
            between = above[-1] if above else None
        elif placement == "below" and above:
            system = above[-1]
            between = below[0] if below else None
        else:
            system = min(
                ordered,
                key=lambda item: min(
                    abs(py - item["bbox_px"][1]), abs(py - item["bbox_px"][3])
                ),
            )
            if system in below and above:
                between = above[-1]
            elif system in above and below:
                between = below[0]
    left, top, right, bottom = system["bbox_px"]

    staff_bands = system.get("staff_bands_leveled_px") or system.get("staff_bands_px") or []
    staff_index, staff_relation = _staff_position(
        py, staff_bands, prefer_nearest=prefer_nearest_staff
    )
    staff_ambiguous = _staff_ambiguous(py, staff_bands)

    cells = system["cells"]
    cell, inside_x, anchor = None, False, None
    if cells:
        def gap(candidate: dict) -> float:
            x0, _y0, x1, _y1 = candidate["bbox_px"]
            return 0.0 if x0 <= px <= x1 else min(abs(px - x0), abs(px - x1))

        cell = min(cells, key=gap)
        inside_x = gap(cell) == 0.0
        widths = sorted(candidate["bbox_px"][2] - candidate["bbox_px"][0] for candidate in cells)
        median = widths[len(widths) // 2] if widths else 0
        tolerance = max(10.0 * factor, 0.12 * median)
        if inside_x and box_right is not None:
            # A mark box can reach into the bar before its own: its right edge then ends just
            # short of the barline that starts the bar it belongs to.
            position = cells.index(cell)
            if position + 1 < len(cells):
                following = cells[position + 1]["bbox_px"][0]
                if 0 <= following - box_right * factor <= tolerance:
                    cell, inside_x, anchor = cells[position + 1], False, "barline-start"
        if not inside_x and anchor is None:
            # Rehearsal marks, tempo words and bar numbers are set just left of the barline they
            # belong to: a point within a small margin of a cell's left edge anchors to its start.
            x0 = cell["bbox_px"][0]
            lead = max(px, box_right * factor) if box_right is not None else px
            if px < x0 and x0 - lead <= tolerance:
                anchor = "barline-start"
    inside_y = top <= py <= bottom
    result = {
        "inside": bool(inside_x and inside_y),
        "system": system["system"],
        "system_bbox_pt": system["bbox_pt"],
        "staff": staff_index,
        "staff_position": staff_relation,
        "staff_ambiguous": staff_ambiguous,
        "measure": None,
        "printed_measure": None,
        "cell_bbox_pt": None,
        "x_fraction": None,
        "beat_estimate": None,
        "metre_quarters": None,
        "page_x_fraction": round(px / layout["width_px"], 4) if layout["width_px"] else None,
    }
    if not inside_y:
        result["reason"] = (
            "point is above the system" if py < top else "point is below the system"
        )
    if cell is not None:
        x0, _cy0, x1, _cy1 = cell["bbox_px"]
        width = float(x1 - x0) or 1.0
        fraction = 0.0 if anchor else min(1.0, max(0.0, (px - x0) / width))
        result.update(
            {
                "measure": cell["measure"],
                "printed_measure": cell["printed_measure"],
                "cell_bbox_pt": cell["bbox_pt"],
                "x_fraction": round(fraction, 3),
                "metre_quarters": cell.get("metre_quarters"),
                "cell_inferred": bool(cell.get("inferred")),
            }
        )
        if anchor:
            result["anchor"] = anchor
        if cell.get("metre_quarters"):
            result["beat_estimate"] = round(fraction * float(cell["metre_quarters"]), 2)
        if not inside_x and not anchor:
            result["reason"] = (
                "point is left of the system" if px < x0 else "point is right of the system"
            )
    if between is not None and between["cells"]:
        # The other system the gap borders: say which bar it would be there instead.
        other = min(
            between["cells"],
            key=lambda candidate: min(
                abs(px - candidate["bbox_px"][0]), abs(px - candidate["bbox_px"][2])
            ),
        )
        if other["measure"] != (cell or {}).get("measure"):
            result["between_systems"] = [between["system"], system["system"]]
            result["alternative"] = {"system": between["system"], "measure": other["measure"]}
    return result


def place_word(row: dict, layout: dict) -> dict:
    """The cell a text-layer word is printed in, located by its glyph baseline.

    ``pdftotext -bbox`` reports the font's ascent/descent box, whose y is 30-40 pt off on a
    MuseScore 4 export (and the whole box tall on MuseScore 3), so locating a word by that box
    lands it on the wrong system or in the gap between two.  :func:`scorepipe.glyph_inventory.
    attach_baselines` adds the SVG baseline of the glyphs at the word's left edge; that y is where
    the page actually prints the word.

    A word with no baseline is reported as not placed rather than placed by its box: the box y is
    exactly the number that must not become an evidence anchor.
    """
    baselines = [float(value) for value in (row.get("baselines") or [])]
    if not baselines:
        return {"placed": False, "reason": "no glyph baseline in the page SVG"}
    y = sum(baselines) / len(baselines)
    located = locate(
        float(row["x0"]), y, layout, bbox_space="pdf-points", box_right=row.get("x1")
    )
    return {"placed": True, **located}


#: A printed bar number may differ from the running count by this many bars (a barline the cells
#: missed, or one found twice); anything further is a page number or a fingering, not a bar number.
ANCHOR_DRIFT = 4


def anchor_system_numbers(layout: dict, words: Sequence[dict], printed_offset: int = 0) -> dict:
    """Re-number systems from the measure numbers the page itself prints.

    When a barline goes undetected every later cell is off by one.  A printed bar number at the
    left of a system says which measure that system starts with, so each anchored system and the
    cells after it take the printed number (plus the offset between printed and delivered
    numbers).  Two consecutive numbers also say how many bars the first system holds, so a system
    that is short has its widest cell split (both halves are marked ``inferred``) and a system
    that found one barline too many has its narrowest cell folded into its neighbour.  Every
    change is recorded as a warning.
    """
    digits = [
        word
        for word in words
        if str(word.get("text", "")).isdigit() and len(word.get("text", "")) <= 3
    ]
    if not digits:
        return layout
    points = px_per_pt(layout["dpi"])
    offset = int(printed_offset)
    ordered = sorted(layout["systems"], key=lambda item: item["bbox_px"][1])
    numbers: dict[int, int] = {}
    for system in ordered:
        if not system["cells"]:
            continue
        _left, top, _right, bottom = system["bbox_px"]
        first = system["cells"][0]["bbox_px"][0]
        height = bottom - top
        # A printed bar number may move the numbering by a bar or two (a barline the cells
        # missed); one that lands far from the running count is another digit on the page.
        sequential = system["cells"][0]["measure"]
        for word in digits:
            right = float(word["x1"]) * points
            cy = (float(word["y0"]) + float(word["y1"])) / 2 * points
            # A bar number is set right-aligned on the system's first barline, level with the top
            # staff; a page number sits further left (its right edge stops short of the barline)
            # and a fingering starts further right.
            if not (first - 4 * points <= right <= first + 6 * points):
                continue
            if not (top - height * 0.6 <= cy <= bottom):
                continue
            if abs(int(word["text"]) + offset - sequential) > ANCHOR_DRIFT:
                continue
            numbers[system["system"]] = int(word["text"])
            break
    if not numbers:
        return layout
    page_last = (
        layout["first_measure"] + layout["expected"] - 1 if layout.get("expected") else None
    )
    measure = None
    shifts = 0
    for index, system in enumerate(ordered):
        cells = system["cells"]
        if not cells:
            continue
        number = numbers.get(system["system"])
        if number is not None:
            wanted = number + offset
            if wanted != cells[0]["measure"]:
                shifts += 1
                layout["warnings"].append(
                    f"system {system['system']}: the print numbers its first bar {number}; "
                    f"cells are numbered from it (m{wanted})"
                )
            measure = wanted
        elif measure is None:
            measure = cells[0]["measure"]
        wanted_count = None
        following = ordered[index + 1] if index + 1 < len(ordered) else None
        if number is not None and following is not None and following["system"] in numbers:
            wanted_count = numbers[following["system"]] - number
        elif number is not None and following is None and page_last is not None:
            wanted_count = page_last - (number + offset) + 1
        if wanted_count is not None and wanted_count != len(cells):
            layout["warnings"].append(
                _fit_system_cells(system, wanted_count, points)
            )
        for cell in cells:
            cell["measure"] = measure
            printed = measure - offset
            cell["printed_measure"] = printed if printed >= 1 else None
            measure += 1
        system["measures"] = [cells[0]["measure"], cells[-1]["measure"]]
    layout["numbering_anchored"] = True
    layout["numbering_shifts"] = shifts
    # The numbers now come from the print, so the earlier "may be shifted" cautions no longer hold.
    layout["warnings"] = [
        warning
        for warning in layout["warnings"]
        if "may be shifted" not in warning and "could belong to any of" not in warning
    ]
    layout["count"] = sum(len(system["cells"]) for system in layout["systems"])
    if layout.get("expected") is not None:
        layout["count_ok"] = layout["count"] == layout["expected"]
    return layout


def _fit_system_cells(system: dict, wanted: int, points: float) -> str:
    """Split or fold cells until the system holds ``wanted`` bars; return the note for the report.

    A missing barline is recovered by halving the widest cell -- the same repair the proof sheets
    apply -- and a barline detected one time too many by folding the narrowest cell into the bar
    on its left.  The touched cells are marked ``inferred`` so no caller treats their edges as
    measured.
    """
    cells = system["cells"]
    label = f"system {system['system']}"
    seen = len(cells)

    def to_pt(piece: dict) -> None:
        piece["bbox_pt"] = [round(value / points, 2) for value in piece["bbox_px"]]

    while len(cells) < wanted:
        widest = max(
            range(len(cells)),
            key=lambda position: cells[position]["bbox_px"][2] - cells[position]["bbox_px"][0],
        )
        cell = cells[widest]
        x0, y0, x1, y1 = cell["bbox_px"]
        middle = (x0 + x1) // 2
        left = {**cell, "bbox_px": [x0, y0, middle, y1], "inferred": True}
        right = {**cell, "bbox_px": [middle, y0, x1, y1], "inferred": True}
        to_pt(left)
        to_pt(right)
        cells[widest : widest + 1] = [left, right]
    while len(cells) > wanted and len(cells) > 1:
        narrowest = min(
            range(1, len(cells)),
            key=lambda position: cells[position]["bbox_px"][2] - cells[position]["bbox_px"][0],
        )
        folded = cells.pop(narrowest)
        keeper = cells[narrowest - 1]
        keeper["bbox_px"][2] = folded["bbox_px"][2]
        to_pt(keeper)
        keeper["inferred"] = True
    action = "split its widest cell(s)" if len(cells) > seen else "folded a spare barline into the bar on its left"
    return (
        f"{label}: the bar numbers say it holds {wanted} bar(s) but {seen} were detected; {action} "
        "(those cells are marked inferred)"
    )


def _staff_position(
    py: float,
    bands: list[list[int] | tuple[int, int]],
    *,
    prefer_nearest: bool = False,
) -> tuple[int | None, str]:
    """Which staff of a system a y sits on, and whether it is on, above or below it.

    Points in the gap between two staves default to the upper staff (the historical anchoring
    for expression marks); ``prefer_nearest`` assigns the closer one, as noteheads require.
    """
    if not bands:
        return None, "unknown"
    ordered = sorted((int(band[0]), int(band[1])) for band in bands)
    for index, (top, bottom) in enumerate(ordered, start=1):
        if top <= py <= bottom:
            return index, "on"
    above = [band for band in ordered if band[1] < py]
    if not above:
        return 1, "above staff 1"
    if len(above) == len(ordered):
        return len(ordered), f"below staff {len(ordered)}"
    lower = len(above)
    staff = lower
    if prefer_nearest:
        upper_bottom = ordered[lower - 1][1]
        lower_top = ordered[lower][0]
        if lower_top - py < py - upper_bottom:
            staff = lower + 1
    return staff, f"between staff {lower} and staff {lower + 1}"


#: A point between two staves within this many staff spaces of both is an ambiguous attribution.
#: A grand-staff gap is usually about six spaces, so its midpoint is three spaces from each staff.
STAFF_AMBIGUITY_SPACES = 3.0


def _staff_ambiguous(py: float, bands: list[list[int] | tuple[int, int]]) -> bool:
    """True when a between-staff point is about equally close to both staves."""
    ordered = sorted((int(band[0]), int(band[1])) for band in bands)
    if len(ordered) < 2:
        return False
    above = [band for band in ordered if band[1] < py]
    below = [band for band in ordered if band[0] > py]
    if not above or not below:
        return False
    upper = above[-1]
    lower = below[0]
    height = max(1.0, float(upper[1] - upper[0]))
    space = height / 4.0
    tolerance = STAFF_AMBIGUITY_SPACES * space
    return (py - upper[1]) <= tolerance and (lower[0] - py) <= tolerance


def with_printed_offset(layout: dict, offset: int) -> dict:
    """Add the printed number of every cell (``measure - offset``) to a layout."""
    for system in layout["systems"]:
        for cell in system["cells"]:
            printed = cell["measure"] - int(offset)
            cell["printed_measure"] = printed if printed >= 1 else None
    layout["printed_offset"] = int(offset)
    return layout


#: How far outside a system a printed mark may sit and still belong to it: a tuplet numeral, an
#: octave bracket or an expression word is engraved just off the staff, while page furniture (a
#: footer page number, a credit line) is further out than any mark.
SYSTEM_MARK_MARGIN_PT = 24.0


def system_bands(layout, margin: float = SYSTEM_MARK_MARGIN_PT) -> list[tuple[float, float]]:
    """The vertical acceptance band of every system of a layout, widened by ``margin``.

    A mark belongs to the system it decorates, so a word above or below every band is page
    furniture rather than music.  A layout without usable system boxes yields no bands; callers
    then keep everything instead of hiding evidence they cannot judge.
    """
    bands: list[tuple[float, float]] = []
    for system in (layout or {}).get("systems") or []:
        bbox = system.get("bbox_pt")
        if not bbox or len(bbox) < 4:
            continue
        try:
            bands.append((float(bbox[1]) - margin, float(bbox[3]) + margin))
        except (TypeError, ValueError):
            continue
    return bands


def inside_music_area(y: float, bands: list[tuple[float, float]]) -> bool:
    """True when ``y`` falls in one of ``bands``; no bands means "unknown, keep the mark"."""
    if not bands:
        return True
    return any(y0 <= y <= y1 for y0, y1 in bands)


def resolve_dets_path(dets_dir, page: int):
    """The detections file of one page in a directory, or ``None``."""
    if not dets_dir:
        return None
    paths = discover_detection_paths(dets_dir)
    return paths.get(page)


def detection_size_for(dets_dir, page: int):
    if not dets_dir:
        return None
    return discover_detection_image_sizes(dets_dir).get(page)


def page_files(directory, pattern: str = "*.musicxml") -> list[Path]:
    return sorted(Path(directory).glob(pattern), key=page_sort_key)


def build_layout(
    image_path,
    *,
    page: int,
    dets_dir=None,
    musicxml_dir=None,
    dpi: float | None = None,
    printed_offset: int = 0,
    words: Sequence[dict] | None = None,
    ranges: Sequence[dict] | None = None,
) -> dict:
    """The layout of one page image, numbered from its real place in the score.

    With ``musicxml_dir`` (the per-page OMR MusicXML) the cells are numbered from the score's
    first measure and checked against the count the page declares; without it they start at 1.
    ``words`` are the page's text-layer words (PDF points); the bar numbers among them anchor
    each system's first cell.  ``ranges`` is :func:`page_measure_ranges` already computed for
    ``musicxml_dir``: a caller that lays out every page of a score must pass it, or every page
    re-parses the whole per-page set.
    """
    first_measure, expected, lengths, reading = 1, None, None, None
    if musicxml_dir:
        entries = ranges if ranges is not None else page_measure_ranges(musicxml_dir)
        selected = next((entry for entry in entries if entry["page"] == page), None)
        if selected is None:
            raise RuntimeError(f"no page {page} MusicXML in {musicxml_dir}")
        first_measure = selected["start_measure"]
        expected = selected["measure_count"]
        lengths = measure_lengths_in_quarters(selected["path"])
        candidate = Path(selected["path"]).with_suffix(".reading.json")
        reading = candidate if candidate.is_file() else None
    dets_path = resolve_dets_path(dets_dir, page) if dets_dir else None
    layout = page_cells(
        image_path,
        dets_path=dets_path,
        detection_size=detection_size_for(dets_dir, page) if dets_dir else None,
        dpi=dpi,
        first_measure=first_measure,
        expected=expected,
        measure_lengths=lengths,
        reading=reading,
    )
    layout["page"] = page
    if words:
        anchor_system_numbers(layout, words, printed_offset)
    elif printed_offset:
        with_printed_offset(layout, printed_offset)
    return layout


def dump(layout: dict) -> str:
    return json.dumps(layout, ensure_ascii=False, indent=2)
