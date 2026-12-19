"""``known-defects.md``: the machine's own list of what the delivery is unhappy about.

Every defect in this table was already in ``review-report.json``; the hand-off note is where it used
to be retyped by hand -- and where measure numbers quietly went missing.  These tests pin the
rendering, not the review itself.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.review.known_defects import build_known_defects, write_known_defects


def report(**overrides) -> dict:
    base = {
        "source_pdf": "/tmp/some score.pdf",
        "ready": True,
        "interim": True,
        "reviewed_verifier_codes": [],
        "accepted_findings": [],
        "overrides": ["2 unresolved claim(s)"],
        "blockers": [],
        "unresolved": [],
        "content_loss": {"count": 0, "measures": []},
        "notehead_audit": {},
        "inferred_ties": {},
        "findings": [],
    }
    base.update(overrides)
    return base


class KnownDefectsTest(unittest.TestCase):
    def test_a_clean_report_says_so(self):
        text = build_known_defects(report())
        self.assertIn("No defect is recorded", text)
        self.assertIn("interim: True", text)
        self.assertIn("2 unresolved claim(s)", text)
        self.assertIn("some score.pdf", text, "the note names its source, not its absolute path")

    def test_a_hashed_source_envelope_does_not_leak_into_the_title(self):
        text = build_known_defects(
            report(source_pdf={"path": "/tmp/some score.pdf", "sha256": "abc123"})
        )
        first = text.splitlines()[0]
        self.assertEqual(first, "# Known defects — some score.pdf")

    def test_unresolved_claims_become_rows(self):
        text = build_known_defects(
            report(unresolved=[{"page": 6, "measure": 114, "reason": "eleven notes merged into six"}])
        )
        self.assertIn("| 1 | m114 | unresolved | eleven notes merged into six |", text)
        self.assertIn("review-report.json › unresolved", text)

    def test_undetected_noteheads_carry_their_pitch_and_staff(self):
        text = build_known_defects(
            report(
                notehead_audit={
                    "detail": {
                        "unmatched": [
                            {
                                "page": 2,
                                "measure": 43,
                                "staff": 1,
                                "pitch": "A4",
                                "codepoints": ["U+0153"],
                            }
                        ]
                    }
                }
            )
        )
        self.assertIn("m43", text)
        self.assertIn("printed notehead not detected", text)
        self.assertIn("U+0153 A4 staff 1", text)

    def test_an_ambiguous_staff_attribution_is_labeled(self):
        text = build_known_defects(
            report(
                notehead_audit={
                    "detail": {
                        "unmatched": [
                            {
                                "page": 2,
                                "measure": 43,
                                "staff": 2,
                                "pitch": "C4",
                                "codepoints": ["U+E0A4"],
                                "staff_ambiguous": True,
                            }
                        ]
                    }
                }
            )
        )
        self.assertIn("U+E0A4 C4 staff 2 (staff ambiguous)", text)

    def test_trimmed_measures_and_inferred_ties_are_listed(self):
        text = build_known_defects(
            report(
                content_loss={"count": 2, "measures": [30, 31]},
                inferred_ties={"count": 3, "measures": [11, 12, 16]},
                findings=["page breaks from the scan asked for 6 page(s) but MuseScore laid out 12"],
            )
        )
        self.assertIn("| m30 | trimmed duration |", text)
        self.assertIn("inferred tie(s)", text)
        self.assertIn("m11, m12, m16", text)
        self.assertIn("MuseScore laid out 12", text)

    def test_cells_never_break_the_table(self):
        text = build_known_defects(
            report(unresolved=[{"page": 1, "measure": 2, "reason": "a | b\nc"}])
        )
        row = next(line for line in text.splitlines() if line.startswith("| 1 |"))
        self.assertEqual(row.count("|"), 6, "a pipe in the text must not add a column")

    def test_hand_corrections_are_listed_with_their_scope_and_evidence(self):
        text = build_known_defects(
            report(
                corrections=[
                    {
                        "kind": "measure-replace",
                        "measure": 30,
                        "staff": 1,
                        "status": "accepted",
                        "evidence": "the run under the printed 8vb was retyped from a crop",
                    }
                ]
            )
        )
        self.assertIn("hand corrections applied: 1", text)
        self.assertIn("| m30 | hand-correction |", text)
        self.assertIn("measure-replace staff 1", text)
        self.assertIn("retyped from a crop", text)
        self.assertIn("review-report.json › corrections", text)

    def test_a_long_correction_evidence_is_clipped_not_dumped_in_the_table(self):
        text = build_known_defects(
            report(corrections=[{"kind": "measure-replace", "measure": 30, "evidence": "word " * 200}])
        )
        row = next(line for line in text.splitlines() if line.startswith("| 1 |"))
        self.assertLess(len(row), 400, "a paragraph-long evidence must not become a table row")
        self.assertIn("…", row)

    def test_an_unready_run_shows_its_blockers(self):
        text = build_known_defects(report(ready=False, blockers=["missing page 3"]))
        self.assertIn("## Blockers", text)
        self.assertIn("- missing page 3", text)

    def test_the_file_is_written_where_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_known_defects(report(), Path(tmp) / "nested" / "known-defects.md")
            self.assertTrue(path.is_file())
            self.assertIn("# Known defects", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
