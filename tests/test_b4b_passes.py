"""Regression tests for batch 4b-3: the ``.mscx`` display layer, page-restore cursors, slur chains,
the loader, line words and the review excerpt.

The ``.mscx`` fixtures all carry the ``<Part><Staff>`` prefix a real MuseScore file starts with (see
``tests/test_b3_mscx.py``): that metadata node is what makes ``root.iter('Staff')`` look at the
wrong element.
"""

from __future__ import annotations

import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.line_words import is_gradual_word
from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.pass_base import Context
from scorepipe.loader import load_pages, merge_pages
from scorepipe.passes.mscx_facts import ApplyDashesStyle, UpgradeGradualTexts, UpgradeTempoTexts
from scorepipe.passes.mscx_fragments import SplitChordFragments
from scorepipe.passes.mscx_ties import RestoreMscxTies
from scorepipe.passes.page_restore import RestorePagePedals, _direction_entries
from scorepipe.passes.xml_empty_staves import PAD_EMPTY_STAVES
from scorepipe.passes.xml_slur_chains import MergeAdjacentSlurs
from scorepipe.review_excerpt import _describe_direction, page_measure_ranges

PART = """
    <Part id="1">
      <Staff id="1">
        <StaffType group="pitched"><name>stdNormal</name></StaffType>
        <barLineSpan>1</barLineSpan>
      </Staff>
      <trackName>Piano</trackName>
    </Part>
"""


def mscx(staves: str) -> MsxcDocument:
    return MsxcDocument(
        ElementTree.fromstring(f"<museScore version='4.60'><Score>{PART}{staves}</Score></museScore>")
    )


def chord(kind: str = "quarter", pitch: int = 60) -> str:
    return f"<Chord><durationType>{kind}</durationType><Note><pitch>{pitch}</pitch></Note></Chord>"


def staff(measures: str, staff_id: str = "1") -> str:
    return f"<Staff id='{staff_id}'>{measures}</Staff>"


# --------------------------------------------------------------------------- 1a: tempo facts


TEMPO_TEXT_MSCX = staff(
    "<Measure>"
    f"<voice>{chord('whole')}</voice>"
    "<voice><StaffText><text>Allegro</text></StaffText></voice>"
    "</Measure>"
)

FORMATTED_TEMPO_MSCX = staff(
    "<Measure>"
    f"<voice>{chord('whole')}</voice>"
    "<voice><StaffText><text><i>Allegro</i></text></StaffText></voice>"
    "</Measure>"
)


class TempoFactTest(unittest.TestCase):
    def test_a_metronome_fact_carries_its_printed_number_and_glyph(self):
        # A fact may record the printed metronome number as "metronome" instead of "tempo"
        # (`passes/xml_facts.py` reads `mark["tempo"] or mark["metronome"]`).  The display layer
        # used to read only "tempo", fall back to the palette BPM (Allegro = 144) and print the
        # word alone -- the printed "♩ = 100" was lost and the internal tempo was wrong.
        doc = mscx(TEMPO_TEXT_MSCX)
        fact = {"measure": 1, "text": "Allegro", "tempo_word": "Allegro", "metronome": 100}
        result = UpgradeTempoTexts().run(doc, Context(facts={"marks": [fact]}))
        self.assertEqual(result.changed, 1)
        tempo = doc.root.find(".//Tempo")
        self.assertIsNotNone(tempo)
        self.assertAlmostEqual(float(tempo.findtext("tempo")), 100 / 60, places=5)
        text = tempo.find("text")
        self.assertIsNotNone(text)
        self.assertIsNotNone(text.find("sym"), "the printed metronome glyph was dropped")
        self.assertEqual((text.find("sym").tail or "").strip(), "= 100")

    def test_a_formatted_text_element_is_matched_whole(self):
        # MuseScore's `<text>` may carry `<i>`/`<b>`/`<font>` children; `findtext("text")` only
        # returns `Element.text` (empty here), so the fact never matched and the word stayed
        # StaffText instead of becoming a Tempo.
        doc = mscx(FORMATTED_TEMPO_MSCX)
        fact = {"measure": 1, "text": "Allegro", "tempo": 110}
        result = UpgradeTempoTexts().run(doc, Context(facts={"marks": [fact]}))
        self.assertEqual(result.changed, 1)
        self.assertEqual(doc.root.findall(".//StaffText"), [])
        self.assertIsNotNone(doc.root.find(".//Tempo/text/sym"))

    def test_a_tempo_word_without_a_printed_number_still_prints_the_word_alone(self):
        # AGENTS.md: a tempo_word must not gain a metronome glyph, because the palette BPM is a
        # convention and not something the page printed.
        doc = mscx(TEMPO_TEXT_MSCX)
        fact = {"measure": 1, "text": "Allegro", "tempo_word": "Allegro"}
        UpgradeTempoTexts().run(doc, Context(facts={"marks": [fact]}))
        tempo = doc.root.find(".//Tempo")
        self.assertIsNotNone(tempo)
        self.assertIsNone(tempo.find("text/sym"))
        self.assertEqual((tempo.findtext("text") or "").strip(), "Allegro")
        self.assertAlmostEqual(float(tempo.findtext("tempo")), 144 / 60, places=5)


