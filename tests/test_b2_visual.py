"""Batch 2-D regressions: legend corner, scan cell scaling, and detection/PDF unit mix-ups.

Each test here failed against the audit's baseline for the reason named in its docstring; they are
kept together so the three coordinate/layout defects stay one change.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageStat

pytest.importorskip("PIL")

from scorepipe import proof_sheet  # noqa: E402
from scorepipe.bbox_probe import annotate_page, check_bbox_alignment  # noqa: E402
from scorepipe.confidence import paint  # noqa: E402


def staff_page(
    path: Path,
    barlines: list[int],
    *,
    staves: int = 1,
    width: int = 700,
    height: int = 260,
) -> Path:
    """A synthetic page: black staff lines and barlines on white, big enough for the detector."""
    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    top = 40
    for staff in range(staves):
        base = top + staff * 90
        for line in range(5):
            y = base + line * 9
            draw.line((30, y, width - 30, y), fill=(0, 0, 0), width=2)
    span = 36 + (staves - 1) * 90
    for x in barlines:
        draw.line((x, top, x, top + span), fill=(0, 0, 0), width=3)
    image.save(path)
    return path


# ---------------------------------------------------------------------------
# 8. the legend must not sit on the music
# ---------------------------------------------------------------------------


def test_the_legend_picks_the_blank_corner_not_the_inked_one():
    """Old code took ``min`` of the *brightness* mean, which is the inkiest corner."""
    image = Image.new("L", (800, 600), 255)
    ImageDraw.Draw(image).rectangle([0, 0, 240, 200], fill=0)  # ink in the top-left corner only
    box_width, box_height, pad = 200, 150, 10

    origin = paint._legend_origin(image, box_width, box_height, pad)

    assert origin != (pad, pad), "the legend landed on the inked corner"
    box = (origin[0], origin[1], origin[0] + box_width, origin[1] + box_height)
    mean = float(sum(ImageStat.Stat(image.crop(box)).mean))
    assert mean == 255.0, f"the legend corner {origin} is not blank paper (mean={mean})"


def test_the_legend_goes_to_the_only_corner_without_ink():
    """Three inked corners pin the direction: only the bottom-right corner may be chosen."""
    image = Image.new("L", (800, 600), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, 240, 200], fill=0)
    draw.rectangle([560, 0, 800, 200], fill=0)
    draw.rectangle([0, 400, 240, 600], fill=0)
    box_width, box_height, pad = 200, 150, 10

    assert paint._legend_origin(image, box_width, box_height, pad) == (
        800 - box_width - pad,
        600 - box_height - pad,
    )


# ---------------------------------------------------------------------------
# 9. cells from the ink detector must be in image, not mask, coordinates
# ---------------------------------------------------------------------------


def test_cells_from_a_wide_scan_are_returned_in_image_coordinates():
    """A >1500 px page is measured on a downscaled mask; the cells must be scaled back."""
    with tempfile.TemporaryDirectory() as tmp:
        path = staff_page(Path(tmp) / "wide.png", [40, 800, 1600, 2320], width=2400, height=300)
        rows, systems, scale = proof_sheet.detect_rows(Image.open(path).convert("RGB"))

    assert scale > 1.0, "the page should have been downscaled to DETECT_WIDTH before detection"
    cells = [cell for row in rows for cell in row]
    assert len(cells) == 3, cells
    assert max(cell[2] for cell in cells) > 1500, f"cells are still in mask space: {cells}"
    assert [cell[2] for cell in cells] == pytest.approx([800, 1600, 2320], abs=8), cells
    assert systems and systems[0][0] > 0


def test_wide_scan_cells_scale_even_through_detect_measures():
    with tempfile.TemporaryDirectory() as tmp:
        path = staff_page(Path(tmp) / "wide.png", [40, 800, 1600, 2320], width=2400, height=300)
        cells, _, scale = proof_sheet.detect_measures(Image.open(path).convert("RGB"))

    assert scale > 1.0
    assert [cell[2] for cell in cells] == pytest.approx([800, 1600, 2320], abs=8), cells


def test_detection_barlines_on_a_wide_scan_stay_in_image_coordinates():
    """The detections branch already scaled; keep that behaviour while fixing the ink branch."""
    with tempfile.TemporaryDirectory() as tmp:
        path = staff_page(Path(tmp) / "wide.png", [40, 800, 1600, 2320], width=2400, height=300)
        dets = [
            {"cls": "barLine_single", "xyxy": [38, 50, 42, 80]},
            {"cls": "barLine_single", "xyxy": [797, 50, 803, 80]},
            {"cls": "barLine_single", "xyxy": [1597, 50, 1603, 80]},
            {"cls": "barLine_final", "xyxy": [2317, 50, 2323, 80]},
        ]
        cells, _, scale = proof_sheet.detect_measures(Image.open(path).convert("RGB"), dets)

    assert scale > 1.0
    assert [cell[2] for cell in cells] == pytest.approx([800, 1600, 2320], abs=10), cells


# ---------------------------------------------------------------------------
# 10. detections are page pixels, PDF bboxes are points: one space only
# ---------------------------------------------------------------------------


PAGE_DPI = 150.0  # A4 at 150 dpi = 1240 x 1754 px
A4_POINTS = (595.0, 842.0)


def _a4_page(path: Path) -> Path:
    Image.new("RGB", (1240, 1754), (255, 255, 255)).save(path)
    return path


def _red_columns(image) -> list[int]:
    """Columns holding a pure-red overlay line (the barline marker); labels are (200, 0, 0)."""
    pixels = image.convert("RGB").load()
    width, height = image.size
    return sorted(
        {
            x
            for x in range(width)
            if any(pixels[x, y] == (255, 0, 0) for y in range(0, height, 7))
        }
    )


def test_annotate_draws_a_detection_at_its_page_pixel_x_not_its_point_x():
    """``xyxy`` is page pixels: a 150 dpi point bbox must not multiply it by 150/72 again."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        page = _a4_page(root / "page-1.png")
        dets = root / "page-1.dets.json"
        dets.write_text(
            json.dumps([{"cls": "barLine_single", "xyxy": [1096, 400, 1104, 1200], "conf": 0.9}]),
            encoding="utf-8",
        )
        # Full-page bbox in points: the marker sits at the far right of the page.
        canvas = annotate_page(
            page,
            dets,
            bbox=[0, 0, A4_POINTS[0], A4_POINTS[1]],
            bbox_space="pdf-points",
            dpi=PAGE_DPI,
        )

    columns = _red_columns(canvas)
    assert columns, "no barline marker was drawn at all"
    assert min(columns) == pytest.approx(1100, abs=3), (
        f"marker at {min(columns)} instead of 1100 px (a 150/72 mix-up lands it off the page)"
    )


