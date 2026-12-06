"""The forced-truncation tree is "not-needed" when the reviewed run verifies clean.

Building it exists for one job: trimming an overfull voice so the measure can be edited.  With no
measure-length finding there is nothing to trim, so the pipeline must not run a second time (plus a
MuseScore render) just to normalise durations.  ``--always-forced-truncation`` is the explicit
escape hatch that restores the unconditional build.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts import review as review_script
from scorepipe.review import ReviewHooks
from scorepipe.review.stages import run_forced_truncation


NOT_NEEDED_REASON = (
    "the reviewed run has no measure-length finding; there is no overfull voice to trim"
)


class _ForcedSkipCase(unittest.TestCase):
    """Fixture shared by the two skip rules: a page dir, a facts file and a recorded report."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.pdf = self.work / "source.pdf"
        self.pdf.write_bytes(b"%PDF-1.4\n")
        self.pages = self.work / "pages"
        self.pages.mkdir()
        self.facts = self.work / "facts"
        self.facts.mkdir()
        self.outdir = self.work / "out"
        self.facts_path = self.facts / "facts.json"
        self.facts_path.write_text("{}", encoding="utf-8")

    def _args(self, *extra: str):
        return review_script._build_parser().parse_args(
            [
                str(self.pdf),
                "--pages",
                str(self.pages),
                "--facts-dir",
                str(self.facts),
                "--outdir",
                str(self.outdir),
                *extra,
            ]
        )

    @staticmethod
    def _report(codes, reviewed_exit: int = 0) -> dict:
        report = {
            "ready": True,
            "interim": False,
            "overrides": [],
            "findings": [],
            "artifacts_missing": [],
            "artifacts": {},
            "blockers": [],
            "reviewed_pipeline_exit": reviewed_exit,
        }
        if codes is not None:
            report["reviewed_verifier_codes"] = codes
        return report

    def _run(self, args, report, hook):
        hooks = ReviewHooks(run=hook)
        return run_forced_truncation(
            args,
            outdir=self.outdir,
            page_dir=self.pages,
            facts_path=self.facts_path,
            python="python",
            musescore="musescore",
            mechanical=None,
            report=report,
            root=self.work,
            hooks=hooks,
        )

class ForcedTruncationSkipTest(_ForcedSkipCase):
    def test_clean_reviewed_run_records_not_needed_without_invoking_the_pipeline(self):
        hook = Mock(return_value=0)
        report = self._report([])

        forced = self._run(self._args(), report, hook)

        hook.assert_not_called()
        self.assertEqual(forced["status"], "not-needed")
        self.assertEqual(forced["reason"], NOT_NEEDED_REASON)
        self.assertFalse(forced["semantic_authority"])
        self.assertEqual(forced["operations"], [])
        self.assertEqual(forced["unresolved"], [])
        self.assertEqual(forced["irregular_durations"], [])
        self.assertEqual(forced["spanner_risks"], [])
        self.assertEqual(forced["verifier_count"], 0)
        self.assertEqual(forced["source_verifier_count"], 0)
        self.assertTrue(forced["ready"])
        forced_dir = (self.outdir / "forced-truncation").resolve()
        # Compare resolved paths: a Windows runner hands the test an 8.3 temp directory, and
        # resolve() expands it on one side only if the other side is expanded too.
        self.assertEqual(Path(forced["dir"]).resolve(), forced_dir)
        # The tree is not built and no report is written for it.
        self.assertFalse(forced_dir.exists())
        self.assertFalse((forced_dir / "truncation-report.json").exists())
        # The delivery stays ready, and nothing is added to artifacts_missing.
        self.assertIs(report["forced_truncation"], forced)
        self.assertTrue(report["ready"])
        self.assertEqual(report["artifacts_missing"], [])

    def test_a_measure_length_finding_still_runs_the_forced_tree(self):
        hook = Mock(return_value=0)
        report = self._report(["measure-length"], reviewed_exit=1)

        self._run(self._args(), report, hook)

        hook.assert_called_once()
        command = hook.call_args.args[0]
        self.assertIn("--truncate-overfull", command)
        self.assertNotEqual(report["forced_truncation"]["status"], "not-needed")

    def test_always_forced_truncation_restores_the_unconditional_build(self):
        hook = Mock(return_value=0)
        report = self._report([])

        self._run(self._args("--always-forced-truncation"), report, hook)

        hook.assert_called_once()
        self.assertIn("--truncate-overfull", hook.call_args.args[0])
        self.assertNotEqual(report["forced_truncation"]["status"], "not-needed")

    def test_missing_reviewed_codes_do_not_claim_the_tree_is_unnecessary(self):
        # A caller that never recorded the reviewed verifier codes has not proven the tree is
        # useless, so the conservative behaviour (build it) is kept.
        hook = Mock(return_value=0)
        report = self._report(None)

        self._run(self._args(), report, hook)

        hook.assert_called_once()

    def test_a_stale_tree_from_an_earlier_run_is_moved_aside_never_deleted(self):
        stale = self.outdir / "forced-truncation"
        stale.mkdir(parents=True)
        (stale / "truncation-report.json").write_text("{}", encoding="utf-8")
        report = self._report([])

        forced = self._run(self._args(), report, Mock(return_value=0))

        self.assertEqual(forced["status"], "not-needed")
        self.assertFalse(forced["ready"] is False)
        self.assertTrue(
            any("from an earlier run was moved to" in finding for finding in report["findings"]),
            report["findings"],
        )
        moved = Path(forced["stale_dir"])
        self.assertFalse(stale.exists(), "the delivery name must not keep another run's tree")
        self.assertTrue(moved.is_dir(), "the evidence is renamed, never deleted")
        self.assertTrue((moved / "truncation-report.json").is_file())


