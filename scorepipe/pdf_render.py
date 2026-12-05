"""Render one page of a PDF to a PNG, so a probe can look at what a render actually produced.

The review loop ends with "did the mark land where the print has it?", and the only honest answer
is a crop of the delivered ``score.pdf``.  Poppler already renders the source pages for OMR; this
is the same call with a fixed page, kept in one place so a probe does not re-implement the argument
list and the ASCII-path dance.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from .core.process import ascii_safe_path
from .vector_spans import PROBE_TIMEOUT, find_tool, run_tool

#: A rendered probe page is read on screen, never fed back to the OMR detector.
DEFAULT_DPI = 150.0


def render_pdf_page(
    pdf: str | Path,
    page: int,
    *,
    dpi: float = DEFAULT_DPI,
    directory: str | Path | None = None,
    pdftoppm: str | None = None,
) -> tuple[Path, tempfile.TemporaryDirectory | None]:
    """Write ``page`` of ``pdf`` as a PNG and return ``(path, cleanup)``.

    ``cleanup`` is the temporary directory that owns the file when ``directory`` was not given, so
    the caller can release it with ``cleanup.cleanup()``; pass ``directory`` to keep the raster.
    The page number is 1-based, like every other page number in this project.
    """
    if int(page) < 1:
        raise ValueError(f"page numbers are 1-based, got {page}")
    if directory is None:
        cleanup = tempfile.TemporaryDirectory()
        target = Path(cleanup.name)
    else:
        cleanup = None
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
    binary = find_tool("pdftoppm", pdftoppm)
    prefix = target / f"page-{int(page)}"
    with ascii_safe_path(Path(pdf)) as safe_pdf:
        completed = run_tool(
            [
                binary,
                "-r",
                str(float(dpi)),
                "-png",
                "-singlefile",
                "-f",
                str(int(page)),
                "-l",
                str(int(page)),
                str(safe_pdf),
                str(prefix),
            ],
            timeout=PROBE_TIMEOUT,
            what="pdftoppm",
        )
    rendered = prefix.with_suffix(".png")
    if completed.returncode != 0 or not rendered.is_file() or rendered.stat().st_size == 0:
        if cleanup is not None:
            cleanup.cleanup()
        detail = (completed.stderr or "").strip()[:300]
        raise RuntimeError(f"pdftoppm could not render page {page} of {Path(pdf).name}: {detail}")
    return rendered, cleanup


def poppler_available() -> bool:
    """Whether a render can be attempted at all (tests skip instead of failing)."""
    return shutil.which("pdftoppm") is not None
