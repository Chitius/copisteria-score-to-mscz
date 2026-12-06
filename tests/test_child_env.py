"""A Python child has to encode its own diagnostics the way :func:`run_tool` decodes them.

The OMR interpreter is a Python process, so it writes its traceback with the console codepage.  On a
GBK console every character of a non-ASCII path becomes ``?``, so the failing line names the
directory as a row of question marks and reads like a path bug instead of the crash it is.
``PYTHONUTF8``/``PYTHONIOENCODING`` make the child emit UTF-8, which is exactly what the parent
decodes.

Only interpreters are re-encoded: poppler and MuseScore keep their own environment contract, and
their calls must stay byte-identical so the existing argv assertions keep meaning something.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from scorepipe.core.process import _python_child_env, run_tool


class PythonChildEnvTest(unittest.TestCase):
    def test_a_python_interpreter_gets_utf8_stdio(self):
        env = _python_child_env(["python.exe", "-m", "copisteria.pipeline"])
        self.assertIsNotNone(env)
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_the_parent_environment_is_preserved(self):
        with patch.dict("os.environ", {"SOME_TEST_VAR": "kept"}, clear=False):
            env = _python_child_env(["python3", "-c", "pass"])
        self.assertEqual(env["SOME_TEST_VAR"], "kept")

    def test_a_venv_interpreter_is_recognised_by_its_basename(self):
        env = _python_child_env(["path/to/.venv-copisteria/Scripts/python.exe", "-m", "x"])
        self.assertEqual(env["PYTHONUTF8"], "1")

    def test_other_tools_keep_their_own_environment(self):
        self.assertIsNone(_python_child_env(["pdftoppm.exe", "-png"]))
        self.assertIsNone(_python_child_env(["MuseScore4.exe", "-o"]))
        self.assertIsNone(_python_child_env([]))


class RunToolEnvTest(unittest.TestCase):
    def test_run_tool_hands_the_env_to_an_interpreter_child(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run_tool(["python.exe", "-c", "pass"], timeout=5, what="probe")
        self.assertEqual(run.call_args.kwargs["env"]["PYTHONUTF8"], "1")

    def test_run_tool_leaves_a_poppler_child_alone(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run_tool(["pdftoppm.exe", "-png"], timeout=5, what="pdftoppm")
        self.assertNotIn("env", run.call_args.kwargs)

    def test_the_shared_timeout_and_decoding_options_stay(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run_tool(["pdfinfo.exe", "in.pdf"], timeout=7, what="pdfinfo", cwd="/tmp")
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 7)
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")
        self.assertEqual(kwargs["cwd"], "/tmp")


if __name__ == "__main__":
    unittest.main()
