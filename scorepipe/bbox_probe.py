"""Visual coordinate probing, ink-column scanning, detection overlay, and bbox checks."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Iterable, Sequence

DEFAULT_DPI = 150
PDF_POINTS_PER_INCH = 72.0


def px_per_pt(dpi: float = DEFAULT_DPI) -> float:
    return dpi / PDF_POINTS_PER_INCH


def to_pixel_box(
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float = DEFAULT_DPI,
) -> tuple[int, int, int, int]:
    scale = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
    return tuple(round(float(v) * scale) for v in bbox)  # type: ignore[return-value]


def clamp_box(box: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    x0 = max(0, min(width, box[0]))
    y0 = max(0, min(height, box[1]))
    x1 = max(0, min(width, box[2]))
    y1 = max(0, min(height, box[3]))
    return (x0, y0, x1, y1)


def crop_page(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float = DEFAULT_DPI,
    zoom: float = 1.0,
):
    from PIL import Image

    im = Image.open(image_path).convert("RGB")
    box = clamp_box(to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi), im.width, im.height)
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError(f"empty crop box {bbox} on {image_path}")
    crop = im.crop(box)
    if abs(zoom - 1.0) > 1e-6:
        crop = crop.resize(
            (max(1, round(crop.width * zoom)), max(1, round(crop.height * zoom))),
            Image.LANCZOS,
        )
    return crop


def render_ruler(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float = DEFAULT_DPI,
    step: float = 50.0,
    zoom: float = 2.0,
):
    from PIL import Image, ImageDraw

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
    dpi: float = DEFAULT_DPI,
    step: float = 100.0,
    zoom: float = 1.0,
):
    from PIL import Image, ImageDraw

    unit_scale = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
    if bbox is not None:
        crop = crop_page(image_path, bbox, bbox_space=bbox_space, dpi=dpi, zoom=zoom)
        x0, y0, x1, y1 = (float(v) for v in bbox)
    else:
        im = Image.open(image_path).convert("RGB")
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


def scan_ink_columns(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float = DEFAULT_DPI,
    threshold: int = 128,
    min_gap: float = 8.0,
) -> list[dict]:
    import numpy as np
    from PIL import Image

    im = Image.open(image_path).convert("L")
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


def ink_bbox(
    image_path: str | Path,
    bbox: Sequence[float],
    *,
    bbox_space: str = "pdf-points",
    dpi: float = DEFAULT_DPI,
    threshold: int = 128,
) -> dict | None:
    import numpy as np
    from PIL import Image

    im = Image.open(image_path).convert("L")
    px_box = clamp_box(to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi), im.width, im.height)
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
    return {
        "bbox": [round(ix0 / scale, 2), round(iy0 / scale, 2), round(ix1 / scale, 2), round(iy1 / scale, 2)],
        "ink_pixels": ink_pixels,
        "ink_ratio": round(ink_pixels / area, 4),
    }


def load_detections(dets_path: str | Path) -> list[dict]:
    data = json.loads(Path(dets_path).read_text(encoding="utf-8"))
    return [item for item in data if isinstance(item, dict) and len(item.get("xyxy") or ()) == 4]


def query_detections(
    dets_path: str | Path,
    *,
    y0: float | None = None,
    y1: float | None = None,
    x0: float | None = None,
    x1: float | None = None,
    cls_prefix: str | None = "note",
) -> list[dict]:
    dets = load_detections(dets_path)
    rows: list[dict] = []
    for det in dets:
        cls = str(det.get("cls") or "")
        if cls_prefix and not cls.startswith(cls_prefix):
            continue
        bx0, by0, bx1, by1 = (float(v) for v in det["xyxy"])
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
        rows.append(
            {
                "cx": round(cx, 2),
                "cy": round(cy, 2),
                "cls": cls,
                "width": round(bx1 - bx0, 2),
                "height": round(by1 - by0, 2),
                "conf": det.get("conf"),
                "xyxy": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
            }
        )
    rows.sort(key=lambda r: (r["cx"], r["cy"]))
    return rows


def annotate_page(
    image_path: str | Path,
    dets_path: str | Path,
    *,
    bbox: Sequence[float] | None = None,
    bbox_space: str = "pdf-points",
    dpi: float = DEFAULT_DPI,
    zoom: float = 1.0,
    start_measure: int | None = None,
):
    from PIL import Image, ImageDraw

    dets = load_detections(dets_path)
    im = Image.open(image_path).convert("RGB")
    # ``xyxy`` from copisteria is in *page-image pixels* -- the OMR input PNG, i.e. the PDF page
    # rasterised at the dpi copisteria extracted it with (2480x3509 for A4 at 300 dpi), not PDF
    # points.  So the overlay works in image pixels; ``px_per_pt`` is needed only to bring a
    # ``pdf-points`` bbox into that same space.  ``scale`` is the points-to-pixels factor and is
    # also the size of the "point" in the 20 pt / 190 pt slacks below.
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
    src_dpi: float = DEFAULT_DPI,
    dst_dpi: float = 200.0,
    width: int = 1800,
    pad: int = 30,
):
    from PIL import Image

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
    dpi: float = DEFAULT_DPI,
    threshold: int = 160,
    max_det_distance_pt: float = 80.0,
) -> list[str]:
    """Warn when a fact/patch bbox falls on blank space, overflows page bounds, or misses detections."""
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

        px_box: tuple[int, int, int, int] | None = None
        if page_images and page in page_images and Path(page_images[page]).is_file():
            if page not in cached_gray:
                im = Image.open(page_images[page]).convert("L")
                cached_sizes[page] = (im.width, im.height)
                cached_gray[page] = np.asarray(im, dtype=np.uint8)
            arr = cached_gray[page]
            w, h = cached_sizes[page]
            px_box = to_pixel_box(bbox, bbox_space=bbox_space, dpi=dpi)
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
                    threshold_dist = max_det_distance_pt * (dw / (pw / px_per_pt(dpi)))
                    unit = "px"
                else:
                    # Sizes unknown: assume the detections were made on this same page image, so
                    # ``xyxy`` is page pixels and the bbox has to reach that space before the
                    # distance means anything.  The old code compared PDF points against pixels
                    # (and "image-px" against points), a ~4x mismatch at 300 dpi that flagged
                    # every correct bbox as far from its own detection.
                    factor = 1.0 if bbox_space == "image-px" else px_per_pt(dpi)
                    cmp_box = [float(v) * factor for v in bbox]
                    threshold_dist = max_det_distance_pt * px_per_pt(dpi)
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


def discover_page_images(directory: str | Path) -> dict[int, Path]:
    """Map 1-based page numbers to page-N.png / source-N.png / *_pNN.png inside a directory."""
    root = Path(directory)
    if not root.is_dir():
        return {}
    found: dict[int, Path] = {}
    patterns = (
        re.compile(r"^(?:page|source)-(\d+)\.png$", re.IGNORECASE),
        re.compile(r".*_p(\d+)\.png$", re.IGNORECASE),
    )
    for path in sorted(root.glob("*.png")):
        for pat in patterns:
            m = pat.match(path.name)
            if m:
                page = int(m.group(1))
                found.setdefault(page, path)
                break
    return found


def discover_detections(directory: str | Path) -> dict[int, list[dict]]:
    """Load ``*_pNN.dets.json`` and ``*_pNN.dets_*.json`` files into ``{page: dets}``."""
    root = Path(directory)
    if not root.is_dir():
        return {}
    found: dict[int, list[dict]] = {}
    pat = re.compile(r".*_p(\d+)\.dets(?:_[^.]+)?\.json$", re.IGNORECASE)
    for path in sorted(root.glob("*.json")):
        m = pat.match(path.name)
        if not m:
            continue
        page = int(m.group(1))
        if page in found:
            continue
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
    pat = re.compile(r"^(.*_p(\d+))\.dets(?:_[^.]+)?\.json$", re.IGNORECASE)
    sizes: dict[int, tuple[int, int]] = {}
    for path in sorted(root.glob("*.json")):
        m = pat.match(path.name)
        if not m:
            continue
        stem = m.group(1)
        page = int(m.group(2))
        if page in sizes:
            continue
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
