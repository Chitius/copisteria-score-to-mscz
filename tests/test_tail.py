from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_tail import DropTrailingDuplicateMeasure

PART = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def build(measures: str) -> Document:
    return Document(ElementTree.fromstring(PART.format(measures=measures)))


def sequence_measure(number: int, notes: list[tuple[str, int]]) -> str:
    body = "".join(
        f"<note><pitch><step>{pitch}</step><octave>4</octave></pitch>"
        f"<duration>{duration}</duration></note>"
        for pitch, duration in notes
    )
    return (
        f'<measure number="{number}">'
        "<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure>"
    )


def measure(number: int, pitch: str, duration: int) -> str:
    return sequence_measure(number, [(pitch, duration)])


class DropTrailingDuplicateTest(unittest.TestCase):
    def test_shorter_repeat_with_truncated_final_event_is_dropped(self):
        doc = build(measure(1, "C", 16) + measure(2, "C", 8))
        result = DropTrailingDuplicateMeasure().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(len(doc.measures()), 1)

    def test_exact_shorter_event_prefix_is_dropped(self):
        previous = sequence_measure(1, [("C", 4), ("D", 4), ("E", 4), ("C", 4)])
        final = sequence_measure(2, [("C", 4), ("D", 4), ("E", 4)])
        doc = build(previous + final)
        result = DropTrailingDuplicateMeasure().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(len(doc.measures()), 1)

    def test_same_pitch_set_in_reverse_order_and_shorter_rhythm_is_kept(self):
        previous = sequence_measure(1, [("C", 4), ("D", 4), ("E", 4), ("F", 4)])
        final = sequence_measure(2, [("F", 2), ("E", 2), ("D", 2), ("C", 2)])
        doc = build(previous + final)
        self.assertEqual(DropTrailingDuplicateMeasure().run(doc, Context()).changed, 0)
        self.assertEqual(len(doc.measures()), 2)

    def test_reordered_shorter_prefix_is_kept(self):
        previous = sequence_measure(1, [("C", 4), ("D", 4), ("E", 4), ("C", 4)])
        final = sequence_measure(2, [("C", 4), ("E", 4), ("D", 4)])
        doc = build(previous + final)
        self.assertEqual(DropTrailingDuplicateMeasure().run(doc, Context()).changed, 0)
        self.assertEqual(len(doc.measures()), 2)

    def test_different_pitches_are_kept(self):
        doc = build(measure(1, "C", 16) + measure(2, "D", 8))
        self.assertEqual(DropTrailingDuplicateMeasure().run(doc, Context()).changed, 0)
        self.assertEqual(len(doc.measures()), 2)

    def test_equal_length_repeat_is_kept(self):
        doc = build(measure(1, "C", 16) + measure(2, "C", 16))
        self.assertEqual(DropTrailingDuplicateMeasure().run(doc, Context()).changed, 0)

    def test_option_can_disable_the_pass(self):
        doc = build(measure(1, "C", 16) + measure(2, "C", 8))
        ctx = Context(options={"drop_trailing_duplicate": False})
        self.assertEqual(DropTrailingDuplicateMeasure().run(doc, ctx).changed, 0)

    def test_a_run_of_short_bars_is_not_eaten_one_per_round(self):
        doc = build(measure(1, "C", 12) + measure(2, "C", 8) + measure(3, "C", 4))
        self.assertEqual(DropTrailingDuplicateMeasure().run(doc, Context()).changed, 0)
        self.assertEqual(len(doc.measures()), 3)

    def test_uses_effective_meter_when_penultimate_measure_omits_time_signature(self):
        m1 = (
            '<measure number="1">'
            "<attributes><divisions>4</divisions><time><beats>3</beats><beat-type>4</beat-type></time></attributes>"
            "<note><pitch><step>G</step><octave>4</octave></pitch><duration>12</duration></note>"
            "</measure>"
        )
        m2 = (
            '<measure number="2">'
            "<note><pitch><step>C</step><octave>4</octave></pitch><duration>12</duration></note>"
            "</measure>"
        )
        m3 = (
            '<measure number="3">'
            "<note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration></note>"
            "</measure>"
        )
        doc = build(m1 + m2 + m3)
        result = DropTrailingDuplicateMeasure().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(len(doc.measures()), 2)


if __name__ == "__main__":
    unittest.main()
