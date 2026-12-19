"""Page layout: systems, numbered measure cells, and the bar a page point falls in.

The fixtures are drawn pages, so nothing here depends on a real score: staff lines, barlines at
known x positions and, for the text-layer anchoring, a few bar numbers in PDF points.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scorepipe.page_layout import (
    anchor_system_numbers,
    locate,
    measure_lengths_in_quarters,
    page_cells,
)
from scripts import page_probe as probe_script

DPI = 150.0
PX_PER_PT = DPI / 72.0


def _draw_page(path: Path, *, systems, barlines, width=1240, height=1000) -> Path:
    """Staff systems (two staves each) with barlines at the given x positions."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    left, right = min(barlines), max(barlines)
    for top in systems:
        for staff_top in (top, top + 80):
            for line in range(5):
                y = staff_top + line * 8
                draw.line([(left, y), (right, y)], fill="black", width=1)
        draw.line([(left, top), (left, top + 112)], fill="black", width=2)
        for x in barlines:
            draw.line([(x, top), (x, top + 112)], fill="black", width=2)
    image.save(path)
    return path


class PageCellsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.image = _draw_page(
            self.dir / "page-1.png", systems=[200, 600], barlines=[100, 300, 500, 700]
        )

    def test_systems_and_cells_are_numbered_in_reading_order(self):
        layout = page_cells(self.image, dpi=DPI)
        self.assertEqual(len(layout["systems"]), 2)
        self.assertEqual(layout["count"], 6)
        measures = [
            cell["measure"] for system in layout["systems"] for cell in system["cells"]
        ]
        self.assertEqual(measures, [1, 2, 3, 4, 5, 6])
        first = layout["systems"][0]["cells"][0]
        self.assertEqual(first["bbox_px"][0], 100)
        self.assertEqual(first["bbox_px"][2], 300)
        self.assertAlmostEqual(first["bbox_pt"][0], 100 / PX_PER_PT, places=2)
        self.assertEqual(layout["systems"][0]["staves"], 2)
        self.assertTrue(layout["count_ok"] is None)

    def test_first_measure_and_expected_count_come_from_the_score(self):
        layout = page_cells(self.image, dpi=DPI, first_measure=23, expected=5)
        self.assertEqual(layout["systems"][0]["measures"], [23, 25])
        self.assertFalse(layout["count_ok"])
        self.assertTrue(any("declares 5" in warning for warning in layout["warnings"]))

    def test_measure_lengths_follow_time_changes(self):
        xml = self.dir / "page.musicxml"
        xml.write_text(
            "<score-partwise><part id=\"P1\">"
            "<measure number=\"1\"><attributes><time><beats>3</beats><beat-type>4</beat-type></time></attributes></measure>"
            "<measure number=\"2\"/>"
            "<measure number=\"3\"><attributes><time><beats>6</beats><beat-type>8</beat-type></time></attributes></measure>"
            "</part></score-partwise>",
            encoding="utf-8",
        )
        self.assertEqual(measure_lengths_in_quarters(xml), [3.0, 3.0, 3.0])

    def test_detections_from_a_larger_raster_land_on_the_page_pixels(self):
        # OMR detections are boxes on the 300 dpi raster; the page image probed by hand is the
        # 150 dpi ``page-N.png``.  The raster's origin is offset from the cropped working image
        # in *page* pixels, so it has to be applied after the boxes are scaled, not before.
        import json

        scale = 2
        raster = [
            {"cls": "barLine_single", "conf": 0.9, "xyxy": [x * scale - 3, top * scale, x * scale + 3, (top + 112) * scale]}
            for top in (200, 600)
            for x in (100, 300, 500, 700)
        ]
        dets = self.dir / "score_p01.dets_v7_1760.json"
        dets.write_text(json.dumps(raster), encoding="utf-8")
        layout = page_cells(self.image, dpi=DPI, dets_path=dets, detection_size=(2480, 2000))
        self.assertEqual(layout["count"], 6)
        edges = [cell["bbox_px"][0] for cell in layout["systems"][0]["cells"]]
        self.assertEqual(edges, [100, 300, 500])
        self.assertEqual(layout["systems"][0]["cells"][-1]["bbox_px"][2], 700)
        self.assertEqual(layout["systems"][0]["cells"][0]["bbox_px"][1], 200)


class LocateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.layout = page_cells(
            _draw_page(
                Path(tmp.name) / "page-1.png", systems=[200, 600], barlines=[100, 300, 500, 700]
            ),
            dpi=DPI,
            measure_lengths=[4.0] * 6,
        )

    def _pt(self, px, py):
        return px / PX_PER_PT, py / PX_PER_PT

    def test_point_inside_a_cell_names_system_staff_measure_and_beat(self):
        x, y = self._pt(200, 216)
        row = locate(x, y, self.layout)
        self.assertTrue(row["inside"])
        self.assertEqual((row["system"], row["measure"]), (1, 1))
        self.assertEqual((row["staff"], row["staff_position"]), (1, "on"))
        self.assertAlmostEqual(row["x_fraction"], 0.5, places=2)
        self.assertEqual(row["beat_estimate"], 2.0)
        self.assertEqual(row["cell_bbox_pt"][0], round(100 / PX_PER_PT, 2))

    def test_staff_is_reported_between_and_below_staves(self):
        x, _ = self._pt(200, 216)
        between = locate(x, 260 / PX_PER_PT, self.layout)
        self.assertEqual((between["staff"], between["staff_position"]), (1, "between staff 1 and staff 2"))
        below = locate(x, 330 / PX_PER_PT, self.layout)
        self.assertEqual(below["staff_position"], "below staff 2")
        self.assertEqual(below["measure"], 1)

    def test_a_notehead_between_staves_can_prefer_the_nearer_staff(self):
        x, _ = self._pt(200, 216)
        nearest = locate(x, 260 / PX_PER_PT, self.layout, prefer_nearest_staff=True)
        self.assertEqual(
            (nearest["staff"], nearest["staff_position"]),
            (2, "between staff 1 and staff 2"),
        )
        self.assertFalse(nearest["staff_ambiguous"])

    def test_a_midpoint_between_staves_is_flagged_ambiguous(self):
        x, _ = self._pt(200, 216)
        midpoint = locate(x, 256 / PX_PER_PT, self.layout, prefer_nearest_staff=True)
        self.assertTrue(midpoint["staff_ambiguous"])
        self.assertEqual(midpoint["staff_position"], "between staff 1 and staff 2")

    def test_mark_box_ending_before_a_barline_anchors_to_the_bar_it_starts(self):
        # The box of a rehearsal mark reaches into the previous bar but ends just before the
        # barline of the bar it belongs to.
        x, y = self._pt(296, 190)
        plain = locate(x, y, self.layout)
        self.assertEqual(plain["measure"], 1)
        anchored = locate(x, y, self.layout, placement="above", box_right=299 / PX_PER_PT)
        self.assertEqual((anchored["measure"], anchored["anchor"]), (2, "barline-start"))
        self.assertEqual(anchored["x_fraction"], 0.0)

    def test_point_between_systems_names_both_candidates(self):
        x, y = self._pt(200, 380)
        nearest = locate(x, y, self.layout)
        self.assertIn("alternative", nearest)
        self.assertEqual(sorted(nearest["between_systems"]), [1, 2])
        above = locate(x, y, self.layout, placement="above")
        self.assertEqual((above["system"], above["measure"]), (2, 4))
        below = locate(x, y, self.layout, placement="below")
        self.assertEqual((below["system"], below["measure"]), (1, 1))
        self.assertEqual(above["reason"], "point is above the system")

    def test_image_pixels_and_bad_space(self):
        row = locate(200, 216, self.layout, bbox_space="image-px")
        self.assertEqual(row["measure"], 1)
        with self.assertRaises(ValueError):
            locate(1, 1, self.layout, bbox_space="inches")


