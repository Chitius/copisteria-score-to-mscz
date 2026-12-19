from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.pass_base import Context, Phase
from scorepipe.core.pipeline import run_phase
from scorepipe.passes import DISPLAY_PASSES

MSCX = """
<museScore><Score><Staff id="1">
  <Measure>
    <voice>
      <Chord><durationType>quarter</durationType><Note><pitch>60</pitch></Note></Chord>
      <Chord><durationType>quarter</durationType><Note><pitch>62</pitch></Note></Chord>
      <Chord><durationType>quarter</durationType><Note><pitch>64</pitch></Note></Chord>
      <Chord><durationType>quarter</durationType><Note><pitch>65</pitch></Note></Chord>
      <StaffText><text>rit.</text></StaffText>
    </voice>
  </Measure>
  <Measure>
    <voice><Chord><durationType>whole</durationType><Note><pitch>67</pitch></Note></Chord></voice>
  </Measure>
</Staff></Score></museScore>
"""

FACTS = {
    "marks": [
        {
            "measure": 1,
            "beat": 3,
            "text": "rit.",
            "gradual": "ritardando",
        }
    ]
}

REST_ONLY_FINAL_MSCX = """
<museScore><Score><Staff id="1">
  <Measure>
    <voice><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>
  </Measure>
  <Measure>
    <voice>
      <Rest><durationType>whole</durationType></Rest>
      <StaffText><text>rit.</text></StaffText>
    </voice>
  </Measure>
</Staff></Score></museScore>
"""


class UpgradeGradualTest(unittest.TestCase):
    def test_staff_text_becomes_a_paired_spanner(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        run_phase(doc, DISPLAY_PASSES, Context(facts=FACTS), Phase.DISPLAY)
        measures = doc.staves()[0].findall("Measure")
        start = [
            spanner
            for spanner in measures[0].iter("Spanner")
            if spanner.get("type") == "GradualTempoChange"
        ]
        self.assertEqual(len(start), 1)
        change = start[0].find("GradualTempoChange")
        self.assertEqual(change.findtext("beginText"), "rit.")
        self.assertEqual(change.findtext("tempoChangeType"), "ritardando")
        self.assertEqual(change.findtext("continueText"), "(rit.)")
        self.assertIsNotNone(start[0].find("next"))

        end = [
            spanner
            for spanner in measures[1].iter("Spanner")
            if spanner.get("type") == "GradualTempoChange"
        ]
        self.assertEqual(len(end), 1)
        self.assertIsNotNone(end[0].find("prev"))

    def test_second_run_is_idempotent(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        ctx = Context(facts=FACTS)
        run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        again = run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        self.assertEqual(again.changes, 0)

    def test_a_rest_only_final_measure_still_anchors_the_spanner(self):
        doc = MsxcDocument(ElementTree.fromstring(REST_ONLY_FINAL_MSCX))
        facts = {"marks": [{"measure": 2, "beat": 0, "text": "rit.", "gradual": "ritardando"}]}
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        measures = doc.staves()[0].findall("Measure")
        self.assertEqual(
            [text for text in measures[1].iter("text") if (text.text or "").strip() == "rit."],
            [],
            "the printed word must become a GradualTempoChange, not stay staff text",
        )
        spanners = [
            spanner
            for spanner in measures[1].iter("Spanner")
            if spanner.get("type") == "GradualTempoChange"
        ]
        self.assertEqual(len(spanners), 2, "start and end both sit in the final bar")
        self.assertTrue(
            any(
                spanner.findtext("GradualTempoChange/beginText") == "rit."
                for spanner in spanners
            )
        )
        voice = measures[1].find("voice")
        self.assertEqual([child.tag for child in voice], ["Spanner", "Rest", "Spanner"])

    def test_a_span_that_reaches_past_the_score_is_clamped_to_the_final_barline(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        facts = {"marks": [{"measure": 1, "beat": 3, "text": "rit.", "gradual": "ritardando",
                            "length_measures": 2}]}
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        measures = doc.staves()[0].findall("Measure")
        self.assertEqual(measures[0].findall(".//StaffText"), [])
        end_spanners = [
            spanner
            for spanner in measures[1].iter("Spanner")
            if spanner.get("type") == "GradualTempoChange"
        ]
        self.assertEqual(len(end_spanners), 1, "the span ends at the final barline, not past the score")

    def test_every_musescore_tempo_change_type_is_accepted(self):
        from scorepipe.agent_facts import GRADUAL_TYPES, validate_agent_facts

        self.assertEqual(
            GRADUAL_TYPES,
            {
                "ritardando", "rallentando", "accelerando", "stringendo", "allargando",
                "calando", "lentando", "morendo", "precipitando", "smorzando", "sostenuto",
            },
        )
        fact = {
            "measure": 1, "beat": 3, "text": "smorz.", "gradual": "smorzando",
            "page": 1, "bbox": [0, 0, 10, 10], "evidence": "printed",
        }
        self.assertEqual(validate_agent_facts({"marks": [fact]}), [])
        doc = MsxcDocument(ElementTree.fromstring(MSCX.replace("rit.", "smorz.")))
        run_phase(doc, DISPLAY_PASSES, Context(facts={"marks": [fact]}), Phase.DISPLAY)
        change = doc.root.find(".//GradualTempoChange")
        self.assertEqual(change.findtext("tempoChangeType"), "smorzando")
        self.assertEqual(change.findtext("beginText"), "smorz.")
        self.assertEqual(len(list(doc.root.iter("GradualTempoChange"))), 1)


if __name__ == "__main__":
    unittest.main()
