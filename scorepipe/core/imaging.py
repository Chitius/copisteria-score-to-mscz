"""Writing review images: line art, so an 8-bit palette instead of 24-bit RGB.

Every review artifact this package writes is black ink on white paper plus a handful of tint
colours -- a red/yellow bar tint, a staff-guide hue, a heat-map dot.  Saved as 24-bit RGB PNG a
composed page sheet costs 2-4 MB, a triage crop a quarter of that, and a 20-page delivery ends up
with ~300 MB of review material that nobody reads at 24 bits per pixel.

An adaptive palette costs a third to a half of that and changes nothing a reader can see.  Measured
on a 20-page scanned score (every sheet page, every triage packet): 128 colours gave 39-54 % of the
original per file with a mean channel delta of 0.02-0.10 and a worst-case delta on a handful of
antialiased edge pixels; `optimize=True` would save another 2 % for 5x the encode time, so it is off.

What must **not** go through here: the delivered score render (`score.pdf`, `rendered/`).  That is a
document the user opens, not a review aid, and it stays exactly as MuseScore wrote it.  The
paginated render MuseScore writes into `review/sheets/_render/` is its own export for the same
reason -- it feeds the measure crops and is kept untouched.
"""

from __future__ import annotations

from pathlib import Path

#: Palette size for a review image.  128 keeps the tint colours apart (a red bar tint next to an
#: amber one) while staying at a third of the file size; 64 bands them visibly on a composed sheet
#: and 256 buys only ~10 % back.
PALETTE_COLORS = 128

#: Modes an adaptive palette cannot represent without losing information (alpha) or gaining
#: nothing (already paletted, bitonal).
_KEEP_AS_WRITTEN = frozenset({"1", "L", "LA", "P", "PA", "RGBA", "CMYK"})


def palette_image(image, *, colors: int | None = PALETTE_COLORS):
    """The same picture as an adaptive 8-bit palette, or the input when that is not applicable.

    ``colors=0`` (or ``None``) disables the conversion, which is what a caller that needs true
    colour -- a photograph, an alpha channel -- should pass.
    """
    if not colors or colors < 2:
        return image
    if image.mode in _KEEP_AS_WRITTEN:
        return image
    from PIL import Image

    return image.convert("P", palette=Image.ADAPTIVE, colors=min(int(colors), 256))


def save_png(image, path, *, colors: int | None = PALETTE_COLORS) -> Path:
    """Write a review image as a palette PNG; returns the path written.

    The parent directory is created: every caller writes into a per-page or per-measure packet
    directory built on the spot.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    palette_image(image, colors=colors).save(target)
    return target
