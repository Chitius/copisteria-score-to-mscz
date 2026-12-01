"""Batch 4a-D3 regressions: console hardening, op list derivation, and the patch retraction trace.

Every case here failed before the batch 4a-D3 fixes except the op-coverage guard:

* ``scorepipe.cli.main`` never called ``harden_stdout()``, so a GBK console could raise
  ``UnicodeEncodeError`` on an unencodable CJK path/title;
* the direction ops applied after the pipeline fixpoint were a hand-copied 12-item tuple instead of
  being derived from ``SUPPORTED_PATCH_OPS``;
* ``apply_patches(..., trace=...)`` had no caller, so a delivered ``report.json`` never said which
  ottava/glissando spans a ``replace``/``remove`` patch deleted.
"""

from __future__ import annotations

import contextlib
import inspect
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import notation_patches as patches_script
from scorepipe import cli
from scorepipe.cli import main
from scorepipe.notation_patches import (
    SUPPORTED_PATCH_OPS,
    apply_patches,
    validate_patches,
)
from test_b3_patches import bar, build, note, ottava, promote

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"
RETRACTED_LINE = "retracted ottava staff=1 number=1 m1b0-m1b1"


class _TempWorkMixin:
    def _work(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


class ConsoleHardeningTest(unittest.TestCase):
    def test_main_reconfigures_a_gbk_console_stream(self):
        """``main`` must harden stdout *before* it prints, not only the operator scripts."""
        buffer = io.BytesIO()
        stream = io.TextIOWrapper(buffer, encoding="gbk")  # strict errors, like a real console
        with patch.object(sys, "stdout", stream), patch.object(sys, "stderr", stream):
            code = main(["--list-passes"])
            stream.flush()
            self.assertEqual(code, 0)
            self.assertEqual(stream.errors, "replace")
        self.assertIn("structural", buffer.getvalue().decode("gbk"))

    def test_harden_stdout_is_inside_the_cli_entry_point(self):
        """``test_console.py`` only scans ``scripts/``; the package CLI has its own entry point."""
        self.assertIn("harden_stdout()", inspect.getsource(cli.main))


class PatchOpCoverageTest(_TempWorkMixin, unittest.TestCase):
    def test_direction_ops_are_derived_from_supported_patch_ops(self):
        self.assertEqual(
            cli.DIRECTION_PATCH_OPS,
            tuple(op for op in SUPPORTED_PATCH_OPS if op not in ("tuplet", "clef")),
        )

    def test_cli_accepts_every_supported_patch_op(self):
        work = self._work()
        patch_path = work / "every-op.json"
        patch_path.write_text(
            json.dumps({"patches": [{"op": op} for op in SUPPORTED_PATCH_OPS]}),
            encoding="utf-8",
        )
        applied: list[str] = []

        def fake_apply(doc, payload, trace=None):
            applied.extend(patch["op"] for patch in payload["patches"])
            return 1

        with (
            patch("scorepipe.cli.validate_patches", return_value=[]),
            patch("scorepipe.cli.apply_patches", side_effect=fake_apply),
            patch("scorepipe.cli.verify_patches", return_value=[]),
        ):
            main([str(FIXTURE), "--patches", str(patch_path), "--check"])

        self.assertEqual(sorted(applied), sorted(SUPPORTED_PATCH_OPS))


class RetractedSpanReportTest(_TempWorkMixin, unittest.TestCase):
    @staticmethod
    def _score_with_ottava():
        """The ``test_b3_patches`` fixture plus one applied 8va over m1 beat 0-1."""
        doc = build(
            bar(1, "".join(note(step, 5, 4) for step in "CDEF"))
            + bar(2, note("G", 5, 16, note_type="whole"), attributes=False)
        )
        payload = {"patches": [promote(ottava(start=(1, 0), end=(1, 1)))]}
        if validate_patches(payload, doc, require_acceptance=True):
            raise AssertionError("fixture ottava patch must validate")
        apply_patches(doc, payload)
        return doc

    def _replace_patch(self, work: Path) -> Path:
        path = work / "replace-ottava.json"
        path.write_text(
            json.dumps(
                {
                    "patches": [
                        promote(ottava(subtype="8vb", start=(1, 0), end=(1, 1), mode="replace"))
                    ]
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_cli_writes_retracted_spans_into_the_report_analysis(self):
        work = self._work()
        source = work / "with-ottava.musicxml"
        self._score_with_ottava().save(source)
        report_path = work / "report.json"

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            main(
                [
                    str(source),
                    "--patches",
                    str(self._replace_patch(work)),
                    "--check",
                    "--report",
                    str(report_path),
                ]
            )

        payload = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertIn(
            {"phase": "patches", "pass": "notation_patches", "notes": [RETRACTED_LINE]},
            payload["analysis"],
        )
        self.assertIn(f"analysis: notation_patches: {RETRACTED_LINE}", buffer.getvalue())

    def test_scripts_apply_prints_the_retracted_spans(self):
        work = self._work()
        source = work / "with-ottava.musicxml"
        self._score_with_ottava().save(source)
        output = work / "replaced.musicxml"

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = patches_script.main(
                [
                    "apply",
                    "--input",
                    str(source),
                    "--patches",
                    str(self._replace_patch(work)),
                    "-o",
                    str(output),
                ]
            )

        self.assertEqual(code, 0, buffer.getvalue())
        self.assertIn(RETRACTED_LINE, buffer.getvalue().splitlines())
        self.assertTrue(output.is_file())

    def test_tie_retraction_has_anchors_without_a_spanner_number(self):
        notes = cli._describe_retracted_spans(
            [
                {
                    "op": "tie",
                    "part": "P1",
                    "staff": "1",
                    "pitch": "B4",
                    "start": {"measure": 1, "beat": 3, "pitch": "B4"},
                    "end": {"measure": 2, "beat": 0, "pitch": "B4"},
                }
            ]
        )
        self.assertEqual(notes, ["retracted tie part=P1 staff=1 pitch=B4 m1b3-m2b0"])

    def test_slur_retraction_has_its_number_and_part(self):
        notes = cli._describe_retracted_spans(
            [
                {
                    "op": "slur",
                    "part": "P1",
                    "staff": "1",
                    "number": "3",
                    "start": {"measure": 1, "beat": 3, "pitch": "B4"},
                    "end": {"measure": 2, "beat": 0, "pitch": "D5"},
                }
            ]
        )
        self.assertEqual(notes, ["retracted slur part=P1 staff=1 number=3 m1b3-m2b0"])

    def test_standalone_apply_uses_the_same_tie_and_slur_format(self):
        trace = [
            {
                "op": "tie",
                "part": "P1",
                "staff": "1",
                "pitch": "B4",
                "start": {"measure": 1, "beat": 3},
                "end": {"measure": 2, "beat": 0},
            },
            {
                "op": "slur",
                "part": "P1",
                "staff": "1",
                "number": "3",
                "start": {"measure": 1, "beat": 3},
                "end": {"measure": 2, "beat": 0},
            },
        ]
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            patches_script._print_retracted_spans(trace)
        self.assertEqual(
            buffer.getvalue().splitlines(),
            [
                "retracted tie part=P1 staff=1 pitch=B4 m1b3-m2b0",
                "retracted slur part=P1 staff=1 number=3 m1b3-m2b0",
            ],
        )


if __name__ == "__main__":
    unittest.main()
