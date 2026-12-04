from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import VERIFIERS
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_pipeline
from scorepipe.passes import STRUCTURAL_PASSES
from scorepipe.passes.xml_junk_voices import DROP_JUNK_VOICES, STRIP_ORPHAN_TUPLET_MODIFIERS

PART = """<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>"""


class JunkVoicesAndOrphanTupletTest(unittest.TestCase):
    def test_m29_style_orphan_tuplet_modifier_rescues_bass_note_into_primary_voice(self):
        # Modelled on a real page: OMR put beat-0 F2 in voice 6 with a stray 3:2 time-modification
        # (no <tuplet> bracket) and left a forward(6) gap in voice 5.
        measure = (
            '<measure number="1"><attributes><divisions>12</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<forward><duration>6</duration><voice>5</voice><staff>2</staff></forward>'
            '<note><pitch><step>C</step><octave>3</octave></pitch><duration>6</duration><voice>5</voice><type>eighth</type><staff>2</staff></note>'
            '<note><pitch><step>E</step><octave>3</octave></pitch><duration>12</duration><voice>5</voice><type>quarter</type><staff>2</staff></note>'
            '<note><pitch><step>G</step><octave>3</octave></pitch><duration>24</duration><voice>5</voice><type>half</type><staff>2</staff></note>'
            "<backup><duration>48</duration></backup>"
            '<note><pitch><step>F</step><octave>2</octave></pitch><duration>4</duration><voice>6</voice><type>eighth</type>'
            "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>"
            "<staff>2</staff></note>"
            '<note><rest/><duration>44</duration><voice>6</voice><staff>2</staff></note>'
            "</measure>"
        )
        doc = Document(ElementTree.fromstring(PART.format(measures=measure)))
        report = run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=VERIFIERS)
        self.assertEqual(report.verifier, [])
        events = [e for e in doc.events(doc.measures()[0], 12.0) if not e.rest]
        self.assertEqual(len(events), 4)
        self.assertEqual([e.element.findtext("pitch/step") for e in events], ["F", "C", "E", "G"])
        self.assertEqual(events[0].duration, 0.5)
        self.assertIsNone(events[0].element.find("time-modification"))

    def test_drop_junk_voices_removes_measure_rest_plus_stray_note_and_logs_trace(self):
        measure = (
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>2</staff></note>'
            "<backup><duration>16</duration></backup>"
            '<note><rest measure="yes"/><duration>16</duration><voice>2</voice><staff>2</staff></note>'
            '<note><pitch><step>G</step><octave>2</octave></pitch><duration>2</duration><voice>2</voice><type>eighth</type><staff>2</staff></note>'
            '<note><rest/><duration>14</duration><voice>2</voice><staff>2</staff></note>'
            "</measure>"
        )
        doc = Document(ElementTree.fromstring(PART.format(measures=measure)))
        result = DROP_JUNK_VOICES.run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertTrue(any("G2" in note for note in result.notes))
        self.assertEqual(len(list(doc.root.iter("note"))), 1)

    def test_drop_junk_voices_preserves_valid_polyphonic_voice(self):
        measure = (
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>'
            "<backup><duration>16</duration></backup>"
            '<note><rest/><duration>8</duration><voice>2</voice><type>half</type><staff>1</staff></note>'
            '<note><pitch><step>E</step><octave>3</octave></pitch><duration>8</duration><voice>2</voice><type>half</type><staff>1</staff></note>'
            "</measure>"
        )
        doc = Document(ElementTree.fromstring(PART.format(measures=measure)))
        self.assertEqual(DROP_JUNK_VOICES.run(doc, Context()).changed, 0)
        self.assertEqual(STRIP_ORPHAN_TUPLET_MODIFIERS.run(doc, Context()).changed, 0)


if __name__ == "__main__":
    unittest.main()
