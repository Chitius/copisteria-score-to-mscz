"""Tempo words: a printed "Vivace" must become a MuseScore Tempo, never plain staff text."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.agent_facts import validate_agent_facts
from scorepipe.core.invariants import tempo_words_as_text
from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.mscx_invariants import tempo_words_as_staff_text
from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context, Phase
from scorepipe.core.pipeline import run_phase, run_pipeline
from scorepipe.passes import DISPLAY_PASSES, INJECT_PASSES, STRUCTURAL_PASSES
from scorepipe.passes.tempo_text import TEMPO_WORDS, leading_tempo_word

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"


def _run_inject(doc: Document, facts: dict):
    return run_pipeline(doc, Context(facts=facts), structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])


def _words_directions(doc: Document, text: str):
    return [
        direction
        for direction in doc.root.iter("direction")
        if (direction.findtext("direction-type/words") or "").strip() == text
    ]


class TempoWordTableTest(unittest.TestCase):
    def test_table_is_musescores_palette(self):
        self.assertEqual(TEMPO_WORDS["Vivace"], 172)
        self.assertEqual(TEMPO_WORDS["Prestissimo"], 200)
        self.assertEqual(len(TEMPO_WORDS), 13)

    def test_longest_word_wins_and_case_is_normalised(self):
        self.assertEqual(leading_tempo_word("Andante Misterioso"), "Andante")
        self.assertEqual(leading_tempo_word("prestissimo"), "Prestissimo")
        self.assertEqual(leading_tempo_word("Presto"), "Presto")
        self.assertEqual(leading_tempo_word("Allegretto"), "Allegretto")
        self.assertEqual(leading_tempo_word("Allegedly fast"), None)
        self.assertEqual(leading_tempo_word("dolce"), None)
        self.assertEqual(leading_tempo_word("♩ = 120"), None)


class InjectTempoWordTest(unittest.TestCase):
    def test_tempo_word_is_written_with_the_palette_tempo(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "tempo_word": "Vivace"}]})
        directions = _words_directions(doc, "Vivace")
        self.assertEqual(len(directions), 1)
        self.assertEqual(directions[0].find("sound").get("tempo"), "172")
        # No metronome mark: the page did not print one.
        self.assertEqual(list(doc.root.iter("metronome")), [])

    def test_text_may_add_words_after_the_tempo_word(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "tempo_word": "Andante", "text": "Andante Misterioso"}]})
        directions = _words_directions(doc, "Andante Misterioso")
        self.assertEqual(directions[0].find("sound").get("tempo"), "92")

    def test_printed_number_wins_over_the_palette(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "tempo_word": "Vivace", "tempo": 126}]})
        self.assertEqual(_words_directions(doc, "Vivace")[0].find("sound").get("tempo"), "126")
        self.assertEqual(list(doc.root.iter("metronome")), [])

    def test_existing_plain_word_is_upgraded_in_place(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "text": "Vivace"}]})
        plain = _words_directions(doc, "Vivace")
        self.assertEqual(len(plain), 1)
        self.assertIsNone(plain[0].find("sound"))

        result = _run_inject(doc, {"marks": [{"measure": 1, "text": "Vivace", "tempo_word": "Vivace"}]})
        directions = _words_directions(doc, "Vivace")
        self.assertEqual(len(directions), 1, "the word was written a second time")
        self.assertEqual(directions[0].find("sound").get("tempo"), "172")
        self.assertGreaterEqual(result.changes, 1)

    def test_injection_is_idempotent(self):
        doc = Document.load(FIXTURE)
        facts = {"marks": [{"measure": 1, "tempo_word": "Lento"}]}
        self.assertGreater(_run_inject(doc, facts).changes, 0)
        self.assertEqual(_run_inject(doc, facts).changes, 0)

    def test_offset_stays_before_sound(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "beat": 1, "tempo_word": "Lento"}]})
        direction = _words_directions(doc, "Lento")[0]
        tags = [child.tag for child in direction]
        self.assertLess(tags.index("offset"), tags.index("sound"))


class VerifierTempoWordTest(unittest.TestCase):
    def test_plain_words_with_a_tempo_word_are_reported(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "text": "Vivace"}]})
        codes = [v.code for v in tempo_words_as_text(doc, Context())]
        self.assertEqual(codes, ["tempo-word-as-text"])

    def test_words_with_sound_tempo_or_a_metronome_are_clean(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "tempo_word": "Vivace"}]})
        self.assertEqual(tempo_words_as_text(doc, Context()), [])

        xml = """
        <score-partwise version="4.0"><part-list><score-part id="P1"><part-name>x</part-name></score-part></part-list>
        <part id="P1"><measure number="1">
          <attributes><divisions>1</divisions></attributes>
          <direction placement="above"><direction-type><words>Allegro</words></direction-type>
            <direction-type><metronome><beat-unit>quarter</beat-unit><per-minute>120</per-minute></metronome></direction-type>
            <sound tempo="120"/></direction>
          <note><rest/><duration>4</duration><voice>1</voice><type>whole</type></note>
        </measure></part></score-partwise>
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metronome.musicxml"
            path.write_text(xml, encoding="utf-8")
            doc = Document.load(path)
        self.assertEqual(tempo_words_as_text(doc, Context()), [])

    def test_expression_words_are_not_reported(self):
        doc = Document.load(FIXTURE)
        _run_inject(doc, {"marks": [{"measure": 1, "text": "dolce"}]})
        self.assertEqual(tempo_words_as_text(doc, Context()), [])

    def test_mscx_staff_text_is_reported_until_upgraded(self):
        mscx = """
        <museScore><Score><Staff id="1"><Measure>
          <voice><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>
          <voice><StaffText><text>Vivace</text></StaffText></voice>
        </Measure></Staff></Score></museScore>
        """
        doc = MsxcDocument(ElementTree.fromstring(mscx))
        findings = tempo_words_as_staff_text(doc, Context())
        self.assertEqual([v.code for v in findings], ["mscx-tempo-word-as-text"])
        self.assertIn("Vivace", findings[0].detail)

        ctx = Context(facts={"marks": [{"measure": 1, "tempo_word": "Vivace"}]})
        run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        self.assertEqual(tempo_words_as_staff_text(doc, Context()), [])
        tempo = doc.root.find(".//Tempo")
        self.assertEqual((tempo.findtext("text") or "").strip(), "Vivace")
        self.assertAlmostEqual(float(tempo.findtext("tempo")), 172 / 60, places=5)
        # The page printed no metronome number, so none may appear.
        self.assertIsNone(tempo.find("text/sym"))
        self.assertEqual(list(doc.root.iter("StaffText")), [])
        again = run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        self.assertEqual(again.changes, 0)


class AgentFactsTempoWordTest(unittest.TestCase):
    def test_tempo_word_must_be_a_palette_word_in_palette_spelling(self):
        def mark(**fields):
            return {"measure": 1, "page": 1, "bbox": [0, 0, 10, 10], "evidence": "printed", **fields}

        good = {"marks": [mark(tempo_word="Vivace")]}
        self.assertEqual(validate_agent_facts(good), [])
        bad = {"marks": [mark(tempo_word="vivace")]}
        self.assertTrue(any("palette spelling" in p for p in validate_agent_facts(bad)))
        unknown = {"marks": [mark(tempo_word="Giocoso")]}
        self.assertTrue(any("tempo_word" in p for p in validate_agent_facts(unknown)))


if __name__ == "__main__":
    unittest.main()
