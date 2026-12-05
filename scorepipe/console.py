"""Console hardening shared by the operator scripts.

``print`` raises ``UnicodeEncodeError`` when the terminal code page cannot encode the text.  The
probe helpers decode subprocess output with ``errors="replace"``, so one stray byte becomes
U+FFFD, which the GBK console cannot encode: ``preflight.py`` crashed on exactly that before it
could report anything (measured on a Chinese Windows terminal).  The same applies to printed
paths and agent-supplied Chinese titles in ``review.py``/``agent_facts.py``.

Keep the console encoding as it is -- replacing the *unencodable* characters keeps CJK text
readable where the terminal supports it, while a forced UTF-8 would print mojibake on a GBK
console.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def harden_stdout() -> None:
    """Make ``print`` survive characters the console code page cannot encode."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # e.g. a redirected StringIO in tests
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):  # a closed or detached stream must not break the run
            continue


class TeeStream:
    """A stream that writes to the console and to a UTF-8 log file at once."""

    def __init__(self, console, log):
        self.console = console
        self.log = log

    def write(self, text):
        self.console.write(text)
        self.log.write(text)

    def flush(self):
        self.console.flush()
        self.log.flush()

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self):
        return getattr(self.console, "encoding", "utf-8")


@contextmanager
def tee_stdout(path) -> Iterator[Path]:
    """Mirror everything printed inside the block to ``path`` (UTF-8), console included.

    A long delivery run is where a console line scrolls away unseen: the pagination warning of
    ``--page-breaks-from-scan`` and the per-page OMR counters are only useful if they survive the
    terminal.  Both streams are mirrored, errors included, and the originals are restored even when
    the block raises.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as log:
        original_out, original_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = TeeStream(original_out, log), TeeStream(original_err, log)
        try:
            yield target
        finally:
            sys.stdout, sys.stderr = original_out, original_err