# ------------------------------------------------------------------- 1b: gradual tempo spanners

_WHOLE = {
    "breve": Fraction(2),
    "whole": Fraction(1),
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
}

GRADUAL_MSCX = staff(
    "<Measure>"
    "<voice>"
    + chord("quarter", 60) * 4
    + "<StaffText><text>rit.</text></StaffText>"
    "</voice>"
    "</Measure>"
    "<Measure><voice>" + chord("quarter", 62) * 4 + "</voice></Measure>"
)


def _written(element) -> Fraction:
    base = _WHOLE.get(element.findtext("durationType") or "quarter", Fraction(1, 4))
    dots = int(element.findtext("dots") or 0)
    return base * sum((Fraction(1, 2) ** index for index in range(dots + 1)), Fraction(0))


def _tick(measure, target) -> Fraction:
    """The tick MuseScore puts ``target`` at: the sum of the durations read before it."""
    total = Fraction(0)
    for child in measure.find("voice"):
        if child is target or any(node is target for node in child.iter()):
            return total
        if child.tag in ("Chord", "Rest"):
            total += _written(child)
    raise AssertionError("element is not in the measure's first voice")


def _location(spanner, side: str) -> tuple[int, Fraction]:
    location = spanner.find(f"{side}/location")
    measures = int(location.findtext("measures") or 0)
    text = location.findtext("fractions")
    return measures, Fraction(text) if text else Fraction(0)


