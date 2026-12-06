from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import scorepipe

from scripts import convert as convert_script
from scripts import review as review_script
from support import is_pipeline_run, run_pipeline, write_at


FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"


class _TempWorkMixin:
    def _work(self, name: str) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name) / name
        work.mkdir(parents=True, exist_ok=True)
        return work


class ConvertFailureTest(_TempWorkMixin, unittest.TestCase):
    def test_display_failure_still_renders_and_writes_manifest(self):
        work = self._work("convert")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        calls = []

        def fake_run(command, cwd, tolerate=False):
            calls.append(command)
            if "scorepipe.cli" in command:
                Path(command[command.index("-o") + 1]).write_text("musicxml", encoding="utf-8")
                Path(command[command.index("--report") + 1]).write_text("{}", encoding="utf-8")
                Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 1, "display verifier failed"
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0, ""

        with (
            patch.object(convert_script, "_run", side_effect=fake_run),
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(convert_script, "_find_musescore", return_value="musescore"),
        ):
            code = convert_script.main(
                [str(source), "--pages", str(pages), "--outdir", str(outdir), "--force"]
            )

        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 2)
        manifest = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
        self.assertFalse(manifest["ready"])
        self.assertEqual(manifest["pipeline_exit"], 1)
        self.assertEqual(manifest["render_exit"], 0)
        self.assertEqual(manifest["tool_version"], scorepipe.__version__)

    def test_same_file_count_with_wrong_page_numbers_is_rejected(self):
        work = self._work("convert_wrong_pages")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "score_p01.musicxml")
        shutil.copyfile(FIXTURE, pages / "score_p03.musicxml")
        source = work / "source.pdf"
        source.write_bytes(b"draft")

        with (
            patch.object(convert_script, "_run") as run,
            patch.object(convert_script, "_pdf_pages", return_value=2),
            patch.object(convert_script, "_find_musescore", return_value="musescore"),
        ):
            with self.assertRaisesRegex(RuntimeError, r"missing PDF page\(s\): \[2\]"):
                convert_script.main(
                    [str(source), "--pages", str(pages), "--outdir", str(work / "out")]
                )
        run.assert_not_called()

    def test_success_reports_this_run_artifacts(self):
        work = self._work("convert_success")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"

        def fake_run(command, cwd, tolerate=False):
            if "scorepipe.cli" in command:
                Path(command[command.index("-o") + 1]).write_text("musicxml", encoding="utf-8")
                Path(command[command.index("--report") + 1]).write_text("{}", encoding="utf-8")
                Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 0, ""
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0, ""

        with (
            patch.object(convert_script, "_run", side_effect=fake_run),
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(convert_script, "_find_musescore", return_value="musescore"),
        ):
            code = convert_script.main(
                [str(source), "--pages", str(pages), "--outdir", str(outdir), "--force"]
            )

        self.assertEqual(code, 0)
        manifest = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest["ready"])
        self.assertIsNotNone(manifest["artifacts"]["mscz"])
        self.assertIsNotNone(manifest["artifacts"]["pdf"])

    def test_failed_rerun_does_not_report_stale_artifacts(self):
        work = self._work("convert_stale")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "score.mscz").write_bytes(b"old")
        (outdir / "score.pdf").write_bytes(b"old")

        with (
            patch.object(convert_script, "_run", return_value=(1, "failed")),
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(convert_script, "_find_musescore", return_value="musescore"),
        ):
            code = convert_script.main(
                [str(source), "--pages", str(pages), "--outdir", str(outdir), "--force"]
            )

        self.assertEqual(code, 1)
        manifest = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
        self.assertIsNone(manifest["artifacts"]["mscz"])
        self.assertIsNone(manifest["artifacts"]["pdf"])

    def test_successful_renderer_without_a_nonempty_pdf_is_a_failure(self):
        for artifact in ("missing", "empty"):
            with self.subTest(artifact=artifact):
                work = self._work(f"convert_render_{artifact}")
                pages = work / "pages"
                pages.mkdir(parents=True, exist_ok=True)
                source = work / "source.pdf"
                source.write_bytes(b"draft")
                outdir = work / "out"

                def fake_run(command, cwd, tolerate=False):
                    if "scorepipe.cli" in command:
                        Path(command[command.index("-o") + 1]).write_text("musicxml", encoding="utf-8")
                        Path(command[command.index("--report") + 1]).write_text("{}", encoding="utf-8")
                        Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    elif artifact == "empty":
                        Path(command[command.index("-o") + 1]).write_bytes(b"")
                    return 0, ""

                stderr = io.StringIO()
                with (
                    patch.object(convert_script, "_run", side_effect=fake_run),
                    patch.object(convert_script, "_pdf_pages", return_value=None),
                    patch.object(convert_script, "_find_musescore", return_value="musescore"),
                    contextlib.redirect_stderr(stderr),
                ):
                    code = convert_script.main(
                        [str(source), "--pages", str(pages), "--outdir", str(outdir), "--force"]
                    )

                self.assertEqual(code, 1)
                self.assertIn("wrote no non-empty PDF", stderr.getvalue())
                manifest = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
                self.assertFalse(manifest["ready"])
                self.assertEqual(manifest["pipeline_exit"], 0)
                self.assertEqual(manifest["render_exit"], 1)
                self.assertIsNone(manifest["artifacts"]["pdf"])

    def test_wrong_pdf_source_hash_stops_before_the_pipeline(self):
        for option, payload in (
            ("--facts", {"producer": {"pdf_sha256": "0" * 64}, "marks": []}),
            ("--patches", {"source_pdf_sha256": "0" * 64, "patches": []}),
        ):
            with self.subTest(option=option):
                work = self._work(f"convert_hash_{option[2:]}")
                pages = work / "pages"
                pages.mkdir(parents=True, exist_ok=True)
                source = work / "source.pdf"
                source.write_bytes(b"draft")
                payload_path = work / "payload.json"
                payload_path.write_text(json.dumps(payload), encoding="utf-8")
                stderr = io.StringIO()
                with (
                    patch.object(convert_script, "_run") as run,
                    contextlib.redirect_stderr(stderr),
                ):
                    code = convert_script.main(
                        [
                            str(source),
                            "--pages",
                            str(pages),
                            "--outdir",
                            str(work / "out"),
                            option,
                            str(payload_path),
                        ]
                    )
                self.assertEqual(code, 1)
                self.assertIn("source_pdf_sha256 mismatch", stderr.getvalue())
                run.assert_not_called()
                self.assertFalse((work / "out" / "delivery.json").exists())

    def test_facts_and_patches_without_hashes_keep_the_normal_flow(self):
        work = self._work("convert_without_hashes")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        facts = work / "facts.json"
        facts.write_text(json.dumps({"marks": []}), encoding="utf-8")
        patches = work / "patches.json"
        patches.write_text(json.dumps({"patches": []}), encoding="utf-8")
        outdir = work / "out"

        def fake_run(command, cwd, tolerate=False):
            write_at(command, "-o", "musicxml")
            write_at(command, "--report", "{}")
            return 0, ""

        with (
            patch.object(convert_script, "_run", side_effect=fake_run) as run,
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(convert_script, "_find_musescore", return_value=None),
        ):
            code = convert_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--outdir",
                    str(outdir),
                    "--facts",
                    str(facts),
                    "--patches",
                    str(patches),
                    "--no-mscz",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertTrue(json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))["ready"])


