"""The page-measurement cut-offs are deliberately different, and these tests keep them that way.

A "pin the numbers" test is usually noise; here the numbers *are* the contract.  Each cut-off
answers a different question (a page mask must see a faint staff line, a system-extent measurement
must reach the faded end of a light scan, a probe flag should be the naive mid-grey), so "tidying"
two of them into one value silently changes what that stage detects.  If a value must change, this
test is the place to say which stage's behaviour changed with it.
"""

from __future__ import annotations

import unittest

from scorepipe.core.ink import (
    AUDIT_INK,
    GLYPH_INK,
    LABEL_INK,
    PAGE_INK,
    PROBE_INK,
    ROW_INK,
    SYSTEM_INK,
)


class InkThresholdTest(unittest.TestCase):
    def test_every_cut_off_keeps_its_documented_sensitivity(self):
        self.assertEqual(
            (PAGE_INK, ROW_INK, GLYPH_INK, SYSTEM_INK, LABEL_INK, AUDIT_INK, PROBE_INK),
            (160, 200, 175, 190, 190, 160, 128),
        )

    def test_the_stages_are_not_interchangeable(self):
        """Only the pairs that share a value on purpose may be equal."""
        self.assertEqual(SYSTEM_INK, LABEL_INK)  # same reading, two different questions
        self.assertEqual(PAGE_INK, AUDIT_INK)  # both tolerant, both about "is there anything here"
        self.assertEqual(len({PAGE_INK, ROW_INK, GLYPH_INK, SYSTEM_INK, PROBE_INK}), 5)


if __name__ == "__main__":
    unittest.main()
