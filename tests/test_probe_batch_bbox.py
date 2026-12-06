"""Batch window measurement (``page_probe ink-bbox|columns --bboxes``).

A per-page review measures a dozen windows; one process start and one 150 dpi image decode per
window was most of that time.  These fixtures pin the two properties that matter: the numbers are
identical to the single-window call (one implementation, no drift), and one page decode serves
every window of the batch.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe import bbox_probe
from scorepipe.bbox_probe import ink_bbox, ink_bbox_many, scan_ink_columns, scan_ink_columns_many

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"
SCALE = 150.0 / 72.0  # the fixtures are 150 dpi pages measured in PDF points

#: PDF-point boxes of three marks drawn on the fixture page, plus one window with no ink.
WINDOWS = [(80.0, 190.0, 160.0, 240.0), (200.0, 190.0, 280.0, 240.0), (320.0, 190.0, 400.0, 240.0)]
EMPTY = (80.0, 300.0, 200.0, 340.0)


def _page(path: Path) -> Path:
    """A 150 dpi page with three ink marks at known PDF-point positions."""
    image = Image.new("RGB", (1250, 833), "white")
    draw = ImageDraw.Draw(image)
    for left, _top, _right, _bottom in WINDOWS:
        draw.rectangle(
            [round((left + 5) * SCALE), round(200 * SCALE), round((left + 30) * SCALE), round(230 * SCALE)],
            fill="black",
        )
    image.save(path)
    return path


class BatchWindowTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.page = _page(self.root / "page-01.png")

    def test_batch_boxes_equal_the_single_call(self) -> None:
        single = [ink_bbox(self.page, box) for box in WINDOWS]
        batch = ink_bbox_many(self.page, WINDOWS)
        self.assertEqual(single, batch)
        self.assertTrue(all(found is not None for found in batch))
        self.assertEqual(
            scan_ink_columns_many(self.page, WINDOWS),
            [scan_ink_columns(self.page, box) for box in WINDOWS],
        )

    def test_the_page_is_decoded_once_per_batch(self) -> None:
        calls = []
        real = bbox_probe._open_gray

        def counting(path):
            calls.append(path)
            return real(path)

        bbox_probe._open_gray = counting
        try:
            ink_bbox_many(self.page, WINDOWS + [EMPTY])
            scan_ink_columns_many(self.page, WINDOWS)
        finally:
            bbox_probe._open_gray = real
        self.assertEqual(len(calls), 2, "one decode per batch call, not per window")

    def test_a_window_without_ink_reports_null(self) -> None:
        batch = ink_bbox_many(self.page, [*WINDOWS, EMPTY])
        self.assertIsNotNone(batch[0])
        self.assertIsNone(batch[-1])

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(PAGE_PROBE), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_the_cli_measures_a_json_list_of_windows(self) -> None:
        request = self.root / "windows.json"
        request.write_text(
            json.dumps(
                [
                    {"name": "m1 cresc.", "bbox": list(WINDOWS[0])},
                    list(WINDOWS[1]),
                    {"bbox": list(EMPTY)},
                ]
            ),
            encoding="utf-8",
        )
        result = self._run_cli(
            "ink-bbox", "--image", str(self.page), "--bboxes", str(request), "--json"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual([row["name"] for row in rows], ["m1 cresc.", "window 2", "window 3"])
        self.assertEqual(rows[0]["bbox"], ink_bbox(self.page, WINDOWS[0])["bbox"])
        self.assertEqual(rows[0]["window"], list(WINDOWS[0]))
        self.assertIsNone(rows[2]["bbox"])
        self.assertEqual(rows[2]["ink_pixels"], 0)

    def test_the_cli_still_answers_one_window_exactly_as_before(self) -> None:
        result = self._run_cli(
            "ink-bbox", "--image", str(self.page), "--bbox", *[str(v) for v in WINDOWS[1]], "--json"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        single = json.loads(result.stdout)
        self.assertEqual(single, ink_bbox(self.page, WINDOWS[1]))

    def test_the_cli_batches_columns_too(self) -> None:
        request = self.root / "columns.json"
        request.write_text(json.dumps([{"name": "first", "bbox": list(WINDOWS[0])}]), encoding="utf-8")
        result = self._run_cli(
            "columns", "--image", str(self.page), "--bboxes", str(request), "--json"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual(rows[0]["name"], "first")
        self.assertEqual(rows[0]["runs"], scan_ink_columns(self.page, WINDOWS[0]))

    def test_a_bad_window_file_is_refused(self) -> None:
        request = self.root / "bad.json"
        request.write_text(json.dumps([{"name": "broken", "bbox": [1, 2, 3]}]), encoding="utf-8")
        result = self._run_cli(
            "ink-bbox", "--image", str(self.page), "--bboxes", str(request), "--json"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("window 1", result.stderr)

    def test_bbox_and_bboxes_are_mutually_exclusive(self) -> None:
        request = self.root / "windows2.json"
        request.write_text(json.dumps([list(WINDOWS[0])]), encoding="utf-8")
        result = self._run_cli(
            "ink-bbox",
            "--image",
            str(self.page),
            "--bbox",
            "1",
            "2",
            "3",
            "4",
            "--bboxes",
            str(request),
        )
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
