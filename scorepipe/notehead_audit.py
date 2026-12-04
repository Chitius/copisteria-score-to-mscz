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
_WORD_BOX = re.compile(
    r'<word xMin="([-\d.]+)" yMin="([-\d.]+)" xMax="([-\d.]+)" yMax="([-\d.]+)">([^<]*)</word>',
    re.IGNORECASE,
)

#: OMR detection classes that are one printed notehead (``note_eighth``, ``note_quarter``, ...).
NOTE_DETECTION_PREFIX = "note"

#: A printed notehead counts as paired with a detection when their boxes overlap this far in x.
NOTEHEAD_X_TOLERANCE = 1.5

#: ... and the detection's centre lies this far inside or beside the word's own font box.
NOTEHEAD_Y_TOLERANCE = 6.0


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


def parse_bbox_words(bbox_html: str) -> list[dict]:
    """Every text-layer word of ``pdftotext -bbox`` output with its PDF-point box."""
    out: list[dict] = []
    for page_num, chunk in enumerate(_PAGE_SPLIT.findall(bbox_html), start=1):
        for raw in _WORD_BOX.findall(chunk):
            out.append(
                {
                    "page": page_num,
                    "text": html.unescape(raw[4]),
                    "x0": float(raw[0]), "y0": float(raw[1]), "x1": float(raw[2]), "y1": float(raw[3]),
                }
            )
    return out


def _notehead_codepoints(text: str) -> list[str]:
    return [ch for ch in text if ch in SMUFL_NOTEHEADS or ch in MSCORE2_NOTEHEADS]


def parse_bbox_notehead_words(bbox_html: str) -> list[dict]:
    """Every text-layer word that carries a notehead codepoint, with its PDF-point box.

    A word may carry several codepoints (the noteheads of a chord share one box), so
    ``codepoints`` is a list.  What the box's y means is documented on
    :func:`match_printed_noteheads`.
    """
    out: list[dict] = []
    for word in parse_bbox_words(bbox_html):
        codepoints = _notehead_codepoints(word["text"])
        if codepoints:
            out.append({**word, "codepoints": codepoints})
    return out