class ForcedTruncationCannotHelpTest(_ForcedSkipCase):
    """A trim cannot repair a broken tuplet bracket, so the second run is not spent on it.

    The measured case: a 20-page scan whose reviewed run carried 828 tuplet findings beside the
    length ones.  The forced tree ran for 80 s, trimmed 170 durations, still failed -- and its
    failure blocked a delivery whose root artifacts were the untruncated reviewed tree anyway,
    while the report claimed a content loss that never shipped.
    """

    def test_a_finding_a_trim_cannot_repair_skips_the_second_run(self):
        hook = Mock(return_value=0)
        report = self._report(["mscx-measure-length", "tuplet-structure"], reviewed_exit=1)

        forced = self._run(self._args(), report, hook)

        hook.assert_not_called()
        self.assertEqual(forced["status"], "not-needed")
        self.assertIn("tuplet-structure", forced["reason"])
        self.assertNotIn("mscx-measure-length", forced["reason"])
        self.assertEqual(forced["operations"], [])
        self.assertTrue(forced["ready"])
        self.assertFalse((self.outdir / "forced-truncation").exists())
        self.assertTrue(
            any("which trimming cannot fix" in finding for finding in report["findings"]),
            report["findings"],
        )

    def test_an_accepted_finding_does_not_count_as_unrepairable(self):
        """Once a reviewer accepted every occurrence, trimming is the only work left."""
        hook = Mock(return_value=0)
        report = self._report(["measure-length"], reviewed_exit=1)
        report["reviewed_accepted_findings"] = [{"measure": 5, "code": "measure-length"}]

        self._run(self._args(), report, hook)

        hook.assert_called_once()

    def test_length_findings_alone_still_build_the_tree(self):
        hook = Mock(return_value=0)
        report = self._report(["mscx-measure-length", "mscx-tuplet-length"], reviewed_exit=1)

        self._run(self._args(), report, hook)

        hook.assert_called_once()
        self.assertIn("--truncate-overfull", hook.call_args.args[0])

    def test_always_forced_truncation_still_overrides_the_new_skip(self):
        hook = Mock(return_value=0)
        report = self._report(["tuplet-structure"], reviewed_exit=1)

        self._run(self._args("--always-forced-truncation"), report, hook)

        hook.assert_called_once()


if __name__ == "__main__":
    unittest.main()