class ConvertCreditMergeTest(_TempWorkMixin, unittest.TestCase):
    """A credit the facts file declares is not repeated from the command line.

    Both channels wrote into the same title frame, so ``--title`` beside a facts title printed
    two overlapping titles, and a bare composer name landed under the printed credit line.
    """

    def _convert(self, work: Path, argv: list[str]) -> int:
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        source = work / "source.pdf"
        source.write_bytes(b"draft")

        def fake_run(command, cwd, tolerate=False):
            write_at(command, "-o", "musicxml")
            write_at(command, "--report", "{}")
            return 0, ""

        with (
            patch.object(convert_script, "_run", side_effect=fake_run),
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(convert_script, "_find_musescore", return_value=None),
        ):
            return convert_script.main([str(source), "--pages", str(pages), *argv])

    def _credits(self, work: Path) -> list[dict]:
        return json.loads((work / "out" / "facts.json").read_text(encoding="utf-8"))["credits"]

    def test_a_declared_credit_is_kept_and_the_flag_is_ignored(self):
        work = self._work("credits_declared")
        facts = work / "facts.json"
        facts.write_text(
            json.dumps(
                {
                    "credits": [
                        {"type": "title", "text": "Printed Title"},
                        {"type": "composer", "text": "Composed by Someone"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        code = self._convert(
            work,
            [
                "--outdir",
                str(work / "out"),
                "--facts",
                str(facts),
                "--no-mscz",
                "--title",
                "Flag Title",
                "--composer",
                "Someone",
            ],
        )
        self.assertEqual(code, 0)
        credits = self._credits(work)
        titles = [credit for credit in credits if credit["type"] == "title"]
        composers = [credit for credit in credits if credit["type"] == "composer"]
        self.assertEqual([credit["text"] for credit in titles], ["Printed Title"])
        self.assertEqual([credit["text"] for credit in composers], ["Composed by Someone"])

    def test_a_flag_still_fills_a_credit_the_facts_do_not_declare(self):
        work = self._work("credits_absent")
        facts = work / "facts.json"
        facts.write_text(json.dumps({"marks": []}), encoding="utf-8")
        code = self._convert(
            work,
            [
                "--outdir",
                str(work / "out"),
                "--facts",
                str(facts),
                "--no-mscz",
                "--title",
                "Flag Title",
                "--subtitle",
                "Flag Subtitle",
                "--arranger",
                "Arranged by Someone",
            ],
        )
        self.assertEqual(code, 0)
        credits = self._credits(work)
        self.assertEqual(
            [(credit["type"], credit["text"]) for credit in credits],
            [
                ("title", "Flag Title"),
                ("subtitle", "Flag Subtitle"),
                ("arranger", "Arranged by Someone"),
            ],
        )


class ReviewFailureTest(_TempWorkMixin, unittest.TestCase):
    def test_display_failure_still_renders_and_writes_review_report(self):
        work = self._work("review")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
            encoding="utf-8",
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        calls = []

        def fake_run(command, cwd):
            calls.append(command)
            if any("review_sheet.py" in part for part in command):
                return 0
            if "scorepipe.cli" in command:
                Path(command[command.index("-o") + 1]).write_text("musicxml", encoding="utf-8")
                Path(command[command.index("--report") + 1]).write_text("{}", encoding="utf-8")
                Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 1
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0

        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", side_effect=[1, 1]) as render_pages,
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts),
                    "--outdir",
                    str(outdir),
                    "--musescore",
                    "musescore",
                    "--no-mechanical",
                    "--no-forced-truncation",
                    "--allow-incomplete-delivery",
                ]
            )

        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 3)  # reviewed pipeline + render + page proof sheets
        self.assertEqual(render_pages.call_count, 2)
        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        self.assertFalse(report["ready"])
        self.assertEqual(report["pipeline_exit"], 1)
        self.assertEqual(report["render_exit"], 0)
        self.assertEqual(report["rendered_after"], 1)
        self.assertIn("pdf", report["artifacts"])

    def test_env_file_supplies_python_and_musescore_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages = work / "pages"
            pages.mkdir()
            shutil.copyfile(FIXTURE, pages / "page1.musicxml")
            facts = work / "facts"
            facts.mkdir()
            (facts / "agent-page1.json").write_text(
                json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
                encoding="utf-8",
            )
            env_file = work / "env.local.json"
            env_file.write_text(
                json.dumps({"python": "custom-python", "musescore": "custom-mscore"}),
                encoding="utf-8",
            )
            source = work / "source.pdf"
            source.write_bytes(b"draft")
            outdir = work / "out"
            calls = []

            def fake_run(command, cwd):
                calls.append(command)
                if any("review_sheet.py" in part for part in command):
                    return 0
                if "scorepipe.cli" in command:
                    out = Path(command[command.index("-o") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("musicxml", encoding="utf-8")
                    Path(command[command.index("--report") + 1]).write_text(
                        json.dumps({"verifier": []}), encoding="utf-8"
                    )
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
                return 0

            with (
                patch.dict("os.environ", {}, clear=False),
                patch.object(review_script, "_pdf_pages", return_value=1),
                patch.object(review_script, "_render_pages", return_value=1),
                patch.object(review_script, "find_musescore", side_effect=lambda explicit: explicit) as probe,
                patch.object(review_script, "_run", side_effect=fake_run),
            ):
                os_env_backup = {
                    k: os.environ.pop(k, None)
                    for k in ("SCOREPIPE_PYTHON", "MUSESCORE_EXE")
                }
                try:
                    code = review_script.main(
                        [
                            str(source),
                            "--pages",
                            str(pages),
                            "--facts-dir",
                            str(facts),
                            "--outdir",
                            str(outdir),
                            "--env",
                            str(env_file),
                            "--no-mechanical",
                            "--no-forced-truncation",
                            "--allow-incomplete-delivery",
                        ]
                    )
                finally:
                    for k, v in os_env_backup.items():
                        if v is not None:
                            os.environ[k] = v

            self.assertEqual(code, 0)
            probe.assert_called_once_with("custom-mscore")
            scorepipe_call = next(cmd for cmd in calls if "scorepipe.cli" in cmd)
            self.assertEqual(scorepipe_call[0], "custom-python")
            self.assertIn("custom-mscore", scorepipe_call)

    def test_forced_truncation_render_error_is_preserved_and_blocks_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages = work / "pages"
            pages.mkdir()
            shutil.copyfile(FIXTURE, pages / "page1.musicxml")
            facts = work / "facts"
            facts.mkdir()
            (facts / "agent-page1.json").write_text(
                json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
                encoding="utf-8",
            )
            source = work / "source.pdf"
            source.write_bytes(b"draft")
            outdir = work / "out"

            def fake_run(command, cwd):
                if any("review_sheet.py" in part for part in command):
                    return 0
                if "scorepipe.cli" in command:
                    out = Path(command[command.index("-o") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("musicxml", encoding="utf-8")
                    Path(command[command.index("--report") + 1]).write_text(
                        json.dumps({"verifier": []}), encoding="utf-8"
                    )
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
                return 0

            def fake_render_pages(pdf, out_pages):
                if "forced-truncation" in str(out_pages):
                    raise RuntimeError("pdftoppm crashed on forced pdf")
                return 1

            with (
                patch.object(review_script, "_pdf_pages", return_value=1),
                patch.object(review_script, "_render_pages", side_effect=fake_render_pages),
                patch.object(review_script, "find_musescore", return_value="musescore"),
                patch.object(review_script, "_run", side_effect=fake_run),
            ):
                code = review_script.main(
                    [
                        str(source),
                        "--pages",
                        str(pages),
                        "--facts-dir",
                        str(facts),
                        "--outdir",
                        str(outdir),
                        "--musescore",
                        "musescore",
                        "--no-mechanical",
                        "--allow-incomplete-delivery",
                        # This test drives the forced tree's render failure, so it must be built
                        # even though the stubbed reviewed run verifies clean (default: not-needed).
                        "--always-forced-truncation",
                    ]
                )

            report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            self.assertNotEqual(code, 0)
            self.assertFalse(report["ready"])
            self.assertFalse(report["forced_truncation"]["ready"])
            self.assertEqual(
                report["forced_truncation"]["render_error"], "pdftoppm crashed on forced pdf"
            )


class ReviewBaselineFindingTest(_TempWorkMixin, unittest.TestCase):
    def test_dirty_mechanical_baseline_does_not_block_the_reviewed_run(self):
        work = self._work("review_baseline")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
            encoding="utf-8",
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        calls = []

        def fake_run(command, cwd):
            calls.append(command)
            if any("review_sheet.py" in part for part in command):
                return 0
            if "scorepipe.cli" in command:
                musicxml = Path(command[command.index("-o") + 1])
                musicxml.parent.mkdir(parents=True, exist_ok=True)
                musicxml.write_text("musicxml", encoding="utf-8")
                Path(command[command.index("--report") + 1]).write_text(
                    json.dumps({"verifier": []}), encoding="utf-8"
                )
                if "--mscz-out" in command:
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                # the mechanical baseline is the only run that fails
                return 1 if "mechanical" in command[command.index("-o") + 1] else 0
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0

        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", return_value=1),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts),
                    "--outdir",
                    str(outdir),
                    "--musescore",
                    "musescore",
                ]
            )

        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        self.assertEqual(report["blockers"], [])
        self.assertTrue(any("mechanical baseline" in text for text in report["findings"]))
        # A dirty comparison baseline is not evidence that the reviewed tree needs trimming: the
        # reviewed run is clean, so the forced copy is honestly recorded as not needed.
        self.assertEqual(report["forced_truncation"]["status"], "not-needed")
        self.assertFalse(any("--truncate-overfull" in command for command in calls))
        self.assertTrue(any(Path(command[command.index("-o") + 1]).name == "score.musicxml" for command in calls if "scorepipe.cli" in command))
        sheet_call = next(cmd for cmd in calls if any("review_sheet.py" in part for part in cmd))
        self.assertIn("--score", sheet_call)
        self.assertEqual(Path(sheet_call[sheet_call.index("--score") + 1]).name, "score.mscz")

    def test_a_patch_bound_to_another_draft_is_a_notice_not_a_finding(self):
        # A patch file records the draft it was written against; after the facts are injected the
        # tree legitimately differs, so the digest mismatch describes no defect of the score.
        work = self._work("review_patch_hash")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
            encoding="utf-8",
        )
        patches = work / "patches.json"
        patches.write_text(
            json.dumps({"musicxml_sha256": "0" * 64, "patches": []}), encoding="utf-8"
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        log = work / "logs" / "review.log"

        def fake_run(command, cwd):
            if is_pipeline_run(command):
                return run_pipeline(command)
            write_at(command, "-o", b"pdf")
            return 0

        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", return_value=1),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
        ):
            code = review_script.main(
                [
                    str(source), "--pages", str(pages), "--facts-dir", str(facts),
                    "--outdir", str(outdir), "--musescore", "musescore",
                    "--patches", str(patches), "--no-confidence", "--no-sheets",
                    "--log-file", str(log),
                ]
            )

        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        delivery = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0, report["blockers"])
        self.assertTrue(any("patch hash notice" in text for text in report["notices"]))
        self.assertFalse(any("patch hash notice" in text for text in report["findings"]))
        self.assertEqual(delivery["notices"], report["notices"])
        # the log file keeps the run's output as UTF-8, whatever the console code page is
        self.assertIn("review ready", log.read_text(encoding="utf-8"))

    def test_fast_flag_skips_heavy_stages_and_marks_interim(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages = work / "pages"
            pages.mkdir()
            (pages / "p01.musicxml").write_text(
                '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch>'
                '<duration>4</duration><type>whole</type></note></measure></part></score-partwise>',
                encoding="utf-8",
            )
            facts = work / "facts"
            facts.mkdir()
            (facts / "agent-page01.json").write_text(
                json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
                encoding="utf-8",
            )
            source = work / "source.pdf"
            source.write_bytes(b"draft")
            outdir = work / "out"
            calls = []

            def fake_run(command, cwd):
                calls.append(command)
                if "scorepipe.cli" in command:
                    musicxml = Path(command[command.index("-o") + 1])
                    musicxml.parent.mkdir(parents=True, exist_ok=True)
                    musicxml.write_text("musicxml", encoding="utf-8")
                    Path(command[command.index("--report") + 1]).write_text(
                        json.dumps({"verifier": []}), encoding="utf-8"
                    )
                    if "--mscz-out" in command:
                        Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
                return 0

            with (
                patch.object(review_script, "_pdf_pages", return_value=1),
                patch.object(review_script, "_render_pages", return_value=1),
                patch.object(review_script, "find_musescore", return_value="musescore"),
                patch.object(review_script, "_run", side_effect=fake_run),
                patch.object(review_script, "_confidence_map") as mock_conf,
            ):
                code = review_script.main(
                    [
                        str(source),
                        "--pages",
                        str(pages),
                        "--facts-dir",
                        str(facts),
                        "--outdir",
                        str(outdir),
                        "--musescore",
                        "musescore",
                        "--fast",
                    ]
                )

            self.assertEqual(code, 0)
            mock_conf.assert_not_called()
            report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            self.assertTrue(report["interim"])
            self.assertIsNone(report["mechanical"])
            self.assertIsNone(report.get("forced_truncation"))
            self.assertFalse(any("review_sheet.py" in part for cmd in calls for part in cmd))


class TimingReportTest(_TempWorkMixin, unittest.TestCase):
    def test_timing_delta_lists_introduced_and_resolved(self):
        work = self._work("timing")
        work.mkdir(parents=True, exist_ok=True)
        baseline = work / "baseline.json"
        reviewed = work / "reviewed.json"
        baseline.write_text(
            json.dumps(
                {
                    "verifier": [
                        {"code": "mscx-measure-length", "measure": 16, "detail": "voice 4.5"},
                        {"code": "mscx-measure-length", "measure": 84, "detail": "voice 4.5"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        reviewed.write_text(
            json.dumps(
                {
                    "verifier": [
                        {"code": "mscx-measure-length", "measure": 84, "detail": "voice 4.5"},
                        {"code": "mscx-measure-length", "measure": 122, "detail": "voice 4.2"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        baseline_timing = review_script._timing(baseline)
        reviewed_timing = review_script._timing(reviewed)
        delta = review_script._timing_report(baseline_timing, reviewed_timing)
        self.assertEqual(baseline_timing["count"], 2)
        self.assertEqual(reviewed_timing["count"], 2)
        self.assertEqual([item["measure"] for item in delta["introduced"]], [122])
        self.assertEqual([item["measure"] for item in delta["resolved"]], [16])


class ReviewLengthToleranceTest(_TempWorkMixin, unittest.TestCase):
    """A reviewed tree that only complains about length is repaired by the editable copy.

    One measured score, m42/m76, produced a one-voice overfull bar *and* a short tuplet inside it;
    the forced copy trims/retimes both, so the delivery must not be blocked and the reviewed exit
    must stay visible in its own field.
    """

    TRUNCATION_NOTE = "m12 staff 1: 4.25->4 beats; remove 0.25"

    def _run(self, reviewed_verifier):
        work = self._work("review_length")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
            encoding="utf-8",
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"

        def fake_run(command, cwd):
            if any("review_sheet.py" in part for part in command):
                return 0
            if "scorepipe.cli" in command:
                musicxml = Path(command[command.index("-o") + 1])
                musicxml.parent.mkdir(parents=True, exist_ok=True)
                musicxml.write_text("musicxml", encoding="utf-8")
                report_path = Path(command[command.index("--report") + 1])
                if "--truncate-overfull" in command:
                    report_path.write_text(
                        json.dumps(
                            {
                                "verifier": [],
                                "trace": [
                                    {
                                        "pass": "truncate_overfull_mscx",
                                        "notes": [self.TRUNCATION_NOTE],
                                    }
                                ],
                            }
                        ),
                        encoding="utf-8",
                    )
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                report_path.write_text(
                    json.dumps({"verifier": reviewed_verifier}), encoding="utf-8"
                )
                if "--mscz-out" in command:
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 1
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0

        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", return_value=1),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts),
                    "--outdir",
                    str(outdir),
                    "--musescore",
                    "musescore",
                ]
            )
        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        delivery = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
        return code, report, delivery

    def test_measure_and_tuplet_length_findings_are_tolerated(self):
        code, report, delivery = self._run(
            [
                {"code": "mscx-measure-length", "measure": 42, "detail": "voice 4.3 beats"},
                {"code": "mscx-tuplet-length", "measure": 42, "detail": "tuplet 0.5/0.75"},
                {"code": "mscx-tuplet-length", "measure": 76, "detail": "tuplet 0.5/0.75"},
            ]
        )

        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        self.assertEqual(report["blockers"], [])
        # the shipped artifacts come from the forced copy, but the reviewed failure stays visible
        self.assertEqual(report["pipeline_exit"], 0)
        self.assertEqual(report["reviewed_pipeline_exit"], 1)
        self.assertEqual(delivery["reviewed_pipeline_exit"], 1)
        self.assertEqual(
            report["reviewed_verifier_codes"], ["mscx-measure-length", "mscx-tuplet-length"]
        )
        finding = next(text for text in report["findings"] if "length complaints" in text)
        self.assertIn("mscx-measure-length", finding)
        self.assertIn("mscx-tuplet-length", finding)

    def test_a_non_length_finding_still_blocks_and_keeps_both_exits(self):
        code, report, delivery = self._run(
            [
                {"code": "mscx-measure-length", "measure": 42, "detail": "voice 4.3 beats"},
                {"code": "duplicate-tie", "measure": 12, "detail": "2x tie start"},
            ]
        )

        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertEqual(report["blockers"], ["reviewed pipeline exited 1"])
        # The forced tree is not built at all when the reviewed run already carries a finding a
        # trim cannot repair (`duplicate-tie`), so nothing "produced" the root artifacts except the
        # reviewed run: both exits are 1.  Before that rule a forced noop run rewrote pipeline_exit
        # to its own 0 even though it shipped nothing.
        self.assertEqual(report["pipeline_exit"], 1)
        self.assertEqual(report["reviewed_pipeline_exit"], 1)
        self.assertEqual(delivery["reviewed_pipeline_exit"], 1)
        self.assertEqual(report["forced_truncation"]["status"], "not-needed")
        self.assertIn("duplicate-tie", report["forced_truncation"]["reason"])


class ReviewAcceptVerifierTest(_TempWorkMixin, unittest.TestCase):
    def _run_case(
        self,
        *,
        reviewed_verifier: list[dict],
        forced_verifier: list[dict] | None = None,
        forced_notes: list[str] | None = None,
        forced_exit: int | None = None,
        extra_args: list[str] | None = None,
        facts_extra: dict | None = None,
    ):
        work = self._work("accept_verifier")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}, **(facts_extra or {})}),
            encoding="utf-8",
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        calls = []

        def fake_run(command, cwd):
            calls.append(command)
            if any("review_sheet.py" in part for part in command):
                return 0
            if "scorepipe.cli" in command:
                musicxml = Path(command[command.index("-o") + 1])
                musicxml.parent.mkdir(parents=True, exist_ok=True)
                musicxml.write_text("musicxml", encoding="utf-8")
                report_path = Path(command[command.index("--report") + 1])
                if "--truncate-overfull" in command:
                    ver = forced_verifier if forced_verifier is not None else []
                    trace = (
                        [{"pass": "truncate_overfull_mscx", "notes": forced_notes}]
                        if forced_notes
                        else []
                    )
                    report_path.write_text(
                        json.dumps({"verifier": ver, "trace": trace}),
                        encoding="utf-8",
                    )
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return forced_exit if forced_exit is not None else (1 if ver else 0)
                if "mechanical" in str(musicxml):
                    report_path.write_text(json.dumps({"verifier": []}), encoding="utf-8")
                    if "--mscz-out" in command:
                        Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                report_path.write_text(
                    json.dumps({"verifier": reviewed_verifier}), encoding="utf-8"
                )
                if "--mscz-out" in command:
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 1 if reviewed_verifier else 0
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0

        buffer = io.StringIO()
        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", return_value=1),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
            contextlib.redirect_stdout(buffer),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts),
                    "--outdir",
                    str(outdir),
                    "--musescore",
                    "musescore",
                    *(extra_args or []),
                ]
            )
        self.last_stdout = buffer.getvalue()
        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        delivery = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
        return code, report, delivery, calls

    def test_accepted_known_finding_allows_ready_and_is_recorded(self):
        finding = {
            "code": "measure-length",
            "measure": 130,
            "detail": "voice 1 ends at 3.0 beats, expected 4.0",
        }
        code, report, delivery, _calls = self._run_case(
            reviewed_verifier=[finding],
            forced_verifier=[finding],
            extra_args=[
                "--accept-verifier",
                "m130:measure-length",
                "--accept-reason",
                "printed bass G#4 lacks a dot; MuseScore pads a rest",
            ],
        )
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        self.assertTrue(delivery["ready"])
        self.assertEqual(report["accepted_verifier_specs"], ["130:measure-length"])
        self.assertEqual(delivery["accepted_verifier_specs"], ["130:measure-length"])
        self.assertEqual(len(report["accepted_findings"]), 2)
        self.assertEqual({item["stage"] for item in report["accepted_findings"]}, {"reviewed", "forced"})
        self.assertEqual(
            report["accepted_findings"][0]["reason"],
            "printed bass G#4 lacks a dot; MuseScore pads a rest",
        )
        self.assertTrue(any("m130:measure-length" in text for text in report["findings"]))

    def test_accepting_one_finding_does_not_hide_unaccepted_findings(self):
        code, report, _delivery, _calls = self._run_case(
            reviewed_verifier=[
                {"code": "measure-length", "measure": 130, "detail": "short voice"},
                {"code": "duplicate-tie", "measure": 12, "detail": "2x tie start"},
            ],
            extra_args=["--accept-verifier", "130:measure-length"],
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertIn("reviewed pipeline exited 1", report["blockers"])

    def test_accepted_finding_coexists_with_forced_truncation_tolerance(self):
        m130 = {"code": "measure-length", "measure": 130, "detail": "short voice"}
        m42 = {"code": "mscx-measure-length", "measure": 42, "detail": "voice 4.25 beats"}
        code, report, delivery, _calls = self._run_case(
            reviewed_verifier=[m130, m42],
            forced_verifier=[m130],
            forced_notes=["m42 staff 1: 4.25->4 beats; remove 0.25"],
            extra_args=["--accept-verifier", "130:measure-length"],
        )
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        self.assertTrue(delivery["ready"])
        self.assertEqual(len(report["accepted_findings"]), 2)
        self.assertTrue(any("length complaints" in text for text in report["findings"]))

    def test_forced_trims_are_reported_as_content_loss_next_to_ready(self):
        m42 = {"code": "mscx-measure-length", "measure": 42, "detail": "voice 4.25 beats"}
        code, report, delivery, _calls = self._run_case(
            reviewed_verifier=[m42],
            forced_verifier=[],
            forced_notes=[
                "DEFERRED m42 staff 1: tuplet is not full; canonicalization will retime it",
                "m42 staff 2: 5->4 beats; shorten 4->3 [32]",
                "m42 staff 1: 4.25->4 beats; remove 0.25 [31] [spanner-risk:Spanner,Tie] [x]",
                "normalized 27 explicit duration(s)",
            ],
        )
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        loss = report["content_loss"]
        self.assertEqual(loss["count"], 2)
        self.assertEqual(loss["measures"], [42])
        self.assertEqual(len(loss["spanner_risks"]), 1)
        self.assertTrue(loss["delivered_mscz_is_truncated"])
        self.assertEqual(delivery["content_loss"]["count"], 2)
        self.assertTrue(report["findings"][0].startswith("content loss: the delivered .mscz"))
        self.assertIn("m42", report["findings"][0])
        self.assertIn("spanner or tie", report["findings"][0])
        # The summary names the semantic master so the reader knows where the music still is.
        self.assertIn("score.musicxml", report["findings"][0])
        self.assertIsNone(report["delivered_elements"])  # the fake .mscz is not a zip

    def test_a_clean_forced_copy_reports_no_content_loss(self):
        _code, report, delivery, _calls = self._run_case(
            reviewed_verifier=[],
            forced_notes=["normalized 3 explicit duration(s)", "DEFERRED m9 staff 1: retime"],
        )
        self.assertEqual(report["content_loss"]["count"], 0)
        self.assertEqual(delivery["content_loss"]["count"], 0)
        self.assertFalse(any(text.startswith("content loss") for text in report["findings"]))

    def test_numbering_offset_reaches_report_labels_and_proof_sheets(self):
        m8 = {"code": "tuplet-structure", "measure": 8, "detail": "orphan time-modification"}
        _code, report, _delivery, calls = self._run_case(
            reviewed_verifier=[m8],
            forced_verifier=[m8],
            extra_args=["--accept-verifier", "m8:tuplet-structure"],
            facts_extra={"numbering": {"printed_offset": 1, "note": "print omits the pickup"}},
        )
        self.assertEqual(report["numbering"]["printed_offset"], 1)
        self.assertTrue(any("m8 (print 7):tuplet-structure" in text for text in report["findings"]))
        sheet_calls = [cmd for cmd in calls if "review_sheet.py" in " ".join(cmd)]
        self.assertEqual(len(sheet_calls), 1)
        self.assertIn("--printed-offset", sheet_calls[0])
        self.assertEqual(sheet_calls[0][sheet_calls[0].index("--printed-offset") + 1], "1")

    def test_without_numbering_no_offset_is_passed_to_proof_sheets(self):
        _code, report, _delivery, calls = self._run_case(reviewed_verifier=[])
        self.assertEqual(report["numbering"], {})
        sheet_calls = [cmd for cmd in calls if "review_sheet.py" in " ".join(cmd)]
        self.assertNotIn("--printed-offset", sheet_calls[0])

    def test_accept_reason_is_printed_once_for_all_findings_it_covers(self):
        m18 = {"code": "chord-member-mismatch", "measure": 18, "detail": "a"}
        m19 = {"code": "chord-member-mismatch", "measure": 19, "detail": "b"}
        self._run_case(
            reviewed_verifier=[m18, m19],
            forced_verifier=[m18, m19],
            extra_args=["--accept-verifier", "18:chord-member-mismatch,19:chord-member-mismatch",
                        "--accept-reason", "one shared rationale"],
        )
        self.assertEqual(self.last_stdout.count("one shared rationale"), 1)
        self.assertEqual(self.last_stdout.count("accepted finding ["), 4)
        self.assertIn("accept reason: one shared rationale", self.last_stdout)

    def test_dev_preset_is_recorded_and_skips_the_heavy_stages(self):
        code, report, delivery, calls = self._run_case(
            reviewed_verifier=[],
            extra_args=["--dev"],
        )

        self.assertEqual(code, 0)
        self.assertEqual(report["preset"], "dev")
        self.assertEqual(delivery["preset"], "dev")
        self.assertTrue(report["interim"])
        self.assertIn("forced-truncation tree", report["artifacts_missing"])
        self.assertIsNone(report.get("forced_truncation"))
        self.assertNotIn("sheets", report)
        self.assertNotIn("confidence", report)
        self.assertFalse(any("review_sheet.py" in part for cmd in calls for part in cmd))
        self.assertFalse(any("--truncate-overfull" in cmd for cmd in calls))

    def test_brief_explains_a_nonzero_exit_on_a_ready_delivery(self):
        m39 = {"code": "tuplet-structure", "measure": 39, "detail": "chord members disagree"}
        m101 = {"code": "mscx-measure-length", "measure": 101, "detail": "irregular"}
        _code, report, _delivery, _calls = self._run_case(
            reviewed_verifier=[m39, m101],
            forced_verifier=[m39],
            forced_notes=["m101 staff 1: 4.5->4 beats; remove 0.5"],
            extra_args=["--accept-verifier", "m39:tuplet-structure", "--brief"],
        )
        out = self.last_stdout
        self.assertTrue(report["ready"], report["blockers"])
        self.assertIn("content_loss: count=1 measures=[m101] spanner_risks=0", out)
        self.assertIn("delivered: unavailable", out)
        self.assertIn("exit note: pipeline_exit=1 is the untruncated reviewed run's", out)
        self.assertIn("1 finding(s) accepted by the reviewer (tuplet-structure)", out)
        self.assertIn("mscx-measure-length) trimmed/retimed in the editable copy", out)
        self.assertIn("delivered .mscz verifier reports 0 unaccepted finding(s)", out)

    def test_accepted_finding_with_forced_exit_zero_allows_ready(self):
        m39 = {"code": "tuplet-structure", "measure": 39, "detail": "chord members disagree"}
        m101 = {"code": "mscx-measure-length", "measure": 101, "detail": "irregular"}
        code, report, delivery, _calls = self._run_case(
            reviewed_verifier=[m39, m101],
            forced_verifier=[m39],
            forced_notes=["m101 staff 1: 4.5->4 beats; remove 0.5"],
            forced_exit=0,
            extra_args=["--accept-verifier", "m39:tuplet-structure"],
        )
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        self.assertTrue(delivery["ready"])
        self.assertFalse(report["semantic_authority"])
        self.assertEqual(report["forced_truncation"]["status"], "applied")
        self.assertEqual(len(report["accepted_findings"]), 2)

    def test_unaccepted_finding_with_forced_exit_zero_still_blocks(self):
        m39 = {"code": "tuplet-structure", "measure": 39, "detail": "chord members disagree"}
        m36 = {"code": "direction-conflict", "measure": 36, "detail": "octave-shift vs pedal"}
        code, report, delivery, _calls = self._run_case(
            reviewed_verifier=[m39, m36],
            forced_verifier=[m39, m36],
            forced_notes=["m101 staff 1: 4.5->4 beats; remove 0.5"],
            forced_exit=0,
            extra_args=["--accept-verifier", "m39:tuplet-structure"],
        )
        self.assertNotEqual(code, 0)
        self.assertFalse(report["ready"])
        self.assertFalse(delivery["ready"])

    def test_pad_last_measure_forwards_to_reviewed_and_forced_cli(self):
        code, report, _delivery, calls = self._run_case(
            reviewed_verifier=[],
            # The reviewed run is clean, so the forced tree is only built on request.
            extra_args=["--pad-last-measure", "--always-forced-truncation"],
        )
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"])
        cli_calls = [cmd for cmd in calls if "scorepipe.cli" in cmd]
        reviewed_and_forced = [cmd for cmd in cli_calls if "--facts" in cmd]
        self.assertEqual(len(reviewed_and_forced), 2)
        for cmd in reviewed_and_forced:
            self.assertIn("--pad-last-measure", cmd)

    def test_invalid_accept_verifier_syntax_fails_argument_parsing(self):
        with self.assertRaises(SystemExit) as raised:
            review_script.main(
                [
                    "dummy.pdf",
                    "--pages",
                    "pages",
                    "--outdir",
                    "out",
                    "--accept-verifier",
                    "130",
                ]
            )
        self.assertNotEqual(raised.exception.code, 0)

    def test_review_brief_prints_compact_summary(self):
        code, report, _delivery, _calls = self._run_case(
            reviewed_verifier=[],
            extra_args=["--brief"],
        )
        out = self.last_stdout
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"])
        self.assertIn("review ready: True", out)
        self.assertIn("verifier: reviewed_codes=[none]", out)
        self.assertIn("blockers: none", out)

    def test_accept_verifier_file_json_and_text_with_per_entry_reasons(self):
        m18 = {"code": "chord-member-mismatch", "measure": 18, "detail": "chord members disagree"}
        m130 = {"code": "measure-length", "measure": 130, "detail": "short voice"}
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            json_file = tmp_dir / "accept.json"
            json_file.write_text(
                json.dumps(
                    {
                        "accepted": [
                            {"measure": 18, "code": "chord-member-mismatch", "reason": "sounding duration verified"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            txt_file = tmp_dir / "accept.txt"
            txt_file.write_text(
                "# comment line\n\nm130:measure-length  # cadenza bar\n",
                encoding="utf-8",
            )
            code, report, delivery, _calls = self._run_case(
                reviewed_verifier=[m18, m130],
                forced_verifier=[m18, m130],
                extra_args=[
                    "--accept-verifier-file",
                    str(json_file),
                    "--accept-verifier-file",
                    str(txt_file),
                    "--accept-reason",
                    "fallback reason",
                ],
            )
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"], report["blockers"])
        self.assertTrue(delivery["ready"])
        reasons = {
            (item["measure"], item["code"]): item.get("reason")
            for item in report["accepted_findings"]
        }
        self.assertEqual(reasons[(18, "chord-member-mismatch")], "sounding duration verified")
        self.assertEqual(reasons[(130, "measure-length")], "cadenza bar")

    def test_accept_verifier_rejects_wildcards_in_cli_and_file(self):
        with self.assertRaises(SystemExit) as raised:
            review_script.main(
                [
                    "dummy.pdf",
                    "--pages",
                    "pages",
                    "--outdir",
                    "out",
                    "--accept-verifier",
                    "*:tuplet-structure",
                ]
            )
        self.assertNotEqual(raised.exception.code, 0)
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "wild.txt"
            bad_file.write_text("18:*\n", encoding="utf-8")
            with self.assertRaises(SystemExit) as raised_file:
                review_script.main(
                    [
                        "dummy.pdf",
                        "--pages",
                        "pages",
                        "--outdir",
                        "out",
                        "--accept-verifier-file",
                        str(bad_file),
                    ]
                )
            self.assertNotEqual(raised_file.exception.code, 0)

    def test_reuse_mechanical_hits_cache_and_rebuilds_when_pages_change(self):
        from scorepipe.review import ReviewHooks

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdf = tmp_path / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            pages = tmp_path / "pages"
            pages.mkdir()
            page_xml = (
                '<score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
                '<time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type></note>'
                '</measure></part></score-partwise>'
            )
            p1 = pages / "page_p01.musicxml"
            p1.write_text(page_xml, encoding="utf-8")
            facts_dir = tmp_path / "facts"
            facts_dir.mkdir()
            (facts_dir / "agent-page01.json").write_text(
                json.dumps(
                    {
                        "producer": {"name": "agent-visual", "pages": [1]},
                        "credits": [],
                        "marks": [],
                        "unresolved": [],
                        "corrections": [],
                    }
                ),
                encoding="utf-8",
            )
            outdir = (tmp_path / "out").resolve()
            calls: list[list[str]] = []

            def fake_run(cmd: list[str], cwd: Path) -> int:
                calls.append([str(part) for part in cmd])
                if "scorepipe.cli" in cmd:
                    out_xml = Path(cmd[cmd.index("-o") + 1])
                    rep_json = Path(cmd[cmd.index("--report") + 1])
                    out_xml.parent.mkdir(parents=True, exist_ok=True)
                    out_xml.write_text(page_xml, encoding="utf-8")
                    rep_json.write_text(
                        json.dumps({"verifier": [], "trace": [], "phases": []}),
                        encoding="utf-8",
                    )
                    if "--mscz-out" in cmd:
                        mscz = Path(cmd[cmd.index("--mscz-out") + 1])
                        mscz.parent.mkdir(parents=True, exist_ok=True)
                        mscz.write_bytes(b"MSCZ")
                elif cmd[0] == "musescore":
                    pdf_out = Path(cmd[cmd.index("-o") + 1])
                    pdf_out.parent.mkdir(parents=True, exist_ok=True)
                    pdf_out.write_bytes(b"%PDF")
                elif "review_sheet.py" in " ".join(cmd):
                    sheets_dir = Path(cmd[cmd.index("--out") + 1])
                    sheets_dir.mkdir(parents=True, exist_ok=True)
                    (sheets_dir / "review-sheets.pdf").write_bytes(b"%PDF")
                return 0

            def fake_render(pdf_path: Path, target_dir: Path) -> int:
                target_dir.mkdir(parents=True, exist_ok=True)
                (target_dir / "source-1.png").write_bytes(b"PNG")
                return 1

            hooks = ReviewHooks(
                run=fake_run,
                pdf_pages=lambda _pdf: 1,
                render_pages=fake_render,
                find_musescore=lambda _e=None: "musescore",
                confidence_map=lambda _p, _o: {"status": "skipped"},
            )
            base_args = [
                str(pdf),
                "--pages",
                str(pages),
                "--facts-dir",
                str(facts_dir),
                "--outdir",
                str(outdir),
                "--musescore",
                "musescore",
            ]
            # 1st run: builds mechanical baseline and writes stamp
            repo_root = review_script.ROOT
            args1 = review_script._build_parser().parse_args(base_args)
            self.assertEqual(
                review_script.run_review(args1, python="python", musescore="musescore", root=repo_root, scripts_dir=repo_root / "scripts", hooks=hooks),
                0,
            )
            self.assertTrue((outdir / "mechanical" / "baseline-stamp.json").is_file())
            mech_calls_1 = [c for c in calls if "scorepipe.cli" in c and str(outdir / "mechanical") in " ".join(c)]
            self.assertEqual(len(mech_calls_1), 1)

            # 2nd run with --reuse-mechanical: skips mechanical scorepipe.cli
            calls.clear()
            args2 = review_script._build_parser().parse_args([*base_args, "--reuse-mechanical"])
            self.assertEqual(
                review_script.run_review(args2, python="python", musescore="musescore", root=repo_root, scripts_dir=repo_root / "scripts", hooks=hooks),
                0,
            )
            mech_calls_2 = [c for c in calls if "scorepipe.cli" in c and str(outdir / "mechanical") in " ".join(c)]
            self.assertEqual(len(mech_calls_2), 0)
            rep2 = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            self.assertTrue(rep2["mechanical"].get("reused"))

            # 3rd run after modifying page XML: cache miss, rebuilds mechanical baseline
            calls.clear()
            p1.write_text(page_xml.replace("<step>C</step>", "<step>D</step>"), encoding="utf-8")
            args3 = review_script._build_parser().parse_args([*base_args, "--reuse-mechanical"])
            self.assertEqual(
                review_script.run_review(args3, python="python", musescore="musescore", root=repo_root, scripts_dir=repo_root / "scripts", hooks=hooks),
                0,
            )
            mech_calls_3 = [c for c in calls if "scorepipe.cli" in c and str(outdir / "mechanical") in " ".join(c)]
            self.assertEqual(len(mech_calls_3), 1)
            rep3 = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            self.assertNotIn("reused", rep3["mechanical"])

            # 4th run with no flag at all: reusing a matching baseline is the default, because the
            # baseline this run would rebuild is byte-for-byte the tree already on disk.
            calls.clear()
            args4 = review_script._build_parser().parse_args(base_args)
            self.assertEqual(
                review_script.run_review(args4, python="python", musescore="musescore", root=repo_root, scripts_dir=repo_root / "scripts", hooks=hooks),
                0,
            )
            mech_calls_4 = [c for c in calls if "scorepipe.cli" in c and str(outdir / "mechanical") in " ".join(c)]
            self.assertEqual(len(mech_calls_4), 0)
            rep4 = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            self.assertTrue(rep4["mechanical"].get("reused"))

            # 5th run: --no-reuse-mechanical forces the rebuild a diagnostic run needs.
            calls.clear()
            args5 = review_script._build_parser().parse_args([*base_args, "--no-reuse-mechanical"])
            self.assertEqual(
                review_script.run_review(args5, python="python", musescore="musescore", root=repo_root, scripts_dir=repo_root / "scripts", hooks=hooks),
                0,
            )
            mech_calls_5 = [c for c in calls if "scorepipe.cli" in c and str(outdir / "mechanical") in " ".join(c)]
            self.assertEqual(len(mech_calls_5), 1)
            rep5 = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            self.assertNotIn("reused", rep5["mechanical"])


class MusescoreVersionTest(_TempWorkMixin, unittest.TestCase):
    """The delivery has to say which MuseScore build rendered it."""

    def test_version_is_read_from_the_delivered_archive(self):
        import zipfile

        from scorepipe.review.runner import _musescore_version

        work = self._work("provenance")
        mscz = work / "score.mscz"
        with zipfile.ZipFile(mscz, "w") as archive:
            archive.writestr(
                "score.mscx",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<museScore version="4.60"><programVersion>4.6.5</programVersion>'
                "<Score/></museScore>",
            )
        self.assertEqual(_musescore_version(mscz), "4.6.5")

    def test_a_damaged_or_missing_archive_reports_no_version(self):
        from scorepipe.review.runner import _musescore_version

        work = self._work("provenance-bad")
        broken = work / "score.mscz"
        broken.write_bytes(b"not a zip")
        self.assertIsNone(_musescore_version(broken))
        self.assertIsNone(_musescore_version(work / "absent.mscz"))
        self.assertIsNone(_musescore_version(None))


if __name__ == "__main__":
    unittest.main()
