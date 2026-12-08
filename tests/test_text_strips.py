from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.text_strips import plan_text_strip_bands, render_text_strips


class TextStripsTest(unittest.TestCase):
    def test_aligned_strips_capture_above_between_and_below_staves(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "page-01.png"
            out_png = root / "strips.png"
            out_json = root / "strips.json"
            im = Image.new("L", (1000, 800), 255)
            d = ImageDraw.Draw(im)
            # Draw 2-staff piano system at y=160..220 and y=300..360
            for y in (160, 175, 190, 205, 220, 300, 315, 330, 345, 360):
                d.line((80, y, 920, y), fill=0, width=2)
            im.save(img, dpi=(300.0, 300.0))

            strips, info = plan_text_strip_bands(img)
            self.assertTrue(info["aligned_to_staves"])
            self.assertEqual(info["systems"], 1)
            kinds = [s["band_kind"] for s in strips]
            self.assertEqual(kinds, ["above", "between_1_2", "below"])

            res = render_text_strips(img, out_png, zoom=2.0, json_out=out_json)
            self.assertTrue(out_png.is_file())
            self.assertTrue(out_json.is_file())
            meta = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(meta["strip_count"], 3)
            self.assertGreater(res["strip_count"], 0)

    def test_blank_page_falls_back_to_six_equal_bands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img = root / "blank.png"
            Image.new("L", (600, 600), 255).save(img, dpi=(150.0, 150.0))
            strips, info = plan_text_strip_bands(img)
            self.assertFalse(info["aligned_to_staves"])
            self.assertEqual(len(strips), 6)
            self.assertTrue(all(s["band_kind"] == "unaligned_fallback" for s in strips))


if __name__ == "__main__":
    unittest.main()
