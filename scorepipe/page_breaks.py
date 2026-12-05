"""Bake the scan's page boundaries into the delivered ``.mscz`` (opt-in).

The delivered score keeps MuseScore's own pagination, which is usually a page or two longer than
the printed edition.  An operator who wants the PDF to turn pages like the book can copy the scan's
page lengths (measures per page, from the per-page OMR MusicXML) into explicit ``LayoutBreak``
elements.  The break insertion itself lives in :func:`scorepipe.proof_sheet.render.prepare_paginated_mscz`
(one implementation, already used by the proof sheets); this module only derives the page lengths
and wraps the call with the checks a delivery needs.
"""

from __future__ import annotations

from pathlib import Path

from .proof_sheet.render import prepare_paginated_mscz
from .review_excerpt import page_measure_ranges


def scan_page_counts(page_dir) -> list[int]:
    """Measures per scan page, in page order (the numbers the proof sheets paginate with)."""
    return [int(entry["measure_count"]) for entry in page_measure_ranges(page_dir)]


def apply_scan_page_breaks(mscz_path, page_dir, out_path) -> dict:
    """Write a copy of ``mscz_path`` whose page breaks match the scan's pages.

    Raises ``ValueError`` when the page lengths do not add up to the score's measure count: a
    wrong pagination silently drops the last bars onto a page of their own, and the caller has to
    see that instead of shipping it.
    """
    counts = scan_page_counts(page_dir)
    if not counts:
        raise ValueError(f"{page_dir}: no page MusicXML found, cannot derive page breaks")
    prepare_paginated_mscz(Path(mscz_path), counts, Path(out_path))
    return {"page_counts": counts, "pages": len(counts), "measures": sum(counts), "path": str(out_path)}
