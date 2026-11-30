from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.pass_base import Context, Phase
from scorepipe.core.pipeline import run_phase
from scorepipe.passes import DISPLAY_PASSES

MSCX = """
<museScore><Score><Staff id="1">
  <Measure><voice>
    <Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>
  </voice></Measure>
  <Measure><voice>
    <Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>
  </voice></Measure>
</Staff></Score></museScore>
"""

TIES = [
    {
        "start_measure": 1,
        "start_onset": 0.0,
        "stop_measure": 2,
        "stop_onset": 0.0,
        "staff": "1",
        "pitch": 60,
    }
]


class RestoreMscxTiesTest(unittest.TestCase):
    def test_tie_spanners_are_attached(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        run_phase(doc, DISPLAY_PASSES, Context(options={"ties": TIES}), Phase.DISPLAY)
        notes = list(doc.root.iter("Note"))
        start = notes[0]
        stop = notes[1]
        self.assertIsNotNone(start.find("Spanner/next/location/measures"))
        self.assertEqual(start.findtext("Spanner/next/location/measures"), "1")
        self.assertIsNotNone(stop.find("Spanner/prev/location/measures"))
        self.assertEqual(stop.findtext("Spanner/prev/location/measures"), "-1")

    def test_second_run_is_idempotent(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        ctx = Context(options={"ties": TIES})
        run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        again = run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        self.assertEqual(again.changes, 0)

    def test_tie_between_triplet_notes_uses_exact_tuplet_onsets(self):
        doc = MsxcDocument(
            ElementTree.fromstring(
                """<museScore><Score><Staff id="1"><Measure><voice>
                <Tuplet><baseNote>eighth</baseNote><normalNotes>2</normalNotes><actualNotes>3</actualNotes></Tuplet>
                <Chord><durationType>eighth</durationType><Note><pitch>60</pitch></Note></Chord>
                <Chord><durationType>eighth</durationType><Note><pitch>60</pitch></Note></Chord>
                <Chord><durationType>eighth</durationType><Note><pitch>60</pitch></Note></Chord>
                <endTuplet/>
                </voice></Measure></Staff></Score></museScore>"""
            )
        )
        pairs = [
            {
                "start_measure": 1,
                "start_onset": 1.0 / 3.0,
                "stop_measure": 1,
                "stop_onset": 2.0 / 3.0,
                "staff": "1",
                "pitch": 60,
            }
        ]
        result = run_phase(doc, DISPLAY_PASSES, Context(options={"ties": pairs}), Phase.DISPLAY)
        self.assertEqual(result.changes, 1)
        notes = list(doc.root.iter("Note"))
        self.assertEqual(notes[1].findtext("Spanner/next/location/fractions"), "1/12")
        self.assertEqual(notes[2].findtext("Spanner/prev/location/fractions"), "-1/12")


if __name__ == "__main__":
    unittest.main()
