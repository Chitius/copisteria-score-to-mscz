"""Written note values: the derived tables, and the two defects the derivation fixed."""

from __future__ import annotations

import unittest
from fractions import Fraction
from xml.etree import ElementTree

from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.note_values import (
    NOTE_TYPE_BEATS,
    dot_multiplier,
)
from scorepipe.core.pass_base import Context, Phase
from scorepipe.core.pipeline import run_phase
from scorepipe.passes import DISPLAY_PASSES
from scorepipe.passes.mscx_canonical import _LEGAL_REST_PARTS
from scorepipe.passes.mscx_facts import _duration_quarters, _insert_point
from scorepipe.passes.mscx_fragments import TYPE_FOR_BEATS
from scorepipe.passes.xml_measures import _TYPE_BY_DURATION


def _chord(kind: str, pitch: int = 60, dots: int = 0) -> ElementTree.Element:
    element = ElementTree.Element("Chord")
    if dots:
        ElementTree.SubElement(element, "dots").text = str(dots)
    ElementTree.SubElement(element, "durationType").text = kind
    note = ElementTree.SubElement(element, "Note")
    ElementTree.SubElement(note, "pitch").text = str(pitch)
    return element


def _measure_rest() -> ElementTree.Element:
    rest = ElementTree.Element("Rest")
    ElementTree.SubElement(rest, "durationType").text = "measure"
    ElementTree.SubElement(rest, "duration").text = "3/4"
    return rest


def _voice(*children) -> ElementTree.Element:
    voice = ElementTree.Element("voice")
    for child in children:
        voice.append(child)
    return voice


class DerivedTablesTest(unittest.TestCase):
    """Each copy is generated from ``NOTE_TYPE_BEATS``; the old literals are the expected value."""

    def test_type_by_duration_matches_the_old_rows(self):
        self.assertEqual(
            _TYPE_BY_DURATION,
            {
                4.0: "whole",
                2.0: "half",
                1.0: "quarter",
                0.5: "eighth",
                0.25: "16th",
                0.125: "32nd",
            },
        )

    def test_type_for_beats_matches_the_old_rows_in_order(self):
        self.assertEqual(
            TYPE_FOR_BEATS,
            [
                (4.0, "whole", 0),
                (3.0, "half", 1),
                (2.0, "half", 0),
                (1.5, "quarter", 1),
                (1.0, "quarter", 0),
                (0.75, "eighth", 1),
                (0.5, "eighth", 0),
                (0.375, "16th", 1),
                (0.25, "16th", 0),
            ],
        )

    def test_legal_rest_parts_matches_the_old_rows_in_order(self):
        self.assertEqual(
            _LEGAL_REST_PARTS,
            (
                ("whole", 0, 1920),
                ("half", 1, 1440),
                ("half", 0, 960),
                ("quarter", 1, 720),
                ("quarter", 0, 480),
                ("eighth", 1, 360),
                ("eighth", 0, 240),
                ("16th", 1, 180),
                ("16th", 0, 120),
                ("32nd", 1, 90),
                ("32nd", 0, 60),
                ("64th", 1, 45),
                ("64th", 0, 30),
                ("128th", 0, 15),
            ),
        )


class DotMultiplierTest(unittest.TestCase):
    def test_equals_every_spelling_it_replaced(self):
        for dots in range(5):
            expected = sum(Fraction(1, 2**index) for index in range(dots + 1))
            self.assertEqual(dot_multiplier(dots), expected, dots)
            self.assertEqual(dot_multiplier(dots), 1 + (1 - Fraction(1, 2**dots)), dots)
            self.assertEqual(dot_multiplier(dots), 2 - Fraction(1, 2**dots), dots)
            self.assertEqual(
                float(dot_multiplier(dots)),
                1.0 + sum(0.5**index for index in range(1, dots + 1)),
                dots,
            )
            self.assertEqual(float(dot_multiplier(dots)), 2.0 - 0.5**dots, dots)

    def test_no_dot_and_a_negative_count_multiply_by_one(self):
        self.assertEqual(dot_multiplier(0), Fraction(1))
        self.assertEqual(dot_multiplier(-1), Fraction(1))
        self.assertIsInstance(dot_multiplier(1), Fraction)