class GradualFactTest(unittest.TestCase):
    """MuseScore pairs a spanner only when both ends' locations resolve to the same ticks.

    Measured on 4.6.5: ``<next>`` and ``<prev>`` carry *opposite* ``<measures>`` **and**
    ``<fractions>``; a positive fraction on both sides left the pair unpaired and MuseScore
    silently dropped the whole gradual tempo spanner when it re-saved the score.
    """

    @staticmethod
    def _run(fact: dict) -> tuple[MsxcDocument, list]:
        doc = mscx(GRADUAL_MSCX)
        UpgradeGradualTexts().run(doc, Context(facts={"marks": [fact]}))
        measures = doc.staves()[0].findall("Measure")
        start = [node for node in measures[0].iter("Spanner") if node.get("type") == "GradualTempoChange"]
        end = [node for node in measures[1].iter("Spanner") if node.get("type") == "GradualTempoChange"]
        return doc, [measures, start, end]

    def test_a_span_end_later_in_the_next_bar_gets_a_positive_fraction(self):
        _doc, (measures, start, end) = self._run(
            {"measure": 1, "beat": 0, "text": "rit.", "gradual": "ritardando",
             "length_measures": 1, "length_fractions": "1/2"}
        )
        self.assertEqual(len(start), 1)
        self.assertEqual(len(end), 1)
        self.assertEqual(_location(start[0], "next"), (1, Fraction(1, 2)))
        self.assertEqual(_location(end[0], "prev"), (-1, Fraction(-1, 2)))
        # Replay MuseScore's reader: the next location lands exactly on the end spanner.
        start_measures, start_fractions = _location(start[0], "next")
        self.assertEqual(
            (0 + start_measures, _tick(measures[0], start[0]) + start_fractions),
            (1, _tick(measures[1], end[0])),
        )
        end_measures, end_fractions = _location(end[0], "prev")
        self.assertEqual(
            (1 + end_measures, _tick(measures[1], end[0]) + end_fractions),
            (0, _tick(measures[0], start[0])),
        )

    def test_a_span_that_ends_before_the_next_downbeat_gets_the_negative_mirror(self):
        _doc, (measures, start, end) = self._run(
            {"measure": 1, "beat": 3, "text": "rit.", "gradual": "ritardando", "length_measures": 1}
        )
        self.assertEqual(len(start), 1)
        self.assertEqual(len(end), 1)
        # Start on beat 4 (3 quarters in), end on the next barline: -3/4 of a whole note.
        self.assertEqual(_location(start[0], "next"), (1, Fraction(-3, 4)))
        self.assertEqual(_location(end[0], "prev"), (-1, Fraction(3, 4)))

    def test_the_printed_word_places_the_start_on_its_own_beat(self):
        _doc, (measures, start, _end) = self._run(
            {"measure": 1, "beat": 3, "text": "rit.", "gradual": "ritardando"}
        )
        # beat 3 => three quarter notes into the bar, not the end of the bar.
        self.assertEqual(_tick(measures[0], start[0]), Fraction(3, 4))

    def test_second_run_is_idempotent(self):
        doc = mscx(GRADUAL_MSCX)
        ctx = Context(
            facts={"marks": [{"measure": 1, "beat": 3, "text": "rit.", "gradual": "ritardando"}]}
        )
        UpgradeGradualTexts().run(doc, ctx)
        settled = doc.state_hash()
        self.assertEqual(UpgradeGradualTexts().run(doc, ctx).changed, 0)
        self.assertEqual(doc.state_hash(), settled)

    def test_a_word_the_omr_printed_on_a_lower_staff_is_converted_where_it_stands(self):
        # The OMR wrote ``rit.`` as staff 2 text (between the staves); the MusicXML layer does not
        # add a second copy, so the display layer must find the word on staff 2.
        top = staff(
            "<Measure><voice>" + chord("quarter", 60) * 4 + "</voice></Measure>"
            "<Measure><voice>" + chord("quarter", 62) * 4 + "</voice></Measure>",
            "1",
        )
        bottom = staff(
            "<Measure><voice>" + chord("quarter", 48) * 4
            + "<StaffText><text>rit.</text></StaffText></voice></Measure>"
            "<Measure><voice>" + chord("quarter", 50) * 4 + "</voice></Measure>",
            "2",
        )
        doc = mscx(top + bottom)
        result = UpgradeGradualTexts().run(
            doc, Context(facts={"marks": [{"measure": 1, "beat": 4, "text": "rit.", "gradual": "ritardando"}]})
        )
        self.assertEqual(result.changed, 1)
        staves = doc.staves()
        kinds = [
            node.get("type")
            for staff_node in staves
            for node in staff_node.iter("Spanner")
        ]
        self.assertEqual(kinds, ["GradualTempoChange", "GradualTempoChange"])
        self.assertEqual(
            [node for node in staves[1].iter("StaffText") if node.findtext("text") == "rit."], []
        )
        # The spanner lives on the staff that printed the word, not on the top staff.
        self.assertEqual([node for node in staves[0].iter("Spanner")], [])
        self.assertEqual(UpgradeGradualTexts().run(doc, Context(facts={"marks": [
            {"measure": 1, "beat": 4, "text": "rit.", "gradual": "ritardando"}]})).changed, 0)

    def test_a_gradual_fact_without_any_printed_word_is_reported_not_skipped(self):
        doc = mscx(GRADUAL_MSCX.replace("<StaffText><text>rit.</text></StaffText>", ""))
        result = UpgradeGradualTexts().run(
            doc, Context(facts={"marks": [{"measure": 1, "beat": 0, "text": "rit.", "gradual": "ritardando"}]})
        )
        self.assertEqual(result.changed, 0)
        self.assertTrue(any("no staff text 'rit.'" in note for note in result.notes))


