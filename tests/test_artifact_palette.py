"""Review images are written as palette PNGs, and the change is invisible.

The artifacts (`review/sheets/*.compare.png`, the viewer panels, the confidence heat map, the triage
crops) are black ink on white paper plus a few tint colours.  Written as 24-bit RGB a 20-page
delivery carried ~300 MB of them; a palette costs a third to a half of that.  These tests pin the
two things that must not drift: the pixels a reader sees, and the cases where a palette is wrong
(alpha, or a caller that explicitly asks for true colour).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.core.imaging import PALETTE_COLORS, palette_image, save_png

#: The two tints a sheet actually uses, far enough apart that a 64-colour palette would band them.
RED = (214, 39, 40)
AMBER = (234, 179, 8)


def _sheet(width: int = 900, height: int = 1200) -> Image.Image:
    """White paper, thin black staff lines and two tinted bars: the shape of a real artifact."""
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    for band in range(6):
        top = 80 + band * 180
        draw.rectangle([40, top, width - 40, top + 40], fill=RED)
        draw.rectangle([40, top + 50, width - 40, top + 90], fill=AMBER)
        for line in range(5):
            y = top + 100 + line * 10
            draw.line([(40, y), (width - 40, y)], fill="black", width=1)
    return image


def _roundtrip(path: Path) -> tuple[Image.Image, int]:
    with Image.open(path) as opened:
        return opened.convert("RGB"), path.stat().st_size


def _mean_delta(left: Image.Image, right: Image.Image) -> float:
    pairs = zip(left.getdata(), right.getdata())
    total = 0
    count = 0
    for pixel_a, pixel_b in pairs:
        for channel_a, channel_b in zip(pixel_a, pixel_b):
            total += abs(channel_a - channel_b)
            count += 1
    return total / max(1, count)


class PaletteWriteTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_a_sheet_is_written_as_a_palette_and_reads_the_same(self) -> None:
        image = _sheet()
        plain = self.root / "plain.png"
        image.save(plain)
        paletted = save_png(image, self.root / "paletted.png")

        with Image.open(paletted) as opened:
            self.assertEqual(opened.mode, "P")
            self.assertEqual(opened.size, image.size)

        before, plain_bytes = _roundtrip(plain)
        after, palette_bytes = _roundtrip(paletted)
        self.assertLess(palette_bytes, plain_bytes * 0.75, (palette_bytes, plain_bytes))
        self.assertLess(_mean_delta(before, after), 1.0)
        # Both tints survive as themselves: nearby colours must not collapse into one.
        palette_colours = {colour for _count, colour in after.getcolors(maxcolors=1 << 16)}
        for tint in (RED, AMBER):
            nearest = min(
                palette_colours,
                key=lambda colour: sum((a - b) ** 2 for a, b in zip(colour, tint)),
            )
            self.assertLessEqual(
                sum(abs(a - b) for a, b in zip(nearest, tint)), 40, (tint, nearest)
            )

    def test_colors_zero_keeps_true_colour(self) -> None:
        image = _sheet(120, 120)
        with Image.open(save_png(image, self.root / "rgb.png", colors=0)) as opened:
            self.assertEqual(opened.mode, "RGB")

    def test_an_alpha_channel_is_never_dropped(self) -> None:
        image = Image.new("RGBA", (60, 60), (255, 255, 255, 0))
        ImageDraw.Draw(image).rectangle([10, 10, 50, 50], fill=(0, 0, 0, 255))
        with Image.open(save_png(image, self.root / "alpha.png")) as opened:
            self.assertEqual(opened.mode, "RGBA")

    def test_the_palette_stays_within_the_documented_size(self) -> None:
        paletted = palette_image(_sheet(200, 200))
        self.assertEqual(paletted.mode, "P")
        colours = paletted.getcolors(maxcolors=1 << 16) or []
        self.assertLessEqual(len(colours), PALETTE_COLORS)

    def test_the_parent_directory_is_created(self) -> None:
        target = save_png(_sheet(80, 80), self.root / "deep" / "nested" / "sheet.png")
        self.assertTrue(target.is_file())


if __name__ == "__main__":
    unittest.main()
