"""``cresc. ----`` text lines: the printed span must survive as a MuseScore TextLine."""

from __future__ import annotations

import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.agent_facts import validate_agent_facts
from scorepipe.core.document import Document
from scorepipe.core.invariants import line_words_without_span
from scorepipe.core.line_words import has_line_word, is_gradual_word
from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.mscx_invariants import line_words_as_staff_text
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_pipeline
from scorepipe.passes import INJECT_PASSES
from scorepipe.passes.mscx_facts import ApplyDashesStyle

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"


def _run(doc: Document, facts: dict):
    # No structural passes, so `changes` counts the inject pass alone.
    return run_pipeline(doc, Context(facts=facts), structural=[], inject=INJECT_PASSES, verifiers=[])


def _notes(report) -> list[str]:
    return [note for entry in report.trace for note in entry.notes]


def _directions(doc: Document, text: str):
    return [
        d
        for d in doc.root.iter("direction")
        if (d.findtext("direction-type/words") or "").strip() == text
    ]


def _dashes(doc: Document):
    return [(d.get("type"), d.get("number")) for d in doc.root.iter("dashes")]


class LineWordTableTest(unittest.TestCase):
    def test_line_and_gradual_words(self):
        for text in ("cresc.", "cresc", "poco a poco cresc", "dim.", "decresc.", "diminuendo"):
            self.assertTrue(has_line_word(text), text)
        for text in ("dolce", "espress.", "crescendo molto e dolce?", "Vivace"):
            # "crescendo molto e dolce?" does contain crescendo: a dashed line is plausible
            self.assertEqual(has_line_word(text), text.startswith("crescendo"))
        for text in ("rit.", "rall.", "accel.", "smorz.", "sost.", "string."):
            self.assertTrue(is_gradual_word(text), text)
        for text in ("cresc.", "dolce", "Vivace", "calm"):
            self.assertFalse(is_gradual_word(text), text)


class InjectDashesTest(unittest.TestCase):
    def test_line_word_gets_a_dashes_start_and_stop(self):
        doc = Document.load(FIXTURE)
        result = _run(doc, {"marks": [{"measure": 1, "text": "cresc.", "dashes": True, "placement": "below"}]})
        self.assertEqual(result.changes, 2)
        direction = _directions(doc, "cresc.")[0]
        self.assertEqual(direction.get("placement"), "below")
        tags = [child.tag for child in direction]
        self.assertEqual(tags, ["direction-type", "direction-type"])
        start = direction.find("direction-type/dashes")
        self.assertEqual((start.get("type"), start.get("number")), ("start", "1"))
        measures = doc.measures()
        self.assertEqual([d.get("type") for d in measures[1].iter("dashes")], ["stop"])
        self.assertEqual(measures[1].find("direction/direction-type/dashes").get("number"), "1")

    def test_length_measures_and_fractions_place_the_stop(self):
        doc = Document.load(FIXTURE)
        _run(doc, {"marks": [{"measure": 1, "text": "dim.", "dashes": True, "length_measures": 1, "length_fractions": "1/4"}]})
        stop = next(d for d in doc.measures()[1].iter("direction") if d.find("direction-type/dashes") is not None)
        # 1/4 of a whole-note bar = one quarter = 4 ticks at divisions 4.
        self.assertEqual(stop.findtext("offset"), "4")
        tags = [child.tag for child in stop]
        self.assertEqual(tags, ["direction-type", "offset"])

    def test_injection_is_idempotent(self):
        doc = Document.load(FIXTURE)
        facts = {"marks": [{"measure": 1, "text": "cresc.", "dashes": True}]}
        self.assertEqual(_run(doc, facts).changes, 2)
        again = _run(doc, facts)
        self.assertEqual(again.changes, 0)
        self.assertEqual(_dashes(doc), [("start", "1"), ("stop", "1")])

    def test_existing_plain_word_is_upgraded_in_place(self):
        doc = Document.load(FIXTURE)
        _run(doc, {"marks": [{"measure": 1, "text": "poco a poco cresc."}]})
        self.assertEqual(_dashes(doc), [])
        result = _run(doc, {"marks": [{"measure": 1, "text": "poco a poco cresc.", "dashes": True}]})
        self.assertEqual(result.changes, 2, _notes(result))
        directions = _directions(doc, "poco a poco cresc.")
        self.assertEqual(len(directions), 1)
        self.assertEqual(directions[0].find("direction-type/dashes").get("type"), "start")

    def test_a_span_past_the_last_bar_is_not_written_as_a_line(self):
        doc = Document.load(FIXTURE)
        result = _run(doc, {"marks": [{"measure": 2, "text": "cresc.", "dashes": True}]})
        self.assertEqual(_dashes(doc), [])
        self.assertEqual(len(_directions(doc, "cresc.")), 1)
        self.assertTrue(any("past the last measure" in note for note in _notes(result)), _notes(result))

    def test_two_lines_get_distinct_numbers(self):
        doc = Document.load(FIXTURE)
        _run(doc, {"marks": [
            {"measure": 1, "text": "cresc.", "dashes": True, "placement": "above"},
            {"measure": 1, "beat": 2, "text": "dim.", "dashes": True, "placement": "below"},
        ]})
        self.assertEqual(sorted(_dashes(doc)), [("start", "1"), ("start", "2"), ("stop", "1"), ("stop", "2")])


