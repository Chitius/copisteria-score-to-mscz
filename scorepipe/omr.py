"""OMR front-end: run an external converter command and return the page files it wrote.

The concrete converter (copisteria or anything else) is supplied by the caller as a command
template with two placeholders, ``{pdf}`` and ``{outdir}``::

    scorepipe score.pdf --omr 'some-omr-wrapper --input {pdf} --outdir {outdir}'

The template is split into an argv list here and handed to :func:`subprocess.run` with
``shell=False``, so a path containing spaces, parentheses, a comma, a single quote or ``&``
reaches the converter exactly as given: nothing is quoted by hand, nothing is expanded by a shell
and the path can never turn into a second argument.  The loader then merges the produced page
MusicXML exactly as if the pages had been passed as a directory; keeping the command external
means the pipeline does not grow a dependency on one particular OMR tool.

This ``{pdf}`` contract is a *wrapper* contract, so the template needs a converter that reads a
PDF itself.  Upstream ``copisteria.pipeline`` reads page *images* (``python -m
copisteria.pipeline <image>... --detector D --out DIR``); for upstream copisteria the built-in
adapter :func:`scorepipe.copisteria.build_copisteria_command` -- already extracting pages with
poppler, applying ``/Rotate`` and the ASCII page-stem rule -- is the supported route, used by
``scripts/convert.py``.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

#: Seconds an OMR run may take before it is killed.  Reading a page at 300 dpi takes minutes, so a
#: normal multi-page run stays far below this; the limit exists because a wedged converter would
#: otherwise block the pipeline forever with no diagnostic.
OMR_TIMEOUT = 3600.0

# Placeholders are replaced by these sentinels *before* the template is split, so a character in a
# real path (space, quote, ampersand) is never seen by the tokenizer.
_PDF_SLOT = "\x01scorepipe-pdf\x01"
_OUTDIR_SLOT = "\x01scorepipe-outdir\x01"


def split_command(template: str) -> list[str]:
    """Split a command template into argv, keeping Windows backslashes literal.

    Deliberately not a POSIX shell: whitespace separates arguments, single and double quotes group
    one argument and are removed, every other character -- backslash included -- is literal, and
    nothing is expanded (``&``, ``|``, ``*``, ``$`` are ordinary characters).  A quoted Windows
    path therefore survives, where ``shlex.split`` would eat its backslashes.
    """
    args: list[str] = []
    current: list[str] = []
    quote = ""
    started = False
    for char in template:
        if quote:
            if char == quote:
                quote = ""
            else:
                current.append(char)
        elif char in "\"'":
            quote, started = char, True
        elif char.isspace():
            if started:
                args.append("".join(current))
                current, started = [], False
        else:
            current.append(char)
            started = True
    if quote:
        raise ValueError(f"unbalanced {quote} in OMR command template: {template!r}")
    if started:
        args.append("".join(current))
    return args


def build_command(command: str, pdf: str | Path, outdir: str | Path) -> list[str]:
    """Substitute ``{pdf}``/``{outdir}`` and return the argv for :func:`subprocess.run`.

    Substitution happens on sentinels, not on the paths: the template is split into words while
    the placeholders are still one harmless token, then each token has its sentinel replaced by the
    path.  A path therefore cannot be re-read as quoting, as a separator or as shell syntax.
    """
    try:
        template = command.format(pdf=_PDF_SLOT, outdir=_OUTDIR_SLOT)
    except (KeyError, IndexError, ValueError) as error:
        raise ValueError(f"OMR command template has an unusable placeholder: {command!r}") from error
    args = [
        arg.replace(_PDF_SLOT, str(pdf)).replace(_OUTDIR_SLOT, str(outdir))
        for arg in split_command(template)
    ]
    if not args:
        raise ValueError("OMR command is empty")
    return args


def _page_sort_key(path: Path) -> tuple[int, str]:
    """Order page files by the page number in the name, not lexicographically.

    A converter names its pages ``score_p1.musicxml`` .. ``score_p10.musicxml`` (no zero padding
    is guaranteed), so plain ``sorted()`` puts page 10 between pages 1 and 2 -- the same trap as
    MuseScore's ``-1.svg`` .. ``-10.svg`` (see :func:`scorepipe.proof_sheet._page_sort_key`).  The
    last digit group of the stem is the page number; a name without digits sorts first, by name.
    """
    numbers = re.findall(r"\d+", path.stem)
    return (int(numbers[-1]) if numbers else 0), path.name


def run_omr(
    command: str,
    pdf: str | Path,
    outdir: str | Path,
    *,
    timeout: float | None = OMR_TIMEOUT,
) -> list[Path]:
    """Run the converter and return the page MusicXML it wrote, in page order.

    More than one ``*.musicxml`` is the normal result -- one file per PDF page -- so they are all
    returned, sorted by page number; a converter that writes a single merged file is fine too.
    """
    destination = Path(outdir)
    destination.mkdir(parents=True, exist_ok=True)
    args = build_command(command, pdf, destination)
    try:
        completed = subprocess.run(
            args,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"OMR command timed out after {timeout:g}s: {' '.join(args)}") from None
    except OSError as error:
        raise RuntimeError(f"OMR command could not start ({args[0]}): {error}") from None
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"OMR command failed ({completed.returncode}): {detail[:800]}")
    pages = sorted(destination.glob("*.musicxml"), key=_page_sort_key)
    if not pages:
        raise RuntimeError(f"OMR command produced no page MusicXML in {destination}")
    return pages


def default_python() -> str:
    return sys.executable
