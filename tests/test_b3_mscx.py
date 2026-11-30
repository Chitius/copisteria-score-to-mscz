"""Regression tests for batch 3-M: the ``.mscx`` engine and the display passes (issues 13-16).

Every fixture is a string constant and carries a ``<Part>`` prefix, because a real MuseScore
``.mscx`` starts with the instrument-metadata ``<Part>`` block before the score staves.  MuseScore
4.6.5 writes that block as ``<Part id="1"><Staff>`` (no ``id`` on the staff node) while the
MuseScore 3 dialect writes ``<Part><Staff id="1">``; both shapes are covered here because the
second one is what makes "walk ``root.iter('Staff')``" fail silently.
"""

from __future__ import annotations

import unittest
from fractions import Fraction
from xml.etree import ElementTree

from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.mscx_invariants import iter_measures_with_meter
from scorepipe.core.musescore_ticks import element_ticks, element_written, voice_timeline
from scorepipe.core.pass_base import Context
from scorepipe.passes.mscx_canonical import canonicalize
from scorepipe.passes.mscx_display import (
    DropSecondaryVoiceRests,
    HidePickupLeadingRest,
    compact_secondary_padding,
)
from scorepipe.passes.mscx_fragments import SplitChordFragments
from scorepipe.passes.mscx_truncate import normalize_explicit_durations

# MuseScore 3 dialect: the <Part> staff nodes carry the same ids as the score staves.
PART_WITH_IDS = """
    <Part id="1">
      <Staff id="1">
        <StaffType group="pitched"><name>stdNormal</name></StaffType>
        <barLineSpan>1</barLineSpan>
      </Staff>
      <trackName>Piano</trackName>
    </Part>
"""

# MuseScore 4.6.5 shape (rendered by the local MuseScore 4.6.5): no id on the <Part> staff.
PART_WITHOUT_IDS = """
    <Part id="1">
      <Staff>
        <StaffType group="pitched"><name>stdNormal</name></StaffType>
        <barLineSpan>1</barLineSpan>
      </Staff>
      <trackName>Piano</trackName>
    </Part>
"""


def document(staves: str, part: str = "") -> MsxcDocument:
    return MsxcDocument(
        ElementTree.fromstring(
            f"<museScore version='4.60'><Score>{part}{staves}</Score></museScore>"
        )
    )


def chord(kind: str = "quarter", pitch: int = 60, extra: str = "") -> str:
    return (
        f"<Chord>{extra}<durationType>{kind}</durationType>"
        f"<Note><pitch>{pitch}</pitch></Note></Chord>"
    )


def measure_rest(time_signature: str, duration: str | None = None) -> str:
    beats, unit = time_signature.split("/")
    explicit = f"<duration>{duration}</duration>" if duration is not None else ""
    return (
        "<Measure><TimeSig>"
        f"<sigN>{beats}</sigN><sigD>{unit}</sigD></TimeSig>"
        "<voice><Rest><durationType>measure</durationType>"
        f"{explicit}</Rest></voice></Measure>"
    )


def meters(doc: MsxcDocument) -> dict[tuple[str, int], Fraction]:
    return {
        (staff.get("id") or "?", index): meter
        for staff, index, _measure, meter in iter_measures_with_meter(doc)
    }


