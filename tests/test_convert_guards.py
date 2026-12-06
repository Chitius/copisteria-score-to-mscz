"""Two guards on the ``convert.py`` command line: a device torch cannot use, and ``--force``.

Both were written after the same run lost time for reasons the output did not explain:

* ``--device cuda`` was accepted, the six pages were rasterised, and then ``torch.load`` failed
  with a message about ``map_location`` that never said which interpreter had no CUDA;
* the 1/48-grid attempt at one bar -- the attempt whose report explained the defect -- was
  overwritten by the 1/240 rerun, because ``--force`` deletes the previous report before it
  writes the new one.
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import convert as convert_script


class DeviceGuardTest(unittest.TestCase):
    def _parser(self):
        return convert_script._build_parser()

    def test_cuda_on_a_cpu_only_interpreter_is_refused_before_any_page_is_read(self):
        with patch.object(convert_script, "_probe_torch_device", return_value="cpu"):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as raised:
                    convert_script._check_cuda_device(self._parser(), "python.exe", "cuda")
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("reports cpu", stderr.getvalue())
        self.assertIn("drop --device", stderr.getvalue())

    def test_an_unreadable_probe_is_still_refused_and_says_so(self):
        with patch.object(convert_script, "_probe_torch_device", return_value=""):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    convert_script._check_cuda_device(self._parser(), "python.exe", "cuda")

    def test_a_working_cuda_device_passes(self):
        with patch.object(convert_script, "_probe_torch_device", return_value="cuda"):
            convert_script._check_cuda_device(self._parser(), "python.exe", "cuda")

    def test_a_cpu_device_is_not_probed_at_all(self):
        with patch.object(convert_script, "_probe_torch_device") as probe:
            convert_script._check_cuda_device(self._parser(), "python.exe", "cpu")
        probe.assert_not_called()

    def test_the_probe_reads_the_last_line_of_stdout(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="warn\ncuda\n", stderr="")
        with patch.object(convert_script, "run_tool", return_value=completed):
            self.assertEqual(convert_script._probe_torch_device("python.exe"), "cuda")

    def test_a_failing_probe_is_an_empty_answer_not_an_exception(self):
        with patch.object(convert_script, "run_tool", side_effect=RuntimeError("no interpreter")):
            self.assertEqual(convert_script._probe_torch_device("python.exe"), "")


class ArchivePreviousTest(unittest.TestCase):
    def test_the_previous_audit_trail_is_kept_under_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            outdir = Path(tmp)
            for name in ("report.json", "delivery.json", "score.musicxml"):
                (outdir / name).write_text("x", encoding="utf-8")
            target = convert_script._archive_previous(outdir)
            self.assertIsNotNone(target)
            self.assertEqual(sorted(path.name for path in target.iterdir()), ["delivery.json", "report.json"])
            self.assertIn("history", target.parts)

    def test_nothing_to_replace_archives_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(convert_script._archive_previous(Path(tmp)))
            self.assertFalse((Path(tmp) / "history").exists())


if __name__ == "__main__":
    unittest.main()
