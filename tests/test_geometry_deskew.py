"""A scan that is a little rotated must still yield its systems and measure cells.

The row-ink test in :func:`scorepipe.proof_sheet.geometry.staff_bands` wants one row to be ink
across 45% of the page.  A staff line tilted by 0.75 degrees leaves each row only
``thickness / tan(a)`` pixels of ink, so on a real 300 dpi A4 scan no row reaches the threshold:
``page_probe.py measures`` reported 0 systems on 7 of its 20 pages, and ``review-sheets`` could
not tint 9 of them.  These fixtures are drawn pages rotated by PIL, so the recovery is measured
against a known layout instead of a real book.
"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from scorepipe.proof_sheet import geometry as geo

SYSTEMS = (120, 330, 540)
BARLINES = (90, 300, 500, 700, 900, 1100)
#: One cell between each neighbouring pair of barlines.
CELLS_PER_SYSTEM = len(BARLINES) - 1


def draw_page(path: Path, *, width: int = 1240, height: int = 1000) -> Path:
    """Three two-staff systems with barlines at known x positions, drawn level."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    left, right = min(BARLINES), max(BARLINES)
    for top in SYSTEMS:
        for staff_top in (top, top + 80):
            for line in range(5):
                y = staff_top + line * 8
                draw.line([(left, y), (right, y)], fill="black", width=1)
        draw.line([(left, top), (left, top + 112)], fill="black", width=2)
        for x in BARLINES:
            draw.line([(x, top), (x, top + 112)], fill="black", width=2)
    image.save(path)
    return path


def rotated(source: Path, destination: Path, degrees: float) -> Path:
    """``source`` turned by ``degrees`` counter-clockwise (PIL's convention), on white paper."""
    from PIL import Image

    with Image.open(source) as opened:
        turned = opened.convert("RGB").rotate(
            degrees, resample=Image.BICUBIC, fillcolor="white"
        )
    turned.save(destination)
    return destination