class MeterInheritanceTest(unittest.TestCase):
    """Issue 13: a staff that once wrote a signature must still follow the top staff."""

    @staticmethod
    def _six_measures(second_staff_m5: str = "") -> MsxcDocument:
        # m1..m4 in 4/4, m5..m6 in 3/4 declared on the top staff only.
        four_four = "<TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
        three_four = "<TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>"
        return document(
            "<Staff id='1'>"
            f"<Measure>{four_four}<voice>{chord('whole')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure>"
            f"<Measure>{three_four}<voice>{chord('half')}{chord()}</voice></Measure>"
            f"<Measure><voice>{chord('half')}{chord()}</voice></Measure>"
            "</Staff>"
            "<Staff id='2'>"
            f"<Measure>{four_four}<voice>{chord('whole')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure>"
            f"<Measure>{second_staff_m5}<voice>{chord('half')}{chord()}</voice></Measure>"
            f"<Measure><voice>{chord('half')}{chord()}</voice></Measure>"
            "</Staff>",
            part=PART_WITH_IDS,
        )

    def test_a_lower_staff_written_once_in_m1_follows_the_top_staff_change(self):
        # staff 2 wrote 4/4 in m1; only staff 1 declares 3/4 in m5.
        found = meters(self._six_measures())
        for index in (1, 2, 3, 4):
            self.assertEqual(found[("1", index)], Fraction(4, 4), f"staff 1 m{index}")
            self.assertEqual(found[("2", index)], Fraction(4, 4), f"staff 2 m{index}")
        self.assertEqual(found[("1", 5)], Fraction(3, 4))
        self.assertEqual(
            found[("2", 5)],
            Fraction(3, 4),
            "a stale 4/4 on the lower staff must not survive the top staff's change",
        )
        self.assertEqual(found[("1", 6)], Fraction(3, 4))
        self.assertEqual(found[("2", 6)], Fraction(3, 4))

    def test_an_own_signature_at_the_change_measure_wins(self):
        own = "<TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>"
        found = meters(self._six_measures(own))
        self.assertEqual(found[("2", 5)], Fraction(3, 4))
        self.assertEqual(found[("2", 6)], Fraction(3, 4))

    def test_a_genuinely_local_signature_is_not_overwritten(self):
        local = "<TimeSig><sigN>2</sigN><sigD>4</sigD></TimeSig>"
        found = meters(self._six_measures(local))
        self.assertEqual(found[("1", 5)], Fraction(3, 4))
        self.assertEqual(
            found[("2", 5)],
            Fraction(2, 4),
            "a lower staff that declares its own metre in m5 keeps it",
        )
        self.assertEqual(found[("2", 6)], Fraction(2, 4))

    def test_compact_padding_measures_a_lower_staff_bar_with_the_inherited_metre(self):
        # The old hand-rolled `meters.get(id(staff), Fraction(1))` table fell back to 4/4 for
        # every staff without its own <TimeSig>, so this padding measure rest was converted to a
        # whole-note location (1/1) inside a 3/4 bar and every later onset in the voice shifted.
        doc = document(
            "<Staff id='1'><Measure><TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>"
            f"<voice>{chord('half')}{chord()}</voice></Measure></Staff>"
            "<Staff id='2'><Measure>"
            f"<voice>{chord('half')}{chord()}</voice>"
            "<voice><Rest><padding>1</padding><durationType>measure</durationType></Rest>"
            f"{chord('quarter', pitch=67)}</voice>"
            "</Measure></Staff>",
            part=PART_WITH_IDS,
        )
        self.assertEqual(compact_secondary_padding(doc), 1)
        secondary = doc.staves()[1].findall("Measure")[0].findall("voice")[1]
        self.assertEqual(secondary.find("location/fractions").text, "3/4")
        self.assertEqual(secondary.findall("Rest"), [])

    def test_drop_secondary_voice_rests_reads_the_shared_metre(self):
        # The pass only consults the metre for measure rests, and it skips those without an
        # explicit <duration>; this fixture keeps it honest on a score whose signature is printed
        # on the top staff only.
        doc = document(
            "<Staff id='1'><Measure><TimeSig><sigN>3</sigN><sigD>4</sigD></TimeSig>"
            f"<voice>{chord('half')}{chord()}</voice></Measure>"
            f"<Measure><voice>{chord('half')}{chord()}</voice></Measure></Staff>"
            "<Staff id='2'><Measure>"
            f"<voice>{chord('half')}{chord()}</voice></Measure>"
            f"<Measure><voice>{chord('half')}{chord()}</voice>"
            "<voice><Rest><durationType>quarter</durationType></Rest>"
            f"{chord('quarter', pitch=67)}{chord('quarter', pitch=69)}</voice>"
            "</Measure></Staff>",
            part=PART_WITH_IDS,
        )
        changed = DropSecondaryVoiceRests().run(doc, Context()).changed
        self.assertEqual(changed, 1)
        secondary = doc.staves()[1].findall("Measure")[1].findall("voice")[1]
        self.assertEqual(secondary.find("location/fractions").text, "1/4")
        self.assertEqual(secondary.findall("Rest"), [])


