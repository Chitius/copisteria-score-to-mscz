"""Regression tests for the operator-script batches: config priority, JSON output, accept subset.

Three audited defects live here:

* ``scripts/convert.py`` read ``env.local.json`` before the environment, contradicting AGENTS.md
  ("CLI > environment > env.local.json > autodetect").
* ``scripts/preflight.py --json`` printed human progress lines to stdout after the JSON array, so
  ``json.loads``/``jq`` choked on the pipe.
* ``scripts/notation_patches.py accept --indices`` validated the whole payload, so every patch left
  ``proposed`` failed ``require_acceptance`` even though the caller only promoted a subset.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from scripts import convert as convert_script
from scripts import notation_patches as patch_script
from scripts import preflight as preflight_script
from scripts import review as review_script

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"
ENV_VARIABLES = ("SCOREPIPE_PYTHON", "COPISTERIA_PYTHON", "COPISTERIA_REPO", "MUSESCORE_EXE")


@contextmanager
def isolated_environment(**values):
    """Set exactly the SCOREPIPE_*/COPISTERIA_* variables a test needs.

    The suite may run on a workstation whose environment already points at a real interpreter or
    MuseScore; leaking those would make the priority assertions depend on the machine.
    """
    saved = {name: os.environ.get(name) for name in ENV_VARIABLES}
    for name in ENV_VARIABLES:
        os.environ.pop(name, None)
    try:
        for name, value in values.items():
            os.environ[name] = value
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


class _TempCase(unittest.TestCase):
    def _tmp(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


class ConvertConfigPriorityTest(_TempCase):
    """AGENTS.md: CLI flag > environment variable > env.local.json > autodetect."""

    def _run_convert(self, work: Path, *, argv: list[str] | None = None, env_payload: dict | None = None):
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        env_file = work / "env.local.json"
        env_file.write_text(json.dumps(env_payload or {}), encoding="utf-8")
        outdir = work / "out"
        page_dir = outdir / "work" / "copisteria"
        page_dir.mkdir(parents=True, exist_ok=True)
        (page_dir / "page1.musicxml").write_text("<score-partwise/>", encoding="utf-8")
        calls: list[list[str]] = []

        def fake_run(command, cwd, tolerate=False):
            calls.append([str(part) for part in command])
            if "scorepipe.cli" in command:
                Path(command[command.index("-o") + 1]).write_text("musicxml", encoding="utf-8")
                Path(command[command.index("--report") + 1]).write_text("{}", encoding="utf-8")
            return 0, ""

        with (
            patch.object(convert_script, "_run", side_effect=fake_run),
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(
                convert_script, "_find_musescore", side_effect=lambda explicit: explicit
            ) as probe,
        ):
            code = convert_script.main(
                [
                    str(source),
                    "--outdir",
                    str(outdir),
                    "--env",
                    str(env_file),
                    "--no-mscz",
                    *(argv or []),
                ]
            )
        return code, calls, probe

    @staticmethod
    def _scorepipe_call(calls):
        return next(command for command in calls if "scorepipe.cli" in command)

    def test_environment_variables_beat_the_env_file(self):
        work = self._tmp()
        with isolated_environment(
            SCOREPIPE_PYTHON="env-pipeline",
            COPISTERIA_PYTHON="env-omr",
            COPISTERIA_REPO="env-repo",
            MUSESCORE_EXE="env-mscore",
        ):
            code, calls, probe = self._run_convert(
                work,
                argv=["--converter", "legacy.py"],
                env_payload={
                    "python": "file-pipeline",
                    "omr_python": "file-omr",
                    "copisteria_repo": "file-repo",
                    "musescore": "file-mscore",
                },
            )

        self.assertEqual(code, 0)
        self.assertEqual(self._scorepipe_call(calls)[0], "env-pipeline")
        omr_call = next(command for command in calls if command[0] == "env-omr")
        self.assertEqual(omr_call[omr_call.index("--repo") + 1], "env-repo")
        probe.assert_called_once_with("env-mscore")

    def test_log_file_mirrors_the_run_output(self):
        """A conversion log is where the per-page OMR counters survive the terminal."""
        work = self._tmp()
        log = work / "logs" / "convert.log"
        repo = work / "repo"
        repo.mkdir()
        code, _calls, _probe = self._run_convert(
            work,
            argv=["--converter", "legacy.py", "--log-file", str(log)],
            env_payload={"python": "pipeline", "omr_python": "omr", "copisteria_repo": str(repo)},
        )
        self.assertEqual(code, 0)
        self.assertTrue(log.is_file(), "the log's parent directory must be created")
        text = log.read_text(encoding="utf-8")
        self.assertIn("musicxml:", text, "the run's artifact lines reach the log")
        self.assertIn("manifest:", text)

    def test_cli_flags_beat_environment_variables_and_the_env_file(self):
        work = self._tmp()
        with isolated_environment(
            SCOREPIPE_PYTHON="env-pipeline",
            COPISTERIA_PYTHON="env-omr",
            COPISTERIA_REPO="env-repo",
            MUSESCORE_EXE="env-mscore",
        ):
            code, calls, probe = self._run_convert(
                work,
                argv=[
                    "--converter",
                    "legacy.py",
                    "--python",
                    "cli-pipeline",
                    "--omr-python",
                    "cli-omr",
                    "--repo",
                    "cli-repo",
                    "--musescore",
                    "cli-mscore",
                ],
                env_payload={
                    "python": "file-pipeline",
                    "omr_python": "file-omr",
                    "copisteria_repo": "file-repo",
                    "musescore": "file-mscore",
                },
            )

        self.assertEqual(code, 0)
        self.assertEqual(self._scorepipe_call(calls)[0], "cli-pipeline")
        omr_call = next(command for command in calls if command[0] == "cli-omr")
        self.assertEqual(omr_call[omr_call.index("--repo") + 1], "cli-repo")
        probe.assert_called_once_with("cli-mscore")

    def test_env_file_still_supplies_defaults_when_the_environment_is_clean(self):
        work = self._tmp()
        with isolated_environment():
            code, calls, probe = self._run_convert(
                work,
                argv=["--converter", "legacy.py"],
                env_payload={
                    "python": "file-pipeline",
                    "omr_python": "file-omr",
                    "copisteria_repo": "file-repo",
                    "musescore": "file-mscore",
                },
            )

        self.assertEqual(code, 0)
        self.assertEqual(self._scorepipe_call(calls)[0], "file-pipeline")
        omr_call = next(command for command in calls if command[0] == "file-omr")
        self.assertEqual(omr_call[omr_call.index("--repo") + 1], "file-repo")
        probe.assert_called_once_with("file-mscore")


class PreflightJsonOutputTest(_TempCase):
    """``--json`` must leave stdout a single parseable JSON array."""

    def _run(
        self,
        work: Path,
        *,
        repo,
        extra: list[str] | None = None,
        musescore: str | None = "musescore",
        weights: bool = True,
    ):
        # An explicitly named --env must exist (a typo is an error, an absent autodetected
        # env.local.json is not), so the fixture writes the empty file the CLI expects.
        env_file = work / "env.local.json"
        env_file.write_text("{}", encoding="utf-8")
        if repo is not None and weights:
            models = repo / "models"
            models.mkdir(parents=True, exist_ok=True)
            (models / "evidence.pt").write_bytes(b"pt")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(preflight_script, "_run", return_value=(True, "3.12.7")),
            patch.object(preflight_script, "_find_musescore", return_value=musescore),
            patch.object(preflight_script.shutil, "which", side_effect=lambda name: f"/poppler/{name}"),
            patch.object(preflight_script, "_find_repo", return_value=repo),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = preflight_script.main(
                [
                    "--env",
                    str(env_file),
                    "--python",
                    "pipeline-python",
                    "--omr-python",
                    "omr-python",
                    *(extra or []),
                ]
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_json_mode_stdout_is_only_the_json_array(self):
        work = self._tmp()
        saved = work / "saved.json"
        code, out, err = self._run(
            work, repo=work / "copisteria-checkout", extra=["--json", "--save", str(saved)]
        )

        checks = json.loads(out)  # the whole stdout, not a prefix
        self.assertEqual(code, 0)
        self.assertIsInstance(checks, list)
        self.assertTrue(any(check["name"] == "pipeline python" for check in checks))
        self.assertNotIn("saved:", out)
        self.assertNotIn("environment ready", out)
        self.assertIn("saved:", err)
        self.assertIn("environment ready", err)
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8"))["python"], "pipeline-python")

    def test_json_mode_failure_message_goes_to_stderr_too(self):
        work = self._tmp()
        code, out, err = self._run(work, repo=None, extra=["--json"])

        checks = json.loads(out)
        self.assertEqual(code, 1)
        self.assertIsInstance(checks, list)
        self.assertNotIn("missing required", out)
        self.assertIn("missing required: copisteria source", err)

    def test_table_mode_still_prints_human_output_to_stdout(self):
        work = self._tmp()
        code, out, err = self._run(work, repo=work / "copisteria-checkout")

        self.assertEqual(code, 0)
        self.assertIn("[OK ] pipeline python", out)
        self.assertIn("environment ready", out)
    def test_full_mode_requires_musescore(self):
        work = self._tmp()
        code, _out, err = self._run(
            work, repo=work / "copisteria-checkout", musescore=None, extra=["--json"]
        )
        self.assertEqual(code, 1)
        self.assertIn("MuseScore 4", err)

    def test_musicxml_only_allows_missing_musescore(self):
        work = self._tmp()
        code, out, _err = self._run(
            work,
            repo=work / "copisteria-checkout",
            musescore=None,
            extra=["--musicxml-only", "--json"],
        )
        self.assertEqual(code, 0)
        checks = {check["name"]: check for check in json.loads(out)}
        self.assertFalse(checks["MuseScore 4"]["required"])

    def test_musicxml_only_still_requires_weights(self):
        work = self._tmp()
        code, _out, err = self._run(
            work,
            repo=work / "copisteria-checkout",
            musescore=None,
            weights=False,
            extra=["--musicxml-only", "--json"],
        )
        self.assertEqual(code, 1)
        self.assertIn("copisteria weights", err)


def _dynamic_patch(measure: int, mark: str) -> dict:
    return {
        "op": "dynamic",
        "measure": measure,
        "beat": 0,
        "staff": 1,
        "mark": mark,
        "status": "proposed",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": f"{mark} printed on m{measure}",
    }


class PatchesAcceptSubsetTest(_TempCase):
    """``accept --indices`` promotes a subset without failing on the untouched proposals."""

    def _payload_file(self, work: Path) -> Path:
        source = work / "patches.json"
        source.write_text(
            json.dumps({"patches": [_dynamic_patch(1, "pp"), _dynamic_patch(2, "ff")]}),
            encoding="utf-8",
        )
        return source

    def _accept(self, work: Path, indices: list[str]):
        source = self._payload_file(work)
        out = work / "accepted.json"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = patch_script.main(
                [
                    "accept",
                    "--patches",
                    str(source),
                    "--musicxml",
                    str(FIXTURE),
                    "--indices",
                    *indices,
                    "--reviewer",
                    "bob",
                    "-o",
                    str(out),
                ]
            )
        return code, out, stdout.getvalue()

    def test_accepting_one_index_keeps_the_other_proposed_patch_in_the_output(self):
        work = self._tmp()
        code, out, text = self._accept(work, ["0"])

        self.assertEqual(code, 0, text)
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(len(written["patches"]), 2)
        self.assertEqual(written["patches"][0]["status"], "accepted")
        self.assertEqual(written["patches"][0]["accepted_by"], "bob")
        self.assertEqual(written["patches"][1]["status"], "proposed")
        self.assertNotIn("accepted_by", written["patches"][1])

    def test_a_range_promotes_every_index_it_names(self):
        work = self._tmp()
        code, out, text = self._accept(work, ["0-1"])

        self.assertEqual(code, 0, text)
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([patch["status"] for patch in written["patches"]], ["accepted", "accepted"])

    def test_a_comma_list_promotes_every_index_it_names(self):
        work = self._tmp()
        code, out, text = self._accept(work, ["0,1"])

        self.assertEqual(code, 0, text)
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([patch["status"] for patch in written["patches"]], ["accepted", "accepted"])

    def test_a_reversed_range_is_rejected(self):
        work = self._tmp()
        with self.assertRaises(SystemExit) as raised:
            with contextlib.redirect_stdout(io.StringIO()):
                with contextlib.redirect_stderr(io.StringIO()):
                    self._accept(work, ["2-0"])
        self.assertNotEqual(raised.exception.code, 0)

    def test_accepting_a_later_index_also_works(self):
        work = self._tmp()
        code, out, text = self._accept(work, ["1"])

        self.assertEqual(code, 0, text)
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([patch["status"] for patch in written["patches"]], ["proposed", "accepted"])

    def test_out_of_range_index_is_a_clear_error(self):
        work = self._tmp()
        code, out, text = self._accept(work, ["5"])

        self.assertEqual(code, 1)
        self.assertIn("patch index out of range: 5", text)
        self.assertFalse(out.exists())

    def test_duplicate_index_is_a_clear_error(self):
        work = self._tmp()
        code, out, text = self._accept(work, ["0", "0"])

        self.assertEqual(code, 1)
        self.assertIn("duplicate index: 0", text)
        self.assertFalse(out.exists())

    def test_non_integer_index_is_rejected_by_argument_parsing(self):
        work = self._tmp()
        source = self._payload_file(work)
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            patch_script.main(
                [
                    "accept",
                    "--patches",
                    str(source),
                    "--musicxml",
                    str(FIXTURE),
                    "--indices",
                    "zero",
                    "--reviewer",
                    "bob",
                    "-o",
                    str(work / "accepted.json"),
                ]
            )
        self.assertNotEqual(raised.exception.code, 0)


class UnreadableMusicXmlTest(_TempCase):
    """A truncated score is an operator error, not a traceback."""

    def test_map_reports_an_unreadable_file_and_exits_one(self):
        work = self._tmp()
        broken = work / "broken.musicxml"
        broken.write_text("<?xml version=\"1.0\"?><score-partwise>", encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = patch_script.main(["map", "--input", str(broken), "-o", str(work / "map.json")])
        self.assertEqual(code, 1)
        self.assertIn("cannot read", stderr.getvalue())
        self.assertIn(str(broken), stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertFalse((work / "map.json").exists())

    def test_apply_dpi_defaults_to_inference(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as raised:
                patch_script.main(["apply", "--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("infer", stdout.getvalue())


class PatchesAcceptProofTest(_TempCase):
    """``accept`` proves a promotion on a copy before it writes the file.

    A patch can pass schema/anchor validation and still be unwritable at its anchors (a spanner
    whose start and stop collapse onto one beat, a mark the document already carries).  Proving it
    at accept time keeps that failure out of the multi-stage pipeline run that consumes the file.
    """

    def _accept(self, work: Path):
        source = work / "patches.json"
        source.write_text(
            json.dumps({"patches": [_dynamic_patch(1, "pp")]}), encoding="utf-8"
        )
        out = work / "accepted.json"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = patch_script.main(
                [
                    "accept",
                    "--patches",
                    str(source),
                    "--musicxml",
                    str(FIXTURE),
                    "--indices",
                    "0",
                    "--reviewer",
                    "bob",
                    "-o",
                    str(out),
                ]
            )
        return code, out, stdout.getvalue()

    def test_an_unwritable_promotion_is_refused_and_nothing_is_written(self):
        work = self._tmp()
        with patch.object(
            patch_script, "verify_patches", return_value=["patches[0]: stop does not match its start"]
        ):
            code, out, text = self._accept(work)

        self.assertEqual(code, 1)
        self.assertIn("stop does not match its start", text)
        self.assertFalse(out.exists())

    def test_a_promotion_that_verifies_still_writes_the_file(self):
        work = self._tmp()
        code, out, text = self._accept(work)

        self.assertEqual(code, 0, text)
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(written["patches"][0]["status"], "accepted")


class ReviewPresetTest(_TempCase):
    """``--dev`` expands to the fast iteration flags and labels the run; a final run stays plain."""

    def _main(self, work: Path, *extra: str):
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        (pages / "page1.musicxml").write_text("<score-partwise/>", encoding="utf-8")
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        seen: dict = {}

        def fake_run_review(args, **kwargs):
            seen["args"] = args
            return 0

        with (
            isolated_environment(),
            patch.object(review_script, "_default_env_file", return_value=None),
            patch.object(review_script, "run_review", side_effect=fake_run_review),
            patch.object(review_script, "find_musescore", return_value=None),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--outdir",
                    str(work / "out"),
                    *extra,
                ]
            )
        return code, seen["args"]

    def test_dev_preset_expands_to_the_fast_iteration_flags(self):
        code, args = self._main(self._tmp(), "--dev")

        self.assertEqual(code, 0)
        self.assertTrue(args.reuse_mechanical)
        self.assertTrue(args.no_forced_truncation)
        self.assertTrue(args.no_sheets)
        self.assertTrue(args.no_confidence)
        self.assertTrue(args.no_triage)
        self.assertTrue(args.no_notehead_audit)
        self.assertTrue(args.brief)
        self.assertTrue(args.allow_incomplete_delivery)
        self.assertFalse(args.no_mechanical)  # the baseline is reused, not skipped
        self.assertEqual(args.preset, "dev")

    def test_a_final_run_carries_no_preset_and_no_dev_flags(self):
        code, args = self._main(self._tmp())

        self.assertEqual(code, 0)
        self.assertIsNone(args.preset)
        self.assertFalse(args.reuse_mechanical)
        self.assertFalse(args.no_forced_truncation)
        self.assertFalse(args.no_sheets)
        self.assertFalse(args.allow_incomplete_delivery)

    def test_always_forced_truncation_is_parsed_and_off_by_default(self):
        args = review_script._build_parser().parse_args(
            [
                "score.pdf",
                "--pages",
                "pages",
                "--outdir",
                "out",
                "--always-forced-truncation",
            ]
        )
        self.assertTrue(args.always_forced_truncation)
        default = review_script._build_parser().parse_args(
            ["score.pdf", "--pages", "pages", "--outdir", "out"]
        )
        self.assertFalse(default.always_forced_truncation)


if __name__ == "__main__":
    unittest.main()