def draw_sheared_page(path: Path, shear: float, *, width: int = 1240, height: int = 1000) -> Path:
    """The same three systems drawn with every staff line tilted by ``shear`` (a kept scan)."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    left, right = min(BARLINES), max(BARLINES)

    def y_of(base: int, x: int) -> float:
        return base + shear * (x - left)

    for top in SYSTEMS:
        for staff_top in (top, top + 80):
            for line in range(5):
                base = staff_top + line * 8
                draw.line(
                    [(left, y_of(base, left)), (right, y_of(base, right))],
                    fill="black",
                    width=1,
                )
        for x in (left, *BARLINES[1:]):
            draw.line(
                [(x, y_of(top, x)), (x, y_of(top + 112, x))], fill="black", width=2
            )
    image.save(path)
    return path


class TiltedScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.level = draw_page(self.root / "level.png")

    def page(self, degrees: float) -> Path:
        if not degrees:
            return self.level
        return rotated(self.level, self.root / f"tilted-{degrees}.png", degrees)

    def cells_of(self, path: Path, *, deskew: bool) -> tuple[list, list]:
        from PIL import Image

        with Image.open(path) as opened:
            image = opened.convert("RGB")
        cells, systems, _ = geo.detect_rows(image, deskew=deskew)
        return cells, systems

    def test_the_row_test_loses_every_staff_once_the_page_is_tilted(self) -> None:
        """The failure this fix exists for: 0.75 deg of skew is enough to hide all three staves."""
        from PIL import Image

        level = Image.open(self.page(0.75)).convert("RGB")
        ink, _ = geo.ink_mask(level)
        self.assertEqual(geo.staff_bands(ink, ink.shape[1]), [])
        _cells, systems = self.cells_of(self.page(0.75), deskew=False)
        self.assertEqual(systems, [])

    def test_the_systems_and_cells_come_back_at_every_angle(self) -> None:
        expected_cells, expected_systems = self.cells_of(self.page(0), deskew=True)
        self.assertEqual(len(expected_systems), len(SYSTEMS))
        self.assertEqual(len(expected_cells), len(SYSTEMS))
        for row in expected_cells:
            self.assertEqual(len(row), CELLS_PER_SYSTEM)

        for degrees in (0.5, 0.75, 1.0, 1.5, 2.0, -0.5, -1.0, -2.0):
            with self.subTest(degrees=degrees):
                cells, systems = self.cells_of(self.page(degrees), deskew=True)
                self.assertEqual(len(systems), len(SYSTEMS), systems)
                self.assertEqual([len(row) for row in cells], [CELLS_PER_SYSTEM] * len(SYSTEMS))
                # The boxes are sheared back upright, so each one still holds its own drawn cell.
                # A rotation moves the paper in x as well (PIL turns about the centre), so the
                # window is generous in x and tight in width: a cell must keep its size.
                for drawn, found in zip(expected_cells, cells):
                    for want, got in zip(drawn, found):
                        self.assertLessEqual(abs(got[0] - want[0]), 16, (want, got))
                        self.assertLessEqual(abs(got[2] - want[2]), 16, (want, got))
                        self.assertLessEqual(
                            abs((got[2] - got[0]) - (want[2] - want[0])), 10, (want, got)
                        )

    def test_estimate_skew_reads_the_angle_and_its_sign(self) -> None:
        from PIL import Image

        for degrees in (0.5, 1.0, 1.5, 2.0):
            with self.subTest(degrees=degrees):
                with Image.open(self.page(degrees)) as opened:
                    ink, _ = geo.ink_mask(opened.convert("RGB"))
                shear = geo.estimate_skew(ink)
                # PIL turns the page counter-clockwise, so its lines rise to the right: the shear
                # that levels them is negative and its size is tan(angle).
                self.assertLess(shear, 0.0)
                self.assertAlmostEqual(shear, -math.tan(math.radians(degrees)), delta=0.004)

    def test_a_level_page_takes_the_unchanged_path(self) -> None:
        from PIL import Image

        with Image.open(self.level) as opened:
            ink, _ = geo.ink_mask(opened.convert("RGB"))
        self.assertEqual(geo.estimate_skew(ink), 0.0)
        plain = self.cells_of(self.level, deskew=False)
        levelled = self.cells_of(self.level, deskew=True)
        self.assertEqual(plain, levelled)

    def test_the_returned_boxes_stay_inside_the_page(self) -> None:
        """Bounding a sheared box upright grows it, but only by the page's own drift."""
        from PIL import Image

        path = self.page(1.5)
        cells, systems = self.cells_of(path, deskew=True)
        with Image.open(path) as opened:
            width, height = opened.size
        for top, bottom in systems:
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(bottom, height)
        for row in cells:
            for x0, y0, x1, y1 in row:
                self.assertTrue(0 <= x0 < x1 <= width, (x0, x1, width))
                self.assertGreaterEqual(y0, 0, (y0, y1))
                self.assertLessEqual(y1, height, (y0, y1))
                self.assertLessEqual(y1 - y0, 160, (y0, y1))


class UnshearBoxTest(unittest.TestCase):
    def test_without_a_shear_it_is_the_identity(self) -> None:
        self.assertEqual(geo.unshear_box((10, 20, 30, 40), 0.0, 0), (10, 20, 30, 40))

    def test_a_positive_shear_lifts_the_left_edge_and_the_box_grows_downwards(self) -> None:
        x0, y0, x1, y1 = geo.unshear_box((0, 100, 100, 140), 0.1, 20)
        self.assertEqual((x0, x1), (0, 100))
        self.assertAlmostEqual(y0, 100 - 20 + 0.0)
        self.assertAlmostEqual(y1, 140 - 20 + 10.0)

    def test_a_negative_shear_grows_the_box_the_other_way(self) -> None:
        _x0, y0, _x1, y1 = geo.unshear_box((0, 100, 100, 140), -0.1, 20)
        self.assertAlmostEqual(y0, 100 - 20 - 10.0)
        self.assertAlmostEqual(y1, 140 - 20 + 0.0)


