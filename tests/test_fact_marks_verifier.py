"""``fact_marks_missing``: a fact that never landed in the built .mscx is a delivery defect.

The verifier exists because ``upgrade_tempo_texts`` once deleted the only Tempo of a pure-metronome
fact: the score rendered fine, every other check was green, and playback silently dropped to
MuseScore's default 120.  A fact is evidence that the page prints the mark, so its absence from the
delivered file must fail the run instead of depending on a reviewer opening the PDF.
"""

from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.mscx_invariants import MSCX_VERIFIERS, fact_marks_missing
from scorepipe.core.pass_base import Context

CHORD = '<Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>'


def mscx(measure_body: str = CHORD, *, vbox: str = "") -> MsxcDocument:
    xml = (
        "<museScore><Score><Staff id=\"1\">"
        f"{vbox}"
        f"<Measure><voice>{measure_body}</voice></Measure>"
        "</Staff></Score></museScore>"
    )
    return MsxcDocument(ElementTree.fromstring(xml))


def codes(doc: MsxcDocument, facts: dict) -> list[str]:
    return [violation.code for violation in fact_marks_missing(doc, Context(facts=facts))]


TEMPO_FACT = {"marks": [{"measure": 1, "text": "q = 68", "tempo": 68, "beat_unit": "quarter"}]}


class FactMarksMissingTest(unittest.TestCase):
    def test_a_tempo_fact_without_a_tempo_object_is_reported(self):
        self.assertEqual(codes(mscx(), TEMPO_FACT), ["mscx-missing-tempo"])

    def test_a_matching_tempo_object_settles_the_fact(self):
        body = (
            "<Tempo><tempo>1.133333</tempo><followText>1</followText>"
            "<text><sym>noteQuarterUp</sym> = 68</text></Tempo>" + CHORD
        )
        self.assertEqual(codes(mscx(body), TEMPO_FACT), [])

    def test_a_wrong_bpm_does_not_settle_the_fact(self):
        body = "<Tempo><tempo>2</tempo><text><sym>noteQuarterUp</sym> = 120</text></Tempo>" + CHORD
        self.assertEqual(codes(mscx(body), TEMPO_FACT), ["mscx-missing-tempo"])

    def test_a_tempo_word_fact_needs_a_tempo_that_starts_with_the_word(self):
        facts = {"marks": [{"measure": 1, "text": "Allegro", "tempo_word": "Allegro"}]}
        self.assertEqual(codes(mscx(), facts), ["mscx-missing-tempo"])
        body = "<Tempo><tempo>2.4</tempo><text>Allegro</text></Tempo>" + CHORD
        self.assertEqual(codes(mscx(body), facts), [])

    def test_a_rehearsal_fact_needs_the_box(self):
        facts = {"marks": [{"measure": 1, "rehearsal": "A"}]}
        self.assertEqual(codes(mscx(), facts), ["mscx-missing-rehearsal"])
        body = "<RehearsalMark><text>A</text></RehearsalMark>" + CHORD
        self.assertEqual(codes(mscx(body), facts), [])

    def test_a_gradual_fact_needs_the_spanner(self):
        facts = {"marks": [{"measure": 1, "text": "rit.", "gradual": "ritardando"}]}
        self.assertEqual(codes(mscx(), facts), ["mscx-missing-gradual"])
        body = (
            '<Spanner type="GradualTempoChange"><GradualTempoChange>'
            "<beginText>rit.</beginText></GradualTempoChange></Spanner>" + CHORD
        )
        self.assertEqual(codes(mscx(body), facts), [])

    def test_a_credit_fact_must_be_in_the_title_frame(self):
        facts = {"credits": [{"type": "title", "text": "Printed Title"}]}
        self.assertEqual(codes(mscx(), facts), ["mscx-missing-credit"])
        vbox = "<VBox><Text><style>title</style><text>Printed Title</text></Text></VBox>"
        self.assertEqual(codes(mscx(vbox=vbox), facts), [])

    def test_no_facts_means_no_findings(self):
        self.assertEqual(codes(mscx(), {}), [])

    def test_an_unknown_measure_is_reported_once(self):
        facts = {"marks": [{"measure": 7, "rehearsal": "A"}]}
        self.assertEqual(codes(mscx(), facts), ["mscx-missing-fact-mark"])

    def test_the_verifier_is_registered(self):
        self.assertIn(fact_marks_missing, MSCX_VERIFIERS)


if __name__ == "__main__":
    unittest.main()
