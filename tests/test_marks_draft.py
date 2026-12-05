"""The marks draft: text-layer words classified, placed in a bar and reconciled with the score.

Fixtures are word lists and a hand-built layout, so the tests describe the rules and not a
particular score.
"""

from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.marks_draft import (
    _split_letter_prefix,
    _suggestion,
    classify,
    credit_type,
    draft_credits,
    draft_page,
    join_phrases,
    omr_index,
    summarize,
)


def _word(text, x0, y0, x1=None, y1=None):
    return {"text": text, "x0": x0, "y0": y0, "x1": x1 if x1 is not None else x0 + 8, "y1": y1 if y1 is not None else y0 + 10}


def _layout():
    """One system, two staves, two bars 10 and 11 (PDF points at 150 dpi)."""
    def cell(measure, x0, x1):
        return {"measure": measure, "printed_measure": measure - 1, "bbox_px": [x0 * 2, 100, x1 * 2, 250],
                "bbox_pt": [x0, 50, x1, 125], "metre_quarters": 4.0}
    return {
        "dpi": 150.0, "width_px": 1400, "first_measure": 10, "expected": 2,
        "systems": [{
            "system": 1, "bbox_px": [0, 100, 1400, 250], "bbox_pt": [0, 50, 700, 125],
            "staff_bands_px": [[100, 140], [210, 250]],
            "cells": [cell(10, 40, 300), cell(11, 300, 560)],
        }],
    }


class JoinPhrasesTest(unittest.TestCase):
    def test_tokens_of_one_line_are_joined_and_glyphs_dropped(self):
        words = [
            _word("poco", 100, 60, 121), _word("rit.", 124, 60, 137),
            _word("w", 300, 60),          # a notehead glyph
            _word("Moderato", 350, 80, 396), _word("q", 400, 80), _word("=", 410, 80, 414), _word("120", 416, 80, 430),
        ]
        phrases = join_phrases(words)
        self.assertEqual([phrase["text"] for phrase in phrases], ["poco rit.", "Moderato q = 120"])

    def test_words_on_different_lines_stay_apart(self):
        phrases = join_phrases([_word("mf", 100, 60), _word("ff", 104, 90)])
        self.assertEqual([phrase["text"] for phrase in phrases], ["mf", "ff"])

    def test_a_tempo_is_joined_but_a_lone_a_is_a_glyph(self):
        joined = join_phrases([_word("a", 100, 60, 105), _word("tempo", 108, 60, 130)])
        self.assertEqual([phrase["text"] for phrase in joined], ["a tempo"])
        self.assertEqual(join_phrases([_word("a", 100, 60)]), [])

    def test_a_metronome_mark_survives_a_glyph_between_equals_and_the_number(self):
        # Geometry taken from a real Sibelius export (page 1 of a piano score): the text layer
        # interleaves the note glyphs and the four words do not share one baseline.
        words = [
            _word("Moderato", 117.0, 97.9, 175.7, 112.5),
            _word("œ", 170.4, 107.0, 178.7, 146.5),      # a notehead glyph
            _word("q", 179.4, 98.6, 183.8, 113.4),
            _word("=", 186.9, 99.7, 193.2, 112.0),
            _word("˙˙", 192.7, 109.5, 201.3, 153.9),     # a note glyph between '=' and '120'
            _word("120", 196.3, 99.7, 214.7, 112.0),
        ]
        phrases = join_phrases(words)
        self.assertEqual([phrase["text"] for phrase in phrases], ["Moderato q = 120"])
        # ...and the phrase is classified as the printed metronome mark, not as a bare tempo word.
        classified = classify(phrases[0]["text"])
        self.assertEqual(classified["kind"], "metronome")
        self.assertEqual(classified["fact"]["tempo"], 120)

    def test_a_lone_metronome_letter_without_a_number_is_still_a_glyph(self):
        self.assertEqual(join_phrases([_word("q", 100, 60)]), [])


class LetterPrefixTest(unittest.TestCase):
    def test_a_boxed_letter_takes_the_tempo_words_after_it(self):
        phrase = {"text": "F a tempo", "x0": 340.0, "y0": 510.0, "x1": 395.0, "y1": 523.0}
        split = _split_letter_prefix(phrase)
        self.assertEqual([item["text"] for item in split], ["F", "a tempo"])
        self.assertEqual(classify(split[0]["text"])["kind"], "rehearsal")
        self.assertEqual(classify(split[1]["text"])["kind"], "tempo-reset")

    def test_a_capital_a_tempo_stays_one_tempo_reset(self):
        phrase = {"text": "A tempo", "x0": 1, "y0": 2, "x1": 3, "y1": 4}
        self.assertEqual([item["text"] for item in _split_letter_prefix(phrase)], ["A tempo"])

    def test_a_phrase_whose_remainder_is_not_a_mark_is_untouched(self):
        phrase = {"text": "P cose", "x0": 1, "y0": 2, "x1": 3, "y1": 4}
        self.assertEqual(len(_split_letter_prefix(phrase)), 1)