class PartMetadataTest(unittest.TestCase):
    """Issue 14: the display passes must not stop on the ``<Part><Staff>`` metadata node."""

    @staticmethod
    def _pickup(part: str) -> MsxcDocument:
        return document(
            "<Staff id='1'><Measure><TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
            "<voice><Rest><durationType>half</durationType></Rest>"
            f"{chord('half')}</voice></Measure>"
            f"<Measure><voice>{chord('whole')}</voice></Measure></Staff>",
            part=part,
        )

    def test_hide_pickup_leading_rest_runs_behind_part_metadata(self):
        doc = self._pickup(PART_WITH_IDS)
        result = HidePickupLeadingRest().run(doc, Context())
        self.assertEqual(result.changed, 1, "the pickup rest was never reached")
        rest = doc.staves()[0].findall("Measure")[0].find("voice/Rest")
        self.assertIsNotNone(rest.find("pickupPadding"))
        self.assertEqual(rest.findtext("visible"), "0")

    def test_hide_pickup_leading_rest_runs_with_the_musescore4_part_shape(self):
        doc = self._pickup(PART_WITHOUT_IDS)
        result = HidePickupLeadingRest().run(doc, Context())
        self.assertEqual(result.changed, 1)
        rest = doc.staves()[0].findall("Measure")[0].find("voice/Rest")
        self.assertEqual(rest.findtext("visible"), "0")

    def test_adding_pickup_padding_to_a_hidden_rest_reports_a_change(self):
        from scorepipe.core.pass_base import Phase
        from scorepipe.core.pipeline import run_phase

        doc = self._pickup(PART_WITH_IDS)
        rest = doc.staves()[0].find("Measure/voice/Rest")
        rest.insert(0, ElementTree.fromstring("<visible>0</visible>"))
        before = doc.state_hash()
        trace = []
        report = run_phase(doc, [HidePickupLeadingRest()], Context(), Phase.DISPLAY, trace=trace)
        after = doc.state_hash()

        self.assertEqual(report.changes, 1)
        self.assertNotEqual(before, after)
        self.assertIsNotNone(rest.find("pickupPadding"))
        self.assertEqual(rest.findtext("visible"), "0")
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0].round, 1)
        self.assertEqual(trace[0].changed, 1)
        self.assertEqual(trace[0].hash_before, before[:12])
        self.assertEqual(trace[0].hash_after, after[:12])

        second = HidePickupLeadingRest().run(doc, Context())
        self.assertEqual(second.changed, 0)
        self.assertEqual(doc.state_hash(), after)

    @staticmethod
    def _fragmented(part: str) -> MsxcDocument:
        return document(
            "<Staff id='1'><Measure><voice>"
            "<Chord><durationType>whole</durationType>"
            "<Note><pitch>60</pitch><tpc>14</tpc></Note>"
            "<Note><pitch>89</pitch><tpc>13</tpc></Note>"
            "</Chord></voice></Measure></Staff>",
            part=part,
        )

    FRAGMENTS = [{"measure": 1, "staff": "1", "pitch": 89, "onset": 0.0, "duration": 1.5}]

    def test_split_chord_fragments_runs_behind_part_metadata(self):
        doc = self._fragmented(PART_WITH_IDS)
        result = SplitChordFragments().run(
            doc, Context(options={"chord_fragments": self.FRAGMENTS})
        )
        self.assertEqual(result.changed, 1, "the fragment was never applied")
        voices = doc.staves()[0].findall("Measure")[0].findall("voice")
        self.assertEqual(len(voices), 2)
        self.assertEqual([int(note.findtext("pitch")) for note in voices[1].iter("Note")], [89])

    def test_split_chord_fragments_runs_with_the_musescore4_part_shape(self):
        doc = self._fragmented(PART_WITHOUT_IDS)
        result = SplitChordFragments().run(
            doc, Context(options={"chord_fragments": self.FRAGMENTS})
        )
        self.assertEqual(result.changed, 1)