def test_annotate_offsets_a_detection_by_the_cropped_pixel_origin():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        page = _a4_page(root / "page-1.png")
        dets = root / "page-1.dets.json"
        dets.write_text(
            json.dumps([{"cls": "barLine_single", "xyxy": [396, 400, 404, 1200], "conf": 0.9}]),
            encoding="utf-8",
        )
        # bbox 100..400 pt = 208..833 px at 150 dpi; the det centre (400 px) is 192 px into the crop.
        canvas = annotate_page(
            page, dets, bbox=[100, 100, 400, 400], bbox_space="pdf-points", dpi=PAGE_DPI
        )

    columns = _red_columns(canvas)
    assert columns, "the detection inside the crop was filtered out"
    assert min(columns) == pytest.approx(400 - round(100 * PAGE_DPI / 72.0), abs=3), columns


def test_bbox_alignment_fallback_compares_points_as_page_pixels():
    """Sizes unknown: the bbox is converted to pixels before meeting ``xyxy``."""
    dets = {1: [{"cls": "noteheadBlack", "xyxy": [430, 208, 440, 300]}]}
    near = [
        (
            "marks[0]",
            {"op": "ottava", "page": 1, "bbox": [100, 100, 200, 200], "bbox_space": "pdf-points"},
        )
    ]
    assert check_bbox_alignment(near, detections=dets, dpi=PAGE_DPI) == []

    far = [
        (
            "marks[1]",
            {"op": "ottava", "page": 1, "bbox": [500, 700, 540, 740], "bbox_space": "pdf-points"},
        )
    ]
    warnings = check_bbox_alignment(far, detections=dets, dpi=PAGE_DPI)
    assert len(warnings) == 1, warnings
    assert "px from nearest OMR detection" in warnings[0], warnings


def test_bbox_alignment_fallback_leaves_image_pixel_boxes_alone():
    dets = {1: [{"cls": "noteheadBlack", "xyxy": [430, 208, 440, 300]}]}
    items = [
        (
            "marks[0]",
            {"op": "ottava", "page": 1, "bbox": [420, 208, 440, 300], "bbox_space": "image-px"},
        )
    ]
    assert check_bbox_alignment(items, detections=dets, dpi=PAGE_DPI) == []