class ClassifyTest(unittest.TestCase):
    def test_every_mark_kind(self):
        self.assertEqual(classify("ff")["kind"], "dynamic")
        self.assertEqual(classify("Moderato q = 120"), {"kind": "metronome", "fact": {"text": "Moderato q = 120", "tempo": 120, "beat_unit": "quarter", "tempo_word": "Moderato"}})
        self.assertEqual(classify("Andante misterioso")["kind"], "tempo-word")
        self.assertEqual(classify("poco rit."), {"kind": "gradual", "fact": {"text": "poco rit.", "gradual": "ritardando"}})
        self.assertEqual(classify("rall.")["fact"]["gradual"], "rallentando")
        self.assertEqual(classify("A")["fact"], {"rehearsal": "A"})
        self.assertEqual(classify("INTRO")["fact"], {"rehearsal": "INTRO"})
        self.assertEqual(classify("cresc.")["fact"], {"text": "cresc.", "dashes": True})
        self.assertEqual(classify("a tempo")["kind"], "tempo-reset")

    def test_plain_words_are_not_marks(self):
        for text in ("Piano", "espressivo", "marcato", "Strings", "1.", ""):
            self.assertIsNone(classify(text), text)
        # A capital F is a note name, not a dynamic; the lower-case mark is.
        self.assertEqual(classify("f")["kind"], "dynamic")


class ExpressionWordTest(unittest.TestCase):
    """Performance words that are neither dynamics nor spanners, and so used to vanish."""

    def test_hand_and_expression_words_are_proposed_as_text(self):
        for text in ("r.h.", "R.H.", "l.h.", "sempre", "leggiero", "sub.", "più", "piu"):
            with self.subTest(text=text):
                classified = classify(text)
                self.assertEqual(classified["kind"], "expression")
                self.assertEqual(classified["fact"]["text"], text)
                self.assertNotIn("literal_text", classified["fact"])

    def test_loco_is_proposed_as_deliberate_literal_text(self):
        # The facts validator refuses "loco" as bare text, because it also names an ottava term.
        classified = classify("loco")
        self.assertEqual(classified["kind"], "expression")
        self.assertTrue(classified["fact"]["literal_text"])

    def test_ordinary_words_are_still_not_marks(self):
        for text in ("dolce", "cantabile", "Strings", "Verse 1"):
            self.assertIsNone(classify(text), text)


class SuggestionAnchorTest(unittest.TestCase):
    """Where a proposal anchors: a bar label belongs to the barline, a played word to its estimate."""

    def _entry(self, **overrides):
        entry = {
            "measure": 10,
            "beat_hint": 0.82,
            "placement": "above",
            "page": 1,
            "bbox": [60.0, 40.0, 70.0, 56.0],
            "system": 1,
            "staff": 1,
            "staff_position": "above staff 1",
            "text": "A",
        }
        entry.update(overrides)
        return entry

    def test_a_rehearsal_letter_is_anchored_to_the_barline(self):
        fact = _suggestion({"kind": "rehearsal", "fact": {"rehearsal": "A"}}, self._entry())
        self.assertEqual(fact["beat"], 0.0)

    def test_a_metronome_mark_keeps_the_beat_it_is_printed_at(self):
        fact = _suggestion(
            {"kind": "metronome", "fact": {"text": "q = 120", "tempo": 120}},
            self._entry(text="q = 120"),
        )
        self.assertAlmostEqual(fact["beat"], 0.82)

    def test_an_expression_word_keeps_its_estimated_beat(self):
        fact = _suggestion(
            {"kind": "expression", "fact": {"text": "r.h."}}, self._entry(text="r.h.", beat_hint=3.1)
        )
        self.assertAlmostEqual(fact["beat"], 3.1)