class VerifierLineWordTest(unittest.TestCase):
    def test_line_word_checks_are_advisory_not_blocking(self):
        # Plain "cresc." text is a legitimate engraving (lieder ground truth), so these findings
        # go to the report's analysis section, never to the verifier list that fails a run.
        from scorepipe.core.invariants import ADVISORY_VERIFIERS, VERIFIERS
        from scorepipe.core.mscx_invariants import ADVISORY_MSCX_VERIFIERS, MSCX_VERIFIERS

        self.assertIn(line_words_without_span, ADVISORY_VERIFIERS)
        self.assertNotIn(line_words_without_span, VERIFIERS)
        self.assertIn(line_words_as_staff_text, ADVISORY_MSCX_VERIFIERS)
        self.assertNotIn(line_words_as_staff_text, MSCX_VERIFIERS)
    def test_bare_line_word_is_reported_and_a_dashed_one_is_clean(self):
        doc = Document.load(FIXTURE)
        _run(doc, {"marks": [{"measure": 1, "text": "cresc."}]})
        self.assertEqual([v.code for v in line_words_without_span(doc, Context())], ["line-word-without-span"])
        _run(doc, {"marks": [{"measure": 1, "text": "cresc.", "dashes": True}]})
        self.assertEqual(line_words_without_span(doc, Context()), [])

    def test_word_labeling_a_hairpin_is_not_reported(self):
        doc = Document.load(FIXTURE)
        _run(doc, {"marks": [{"measure": 1, "text": "cresc."}]})
        measure = doc.measures()[0]
        direction = ElementTree.SubElement(measure, "direction")
        ElementTree.SubElement(
            ElementTree.SubElement(direction, "direction-type"), "wedge", {"type": "crescendo", "number": "1"}
        )
        self.assertEqual(line_words_without_span(doc, Context()), [])

    def test_mscx_staff_text_without_its_spanner_is_reported(self):
        mscx = """
        <museScore><Score><Staff id="1">
          <Measure>
            <voice>
              <Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>
              <StaffText><text>cresc.</text></StaffText>
              <StaffText><text>rit.</text></StaffText>
              <StaffText><text>dolce</text></StaffText>
            </voice>
          </Measure>
        </Staff></Score></museScore>
        """
        doc = MsxcDocument(ElementTree.fromstring(mscx))
        findings = line_words_as_staff_text(doc, Context())
        self.assertEqual([v.code for v in findings], ["mscx-line-word-without-span", "mscx-gradual-word-as-text"])
        self.assertIn("cresc.", findings[0].detail)
        self.assertIn("rit.", findings[1].detail)

    def test_mscx_text_line_and_gradual_spanners_are_clean(self):
        mscx = """
        <museScore><Score><Staff id="1">
          <Measure>
            <voice>
              <Spanner type="TextLine"><TextLine><beginText>cresc.</beginText></TextLine>
                <next><location><measures>1</measures></location></next></Spanner>
              <Spanner type="GradualTempoChange"><GradualTempoChange><beginText>rit.</beginText></GradualTempoChange>
                <next><location><measures>1</measures></location></next></Spanner>
              <Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>
            </voice>
          </Measure>
        </Staff></Score></museScore>
        """
        self.assertEqual(line_words_as_staff_text(MsxcDocument(ElementTree.fromstring(mscx)), Context()), [])


class DashesDisplayStyleTest(unittest.TestCase):
    MSCX = """
    <museScore><Score><Staff id="1">
      <Measure>
        <voice>
          <Spanner type="TextLine"><TextLine><placement>below</placement><beginText>cresc.</beginText></TextLine>
            <next><location><measures>1</measures></location></next></Spanner>
          <Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>
        </voice>
      </Measure>
      <Measure>
        <voice><Spanner type="TextLine"><prev><location><measures>-1</measures></location></prev></Spanner>
          <Chord><durationType>whole</durationType><Note><pitch>62</pitch></Note></Chord></voice>
      </Measure>
    </Staff></Score></museScore>
    """
    FACTS = {"marks": [{"measure": 1, "text": "cresc.", "dashes": True}]}

    def test_dashed_fact_writes_the_dashed_line_style(self):
        # MuseScore drops <lineStyle> when it exports the imported <dashes> TextLine (4.6).
        doc = MsxcDocument(ElementTree.fromstring(self.MSCX))
        result = ApplyDashesStyle().run(doc, Context(facts=self.FACTS))
        self.assertEqual(result.changed, 1)
        line = doc.root.find(".//TextLine")
        self.assertEqual(line.findtext("lineStyle"), "dashed")
        self.assertEqual((line.findtext("beginText") or "").strip(), "cresc.")
        again = ApplyDashesStyle().run(doc, Context(facts=self.FACTS))
        self.assertEqual(again.changed, 0)

    def test_without_a_dashes_fact_the_line_is_left_alone(self):
        doc = MsxcDocument(ElementTree.fromstring(self.MSCX))
        self.assertEqual(ApplyDashesStyle().run(doc, Context()).changed, 0)
        self.assertIsNone(doc.root.find(".//TextLine/lineStyle"))


class AgentFactsDashesTest(unittest.TestCase):
    def test_dashes_needs_a_boolean_and_a_line_word(self):
        def mark(**fields):
            return {"measure": 1, "page": 1, "bbox": [0, 0, 10, 10], "evidence": "printed", **fields}

        self.assertEqual(validate_agent_facts({"marks": [mark(text="cresc.", dashes=True)]}), [])
        self.assertTrue(any("dashes must be" in p for p in validate_agent_facts({"marks": [mark(text="cresc.", dashes="yes")]})))
        self.assertTrue(any("cresc./dim." in p for p in validate_agent_facts({"marks": [mark(text="dolce", dashes=True)]})))


if __name__ == "__main__":
    unittest.main()
