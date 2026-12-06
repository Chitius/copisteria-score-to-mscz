"""External tool execution: one place for timeouts, encodings and start diagnostics.

The pipeline shells out to MuseScore and to poppler.  A wedged MuseScore export or a
``pdftoppm`` waiting on a half-written PDF used to hang the whole run with no diagnostic,
because :func:`subprocess.run` without ``timeout`` waits forever.  Every call now goes
through :func:`run_tool`, which

* always captures the output as UTF-8 text with ``errors="replace"`` (a poppler warning in
  the system codepage must not turn into a ``UnicodeDecodeError``);
* gives each tool a bounded wall-clock budget (:data:`MUSESCORE_TIMEOUT`,
  :data:`POPPLER_TIMEOUT`, :data:`PDFINFO_TIMEOUT`, ...);
* turns the two failure modes the caller can do nothing about -- a timeout and a binary
  that cannot be started -- into one ``RuntimeError`` that names the tool and says which
  of the two happened.

The helper deliberately calls ``subprocess.run`` (looked up on the module at call time), so
tests that patch ``subprocess.run`` still intercept every call.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: MuseScore renders and exports a whole score in one process: minutes on a large score, but
#: a MuseScore that has not finished after ten of them is wedged, not slow.
MUSESCORE_TIMEOUT = 600.0
#: One poppler call about one page (raster, bbox, single-page SVG).
POPPLER_TIMEOUT = 120.0
#: ``pdfinfo`` only reads the trailer and the page tree: it is fast or it is broken.
PDFINFO_TIMEOUT = 60.0
#: An OMR environment probe (``python -c "import copisteria"``) imports torch and friends.
ENV_PROBE_TIMEOUT = 300.0
#: A whole OMR run over a multi-page score (the same budget ``scorepipe.omr`` documents).
OMR_TIMEOUT = 3600.0

#: Python children launched by the operator scripts, by script name.
#:
#: ``scorepipe.cli`` repairs one score and is bounded like a probe; ``review_sheet.py`` renders
#: every page of the delivered score, which costs what a MuseScore export costs.
_SCRIPT_BUDGETS = {
    "scorepipe.cli": ENV_PROBE_TIMEOUT,
    "review_sheet.py": MUSESCORE_TIMEOUT,
}

#: Names MuseScore ships under (``scorepipe.discovery.EXECUTABLE_NAMES`` covers the rest).
_MUSESCORE_STEMS = frozenset({"musescore", "musescore3", "musescore4", "mscore", "mscore3", "mscore4"})

#: Environment that makes a Python child encode its own stdio as UTF-8.
#:
#: A child inherits the console codepage, so a traceback naming a non-ASCII path is written in that
#: codepage and every unencodable character becomes ``?`` -- precisely the line an operator has to
#: read to tell a path problem from a real one.  Forcing UTF-8 makes the bytes match how
#: :func:`run_tool` decodes them.
_PYTHON_UTF8_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def _python_child_env(command: list[str]) -> dict[str, str] | None:
    """The environment for a Python child, or ``None`` for every other tool.

    Only interpreters are touched: poppler and MuseScore have their own environment contract and
    never print the pipeline's paths, so their calls stay byte-identical.
    """
    if not command:
        return None
    if not Path(command[0]).name.lower().startswith("python"):
        return None
    env = dict(os.environ)
    env.update(_PYTHON_UTF8_ENV)
    return env


def run_tool(
    args,
    *,
    timeout: float,
    what: str,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess:
    """Run one external tool with a wall-clock budget; return its completed process.

    ``what`` is the human-readable name used in the error message (``"pdfinfo"``,
    ``"MuseScore export"``), so a timeout says *which* tool hung instead of just failing.
    A non-zero exit status is **not** an error here: every caller already inspects
    ``returncode`` and raises its own, tool-specific message with the captured stderr.
    """
    command = [str(part) for part in args]
    options: dict = {
        "cwd": str(cwd) if cwd is not None else None,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    child_env = _python_child_env(command)
    if child_env is not None:
        options["env"] = child_env
    try:
        return subprocess.run(command, **options)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{what} timed out after {timeout:g}s") from None
    except OSError as error:
        raise RuntimeError(f"{what} could not start: {error}") from None


def command_label(command) -> str:
    """A short, useful name for a child process, for a timeout message.

    ``python -m scorepipe.cli ...`` reads as ``scorepipe.cli`` and ``python - <<script>>`` as the
    script's file name; anything else is the executable's own name.
    """
    parts = [str(part) for part in command]
    if not parts:
        return "command"
    if len(parts) > 2 and parts[1] == "-m":
        return parts[2]
    for part in parts[1:3]:
        name = Path(part).name
        if name in _SCRIPT_BUDGETS or name.endswith(".py"):
            return name
    return Path(parts[0]).name or parts[0]


def budget_for(command, *, default: float) -> float:
    """The documented wall-clock budget for one external command.

    Two operator scripts (``scorepipe.convert`` and ``scorepipe.review.helpers``) funnel a child
    of unknown kind through one runner, so the budget is chosen from the command itself instead
    of from a parameter every caller would have to remember:

    * MuseScore exports a whole score -> :data:`MUSESCORE_TIMEOUT`;
    * ``python -m scorepipe.cli`` (a repair run) -> :data:`ENV_PROBE_TIMEOUT`;
    * ``review_sheet.py`` (renders every page) -> :data:`MUSESCORE_TIMEOUT`;
    * anything else (an OMR converter, a poppler call) -> the caller's ``default``.
    """
    parts = [str(part) for part in command]
    if not parts:
        return default
    if Path(parts[0]).stem.lower() in _MUSESCORE_STEMS:
        return MUSESCORE_TIMEOUT
    if len(parts) > 2 and parts[1] == "-m":
        return _SCRIPT_BUDGETS.get(parts[2], default)
    for part in parts[1:3]:
        name = Path(part).name
        if name in _SCRIPT_BUDGETS:
            return _SCRIPT_BUDGETS[name]
    return _SCRIPT_BUDGETS.get(Path(parts[0]).name, default)


def _is_windows() -> bool:
    return os.name == "nt"


@contextmanager
def ascii_safe_path(path: str | Path) -> Iterator[Path]:
    """Yield an ASCII-only path on Windows when ``path`` contains non-ASCII characters.

    Poppler tools on Windows can fail to open paths containing non-ASCII characters.
    Pure-ASCII paths, non-Windows platforms, and non-existent paths are yielded untouched
    so callers and mocked-subprocess tests keep their exact argv.
    """
    target = Path(path)
    if not _is_windows() or str(target).isascii() or not target.is_file():
        yield target
        return
    suffix = target.suffix if target.suffix.isascii() else ".pdf"
    with tempfile.TemporaryDirectory(prefix="scorepipe_pdf_") as tmp:
        alias = Path(tmp) / f"input{suffix}"
        try:
            os.link(target, alias)
        except OSError:
            shutil.copy2(target, alias)
        yield alias
