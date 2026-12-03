"""Optional read-only vector-PDF notehead count audit using poppler ``pdftotext -bbox``."""

from __future__ import annotations

import html
import re
import shutil
from collections import Counter
from pathlib import Path

from .core.document import Document
from .core.process import ascii_safe_path, run_tool
from .review_excerpt import page_measure_ranges

SMUFL_NOTEHEADS = {
    "\ue0a0": "other",
    "\ue0a1": "other",
    "\ue0a2": "whole",
    "\ue0a3": "half",
    "\ue0a4": "black",
    "\ue0a9": "other",
    "\ue0aa": "other",
    "\ue0ab": "other",
}

MSCORE2_NOTEHEADS = {
    "\ue12b": "whole",
    "\ue12c": "half",
    "\ue12d": "black",
}

_PAGE_SPLIT = re.compile(r"<page\b[^>]*>(.*?)</page>", re.DOTALL | re.IGNORECASE)
_WORD_TEXT = re.compile(r"<word\b[^>]*>(.*?)</word>", re.DOTALL | re.IGNORECASE)


def parse_bbox_noteheads(bbox_html: str) -> dict:
    """Count SMuFL and MuseScore 2 notehead codepoints per page from ``pdftotext -bbox`` output."""
    page_chunks = _PAGE_SPLIT.findall(bbox_html)
    pages_out: list[dict] = []
    encodings_seen: set[str] = set()
    total_noteheads = 0

    for page_num, chunk in enumerate(page_chunks, start=1):
        counts: Counter[str] = Counter()
        for raw_word in _WORD_TEXT.findall(chunk):
            word = html.unescape(raw_word)
            for ch in word:
                if ch in SMUFL_NOTEHEADS:
                    counts[SMUFL_NOTEHEADS[ch]] += 1
                    encodings_seen.add("smufl")
                elif ch in MSCORE2_NOTEHEADS:
                    counts[MSCORE2_NOTEHEADS[ch]] += 1
                    encodings_seen.add("mscore2")
        page_total = sum(counts.values())
        total_noteheads += page_total
        pages_out.append(
            {
                "page": page_num,
                "whole": counts["whole"],
                "half": counts["half"],
                "black": counts["black"],
                "other": counts["other"],
                "pdf_noteheads": page_total,
            }
        )

    if total_noteheads == 0:
        return {
            "vector_layer": False,
            "encoding": None,
            "page_count": len(page_chunks),
            "total_pdf_noteheads": 0,
            "pages": [],
            "note": "no vector music-font noteheads detected (scan or unsupported font encoding)",
        }

    encoding = (
        next(iter(encodings_seen))
        if len(encodings_seen) == 1
        else ("mixed" if encodings_seen else None)
    )
    return {
        "vector_layer": True,
        "encoding": encoding,
        "page_count": len(page_chunks),
        "total_pdf_noteheads": total_noteheads,
        "pages": pages_out,
    }


def _count_musicxml_notes(
    musicxml_path: str | Path, *, pages_dir: str | Path | None = None
) -> tuple[dict[int, int], dict[int, int], int]:
    """Return ``(pitched_notes_by_page, tie_stops_by_page, total_pitched_notes)``."""
    doc = Document.load(musicxml_path)
    measure_to_page: dict[int, int] = {}
    if pages_dir is not None:
        for entry in page_measure_ranges(pages_dir):
            for num in range(entry["start_measure"], entry["end_measure"] + 1):
                measure_to_page[num] = entry["page"]

    notes_by_page: Counter[int] = Counter()
    tie_stops_by_page: Counter[int] = Counter()
    total = 0
    for _part_id, _part, number, measure in doc.iter_part_measures():
        page_num = measure_to_page.get(number, 1)
        for note in measure.findall("note"):
            if note.find("rest") is not None or note.find("pitch") is None:
                continue
            total += 1
            notes_by_page[page_num] += 1
            if any(t.get("type") == "stop" for t in note.findall("tie")):
                tie_stops_by_page[page_num] += 1
    return dict(notes_by_page), dict(tie_stops_by_page), total


def audit_pdf_noteheads(
    pdf_path: str | Path,
    *,
    musicxml_path: str | Path | None = None,
    pages_dir: str | Path | None = None,
    pdftotext: str | None = None,
) -> dict:
    """Run ``pdftotext -bbox`` on ``pdf_path`` and optionally compare against MusicXML counts."""
    exe = pdftotext or shutil.which("pdftotext")
    if not exe:
        raise RuntimeError("pdftotext not found; install poppler or pass --pdftotext")
    pdf = Path(pdf_path)
    if not pdf.is_file():
        raise RuntimeError(f"PDF not found: {pdf}")
    with ascii_safe_path(pdf) as safe_pdf:
        result = run_tool([exe, "-bbox", str(safe_pdf), "-"], what="pdftotext -bbox", timeout=120.0)
    if result.returncode != 0:
        raise RuntimeError(f"pdftotext failed ({result.returncode}): {result.stderr.strip()}")

    report = parse_bbox_noteheads(result.stdout)
    report["pdf"] = str(pdf)

    if musicxml_path is not None:
        notes_by_page, tie_stops_by_page, total_omr = _count_musicxml_notes(
            musicxml_path, pages_dir=pages_dir
        )
        report["musicxml"] = str(musicxml_path)
        report["total_omr_notes"] = total_omr
        report["total_omr_tie_stops"] = sum(tie_stops_by_page.values())
        if report["vector_layer"]:
            report["total_diff"] = total_omr - report["total_pdf_noteheads"]
            possible_drop_pages: list[int] = []
            for row in report["pages"]:
                p = row["page"]
                omr_n = notes_by_page.get(p, 0) if pages_dir is not None else (
                    total_omr if len(report["pages"]) == 1 else None
                )
                tie_n = tie_stops_by_page.get(p, 0) if pages_dir is not None else (
                    sum(tie_stops_by_page.values()) if len(report["pages"]) == 1 else None
                )
                row["omr_notes"] = omr_n
                row["omr_tie_stops"] = tie_n
                if omr_n is not None:
                    row["diff"] = omr_n - row["pdf_noteheads"]
                    row["possible_dropped_notes"] = omr_n < row["pdf_noteheads"]
                    if row["possible_dropped_notes"]:
                        possible_drop_pages.append(p)
            report["pages_with_possible_drops"] = possible_drop_pages
    return report