def match_printed_noteheads(
    words: list[dict], detections: list[dict], scale: float
) -> tuple[list[dict], int, float | None]:
    """Pair printed noteheads with note detections; returns ``(unmatched, spare, y_offset)``.

    ``detections`` are ``xyxy`` boxes in raster pixels and ``scale`` the raster's pixels per
    point.  Each word needs as many detections as it carries noteheads.  A detection pairs when
    its box overlaps the word's in x *and* its centre lies inside the word's own vertical extent
    (the font box, taller than a staff but far shorter than the distance between systems): every
    system repeats its noteheads at the same x, and without that limit a system with a missing
    detection took its neighbour's and the loss was reported one system away from the paper.
    Among the candidates still free, the one nearest in y pairs, so the members of a chord pair
    one to one.  ``unmatched`` lists the words short of detections with ``missing`` set to how
    many; ``spare`` counts detections no word claimed; ``y_offset`` is the median
    ``detection centre y - word box centre y`` over the pairs (``None`` without pairs).
    """
    boxes = [
        (
            float(item["xyxy"][0]) / scale, float(item["xyxy"][2]) / scale,
            (float(item["xyxy"][1]) + float(item["xyxy"][3])) / 2 / scale,
        )
        for item in detections
        if str(item.get("cls") or "").lower().startswith(NOTE_DETECTION_PREFIX)
        and len(item.get("xyxy") or ()) == 4
    ]
    used = [False] * len(boxes)
    offsets: list[float] = []
    unmatched: list[dict] = []
    for word in sorted(words, key=lambda row: (row["page"], row["y0"], row["x0"])):
        x0, x1 = float(word["x0"]) - NOTEHEAD_X_TOLERANCE, float(word["x1"]) + NOTEHEAD_X_TOLERANCE
        low, high = float(word["y0"]) - NOTEHEAD_Y_TOLERANCE, float(word["y1"]) + NOTEHEAD_Y_TOLERANCE
        centre_y = (float(word["y0"]) + float(word["y1"])) / 2
        paired = 0
        for _ in word["codepoints"]:
            best, best_distance = None, None
            for index, (bx0, bx1, by) in enumerate(boxes):
                if used[index] or bx0 >= x1 or bx1 <= x0 or not low <= by <= high:
                    continue
                distance = abs(by - centre_y)
                if best_distance is None or distance < best_distance:
                    best, best_distance = index, distance
            if best is None:
                continue
            used[best] = True
            paired += 1
            offsets.append(boxes[best][2] - centre_y)
        if paired < len(word["codepoints"]):
            entry = dict(word)
            entry["missing"] = len(word["codepoints"]) - paired
            unmatched.append(entry)
    offsets.sort()
    y_offset = offsets[len(offsets) // 2] if offsets else None
    return unmatched, used.count(False), y_offset


def _count_score_notes(musicxml_path) -> dict[tuple[int, int], int]:
    """Pitched notes of a score per ``(measure number, staff)``, from the merged document."""
    counts: dict[tuple[int, int], int] = {}
    doc = Document.load(musicxml_path)
    for _part_id, _part, number, measure in doc.iter_part_measures():
        for note in measure.findall("note"):
            if note.find("rest") is not None or note.find("pitch") is None:
                continue
            staff = note.findtext("staff") or "1"
            key = (int(number), int(staff) if str(staff).isdigit() else 1)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _detections_per_cell(detections: list[dict], layout: dict) -> dict[tuple[int, int], int]:
    """Note detections per ``(measure, staff)`` of a page layout, each box assigned to the
    measure cell and the nearest staff band it falls in.

    The layout is built on the raster the detections were made from, so both are in that
    raster's pixels and no scaling is needed.
    """
    counts: dict[tuple[int, int], int] = {}
    if layout.get("count_ok") is False:
        return counts
    for system in layout["systems"]:
        bands = system.get("staff_bands_px") or []
        for cell in system["cells"]:
            x0, y0, x1, y1 = cell["bbox_px"]
            for item in detections:
                if not str(item.get("cls") or "").lower().startswith(NOTE_DETECTION_PREFIX):
                    continue
                bx0, by0, bx1, by1 = (float(value) for value in item["xyxy"])
                cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
                if not (x0 <= cx <= x1 and y0 - 4 <= cy <= y1 + 4):
                    continue
                staff = min(
                    range(1, len(bands) + 1),
                    key=lambda index: min(
                        abs(cy - bands[index - 1][0]), abs(cy - bands[index - 1][1])
                    ) if bands else 0,
                    default=1,
                )
                key = (int(cell["measure"]), staff)
                counts[key] = counts.get(key, 0) + 1
    return counts


def locate_unmatched_noteheads(
    bbox_html: str, dets_dir, *, musicxml_dir=None, score_counts: dict | None = None
) -> dict:
    """Where the printed noteheads the OMR has no detection for sit in the score.

    A page count that disagrees with the score only says that *some* note is missing; pairing
    each printed notehead with a detection says which.  For every page with detections the
    noteheads without one are placed on the page layout (system, staff, measure, estimated beat),
    using the raster the detections were made from so the cells and the boxes share one image.
    ``measure`` is ``None`` without ``musicxml_dir`` or when the page's cell count does not match
    its MusicXML.  A notehead listed here was not *detected*; whether the score still lacks it is
    a separate question answered by the page totals (corrections may have restored it).

    With ``score_counts`` (pitched notes per ``(measure, staff)``, see
    :func:`_count_score_notes`) the note detections are also counted per measure and staff, and
    ``measures_short`` lists the cells where the OMR detected more notes than the score holds:
    a note that was detected but did not survive into the MusicXML.
    """
    from .bbox_probe import (
        detection_image,
        detection_dpi,
        discover_detection_paths,
        load_detections,
        px_per_pt,
    )
    from .page_layout import build_layout, locate

    words = parse_bbox_words(bbox_html)
    noteheads = [
        {**word, "codepoints": codepoints}
        for word in words
        for codepoints in [_notehead_codepoints(word["text"])]
        if codepoints
    ]
    pages: list[dict] = []
    unmatched_all: list[dict] = []
    detected: dict[tuple[int, int], int] = {}
    for page, dets_path in sorted(discover_detection_paths(dets_dir).items()):
        page_words = [word for word in noteheads if word["page"] == page]
        if not page_words:
            continue
        detections = load_detections(dets_path)
        scale = px_per_pt(detection_dpi(dets_path))
        unmatched, spare, y_offset = match_printed_noteheads(page_words, detections, scale)
        layout = None
        raster = detection_image(dets_path)
        if musicxml_dir and raster is not None:
            try:
                layout = build_layout(
                    raster,
                    page=page,
                    dets_dir=dets_dir,
                    musicxml_dir=musicxml_dir,
                    words=[word for word in words if word["page"] == page],
                )
            except (OSError, RuntimeError, ValueError) as error:
                pages.append({"page": page, "layout_error": str(error)})
        calibrated = y_offset if y_offset is not None else 0.0
        for word in unmatched:
            entry = {
                "page": page,
                "bbox": [round(value, 1) for value in (word["x0"], word["y0"], word["x1"], word["y1"])],
                "x": round((word["x0"] + word["x1"]) / 2, 1),
                "y": round((word["y0"] + word["y1"]) / 2 + calibrated, 1),
                "codepoints": [f"U+{ord(ch):04X}" for ch in word["codepoints"]],
                "missing": word["missing"],
            }
            if layout is not None and layout.get("count_ok") is not False:
                placed = locate(entry["x"], entry["y"], layout)
                entry.update(
                    {key: placed.get(key) for key in ("system", "staff", "staff_position", "measure", "beat_estimate")}
                )
            unmatched_all.append(entry)
        if layout is not None and score_counts is not None:
            for key, count in _detections_per_cell(detections, layout).items():
                detected[key] = detected.get(key, 0) + count
        pages.append(
            {
                "page": page,
                "printed_noteheads": sum(len(word["codepoints"]) for word in page_words),
                "note_detections": sum(
                    1
                    for item in detections
                    if str(item.get("cls") or "").lower().startswith(NOTE_DETECTION_PREFIX)
                ),
                "noteheads_without_detection": sum(word["missing"] for word in unmatched),
                "detections_without_notehead": spare,
                "y_offset": round(y_offset, 2) if y_offset is not None else None,
            }
        )
    measures_short = [
        {"measure": measure, "staff": staff, "detections": count, "score_notes": score_counts.get((measure, staff), 0)}
        for (measure, staff), count in sorted(detected.items())
        if count > score_counts.get((measure, staff), 0)
    ] if score_counts is not None else []
    return {"pages": pages, "unmatched": unmatched_all, "measures_short": measures_short}


def _attach_score_counts(detail: dict, notes_by_page: dict[int, int]) -> None:
    """Add each page's score note count, so the page says whether a note is still missing.

    The detections are the OMR's raw output; corrections may since have added printed notes, so
    "missing" is judged between what the page prints and what the score holds.
    """
    for row in detail["pages"]:
        score = notes_by_page.get(row["page"])
        row["score_notes"] = score
        if score is not None:
            row["still_missing"] = row["printed_noteheads"] - score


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
    dets_dir: str | Path | None = None,
) -> dict:
    """Run ``pdftotext -bbox`` on ``pdf_path`` and optionally compare against MusicXML counts.

    With ``dets_dir`` (the OMR detection JSON files) the audit also pairs every printed notehead
    with a detection and reports, under ``detail``, the ones the OMR has no detection for and
    where they sit in the score (see :func:`locate_unmatched_noteheads`).
    """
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
    if dets_dir:
        report["detail"] = locate_unmatched_noteheads(
            result.stdout,
            dets_dir,
            musicxml_dir=pages_dir,
            score_counts=_count_score_notes(musicxml_path) if musicxml_path else None,
        )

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
        if "detail" in report:
            _attach_score_counts(report["detail"], notes_by_page)
    return report
