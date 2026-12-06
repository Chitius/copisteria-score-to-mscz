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
import shutil
import subprocess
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


def poppler_pdftotext() -> str | None:
    """The system ``pdftotext`` **if it is poppler**, otherwise ``None``.

    "The binary exists" is not the question the pipeline asks: this code passes poppler's
    ``-bbox -enc UTF-8``, and a Windows runner also ships xpdf's ``pdftotext``, which answers ``-v``
    with "Glyph & Cog" and rejects those flags.  A test that needs the real tool must check the
    flavour, or it fails on such a runner instead of skipping.
    """
    binary = shutil.which("pdftotext")
    if binary is None:
        return None
    try:
        done = subprocess.run(
            [binary, "-v"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    banner = (done.stdout or "") + (done.stderr or "")
    return binary if "Poppler" in banner else None


#: ``True`` when a poppler ``pdftotext`` is on PATH (the tool the text-layer probes need).
POPPLER_AVAILABLE = poppler_pdftotext() is not None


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


def write_blank_pdf(path: Path, *, pages: int = 1, width: int = 100, height: int = 100) -> Path:
    """A minimal, valid PDF of empty pages.

    Tests that exercise a poppler call (render, text layer) need a real PDF and must not depend on
    a sample document or on a PDF-writing library, so the few objects poppler needs are written
    here: one page object per page, a font and a catalog, with a correct cross-reference table.
    """
    objects: list[str] = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(f'{4 + index} 0 R' for index in range(pages))}] "
        f"/Count {pages} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for _ in range(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            "/Resources << /Font << /F1 3 0 R >> >> >>"
        )

    chunks: list[bytes] = [b"%PDF-1.4\n"]
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(sum(len(chunk) for chunk in chunks))
        chunks.append(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref_offset = sum(len(chunk) for chunk in chunks)
    xref = [f"xref\n0 {len(objects) + 1}\n", "0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n" for offset in offsets)
    xref.append(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n")
    chunks.append("".join(xref).encode("latin-1"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(chunks))
    return path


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
