"""The delivered render addressed by measure: ``page_probe.py atlas`` and ``crop --measure``."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scorepipe.proof_sheet.svg import render_atlas
from scripts import page_probe as probe_script


def _barline(x: int, top: int, bottom: int) -> str:
    return f'<polyline class="BarLine" points="{x},{top} {x},{bottom}"/>'


SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 140">'
    + _barline(10, 20, 40) + _barline(50, 20, 40) + _barline(90, 20, 40)
    + _barline(10, 90, 110) + _barline(50, 90, 110) + _barline(90, 90, 110)
    + "</svg>"
)


class RenderAtlasTest(unittest.TestCase):
    def _render_dir(self, root: Path) -> Path:
        render_dir = root / "_score"
        render_dir.mkdir()
        (render_dir / "score_svg-1.svg").write_text(SVG, encoding="utf-8")
        Image.new("RGB", (1000, 1400), "white").save(render_dir / "score_render-1.png", dpi=(300, 300))
        return render_dir

    def test_measures_are_numbered_across_the_cells_and_boxed_in_the_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            atlas = render_atlas(self._render_dir(Path(tmp)))
        page = atlas["pages"][0]
        self.assertEqual((page["cells"], page["count_ok"]), (4, None))
        self.assertEqual(page["dpi"], 300.0)
        self.assertEqual([row["measure"] for row in atlas["measures"]], [1, 2, 3, 4])
        self.assertEqual([(row["page"], row["system"]) for row in atlas["measures"]], [(1, 1), (1, 1), (1, 2), (1, 2)])
        # SVG units are 10 px each here, and 300 dpi makes a point 300/72 px
        self.assertEqual(atlas["measures"][0]["bbox_px"], [100.0, 200.0, 500.0, 400.0])
        self.assertEqual(atlas["measures"][0]["bbox_pt"], [24.0, 48.0, 120.0, 96.0])

    def test_a_page_whose_cells_disagree_with_its_musicxml_withholds_the_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            render_dir = self._render_dir(root)
            pages = root / "pages"
            pages.mkdir()
            (pages / "s_p01.musicxml").write_text(
                '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"/><measure number="2"/><measure number="3"/></part></score-partwise>',
                encoding="utf-8",
            )
            atlas = render_atlas(render_dir, pages_dir=pages)
        page = atlas["pages"][0]
        self.assertFalse(page["count_ok"])
        self.assertEqual([row["measure"] for row in atlas["measures"]], [None] * 4)
        self.assertEqual([row["unverified_measure"] for row in atlas["measures"]], [1, 2, 3, 4])

    def test_cli_lists_the_atlas_and_crops_a_measure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            render_dir = self._render_dir(root)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = probe_script.main(["atlas", "--render-dir", str(render_dir), "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(len(json.loads(out.getvalue())["measures"]), 4)

            target = root / "m2.png"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = probe_script.main(
                    ["crop", "--render-dir", str(render_dir), "--measure", "2", "-o", str(target)]
                )
            self.assertEqual(code, 0, out.getvalue())
            self.assertTrue(target.is_file())
            with Image.open(target) as cropped:
                self.assertGreater(cropped.width, 400)
            self.assertIn("measure 2", out.getvalue())

            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = probe_script.main(
                    ["crop", "--render-dir", str(render_dir), "--measure", "9", "-o", str(target)]
                )
            self.assertEqual(code, 1)

    def test_a_leading_output_flag_captures_any_subcommand_as_utf8(self):
        fixture = Path(__file__).parent / "fixtures" / "tiny.musicxml"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "survey.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = probe_script.main(
                    ["-o", str(target), "survey", "--musicxml", str(fixture), "--json"]
                )
            self.assertEqual(code, 0, out.getvalue())
            text = target.read_text(encoding="utf-8")
            self.assertIn('"measure_count"', text)
            self.assertIn(f"wrote {target}", out.getvalue())


if __name__ == "__main__":
    unittest.main()
