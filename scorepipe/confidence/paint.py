"""Image painting, legend drawing, side-by-side composition, and suspect crops."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from ..core import text_face
from ..core.imaging import save_png
from .scoring import COLOURS, KINDS

#: The legend rows, in ``KINDS`` order, plus its two footnotes.  They are drawn run by run (see
#: ``_draw_text``), so a label that is not pure ASCII -- a translated label, or a file name used as
#: one -- asks for a face that really contains its glyphs instead of the Latin face the old
#: ``_font(size)`` always handed back.
LEGEND_LABELS = {
    "changed": "changed by context",
    "existence": "existence uncertain",
    "attribute": "low attribute probability",
    "low": "read normally (reference)",
}
LEGEND_FOOTER = "numbered = review order, not a verdict"
LEGEND_HIDDEN = "blue boxes hidden; --show-low to show"


def _font(size: int, text: str | None = None):
    """The face that can draw ``text``: Latin for ASCII, the script's own face for CJK.

    ``confidence`` cannot import ``proof_sheet`` (``proof_sheet.scoring`` already imports this
    package), so the script table and the ``.notdef`` check live in ``core.text_face``, which both
    packages share.
    """
    return text_face.font(size, text)


def _draw_text(draw, text: str, size: int, x: float, y: int, fill) -> None:
    """One label, drawn run by run so a CJK label gets a face that covers it."""
    text_face.draw_left(draw, text, size, x=x, top=y, fill=fill, font_func=_font)


def _text_width(text: str, size: int) -> int:
    """Advance width of ``text`` at ``size``, summed over its runs."""
    return text_face.text_width(text, size, font_func=_font)


def _paint(page, rows: Sequence[dict], suspects: Sequence[dict], *, show_low: bool = False):
    from PIL import Image, ImageDraw

    width, height = page.size
    overlay = Image.new("RGBA", page.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    line = max(1, round(max(width, height) / 900))
    for row in rows:
        if not row["box"]:
            continue
        if row["kind"] == "low" and not show_low:
            continue
        colour = COLOURS[row["kind"]]
        draw.rectangle(
            tuple(row["box"]),
            outline=colour + (110 if row["kind"] == "low" else 235,),
            width=line,
        )
    base_font = max(14, round(width / 70))
    for index, row in enumerate(suspects, start=1):
        x0, y0, x1, y1 = row["box"]
        colour = COLOURS[row["kind"]]
        # A fixed thick outline fills a small box solid; scale it to the box.
        thickness = max(2, min(line * 2 + 1, max(2, round(min(x1 - x0, y1 - y0) / 6))))
        draw.rectangle(tuple(row["box"]), outline=colour + (255,), width=thickness)
        index_size = max(10, min(base_font, round(min(x1 - x0, y1 - y0) * 0.9)))
        _draw_index(draw, str(index), (x0, y0), colour, index_size, (width, height))
    result = page.convert("RGBA")
    result.alpha_composite(overlay)
    result = result.convert("RGB")
    _draw_legend(result, rows, show_low=show_low)
    return result


def _draw_index(draw, text: str, anchor: tuple[float, float], colour, size: int, image_size: tuple[int, int]) -> None:
    """A small white chip with the review number, kept inside the page.

    ``text`` is the review number (digits only), so its chip is measured from its single Latin
    run, but it is still drawn through ``_draw_text``: one anchor here, one anchor everywhere.
    """
    width, height = image_size
    face = _font(size, text)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=face)
    text_width, text_height = right - left, bottom - top
    x = min(max(0, anchor[0]), max(0, width - text_width - 8))
    y = anchor[1] - text_height - 8
    if y < 0:
        y = min(height - text_height - 6, anchor[1] + 2)
    draw.rectangle(
        (x, y, x + text_width + 8, y + text_height + 6),
        fill=(255, 255, 255, 245),
        outline=colour + (255,),
        width=2,
    )
    _draw_text(draw, text, size, x + 4, y + 1, (20, 20, 20, 255))


def _draw_legend(image, rows: Sequence[dict], *, show_low: bool = False) -> None:
    from PIL import ImageDraw

    draw = ImageDraw.Draw(image, "RGBA")
    width, _height = image.size
    pad = max(10, round(width / 120))
    size = max(13, round(width / 85))
    small_size = max(11, round(width / 115))
    entries = [
        (kind, f"{LEGEND_LABELS[kind]}: {sum(1 for row in rows if row['kind'] == kind)}")
        for kind in KINDS
    ]
    hidden = None if show_low else LEGEND_HIDDEN
    # Every line is measured as the sum of its script runs (a CJK label is drawn run by run) and
    # each row is at least as tall as the line's tallest run, so a CJK label cannot overlap the
    # row below it.  For the ASCII labels these are exactly the old numbers: the Latin face is
    # shorter than ``size * 1.6`` at every size used here.
    row_heights = [
        max(round(size * 1.6), text_face.line_height(text_face.run_layout(text, size, font_func=_font)))
        for _, text in entries
    ]
    widest = max([_text_width(text, size) for _, text in entries] + [_text_width(LEGEND_FOOTER, small_size)])
    swatch = round(size * 1.05)
    box_width = int(widest) + swatch + pad * 4
    footer_step = round(small_size * 1.8)
    box_height = pad * 2 + sum(row_heights) + footer_step * (2 if hidden else 1)
    x0, y0 = _legend_origin(image, box_width, box_height, pad)
    draw.rounded_rectangle(
        (x0, y0, x0 + box_width, y0 + box_height),
        radius=8,
        fill=(255, 255, 255, 238),
        outline=(150, 150, 150, 255),
        width=1,
    )
    top = y0 + pad
    for index, (_, text) in enumerate(entries):
        colour = COLOURS[KINDS[index]]
        draw.rectangle((x0 + pad, top, x0 + pad + swatch, top + swatch), fill=colour + (255,))
        _draw_text(draw, text, size, x0 + pad * 2 + swatch, top - 2, (30, 30, 30, 255))
        top += row_heights[index]
    _draw_text(draw, LEGEND_FOOTER, small_size, x0 + pad, top + 2, (90, 90, 90, 255))
    if hidden:
        _draw_text(draw, LEGEND_HIDDEN, small_size, x0 + pad, top + 2 + footer_step, (90, 90, 90, 255))


def _legend_origin(image, box_width: int, box_height: int, pad: int) -> tuple[int, int]:
    """Put the legend in the emptiest corner so it covers no music or title.

    ``ImageStat.Stat(...).mean`` on a greyscale image is *brightness*: white paper is 255, ink is
    0.  The emptiest corner is therefore the brightest one, so the mean has to be inverted before
    taking the minimum.  (Minimising the raw mean picked the inkiest corner, which is why the
    legend used to land on the music.)
    """
    from PIL import ImageStat

    width, height = image.size
    candidates = [
        (pad, pad),
        (width - box_width - pad, pad),
        (pad, height - box_height - pad),
        (width - box_width - pad, height - box_height - pad),
    ]
    candidates = [(max(0, x), max(0, y)) for x, y in candidates]
    gray = image.convert("L")

    def darkness(origin: tuple[int, int]) -> float:
        x, y = origin
        box = (x, y, min(width, x + box_width), min(height, y + box_height))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return 0.0  # no room to measure: treat the corner as blank paper
        brightness = float(sum(ImageStat.Stat(gray.crop(box)).mean))
        return 255.0 - brightness

    return min(candidates, key=darkness)


def _compose(rendered: Path, annotated) -> object:
    """Put the render beside the painted scan, scaled to a common height."""
    from PIL import Image, ImageDraw

    with Image.open(rendered) as opened:
        left = opened.convert("RGB")
    right = annotated
    target = max(left.height, right.height)
    left = _fit_height(left, target)
    right = _fit_height(right, target)
    gap = max(12, target // 60)
    header = max(20, target // 40)
    canvas = Image.new("RGB", (left.width + gap + right.width, target + header), (255, 255, 255))
    canvas.paste(left, (0, header))
    canvas.paste(right, (left.width + gap, header))
    draw = ImageDraw.Draw(canvas)
    header_size = max(12, header // 2)
    _draw_text(draw, "render", header_size, 8, 4, (60, 60, 60))
    _draw_text(draw, "OMR page, coloured by doubt", header_size, left.width + gap + 8, 4, (60, 60, 60))
    draw.line((left.width + gap // 2, 0, left.width + gap // 2, target + header), fill=(180, 180, 180))
    return canvas


def _fit_height(image, height: int):
    if image.height == height:
        return image
    from PIL import Image

    scale = height / image.height
    return image.resize((max(1, round(image.width * scale)), height), Image.LANCZOS)


def _crops(page, suspects: Sequence[dict], out_dir: Path, stem: str, crops: int) -> list[str]:
    """Cut the context crops from the *painted* image, so a crop carries the box and its number."""
    if crops <= 0:
        return []
    crop_dir = out_dir / "crops"
    crop_dir.mkdir(exist_ok=True)
    width, height = page.size
    paths: list[str] = []
    for index, row in enumerate(suspects[:crops], start=1):
        x0, y0, x1, y1 = row["box"]
        pad = max(60, int((x1 - x0) * 1.8))
        box = (
            max(0, int(x0 - pad)),
            max(0, int(y0 - pad)),
            min(width, int(x1 + pad)),
            min(height, int(y1 + pad)),
        )
        patch = page.crop(box)
        if patch.width < 40 or patch.height < 40:
            continue
        patch = patch.resize((patch.width * 2, patch.height * 2), _resample())
        path = crop_dir / f"{stem}_s{index:02d}.png"
        save_png(patch, path)
        paths.append(str(path))
    return paths


def _resample():
    from PIL import Image

    return Image.LANCZOS