class MeasureRestSurvivesNormalizationTest(unittest.TestCase):
    """Issue 15: ``<durationType>measure</durationType>`` is MuseScore's standard spelling."""

    def _normalized(self, time_signature: str) -> tuple[MsxcDocument, bytes]:
        doc = document(
            "<Staff id='1'>" + measure_rest(time_signature, time_signature) + "</Staff>",
            part=PART_WITH_IDS,
        )
        rest = doc.staves()[0].find("Measure/voice/Rest")
        before = ElementTree.tostring(rest)
        normalize_explicit_durations(doc)
        return doc, before

    def test_a_three_four_measure_rest_stays_a_measure_rest(self):
        doc, before = self._normalized("3/4")
        rest = doc.staves()[0].find("Measure/voice/Rest")
        self.assertEqual(
            rest.findtext("durationType"),
            "measure",
            "3/4 was rewritten as a dotted half rest",
        )
        self.assertEqual(rest.findtext("duration"), "3/4")
        self.assertIsNone(rest.find("dots"))
        self.assertEqual(ElementTree.tostring(rest), before)

    def test_a_five_four_measure_rest_keeps_its_duration_type(self):
        doc, before = self._normalized("5/4")
        rest = doc.staves()[0].find("Measure/voice/Rest")
        self.assertEqual(
            rest.findtext("durationType"),
            "measure",
            "an unrepresentable bar length must not strip the durationType",
        )
        self.assertEqual(rest.findtext("duration"), "5/4")
        self.assertEqual(ElementTree.tostring(rest), before)


class MeasureRestNeedsAMetreTest(unittest.TestCase):
    """Issue 16: ``element_written`` must not fabricate one beat for a whole-measure rest."""

    def test_without_a_metre_the_length_is_unknown(self):
        rest = ElementTree.fromstring("<Rest><durationType>measure</durationType></Rest>")
        self.assertIsNone(element_written(rest))
        self.assertEqual(element_ticks(rest), -1)

    def test_with_a_metre_the_length_is_the_bar(self):
        rest = ElementTree.fromstring("<Rest><durationType>measure</durationType></Rest>")
        self.assertEqual(element_written(rest, Fraction(3, 4)), Fraction(3, 4))
        self.assertEqual(element_ticks(rest, Fraction(3, 4)), 1440)
        self.assertEqual(element_written(rest, Fraction(5, 4)), Fraction(5, 4))
        self.assertEqual(element_ticks(rest, Fraction(5, 4)), 2400)

    def test_an_explicit_duration_still_wins(self):
        rest = ElementTree.fromstring(
            "<Rest><durationType>measure</durationType><duration>1/2</duration></Rest>"
        )
        self.assertEqual(element_written(rest), Fraction(1, 2))
        self.assertEqual(element_written(rest, Fraction(3, 4)), Fraction(1, 2))

    def test_canonicalize_measures_a_measure_rest_by_the_bar(self):
        # A 3/4 bar holding a measure rest plus a quarter must be trimmed, not "padded": the old
        # element_written() read the measure rest as a quarter (480 ticks) inside _trim_tail, so
        # the voice looked short and canonicalization gave up with UNRESOLVED.
        doc = document(
            "<Staff id='1'>" + measure_rest("3/4") + "</Staff>",
            part=PART_WITH_IDS,
        )
        voice = doc.staves()[0].find("Measure/voice")
        voice.append(ElementTree.fromstring(chord("quarter", pitch=67)))
        notes: list[str] = []
        canonicalize(doc, notes)
        self.assertEqual(notes, [])
        self.assertEqual(voice.findall("Chord"), [])
        self.assertEqual(
            [child.findtext("durationType") for child in voice if child.tag == "Rest"],
            ["measure"],
        )