class DurationQuartersTest(unittest.TestCase):
    """Defect 1: every canonical written value has a length, not just the six old rows."""

    def test_every_canonical_value_is_read(self):
        for name, beats in NOTE_TYPE_BEATS.items():
            self.assertEqual(_duration_quarters(_chord(name)), float(beats), name)

    def test_a_64th_note_is_one_sixteenth_of_a_quarter(self):
        self.assertEqual(_duration_quarters(_chord("64th")), 0.0625)

    def test_dots_multiply_the_value(self):
        self.assertEqual(_duration_quarters(_chord("quarter", dots=1)), 1.5)
        self.assertEqual(_duration_quarters(_chord("eighth", dots=2)), 0.875)

    def test_measure_rest_uses_the_metre_in_force(self):
        self.assertEqual(_duration_quarters(_measure_rest(), 3.0), 3.0)
        # Without a metre the old default stayed four quarters: a caller with no metre to give
        # keeps that answer instead of a fabricated 3/4.
        self.assertEqual(_duration_quarters(_measure_rest()), 4.0)


class InsertPointTest(unittest.TestCase):
    def test_two_64ths_land_the_spanner_between_them(self):
        voice = _voice(_chord("64th"), _chord("64th"))
        # The 64th used to measure 0.0 quarters, so both chords looked like they started at 0.
        self.assertEqual(_insert_point(voice, 0.0625), (1, Fraction(1, 16)))

    def test_three_four_measure_rest_advances_three_quarters(self):
        voice = _voice(_measure_rest(), _chord("quarter"))
        self.assertEqual(_insert_point(voice, 3.0, 3.0), (1, Fraction(3)))
        # The hardcoded four quarters claimed the rest covered beat 3 and inserted before it.
        self.assertEqual(_insert_point(voice, 3.0, 4.0), (0, Fraction(0)))


class GradualSpannerPlacementTest(unittest.TestCase):
    """The word has to land on the chord its printed beat names."""

    def test_a_64th_run_puts_the_word_on_its_own_beat(self):
        chords = "".join(
            f"<Chord><durationType>64th</durationType><Note><pitch>{60 + index % 12}</pitch></Note></Chord>"
            for index in range(64)
        )
        doc = MsxcDocument(
            ElementTree.fromstring(
                "<museScore><Score><Staff id='1'>"
                f"<Measure><voice>{chords}<StaffText><text>rit.</text></StaffText></voice></Measure>"
                "<Measure><voice><Chord><durationType>whole</durationType>"
                "<Note><pitch>67</pitch></Note></Chord></voice></Measure>"
                "</Staff></Score></museScore>"
            )
        )
        facts = {"marks": [{"measure": 1, "beat": 0.875, "text": "rit.", "gradual": "ritardando"}]}
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        voice = doc.staves()[0].findall("Measure")[0].findall("voice")[0]
        index = next(
            position
            for position, child in enumerate(voice)
            if child.tag == "Spanner" and child.get("type") == "GradualTempoChange"
        )
        # 0.875 quarters of 64ths is fourteen chords: the spanner starts on the fifteenth.
        self.assertEqual(index, 14)
        self.assertEqual(sum(1 for child in voice[:index] if child.tag == "Chord"), 14)
        self.assertEqual(
            voice[index].findtext("GradualTempoChange/beginText"), "rit."
        )
        self.assertEqual(
            voice[index].findtext("next/location/fractions"),
            "-7/32",  # 0.875 quarters before the next barline, as a whole-note fraction
        )

    def test_a_three_four_measure_rest_puts_the_word_on_beat_three(self):
        measure_rest = '<Rest><durationType>measure</durationType><duration>3/4</duration></Rest>'
        chord = "<Chord><durationType>quarter</durationType><Note><pitch>60</pitch></Note></Chord>"
        doc = MsxcDocument(
            ElementTree.fromstring(
                "<museScore><Score><Staff id='1'>"
                "<Measure><TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>"
                f"<voice>{measure_rest}{chord}<StaffText><text>rit.</text></StaffText></voice>"
                "</Measure>"
                f"<Measure><voice>{measure_rest}{chord}</voice></Measure>"
                "</Staff></Score></museScore>"
            )
        )
        facts = {"marks": [{"measure": 1, "beat": 3.0, "text": "rit.", "gradual": "ritardando"}]}
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        measures = doc.staves()[0].findall("Measure")
        start_voice = measures[0].findall("voice")[0]
        start_index = next(
            position
            for position, child in enumerate(start_voice)
            if child.tag == "Spanner" and child.get("type") == "GradualTempoChange"
        )
        # The measure rest is the whole 3/4 bar, so beat 3 is the next barline, not mid-rest.
        self.assertEqual([child.tag for child in start_voice[:start_index]], ["Rest"])
        self.assertEqual(
            start_voice[start_index].findtext("next/location/fractions"), "-3/4"
        )
        end_voice = measures[1].findall("voice")[0]
        self.assertEqual(end_voice[0].tag, "Spanner")
        self.assertEqual(end_voice[0].findtext("prev/location/measures"), "-1")
        self.assertEqual(end_voice[0].findtext("prev/location/fractions"), "3/4")


if __name__ == "__main__":
    unittest.main()
