"""Rendering one page of a PDF, and cropping that render.

Both exist for the same question: a fact was injected, so what did the delivery actually print?
The source page cannot answer it and the proof sheets show whole pages, so the review loop ends
with a crop of ``score.pdf``.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from support import write_blank_pdf

from scorepipe.pdf_render import poppler_available, render_pdf_page

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"

requires_poppler = unittest.skipUnless(poppler_available(), "poppler's pdftoppm is not on PATH")


@requires_poppler
class RenderPdfPageTest(unittest.TestCase):
    def test_a_page_renders_at_the_requested_dpi(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = write_blank_pdf(Path(tmp) / "blank.pdf", width=100, height=100)
            path, cleanup = render_pdf_page(pdf, 1, dpi=72)
            self.addCleanup(cleanup.cleanup)
            with Image.open(path) as image:
                size = image.size
        self.assertEqual(size, (100, 100))

    def test_the_dpi_decides_the_raster_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = write_blank_pdf(Path(tmp) / "blank.pdf", width=100, height=100)
            path, cleanup = render_pdf_page(pdf, 1, dpi=150)
            self.addCleanup(cleanup.cleanup)
            with Image.open(path) as image:
                size = image.size
        self.assertAlmostEqual(size[0], 208, delta=3)

    def test_a_page_that_does_not_exist_is_an_error_not_a_blank_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = write_blank_pdf(Path(tmp) / "blank.pdf", pages=1)
            with self.assertRaises(RuntimeError):
                render_pdf_page(pdf, 2)


@requires_poppler
class CropRenderedPageTest(unittest.TestCase):
    def test_crop_takes_a_pdf_point_box_from_a_rendered_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = write_blank_pdf(work / "score.pdf", width=200, height=200)
            out = work / "crop.png"
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "crop",
                    "--pdf-render",
                    str(pdf),
                    "--render-page",
                    "1",
                    "--render-dpi",
                    "72",
                    "--bbox",
                    "10",
                    "10",
                    "50",
                    "50",
                    "-o",
                    str(out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with Image.open(out) as image:
                size = image.size
        self.assertEqual(size, (40, 40))

    def test_crop_says_which_page_it_needs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = write_blank_pdf(work / "score.pdf")
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "crop",
                    "--pdf-render",
                    str(pdf),
                    "--bbox",
                    "0",
                    "0",
                    "10",
                    "10",
                    "-o",
                    str(work / "crop.png"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(res.returncode, 1)
        self.assertIn("--render-page", res.stderr)


if __name__ == "__main__":
    unittest.main()
