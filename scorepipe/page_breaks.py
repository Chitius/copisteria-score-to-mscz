"""Bake the scan's page boundaries into the delivered ``.mscz`` (opt-in, normally not wanted).

The delivered score keeps MuseScore's own pagination, which is usually a page or two longer than
the printed edition.  That default is deliberate: page-for-page agreement is what the review material
needs, and the proof sheets already paginate their own render copy, while hard ``LayoutBreak``
elements in the delivered file fight every later re-layout (page size, staff size, added measures)
and leave break markers on the staves.  Call this only when the user explicitly asks for a delivered
``.mscz``/``.pdf`` that turns pages like the print.  The break insertion itself lives in
:func:`scorepipe.proof_sheet.render.prepare_paginated_mscz` (one implementation, already used by the
proof sheets); this module only derives the page lengths and wraps the call with the checks a
delivery needs.
"""

from __future__ import annotations

import re
from pathlib import Path

from .proof_sheet.render import prepare_paginated_mscz
from .review_excerpt import page_measure_ranges

#: The page style's staff size, in millimetres, as MuseScore writes it into ``score_style.mss``.
SPATIUM_PATTERN = re.compile(r"<spatium>\s*([0-9]*\.?[0-9]+)\s*</spatium>")

#: A smaller staff than this is unreadable on A4; the fit loop stops rather than shrink further.
MIN_SPATIUM_MM = 1.1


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


def _style_member(archive) -> str | None:
    """The page-style member of a .mscz (``score_style.mss``), if it carries one."""
    return next((name for name in archive.names if name.endswith(".mss")), None)


def read_spatium(mscz_path) -> float | None:
    """The page style's staff size (mm) in a delivered ``.mscz``, or ``None`` without a style."""
    from .core.mscz import MsczArchive

    archive = MsczArchive.open(mscz_path)
    name = _style_member(archive)
    if name is None:
        return None
    match = SPATIUM_PATTERN.search(archive.data[name].decode("utf-8"))
    return float(match.group(1)) if match else None


def apply_spatium(mscz_path, out_path, spatium: float) -> float:
    """Copy ``mscz_path`` to ``out_path`` with the page style's spatium replaced.

    Only the staff size changes: the page size, the margins and every measure stay as they are,
    because the point is to make the print's page lengths fit, not to re-engrave the score.
    """
    from .core.mscz import MsczArchive

    archive = MsczArchive.open(mscz_path)
    name = _style_member(archive)
    if name is None:
        raise ValueError(f"{mscz_path}: no page style member to scale")
    text = archive.data[name].decode("utf-8")
    if not SPATIUM_PATTERN.search(text):
        raise ValueError(f"{mscz_path}: the page style has no <spatium> to scale")
    archive.data[name] = SPATIUM_PATTERN.sub(
        f"<spatium>{spatium:.4f}</spatium>", text, count=1
    ).encode("utf-8")
    archive.save(out_path)
    return float(spatium)


def fit_page_scale(rendered_pages: int, target_pages: int, *, floor: float = 0.5) -> float:
    """The factor to apply to the staff size so ``rendered_pages`` becomes ``target_pages``.

    Pages scale with the staff size, so ``target / rendered`` is the first estimate.  It is a
    starting point, not a promise: the caller re-renders and repeats, because how many systems fit
    a page also depends on their vertical spacing and on how many measures a system holds.
    """
    if rendered_pages <= 0 or target_pages <= 0:
        return 1.0
    return max(floor, min(1.0, target_pages / float(rendered_pages)))


def fit_to_pages(
    mscz_path,
    target_pages: int,
    render,
    *,
    out_path=None,
    max_attempts: int = 3,
    refine_attempts: int = 2,
    min_spatium: float = MIN_SPATIUM_MM,
) -> dict:
    """Shrink the page style until a render lays the score out on ``target_pages`` pages.

    ``render(path)`` returns how many pages a score file produced.  ``target / rendered`` is only
    the first guess: fewer measures per system also buys vertical room, so one shrink can land well
    under the target.  The fit is then bisected back *up* between the largest failing size and the
    smallest fitting one, so the delivery stays as legible as the target allows.

    The fitted copy is written to ``out_path``; when no attempt fits, ``fitted`` is false and the
    report says how many pages the smallest tried style still needed -- a delivery must not claim
    the print's pagination it could not reach.
    """
    source = Path(mscz_path)
    work = Path(out_path) if out_path else source.with_name(source.stem + ".fit.mscz")
    start_spatium = read_spatium(source)
    if start_spatium is None:
        return {
            "fitted": False,
            "reason": "the delivered .mscz carries no page style to scale",
            "attempts": [],
            "pages": None,
            "spatium": None,
            "path": None,
        }
    attempts: list[dict] = []
    pages = int(render(source))
    attempts.append({"spatium": round(start_spatium, 4), "pages": pages})
    best: float | None = start_spatium if pages <= target_pages else None
    best_pages = pages
    failing = start_spatium if best is None else None
    current = start_spatium
    for _attempt in range(max_attempts):
        if best is not None:
            break
        next_spatium = round(current * fit_page_scale(pages, target_pages), 4)
        if next_spatium >= current - 0.01 or next_spatium < min_spatium:
            break
        apply_spatium(source, work, next_spatium)
        current = next_spatium
        pages = int(render(work))
        attempts.append({"spatium": round(current, 4), "pages": pages})
        if pages <= target_pages:
            best, best_pages = current, pages
        else:
            failing = current
    if best is not None and failing is not None:
        for _attempt in range(refine_attempts):
            mid = round((best + failing) / 2.0, 4)
            if mid <= best + 0.005 or mid >= failing - 0.005:
                break
            apply_spatium(source, work, mid)
            pages_mid = int(render(work))
            attempts.append({"spatium": round(mid, 4), "pages": pages_mid})
            if pages_mid <= target_pages:
                best, best_pages = mid, pages_mid
            else:
                failing = mid
    if best is not None:
        apply_spatium(source, work, best)
        return {
            "fitted": True,
            "attempts": attempts,
            "pages": best_pages,
            "spatium": round(best, 4),
            "path": str(work),
        }
    return {
        "fitted": False,
        "attempts": attempts,
        "pages": pages,
        "spatium": round(current, 4),
        "path": None,
        "reason": (
            f"the smallest page style tried still lays out {pages} page(s) "
            f"for {target_pages} target(s)"
        ),
    }