class MetronomeRecognitionTest(unittest.TestCase):
    """A printed metronome mark stays one proposal however the text layer mangles its glyph.

    MuseScore exports the note glyph as a music-font character; poppler maps it onto ``q»`` (or
    drops it) and prints the number as a separate word.  The old ``q = 68``-only rule missed every
    one of them.
    """

    def test_mangled_beat_units_become_ascii_shorthand(self):
        cases = {
            "q\u00bb 68": "q = 68",      # the real MuseScore export: 'q' + glyph box read as '»'
            "q\ufffd 68": "q = 68",      # the glyph mapped onto a replacement character
            "q? 68": "q = 68",
            "q = 68": "q = 68",
            "\u2669 = 129": "q = 129",
            "\u2669 129": "q = 129",     # '=' dropped by the layer
            "= 68": "q = 68",            # the glyph itself is missing from the layer
        }
        for printed, shorthand in cases.items():
            with self.subTest(printed=printed):
                classified = classify(printed)
                self.assertIsNotNone(classified)
                self.assertEqual(classified["kind"], "metronome")
                self.assertEqual(classified["fact"]["text"], shorthand)
                self.assertEqual(classified["fact"]["tempo"], int(shorthand.split()[-1]))
                self.assertEqual(classified["fact"]["beat_unit"], "quarter")

    def test_a_non_quarter_beat_unit_is_kept_when_the_equals_is_explicit(self):
        self.assertEqual(classify("e = 120")["fact"]["beat_unit"], "eighth")
        self.assertEqual(classify("h. = 60")["fact"]["beat_unit"], "half")
        self.assertEqual(classify("h. = 60")["fact"]["text"], "h. = 60")

    def test_a_lone_letter_and_number_is_not_a_metronome(self):
        for text in ("quiet 68", "A 68", "mf 68", "12"):
            self.assertIsNone(classify(text), text)

    def test_one_glyph_plus_digits_is_one_token_with_the_whole_box(self):
        words = [
            _word("q\u00bb", 69.066, 173.01758, 80.16786, 199.12226),
            _word("68", 80.172, 176.8208, 91.43897, 193.388),
        ]
        phrases = join_phrases(words)
        self.assertEqual([phrase["text"] for phrase in phrases], ["q = 68"])
        self.assertEqual(phrases[0]["x0"], 69.066)
        self.assertEqual(phrases[0]["x1"], 91.43897)

    def test_a_rehearsal_box_beside_the_tempo_is_not_swallowed(self):
        # 'A q»' + '129' on one line, the digit box starting a hundredth of a point left of the
        # glyph's right edge (the real MuseScore export).
        words = [
            _word("A", 60.57, 296.52, 68.8, 313.09),
            _word("q\u00bb", 72.612, 294.48, 83.71386, 320.58626),
            _word("129", 83.7, 298.2848, 100.60109, 314.852),
        ]
        self.assertEqual([phrase["text"] for phrase in join_phrases(words)], ["A q = 129"])
        phrase = join_phrases(words)[0]
        letter, tempo = _split_letter_prefix(phrase)
        self.assertEqual((letter["text"], tempo["text"]), ("A", "q = 129"))
        self.assertEqual([letter[key] for key in ("x0", "y0", "x1", "y1")], [60.57, 296.52, 68.8, 313.09])
        self.assertEqual(
            [tempo[key] for key in ("x0", "y0", "x1", "y1")], [72.612, 294.48, 100.60109, 320.58626]
        )
        self.assertEqual(classify(tempo["text"])["fact"]["tempo"], 129)