# ------------------------------------------------------------------- 1c: dashed text lines

DASHES_TWO_STAVES_MSCX = (
    staff(
        "<Measure><voice>"
        + chord("whole", 60)
        + "</voice></Measure>"
    )
    + staff(
        "<Measure><voice>"
        '<Spanner type="TextLine"><TextLine><placement>below</placement>'
        "<beginText>cresc.</beginText></TextLine>"
        "<next><location><measures>1</measures></location></next></Spanner>"
        + chord("whole", 48)
        + "</voice></Measure>"
        "<Measure><voice>"
        '<Spanner type="TextLine"><prev><location><measures>-1</measures></location></prev></Spanner>'
        + chord("whole", 52)
        + "</voice></Measure>",
        staff_id="2",
    )
)


class DashesStyleTest(unittest.TestCase):
    def test_a_line_on_the_lower_staff_gets_its_dash_style(self):
        # `staves[0]` only: a cresc. line under the left hand kept MuseScore's solid default and
        # the delivered `.mscz` re-opened with a solid line.
        doc = mscx(DASHES_TWO_STAVES_MSCX)
        result = ApplyDashesStyle().run(
            doc, Context(facts={"marks": [{"measure": 1, "text": "cresc.", "dashes": True}]})
        )
        self.assertEqual(result.changed, 1)
        lines = list(doc.root.iter("TextLine"))
        self.assertEqual([line.findtext("lineStyle") for line in lines], ["dashed"])
        self.assertIn(lines[0], list(doc.staves()[1].iter()), "the wrong staff was styled")
        self.assertEqual(ApplyDashesStyle().run(
            doc, Context(facts={"marks": [{"measure": 1, "text": "cresc.", "dashes": True}]})
        ).changed, 0)


# ------------------------------------------------------------------- 2: durationType / dots order

FRAGMENT_MSCX = staff(
    "<Measure><voice>"
    "<Chord><durationType>whole</durationType>"
    "<Note><pitch>60</pitch><tpc>14</tpc></Note>"
    "<Note><pitch>89</pitch><tpc>13</tpc></Note>"
    "</Chord></voice></Measure>"
)


class FragmentOrderTest(unittest.TestCase):
    def test_a_dotted_fragment_writes_dots_before_duration_type(self):
        # MuseScore fixes a chord's ticks from `<durationType>` using the dots read *so far*
        # (`core/musescore_ticks.element_written`), so `<durationType>quarter</durationType>`
        # followed by `<dots>1</dots>` reads as a plain quarter.
        doc = mscx(FRAGMENT_MSCX)
        SplitChordFragments().run(
            doc,
            Context(
                options={
                    "chord_fragments": [
                        {"measure": 1, "staff": "1", "pitch": 89, "onset": 0.0, "duration": 1.5}
                    ]
                }
            ),
        )
        new_chord = doc.staves()[0].findall("Measure")[0].findall("voice")[1].find("Chord")
        self.assertEqual([child.tag for child in new_chord], ["dots", "durationType", "Note"])
        self.assertEqual(new_chord.findtext("durationType"), "quarter")
        self.assertEqual(new_chord.findtext("dots"), "1")


# ------------------------------------------------------------------- 3: tie spanner locations

TIE_MSCX = staff(
    "<Measure><voice>" + chord("quarter", 60) * 4 + "</voice></Measure>"
    "<Measure><voice>" + chord("quarter", 60) * 4 + "</voice></Measure>"
)


def _tie_pairs(**overrides) -> list[dict]:
    pair = {
        "start_measure": 1,
        "start_onset": 0.0,
        "stop_measure": 2,
        "stop_onset": 0.0,
        "staff": "1",
        "pitch": 60,
    }
    pair.update(overrides)
    return [pair]


