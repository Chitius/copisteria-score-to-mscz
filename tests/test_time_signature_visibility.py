"""Behaviour tests for time signatures: unprinted meters and the printed meter map."""

from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_basic import NORMALIZE_METERS

PART = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


NOTE = (
    "<note><pitch><step>C</step><octave>4</octave></pitch>"
    "<duration>4</duration><voice>1</voice><type>quarter</type></note>"
)


def bar(number, beats, beat_type, quarters, *, printed=True):
    mark = "" if printed else ' print-object="no"'
    return (
        f'<measure number="{number}"><attributes><divisions>4</divisions>'
        f"<time{mark}><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time>"
        f"</attributes>{NOTE * quarters}</measure>"
    )


def document(*measures) -> Document:
    return Document(ElementTree.fromstring(PART.format(measures="".join(measures))))


def run(doc: Document):
    return NORMALIZE_METERS.run(doc, Context())


def time_of(doc: Document, index: int):
    return doc.part_measures(doc.root.find("part"))[index].find("attributes/time")


class NormalizeUnprintedMetersTest(unittest.TestCase):
    def test_drops_an_unprinted_change_that_leaves_the_bar_its_length(self):
        doc = document(
            bar(1, 3, 4, 3),
            bar(2, 6, 8, 3, printed=False),
        )
        self.assertEqual(run(doc).changed, 1)
        self.assertIsNone(time_of(doc, 1))
        # the meter in force keeps applying: no <time> means "as before"
        self.assertEqual(doc.effective_time_signature(
            doc.part_measures(doc.root.find("part"))[1], doc.root.find("part")
        ), (3.0, 4.0))

    def test_shows_an_unprinted_change_that_gives_the_bar_another_length(self):
        doc = document(
            bar(1, 3, 4, 3),
            bar(2, 4, 4, 4, printed=False),
        )
        self.assertEqual(run(doc).changed, 1)
        time = time_of(doc, 1)
        self.assertIsNotNone(time)
        self.assertIsNone(time.get("print-object"))
        self.assertEqual((time.findtext("beats"), time.findtext("beat-type")), ("4", "4"))

    def test_leaves_printed_signatures_alone(self):
        doc = document(bar(1, 3, 4, 3), bar(2, 6, 8, 3))
        self.assertEqual(run(doc).changed, 0)
        for index in (0, 1):
            self.assertEqual(time_of(doc, index).get("print-object"), None)

    def test_drops_only_the_empty_attributes_element(self):
        doc = document(bar(1, 3, 4, 3), bar(2, 6, 8, 3, printed=False))
        measure = doc.part_measures(doc.root.find("part"))[1]
        run(doc)
        self.assertIsNone(measure.find("attributes/time"))
        # <divisions> shares the element, so the element itself stays
        self.assertIsNotNone(measure.find("attributes/divisions"))

    def test_keeps_other_attributes_beside_the_dropped_time(self):
        measures = (
            bar(1, 3, 4, 3)
            + bar(2, 6, 8, 3, printed=False).replace(
                "</attributes>", "<clef><sign>F</sign><line>4</line></clef></attributes>"
            )
        )
        doc = document(measures)
        run(doc)
        measure = doc.part_measures(doc.root.find("part"))[1]
        self.assertIsNone(measure.find("attributes/time"))
        self.assertIsNotNone(measure.find("attributes/clef"))

    def test_makes_an_unprinted_opening_meter_visible(self):
        doc = document(bar(1, 6, 8, 3, printed=False), bar(2, 4, 4, 4, printed=False))
        # The opening signature has no predecessor; hiding it is an OMR artefact (the print
        # shows its opening meter).  The second one changes the bar length, so it shows too.
        self.assertEqual(run(doc).changed, 2)
        self.assertIsNone(time_of(doc, 0).get("print-object"))
        self.assertIsNone(time_of(doc, 1).get("print-object"))

    def test_is_idempotent(self):
        doc = document(
            bar(1, 3, 4, 3),
            bar(2, 6, 8, 3, printed=False),
            bar(3, 4, 4, 4, printed=False),
        )
        first = run(doc).changed
        self.assertEqual(first, 2)
        self.assertEqual(run(doc).changed, 0)

    def test_composite_meter_counts_all_of_its_pairs(self):
        doc = document(
            bar(1, 3, 4, 3),
            # 3/8 + 2/8 is five eighths: not the three the bar above holds
            bar(2, 3, 8, 5, printed=False).replace(
                "<beats>3</beats><beat-type>8</beat-type>",
                "<beats>3+2</beats><beat-type>8</beat-type>",
            ),
        )
        run(doc)
        time = time_of(doc, 1)
        self.assertIsNotNone(time)
        self.assertIsNone(time.get("print-object"))

    def test_compares_bar_length_not_the_signature_itself(self):
        doc = document(
            bar(1, 6, 8, 3),  # three eighths pairs: three quarters of music
            bar(2, 3, 4, 3, printed=False),
        )
        self.assertEqual(run(doc).changed, 1)
        self.assertIsNone(time_of(doc, 1))


