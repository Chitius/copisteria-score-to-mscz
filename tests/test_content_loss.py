"""Forced-truncation trims are reported as content loss, next to ``ready``.

The editable copy can verify clean only because a trim closed the overfull bars.  These tests pin
the summary that keeps that visible: which operations count, how measures are labelled when the
print numbers them differently, and that the delivered element counts come from the file.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.agent_facts import merge_agent_facts, validate_agent_facts
from scorepipe.core.mscx import MsxcDocument
from scorepipe.notation_probe import count_elements, count_mscz_elements
from scorepipe.proof_sheet import badge_label
from scorepipe.review import content_loss_summary, measure_label

TRIMS = [
    "DEFERRED m35 staff 1: tuplet is not full; canonicalization will retime it",
    "m35 staff 1: 4.5->4 beats; shorten 4->3.5 [71] [spanner-risk:Spanner] [explicit-duration]",
    "UNRESOLVED m90 staff 1 voice 2: cannot remove 0.07 whole notes from the tail",
    "m117 staff 2: 5->4 beats; shorten 4->3 [32]",
    "m35 staff 2: 4.4375->4 beats; remove 0.4375",
    "normalized 27 explicit duration(s)",
    "converted 16 secondary padding rest(s) to location offsets",
]


class ContentLossSummaryTest(unittest.TestCase):
    def test_only_real_trims_are_counted_and_grouped_by_measure(self):
        loss = content_loss_summary({"operations": TRIMS})
        self.assertEqual(loss["count"], 3)
        self.assertEqual(loss["measures"], [35, 117])
        self.assertEqual(loss["operations"], [TRIMS[1], TRIMS[3], TRIMS[4]])
        self.assertEqual(loss["spanner_risks"], [TRIMS[1]])
        self.assertTrue(loss["delivered_mscz_is_truncated"])

    def test_no_forced_tree_or_only_normalization_is_no_loss(self):
        for forced in (None, {}, {"operations": []}, {"operations": TRIMS[5:]}):
            loss = content_loss_summary(forced)
            self.assertEqual(loss["count"], 0, forced)
            self.assertEqual(loss["measures"], [])
            self.assertFalse(loss["delivered_mscz_is_truncated"])

    def test_unresolved_lines_are_not_mistaken_for_trims(self):
        # An UNRESOLVED line starts with ``m`` and names a staff too, but nothing was removed.
        loss = content_loss_summary({"operations": [TRIMS[2]]})
        self.assertEqual(loss["count"], 0)


class MeasureLabelTest(unittest.TestCase):
    def test_offset_shows_the_printed_number(self):
        numbering = {"printed_offset": 1}
        self.assertEqual(measure_label(133, numbering), "m133 (print 132)")
        self.assertEqual(measure_label(2, numbering), "m2 (print 1)")

    def test_pickup_and_missing_offset_keep_the_delivered_number(self):
        self.assertEqual(measure_label(1, {"printed_offset": 1}), "m1")
        self.assertEqual(measure_label(35, {}), "m35")
        self.assertEqual(measure_label(35, None), "m35")
        self.assertEqual(measure_label(35, {"printed_offset": "1"}), "m35")
        self.assertEqual(measure_label(None, {"printed_offset": 1}), "m?")


class NumberingFactsTest(unittest.TestCase):
    def test_numbering_is_validated(self):
        self.assertEqual(validate_agent_facts({"numbering": {"printed_offset": 1}}), [])
        problems = validate_agent_facts(
            {"numbering": {"printed_offset": True, "note": 3}}
        )
        self.assertIn("numbering.printed_offset must be an integer", problems)
        self.assertIn("numbering.note must be a string", problems)
        self.assertIn("numbering must be an object", validate_agent_facts({"numbering": 1}))

    def test_pages_may_declare_the_same_numbering_once_or_twice(self):
        page = {"producer": {"pages": [1]}, "numbering": {"printed_offset": 1, "note": "pickup"}}
        other = {"producer": {"pages": [2]}, "numbering": {"printed_offset": 1}}
        merged = merge_agent_facts([page, other])
        self.assertEqual(merged["numbering"], {"printed_offset": 1, "note": "pickup"})
        self.assertNotIn("numbering", merge_agent_facts([{"producer": {"pages": [1]}}]))

    def test_pages_disagreeing_on_the_offset_are_refused(self):
        with self.assertRaises(ValueError) as raised:
            merge_agent_facts(
                [
                    {"producer": {"pages": [1]}, "numbering": {"printed_offset": 1}},
                    {"producer": {"pages": [2]}, "numbering": {"printed_offset": 0}},
                ]
            )
        self.assertIn("numbering.printed_offset", str(raised.exception))


class DeliveredElementCountTest(unittest.TestCase):
    def test_spanners_count_starts_not_tags(self):
        xml = (
            "<museScore><Staff id=\"1\">\n"
            "<Measure><voice>"
            "<Spanner type=\"HairPin\"><HairPin/><next><location>measures/1</location></next></Spanner>"
            "<Spanner type=\"HairPin\"><prev><location>measures/-1</location></prev></Spanner>"
            "<Dynamic><subtype>f</subtype></Dynamic>"
            "<Chord><Note><pitch>60</pitch></Note><Note><pitch>64</pitch></Note></Chord>"
            "<Rest/><Note><pitch>62</pitch></Note>"
            "</voice></Measure>\n"
            "<Measure><voice>"
            "<Spanner type=\"TextLine\"><TextLine/><next/></Spanner>"
            "<Spanner type=\"TextLine\"><prev/></Spanner>"
            "<RehearsalMark><text>A</text></RehearsalMark>"
            "</voice></Measure>\n"
            "</Staff></museScore>"
        )
        counts = count_elements(MsxcDocument(ElementTree.fromstring(xml)))
        self.assertEqual(counts["HairPin"], 1)
        self.assertEqual(counts["TextLine"], 1)
        self.assertEqual(counts["Dynamic"], 1)
        self.assertEqual(counts["RehearsalMark"], 1)
        self.assertEqual(counts["notes"], 3)
        self.assertEqual(counts["rests"], 1)
        self.assertEqual(counts["measure_nodes"], 2)
        self.assertEqual(counts["Tie"], 0)

    def test_unreadable_archive_is_none_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "score.mscz"
            broken.write_bytes(b"not a zip")
            self.assertIsNone(count_mscz_elements(broken))
            self.assertIsNone(count_mscz_elements(Path(tmp) / "missing.mscz"))


class BadgeLabelTest(unittest.TestCase):
    def test_badge_shows_both_numbers_only_when_the_print_numbers_differ(self):
        self.assertEqual(badge_label(133), "133")
        self.assertEqual(badge_label(133, 1), "133 (p132)")
        self.assertEqual(badge_label(1, 1), "1")
        self.assertEqual(badge_label(1, 0), "1")


if __name__ == "__main__":
    unittest.main()
