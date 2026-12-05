"""Text-layer facts from a PDF, via poppler's `pdftotext -bbox`.

Two stages, both data-only:

1. `extract_words` reads the PDF text layer into positioned words;
2. `assign_measures` maps a word to a measure using a layout file that gives each measure's
   bounding box on its page (page width/height in PDF points).

The layout file is produced by the OMR/front-end side; this module never guesses a measure from a
word's text alone.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .base import FactSet
from ..core import pdftext
from ..core.process import POPPLER_TIMEOUT, ascii_safe_path, run_tool

#: Environment variable holding a ``pdftotext`` path when no explicit one is passed.
PDFTOTEXT_ENV = "SCOREPIPE_PDFTOTEXT"


def find_pdftotext(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    from_env = os.environ.get(PDFTOTEXT_ENV)
    if from_env:
        return from_env
    found = shutil.which("pdftotext")
    if found:
        return found
    raise RuntimeError(
        f"pdftotext not found: install poppler or pass its path / set {PDFTOTEXT_ENV}"
    )


def extract_words(
    pdf: str | Path, pdftotext: str | None = None, *, page: int | None = None
) -> list[dict]:
    """The PDF's text-layer words as ``{page, text, x0, y0, x1, y1}``, in PDF points.

    The XML is read by :mod:`scorepipe.core.pdftext`, whose docstring says what a box's y is (the
    font box, not a baseline).
    """
    binary = find_pdftotext(pdftotext)
    with ascii_safe_path(pdf) as safe_pdf:
        cmd = [binary]
        if page is not None:
            cmd.extend(["-f", str(int(page)), "-l", str(int(page))])
        cmd.extend(["-bbox", "-enc", "UTF-8", str(safe_pdf), "-"])
        completed = run_tool(
            cmd,
            timeout=POPPLER_TIMEOUT,
            what="pdftotext",
        )
    if completed.returncode != 0:
        raise RuntimeError(f"pdftotext failed: {(completed.stderr or '').strip()[:500]}")
    pages = pdftext.parse_bbox_pages(completed.stdout)
    words: list[dict] = []
    for bbox_page in pages:
        actual_page = int(page) if page is not None else bbox_page.page
        for word in bbox_page.words:
            text = word.text.strip()
            if not text:
                continue
            words.append(
                {
                    "page": actual_page,
                    "text": text,
                    "x0": word.x0,
                    "y0": word.y0,
                    "x1": word.x1,
                    "y1": word.y1,
                }
            )
    return words


def assign_measures(words: list[dict], layout: dict) -> list[dict]:
    """Map each word to the measure whose box contains its centre."""
    boxes: dict[int, list[dict]] = {}
    for page in layout.get("pages") or []:
        boxes[int(page.get("page") or 0)] = list(page.get("measures") or [])
    marks: list[dict] = []
    for word in words:
        center_x = (word["x0"] + word["x1"]) / 2
        center_y = (word["y0"] + word["y1"]) / 2
        for measure in boxes.get(int(word["page"]), []):
            if not (
                float(measure.get("x0", 0)) <= center_x <= float(measure.get("x1", 0))
                and float(measure.get("y0", 0)) <= center_y <= float(measure.get("y1", 0))
            ):
                continue
            marks.append(
                {
                    "measure": int(measure.get("number") or 0),
                    "beat": 0,
                    "placement": "above",
                    "text": word["text"],
                }
            )
            break
    return marks


class PdfTextProducer:
    """A producer over a PDF text layer; marks need a layout, words do not."""

    name = "pdf-text-layer"

    def __init__(
        self,
        pdf: str | Path,
        layout: dict | None = None,
        pdftotext: str | None = None,
    ):
        self.pdf = Path(pdf)
        self.layout = layout
        self.pdftotext = pdftotext

    def produce(self, input_path: Path) -> FactSet:
        words = extract_words(self.pdf, self.pdftotext)
        marks = assign_measures(words, self.layout) if self.layout else []
        return FactSet(marks=marks, words=words, source=str(self.pdf))