class MetronomeDraftEntryTest(unittest.TestCase):
    def setUp(self):
        self.layout = _layout()

    def test_a_missing_tempo_becomes_an_add_fact_proposal(self):
        words = [
            _word("q\u00bb", 60.0, 30.0, 71.2, 56.1),
            _word("68", 71.2, 33.8, 82.4, 50.4),
        ]
        (entry,) = draft_page(words, self.layout, {10: []}, page=1)
        self.assertEqual(entry["kind"], "metronome")
        self.assertEqual(entry["text"], "q = 68")
        self.assertEqual(entry["measure"], 10)
        self.assertEqual(entry["state"], "missing")
        self.assertEqual(entry["action"], "add-fact")
        # One proposal, its box over the glyph and the digits (not the words around them).
        self.assertEqual(entry["bbox"], [60.0, 30.0, 82.4, 56.1])
        self.assertEqual(entry["suggested"]["text"], "q = 68")
        self.assertEqual(entry["suggested"]["tempo"], 68)
        self.assertEqual(entry["suggested"]["beat_unit"], "quarter")

    def test_a_tempo_the_score_has_is_present(self):
        index = {
            10: [
                {
                    "kind": "metronome", "text": None, "staff": "1", "placement": "above",
                    "onset": 0.0, "per_minute": "68", "beat_unit": "quarter",
                }
            ]
        }
        words = [_word("q\u00bb", 60.0, 30.0, 71.2, 56.1), _word("68", 71.2, 33.8, 82.4, 50.4)]
        (entry,) = draft_page(words, self.layout, index, page=1)
        self.assertEqual((entry["state"], entry["action"]), ("present", "verify"))
        self.assertNotIn("suggested", entry)

    def test_a_metronome_with_another_bpm_at_the_anchor_is_still_missing(self):
        index = {
            10: [
                {
                    "kind": "metronome", "text": None, "staff": "1", "placement": "above",
                    "onset": 0.0, "per_minute": "120", "beat_unit": "quarter",
                }
            ]
        }
        words = [_word("q\u00bb", 60.0, 30.0, 71.2, 56.1), _word("68", 71.2, 33.8, 82.4, 50.4)]
        (entry,) = draft_page(words, self.layout, index, page=1)
        self.assertEqual(entry["state"], "missing")

    def test_a_tempo_written_as_words_with_the_unicode_glyph_is_present(self):
        index = {10: [{"kind": "words", "text": "\u2669 = 68", "staff": "1", "placement": "above", "onset": 0.0}]}
        words = [_word("q\u00bb", 60.0, 30.0, 71.2, 56.1), _word("68", 71.2, 33.8, 82.4, 50.4)]
        (entry,) = draft_page(words, self.layout, index, page=1)
        self.assertEqual((entry["state"], entry["action"]), ("present", "verify"))

    def test_a_tempo_next_to_a_boxed_letter_gives_two_marks(self):
        words = [
            _word("A", 20.0, 28.0, 28.2, 44.5),
            _word("q\u00bb", 32.2, 26.0, 43.3, 52.1),
            _word("129", 43.3, 29.8, 60.2, 46.4),
        ]
        entries = draft_page(words, self.layout, {10: []}, page=1)
        metronomes = [entry for entry in entries if entry["kind"] == "metronome"]
        self.assertEqual(len(metronomes), 1)
        self.assertEqual(metronomes[0]["text"], "q = 129")
        self.assertEqual(metronomes[0]["bbox"], [32.2, 26.0, 60.2, 52.1])
        rehearsals = [entry for entry in entries if entry["kind"] == "rehearsal"]
        self.assertEqual([entry["text"] for entry in rehearsals], ["A"])
        self.assertEqual(rehearsals[0]["suggested"]["rehearsal"], "A")


class OmrIndexTest(unittest.TestCase):
    def test_dynamics_written_as_elements_and_words_are_indexed(self):
        xml = (
            "<score-partwise><part id=\"P1\">"
            "<measure number=\"1\">"
            "<direction placement=\"above\"><direction-type><dynamics><ff/></dynamics></direction-type><staff>2</staff></direction>"
            "<direction><direction-type><words>rit.</words></direction-type></direction>"
            "<direction><direction-type><rehearsal>A</rehearsal></direction-type></direction>"
            "</measure></part></score-partwise>"
        )
        index = omr_index(Document(ElementTree.fromstring(xml)))
        rows = index[1]
        self.assertEqual([row["kind"] for row in rows], ["dynamics", "words", "rehearsal"])
        self.assertEqual([row["text"] for row in rows], ["ff", "rit.", "A"])
        self.assertEqual(rows[0]["staff"], "2")


