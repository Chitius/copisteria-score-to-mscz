"""``ottava_audit.propose_ottava_patches``: an uncovered printed bracket becomes a reviewable patch.

The audit used to end at evidence ("this line is not covered by any octave shift"), so every missed
``8va`` cost a human a crop, an x-to-beat conversion and a hand-written patch.  The proposer is pure:
it takes the audit report and decides, per merged row of dashed segments, whether the row is an
octave bracket and where its anchors are.
"""

from __future__ import annotations

import unittest

from scorepipe.ottava_audit import (
    BEAT_GRID,
    propose_ottava_patches,
)


def row(**overrides) -> dict:
    base = {
        "page": 1,
        "side": "above",
        "x0": 100.0,
        "x1": 200.0,
        "y": 300.0,
        "start_measure": 5,
        "start_beat": 0.0,
        "end_measure": 5,
        "end_beat": 4.0,
        "staff": 1,
        "staff_position": "above staff 1",
        "system": 1,
        "text_line": None,
        "glyph": True,
        "covered": False,
        "bbox": [100.0, 290.0, 200.0, 310.0],
    }
    base.update(overrides)
    return base


def report(*rows, system_first=None) -> dict:
    return {
        "source_pdf": "score.pdf",
        "candidates": list(rows),
        "pages": [{"page": 1, "system_first_measure": system_first or {1: 5}}],
    }


class ProposalTest(unittest.TestCase):
    def test_one_whole_system_bracket_becomes_one_patch(self):
        proposal = propose_ottava_patches(report(row()))
        self.assertEqual(len(proposal["patches"]), 1)
        patch = proposal["patches"][0]
        self.assertEqual(patch["op"], "ottava")
        self.assertEqual(patch["subtype"], "8va")
        self.assertEqual(patch["staff"], 1)
        self.assertEqual(patch["start"], {"measure": 5, "beat": 0.0})
        self.assertEqual(patch["end"], {"measure": 5, "beat": 4.0})
        self.assertEqual(patch["page"], 1)
        self.assertEqual(patch["bbox"], [100.0, 290.0, 200.0, 310.0])
        self.assertIn("no octave shift in the score", patch["evidence"])

    def test_a_covered_bracket_is_never_proposed(self):
        proposal = propose_ottava_patches(report(row(covered=True)))
        self.assertEqual(proposal["patches"], [])
        self.assertEqual(proposal["skipped"], [])

    def test_the_segments_of_one_stroke_merge_into_one_patch(self):
        left = row(x0=100.0, x1=200.0, start_beat=0.0, end_beat=1.0, y=300.0)
        right = row(x0=240.0, x1=400.0, start_measure=5, start_beat=1.0, end_measure=6, end_beat=4.0, y=304.0)
        proposal = propose_ottava_patches(report(left, right))
        self.assertEqual(len(proposal["patches"]), 1)
        patch = proposal["patches"][0]
        self.assertEqual(patch["start"], {"measure": 5, "beat": 0.0})
        self.assertEqual(patch["end"], {"measure": 6, "beat": 4.0})
        self.assertEqual(patch["confidence"], 0.85, "a merged stroke is stronger evidence")
        self.assertIn("2 dashed segment(s)", patch["evidence"])

    def test_a_printed_text_line_is_skipped_with_its_word(self):
        proposal = propose_ottava_patches(report(row(side="below", staff=2, text_line="cresc.")))
        self.assertEqual(proposal["patches"], [])
        self.assertEqual(len(proposal["skipped"]), 1)
        self.assertIn("'cresc.'", proposal["skipped"][0]["reason"])

    def test_an_unreadable_layout_is_skipped_not_guessed(self):
        proposal = propose_ottava_patches(report(row(start_measure=None)))
        self.assertEqual(proposal["patches"], [])
        self.assertIn("could not number", proposal["skipped"][0]["reason"])

    def test_a_bracket_running_off_the_page_has_no_end(self):
        proposal = propose_ottava_patches(report(row(end_beat=None)))
        self.assertEqual(proposal["patches"], [])
        self.assertIn("page edge", proposal["skipped"][0]["reason"])

    def test_a_bracket_below_the_staves_is_an_8vb_for_that_staff(self):
        proposal = propose_ottava_patches(report(row(side="below", staff=2)))
        patch = proposal["patches"][0]
        self.assertEqual(patch["subtype"], "8vb")
        self.assertEqual(patch["staff"], 2)

    def test_a_bracket_between_the_staves_belongs_to_the_upper_staff(self):
        proposal = propose_ottava_patches(
            report(row(side="below", staff=1, staff_position="between staff 1 and staff 2"))
        )
        patch = proposal["patches"][0]
        self.assertEqual(patch["subtype"], "8vb")
        self.assertEqual(patch["staff"], 1)

    def test_a_system_head_start_snaps_to_the_barline(self):
        """The clef takes the first beats of a system, so a linear x-to-beat reading overstates it."""
        proposal = propose_ottava_patches(report(row(start_beat=1.4)))
        self.assertEqual(proposal["patches"][0]["start"]["beat"], 0.0)

    def test_a_mid_measure_start_is_kept_on_the_beat_grid(self):
        proposal = propose_ottava_patches(
            report(row(start_measure=6, start_beat=2.4), system_first={1: 5})
        )
        self.assertEqual(proposal["patches"][0]["start"]["beat"], 2.5)

    def test_an_undecodable_numeral_lowers_confidence_and_says_so(self):
        proposal = propose_ottava_patches(report(row(glyph=False)))
        patch = proposal["patches"][0]
        self.assertEqual(patch["confidence"], 0.6)
        self.assertIn("confirm with a crop", patch["evidence"])


class BeatGridTest(unittest.TestCase):
    def test_the_grid_is_a_quarter_of_a_beat(self):
        self.assertEqual(BEAT_GRID, 0.25)


if __name__ == "__main__":
    unittest.main()