class TieLocationTest(unittest.TestCase):
    def test_a_tie_inside_one_measure_carries_its_fraction(self):
        # MuseScore's own export for a tie from beat 3 to beat 4 is
        # `<next><location><fractions>1/4</fractions></location></next>` and the mirrored
        # `-1/4` on the stop note.  Without `<fractions>` the pair resolved to the wrong ticks and
        # the tie landed on the wrong note.
        doc = mscx(TIE_MSCX)
        RestoreMscxTies().run(
            doc, Context(options={"ties": _tie_pairs(start_onset=2.0, stop_measure=1, stop_onset=3.0)})
        )
        measures = doc.staves()[0].findall("Measure")
        start = measures[0].find("voice/Chord[3]/Note/Spanner")
        stop = measures[0].find("voice/Chord[4]/Note/Spanner")
        self.assertIsNotNone(start)
        self.assertIsNotNone(stop)
        self.assertEqual(_location(start, "next"), (0, Fraction(1, 4)))
        self.assertEqual(_location(stop, "prev"), (0, Fraction(-1, 4)))
        self.assertEqual(
            (0, _tick(measures[0], start) + Fraction(1, 4)),
            (0, _tick(measures[0], stop)),
        )

    def test_a_tie_over_the_barline_carries_the_negative_fraction(self):
        # MuseScore 4.6.5 writes exactly this shape for a note held from beat 3 into the next bar.
        doc = mscx(TIE_MSCX)
        RestoreMscxTies().run(doc, Context(options={"ties": _tie_pairs(start_onset=2.0)}))
        measures = doc.staves()[0].findall("Measure")
        start = measures[0].find("voice/Chord[3]/Note/Spanner")
        stop = measures[1].find("voice/Chord[1]/Note/Spanner")
        self.assertEqual(_location(start, "next"), (1, Fraction(-1, 2)))
        self.assertEqual(_location(stop, "prev"), (-1, Fraction(1, 2)))

    def test_no_invented_notes_offset_survives(self):
        doc = mscx(TIE_MSCX)
        RestoreMscxTies().run(doc, Context(options={"ties": _tie_pairs()}))
        location = doc.root.find(".//Spanner/next/location")
        self.assertEqual([child.tag for child in location], ["measures"])
        self.assertIsNone(doc.root.find(".//Spanner/next/location/notes"))


# ------------------------------------------------------- 4: page-restore direction onsets


def _page(body: str, *, divisions: int = 4) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
        '<part id="P1">'
        '<measure number="1"><attributes>'
        f"<divisions>{divisions}</divisions>"
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}"
        "</measure>"
        '<measure number="2"><note><pitch><step>D</step><octave>4</octave></pitch>'
        '<duration>16</duration><voice>1</voice></note></measure>'
        "</part></score-partwise>"
    )


WHOLE_NOTE = (
    '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
    "<voice>1</voice></note>"
)
PEDAL_AT_BEAT_5 = (
    '<direction placement="below"><direction-type><pedal type="start"/></direction-type>'
    "<staff>1</staff></direction>"
)
PEDAL_AT_BEAT_1 = (
    '<direction placement="below"><direction-type><pedal type="start"/></direction-type>'
    "<staff>1</staff></direction>"
)


class PageRestoreDirectionCursorTest(unittest.TestCase):
    def _merged(self, page_body: str):
        # The pass re-reads the page files, so the directory has to outlive the merge call.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        page = Path(directory.name) / "page1.musicxml"
        page.write_text(_page(page_body), encoding="utf-8")
        return merge_pages([page])

    def test_a_page_accurate_direction_is_left_alone(self):
        # The page puts the pedal after a whole note, i.e. on beat 5, and writes no <offset>.
        # Reading the offset alone called that a downbeat mark, so the pass removed and re-inserted
        # every such direction on every run.
        merged = self._merged(WHOLE_NOTE + PEDAL_AT_BEAT_5)
        ctx = Context(pages=merged)
        result = RestorePagePedals().run(merged.document, ctx)
        self.assertEqual(result.changed, 0)
        measure = merged.document.measures()[0]
        pedals = [entry for entry in _direction_entries(measure, "direction-type/pedal", 4.0)]
        self.assertEqual([entry["onset"] for entry in pedals], [4.0])

    def test_a_direction_at_the_wrong_place_is_moved_to_the_page_onset(self):
        # The page says downbeat; the merged score still carries the direction after three beats
        # (an earlier import shape).  The old comparison saw offset 0 on both sides, called them
        # equal and left the pedal on the wrong beat.
        merged = self._merged(PEDAL_AT_BEAT_1 + three_quarters())
        measure = merged.document.measures()[0]
        direction = measure.find("direction")
        measure.remove(direction)
        measure.append(direction)
        self.assertEqual(
            [entry["onset"] for entry in _direction_entries(measure, "direction-type/pedal", 4.0)],
            [3.0],
        )
        result = RestorePagePedals().run(merged.document, Context(pages=merged))
        self.assertGreater(result.changed, 0)
        measure = merged.document.measures()[0]
        self.assertEqual(
            [entry["onset"] for entry in _direction_entries(measure, "direction-type/pedal", 4.0)],
            [0.0],
        )


