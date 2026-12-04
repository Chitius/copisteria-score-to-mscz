"""The draft's parentheses proposals and the staff-position pitch they rest on."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.glyph_inventory import pitch_on_staff
from scorepipe.marks_draft import draft_parentheses


def _doc(measures_xml: str) -> Document:
    return Document(
        ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>P</part-name>'
            f'</score-part></part-list><part id="P1">{measures_xml}</part></score-partwise>'
        )
    )


class PitchOnStaffTest(unittest.TestCase):
    def test_pitch_follows_the_staff_lines_the_clef_and_the_key(self):
        treble, bass = (100.0, 120.0), (200.0, 220.0)
        self.assertEqual(pitch_on_staff(120.0, treble, "G", -3), "Eb4")
        self.assertEqual(pitch_on_staff(110.0, treble, "G", -3), "Bb4")  # middle line in 3 flats
        self.assertEqual(pitch_on_staff(110.0, treble, "G", 0), "B4")
        self.assertEqual(pitch_on_staff(105.0, treble, "G", 2), "D5")
        self.assertEqual(pitch_on_staff(210.0, bass, "F", -3), "D3")
        self.assertEqual(pitch_on_staff(220.0, bass, "F", 0), "G2")
        self.assertIsNone(pitch_on_staff(110.0, (120.0, 100.0), "G", 0))


class DraftParenthesesTest(unittest.TestCase):
    WORDS = [
        {"page": 1, "text": "\ue0f5", "x0": 50.0, "y0": 70.0, "x1": 56.0, "y1": 151.7},
        {"page": 1, "text": "\ue0a4", "x0": 55.0, "y0": 70.0, "x1": 61.0, "y1": 151.7},
        {"page": 1, "text": "\ue0f6", "x0": 61.5, "y0": 70.0, "x1": 67.5, "y1": 151.7},
    ]
    SVG = '<svg><use x="50" y="110"/><use x="55.3" y="110"/></svg>'
    LAYOUT = {"dpi": 150.0, "systems": [{"system": 1, "bbox_pt": [0.0, 95.0, 500.0, 125.0]}]}

    def _draft(self, doc):
        geometry = SimpleNamespace(staves=((100.0, 120.0),))
        placed = {"measure": 1, "system": 1, "staff": 1, "beat_estimate": 1.2}
        with (
            patch("scorepipe.vector_spans.parse_geometry", return_value=geometry),
            patch("scorepipe.page_layout.locate", return_value=placed),
        ):
            return draft_parentheses(self.WORDS, self.LAYOUT, doc, page=1, svg=self.SVG)

    def test_a_parenthesised_notehead_of_one_clear_pitch_becomes_a_patch(self):
        doc = _doc(
            '<measure number="5"><attributes><divisions>4</divisions><key><fifths>-3</fifths></key>'
            '<clef><sign>G</sign><line>2</line></clef></attributes>'
            '<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice>'
            '<type>quarter</type><staff>1</staff></note>'
            '<note><pitch><step>B</step><alter>-1</alter><octave>4</octave></pitch><duration>8</duration>'
            '<voice>1</voice><type>half</type><staff>1</staff></note></measure>'
        )
        (entry,) = self._draft(doc)
        self.assertEqual((entry["kind"], entry["measure"], entry["staff"]), ("parentheses", 1, 1))
        # the parenthesis glyph's baseline (110) is the notehead's centre: the middle line, Bb4
        self.assertEqual(entry["pitch"], "Bb4")
        # the beat comes from the score: the one Bb4 of that bar starts on beat 1
        self.assertEqual(entry["beat_hint"], 1.0)
        self.assertEqual((entry["state"], entry["confidence"], entry["action"]), ("missing", "medium", "add-patch"))
        self.assertEqual(
            {key: entry["suggested"][key] for key in ("op", "mode", "target", "measure", "beat", "staff", "pitch")},
            {"op": "parentheses", "mode": "add", "target": "notehead", "measure": 1, "beat": 1.0, "staff": 1, "pitch": "Bb4"},
        )

    def test_a_pitch_the_bar_does_not_hold_stays_a_candidate_for_the_eye(self):
        doc = _doc(
            '<measure number="5"><attributes><divisions>4</divisions><clef><sign>G</sign><line>2</line></clef></attributes>'
            '<note><rest/><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note></measure>'
        )
        (entry,) = self._draft(doc)
        self.assertEqual(entry["pitch"], "B4")
        self.assertEqual((entry["confidence"], entry["action"]), ("low", "confirm-then-add-patch"))
        self.assertNotIn("suggested", entry)

    def test_a_left_parenthesis_without_its_partner_proposes_nothing(self):
        (entry,) = self._draft(_doc('<measure number="5"><attributes><divisions>4</divisions></attributes></measure>'))
        self.assertEqual(entry["kind"], "parentheses")
        words = [self.WORDS[0], self.WORDS[1]]
        geometry = SimpleNamespace(staves=((100.0, 120.0),))
        with (
            patch("scorepipe.vector_spans.parse_geometry", return_value=geometry),
            patch("scorepipe.page_layout.locate", return_value={"measure": 1, "system": 1}),
        ):
            self.assertEqual(draft_parentheses(words, self.LAYOUT, _doc('<measure number="5"/>'), page=1, svg=self.SVG), [])


if __name__ == "__main__":
    unittest.main()