class PageCellsOnATiltedScanTest(unittest.TestCase):
    """``page_layout`` must read the same levelled geometry the systems came from."""

    SHEAR = 0.02  # ~1.15 degrees, the same order as the real scan (0.55-0.95)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.level = draw_sheared_page(self.root / "level.png", 0.0)
        self.tilted = draw_sheared_page(self.root / "tilted.png", self.SHEAR)

    def layout(self, path: Path) -> dict:
        from scorepipe.page_layout import page_cells

        return page_cells(path, dpi=150.0)

    def test_the_staff_count_survives_the_tilt(self) -> None:
        tilted = self.layout(self.tilted)
        self.assertEqual(len(tilted["systems"]), len(SYSTEMS))
        self.assertEqual([system["staves"] for system in tilted["systems"]], [2] * len(SYSTEMS))
        self.assertIn("deskew", tilted)
        self.assertGreater(tilted["deskew"]["shear"], 0.0)
        level = self.layout(self.level)
        self.assertNotIn("deskew", level, "a level page must keep the old layout shape")
        self.assertEqual([system["staves"] for system in level["systems"]], [2] * len(SYSTEMS))

    def test_a_mark_above_the_staff_is_not_swallowed_by_the_drift(self) -> None:
        """At the right edge the paper has moved ~22 px; the query point is sheared with it."""
        from scorepipe.page_layout import locate

        layout = self.layout(self.tilted)
        x_px = 1100
        y_px = SYSTEMS[0] + self.SHEAR * (x_px - min(BARLINES)) - 6  # 6 px above staff 1
        found = locate(x_px, y_px, layout, bbox_space="image-px")
        self.assertEqual(found["staff_position"], "above staff 1", found)

        legacy = {key: value for key, value in layout.items() if key != "deskew"}
        for system in legacy["systems"]:
            system.pop("staff_bands_leveled_px", None)
        self.assertNotEqual(
            locate(x_px, y_px, legacy, bbox_space="image-px")["staff_position"],
            "above staff 1",
            "without the level frame the drift hides the gap this test relies on",
        )

    def test_a_note_on_the_first_staff_is_still_reported_on_it(self) -> None:
        from scorepipe.page_layout import locate

        layout = self.layout(self.tilted)
        for x_px in (200, 700, 1100):
            y_px = SYSTEMS[0] + self.SHEAR * (x_px - min(BARLINES)) + 16  # mid staff 1
            found = locate(x_px, y_px, layout, bbox_space="image-px")
            self.assertEqual(found["staff"], 1, (x_px, found))
            self.assertEqual(found["staff_position"], "on", (x_px, found))



class LevelOnlyWhenItHelpsTest(unittest.TestCase):
    """A shear that uncovers no extra staff is not applied: the old geometry is kept."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def ink_of(self, path: Path):
        from PIL import Image

        with Image.open(path) as opened:
            ink, _ = geo.ink_mask(opened.convert("RGB"))
        return ink

    def test_a_shear_that_loses_staves_is_rejected(self) -> None:
        """A wrong estimate must not be able to make a readable page unreadable."""
        from unittest import mock

        ink = self.ink_of(draw_page(self.root / "level.png"))
        with mock.patch.object(geo, "estimate_skew", return_value=0.03):
            levelled, shear, pad = geo.level_mask(ink)
        self.assertEqual((shear, pad), (0.0, 0))
        self.assertTrue((levelled == ink).all())

    def test_a_shear_that_uncover_staves_is_kept(self) -> None:
        ink = self.ink_of(draw_sheared_page(self.root / "tilted.png", 0.02))
        _levelled, shear, pad = geo.level_mask(ink)
        self.assertNotEqual(shear, 0.0)
        self.assertGreater(pad, 0)

    def test_a_level_page_never_gets_a_shear(self) -> None:
        ink = self.ink_of(draw_page(self.root / "level2.png"))
        levelled, shear, pad = geo.level_mask(ink)
        self.assertEqual((shear, pad), (0.0, 0))
        self.assertTrue((levelled == ink).all())


if __name__ == "__main__":
    unittest.main()
