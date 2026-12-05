"""The SVG draws each printed notehead separately; the text layer does not.

``pdftotext`` reports one box per word, so a beamed group can arrive as two boxes carrying five
heads and a chord's members share a single y.  These tests pin the reader that recovers the heads
one by one, and the fact that it only claims a glyph reference it learned from the page itself.
"""

from __future__ import annotations

import unittest

from scorepipe.glyph_inventory import svg_uses
from scorepipe.notehead_audit import notehead_hrefs, printed_noteheads


def _word(text: str, x0: float, y0: float, x1: float | None = None, y1: float | None = None) -> dict:
    return {
        "page": 1,
        "text": text,
        "x0": x0,
        "y0": y0,
        "x1": x1 if x1 is not None else x0 + 8,
        "y1": y1 if y1 is not None else y0 + 30,
    }


def _svg(*uses: tuple[str, float, float]) -> str:
    body = "".join(f'<use xlink:href="#{href}" x="{x}" y="{y}"/>' for href, x, y in uses)
    return f'<?xml version="1.0"?><svg xmlns:xlink="http://www.w3.org/1999/xlink">{body}</svg>'


class SvgUsesTest(unittest.TestCase):
    def test_every_glyph_instance_carries_its_reference_and_baseline(self):
        uses = svg_uses(_svg(("glyph1-1", 10.0, 20.0), ("glyph2-3", 30.5, 41.25)))
        self.assertEqual(
            uses,
            [
                {"href": "glyph1-1", "x": 10.0, "y": 20.0},
                {"href": "glyph2-3", "x": 30.5, "y": 41.25},
            ],
        )


class NoteheadHrefsTest(unittest.TestCase):
    def test_a_reference_is_learned_from_the_words_that_carry_one_head(self):
        words = [_word("œ", 10.0, 20.0), _word("œ", 30.0, 20.0), _word("œ", 50.0, 20.0)]
        uses = svg_uses(
            _svg(
                ("glyph1-1", 10.0, 40.0),
                ("glyph1-1", 30.0, 40.0),
                ("glyph1-1", 50.0, 40.0),
                ("glyph0-3", 70.0, 30.0),
            )
        )
        self.assertEqual(notehead_hrefs(words, uses), {"glyph1-1": "œ"})

    def test_one_look_is_not_enough_to_claim_a_reference(self):
        words = [_word("œ", 10.0, 20.0)]
        uses = svg_uses(_svg(("glyph1-1", 10.0, 40.0)))
        self.assertEqual(notehead_hrefs(words, uses), {})

    def test_a_reference_seen_with_two_codepoints_is_left_unclaimed(self):
        words = [
            _word("œ", 10.0, 20.0),
            _word("œ", 30.0, 20.0),
            _word("˙", 50.0, 20.0),
            _word("˙", 70.0, 20.0),
        ]
        uses = svg_uses(
            _svg(
                ("glyph1-1", 10.0, 40.0),
                ("glyph1-1", 30.0, 40.0),
                ("glyph1-1", 50.0, 40.0),
                ("glyph1-1", 70.0, 40.0),
            )
        )
        self.assertEqual(notehead_hrefs(words, uses), {}, "a 50/50 split is not a notehead claim")


class PrintedNoteheadsTest(unittest.TestCase):
    def test_heads_come_back_one_per_glyph_not_one_per_word(self):
        # One word box covers two heads of a chord; the SVG draws both.
        words = [
            _word("œ", 10.0, 20.0),
            _word("œ", 30.0, 20.0),
            _word("œ", 50.0, 20.0),
            _word("œœ", 70.0, 20.0, 80.0, 40.0),
        ]
        svg = _svg(
            ("glyph1-1", 10.0, 40.0),
            ("glyph1-1", 30.0, 40.0),
            ("glyph1-1", 50.0, 40.0),
            ("glyph1-1", 70.0, 40.0),
            ("glyph1-1", 70.0, 33.0),
            ("glyph0-3", 95.0, 30.0),
        )
        heads = printed_noteheads(words, svg)
        self.assertEqual(len(heads), 5, "every notehead glyph, including both chord members")
        self.assertEqual([head["codepoint"] for head in heads], ["œ"] * 5)
        self.assertEqual(sorted(head["y"] for head in heads if head["x"] == 70.0), [33.0, 40.0])


if __name__ == "__main__":
    unittest.main()
