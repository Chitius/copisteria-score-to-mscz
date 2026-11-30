"""Batch 3-X1: the structural passes must respect pickup bars, staves and MusicXML order.

Every case here failed before the fix it covers:

* :class:`PadEmptyStavesPickupMeterTest` -- a 3/4 or 6/8 anacrusis made the rest of the score pad
  measure rests with the 4/4 default.
* :class:`MarkPickupStructureTest` -- moving a hand-written pickup to the bar end dropped the whole
  ``<attributes>`` (and every other non-rest element) of a silent staff, and removed interior rests.
* :class:`VoiceLayersStructureTest` / :class:`MergeStaffVoicesStructureTest` -- the rebuilds put
  ``<barline location="right">`` first, dropped grace notes, assumed a full-bar backup behind an
  overfull voice, stretched an implicit pickup to the printed metre, and wrote a mixed staff/segment
  twice.

The read-only verifier set is exercised on the repaired document in every test (same source as
``tests/test_pass_sanity.py``), so a rebuild that introduced a ``negative-cursor``/``orphan-chord``
finding fails here too.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from xml.etree import ElementTree

try:
    from lxml import etree
except ImportError:  # pragma: no cover - optional dependency
    etree = None

from scorepipe.core.document import Document
from scorepipe.core.invariants import VERIFIERS
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_empty_staves import PAD_EMPTY_STAVES
from scorepipe.passes.xml_layers import REBUILD_VOICE_LAYERS
from scorepipe.passes.xml_pickup import MARK_PICKUP
from scorepipe.passes.xml_voice_merge import MERGE_STAFF_VOICES

SCHEMA = Path(__file__).parent / "fixtures" / "musicxml" / "sanity_schema.xsd"

SCORE = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""

FOUR_FOUR = "<time><beats>4</beats><beat-type>4</beat-type></time>"
RIGHT_BARLINE = '<barline location="right"><bar-style>light-heavy</bar-style></barline>'


def build(measures: str) -> Document:
    return Document(ElementTree.fromstring(SCORE.format(measures=measures)))


def verifier_findings(document: Document) -> list[str]:
    """Run every read-only verifier (what ``tests/test_pass_sanity.py`` gates on)."""
    context = Context()
    findings: list[str] = []
    for verifier in VERIFIERS:
        for violation in verifier(document, context):
            findings.append(f"{violation.code}@{violation.measure}: {violation.detail}")
    return findings


def codes(findings: list[str]) -> set[str]:
    return {finding.split("@", 1)[0] for finding in findings}


def assert_schema_valid(test: unittest.TestCase, document: Document) -> None:
    if etree is None:  # pragma: no cover - optional dependency
        return
    schema = etree.XMLSchema(etree.parse(str(SCHEMA)))
    tree = etree.fromstring(ElementTree.tostring(document.root))
    test.assertTrue(schema.validate(tree), schema.error_log)


def note(step: str, octave: int, duration: int, *, voice: str = "1", staff: str = "1") -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><staff>{staff}</staff></note>"
    )


def chord(step: str, octave: int, duration: int, *, voice: str = "1", staff: str = "1") -> str:
    return (
        f"<note><chord/><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><staff>{staff}</staff></note>"
    )


def grace(step: str, octave: int, *, voice: str = "1", staff: str = "1") -> str:
    # A grace note has no <duration>: it never advances the cursor.
    return (
        f"<note><grace/><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<voice>{voice}</voice><type>16th</type><staff>{staff}</staff></note>"
    )


def attributes(divisions: int, time: str = FOUR_FOUR, extra: str = "") -> str:
    return f"<attributes><divisions>{divisions}</divisions>{time}{extra}</attributes>"


def measure(number: int, body: str, *, implicit: bool = False) -> str:
    implicit_attribute = ' implicit="yes"' if implicit else ""
    return f'<measure number="{number}"{implicit_attribute}>{body}</measure>'


class PadEmptyStavesPickupMeterTest(unittest.TestCase):
    def test_three_four_pickup_pads_the_declared_metre(self):
        measures = (
            measure(1, attributes(4, "<time><beats>3</beats><beat-type>4</beat-type></time>")
                    + note("C", 4, 8), implicit=True)
            + measure(2, note("D", 4, 12) + RIGHT_BARLINE)
            + measure(3, note("E", 4, 12) + "<backup><duration>12</duration></backup>"
                      + note("A", 3, 12, staff="2"))
        )
        document = build(measures)
        PAD_EMPTY_STAVES.run(document, Context())

        second = document.measures()[1]
        padded = [event for event in document.events(second) if event.staff == "2"]
        self.assertEqual(len(padded), 1, "staff 2 was not given a measure rest")
        self.assertEqual(padded[0].element.findtext("duration"), "12", "3/4 bar padded as 4/4")
        self.assertEqual(padded[0].duration, 3.0)
        self.assertEqual(padded[0].element.find("rest").get("measure"), "yes")
        self.assertEqual([child.tag for child in second][-1], "barline")
        self.assertEqual(verifier_findings(document), [])
        # The anacrusis itself is still never padded.
        self.assertEqual(
            [event for event in document.events(document.measures()[0]) if event.staff == "2"], []
        )

    def test_six_eight_pickup_pads_the_declared_metre(self):
        measures = (
            measure(1, attributes(6, "<time><beats>6</beats><beat-type>8</beat-type></time>")
                    + note("C", 4, 12), implicit=True)
            + measure(2, note("D", 4, 18))
            + measure(3, note("E", 4, 18) + "<backup><duration>18</duration></backup>"
                      + note("A", 3, 18, staff="2"))
        )
        document = build(measures)
        PAD_EMPTY_STAVES.run(document, Context())

        padded = [event for event in document.events(document.measures()[1]) if event.staff == "2"]
        self.assertEqual(len(padded), 1)
        self.assertEqual(padded[0].element.findtext("duration"), "18", "6/8 bar padded as 4/4")
        self.assertEqual(padded[0].duration, 3.0)
        self.assertEqual(verifier_findings(document), [])


class MarkPickupStructureTest(unittest.TestCase):
    PICKUP = (
        '<direction placement="below"><direction-type><dynamics><f/></dynamics></direction-type>'
        "<staff>1</staff></direction>"
        "<harmony><root><root-step>C</root-step></root></harmony>"
        '<note><rest measure="yes"/><duration>16</duration><voice>1</voice><staff>1</staff></note>'
        "<backup><duration>16</duration></backup>"
        + note("E", 2, 8, staff="2")
    )

    def test_attributes_and_barline_survive_a_silent_first_staff(self):
        measures = (
            measure(
                1,
                "<attributes><divisions>4</divisions>"
                "<key><fifths>2</fifths></key>"
                + FOUR_FOUR
                + "<clef><sign>G</sign><line>2</line></clef></attributes>"
                + '<barline location="left"><bar-style>heavy-light</bar-style></barline>'
                + self.PICKUP
                + RIGHT_BARLINE,
            )
            + measure(2, note("D", 4, 16))
        )
        document = build(measures)
        MARK_PICKUP.run(document, Context())

        first = document.measures()[0]
        header = first.find("attributes")
        self.assertIsNotNone(header, "the whole <attributes> was dropped with the silent staff")
        self.assertEqual(
            [child.tag for child in header], ["divisions", "key", "time", "clef"]
        )
        self.assertEqual(first[-1].tag, "barline", "the right barline must stay last")
        self.assertEqual(first[-1].get("location"), "right")
        left = [
            index
            for index, child in enumerate(first)
            if child.tag == "barline" and child.get("location") == "left"
        ]
        self.assertEqual(len(left), 1, "the left barline was written twice or dropped")
        self.assertLess(left[0], [child.tag for child in first].index("note"))
        self.assertIsNotNone(first.find("direction"), "the direction of the silent staff was lost")
        self.assertEqual(
            len(first.findall("harmony")), 1, "the chord symbol of the silent staff was deleted"
        )
        # The pickup note now sits at the end of the bar, and the direction keeps its beat with it.
        events = document.events(first)
        self.assertEqual([(event.staff, event.onset) for event in events], [("2", 2.0)])
        self.assertEqual(first.find("direction").findtext("offset"), "8")
        self.assertEqual(verifier_findings(document), [])

    def test_interior_rest_is_kept_and_the_shift_is_shared(self):
        body = (
            attributes(4)
            + note("C", 4, 4)
            + '<note><rest/><duration>4</duration><voice>1</voice><staff>1</staff></note>'
            + note("D", 4, 4)
            + '<note><rest/><duration>4</duration><voice>1</voice><staff>1</staff></note>'
        )
        measures = measure(1, body) + measure(2, note("E", 4, 16))
        document = build(measures)
        MARK_PICKUP.run(document, Context())

        events = [(event.rest, event.onset) for event in document.events(document.measures()[0])]
        self.assertEqual(
            events,
            [(False, 1.0), (True, 2.0), (False, 3.0)],
            "the interior rest was removed and the following note pulled left",
        )
        self.assertEqual(verifier_findings(document), [])


class VoiceLayersStructureTest(unittest.TestCase):
    FRAGMENT = (
        note("C", 4, 16)
        + chord("E", 4, 16)
        + "<backup><duration>16</duration></backup>"
        + note("F", 5, 6)
    )

    def test_right_barline_stays_last_and_left_barline_leads(self):
        body = (
            attributes(4)
            + '<barline location="left"><bar-style>heavy-light</bar-style></barline>'
            + self.FRAGMENT
            + RIGHT_BARLINE
        )
        document = build(measure(1, body) + measure(2, note("G", 4, 16)))
        self.assertEqual(REBUILD_VOICE_LAYERS.run(document, Context()).changed, 1)

        children = list(document.measures()[0])
        tags = [child.tag for child in children]
        self.assertEqual(tags[-1], "barline", "the rebuilt measure put the right barline first")
        self.assertEqual(children[-1].get("location"), "right")
        left = [
            index
            for index, child in enumerate(children)
            if child.tag == "barline" and child.get("location") == "left"
        ]
        self.assertTrue(left and left[0] < tags.index("note"))
        self.assertEqual(verifier_findings(document), [])

    def test_grace_notes_stay_in_front_of_their_host(self):
        body = attributes(4) + grace("D", 5) + self.FRAGMENT + RIGHT_BARLINE
        document = build(measure(1, body) + measure(2, note("G", 4, 16)))
        self.assertEqual(REBUILD_VOICE_LAYERS.run(document, Context()).changed, 1)

        children = list(document.measures()[0])
        self.assertEqual(len(list(document.measures()[0].iter("grace"))), 1, "the grace was dropped")
        index = next(
            position for position, child in enumerate(children) if child.find("grace") is not None
        )
        host = children[index + 1]
        self.assertEqual(host.findtext("pitch/step"), "C")
        self.assertIsNone(host.find("grace"))
        self.assertEqual(verifier_findings(document), [])

    def test_backup_after_an_overfull_layer_matches_its_advance(self):
        body = (
            attributes(4)
            + note("C", 4, 20)
            + "<backup><duration>20</duration></backup>"
            + note("E", 4, 8, voice="2")
            + "<backup><duration>4</duration></backup>"
            + note("F", 4, 4, voice="2")
        )
        document = build(measure(1, body))
        before = codes(verifier_findings(document))
        self.assertEqual(REBUILD_VOICE_LAYERS.run(document, Context()).changed, 1)

        events = document.events(document.measures()[0])
        short = next(event for event in events if event.element.findtext("pitch/step") == "F")
        self.assertEqual(short.onset, 1.0, "a hard-coded full-bar backup moved this note")
        after = codes(verifier_findings(document))
        self.assertEqual(after - before, set(), "the rebuild introduced a new verifier finding")
        self.assertNotIn("negative-cursor", after)
        self.assertNotIn("orphan-chord", after)

    def test_implicit_pickup_is_not_stretched_to_a_full_bar(self):
        body = (
            attributes(4)
            + note("C", 4, 8)
            + "<backup><duration>8</duration></backup>"
            + note("E", 4, 8, voice="2")
            + "<backup><duration>8</duration></backup>"
            + note("F", 4, 8, voice="2")
        )
        document = build(measure(1, body, implicit=True))
        self.assertEqual(REBUILD_VOICE_LAYERS.run(document, Context()).changed, 1)

        events = document.events(document.measures()[0])
        self.assertEqual(max(event.end for event in events), 2.0, "the pickup was stretched")
        self.assertEqual([event for event in events if event.rest], [])
        self.assertEqual(document.measures()[0].get("implicit"), "yes")
        self.assertEqual(verifier_findings(document), [])


class MergeStaffVoicesStructureTest(unittest.TestCase):
    TWO_VOICES = (
        note("C", 4, 16)
        + "<backup><duration>16</duration></backup>"
        + "<forward><duration>8</duration></forward>"
        + note("D", 4, 8, voice="2")
    )

    def test_right_barline_stays_last(self):
        document = build(measure(1, attributes(4) + self.TWO_VOICES + RIGHT_BARLINE))
        self.assertEqual(MERGE_STAFF_VOICES.run(document, Context()).changed, 1)

        children = list(document.measures()[0])
        self.assertEqual(children[-1].tag, "barline", "the merged measure put the barline first")
        self.assertEqual(children[-1].get("location"), "right")
        self.assertEqual(verifier_findings(document), [])

    def test_barline_without_a_location_is_still_last(self):
        # MusicXML's default barline location is "right"; it must not be hoisted to the front.
        document = build(
            measure(
                1,
                attributes(4)
                + self.TWO_VOICES
                + "<barline><bar-style>light-heavy</bar-style></barline>",
            )
        )
        self.assertEqual(MERGE_STAFF_VOICES.run(document, Context()).changed, 1)
        self.assertEqual(list(document.measures()[0])[-1].tag, "barline")

    def test_grace_notes_survive_the_merge(self):
        body = (
            attributes(4)
            + note("C", 4, 16)
            + "<backup><duration>16</duration></backup>"
            + grace("D", 5)
            + "<forward><duration>8</duration></forward>"
            + note("E", 4, 8, voice="2")
        )
        document = build(measure(1, body))
        self.assertEqual(MERGE_STAFF_VOICES.run(document, Context()).changed, 1)

        children = list(document.measures()[0])
        self.assertEqual(len(list(document.measures()[0].iter("grace"))), 1, "the grace was dropped")
        index = next(
            position for position, child in enumerate(children) if child.find("grace") is not None
        )
        self.assertEqual(children[index + 1].findtext("pitch/step"), "C")
        self.assertEqual(verifier_findings(document), [])

    def test_implicit_pickup_is_not_stretched_to_a_full_bar(self):
        body = (
            attributes(4)
            + note("C", 4, 8)
            + "<backup><duration>8</duration></backup>"
            + note("E", 4, 8, voice="2")
        )
        document = build(measure(1, body, implicit=True))
        self.assertEqual(MERGE_STAFF_VOICES.run(document, Context()).changed, 1)

        events = document.events(document.measures()[0])
        self.assertEqual({event.voice for event in events}, {"1"})
        self.assertEqual(max(event.end for event in events), 2.0, "the pickup was stretched")
        self.assertEqual([event for event in events if event.rest], [])
        self.assertEqual(verifier_findings(document), [])

    def test_a_mixed_segment_does_not_write_a_note_twice(self):
        # staff 1 has two voices, and the second segment holds staff 1's voice 2 note followed by
        # staff 2's note: the rebuild used to keep that segment whole *and* rebuild the staff, so
        # the voice-2 note was written twice.
        body = (
            attributes(4)
            + note("C", 4, 16)
            + "<backup><duration>16</duration></backup>"
            + note("D", 4, 8, voice="2")
            + note("G", 3, 8, staff="2")
        )
        document = build(measure(1, body))
        self.assertEqual(MERGE_STAFF_VOICES.run(document, Context()).changed, 1)

        events = document.events(document.measures()[0])
        self.assertEqual(
            len([event for event in events if event.element.findtext("pitch/step") == "D"]), 1
        )
        bass = [event for event in events if event.staff == "2"]
        self.assertEqual(len(bass), 1)
        self.assertEqual(bass[0].onset, 2.0, "the other staff's note moved")
        self.assertEqual(verifier_findings(document), [])


class RepairedScoreSchemaTest(unittest.TestCase):
    def test_structural_passes_keep_the_file_schema_valid(self):
        # A 3/4 anacrusis, a fragmented bar, a two-voice bar, and a bar with a silent staff: the
        # four passes rebuild all of them, and MusicXML requires the result to stay schema-valid
        # (right barline last, attributes before notes, chord members attached).
        measures = (
            measure(
                1,
                "<attributes><divisions>4</divisions><key><fifths>1</fifths></key>"
                "<time><beats>3</beats><beat-type>4</beat-type></time><staves>2</staves>"
                "<clef><sign>G</sign><line>2</line></clef></attributes>"
                + grace("D", 5)
                + note("C", 4, 8)
                + "<backup><duration>8</duration></backup>"
                + note("A", 3, 8, staff="2"),
                implicit=True,
            )
            + measure(
                2,
                attributes(4, "")
                + grace("F", 5)
                + note("C", 4, 4)
                + note("D", 4, 4)
                + note("E", 4, 4)
                + "<backup><duration>12</duration></backup>"
                + note("A", 3, 12, voice="2")
                + "<backup><duration>4</duration></backup>"
                + note("B", 3, 4, voice="2")
                + RIGHT_BARLINE,
            )
            + measure(
                3,
                note("C", 4, 4)
                + note("D", 4, 4)
                + note("E", 4, 4)
                + "<backup><duration>12</duration></backup>"
                + note("A", 3, 12, voice="2")
                + RIGHT_BARLINE,
            )
            + measure(4, note("G", 3, 12, staff="2") + RIGHT_BARLINE)
        )
        document = build(measures)
        for pass_object in (
            MARK_PICKUP,
            PAD_EMPTY_STAVES,
            REBUILD_VOICE_LAYERS,
            MERGE_STAFF_VOICES,
        ):
            pass_object.run(document, Context())

        for measure_element in document.measures():
            children = list(measure_element)
            right = [
                index
                for index, child in enumerate(children)
                if child.tag == "barline" and child.get("location", "right") == "right"
            ]
            if right:
                self.assertEqual(right[-1], len(children) - 1, "a right barline is not last")
        assert_schema_valid(self, document)
        self.assertEqual(verifier_findings(document), [])


if __name__ == "__main__":
    unittest.main()
