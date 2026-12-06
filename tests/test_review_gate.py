"""Regression tests for the delivery gate and the review contract.

Three defects this module pins:

1. ``merge_agent_facts`` dropped ``producer.pdf_sha256`` / ``musicxml_sha256``, which silently
   disabled the "facts were produced for a different source PDF" gate;
2. ``--truncate-overfull`` wrote the *pre-truncation* MusicXML findings into the delivered
   report and zeroed the exit code unconditionally, while the review's ``forced_clean`` demanded
   an empty verifier -- so a forced copy could never promote;
3. a render-raster failure and a failed patch/correction verification could be overwritten by
   ``ready = not blockers`` / mistaken for "all findings accepted".
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import scorepipe

from scripts import review as review_script
from scorepipe.agent_facts import merge_agent_facts
from scorepipe.cli import main as cli_main
from scorepipe.core.invariants import Violation
from scorepipe.core.pipeline import RunReport

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - optional dependency
    Draft202012Validator = None

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"
FACTS_SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "facts.schema.json"
PDF_SHA = "a" * 64
MUSICXML_SHA = "b" * 64
OTHER_SHA = "c" * 64


def _page(pages: list[int], **producer) -> dict:
    payload = {"name": "agent-visual", "pages": pages}
    payload.update(producer)
    return {"producer": payload}


def _finding(code: str, measure: int, detail: str = "detail") -> dict:
    return {"code": code, "measure": measure, "detail": detail}


# ---------------------------------------------------------------------------
# 1. merge_agent_facts keeps the provenance hashes (and refuses a mixed set)
# ---------------------------------------------------------------------------


class MergeProducerHashTest(unittest.TestCase):
    def test_shared_pdf_and_musicxml_hash_survive_the_merge(self):
        merged = merge_agent_facts(
            [
                _page([1], pdf_sha256=PDF_SHA, musicxml_sha256=MUSICXML_SHA),
                _page([2], pdf_sha256=PDF_SHA, musicxml_sha256=MUSICXML_SHA),
            ]
        )

        self.assertEqual(merged["producer"]["name"], "agent-visual")
        self.assertEqual(merged["producer"]["pages"], [1, 2])
        self.assertEqual(merged["producer"]["pdf_sha256"], PDF_SHA)
        self.assertEqual(merged["producer"]["musicxml_sha256"], MUSICXML_SHA)

    def test_conflicting_pdf_hash_names_the_pages(self):
        with self.assertRaises(ValueError) as raised:
            merge_agent_facts(
                [
                    _page([1], pdf_sha256=PDF_SHA),
                    _page([2], pdf_sha256=OTHER_SHA),
                ]
            )

        message = str(raised.exception)
        self.assertIn("producer.pdf_sha256", message)
        self.assertIn("pages 1", message)
        self.assertIn("pages 2", message)

    def test_conflicting_musicxml_hash_names_the_pages(self):
        with self.assertRaises(ValueError) as raised:
            merge_agent_facts(
                [
                    _page([1], musicxml_sha256=MUSICXML_SHA),
                    _page([3], musicxml_sha256=OTHER_SHA),
                ]
            )

        message = str(raised.exception)
        self.assertIn("producer.musicxml_sha256", message)
        self.assertIn("pages 1", message)
        self.assertIn("pages 3", message)

    def test_a_page_without_a_hash_does_not_erase_the_declared_one(self):
        merged = merge_agent_facts(
            [_page([1], pdf_sha256=PDF_SHA), _page([2])]
        )

        self.assertEqual(merged["producer"]["pdf_sha256"], PDF_SHA)
        self.assertNotIn("musicxml_sha256", merged["producer"])

    @unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
    def test_the_merged_producer_matches_the_facts_schema(self):
        schema = json.loads(FACTS_SCHEMA.read_text(encoding="utf-8"))
        merged = merge_agent_facts(
            [
                _page([1], pdf_sha256=PDF_SHA, musicxml_sha256=MUSICXML_SHA),
                _page([2], pdf_sha256=PDF_SHA, musicxml_sha256=MUSICXML_SHA),
            ]
        )

        self.assertEqual(list(Draft202012Validator(schema).iter_errors(merged)), [])


class _ReviewHarness(unittest.TestCase):
    """Drive ``scripts.review.main`` with fake external tools and scripted CLI reports."""

    def _run_review(
        self,
        *,
        reviewed_payload: dict | None = None,
        reviewed_exit: int = 0,
        forced_payload: dict | None = None,
        forced_exit: int = 0,
        render_pages=None,
        extra_args: tuple[str, ...] = (),
        facts_payload: dict | None = None,
        pdf_page_count: int = 1,
        write_facts: bool = True,
        write_render: bool = True,
        forced_musicxml: str | None = None,
    ):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        pages = work / "pages"
        pages.mkdir(parents=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts_dir = work / "facts"
        facts_dir.mkdir()
        if write_facts:
            (facts_dir / "agent-page1.json").write_text(
                json.dumps(
                    facts_payload or {"producer": {"name": "agent-visual", "pages": [1]}}
                ),
                encoding="utf-8",
            )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        calls: list[list[str]] = []
        reviewed_payload = dict(reviewed_payload or {"verifier": []})
        forced_payload = dict(forced_payload or {"verifier": []})

        def fake_run(command, cwd):
            calls.append(command)
            if "scorepipe.cli" in command:
                if "--truncate-overfull" in command:
                    _write_run(command, forced_payload, forced_musicxml or "musicxml")
                    return forced_exit
                _write_run(command, reviewed_payload)
                return reviewed_exit
            if write_render:
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0

        def default_render_pages(pdf, out_pages):
            return pdf_page_count

        with (
            patch.object(review_script, "_pdf_pages", return_value=pdf_page_count),
            patch.object(review_script, "_render_pages", side_effect=render_pages or default_render_pages),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts_dir),
                    "--outdir",
                    str(outdir),
                    "--musescore",
                    "musescore",
                    "--no-mechanical",
                    "--no-confidence",
                    "--no-sheets",
                    "--allow-incomplete-delivery",
                    *extra_args,
                ]
            )
        report_path = outdir / "review-report.json"
        delivery_path = outdir / "delivery.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        delivery = (
            json.loads(delivery_path.read_text(encoding="utf-8"))
            if delivery_path.is_file()
            else None
        )
        return code, report, delivery, outdir, calls


def _write_run(command: list[str], payload: dict, musicxml: str = "musicxml") -> None:
    out = Path(command[command.index("-o") + 1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(musicxml, encoding="utf-8")
    Path(command[command.index("--report") + 1]).write_text(
        json.dumps(payload), encoding="utf-8"
    )
    if "--mscz-out" in command:
        Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")


class SkipFactsTest(_ReviewHarness):
    def test_existing_agent_page_files_are_an_error_instead_of_being_injected(self):
        code, report, _delivery, _outdir, calls = self._run_review(
            extra_args=("--skip-facts",)
        )
        self.assertEqual(code, 1)
        self.assertFalse(report["ready"])
        self.assertIn("--skip-facts conflicts", report["blockers"][0])
        self.assertEqual([call for call in calls if "scorepipe.cli" in call], [])

    def test_skip_without_page_files_still_applies_only_explicit_cli_credits(self):
        code, report, _delivery, outdir, _calls = self._run_review(
            write_facts=False,
            extra_args=("--skip-facts", "--title", "CLI title"),
        )
        self.assertEqual(code, 0, report["blockers"])
        self.assertTrue(report["facts_skipped"])
        facts = json.loads((outdir / "facts.json").read_text(encoding="utf-8"))
        self.assertEqual(facts["credits"], [{"type": "title", "text": "CLI title"}])
        self.assertEqual(facts["marks"], [])
        self.assertTrue(any("only explicit CLI credits" in finding for finding in report["findings"]))


class FixedPointGateTest(_ReviewHarness):
    def test_unstable_reviewed_phase_is_an_explicit_blocker(self):
        code, report, _delivery, _outdir, _calls = self._run_review(
            reviewed_payload={
                "verifier": [],
                "phases": [{"phase": "structural", "stable": False}],
            },
            reviewed_exit=1,
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertEqual(report["reviewed_unstable_phases"], ["structural"])
        self.assertTrue(any("did not reach a fixed point" in item for item in report["blockers"]))

    def test_unstable_forced_phase_cannot_be_promoted(self):
        code, report, _delivery, _outdir, _calls = self._run_review(
            forced_payload={
                "verifier": [],
                "phases": [{"phase": "display", "stable": False}],
            },
            forced_exit=1,
            # A clean reviewed run now skips the forced tree by default; this test is about the
            # snapshot the tree produces, so ask for it explicitly.
            extra_args=("--always-forced-truncation",),
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertEqual(report["forced_truncation"]["unstable_phases"], ["display"])
        self.assertIn("forced-truncation copy is not clean/complete", report["blockers"])


class AcceptedUnresolvedGateTest(_ReviewHarness):
    """An unresolvable claim can be accepted by a reviewer without branding the run interim."""

    FACTS = {
        "producer": {"name": "agent-visual", "pages": [1]},
        "unresolved": [
            {"page": 1, "measure": 42, "reason": "the scan is too faint to read this bar"}
        ],
    }

    def test_an_unresolved_claim_blocks_by_default(self):
        _code, report, _delivery, _outdir, _calls = self._run_review(facts_payload=self.FACTS)
        self.assertFalse(report["ready"])
        self.assertTrue(any("unresolved claim" in item for item in report["blockers"]))
        self.assertEqual(report["accepted_unresolved"], [])

    def test_accepting_it_keeps_the_delivery_complete_and_records_the_reason(self):
        # The harness skips the mechanical baseline, so `interim` is already true for that; what
        # acceptance must not do is add an override of its own.
        baseline_interim = self._run_review(
            facts_payload={"producer": {"name": "agent-visual", "pages": [1]}}
        )[1]["interim"]
        _code, report, delivery, outdir, _calls = self._run_review(
            facts_payload=self.FACTS,
            extra_args=(
                "--accept-unresolved",
                "42",
                "--accept-reason",
                "checked on the page: the bar is not printed",
            ),
        )
        self.assertTrue(report["ready"], report["blockers"])
        self.assertEqual(report["overrides"], [])
        self.assertEqual(report["interim"], baseline_interim)
        self.assertEqual(len(report["accepted_unresolved"]), 1)
        claim = report["accepted_unresolved"][0]
        self.assertEqual(claim["measure"], 42)
        self.assertEqual(claim["reason"], self.FACTS["unresolved"][0]["reason"])
        self.assertEqual(claim["accepted_reason"], "checked on the page: the bar is not printed")
        self.assertEqual(report["unresolved_remaining"], [])
        self.assertEqual(len(delivery["accepted_unresolved"]), 1)
        defects = (outdir / "known-defects.md").read_text(encoding="utf-8")
        self.assertIn("unresolved (accepted)", defects)
        self.assertIn("checked on the page: the bar is not printed", defects)

    def test_allow_unresolved_still_records_an_override(self):
        _code, report, _delivery, _outdir, _calls = self._run_review(
            facts_payload=self.FACTS, extra_args=("--allow-unresolved",)
        )
        self.assertTrue(report["ready"], report["blockers"])
        self.assertEqual(report["overrides"], ["1 unresolved claim(s)"])
        self.assertEqual(report["accepted_unresolved"], [])

    def test_a_spec_that_matches_no_open_claim_is_a_blocker(self):
        _code, report, _delivery, _outdir, _calls = self._run_review(
            facts_payload=self.FACTS,
            extra_args=("--accept-unresolved", "63"),
        )
        self.assertFalse(report["ready"])
        self.assertTrue(
            any("matched no open claim" in item for item in report["blockers"]),
            report["blockers"],
        )

    def test_accepting_still_leaves_other_claims_open(self):
        facts = {
            "producer": {"name": "agent-visual", "pages": [1]},
            "unresolved": [
                {"page": 1, "measure": 42, "reason": "faint"},
                {"page": 1, "measure": 43, "reason": "clipped at the margin"},
            ],
        }
        _code, report, _delivery, _outdir, _calls = self._run_review(
            facts_payload=facts, extra_args=("--accept-unresolved", "42")
        )
        self.assertFalse(report["ready"])
        self.assertEqual([claim["measure"] for claim in report["unresolved_remaining"]], [43])


class DeliveryEvidenceGateTest(_ReviewHarness):
    def test_renderer_zero_without_pdf_is_a_blocker(self):
        code, report, _delivery, _outdir, _calls = self._run_review(write_render=False)
        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertEqual(report["render_exit"], 1)
        self.assertIn("without a non-empty score.pdf", report["render_error"])
        self.assertNotIn("pdf", report["artifacts"])
        self.assertTrue(any("without a non-empty score.pdf" in item for item in report["blockers"]))

    def test_unknown_fact_part_is_blocked_before_the_pipeline(self):
        facts_payload = {
            "producer": {"name": "agent-visual", "pages": [1]},
            "marks": [
                {
                    "measure": 1,
                    "page": 1,
                    "part": "P9",
                    "text": "Allegro",
                    "evidence": "printed tempo",
                    "bbox": [10, 10, 50, 20],
                }
            ],
        }
        code, report, _delivery, _outdir, calls = self._run_review(facts_payload=facts_payload)
        self.assertEqual(code, 2, report["blockers"])
        self.assertFalse(report["ready"])
        self.assertTrue(any("unknown part 'P9'" in item for item in report["blockers"]))
        self.assertEqual([call for call in calls if "scorepipe.cli" in call], [])


class StaleFactsGateTest(_ReviewHarness):
    def test_facts_merged_from_another_pdf_exit_two_and_never_run_the_pipeline(self):
        facts_payload = {
            "producer": {"name": "agent-visual", "pages": [1], "pdf_sha256": "0" * 64}
        }
        code, report, _delivery, _outdir, calls = self._run_review(
            reviewed_payload={"verifier": []}, reviewed_exit=0, facts_payload=facts_payload
        )

        self.assertEqual(code, 2, report["blockers"])
        self.assertFalse(report["ready"])
        self.assertTrue(
            any("different source PDF" in blocker for blocker in report["blockers"]),
            report["blockers"],
        )
        self.assertEqual([call for call in calls if "scorepipe.cli" in call], [])

    def test_omr_missing_page_is_a_blocker_even_when_facts_and_images_are_complete(self):
        code, report, _delivery, _outdir, calls = self._run_review(
            pdf_page_count=2,
            facts_payload={"producer": {"name": "agent-visual", "pages": [1, 2]}},
            extra_args=("--allow-combined-pages",),
        )

        self.assertEqual(code, 2, report["blockers"])
        self.assertFalse(report["ready"])
        self.assertTrue(
            any("missing PDF page(s): [2]" in blocker for blocker in report["blockers"]),
            report["blockers"],
        )
        self.assertEqual([call for call in calls if "scorepipe.cli" in call], [])

    def test_page_files_disagreeing_on_the_pdf_hash_are_a_blocker(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        pages = work / "pages"
        pages.mkdir(parents=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts_dir = work / "facts"
        facts_dir.mkdir()
        (facts_dir / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1], "pdf_sha256": PDF_SHA}}),
            encoding="utf-8",
        )
        (facts_dir / "agent-page2.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [2], "pdf_sha256": OTHER_SHA}}),
            encoding="utf-8",
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")

        with (
            patch.object(review_script, "_pdf_pages", return_value=2),
            patch.object(review_script, "_render_pages", return_value=2),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=AssertionError("must not run")),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts_dir),
                    "--outdir",
                    str(work / "out"),
                    "--musescore",
                    "musescore",
                    "--no-mechanical",
                    "--no-confidence",
                    "--no-sheets",
                    "--allow-incomplete-delivery",
                ]
            )

        report = json.loads((work / "out" / "review-report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 1, report["blockers"])
        self.assertFalse(report["ready"])
        self.assertTrue(
            any("pdf_sha256" in blocker and "pages" in blocker for blocker in report["blockers"]),
            report["blockers"],
        )


# ---------------------------------------------------------------------------
# 2a. cli --truncate-overfull: post-truncation verifier + honest source_verifier
# ---------------------------------------------------------------------------


class TruncateReportContractTest(unittest.TestCase):
    def _run_cli(self, *, source_verifier, display_verifier, truncate=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        report_path = work / "report.json"
        argv = [
            str(FIXTURE),
            "-o",
            str(work / "score.musicxml"),
            "--mscz-out",
            str(work / "score.mscz"),
            "--report",
            str(report_path),
        ]
        if truncate:
            argv.append("--truncate-overfull")
        with (
            patch(
                "scorepipe.cli.run_pipeline",
                return_value=RunReport(verifier=list(source_verifier)),
            ),
            patch(
                "scorepipe.cli.export_and_display",
                return_value=RunReport(verifier=list(display_verifier)),
            ),
        ):
            code = cli_main(argv)
        return code, json.loads(report_path.read_text(encoding="utf-8")), work

    def test_report_describes_the_truncated_tree_and_keeps_the_source_findings(self):
        length = Violation("measure-length", 12, "voice 4.25 beats")
        code, payload, _work = self._run_cli(source_verifier=[length], display_verifier=[])

        self.assertEqual(code, 0)
        self.assertEqual(payload["verifier"], [])
        self.assertEqual(
            payload["source_verifier"],
            [{"code": "measure-length", "measure": 12, "detail": "voice 4.25 beats"}],
        )

    def test_non_length_source_finding_keeps_the_exit_nonzero(self):
        code, payload, _work = self._run_cli(
            source_verifier=[
                Violation("measure-length", 12, "voice 4.25 beats"),
                Violation("missing-clef", 3, "no clef on staff 2"),
            ],
            display_verifier=[],
        )

        self.assertEqual(code, 1)
        self.assertEqual(payload["verifier"], [])
        self.assertEqual(
            [entry["code"] for entry in payload["source_verifier"]],
            ["measure-length", "missing-clef"],
        )

    def test_non_length_display_finding_keeps_the_exit_nonzero(self):
        code, payload, _work = self._run_cli(
            source_verifier=[Violation("measure-length", 12, "voice 4.25 beats")],
            display_verifier=[Violation("octave-shift-size-unsupported", 5, "size 22")],
        )

        self.assertEqual(code, 1)
        self.assertEqual(
            [entry["code"] for entry in payload["verifier"]],
            ["octave-shift-size-unsupported"],
        )
        self.assertEqual(
            [entry["code"] for entry in payload["source_verifier"]], ["measure-length"]
        )

    def test_a_plain_run_keeps_the_combined_report_without_source_verifier(self):
        code, payload, _work = self._run_cli(
            source_verifier=[Violation("measure-length", 12, "voice 4.25 beats")],
            display_verifier=[Violation("mscx-measure-length", 12, "voice 4.25 beats")],
            truncate=False,
        )

        self.assertEqual(code, 1)
        self.assertEqual(
            [entry["code"] for entry in payload["verifier"]],
            ["measure-length", "mscx-measure-length"],
        )
        self.assertNotIn("source_verifier", payload)


INFERRED_TIE = (
    "INFERRED-TIE part=P1 staff=1 pitch=B4 start=m1b3 end=m2b0 source=G#5; "
    "inferred chord-member tie: the stop note sustains without re-attack"
)
TIE_RETRACTION = "retracted tie part=P1 staff=1 pitch=B4 m1b3-m2b0"


class InferredTieAuditTest(_ReviewHarness):
    def test_inferred_tie_and_retraction_reach_delivery_without_blocking(self):
        payload = {
            "verifier": [],
            "trace": [{"pass": "restore_page_ties", "notes": [INFERRED_TIE]}],
            "analysis": [
                {"phase": "patches", "pass": "notation_patches", "notes": [TIE_RETRACTION]}
            ],
        }
        code, report, delivery, _outdir, _calls = self._run_review(
            reviewed_payload=payload,
            forced_payload=payload,
            # The forced snapshot is the delivery under test here; a clean reviewed run would skip
            # the tree by default.
            extra_args=("--always-forced-truncation",),
        )

        self.assertEqual(code, 0, report["blockers"])
        self.assertTrue(report["ready"])
        self.assertEqual(report["blockers"], [])
        expected = {
            "count": 1,
            "measures": [1, 2],
            "operations": [INFERRED_TIE],
            "retractions": [TIE_RETRACTION],
        }
        self.assertEqual(report["inferred_ties"], expected)
        self.assertEqual(delivery["inferred_ties"], expected)
        self.assertEqual(report["forced_truncation"]["inferred_ties"], expected)
        self.assertTrue(any("1 chord-member tie(s)" in item for item in report["findings"]))

    def test_unrelated_tie_retraction_is_not_an_inferred_tie_retraction(self):
        payload = {
            "verifier": [],
            "trace": [],
            "analysis": [
                {"phase": "patches", "pass": "notation_patches", "notes": [TIE_RETRACTION]}
            ],
        }
        code, report, delivery, _outdir, _calls = self._run_review(reviewed_payload=payload)

        self.assertEqual(code, 0, report["blockers"])
        self.assertEqual(report["inferred_ties"]["count"], 0)
        self.assertEqual(report["inferred_ties"]["retractions"], [])
        self.assertEqual(delivery["inferred_ties"]["retractions"], [])

    def test_retraction_matching_uses_the_note_anchor_tolerance(self):
        inference = INFERRED_TIE.replace(
            "start=m1b3 end=m2b0", "start=m1b0.3333 end=m2b0.5"
        )
        retraction = (
            "retracted tie part=P1 staff=1 pitch=B4 m1b0.33333-m2b0.5000"
        )
        payload = {
            "verifier": [],
            "trace": [{"pass": "restore_page_ties", "notes": [inference]}],
            "analysis": [
                {"phase": "patches", "pass": "notation_patches", "notes": [retraction]}
            ],
        }
        code, report, _delivery, _outdir, _calls = self._run_review(reviewed_payload=payload)

        self.assertEqual(code, 0, report["blockers"])
        self.assertEqual(report["inferred_ties"]["retractions"], [retraction])


# ---------------------------------------------------------------------------
# 2b. review forced_clean: source length findings are the reason the copy
#     exists, any other residual finding (either layer) blocks promotion
# ---------------------------------------------------------------------------

TRUNCATION_TRACE = [
    {
        "pass": "truncate_overfull_mscx",
        "notes": ["m12 staff 1: 4.25->4 beats; remove 0.25"],
    }
]
REVIEWED_LENGTH = [_finding("measure-length", 12, "voice 4.25 beats")]
FORCED_SOURCE_LENGTH = {"verifier": [], "source_verifier": REVIEWED_LENGTH, "trace": TRUNCATION_TRACE}


class SheetFailureReasonTest(unittest.TestCase):
    """A failed proof-sheet stage says which failure it was."""

    def test_the_reason_names_the_missing_renderer_not_a_geometry_bug(self):
        from scorepipe.review.stages import sheet_failure_reason

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "review-sheets.pdf"
            self.assertIn(
                "no MuseScore renderer", sheet_failure_reason(missing, None)
            )
            self.assertIn("no sheet was produced", sheet_failure_reason(missing, "musescore"))
            missing.write_bytes(b"%PDF-1.4")
            self.assertIn("could not be aligned", sheet_failure_reason(missing, "musescore"))


class ForcedTruncationGateTest(_ReviewHarness):
    def test_the_pass_counters_decide_promotion_not_the_note_wording(self):
        """The notes are a message; a reworded one must not change which tree ships.

        The trimmed copy becomes the delivery only when a voice was really trimmed.  That used to be
        read from the note text with ``^m(\\d+) staff (\\d+): ``; the note below says the same thing
        in better words, and the old rule would have decided "nothing was trimmed" and quietly kept
        the overfull reviewed tree at the root.
        """
        forced = {
            "verifier": [],
            "source_verifier": REVIEWED_LENGTH,
            "trace": [
                {
                    "pass": "truncate_overfull_mscx",
                    "notes": ["m12 staff 1 bar 3: 4.25->4 beats; remove 0.25"],
                    "counters": {
                        "truncated_voices": 1,
                        "deferred_voices": 0,
                        "unresolved_voices": 0,
                    },
                }
            ],
        }
        code, report, delivery, outdir, _calls = self._run_review(
            reviewed_payload={"verifier": REVIEWED_LENGTH},
            reviewed_exit=1,
            forced_payload=forced,
            forced_exit=0,
        )

        self.assertEqual(code, 0, report["blockers"])
        self.assertEqual(report["forced_truncation"]["status"], "applied")
        self.assertFalse(report["semantic_authority"])
        self.assertTrue((outdir / "semantic" / "score.musicxml").is_file())
        self.assertEqual(report["forced_truncation"]["counters"]["truncated_voices"], 1)
        self.assertTrue(report["content_loss"]["delivered_mscz_is_truncated"])

    def test_a_deferred_only_run_is_noop_and_leaves_the_reviewed_tree_at_the_root(self):
        forced = {
            "verifier": [],
            "trace": [
                {
                    "pass": "truncate_overfull_mscx",
                    "notes": [
                        "DEFERRED m12 staff 1: overlapping Chord/Rest; canonicalization owns the repair"
                    ],
                    "counters": {
                        "truncated_voices": 0,
                        "deferred_voices": 1,
                        "unresolved_voices": 0,
                    },
                }
            ],
        }
        code, report, delivery, outdir, _calls = self._run_review(
            reviewed_payload={"verifier": []},
            forced_payload=forced,
            forced_exit=0,
            extra_args=("--always-forced-truncation",),
        )

        self.assertEqual(code, 0, report["blockers"])
        self.assertEqual(report["forced_truncation"]["status"], "noop")
        self.assertTrue(report["semantic_authority"])
        self.assertFalse((outdir / "semantic").exists(), "nothing was trimmed, so nothing is promoted")
        self.assertFalse(report["content_loss"]["delivered_mscz_is_truncated"])

    def test_a_forced_run_that_changes_the_semantic_master_blocks_the_delivery(self):
        """The delivery note promises root ``score.musicxml`` is the untruncated master of *the
        same music*.  If the forced run rewrote it, that promise needs a human, and the pair that
        ships has to stay consistent (root mscz and root musicxml from one run)."""
        forced = {
            "verifier": [],
            "source_verifier": REVIEWED_LENGTH,
            "trace": [
                {
                    "pass": "truncate_overfull_mscx",
                    "notes": ["m12 staff 1: 4.25->4 beats; remove 0.25"],
                    "counters": {"truncated_voices": 1, "deferred_voices": 0, "unresolved_voices": 0},
                }
            ],
        }
        code, report, delivery, outdir, _calls = self._run_review(
            reviewed_payload={"verifier": REVIEWED_LENGTH},
            reviewed_exit=1,
            forced_payload=forced,
            forced_exit=0,
            forced_musicxml="<different-master/>",
        )

        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertTrue(
            any("different score.musicxml" in blocker for blocker in report["blockers"]),
            report["blockers"],
        )
        # The shipped pair still comes from one run, so what the reader opens matches what is shown.
        self.assertFalse(report["semantic_authority"])
        self.assertEqual(
            (outdir / "score.musicxml").read_text(encoding="utf-8"), "<different-master/>"
        )
        self.assertEqual(
            (outdir / "semantic" / "score.musicxml").read_text(encoding="utf-8"), "musicxml"
        )

    def test_length_only_source_findings_let_the_forced_copy_promote(self):
        code, report, delivery, outdir, _calls = self._run_review(
            reviewed_payload={"verifier": REVIEWED_LENGTH},
            reviewed_exit=1,
            forced_payload=FORCED_SOURCE_LENGTH,
            forced_exit=0,
        )

        self.assertEqual(code, 0, report["blockers"])
        self.assertTrue(report["ready"], report["blockers"])
        self.assertTrue(delivery["ready"])
        self.assertEqual(delivery["tool_version"], scorepipe.__version__)
        self.assertFalse(report["semantic_authority"])
        self.assertEqual(report["forced_truncation"]["status"], "applied")
        self.assertTrue(report["forced_truncation"]["ready"])
        self.assertEqual(report["forced_truncation"]["verifier_count"], 0)
        self.assertEqual(report["forced_truncation"]["source_verifier_count"], 1)
        self.assertEqual(report["pipeline_exit"], 0)
        self.assertEqual(report["reviewed_pipeline_exit"], 1)
        self.assertTrue((outdir / "truncation-report.json").is_file())
        self.assertTrue((outdir / "semantic" / "score.musicxml").is_file())
        self.assertTrue(any("length complaints" in text for text in report["findings"]))

    def test_source_non_length_finding_blocks_promotion(self):
        code, report, _delivery, _outdir, _calls = self._run_review(
            reviewed_payload={"verifier": REVIEWED_LENGTH},
            reviewed_exit=1,
            forced_payload={
                "verifier": [],
                "source_verifier": [
                    _finding("measure-length", 12, "voice 4.25 beats"),
                    _finding("missing-clef", 3, "no clef on staff 2"),
                ],
                "trace": TRUNCATION_TRACE,
            },
            forced_exit=0,
        )

        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertFalse(report["forced_truncation"]["ready"])
        self.assertIn(
            "forced-truncation copy is not clean/complete", report["blockers"]
        )

    def test_forced_patch_verification_failure_cannot_hide_behind_an_empty_verifier(self):
        code, report, _delivery, _outdir, _calls = self._run_review(
            reviewed_payload={"verifier": REVIEWED_LENGTH},
            reviewed_exit=1,
            forced_payload={
                "verifier": [],
                "source_verifier": REVIEWED_LENGTH,
                "analysis": [
                    {
                        "phase": "patches",
                        "pass": "verify_patches",
                        "notes": ["m12: ottava stop missing"],
                    }
                ],
                "trace": TRUNCATION_TRACE,
            },
            forced_exit=0,
        )

        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertEqual(
            report["forced_truncation"]["pipeline_failures"],
            ["m12: ottava stop missing"],
        )
        self.assertFalse(report["forced_truncation"]["ready"])


# ---------------------------------------------------------------------------
# 3. render_error / patch_failed must not be overwritten or accepted away
# ---------------------------------------------------------------------------


class ReviewBlockerPersistenceTest(_ReviewHarness):
    def test_reviewed_raster_failure_is_a_blocker(self):
        def render_pages(pdf, out_pages):
            if Path(out_pages).name == "rendered":
                raise RuntimeError("pdftoppm failed: boom")
            return 1

        code, report, _delivery, outdir, _calls = self._run_review(
            reviewed_payload={"verifier": []},
            reviewed_exit=0,
            render_pages=render_pages,
            extra_args=("--no-forced-truncation",),
        )

        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertIn("pdftoppm failed: boom", report["render_error"])
        self.assertTrue(
            any("rendered pages failed" in blocker for blocker in report["blockers"]),
            report["blockers"],
        )

    def test_promoted_copy_raster_failure_is_a_blocker(self):
        def render_pages(pdf, out_pages):
            path = Path(out_pages)
            if path.name == "rendered" and "forced-truncation" not in path.parts:
                raise RuntimeError("pdftoppm failed after promotion")
            return 1

        code, report, _delivery, _outdir, _calls = self._run_review(
            reviewed_payload={"verifier": REVIEWED_LENGTH},
            reviewed_exit=1,
            forced_payload=FORCED_SOURCE_LENGTH,
            forced_exit=0,
            render_pages=render_pages,
        )

        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertIn("pdftoppm failed after promotion", report["render_error"])
        self.assertTrue(
            any("rendered pages failed" in blocker for blocker in report["blockers"]),
            report["blockers"],
        )

    def test_patch_or_correction_verification_failure_is_not_all_accepted(self):
        for pass_name, phase in (
            ("verify_patches", "patches"),
            ("verify_corrections", "corrections"),
        ):
            with self.subTest(pass_name=pass_name):
                code, report, delivery, _outdir, _calls = self._run_review(
                    reviewed_payload={
                        "verifier": [_finding("measure-length", 130, "short voice")],
                        "analysis": [
                            {
                                "phase": phase,
                                "pass": pass_name,
                                "notes": ["m130: accepted finding could not be verified"],
                            }
                        ],
                    },
                    reviewed_exit=1,
                    extra_args=(
                        "--no-forced-truncation",
                        "--accept-verifier",
                        "m130:measure-length",
                    ),
                )

                self.assertNotEqual(code, 0)
                self.assertFalse(report["ready"])
                self.assertFalse(delivery["ready"])
                self.assertEqual(
                    report["reviewed_pipeline_failures"],
                    ["m130: accepted finding could not be verified"],
                )
                self.assertTrue(
                    any(
                        "patch/correction verification" in blocker
                        for blocker in report["blockers"]
                    ),
                    report["blockers"],
                )


if __name__ == "__main__":
    unittest.main()