def three_quarters() -> str:
    """Three quarter notes; a direction after them sounds on beat 4 (three quarters in)."""
    return "".join(
        f'<note><pitch><step>{step}</step><octave>4</octave></pitch><duration>4</duration>'
        "<voice>1</voice></note>"
        for step in ("E", "F", "G")
    )


# ------------------------------------------------------------------- 5: slur chains

PART_XML = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def xml_note(step, *, slurs=(), voice="1", staff_id="1", octave="4"):
    tags = "".join(f'<slur type="{kind}" number="{number}"/>' for kind, number in slurs)
    notations = f"<notations>{tags}</notations>" if tags else ""
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>16</duration><voice>{voice}</voice><staff>{staff_id}</staff>"
        f"{notations}</note>"
    )


def xml_measure(number, body):
    return (
        f'<measure number="{number}"><attributes><divisions>4</divisions>'
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure>"
    )


def xml_document(body) -> Document:
    return Document(ElementTree.fromstring(PART_XML.format(measures=body)))


def slurs(doc) -> list[tuple[str, str]]:
    return [
        (slur.get("type"), slur.get("number"))
        for _number, measure in doc.iter_measures()
        for slur in measure.iter("slur")
    ]


class SlurChainTest(unittest.TestCase):
    def test_a_three_segment_chain_merges_into_one_arc(self):
        # The audit claimed `following not in links` blocks a chain of three or more segments.
        # Instrumented: the pairs come in stop order, so `following` is always a *later* index and
        # the guard never fires; this test pins the behaviour rather than fixing it.
        doc = xml_document(
            xml_measure(1, xml_note("G", slurs=[("start", "1")]))
            + xml_measure(2, xml_note("A", slurs=[("stop", "1"), ("start", "2")]))
            + xml_measure(3, xml_note("B", slurs=[("stop", "2"), ("start", "3")]))
            + xml_measure(4, xml_note("E", slurs=[("stop", "3")]))
        )
        self.assertEqual(MergeAdjacentSlurs().run(doc, Context()).changed, 1)
        remaining = slurs(doc)
        self.assertEqual([kind for kind, _number in remaining], ["start", "stop"])
        self.assertEqual(len({number for _kind, number in remaining}), 1)
        self.assertEqual(MergeAdjacentSlurs().run(doc, Context()).changed, 0)

    def test_a_four_segment_chain_merges_into_one_arc(self):
        doc = xml_document(
            xml_measure(1, xml_note("G", slurs=[("start", "1")]))
            + xml_measure(2, xml_note("A", slurs=[("stop", "1"), ("start", "2")]))
            + xml_measure(3, xml_note("B", slurs=[("stop", "2"), ("start", "3")]))
            + xml_measure(4, xml_note("C", slurs=[("stop", "3"), ("start", "4")]))
            + xml_measure(5, xml_note("E", slurs=[("stop", "4")]))
        )
        self.assertEqual(MergeAdjacentSlurs().run(doc, Context()).changed, 1)
        self.assertEqual(sorted(kind for kind, _number in slurs(doc)), ["start", "stop"])

    def test_a_shared_boundary_with_two_marks_stays_two_slurs(self):
        doc = xml_document(
            xml_measure(1, xml_note("G", slurs=[("start", "1")]))
            + xml_measure(2, xml_note("A", slurs=[("stop", "1"), ("start", "2"), ("start", "3")]))
            + xml_measure(3, xml_note("E", slurs=[("stop", "2")]))
        )
        self.assertEqual(MergeAdjacentSlurs().run(doc, Context()).changed, 0)


