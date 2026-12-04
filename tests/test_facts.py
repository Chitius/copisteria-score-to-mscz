from __future__ import annotations

import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.directions import direction_onsets
from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_pipeline
from scorepipe.facts import validate_fact_targets
from scorepipe.passes import INJECT_PASSES, STRUCTURAL_PASSES
from scorepipe.passes.tempo_text import normalize_tempo_text

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"

FACTS = {
    "marks": [
        {"measure": 1, "beat": 0, "placement": "above", "text": "Tempo rubato"},
        {"measure": 2, "beat": 0, "placement": "above", "rehearsal": "A", "text": "Allegro",
         "tempo": 110, "beat_unit": "quarter"},
    ]
}


class ApplyFactsTest(unittest.TestCase):
    def test_directions_are_inserted_once(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts=FACTS)
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        words = [words.text for words in doc.root.iter("words")]
        self.assertIn("Tempo rubato", words)
        self.assertIn("Allegro", words)
        self.assertEqual([r.text for r in doc.root.iter("rehearsal")], ["A"])
        self.assertEqual([m.findtext("per-minute") for m in doc.root.iter("metronome")], ["110"])

    def test_injection_is_idempotent(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts=FACTS)
        first = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertGreater(first.changes, 0)
        second = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual(second.changes, 0)

    def test_same_words_at_different_beats_are_both_inserted(self):
        doc = Document.load(FIXTURE)
        ctx = Context(
            facts={
                "marks": [
                    {"measure": 1, "beat": 0, "text": "rit."},
                    {"measure": 1, "beat": 2, "text": "rit."},
                ]
            }
        )
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        measure = doc.measures()[0]
        onsets = direction_onsets(measure)
        directions = [
            direction
            for direction in measure.findall("direction")
            if direction.findtext("direction-type/words") == "rit."
        ]
        self.assertEqual(sorted(onsets[id(direction)] for direction in directions), [0, 8])
        again = run_pipeline(
            doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[]
        )
        self.assertEqual(again.changes, 0)

    def test_equivalent_words_at_the_same_beat_are_idempotent(self):
        doc = Document.load(FIXTURE)
        mark = {"measure": 1, "beat": 1, "text": "rit."}
        ctx = Context(facts={"marks": [mark, dict(mark)]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual(len(list(doc.root.iter("words"))), 1)
        again = run_pipeline(
            doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[]
        )
        self.assertEqual(again.changes, 0)
        self.assertEqual(len(list(doc.root.iter("words"))), 1)

    def test_rehearsal_without_words_is_idempotent(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts={"marks": [{"measure": 1, "rehearsal": "C"}]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        again = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual(again.changes, 0)
        self.assertEqual(len(list(doc.root.iter("rehearsal"))), 1)

    def test_offset_comes_after_direction_type(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts={"marks": [{"measure": 1, "beat": 2, "text": "rit."}]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        direction = next(d for d in doc.measures()[0].findall("direction") if d.findtext("direction-type/words") == "rit.")
        tags = [child.tag for child in direction]
        self.assertLess(tags.index("direction-type"), tags.index("offset"))

    def test_fact_style_reaches_the_words_element(self):
        doc = Document.load(FIXTURE)
        ctx = Context(
            facts={
                "marks": [
                    {
                        "measure": 1,
                        "text": "In the sense;",
                        "italic": True,
                        "font_size": 8,
                        "justify": "center",
                    }
                ]
            }
        )
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        words = next(w for w in doc.root.iter("words") if w.text == "In the sense;")
        self.assertEqual(words.get("font-size"), "8")
        self.assertEqual(words.get("font-style"), "italic")
        self.assertEqual(words.get("justify"), "center")

    def test_tempo_notation_text_does_not_add_a_second_metronome(self):
        doc = Document.load(FIXTURE)
        ctx = Context(
            facts={
                "marks": [
                    {
                        "measure": 1,
                        "text": "q = 72",
                        "tempo": 72,
                        "beat_unit": "quarter",
                    }
                ]
            }
        )
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        quarter = "\ue1d5"  # SMuFL noteQuarterUp: MuseScore prints U+2669 as a letter J (4.6.5)
        words = next(w for w in doc.root.iter("words") if w.text == f"{quarter} = 72")
        self.assertEqual(words.text, f"{quarter} = 72")
        self.assertNotIn("\u2669", words.text)
        direction = next(d for d in doc.measures()[0].findall("direction") if d.find(".//words") is not None)
        self.assertIsNotNone(direction.find("sound"))
        self.assertEqual(direction.find("sound").get("tempo"), "72")
        self.assertEqual(list(doc.root.iter("metronome")), [])

    def test_tempo_shorthand_is_expanded_to_the_printed_glyph(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts={"marks": [{"measure": 1, "text": "q. = 72", "tempo": 72}]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual([w.text for w in doc.root.iter("words")], ["\ue1d5. = 72"])

    def test_unicode_beat_symbols_are_rewritten_for_the_music_font(self):
        # A facts file may spell the unit the way the print does; that character is the one
        # MuseScore 4.6.5 prints as "J", so it is written with the music font's codepoint instead.
        doc = Document.load(FIXTURE)
        ctx = Context(facts={"marks": [
            {"measure": 1, "text": "\u2669 = 72", "tempo": 72},
            {"measure": 2, "text": "\u266a. = 96", "tempo": 96},
        ]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual(
            [w.text for w in doc.root.iter("words")],
            ["\ue1d5 = 72", "\ue1d7. = 96"],
        )
        self.assertEqual(normalize_tempo_text("\U0001d15d = 48"), "\ue1d9 = 48")
        self.assertEqual(normalize_tempo_text("\U0001d15c = 48"), "\ue1db = 48")

    def test_text_that_already_carries_the_music_font_glyph_is_untouched(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts={"marks": [{"measure": 1, "text": "\ue1d5 = 72", "tempo": 72}]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual([w.text for w in doc.root.iter("words")], ["\ue1d5 = 72"])

    def test_a_tempo_word_beside_the_number_keeps_its_text(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts={"marks": [{"measure": 1, "text": "Allegro q = 72", "tempo": 72}]})
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual([w.text for w in doc.root.iter("words")], ["Allegro \ue1d5 = 72"])


class FactTargetValidationTest(unittest.TestCase):
    def setUp(self):
        self.doc = Document(
            ElementTree.fromstring(
                '<score-partwise version="4.0"><part-list>'
                '<score-part id="P1"><part-name>One</part-name></score-part>'
                '<score-part id="P2"><part-name>Two</part-name></score-part>'
                '</part-list>'
                '<part id="P1"><measure number="1"/><measure number="2"/></part>'
                '<part id="P2"><measure number="1"/></part>'
                '</score-partwise>'
            )
        )

    def test_unknown_mark_and_part_ids_are_reported(self):
        facts = {
            "marks": [{"part": "P9", "measure": 1, "text": "rit."}],
            "parts": [{"part": "P8", "name": "Unknown"}],
        }
        self.assertEqual(
            validate_fact_targets(facts, self.doc),
            ["marks[0]: unknown part 'P9'", "parts[0]: unknown part 'P8'"],
        )

    def test_mark_measure_bounds_use_the_resolved_part(self):
        facts = {
            "marks": [
                {"part": "P1", "measure": 2, "text": "valid"},
                {"part": "P1", "measure": 3, "text": "too late"},
                {"part": "P2", "measure": 2, "text": "too late"},
            ]
        }
        self.assertEqual(
            validate_fact_targets(facts, self.doc),
            [
                "marks[1]: measure 3 exceeds 2 for part 'P1'",
                "marks[2]: measure 2 exceeds 1 for part 'P2'",
            ],
        )

    def test_missing_or_empty_part_uses_the_default_part_without_mutation(self):
        facts = {
            "marks": [
                {"measure": 2, "text": "rit."},
                {"part": "", "measure": 1, "text": "dolce"},
            ],
            "parts": [{"name": "Piano"}, {"part": "", "abbreviation": "Pno."}],
        }
        before = self.doc.state_hash()
        self.assertEqual(validate_fact_targets(facts, self.doc), [])
        self.assertEqual(self.doc.state_hash(), before)

    def test_mark_staff_injects_direction_with_staff_in_order_and_separates_staves(self):
        from scorepipe.core.pass_base import Context, Phase
        from scorepipe.core.pipeline import run_phase
        from scorepipe.passes import INJECT_PASSES

        facts = {
            "marks": [
                {"measure": 1, "beat": 0, "staff": 2, "placement": "below", "text": "L.R."},
                {"measure": 1, "beat": 0, "staff": 1, "placement": "below", "text": "L.R."},
            ]
        }
        res1 = run_phase(self.doc, INJECT_PASSES, Context(facts=facts), Phase.INJECT)
        self.assertEqual(res1.changes, 2)
        res2 = run_phase(self.doc, INJECT_PASSES, Context(facts=facts), Phase.INJECT)
        self.assertEqual(res2.changes, 0)
        dirs = [
            d
            for d in self.doc.part_measures(self.doc.part_by_id("P1"))[0].findall("direction")
            if d.findtext("direction-type/words") == "L.R."
        ]
        self.assertEqual(sorted(d.findtext("staff") for d in dirs), ["1", "2"])


if __name__ == "__main__":
    unittest.main()
