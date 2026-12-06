"""The version lives in one place, and every surface that reports it reads it from there.

A stale hand-typed number is what the bump is supposed to prevent, so the CLI answers and the run
report are checked against ``scorepipe.__version__`` instead of a literal here.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import scorepipe
from scorepipe import cli as cli_module
from scorepipe.core.pipeline import RunReport

ROOT = Path(__file__).resolve().parents[1]

SCRIPT_ENTRY_POINTS = (
    "convert.py",
    "review.py",
    "agent_facts.py",
    "notation_patches.py",
    "page_probe.py",
    "review_sheet.py",
    "review_confidence.py",
    "preflight.py",
)


def _version_of(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *argv, "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class VersionFlagTest(unittest.TestCase):
    def test_the_pipeline_cli_answers_version(self):
        done = _version_of(["-m", "scorepipe.cli"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), f"scorepipe {scorepipe.__version__}")

    def test_every_operator_script_answers_version(self):
        for script in SCRIPT_ENTRY_POINTS:
            with self.subTest(script=script):
                done = _version_of([str(Path("scripts") / script)])
                self.assertEqual(done.returncode, 0, done.stderr)
                name, _, version = done.stdout.strip().rpartition(" ")
                self.assertEqual(name, script)
                self.assertEqual(version, scorepipe.__version__)

    def test_version_is_answered_before_the_required_arguments(self):
        # ``page_probe`` demands a subcommand and ``review`` a PDF; asking for the version must not
        # turn into a usage error.
        done = _version_of([str(Path("scripts") / "review.py")])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("usage:", done.stdout)


class ReportVersionTest(unittest.TestCase):
    def test_the_run_report_records_the_tool_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            cli_module._write_report(RunReport(), str(path))
            payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["tool"], "scorepipe")
        self.assertEqual(payload["tool_version"], scorepipe.__version__)

    def test_a_missing_report_path_writes_nothing(self):
        cli_module._write_report(RunReport(), None)  # `--check` runs keep no report


if __name__ == "__main__":
    unittest.main()
