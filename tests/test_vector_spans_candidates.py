"""A dashed bracket whose printed word does not decode still has to reach the reviewer.

Sibelius and Finale set ``8va`` in a font without a ``ToUnicode`` map, so ``pdftotext`` returns
nothing on it and :func:`probe_pdf` used to drop the whole bracket with a "no anchor" note.  The
SVG places the numeral's glyph a few points left of the dashes, which is enough to report the
bracket as a candidate: side of the staff, extent, and the glyph that names it.
"""

from __future__ import annotations

import unittest

from scorepipe.vector_spans import GLYPH_GAP, Geometry, Line, ottava_candidates

STAFF = (100.0, 140.0)


def geometry(uses: tuple[tuple[float, float], ...]) -> Geometry:
    return Geometry(dashed=(), strokes=(), uses=uses, staves=(STAFF,))


class OttavaCandidateTest(unittest.TestCase):
    def test_the_glyph_left_of_the_dashes_names_the_bracket(self):
        line = Line(x0=200.0, x1=260.0, y=90.0)
        candidates = ottava_candidates(geometry(((194.0, 90.0),)), [line])

        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["kind"], "ottava-candidate")
        self.assertEqual(candidate["line"], [200.0, 260.0, 90.0])
        self.assertEqual(candidate["length"], 60.0)
        self.assertEqual(candidate["side"], "above")
        self.assertEqual(candidate["glyph"]["x"], 194.0)
        self.assertEqual(candidate["glyph"]["gap"], 6.0)
        self.assertEqual(candidate["bbox"][0], 192.0, "the box covers the numeral, not only the line")

    def test_a_bracket_below_the_staff_says_so(self):
        line = Line(x0=200.0, x1=260.0, y=170.0)
        candidates = ottava_candidates(geometry(((194.0, 170.0),)), [line])
        self.assertEqual(candidates[0]["side"], "below")

    def test_a_glyph_out_of_reach_is_not_claimed(self):
        far_above = Line(x0=200.0, x1=260.0, y=40.0)
        far_left = Line(x0=400.0, x1=460.0, y=90.0)
        candidates = ottava_candidates(
            geometry(((194.0, 90.0),)), [far_above, far_left]
        )
        self.assertEqual([row["glyph"] for row in candidates], [None, None])

    def test_the_nearest_glyph_wins(self):
        line = Line(x0=200.0, x1=260.0, y=90.0)
        near = 200.0 - 6.0
        candidates = ottava_candidates(
            geometry(((near, 90.0), (near - GLYPH_GAP + 1.0, 90.0))), [line]
        )
        self.assertEqual(candidates[0]["glyph"]["x"], near)

    def test_candidates_are_ordered_top_to_bottom(self):
        lines = [Line(x0=100.0, x1=150.0, y=200.0), Line(x0=200.0, x1=250.0, y=90.0)]
        candidates = ottava_candidates(geometry(()), lines)
        self.assertEqual([row["line"][2] for row in candidates], [90.0, 200.0])


if __name__ == "__main__":
    unittest.main()