# ---------------------------------------------------------------- 6: part-wide slur numbers


class SlurNumberScopeTest(unittest.TestCase):
    def test_a_merged_chain_does_not_take_a_number_another_staff_already_uses(self):
        # MuseScore resolves slur numbers per *part*.  The old lookup only looked at the chain's
        # own staff, so the merged slur took "3" while staff 1 already had a slur 3 and MuseScore
        # paired the treble start with the bass stop.
        doc = xml_document(
            xml_measure(
                1,
                xml_note("C", slurs=[("start", "1")], staff_id="1", octave="5")
                + xml_note("E", slurs=[("start", "3")], staff_id="1", octave="5")
                + xml_note("C", slurs=[("start", "1")], staff_id="2", octave="3"),
            )
            + xml_measure(
                2,
                xml_note("D", slurs=[("stop", "1")], staff_id="1", octave="5")
                + xml_note("F", slurs=[("stop", "3")], staff_id="1", octave="5")
                + xml_note("D", slurs=[("stop", "1"), ("start", "2")], staff_id="2", octave="3"),
            )
            + xml_measure(3, xml_note("E", slurs=[("stop", "2")], staff_id="2", octave="3"))
        )
        MergeAdjacentSlurs().run(doc, Context())
        starts = [
            (note.findtext("staff"), slur.get("number"))
            for measure in doc.iter_measures()
            for note in measure[1].iter("note")
            for slur in note.findall("notations/slur")
            if slur.get("type") == "start"
        ]
        numbers = dict(starts)
        # staff 1 keeps 1 and 3; the merged bass chain must take a number used by neither.
        self.assertEqual(sorted(number for _staff, number in starts), ["1", "3", "4"])
        self.assertEqual(numbers["2"], "4")


# ------------------------------------------------------------------- 7: loader


class LoaderTest(unittest.TestCase):
    PAGE = (
        '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
        '<part id="P1">{measures}</part></score-partwise>'
    )

    def test_divisions_is_the_first_attributes_child_and_only_written_when_needed(self):
        # OMR sometimes writes `<divisions>` after `<time>`; appending ours to the end of a bar that
        # reused the same value wrote it in every bar, in the wrong XSD position.
        measures = (
            '<measure number="1"><attributes><time><beats>4</beats><beat-type>4</beat-type></time>'
            "<divisions>4</divisions></attributes>"
            '<note><pitch><step>C</step><octave>4</octave></pitch>'
            '<duration>16</duration><voice>1</voice></note></measure>'
            '<measure number="2"><note><pitch><step>D</step><octave>4</octave></pitch>'
            '<duration>16</duration><voice>1</voice></note></measure>'
        )
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(self.PAGE.format(measures=measures), encoding="utf-8")
            merged = merge_pages([page])
        first, second = merged.document.measures()
        attributes = first.find("attributes")
        self.assertEqual([child.tag for child in attributes], ["divisions", "time"])
        self.assertEqual(second.find("attributes"), None, "a bar without <attributes> gained one")
        self.assertEqual(len(list(merged.document.root.iter("divisions"))), 1)

    def test_a_later_divisions_declaration_is_rewritten_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "page1.musicxml"
            second = Path(tmp) / "page2.musicxml"
            body = (
                '<measure number="1"><attributes><divisions>{divisions}</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>C</step><octave>4</octave></pitch>'
                '<duration>{duration}</duration><voice>1</voice></note></measure>'
            )
            first.write_text(
                self.PAGE.format(measures=body.format(divisions=4, duration=16)), encoding="utf-8"
            )
            second.write_text(
                self.PAGE.format(measures=body.format(divisions=8, duration=32)), encoding="utf-8"
            )
            merged = merge_pages([first, second])
        declarations = [measure.find("attributes/divisions") for measure in merged.document.measures()]
        self.assertEqual([element.text for element in declarations], ["8", "8"])
        for measure in merged.document.measures():
            attributes = measure.find("attributes")
            self.assertEqual(list(attributes)[0].tag, "divisions")

    def test_pages_are_loaded_in_numeric_order(self):
        # `score_p10.musicxml` sorts between p1 and p2 lexicographically; the merged score must
        # follow the page numbers (AGENTS.md, "MuseScore 多页导出排序").
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for page_number, step in ((1, "C"), (2, "D"), (10, "E")):
                body = (
                    '<measure number="1"><attributes><divisions>4</divisions>'
                    "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                    f'<note><pitch><step>{step}</step><octave>4</octave></pitch>'
                    "<duration>16</duration><voice>1</voice></note></measure>"
                )
                (work / f"score_p{page_number}.musicxml").write_text(
                    self.PAGE.format(measures=body), encoding="utf-8"
                )
            merged = load_pages(work)
            ranges = page_measure_ranges(work)
        self.assertEqual(merged.measure_counts, [1, 1, 1])
        steps = [
            measure.findtext("note/pitch/step") for measure in merged.document.measures()
        ]
        self.assertEqual(steps, ["C", "D", "E"])
        # The excerpt ranges must follow the same order, or a page number points at the wrong
        # measures of the merged score.
        self.assertEqual([entry["file"] for entry in ranges], ["score_p1.musicxml",
                                                               "score_p2.musicxml",
                                                               "score_p10.musicxml"])
        self.assertEqual([entry["page"] for entry in ranges], [1, 2, 3])


