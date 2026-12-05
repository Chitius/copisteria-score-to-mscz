"""Helpers the operator-script tests share.

Each test keeps its own ``fake_run`` on purpose: that function encodes *that* test's contract with
the command line — which flag carries which path, what the run must write, which exit code it
returns — and the bodies genuinely differ (twenty-odd of them, several with different signatures).
What had been copied verbatim lives here instead: the environment isolation, the temp-directory
mixin, and the two writes almost every fake has to perform.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

#: The environment variables the scripts read; a test must not inherit the workstation's values.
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


class TempCase(unittest.TestCase):
    """A test case with a temporary directory it cleans up with itself."""

    def _tmp(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


def write_at(command, flag: str, data: bytes | str) -> Path:
    """Write ``data`` to the path that follows ``flag`` in ``command``.

    That lookup *is* the scripts' contract with the pipeline run (``-o`` is the score, ``--report``
    the run report, ``--mscz-out`` the container), so a fake says which flag it answers for instead
    of repeating the ``index(...) + 1`` dance.
    """
    target = Path(command[command.index(flag) + 1])
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        target.write_bytes(data)
    else:
        target.write_text(data, encoding="utf-8")
    return target


def is_pipeline_run(command) -> bool:
    """True when ``command`` is a ``python -m scorepipe.cli`` invocation."""
    return "scorepipe.cli" in command


def run_pipeline(
    command,
    *,
    payload: dict | None = None,
    musicxml: str = "musicxml",
    exit_code: int = 0,
) -> int:
    """Emulate a ``scorepipe.cli`` run: write ``-o``, ``--report`` and any ``--mscz-out``.

    Returns ``exit_code`` rather than a fixed 0, so a caller keeps its own return shape (some hooks
    want ``(code, output)``).  ``payload`` defaults to a clean run report; pass ``{}`` when the test
    only needs the file to exist.
    """
    write_at(command, "-o", musicxml)
    write_at(command, "--report", json.dumps({"verifier": []} if payload is None else payload))
    if "--mscz-out" in command:
        write_at(command, "--mscz-out", b"mscz")
    return exit_code