class TupletTrimTest(unittest.TestCase):
    """Issue 16: ``_trim_tuplet`` must not eat grace chords and must trim by ``nominal``.

    ``normalize_tuplets`` retimes a tuplet before it trims one, but retiming can only express a
    written total that is a dyadic fraction of the tuplet span.  MuseScore really does write
    non-dyadic ``<duration>`` values (``8/384``, ``241/384`` in a scanned score), and those bars
    are the ones that reach the trimming path -- which is where the grace/nested bugs lived.
    """

    def test_an_overfull_tuplet_keeps_its_grace_chord(self):
        # Outer 2:5 eighth tuplet: 1/4 written target, 5/8 sounding.  Written content is 1/3
        # (a quarter plus a 1/12 chord), so retiming cannot express it and the trimmer runs.  The
        # grace chord is the last child: it consumes no time, so it can never absorb the excess.
        doc = document(
            "<Staff id='1'><Measure><TimeSig><sigN>5</sigN><sigD>8</sigD></TimeSig><voice>"
            "<Tuplet><normalNotes>5</normalNotes><actualNotes>2</actualNotes>"
            "<baseNote>eighth</baseNote></Tuplet>"
            f"{chord('quarter')}"
            "<Chord><durationType>16th</durationType><duration>1/12</duration>"
            "<Note><pitch>62</pitch></Note></Chord>"
            "<Chord><acciaccatura/><durationType>eighth</durationType>"
            "<Note><pitch>72</pitch></Note></Chord>"
            "<endTuplet/></voice></Measure></Staff>",
            part=PART_WITH_IDS,
        )
        notes: list[str] = []
        canonicalize(doc, notes)
        self.assertEqual(notes, [])
        voice = doc.staves()[0].find("Measure/voice")
        pitches = [int(note.findtext("pitch")) for note in voice.iter("Note")]
        self.assertIn(72, pitches, "the grace chord was deleted to shorten the bar")
        # MuseScore writes tuplet content as *siblings* between <Tuplet> and <endTuplet/>, so the
        # chords are direct children of the voice.
        self.assertIsNotNone(voice.find("Tuplet"))
        graces = [node for node in voice.findall("Chord") if node.find("acciaccatura") is not None]
        self.assertEqual(len(graces), 1, "the grace chord must stay inside the tuplet")
        self.assertEqual(
            [node.findtext("durationType") for node in voice.findall("Chord")],
            ["quarter", "eighth"],
            "exactly the 1/12 chord absorbs the excess",
        )
        self.assertEqual(voice_timeline(voice, Fraction(5, 8)).end, Fraction(5, 8))

    def test_a_nested_tuplet_is_removed_by_its_nominal_span(self):
        # Same outer tuplet.  Its written total is 1/3 = a 13/48 chord plus the nested 3:2 32nd
        # tuplet, which contributes its *nominal* 1/16 to the parent (voice_timeline adds
        # span.nominal when a child tuplet opens).  The excess is 1/12, so the nested tuplet
        # (written 3/32 = 0.09375 > 0.0833) fits by nominal but not by written: comparing
        # `written` left the parent overfull and the whole voice was reported UNRESOLVED.
        doc = document(
            "<Staff id='1'><Measure><TimeSig><sigN>5</sigN><sigD>8</sigD></TimeSig><voice>"
            "<Tuplet><normalNotes>5</normalNotes><actualNotes>2</actualNotes>"
            "<baseNote>eighth</baseNote></Tuplet>"
            "<Chord><durationType>quarter</durationType><duration>13/48</duration>"
            "<Note><pitch>60</pitch></Note></Chord>"
            "<Tuplet><normalNotes>2</normalNotes><actualNotes>3</actualNotes>"
            "<baseNote>32nd</baseNote></Tuplet>"
            + chord("32nd", pitch=64) * 3
            + "<endTuplet/><endTuplet/></voice></Measure></Staff>",
            part=PART_WITH_IDS,
        )
        notes: list[str] = []
        canonicalize(doc, notes)
        self.assertEqual(notes, [])
        voice = doc.staves()[0].find("Measure/voice")
        self.assertEqual(len(voice.findall("Tuplet")), 1, "the nested tuplet should be gone")
        self.assertEqual(
            [node.findtext("durationType") for node in voice.findall("Chord")],
            ["quarter"],
            "the 13/48 chord is shortened by the remaining 1/48",
        )
        self.assertEqual(voice_timeline(voice, Fraction(5, 8)).end, Fraction(5, 8))


if __name__ == "__main__":
    unittest.main()
