"""A printed word is located by its glyph baseline, never by the text-layer font box.

The font box is the one coordinate the docs warn about: its y is the font's ascent/descent, 30-40
pt off on a MuseScore 4 export, so a word placed by it lands on the wrong system or in the gap
between two.  These tests pin that the box plays no part in the answer.
"""

from __future__ import annotations

import unittest

from scorepipe.page_layout import place_word

DPI = 150.0
FACTOR = DPI / 72.0


def _layout() -> dict:
    """Two systems, two bars each, at 150 dpi (PDF-point boxes are the pixel boxes / factor)."""

    def cell(measure: int, x0: float, x1: float, top: float, bottom: float) -> dict:
        return {
            "measure": measure,
            "printed_measure": measure,
            "bbox_px": [x0, top, x1, bottom],
            "bbox_pt": [x0 / FACTOR, top / FACTOR, x1 / FACTOR, bottom / FACTOR],
            "metre_quarters": 4,
        }

    systems = [
        {
            "system": 1,
            "bbox_px": [100, 300, 1100, 500],
            "bbox_pt": [100 / FACTOR, 300 / FACTOR, 1100 / FACTOR, 500 / FACTOR],
            "staff_bands_px": [[320, 400]],
            "cells": [cell(1, 100, 600, 300, 500), cell(2, 600, 1100, 300, 500)],
        },
        {
            "system": 2,
            "bbox_px": [100, 700, 1100, 900],
            "bbox_pt": [100 / FACTOR, 700 / FACTOR, 1100 / FACTOR, 900 / FACTOR],
            "staff_bands_px": [[720, 800]],
            "cells": [cell(3, 100, 600, 700, 900), cell(4, 600, 1100, 700, 900)],
        },
    ]
    return {
        "dpi": DPI,
        "width_px": 1240,
        "height_px": 1754,
        "expected": 4,
        "count_ok": True,
        "count": 4,
        "systems": systems,
    }


class PlaceWordTest(unittest.TestCase):
    def _word(self, **overrides) -> dict:
        word = {
            "page": 1,
            "text": "cresc.",
            "x0": 100.0 / FACTOR,
            "y0": 290.0 / FACTOR,
            "x1": 200.0 / FACTOR,
            "y1": 310.0 / FACTOR,
            "baselines": [350.0 / FACTOR],
        }
        word.update(overrides)
        return word

    def test_the_baseline_y_is_the_answer(self):
        placed = place_word(self._word(), _layout())
        self.assertTrue(placed["placed"])
        self.assertEqual(placed["system"], 1)
        self.assertEqual(placed["measure"], 1)
        self.assertEqual(placed["staff"], 1)

    def test_the_word_lands_in_the_cell_its_x_falls_in(self):
        placed = place_word(self._word(x0=700.0 / FACTOR, x1=800.0 / FACTOR), _layout())
        self.assertEqual(placed["measure"], 2)

    def test_the_font_box_y_is_not_used(self):
        """Moving the box to the second system changes nothing; moving the baseline does."""
        layout = _layout()
        boxed_low = self._word(y0=880.0 / FACTOR, y1=900.0 / FACTOR)
        self.assertEqual(place_word(boxed_low, layout)["system"], 1)

        baseline_low = self._word(baselines=[780.0 / FACTOR])
        self.assertEqual(place_word(baseline_low, layout)["system"], 2)
        self.assertEqual(place_word(baseline_low, layout)["measure"], 3)

    def test_a_word_without_a_baseline_is_not_placed(self):
        placed = place_word(self._word(baselines=[]), _layout())
        self.assertFalse(placed["placed"])
        self.assertIn("baseline", placed["reason"])
        self.assertNotIn("measure", placed)

    def test_a_word_outside_every_system_still_says_where_it_pointed(self):
        placed = place_word(self._word(baselines=[1500.0 / FACTOR]), _layout())
        self.assertTrue(placed["placed"])
        self.assertFalse(placed["inside"])


if __name__ == "__main__":
    unittest.main()
