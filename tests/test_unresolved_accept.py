"""Accepting an unresolved facts claim: parsing, matching, and what it clears.

An ``unresolved`` claim is the agent saying "the page does not let me read this".  A reviewer who
looked at the bar and agrees can now accept it; the claim keeps its evidence and stops turning the
whole delivery into an interim run.  These tests cover the matching rules, because the failure mode
they guard is silent: a spec that matches nothing must never read as "accepted".
"""

from __future__ import annotations

import unittest

from scorepipe.review.helpers import (
    parse_accepted_unresolved_specs,
    resolve_accepted_unresolved,
)


class ParseAcceptedUnresolvedTest(unittest.TestCase):
    def test_a_measure_alone_is_enough(self):
        self.assertEqual(parse_accepted_unresolved_specs(["53"]), [(53, None)])
        self.assertEqual(parse_accepted_unresolved_specs(["m53"]), [(53, None)])

    def test_a_page_qualifies_the_measure(self):
        self.assertEqual(parse_accepted_unresolved_specs(["53:2"]), [(53, 2)])
        self.assertEqual(parse_accepted_unresolved_specs(["m53:2"]), [(53, 2)])

    def test_comma_separated_entries_are_one_spec_list(self):
        self.assertEqual(
            parse_accepted_unresolved_specs(["53, 60:2"]), [(53, None), (60, 2)]
        )

    def test_repeats_and_blanks_are_dropped(self):
        self.assertEqual(parse_accepted_unresolved_specs(["53", "53", "", " "]), [(53, None)])

    def test_nonsense_is_rejected_instead_of_ignored(self):
        for bad in ("x", "0", "-4", "53:0", "53:y", "5*"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_accepted_unresolved_specs([bad])


class ResolveAcceptedUnresolvedTest(unittest.TestCase):
    CLAIMS = [
        {"page": 1, "measure": 10, "reason": "faint"},
        {"page": 2, "measure": 10, "reason": "faint"},
        {"page": 2, "measure": 42, "reason": "clipped"},
    ]

    def test_accepting_a_measure_clears_every_page_it_is_open_on(self):
        accepted, remaining, unmatched = resolve_accepted_unresolved([(10, None)], self.CLAIMS)
        self.assertEqual(len(accepted), 2)
        self.assertEqual(remaining, [self.CLAIMS[2]])
        self.assertEqual(unmatched, [])

    def test_a_page_qualified_spec_leaves_the_other_page_open(self):
        accepted, remaining, unmatched = resolve_accepted_unresolved([(10, 2)], self.CLAIMS)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["page"], 2)
        self.assertEqual(remaining, [self.CLAIMS[0], self.CLAIMS[2]])
        self.assertEqual(unmatched, [])

    def test_the_claim_keeps_its_evidence_and_gains_the_reviewer_reason(self):
        accepted, _remaining, _unmatched = resolve_accepted_unresolved(
            [(42, None)], self.CLAIMS, reason="checked on the page"
        )
        self.assertEqual(accepted[0]["reason"], "clipped")
        self.assertEqual(accepted[0]["accepted_reason"], "checked on the page")

    def test_a_spec_that_matches_nothing_is_reported(self):
        accepted, remaining, unmatched = resolve_accepted_unresolved([(63, None)], self.CLAIMS)
        self.assertEqual(accepted, [])
        self.assertEqual(len(remaining), 3)
        self.assertEqual(unmatched, ["63"])

    def test_no_specs_accepts_nothing(self):
        accepted, remaining, unmatched = resolve_accepted_unresolved([], self.CLAIMS)
        self.assertEqual(accepted, [])
        self.assertEqual(len(remaining), 3)
        self.assertEqual(unmatched, [])


if __name__ == "__main__":
    unittest.main()