class ApplyMetersFactsTest(unittest.TestCase):
    """The printed meter map from facts replaces the transcription's meters."""

    def _doc(self, *measures) -> Document:
        doc = document(*measures)
        return doc

    def _run(self, doc, meters):
        from scorepipe.core.pass_base import Context

        from scorepipe.passes.xml_facts import ApplyMetersFacts

        return ApplyMetersFacts().run(doc, Context(facts={"meters": meters}))

    def test_writes_the_printed_meter_over_the_transcribed_one(self):
        doc = self._doc(bar(1, 4, 4, 3), bar(2, 3, 4, 3))
        result = self._run(doc, [{"measure": 1, "beats": 3, "beat_type": 4}])
        self.assertGreaterEqual(result.changed, 1)
        time = time_of(doc, 0)
        self.assertEqual((time.findtext("beats"), time.findtext("beat-type")), ("3", "4"))
        self.assertIsNone(time.get("print-object"))

    def test_drops_every_unprinted_meter_after_the_map(self):
        doc = self._doc(bar(1, 4, 4, 3), bar(2, 6, 8, 3, printed=False), bar(3, 5, 8, 3, printed=False))
        self._run(doc, [{"measure": 1, "beats": 4, "beat_type": 4}])
        self.assertIsNone(time_of(doc, 1))
        self.assertIsNone(time_of(doc, 2))

    def test_keeps_a_printed_meter_the_map_does_not_mention(self):
        doc = self._doc(bar(1, 4, 4, 3), bar(2, 3, 4, 3))
        self._run(doc, [{"measure": 1, "beats": 4, "beat_type": 4}])
        self.assertEqual(time_of(doc, 1).findtext("beats"), "3")

    def test_is_idempotent(self):
        doc = self._doc(bar(1, 4, 4, 3), bar(2, 6, 8, 3, printed=False))
        meters = [{"measure": 1, "beats": 3, "beat_type": 4}]
        self.assertGreaterEqual(self._run(doc, meters).changed, 1)
        self.assertEqual(self._run(doc, meters).changed, 0)

    def test_no_map_is_a_no_op(self):
        doc = self._doc(bar(1, 4, 4, 3), bar(2, 6, 8, 3, printed=False))
        self.assertEqual(self._run(doc, []).changed, 0)
        # without a map the transcription's own meters stay untouched
        self.assertIsNotNone(time_of(doc, 1))

    def test_creates_attributes_when_the_measure_has_none(self):
        doc = self._doc(bar(1, 4, 4, 3), f'<measure number="2">{NOTE}</measure>')
        self._run(doc, [{"measure": 2, "beats": 3, "beat_type": 4}])
        measure = doc.part_measures(doc.root.find("part"))[1]
        self.assertIsNotNone(measure.find("attributes/time"))
        self.assertEqual(measure[0].tag, "attributes")

    def test_ignores_a_measure_past_the_end(self):
        doc = self._doc(bar(1, 4, 4, 3))
        self.assertEqual(self._run(doc, [{"measure": 9, "beats": 3, "beat_type": 4}]).changed, 0)


if __name__ == "__main__":
    unittest.main()
