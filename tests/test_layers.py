from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import measure_lengths
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_pipeline
from scorepipe.passes import STRUCTURAL_PASSES

PART = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def note(step: str, octave: int, duration: int, *, chord: bool = False) -> str:
    return (
        ("<note><chord/>" if chord else "<note>")
        + f"<pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        + f"<duration>{duration}</duration><voice>1</voice></note>"
    )


def measure(number: int, body: str) -> str:
    return (
        f'<measure number="{number}">'
        "<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure>"
    )


def build(measures: str) -> Document:
    return Document(ElementTree.fromstring(PART.format(measures=measures)))


class VoiceLayersTest(unittest.TestCase):
    def test_fragments_become_clean_voices(self):
        body = (
            note("C", 4, 16)
            + note("E", 4, 16, chord=True)
            + "<backup><duration>16</duration></backup>"
            + note("F", 6, 6)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])
        first = doc.measures()[0]
        events = doc.events(first)
        self.assertEqual({event.voice for event in events}, {"1", "2"})
        short = next(event for event in events if event.element.findtext("pitch/step") == "F")
        self.assertEqual(short.duration, 1.5)
        self.assertIsNone(short.element.find("chord"))
        self.assertEqual(len([e for e in events if not e.rest and e.voice == "1"]), 2)
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_rest_overlapping_later_notes_is_rebuilt(self):
        body = (
            note("C", 4, 4)
            + note("D", 4, 4)
            + note("E", 4, 4)
            + "<note><rest/><duration>2</duration><voice>1</voice><type>eighth</type></note>"
            + "<backup><duration>1</duration></backup>"
            + note("F", 4, 1)
            + note("G", 4, 1)
            + note("A", 4, 1)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])

        events = doc.events(doc.measures()[0])
        end = 0.0
        for event in events:
            if event.chord:
                continue
            self.assertGreaterEqual(event.onset + 1e-6, end)
            end = max(end, event.end)
        self.assertEqual(end, 4.0)
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_a_printed_rest_survives_the_rebuild_instead_of_becoming_an_invisible_forward(self):
        """A rest is music: turning it into ``<forward>`` leaves a hole where the print has a rest."""
        body = (
            note("C", 4, 8)
            + "<note><rest/><duration>4</duration><voice>1</voice><type>quarter</type></note>"
            + note("D", 4, 4)
            + "<backup><duration>16</duration></backup>"
            + note("E", 3, 8)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])

        first = doc.measures()[0]
        rests = [child for child in first.findall("note") if child.find("rest") is not None]
        self.assertEqual(len(rests), 1, [child.tag for child in first])
        self.assertEqual(rests[0].findtext("duration"), "4")
        self.assertEqual(first.findall("forward"), [])
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_a_rest_keeps_its_notations_through_the_rebuild(self):
        body = (
            note("C", 4, 8)
            + "<note><rest/><notations><fermata/></notations><duration>4</duration>"
            "<voice>1</voice><type>quarter</type></note>"
            + note("D", 4, 4)
            + "<backup><duration>16</duration></backup>"
            + note("E", 3, 8)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])

        first = doc.measures()[0]
        rests = [child for child in first.findall("note") if child.find("rest") is not None]
        self.assertEqual(len(rests), 1)
        self.assertIsNotNone(rests[0].find("notations/fermata"), "the fermata was dropped")

    def test_a_rest_never_becomes_a_chord_member(self):
        """A rest and a note at the same onset are two voices, not a chord containing a rest."""
        body = (
            "<note><rest/><duration>16</duration><voice>1</voice><type>whole</type></note>"
            + "<backup><duration>16</duration></backup>"
            + note("C", 5, 16)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])

        first = doc.measures()[0]
        for child in first.findall("note"):
            if child.find("rest") is not None:
                self.assertIsNone(child.find("chord"), "a rest was turned into a chord member")
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_clean_measure_is_untouched(self):
        doc = build(measure(1, note("C", 4, 16)) + measure(2, note("G", 4, 16)))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])
        first = doc.measures()[0]
        notes = first.findall(".//note")
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].findtext("duration"), "16")

    def test_mid_measure_clef_keeps_its_beat(self):
        """A clef change halfway through a rebuilt bar still applies from its own beat."""
        body = (
            note("C", 4, 4)
            + note("E", 4, 4)
            + "<attributes><clef><sign>F</sign><line>4</line></clef></attributes>"
            + note("G", 3, 4)
            + note("A", 3, 4)
            + "<backup><duration>16</duration></backup>"
            + note("F", 2, 16)
        )
        doc = build(measure(1, body))
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])

        children = list(doc.measures()[0])
        clef_index = next(
            index
            for index, child in enumerate(children)
            if child.tag == "attributes" and child.find("clef") is not None
        )
        self.assertGreater(clef_index, 0, "a mid-bar clef must stay behind the downbeat")
        beats_before = 0.0
        for child in children[:clef_index]:
            if child.tag == "note" and child.find("chord") is None:
                beats_before += int(child.findtext("duration")) / 4
        self.assertAlmostEqual(beats_before, 2.0)

    def test_second_run_is_a_no_op(self):
        body = (
            note("C", 4, 16)
            + note("E", 4, 16, chord=True)
            + "<backup><duration>16</duration></backup>"
            + note("F", 6, 6)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        ctx = Context()
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        again = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        self.assertEqual(again.changes, 0)

    def test_mid_measure_direction_keeps_its_onset_after_rebuild(self):
        from scorepipe.core.directions import direction_onsets
        from scorepipe.passes.xml_layers import REBUILD_VOICE_LAYERS

        forte = (
            '<direction placement="below">'
            "<direction-type><dynamics><f/></dynamics></direction-type>"
            "<staff>1</staff></direction>"
        )
        piano = (
            '<direction placement="below">'
            "<direction-type><dynamics><p/></dynamics></direction-type>"
            "<staff>1</staff></direction>"
        )
        body = (
            forte
            + note("C", 4, 4)
            + piano
            + note("D", 4, 12)
            + "<backup><duration>16</duration></backup>"
            + note("F", 5, 6)
        )
        doc = build(measure(1, body) + measure(2, note("G", 4, 16)))
        result = REBUILD_VOICE_LAYERS.run(doc, Context())
        self.assertEqual(result.changed, 1)
        first = doc.measures()[0]
        onsets = direction_onsets(first)
        by_dyn = {
            list(direction.find("direction-type/dynamics"))[0].tag: (onsets[id(direction)], direction)
            for direction in first.findall("direction")
        }
        self.assertEqual(set(by_dyn), {"f", "p"})
        self.assertEqual(by_dyn["f"][0], 0)
        self.assertIsNone(by_dyn["f"][1].find("offset"))
        self.assertEqual(by_dyn["p"][0], 4)
        self.assertEqual(by_dyn["p"][1].findtext("offset"), "4")

    def test_grace_notes_do_not_split_preceding_chord(self):
        from scorepipe.core.invariants import chord_semantics
        from scorepipe.passes.xml_layers import REBUILD_VOICE_LAYERS

        grace = (
            '<note><grace/><pitch><step>{step}</step><octave>{oct}</octave></pitch>'
            "<voice>1</voice><type>16th</type><staff>1</staff></note>"
        )
        body = (
            "<forward><duration>12</duration></forward>"
            + note("E", 5, 2)
            + "<backup><duration>2</duration></backup>"
            + note("F", 5, 2)
            + grace.format(step="C", oct=6)
            + grace.format(step="E", oct=6)
            + note("C", 6, 2)
        )
        doc = build(measure(1, body))
        result = REBUILD_VOICE_LAYERS.run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(chord_semantics(doc, Context()), [])
        notes = doc.measures()[0].findall("note")
        tags = [
            "grace" if n.find("grace") is not None else ("chord" if n.find("chord") is not None else "note")
            for n in notes
        ]
        self.assertEqual(tags, ["note", "chord", "grace", "grace", "note"])

    def test_mid_measure_clef_on_second_staff_stays_at_its_onset(self):
        from scorepipe.core.measure_edit import onset_of
        from scorepipe.passes.xml_layers import REBUILD_VOICE_LAYERS

        def snote(step: str, octave: int, duration: int, *, staff: str, voice: str) -> str:
            return (
                f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
                f"<duration>{duration}</duration><voice>{voice}</voice><staff>{staff}</staff></note>"
            )

        body = (
            snote("C", 5, 8, staff="1", voice="1")
            + "<forward><duration>6</duration></forward>"
            + snote("E", 5, 2, staff="1", voice="1")
            + "<backup><duration>16</duration></backup>"
            + snote("F", 2, 10, staff="2", voice="5")
            + '<attributes><clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
            + "<forward><duration>2</duration></forward>"
            + snote("C", 4, 2, staff="2", voice="5")
            + "<backup><duration>2</duration></backup>"
            + snote("E", 4, 2, staff="2", voice="5")
            + snote("G", 4, 2, staff="2", voice="5")
            + '<attributes><clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        )
        doc = build(measure(1, body))
        result = REBUILD_VOICE_LAYERS.run(doc, Context())
        self.assertEqual(result.changed, 1)
        first = doc.measures()[0]
        positions = onset_of(first, 4.0)
        clefs = [
            (child.findtext("clef/sign"), round(positions[id(child)], 4))
            for child in first.findall("attributes")
            if child.find("clef") is not None
        ]
        self.assertEqual(clefs, [("G", 2.5), ("F", 4.0)])

    def test_chord_symbol_and_mid_bar_barline_survive_the_rebuild(self):
        """A rebuild re-emits the cursor stream; printed content between the notes is not in it.

        The classifier used to have no ``else``: ``<harmony>`` was dropped without a word and a
        ``<barline location="middle">`` was moved to the end of the measure, where MuseScore reads a
        right barline instead of a repeat.
        """
        from scorepipe.passes.xml_layers import REBUILD_VOICE_LAYERS

        body = (
            "<harmony><root><root-step>C</root-step></root><kind>major</kind><staff>1</staff></harmony>"
            + note("C", 4, 8)
            + '<barline location="middle"/>'
            + "<backup><duration>8</duration></backup>"
            + note("E", 4, 8)
        )
        doc = build(measure(1, body))
        result = REBUILD_VOICE_LAYERS.run(doc, Context())
        self.assertEqual(result.changed, 1, "the overlapping onset must trigger the rebuild")

        first = doc.measures()[0]
        harmonies = first.findall("harmony")
        self.assertEqual(len(harmonies), 1, "the rebuild dropped the printed chord symbol")
        self.assertEqual(harmonies[0].findtext("root/root-step"), "C")
        barlines = first.findall("barline")
        self.assertEqual(len(barlines), 1)
        self.assertEqual(barlines[0].get("location"), "middle")
        self.assertIsNot(
            first[-1], barlines[0], "the mid-bar barline was moved to the end of the measure"
        )
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_mid_measure_clef_splits_spanning_forward(self):
        from scorepipe.core.measure_edit import insert_at_onset, onset_of

        block = [
            ElementTree.fromstring(note("C", 4, 8)),
            ElementTree.fromstring("<forward><duration>4</duration></forward>"),
            ElementTree.fromstring(note("D", 4, 4)),
        ]
        clef = ElementTree.fromstring(
            '<attributes><clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
        )
        insert_at_onset(block, clef, 2.5, 4.0)
        wrapper = ElementTree.Element("measure")
        wrapper.extend(block)
        positions = onset_of(wrapper, 4.0)
        self.assertAlmostEqual(positions[id(clef)], 2.5)
        self.assertAlmostEqual(positions[id(block[-1])], 3.0)


if __name__ == "__main__":
    unittest.main()