# ------------------------------------------------------------------- 8: line words


class LineWordTest(unittest.TestCase):
    def test_gradual_words_match_whole_words_only(self):
        for text in ("rit.", "rit", "ritard.", "ritardando", "rall.", "rall", "rallentando",
                     "accel.", "string.", "smorz.", "sost.", "cal.", "lent."):
            self.assertTrue(is_gradual_word(text), text)
        for text in ("Strings", "Ritmico", "ritmico", "calm", "lentissimo", "dolce", "Vivace"):
            self.assertFalse(is_gradual_word(text), text)


# ------------------------------------------------------------------- 9: review excerpt


class ReviewExcerptDirectionTest(unittest.TestCase):
    def test_two_direction_types_report_the_tempo_once(self):
        direction = ElementTree.fromstring(
            '<direction><direction-type><words>Allegro</words></direction-type>'
            '<direction-type><dashes type="start"/></direction-type>'
            '<sound tempo="120"/></direction>'
        )
        items = _describe_direction(direction)
        self.assertEqual(items.count("tempo:120"), 1)
        self.assertIn("words:Allegro", items)

    def test_a_sound_only_direction_reports_its_tempo(self):
        direction = ElementTree.fromstring('<direction><sound tempo="96"/></direction>')
        self.assertEqual(_describe_direction(direction), ["tempo:96"])


# ------------------------------------------------------------------- 10: measure rests


class MeasureRestShapeTest(unittest.TestCase):
    def test_a_three_four_measure_rest_has_no_type(self):
        # MuseScore exports a whole-bar rest as `<rest measure="yes"/><duration>` with no <type>;
        # `<type>whole</type>` claimed four beats for a three-beat rest.
        measures = (
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>3</beats><beat-type>4</beat-type></time></attributes>"
            '<note><pitch><step>C</step><octave>5</octave></pitch>'
            '<duration>12</duration><voice>1</voice><staff>1</staff></note></measure>'
            '<measure number="2"><note><pitch><step>C</step><octave>3</octave></pitch>'
            '<duration>12</duration><voice>1</voice><staff>2</staff></note></measure>'
        )
        doc = Document(ElementTree.fromstring(PART_XML.format(measures=measures)))
        PAD_EMPTY_STAVES.run(doc, Context())
        rests = [
            note
            for note in doc.measures()[0].iter("note")
            if note.find("rest") is not None
            and note.find("rest").get("measure") == "yes"
        ]
        self.assertEqual(len(rests), 1)
        rest = rests[0]
        self.assertIsNone(rest.find("type"), "<type> disagrees with the metre")
        self.assertEqual(rest.findtext("duration"), "12")
        self.assertEqual(rest.findtext("staff"), "2")


if __name__ == "__main__":
    unittest.main()