class DraftPageTest(unittest.TestCase):
    def setUp(self):
        self.layout = _layout()
        self.index = {
            10: [{"kind": "dynamics", "text": "ff", "staff": "2", "placement": None, "onset": 0.0},
                 {"kind": "words", "text": "rit.", "staff": "1", "placement": None, "onset": 0.0}],
            11: [{"kind": "rehearsal", "text": "B", "staff": "1", "placement": None, "onset": 0.0},
                 {"kind": "rehearsal", "text": "A", "staff": "1", "placement": None, "onset": 0.0}],
        }

    def _word(self, text, x, y, width=8):
        return _word(text, x, y, x + width, y + 10)

    def test_present_present_as_text_missing_and_nearby(self):
        words = [
            self._word("ff", 100, 85),         # between the staves, bar 10: already a dynamic
            self._word("rit.", 100, 30),       # above the top staff, bar 10: plain words in the score
            self._word("B", 294, 30),          # a boxed letter just before bar 11's barline
            self._word("mp", 400, 85),         # bar 11: not in the score, and no neighbour bar has an mp
            self._word("A", 46, 30),           # a boxed letter at bar 10's start; the score has it in bar 11 only
        ]
        # ``A`` is only a rehearsal mark in bar 11, so at bar 10 it is "nearby".
        entries = draft_page(words, self.layout, self.index, page=1, printed_offset=1)
        by_text = {entry["text"]: entry for entry in entries}
        self.assertEqual(by_text["ff"]["state"], "present")
        self.assertEqual(by_text["ff"]["action"], "verify")
        self.assertEqual(by_text["rit."]["state"], "present-as-text")
        self.assertEqual(by_text["rit."]["action"], "add-fact")
        self.assertEqual(by_text["rit."]["suggested"]["gradual"], "ritardando")
        self.assertEqual(by_text["B"]["measure"], 11)
        self.assertEqual(by_text["B"]["state"], "present")
        self.assertEqual(by_text["mp"]["state"], "missing")
        self.assertEqual(by_text["mp"]["action"], "add-patch")
        self.assertEqual(by_text["mp"]["suggested"]["op"], "dynamic")
        self.assertEqual(by_text["mp"]["suggested"]["mark"], "mp")
        self.assertNotIn("text", by_text["mp"]["suggested"])
        self.assertEqual(by_text["A"]["state"], "nearby")
        self.assertEqual(by_text["A"]["action"], "confirm-then-add-fact")

    def test_a_dynamic_never_becomes_a_text_fact(self):
        index = {10: [], 9: [{"kind": "dynamics", "text": "ff", "staff": "2", "placement": None, "onset": 0.0}]}
        entry = draft_page([self._word("ff", 100, 85)], self.layout, index, page=1)[0]
        self.assertEqual(entry["state"], "nearby")
        self.assertEqual(entry["action"], "confirm-then-add-patch")
        self.assertEqual(entry["suggested"]["op"], "dynamic")

    def test_numbers_between_staves_and_printed_numbers(self):
        entry = draft_page([self._word("mp", 100, 85)], self.layout, self.index, page=1, printed_offset=1)[0]
        self.assertEqual((entry["staff"], entry["placement"]), (2, "above"))
        self.assertEqual((entry["measure"], entry["printed_measure"]), (10, 9))
        below = draft_page([self._word("p", 100, 140)], self.layout, self.index, page=1, printed_offset=1)[0]
        self.assertEqual((below["staff"], below["placement"]), (2, "below"))

    def test_a_letter_on_a_staff_or_mid_bar_is_a_glyph_not_a_rehearsal_mark(self):
        on_staff = draft_page([self._word("J", 100, 125)], self.layout, self.index, page=1)
        self.assertEqual(on_staff, [])
        mid_bar = draft_page([self._word("J", 200, 30)], self.layout, self.index, page=1)
        self.assertEqual(mid_bar, [])

    def test_summary_lists_what_needs_work(self):
        entries = draft_page(
            [self._word("ff", 100, 85), self._word("mp", 400, 85)], self.layout, self.index, page=1
        )
        summary = summarize(entries)
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["by_state"], {"missing": 1, "present": 1})
        self.assertEqual([item["text"] for item in summary["todo"]], ["mp"])


class CreditDraftTest(unittest.TestCase):
    """Credit lines are proposed from the role they print, never from where they sit."""

    def test_a_printed_role_names_the_credit_type(self):
        cases = {
            "Composed by A. Composer": "composer",
            "Music by B. Composer": "composer",
            "Arranged by C. Arranger": "arranger",
            "Transcribed and arranged by D. Arranger": "arranger",
            "Transcribed by E. Transcriber": "transcriber",
            "Lyrics by F. Lyricist": "lyricist",
            "Words by G. Lyricist": "lyricist",
            "Translated by H. Translator": "translator",
            "Copyright 2020 I. Publisher": "copyright",
        }
        for text, expected in cases.items():
            self.assertEqual(credit_type(text), expected, text)

    def test_a_title_or_a_lyric_line_names_no_role(self):
        for text in ("A Song Title", "A Subtitle", "la la la"):
            self.assertIsNone(credit_type(text), text)

    def test_only_lines_above_the_first_system_become_credits(self):
        credits = draft_credits(
            join_phrases([_word("Composed by X", 400, 20, 470), _word("Arranged by Y", 400, 34, 460)]),
            _layout(),
            page=1,
        )
        self.assertEqual([item["type"] for item in credits], ["composer", "arranger"])
        self.assertEqual(credits[0]["text"], "Composed by X")
        self.assertEqual(credits[0]["status"], "proposed")
        self.assertEqual(credits[0]["bbox"][1], 20)

    def test_a_role_printed_inside_the_score_is_not_a_credit(self):
        # A staff text that happens to start with "Words by" is not the title block.
        credits = draft_credits(join_phrases([_word("Words by Z", 400, 80, 460)]), _layout(), page=1)
        self.assertEqual(credits, [])

    def test_a_page_without_systems_proposes_nothing(self):
        self.assertEqual(draft_credits([], {"systems": []}, page=1), [])


if __name__ == "__main__":
    unittest.main()
