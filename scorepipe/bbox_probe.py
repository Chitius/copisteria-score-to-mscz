"""Visual coordinate probing, ink-column scanning, detection overlay, and bbox checks."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Iterable, Sequence

from .core.ink import AUDIT_INK, GLYPH_INK, PROBE_INK, SYSTEM_INK

DEFAULT_DPI = 150
PDF_POINTS_PER_INCH = 72.0

#: Page-number matching is numeric, never by exact name: ``pdftoppm`` pads to the digit count of
#: the last page (``page-01.png`` .. ``page-10.png``) and copisteria appends the PDF ``/Rotate``
#: angle (``<stem>_p01_r90.png``, see :func:`scorepipe.copisteria.safe_page_stem`).
_ROTATION = r"(?:_r(?:90|180|270))?"
_PAGE_IMAGE_PATTERNS = (
    re.compile(rf"^(?:page|source)-(\d+){_ROTATION}\.png$", re.IGNORECASE),
    re.compile(rf"^.*_p(\d+){_ROTATION}\.png$", re.IGNORECASE),
)
_DETS_PATTERN = re.compile(
    rf"^(?P<stem>.+_p(?P<page>\d+){_ROTATION})\.dets(?:_[^.]+)?\.json$", re.IGNORECASE
)
_ROTATED_STEM = re.compile(r"_r(?:90|180|270)$", re.IGNORECASE)


def px_per_pt(dpi: float = DEFAULT_DPI) -> float:
    return float(dpi) / PDF_POINTS_PER_INCH


def image_dpi(image_or_path, fallback: float = DEFAULT_DPI) -> float:
    """The dpi an image records about itself (PNG ``pHYs``), else ``fallback``.

    ``agent_facts prepare`` renders its pages at 150 dpi, but copisteria hands the OMR a 300 dpi
    raster (``copisteria.RENDER_DPI``, capped per page by ``page_render_dpi``) and a MuseScore
    render is rasterised at 150 dpi (``review.helpers._render_pages``) or 200 dpi (proof sheets).
    Converting a ``pdf-points`` bbox with the wrong factor crops/annotates half the page, so the
    page image itself is the authority whenever it carries a resolution: Pillow surfaces the PNG
    ``pHYs`` chunk as ``Image.info["dpi"]``.  A bare ``pdfimages`` scan often has no ``pHYs`` at
    all, which is why the caller's ``--dpi`` is a fallback and not an override.

    ``image_or_path`` is a path or an already opened :class:`PIL.Image.Image`; ``info["dpi"]`` may
    be ``(xdpi, ydpi)`` (x wins) and Pillow reads a written 300 dpi back as ``299.9994``, so the
    value is rounded to two decimals.
    """
    from PIL import Image

    if image_or_path is None:
        # "no page image" is a legal state: a bbox can be checked against detections alone.
        return float(fallback)
    if isinstance(image_or_path, Image.Image):
        return _dpi_from_info(getattr(image_or_path, "info", None), fallback)
    try:
        with Image.open(image_or_path) as opened:
            info = dict(opened.info or {})
    except (OSError, ValueError, TypeError):
        return float(fallback)
    return _dpi_from_info(info, fallback)


def _dpi_from_info(info, fallback: float) -> float:
    value = (info or {}).get("dpi")
    if isinstance(value, (tuple, list)):
        value = value[0] if value else None
    try:
        dpi = float(value)
    except (TypeError, ValueError):
        return float(fallback)
    if not math.isfinite(dpi) or dpi <= 0:
        return float(fallback)
    return round(dpi, 2)


def resolve_dpi(dpi: float | None, image_or_path, bbox_space: str = "pdf-points") -> float:
    """An explicit ``dpi`` wins; ``None`` infers from the page image for ``pdf-points`` boxes.

    ``image-px`` boxes are already pixels, so the factor is 1 and the dpi never matters.
    """
    if dpi is not None:
        return float(dpi)
    if bbox_space == "image-px":
        return float(DEFAULT_DPI)
    return image_dpi(image_or_path, DEFAULT_DPI)


def to_pixel_box(
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
) -> tuple[int, int, int, int]:
    """Map a bbox to pixels; ``dpi=None`` means "no image available", i.e. :data:`DEFAULT_DPI`."""
    scale = 1.0 if bbox_space == "image-px" else px_per_pt(resolve_dpi(dpi, None, bbox_space))
    return tuple(round(float(v) * scale) for v in bbox)  # type: ignore[return-value]


def clamp_box(box: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    x0 = max(0, min(width, box[0]))
    y0 = max(0, min(height, box[1]))
    x1 = max(0, min(width, box[2]))
    y1 = max(0, min(height, box[3]))
    return (x0, y0, x1, y1)


STAFF_GUIDE_COLORS: tuple[tuple[int, int, int], ...] = (
    (220, 38, 38),   # Line 5 (top): red
    (22, 163, 74),   # Line 4: green
    (37, 99, 235),   # Line 3 (middle): blue
    (234, 88, 12),   # Line 2: orange
    (147, 51, 234),  # Line 1 (bottom): purple
)


def detect_crop_staff_lines(image) -> list[list[float]]:
    """Detect 5-line staff y-coordinates in pixel space on an RGB/grayscale crop image."""
    import numpy as np

    from .proof_sheet.geometry import staff_line_positions

    gray = np.asarray(image.convert("L"))
    if gray.size == 0:
        return []
    ink = gray < GLYPH_INK
    return staff_line_positions(ink, int(gray.shape[1]))


def overlay_staff_guides(
    image,
    *,
    staff_lines: Sequence[Sequence[float]] | None = None,
    alpha: int = 130,
    ledger_ticks: int = 2,
    line_width: int = 1,
):
    """Return a copy of ``image`` with color-coded 5-line staff guides and edge ledger ticks.

    Top line (L5) to bottom line (L1) are tinted red, green, blue, orange, purple at low alpha
    so noteheads and accidentals remain unobstructed while line/space pitch reading is unambiguous.
    """
    from PIL import Image, ImageDraw

    base = image.convert("RGBA")
    staves = list(staff_lines) if staff_lines is not None else detect_crop_staff_lines(base)
    if not staves:
        return base.convert("RGB")

    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = base.size
    stroke = max(1, int(line_width))
    tick_len = max(10, min(28, width // 22))
    ledger_color = (90, 96, 108, min(140, max(50, alpha + 20)))

    for lines in staves:
        if len(lines) != 5:
            continue
        spacings = [b - a for a, b in zip(lines, lines[1:]) if b > a]
        sp = sum(spacings) / len(spacings) if spacings else 0.0
        for idx, y_val in enumerate(lines):
            y = round(float(y_val))
            if not (0 <= y < height):
                continue
            r, g, b = STAFF_GUIDE_COLORS[idx]
            draw.line([(0, y), (width - 1, y)], fill=(r, g, b, alpha), width=stroke)
            label = f"L{5 - idx}"
            # Small edge marker at left margin only when the crop is wide enough not to crowd notes.
            if width >= 140:
                draw.text((2, max(0, y - 5)), label, fill=(r, g, b, min(220, alpha + 90)))
        if sp >= 3.0 and ledger_ticks > 0:
            for k in range(1, ledger_ticks + 1):
                for y_ledger in (round(lines[0] - k * sp), round(lines[-1] + k * sp)):
                    if 0 <= y_ledger < height:
                        draw.line([(0, y_ledger), (tick_len, y_ledger)], fill=ledger_color, width=stroke)
                        draw.line(
                            [(max(0, width - tick_len), y_ledger), (width - 1, y_ledger)],
                            fill=ledger_color,
                            width=stroke,
                        )

    return Image.alpha_composite(base, overlay).convert("RGB")


def crop_page(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    zoom: float = 1.0,
    staff_guides: bool = False,
):
    from PIL import Image

    with Image.open(image_path) as opened:
        im = opened.convert("RGB")
    dpi = resolve_dpi(dpi, image_path, bbox_space)
    box = clamp_box(to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi), im.width, im.height)
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError(f"empty crop box {bbox} on {image_path}")
    crop = im.crop(box)
    detected_lines = detect_crop_staff_lines(crop) if staff_guides else None
    if abs(zoom - 1.0) > 1e-6:
        crop = crop.resize(
            (max(1, round(crop.width * zoom)), max(1, round(crop.height * zoom))),
            Image.LANCZOS,
        )
        if detected_lines:
            detected_lines = [[y * zoom for y in staff] for staff in detected_lines]
    if staff_guides:
        crop = overlay_staff_guides(
            crop,
            staff_lines=detected_lines,
            line_width=max(1, round(zoom * 0.85)),
        )
    return crop


def render_ruler(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    step: float = 50.0,
    zoom: float = 2.0,
):
    from PIL import Image, ImageDraw

    dpi = resolve_dpi(dpi, image_path, bbox_space)
    crop = crop_page(image_path, bbox, bbox_space=bbox_space, dpi=dpi, zoom=zoom)
    pad = 70
    canvas = Image.new("RGB", (crop.width, crop.height + pad), "white")
    canvas.paste(crop, (0, pad))
    draw = ImageDraw.Draw(canvas)
    scale = (1.0 if bbox_space == "image-px" else px_per_pt(dpi)) * zoom
    x0, _y0, x1, _y1 = (float(v) for v in bbox)
    value = x0
    step_val = max(1.0, float(step))
    while value <= x1 + 1e-6:
        x = (value - x0) * scale
        draw.line([(x, 0), (x, pad + crop.height)], fill=(255, 120, 120), width=2)
        draw.text((x + 2, 2), f"{int(round(value))}", fill=(200, 0, 0))
        value += step_val
    return canvas


def render_grid(
    image_path: str | Path,
    bbox: Sequence[float] | None = None,
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    step: float = 100.0,
    zoom: float = 1.0,
):
    from PIL import Image, ImageDraw

    dpi = resolve_dpi(dpi, image_path, bbox_space)
    unit_scale = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
    if bbox is not None:
        crop = crop_page(image_path, bbox, bbox_space=bbox_space, dpi=dpi, zoom=zoom)
        x0, y0, x1, y1 = (float(v) for v in bbox)
    else:
        with Image.open(image_path) as opened:
            im = opened.convert("RGB")
        x0, y0 = 0.0, 0.0
        x1, y1 = im.width / unit_scale, im.height / unit_scale
        crop = (
            im.resize((max(1, round(im.width * zoom)), max(1, round(im.height * zoom))), Image.LANCZOS)
            if abs(zoom - 1.0) > 1e-6
            else im
        )

    pad_left, pad_top = 60, 40
    canvas = Image.new("RGB", (crop.width + pad_left, crop.height + pad_top), "white")
    canvas.paste(crop, (pad_left, pad_top))
    draw = ImageDraw.Draw(canvas)
    scale = unit_scale * zoom
    step_val = max(1.0, float(step))

    x_val = x0
    while x_val <= x1 + 1e-6:
        x_px = pad_left + (x_val - x0) * scale
        draw.line([(x_px, 0), (x_px, canvas.height)], fill=(255, 130, 130), width=1)
        draw.text((x_px + 2, 4), f"{int(round(x_val))}", fill=(190, 0, 0))
        x_val += step_val

    y_val = y0
    while y_val <= y1 + 1e-6:
        y_px = pad_top + (y_val - y0) * scale
        draw.line([(0, y_px), (canvas.width, y_px)], fill=(120, 170, 255), width=1)
        draw.text((4, y_px + 2), f"{int(round(y_val))}", fill=(0, 70, 190))
        y_val += step_val
    return canvas


def _open_gray(image_path: str | Path):
    from PIL import Image

    with Image.open(image_path) as opened:
        return opened.convert("L")


def _scan_columns_in(
    im,
    dpi: float,
    bbox: Sequence[float],
    *,
    bbox_space: str,
    threshold: int,
    min_gap: float,
) -> list[dict]:
    import numpy as np

    px_box = clamp_box(to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi), im.width, im.height)
    if px_box[2] <= px_box[0] or px_box[3] <= px_box[1]:
        return []
    arr = np.asarray(im.crop(px_box), dtype=np.uint8)
    col_counts = (arr < threshold).sum(axis=0)
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for idx, val in enumerate(col_counts):
        if val > 0 and start is None:
            start = idx
        elif val == 0 and start is not None:
            runs.append((start, idx))
            start = None
    if start is not None:
        runs.append((start, len(col_counts)))
    scale = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
    gap_px = min_gap * scale
    merged: list[list[int]] = []
    for run_start, run_end in runs:
        if merged and run_start - merged[-1][1] < gap_px:
            merged[-1][1] = run_end
        else:
            merged.append([run_start, run_end])
    origin_x = float(bbox[0])
    out: list[dict] = []
    for s_px, e_px in merged:
        left = origin_x + s_px / scale
        right = origin_x + e_px / scale
        ink_px = int(col_counts[s_px:e_px].sum())
        out.append(
            {
                "x0": round(left, 2),
                "x1": round(right, 2),
                "width": round(right - left, 2),
                "center": round((left + right) / 2.0, 2),
                "ink_pixels": ink_px,
            }
        )
    return out


def scan_ink_columns(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    threshold: int = PROBE_INK,
    min_gap: float = 8.0,
) -> list[dict]:
    im = _open_gray(image_path)
    resolved = resolve_dpi(dpi, image_path, bbox_space)
    return _scan_columns_in(
        im, resolved, bbox, bbox_space=bbox_space, threshold=threshold, min_gap=min_gap
    )


def scan_ink_columns_many(
    image_path: str | Path,
    boxes: Sequence[Sequence[float]],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    threshold: int = PROBE_INK,
    min_gap: float = 8.0,
) -> list[list[dict]]:
    """``scan_ink_columns`` for many windows, decoding the page once.

    A review pass measures a dozen windows per page; opening and converting a 150 dpi A4 page for
    each of them cost more than the measurements themselves.  The numbers are identical to the
    single-window call (there is one implementation), only the decode is shared.
    """
    im = _open_gray(image_path)
    resolved = resolve_dpi(dpi, image_path, bbox_space)
    return [
        _scan_columns_in(
            im, resolved, bbox, bbox_space=bbox_space, threshold=threshold, min_gap=min_gap
        )
        for bbox in boxes
    ]


def _ink_bbox_in(
    im,
    dpi: float,
    bbox: Sequence[float],
    *,
    bbox_space: str,
    threshold: int,
) -> dict | None:
    import numpy as np

    requested = to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi)
    px_box = clamp_box(requested, im.width, im.height)
    if px_box[2] <= px_box[0] or px_box[3] <= px_box[1]:
        return None
    crop = im.crop(px_box)
    arr = np.asarray(crop, dtype=np.uint8)
    mask = arr < threshold
    ink_pixels = int(mask.sum())
    if ink_pixels == 0:
        return None
    ys, xs = np.nonzero(mask)
    ix0 = px_box[0] + int(xs.min())
    iy0 = px_box[1] + int(ys.min())
    ix1 = px_box[0] + int(xs.max()) + 1
    iy1 = px_box[1] + int(ys.max()) + 1
    scale = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
    area = max(1, (px_box[2] - px_box[0]) * (px_box[3] - px_box[1]))
    clipped = (
        (requested[0] >= 0 and ix0 <= px_box[0])
        or (requested[1] >= 0 and iy0 <= px_box[1])
        or (requested[2] <= im.width and ix1 >= px_box[2])
        or (requested[3] <= im.height and iy1 >= px_box[3])
    )
    return {
        "bbox": [round(ix0 / scale, 2), round(iy0 / scale, 2), round(ix1 / scale, 2), round(iy1 / scale, 2)],
        "ink_pixels": ink_pixels,
        "ink_ratio": round(ink_pixels / area, 4),
        "clipped": clipped,
    }


def ink_bbox(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    threshold: int = PROBE_INK,
) -> dict | None:
    """The tight ink box inside ``bbox``, or ``None`` when the window holds no ink.

    ``clipped`` reports that the ink reaches an edge of the *requested* window, so the returned
    box is the window rather than the mark inside it.  Without that flag a window whose border
    runs through a staff line returns the window itself and looks like a successful measurement
    (the ink ratio stays plausible), which is exactly the number an evidence ``bbox`` must not be.
    A window edge that falls outside the image is the page edge and does not count as clipped.
    """
    im = _open_gray(image_path)
    resolved = resolve_dpi(dpi, image_path, bbox_space)
    return _ink_bbox_in(im, resolved, bbox, bbox_space=bbox_space, threshold=threshold)


def ink_bbox_many(
    image_path: str | Path,
    boxes: Sequence[Sequence[float]],
    *,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    threshold: int = PROBE_INK,
) -> list[dict | None]:
    """``ink_bbox`` for many windows, decoding the page once (see ``scan_ink_columns_many``)."""
    im = _open_gray(image_path)
    resolved = resolve_dpi(dpi, image_path, bbox_space)
    return [
        _ink_bbox_in(im, resolved, bbox, bbox_space=bbox_space, threshold=threshold)
        for bbox in boxes
    ]


def load_detections(dets_path: str | Path) -> list[dict]:
    data = json.loads(Path(dets_path).read_text(encoding="utf-8"))
    return [item for item in data if isinstance(item, dict) and len(item.get("xyxy") or ()) == 4]


def detection_image(dets_path: str | Path) -> Path | None:
    """The OMR raster a ``*_pNN.dets*.json`` file was made from, or ``None``.

    It is the PNG of the same stem beside the detections, or beside them in the sibling
    ``pages`` directory (copisteria writes the detections to ``work/copisteria`` and the rasters
    to ``work/pages``).  The detection boxes are pixels of that raster.
    """
    dets = Path(dets_path)
    match = _DETS_PATTERN.match(dets.name)
    if not match:
        return None
    stem = match.group("stem")
    candidates = [dets.parent / f"{stem}.png"]
    if dets.parent.name.lower() == "copisteria":
        candidates.append(dets.parent.parent / "pages" / f"{stem}.png")
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def detection_dpi(
    dets_path: str | Path,
    *,
    dpi: float | None = None,
    image_path: str | Path | None = None,
) -> float:
    """Resolve the raster DPI for ``dets_path`` (explicit -> image_path -> sibling PNG -> 300.0)."""
    if dpi is not None:
        return float(dpi)
    if image_path is not None:
        return image_dpi(image_path, fallback=300.0)
    raster = detection_image(dets_path)
    if raster is not None:
        return image_dpi(raster, fallback=300.0)
    return 300.0


def query_detections(
    dets_path: str | Path,
    *,
    y0: float | None = None,
    y1: float | None = None,
    x0: float | None = None,
    x1: float | None = None,
    cls_prefix: str | None = "note",
    bbox_space: str = "image-px",
    dpi: float | None = None,
    image_path: str | Path | None = None,
) -> list[dict]:
    if bbox_space not in ("image-px", "pdf-points"):
        raise ValueError(f"unsupported bbox_space {bbox_space!r}; expected 'image-px' or 'pdf-points'")
    det_dpi: float | None = None
    scale = 1.0
    if bbox_space == "pdf-points":
        det_dpi = detection_dpi(dets_path, dpi=dpi, image_path=image_path)
        scale = px_per_pt(det_dpi)
    dets = load_detections(dets_path)
    rows: list[dict] = []
    for det in dets:
        cls = str(det.get("cls") or "")
        if cls_prefix and not cls.startswith(cls_prefix):
            continue
        bx0, by0, bx1, by1 = (float(v) / scale for v in det["xyxy"])
        cx = (bx0 + bx1) / 2.0
        cy = (by0 + by1) / 2.0
        if y0 is not None and cy < y0:
            continue
        if y1 is not None and cy > y1:
            continue
        if x0 is not None and cx < x0:
            continue
        if x1 is not None and cx > x1:
            continue
        row = {
            "cx": round(cx, 2),
            "cy": round(cy, 2),
            "cls": cls,
            "width": round(bx1 - bx0, 2),
            "height": round(by1 - by0, 2),
            "conf": det.get("conf"),
            "xyxy": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
            "bbox_space": bbox_space,
        }
        if det_dpi is not None:
            row["dpi"] = det_dpi
        rows.append(row)
    rows.sort(key=lambda r: (r["cx"], r["cy"]))
    return rows


def annotate_page(
    image_path: str | Path,
    dets_path: str | Path,
    *,
    bbox: Sequence[float] | None = None,
    bbox_space: str = "pdf-points",
    dpi: float | None = None,
    zoom: float = 1.0,
    start_measure: int | None = None,
):
    from PIL import Image, ImageDraw

    dets = load_detections(dets_path)
    with Image.open(image_path) as opened:
        im = opened.convert("RGB")
    # ``xyxy`` from copisteria is in *page-image pixels* -- the OMR input PNG, i.e. the PDF page
    # rasterised at the dpi copisteria extracted it with (2480x3509 for A4 at 300 dpi), not PDF
    # points.  So the overlay works in image pixels; ``px_per_pt`` is needed only to bring a
    # ``pdf-points`` bbox into that same space.  ``scale`` is the points-to-pixels factor and is
    # also the size of the "point" in the 20 pt / 190 pt slacks below.
    dpi = resolve_dpi(dpi, image_path, bbox_space)
    scale = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
    if bbox is not None:
        px_box = clamp_box(to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi), im.width, im.height)
        crop = im.crop(px_box)
    else:
        px_box = (0, 0, im.width, im.height)
        crop = im
    if abs(zoom - 1.0) > 1e-6:
        crop = crop.resize(
            (max(1, round(crop.width * zoom)), max(1, round(crop.height * zoom))),
            Image.LANCZOS,
        )
    pad = 60 if bbox is not None else 0
    canvas = Image.new("RGB", (crop.width, crop.height + pad), "white")
    canvas.paste(crop, (0, pad))
    draw = ImageDraw.Draw(canvas)

    def to_x(x_px: float) -> float:
        return (x_px - px_box[0]) * zoom

    for det in dets:
        bx0, by0, bx1, by1 = (float(v) for v in det["xyxy"])
        xc = (bx0 + bx1) / 2.0
        if not (px_box[0] - 20 * scale <= xc <= px_box[2] + 20 * scale):
            continue
        cls = str(det.get("cls") or "")
        if cls.startswith("barLine"):
            draw.line([(to_x(xc), 0), (to_x(xc), canvas.height)], fill=(255, 0, 0), width=2)
            draw.text((to_x(xc) + 3, 2), f"{xc:.0f}", fill=(200, 0, 0))
        elif cls.startswith("note"):
            draw.line([(to_x(xc), 0), (to_x(xc), canvas.height)], fill=(70, 130, 255), width=1)
            if bbox is not None:
                draw.text((to_x(xc) + 2, 18), f"{xc:.0f}", fill=(0, 60, 200))
        elif cls.startswith("octave"):
            draw.line([(to_x(xc), 0), (to_x(xc), canvas.height)], fill=(0, 170, 0), width=3)
            draw.text((to_x(xc) + 3, 34), f"8@{xc:.0f}", fill=(0, 120, 0))

    if start_measure is not None and bbox is None:
        bars = [d for d in dets if str(d.get("cls") or "").startswith("barLine")]
        bars.sort(key=lambda d: d["xyxy"][1])
        systems: list[dict] = []
        for det in bars:
            cy = (det["xyxy"][1] + det["xyxy"][3]) / 2.0
            cx = (det["xyxy"][0] + det["xyxy"][2]) / 2.0
            for sys_entry in systems:
                if abs(sys_entry["y"] - cy) < 400:
                    sys_entry["xs"].append(cx)
                    break
            else:
                systems.append({"y": cy, "xs": [cx]})
        number = int(start_measure)
        for sys_entry in systems:
            xs = sorted(sys_entry["xs"])
            merged: list[float] = []
            for x in xs:
                if not merged or x - merged[-1] > 15:
                    merged.append(x)
            for idx, x in enumerate(merged[:-1]):
                # 190 pt above the system, converted to this page's pixels.
                y_px = max(2, round((sys_entry["y"] - 190 * scale) * zoom))
                draw.text((to_x(x) + 4, y_px), str(number), fill=(0, 0, 255))
                number += 1
    return canvas


def stack_crops(
    src_image: str | Path,
    src_bbox: Sequence[float],
    dst_image: str | Path,
    dst_bbox: Sequence[float],
    *,
    src_bbox_space: str = "pdf-points",
    dst_bbox_space: str = "pdf-points",
    src_dpi: float | None = None,
    dst_dpi: float | None = None,
    width: int = 1800,
    pad: int = 30,
):
    from PIL import Image

    src_dpi = resolve_dpi(src_dpi, src_image, src_bbox_space)
    dst_dpi = resolve_dpi(dst_dpi, dst_image, dst_bbox_space)
    top_raw = crop_page(src_image, src_bbox, bbox_space=src_bbox_space, dpi=src_dpi)
    bot_raw = crop_page(dst_image, dst_bbox, bbox_space=dst_bbox_space, dpi=dst_dpi)
    top = top_raw.resize((width, max(1, round(top_raw.height * width / top_raw.width))), Image.LANCZOS)
    bot = bot_raw.resize((width, max(1, round(bot_raw.height * width / bot_raw.width))), Image.LANCZOS)
    canvas = Image.new("RGB", (width, top.height + bot.height + pad), "white")
    canvas.paste(top, (0, 0))
    canvas.paste(bot, (0, top.height + pad))
    return canvas


def _rect_distance(a: Sequence[float], b: Sequence[float]) -> float:
    dx = max(0.0, float(b[0]) - float(a[2]), float(a[0]) - float(b[2]))
    dy = max(0.0, float(b[1]) - float(a[3]), float(a[1]) - float(b[3]))
    return math.hypot(dx, dy)


def check_bbox_alignment(
    items: Iterable[tuple[str, dict]],
    *,
    page_images: dict[int, Path] | None = None,
    detections: dict[int, list[dict]] | None = None,
    detection_image_sizes: dict[int, tuple[int, int]] | None = None,
    dpi: float | None = None,
    threshold: int = AUDIT_INK,
    max_det_distance_pt: float = 80.0,
) -> list[str]:
    """Warn when a fact/patch bbox falls on blank space, overflows page bounds, or misses detections.

    ``dpi=None`` (the default) means "the caller does not know": a ``pdf-points`` bbox is then
    scaled with the page image's own ``pHYs`` resolution (:func:`image_dpi`), falling back to
    :data:`DEFAULT_DPI`.  Passing an explicit dpi keeps the old, fixed-factor behaviour.
    """
    import numpy as np
    from PIL import Image

    warnings: list[str] = []
    cached_gray: dict[int, np.ndarray] = {}
    cached_sizes: dict[int, tuple[int, int]] = {}
    for prefix, item in items:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox")
        page = item.get("page")
        if not isinstance(page, int) or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in bbox):
            continue
        bbox_space = item.get("bbox_space") or "pdf-points"
        page_image = (page_images or {}).get(page)
        known_image = Path(page_image) if page_image and Path(page_image).is_file() else None
        page_dpi = resolve_dpi(dpi, known_image, bbox_space)

        px_box: tuple[int, int, int, int] | None = None
        if page_images and page in page_images and Path(page_images[page]).is_file():
            if page not in cached_gray:
                with Image.open(page_images[page]) as opened:
                    im = opened.convert("L")
                cached_sizes[page] = (im.width, im.height)
                cached_gray[page] = np.asarray(im, dtype=np.uint8)
            arr = cached_gray[page]
            w, h = cached_sizes[page]
            px_box = to_pixel_box(bbox, bbox_space=bbox_space, dpi=page_dpi)
            if px_box[2] <= 0 or px_box[3] <= 0 or px_box[0] >= w or px_box[1] >= h:
                warnings.append(
                    f"{prefix}: bbox {list(bbox)} on page {page} is outside image bounds ({w}x{h}px)"
                )
                continue
            clamped = clamp_box(px_box, w, h)
            sub = arr[clamped[1] : clamped[3], clamped[0] : clamped[2]]
            if sub.size == 0:
                continue
            ink_mask = sub < threshold
            ink_count = int(ink_mask.sum())
            if ink_count == 0:
                warnings.append(
                    f"{prefix}: bbox {list(bbox)} on page {page} contains no ink; verify coordinates"
                )
                continue
            ys, xs = np.nonzero(ink_mask)
            ink_w = int(xs.max() - xs.min() + 1)
            ink_h = int(ys.max() - ys.min() + 1)
            box_w = clamped[2] - clamped[0]
            box_h = clamped[3] - clamped[1]
            if box_w > 200 and box_h > 200 and (ink_w * ink_h) * 20 < (box_w * box_h):
                warnings.append(
                    f"{prefix}: bbox {list(bbox)} on page {page} is much larger than enclosed ink ({ink_w}x{ink_h}px inside {box_w}x{box_h}px)"
                )

        if detections and page in detections and detections[page]:
            op = item.get("op")
            if op in ("ottava", "clef", "tuplet", "dynamic", "fermata", "ornament", "arpeggio", "parentheses") or "from" in item:
                det_size = (detection_image_sizes or {}).get(page)
                page_size = cached_sizes.get(page)
                if det_size and page_size and px_box is not None and page_size[0] > 0 and page_size[1] > 0:
                    dw, dh = det_size
                    pw, ph = page_size
                    cmp_box = [
                        px_box[0] * dw / pw,
                        px_box[1] * dh / ph,
                        px_box[2] * dw / pw,
                        px_box[3] * dh / ph,
                    ]
                    threshold_dist = max_det_distance_pt * (dw / (pw / px_per_pt(page_dpi)))
                    unit = "px"
                else:
                    # Sizes unknown: assume the detections were made on this same page image, so
                    # ``xyxy`` is page pixels and the bbox has to reach that space before the
                    # distance means anything.  The old code compared PDF points against pixels
                    # (and "image-px" against points), a ~4x mismatch at 300 dpi that flagged
                    # every correct bbox as far from its own detection.
                    factor = 1.0 if bbox_space == "image-px" else px_per_pt(page_dpi)
                    cmp_box = [float(v) * factor for v in bbox]
                    threshold_dist = max_det_distance_pt * px_per_pt(page_dpi)
                    unit = "px"
                nearest = min(
                    _rect_distance(cmp_box, det["xyxy"])
                    for det in detections[page]
                    if len(det.get("xyxy") or ()) == 4
                )
                if nearest > threshold_dist:
                    warnings.append(
                        f"{prefix}: bbox {list(bbox)} on page {page} is {nearest:.1f} {unit} from nearest OMR detection"
                    )
    return warnings


def _preferred_page_file(paths: Sequence[Path]) -> Path:
    """Pick one file per page: unrotated beats rotated, then newest mtime, then name.

    Copisteria keeps the PDF ``/Rotate`` angle in the page name (``<stem>_p01_r90.png``), so a
    page can exist twice; the unrotated raster is the one every PDF-points coordinate system
    (and the reported page size) refers to.  ``_r180`` would be the same raster rotated, but the
    rule is applied uniformly so the choice is never arbitrary.
    """
    def rank(path: Path) -> tuple[int, float, str]:
        rotated = 1 if _ROTATED_STEM.search(path.stem) else 0
        try:
            mtime = -path.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (rotated, mtime, path.name)

    return min(paths, key=rank)


def discover_page_images(directory: str | Path) -> dict[int, Path]:
    """Map 1-based page numbers to page images inside a directory.

    Accepted names are ``page-<n>.png``, ``source-<n>.png`` and ``<anything>_p<n>.png``, each with
    an optional copisteria rotation suffix (``_r90``/``_r180``/``_r270``).  The page number is read
    numerically from the name, never matched as text: ``pdftoppm`` zero-pads to the digit count of
    the last page, so a 10-page export writes ``page-01.png`` .. ``page-10.png`` while a 9-page one
    writes ``page-1.png`` .. ``page-9.png``.  When a page has both a rotated and an unrotated
    image, the unrotated one wins (:func:`_preferred_page_file`).
    """
    root = Path(directory)
    if not root.is_dir():
        return {}
    groups: dict[int, list[Path]] = {}
    for path in sorted(root.glob("*.png")):
        for pattern in _PAGE_IMAGE_PATTERNS:
            match = pattern.match(path.name)
            if match:
                groups.setdefault(int(match.group(1)), []).append(path)
                break
    return {page: _preferred_page_file(paths) for page, paths in groups.items()}


def discover_detection_paths(directory: str | Path) -> dict[int, Path]:
    """Map 1-based page numbers to ``*_pNN.dets*.json`` paths (rotation-aware, one per page)."""
    root = Path(directory)
    if not root.is_dir():
        return {}
    groups: dict[int, list[Path]] = {}
    for path in sorted(root.glob("*.json")):
        match = _DETS_PATTERN.match(path.name)
        if match:
            groups.setdefault(int(match.group("page")), []).append(path)
    return {page: _preferred_page_file(paths) for page, paths in groups.items()}


def discover_detections(directory: str | Path) -> dict[int, list[dict]]:
    """Load ``*_pNN.dets.json`` and ``*_pNN.dets_*.json`` files into ``{page: dets}``.

    Rotation-suffixed siblings (``<stem>_p01_r90.dets_*.json``) are the detections of the rotated
    raster and therefore belong to the same page; see :func:`discover_detection_paths` for the
    one-file-per-page rule.
    """
    found: dict[int, list[dict]] = {}
    for page, path in discover_detection_paths(directory).items():
        try:
            found[page] = load_detections(path)
        except Exception:  # noqa: BLE001 - optional hint only
            continue
    return found


def discover_detection_image_sizes(directory: str | Path) -> dict[int, tuple[int, int]]:
    """Resolve ``(width, height)`` of the OMR input PNGs paired with ``*_pNN.dets*.json``."""
    from PIL import Image

    root = Path(directory)
    if not root.is_dir():
        return {}
    sizes: dict[int, tuple[int, int]] = {}
    for page, path in discover_detection_paths(root).items():
        match = _DETS_PATTERN.match(path.name)
        if not match:
            continue
        stem = match.group("stem")
        candidates = [root / f"{stem}.png"]
        if root.name.lower() == "copisteria":
            candidates.append(root.parent / "pages" / f"{stem}.png")
        for img_path in candidates:
            if img_path.is_file():
                try:
                    with Image.open(img_path) as im:
                        sizes[page] = (im.width, im.height)
                    break
                except Exception:  # noqa: BLE001 - optional hint only
                    continue
    return sizes


def detect_page_systems(image_path: str | Path, *, dpi: float | None = None) -> dict:
    """Detect staff systems on a page image, returning pixel & PDF-point bounding boxes."""
    import numpy as np
    from PIL import Image

    from .proof_sheet.geometry import detect_rows, staff_line_positions

    with Image.open(image_path) as opened:
        im = opened.convert("RGB")
        dpi_val = resolve_dpi(dpi, opened, "pdf-points")
    scale = px_per_pt(dpi_val)
    rows, systems, _ = detect_rows(im)
    gray = np.asarray(im.convert("L"), dtype=np.uint8)
    ink = gray < SYSTEM_INK
    entries: list[dict] = []
    for idx, (top, bottom) in enumerate(systems):
        slice_top = max(0, top)
        band = ink[slice_top : min(im.height, bottom + 1), :]
        cols = np.nonzero(band.any(axis=0))[0]
        x0 = int(cols[0]) if len(cols) else 0
        x1 = int(cols[-1]) + 1 if len(cols) else im.width
        # The five line positions of every staff in the band, in page pixels and in PDF points.
        # A caller that wants to read a pitch needs these: a notehead's y is only meaningful
        # against its staff's own lines, and the barline boxes are stroke boxes (they run a little
        # past the staff at each end), so they are not a substitute.  A band whose lines do not fit
        # the five-line model yields no entry rather than a guessed one.
        staff_lines_px = [
            [round(float(value) + slice_top, 2) for value in staff]
            for staff in staff_line_positions(band, im.width)
        ]
        h = max(1, bottom - top)
        cy0 = max(0, top - round(h * 0.45))
        cy1 = min(im.height, bottom + round(h * 0.35))
        if idx > 0:
            cy0 = max(cy0, (systems[idx - 1][1] + top) // 2)
        if idx + 1 < len(systems):
            cy1 = min(cy1, (bottom + systems[idx + 1][0]) // 2)
        cx0 = max(0, x0 - round(im.width * 0.02))
        cx1 = min(im.width, x1 + round(im.width * 0.02))
        bbox_px = [int(x0), int(top), int(x1), int(bottom)]
        crop_px = [int(cx0), int(cy0), int(cx1), int(cy1)]
        entries.append(
            {
                "system": idx + 1,
                "bbox_px": bbox_px,
                "crop_px": crop_px,
                "bbox_pt": [round(v / scale, 2) for v in bbox_px],
                "crop_pt": [round(v / scale, 2) for v in crop_px],
                "staff_lines_px": staff_lines_px,
                "staff_lines_pt": [
                    [round(value / scale, 2) for value in staff] for staff in staff_lines_px
                ],
                "measures_estimated": len(rows[idx]) if idx < len(rows) else 0,
            }
        )
    return {
        "image": str(image_path),
        "width_px": im.width,
        "height_px": im.height,
        "dpi": dpi_val,
        "system_count": len(entries),
        "systems": entries,
    }


def system_crop_box(
    image_path: str | Path, system: int, *, dpi: float | None = None
) -> tuple[int, int, int, int]:
    """Return the padded pixel crop box ``(x0, y0, x1, y1)`` for a 1-based ``system``."""
    if system < 1:
        raise ValueError(f"--system must be >= 1, got {system}")
    info = detect_page_systems(image_path, dpi=dpi)
    systems = info["systems"]
    if system > len(systems):
        raise ValueError(
            f"--system {system} out of range: detected {len(systems)} system(s) in {image_path}"
        )
    box = systems[system - 1]["crop_px"]
    return (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
