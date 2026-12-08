"""Build zoomed text-band contact sheets (``text-strips``) for fast visual expression reading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

from .bbox_probe import clamp_box, image_dpi, px_per_pt
from .core.imaging import save_png
from .core.text_face import font as load_text_font
from .proof_sheet.geometry import ink_mask, level_mask, staff_bands


def _group_systems(bands: Sequence[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    """Group sorted staff bands into systems by vertical gap."""
    if not bands:
        return []
    ordered = sorted(bands)
    if len(ordered) == 1:
        return [ordered]
    staff_heights = [max(1, bot - top) for top, bot in ordered]
    typical_h = sorted(staff_heights)[len(staff_heights) // 2]
    gaps = [nxt[0] - cur[1] for cur, nxt in zip(ordered, ordered[1:])]
    if not gaps:
        return [ordered]
    # A gap larger than 2.4x staff height separates systems rather than staves of one system.
    sep = max(typical_h * 2.4, 12.0)
    groups: list[list[tuple[int, int]]] = [[ordered[0]]]
    for cur, nxt in zip(ordered, ordered[1:]):
        if nxt[0] - cur[1] > sep:
            groups.append([nxt])
        else:
            groups[-1].append(nxt)
    return groups


def plan_text_strip_bands(
    image_path: str | Path,
    *,
    dpi: float | None = None,
) -> tuple[list[dict], dict]:
    """Plan candidate text-strip rectangles (in image px and PDF pt) around detected staves."""
    from PIL import Image

    path = Path(image_path)
    resolved_dpi = float(dpi) if dpi is not None else float(image_dpi(path))
    factor = px_per_pt(resolved_dpi)
    with Image.open(path) as opened:
        width, height = opened.size
        ink, mask_to_img = ink_mask(opened)

    levelled, shear, pad = level_mask(ink)
    raw_bands = staff_bands(levelled, levelled.shape[1])
    bands_px: list[tuple[int, int]] = []
    for top, bot in raw_bands:
        y0 = max(0, int(round((top - pad) * mask_to_img)))
        y1 = min(height, int(round((bot - pad + abs(shear) * levelled.shape[1]) * mask_to_img)))
        if y1 > y0:
            bands_px.append((y0, y1))

    systems = _group_systems(bands_px)
    min_band_px = max(12.0, 9.0 * factor)
    above_pad_px = max(24.0, 26.0 * factor)
    below_pad_px = max(24.0, 26.0 * factor)

    strips: list[dict] = []
    aligned = bool(systems)
    if not systems:
        step = height / 6.0
        for idx in range(6):
            y0 = int(round(idx * step))
            y1 = int(round((idx + 1) * step))
            strips.append(
                {
                    "system": None,
                    "band_kind": "unaligned_fallback",
                    "x0_px": 0,
                    "y0_px": y0,
                    "x1_px": width,
                    "y1_px": y1,
                    "x0_pt": 0.0,
                    "y0_pt": round(y0 / factor, 1),
                    "x1_pt": round(width / factor, 1),
                    "y1_pt": round(y1 / factor, 1),
                }
            )
    else:
        for sys_idx, staves in enumerate(systems, start=1):
            sys_top = staves[0][0]
            sys_bot = staves[-1][1]
            prev_bot = systems[sys_idx - 2][-1][1] if sys_idx >= 2 else 0
            next_top = systems[sys_idx][0][0] if sys_idx < len(systems) else height

            candidates: list[tuple[str, float, float]] = []
            top_y0 = max(float(prev_bot) if sys_idx > 1 else 0.0, sys_top - above_pad_px)
            if sys_top - top_y0 >= min_band_px:
                candidates.append(("above", top_y0, float(sys_top)))
            for s_idx, (cur_s, nxt_s) in enumerate(zip(staves, staves[1:]), start=1):
                if nxt_s[0] - cur_s[1] >= min_band_px:
                    candidates.append((f"between_{s_idx}_{s_idx + 1}", float(cur_s[1]), float(nxt_s[0])))
            bot_y1 = min(float(next_top) if sys_idx < len(systems) else float(height), sys_bot + below_pad_px)
            if bot_y1 - sys_bot >= min_band_px:
                candidates.append(("below", float(sys_bot), bot_y1))

            for kind, cy0, cy1 in candidates:
                bx0, by0, bx1, by1 = clamp_box((0, round(cy0), width, round(cy1)), width, height)
                if by1 <= by0:
                    continue
                strips.append(
                    {
                        "system": sys_idx,
                        "band_kind": kind,
                        "x0_px": bx0,
                        "y0_px": by0,
                        "x1_px": bx1,
                        "y1_px": by1,
                        "x0_pt": round(bx0 / factor, 1),
                        "y0_pt": round(by0 / factor, 1),
                        "x1_pt": round(bx1 / factor, 1),
                        "y1_pt": round(by1 / factor, 1),
                    }
                )

    info = {
        "image": str(path),
        "width_px": width,
        "height_px": height,
        "dpi": round(resolved_dpi, 2),
        "aligned_to_staves": aligned,
        "systems": len(systems),
        "strip_count": len(strips),
    }
    return strips, info


def render_text_strips(
    image_path: str | Path,
    out_path: str | Path,
    *,
    dpi: float | None = None,
    zoom: float = 2.5,
    split_wide_px: int = 1800,
    json_out: str | Path | None = None,
) -> dict:
    """Render a zoomed contact sheet of candidate text strips and save as a palette PNG."""
    from PIL import Image, ImageDraw

    strips, info = plan_text_strip_bands(image_path, dpi=dpi)
    factor = px_per_pt(info["dpi"])
    zoom = max(1.0, float(zoom))

    with Image.open(image_path) as opened:
        grey = opened.convert("L")
        tiles: list[tuple[Image.Image, dict]] = []
        for strip in strips:
            x0, y0, x1, y1 = strip["x0_px"], strip["y0_px"], strip["x1_px"], strip["y1_px"]
            halves = (
                [(x0, (x0 + x1) // 2, "L"), ((x0 + x1) // 2, x1, "R")]
                if (x1 - x0) > split_wide_px
                else [(x0, x1, "full")]
            )
            for hx0, hx1, half_tag in halves:
                crop = grey.crop((hx0, y0, hx1, y1)).convert("RGB")
                zw = max(1, int(round(crop.width * zoom)))
                zh = max(1, int(round(crop.height * zoom)))
                zoomed = crop.resize((zw, zh), Image.Resampling.LANCZOS)
                draw = ImageDraw.Draw(zoomed)
                # Draw subtle 10-pt y-tick lines & PDF-pt coordinate labels
                pt_start = int((y0 / factor) // 10) * 10
                pt_end = int((y1 / factor) // 10 + 1) * 10
                font_small = load_text_font(12, "y=100pt")
                for pt_y in range(pt_start, pt_end + 1, 10):
                    py = int(round((pt_y * factor - y0) * zoom))
                    if 0 <= py < zh:
                        draw.line((0, py, zw, py), fill=(190, 220, 245), width=1)
                        draw.text((4, max(0, py - 12)), f"y={pt_y}", fill=(25, 95, 175), font=font_small)
                sys_label = f"sys {strip['system']}" if strip["system"] is not None else "unaligned"
                tag = f"{sys_label} [{strip['band_kind']} {half_tag}] x={hx0 / factor:.0f}..{hx1 / factor:.0f}pt y={strip['y0_pt']:.0f}..{strip['y1_pt']:.0f}pt"
                draw.rectangle((0, 0, min(zw, 560), 18), fill=(245, 248, 252))
                draw.text((6, 2), tag, fill=(20, 35, 60), font=font_small)
                tiles.append(
                    (
                        zoomed,
                        {
                            **strip,
                            "half": half_tag,
                            "x0_pt": round(hx0 / factor, 1),
                            "x1_pt": round(hx1 / factor, 1),
                        },
                    )
                )

    header_h = 28
    gap = 6
    canvas_w = max((tile.width for tile, _ in tiles), default=800)
    canvas_h = header_h + sum(tile.height + gap for tile, _ in tiles) + 4
    canvas = Image.new("RGB", (canvas_w, canvas_h), (242, 244, 247))
    cdraw = ImageDraw.Draw(canvas)
    title_font = load_text_font(14, "Text strips")
    note = (
        f"Text strips only (not full score) | dpi={info['dpi']} zoom={zoom:g}x | "
        + ("aligned to staff bands" if info["aligned_to_staves"] else "unaligned fallback (6 equal bands)")
    )
    cdraw.text((8, 6), note, fill=(30, 41, 59), font=title_font)

    cursor_y = header_h
    placed_meta: list[dict] = []
    for tile, meta in tiles:
        canvas.paste(tile, (0, cursor_y))
        placed_meta.append(
            {
                **meta,
                "strip_box_px": [0, cursor_y, tile.width, cursor_y + tile.height],
            }
        )
        cursor_y += tile.height + gap

    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    save_png(canvas, out_file)

    result = {
        **info,
        "out": str(out_file),
        "strips": placed_meta,
    }
    if json_out is not None:
        json_file = Path(json_out)
        json_file.parent.mkdir(parents=True, exist_ok=True)
        json_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