class BarNumberAnchoringTest(unittest.TestCase):
    def test_a_missing_barline_is_recovered_from_the_printed_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Both systems are drawn with one barline missing (2 cells each for 4 and 3 bars).
            image = _draw_page(
                Path(tmp) / "page-1.png", systems=[200, 600], barlines=[100, 500, 700]
            )
            layout = page_cells(image, dpi=DPI, first_measure=1, expected=7)
        self.assertEqual(layout["count"], 4)
        first_number = {"text": "1", "x0": 44, "x1": 48, "y0": 80, "y1": 88}
        second_number = {"text": "5", "x0": 44, "x1": 48, "y0": 280, "y1": 288}
        page_number = {"text": "3", "x0": 18, "x1": 22, "y0": 10, "y1": 18}
        anchored = anchor_system_numbers(layout, [first_number, second_number, page_number])
        measures = [cell["measure"] for system in anchored["systems"] for cell in system["cells"]]
        self.assertEqual(measures, [1, 2, 3, 4, 5, 6, 7])
        inferred = [cell for cell in anchored["systems"][0]["cells"] if cell.get("inferred")]
        self.assertGreaterEqual(len(inferred), 2)
        self.assertTrue(anchored["count_ok"])
        self.assertFalse(any("may be shifted" in warning for warning in anchored["warnings"]))

    def test_a_page_number_near_the_first_barline_is_not_a_bar_number(self):
        # The page number sits above the first system, its right edge just short of the barline;
        # read as a bar number it numbered the page's first system "2" instead of 32.
        with tempfile.TemporaryDirectory() as tmp:
            image = _draw_page(
                Path(tmp) / "page-1.png", systems=[200, 600], barlines=[100, 500, 700]
            )
            layout = page_cells(image, dpi=DPI, first_measure=30, expected=7)
        self.assertEqual(layout["systems"][0]["cells"][0]["measure"], 30)
        # right edge just inside the barline's window, as a page number above the margin can be
        page_number = {"text": "2", "x0": 43.0, "x1": 47.0, "y0": 40, "y1": 52}
        anchored = anchor_system_numbers(layout, [page_number])
        self.assertEqual(anchored["systems"][0]["cells"][0]["measure"], 30)

    def test_a_bar_number_right_aligned_on_the_barline_anchors_the_system(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = _draw_page(
                Path(tmp) / "page-1.png", systems=[200, 600], barlines=[100, 500, 700]
            )
            layout = page_cells(image, dpi=DPI, first_measure=30, expected=7)
        first_number = {"text": "30", "x0": 44, "x1": 48, "y0": 80, "y1": 88}
        second_number = {"text": "34", "x0": 44, "x1": 48, "y0": 280, "y1": 288}
        anchored = anchor_system_numbers(layout, [first_number, second_number])
        measures = [cell["measure"] for system in anchored["systems"] for cell in system["cells"]]
        self.assertEqual(measures, [30, 31, 32, 33, 34, 35, 36])
        self.assertTrue(anchored["count_ok"])

    def test_printed_offset_shifts_every_number(self):
        layout = {"systems": [{"system": 1, "bbox_px": [0, 100, 700, 212], "cells": [
            {"measure": 8, "bbox_px": [100, 100, 300, 212], "bbox_pt": [48, 48, 144, 102]}
        ]}], "warnings": [], "dpi": DPI}
        words = [{"text": "9", "x0": 44, "x1": 48, "y0": 80, "y1": 88}]
        # the cells run at 8, the print says 9 (one barline missed); delivered = printed + 1
        anchored = anchor_system_numbers(layout, words, printed_offset=1)
        cell = anchored["systems"][0]["cells"][0]
        self.assertEqual((cell["measure"], cell["printed_measure"]), (10, 9))

    def test_without_numbers_nothing_moves(self):
        layout = {"systems": [{"system": 1, "bbox_px": [0, 100, 700, 212], "cells": [
            {"measure": 1, "bbox_px": [100, 100, 300, 212], "bbox_pt": [48, 48, 144, 102]}
        ]}], "warnings": [], "dpi": DPI}
        self.assertIs(anchor_system_numbers(layout, [{"text": "rit.", "x0": 1, "x1": 2, "y0": 1, "y1": 2}]), layout)


class PageProbeCommandsTest(unittest.TestCase):
    def test_measures_and_place_through_the_cli(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _draw_page(directory / "page-1.png", systems=[200, 600], barlines=[100, 300, 500, 700])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = probe_script.main(
                    ["measures", "--pages-dir", str(directory), "--dpi", str(DPI), "--json"]
                )
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["count"], 6)

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = probe_script.main(
                    [
                        "place", "--pages-dir", str(directory), "--dpi", str(DPI),
                        "--bbox-space", "image-px", "--points", "200,216;650,650",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertIn("m1", out.getvalue())
            self.assertIn("m6", out.getvalue())
            self.assertIn("staff 1 on", out.getvalue())

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                probe_script.main(["measures", "--pages-dir", str(directory), "--dpi", str(DPI)])
            self.assertIn("system 1:", out.getvalue())
            self.assertIn("barlines x:", out.getvalue())

    def test_place_requires_a_point(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _draw_page(directory / "page-1.png", systems=[200], barlines=[100, 300])
            import contextlib
            import io

            with contextlib.redirect_stderr(io.StringIO()):
                code = probe_script.main(["place", "--pages-dir", str(directory), "--dpi", str(DPI)])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
