"""Printed tuplet numerals versus the tuplets the score actually holds.

A printed ``11`` over a fast run is a rhythm, not a label: MusicXML expresses it with
``<time-modification>`` (and usually a ``<tuplet>`` bracket).  When the OMR reads the run as plain
equal notes, the page still looks plausible, no verifier complains, and only playback is wrong --
this audit is the read-only way to see it.  It lists every standalone tuplet numeral the PDF's text
layer carries, places it in its measure, and says whether that measure holds any tuplet at all.

The numeral is *evidence*, not a decision: a ``3`` can also be a fingering, so a candidate whose
measure has no tuplet is reported as ``missing`` for a human to confirm on the page, never patched
automatically.

Only a numeral that sits in a system's own vertical band counts.  A page number in the footer (or a
year in a credit block) is the same character as a tuplet numeral, and reporting it as a missing
tuplet hides the real ones behind noise; such words are collected under ``ignored`` with the reason
instead of being dropped silently.
"""

from __future__ import annotations

from pathlib import Path

from .core.document import Document
from .page_layout import SYSTEM_MARK_MARGIN_PT, inside_music_area, system_bands

#: Numerals a printed tuplet bracket can carry (a fingering ``3``/``5`` collides with the first two,
#: which is why the result is advisory).
TUPLET_NUMERALS = frozenset({"3", "5", "6", "7", "9", "11", "13"})


#: A printed numeral sits just outside its staff (above the upper staff of its system, or below the
#: lower one), so a candidate is accepted within that system's band widened by this margin.  Page
#: furniture such as a footer page number lies further out than any real numeral.  The band helper
#: is shared with every other printed-mark audit.
SYSTEM_MARGIN_PT = SYSTEM_MARK_MARGIN_PT


def is_tuplet_numeral(text: str) -> bool:
    """True for a text-layer word that is exactly a tuplet numeral."""
    return (text or "").strip() in TUPLET_NUMERALS


def score_tuplet_measures(musicxml) -> dict[int, int]:
    """How many notes each measure of the score marks as tuplet members.

    A note counts once whether it carries ``<time-modification>``, a ``<tuplet>`` start, or both:
    a hand-written MusicXML may carry one without the other, and either means the measure is not
    plain equal division.
    """
    doc = Document.load(musicxml)
    counts: dict[int, int] = {}
    for _part_id, _part, number, measure in doc.iter_part_measures():
        count = 0
        for note in measure.iter("note"):
            timed = note.find("time-modification") is not None
            bracketed = any(
                (tuplet.get("type") or "start") != "stop" for tuplet in note.iter("tuplet")
            )
            if timed or bracketed:
                count += 1
        if count:
            counts[number] = counts.get(number, 0) + count
    return counts


def audit_printed_tuplets(
    pdf,
    pages_dir,
    musicxml,
    *,
    dets_dir=None,
    musicxml_dir=None,
    printed_offset: int = 0,
) -> dict:
    """Every printed tuplet numeral with its measure and whether the score holds a tuplet there."""
    from .bbox_probe import discover_page_images
    from .page_layout import build_layout, locate
    from .producers.pdf import extract_words

    tuplet_measures = score_tuplet_measures(musicxml)
    images = discover_page_images(pages_dir)
    candidates: list[dict] = []
    ignored: list[dict] = []
    pages: list[dict] = []
    for page in sorted(images):
        page_words = extract_words(pdf, page=page)
        words = [word for word in page_words if is_tuplet_numeral(word.get("text"))]
        layout = None
        try:
            layout = build_layout(
                images[page],
                page=page,
                dets_dir=dets_dir,
                musicxml_dir=musicxml_dir,
                printed_offset=printed_offset,
                words=page_words,
            )
        except Exception:  # a broken page must not hide the others
            layout = None
        bands = system_bands(layout)
        found = 0
        missing = 0
        skipped = 0
        for word in words:
            x = (float(word["x0"]) + float(word["x1"])) / 2.0
            y = (float(word["y0"]) + float(word["y1"])) / 2.0
            if not inside_music_area(y, bands):
                skipped += 1
                ignored.append(
                    {
                        "page": page,
                        "text": word["text"].strip(),
                        "bbox": [word["x0"], word["y0"], word["x1"], word["y1"]],
                        "reason": "outside every system: page furniture (page number, credit), not a tuplet numeral",
                    }
                )
                continue
            placed = locate(x, y, layout) if layout else {}
            measure = placed.get("measure")
            has_tuplet = bool(measure) and measure in tuplet_measures
            if measure and not has_tuplet:
                missing += 1
            if measure:
                found += 1
            candidates.append(
                {
                    "page": page,
                    "text": word["text"].strip(),
                    "bbox": [word["x0"], word["y0"], word["x1"], word["y1"]],
                    "measure": measure,
                    "beat": placed.get("beat_estimate"),
                    "state": "present" if has_tuplet else ("missing" if measure else "unplaced"),
                    "score_tuplet_notes": tuplet_measures.get(measure, 0) if measure else 0,
                }
            )
        pages.append(
            {
                "page": page,
                "numerals": len(words) - skipped,
                "placed": found,
                "missing": missing,
                "ignored": skipped,
                "layout_ok": bool(layout) and layout.get("count_ok") is not False,
            }
        )
    uncovered = [row for row in candidates if row["state"] == "missing"]
    return {
        "schema": "scorepipe-tuplet-audit/v1",
        "candidates": candidates,
        "ignored": ignored,
        "ignored_count": len(ignored),
        "pages": pages,
        "tuplet_measures": sorted(tuplet_measures),
        "missing_count": len(uncovered),
        "missing_measures": sorted({f"m{row['measure']}" for row in uncovered if row["measure"]}),
        "source_pdf": str(Path(pdf)),
    }
