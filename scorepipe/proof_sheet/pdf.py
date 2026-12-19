"""Score-wide proof-sheet outputs: cover/TOC page, combined PDF packet, and priority list."""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Sequence

from ..core import text_face
from .compose import _font, badge_label
from .models import LIST_LABELS, SHEET_FOOTER, SHEET_PDF_DPI, SHEET_PDF_SIZE


def status(issues: int, incomplete: bool) -> str:
    """Top-level proof-sheet state, separated from how many confidence prompts there are."""
    if incomplete:
        return "incomplete"
    return "aligned_with_confidence_prompts" if issues else "aligned"


def write_priority_list(reports: Sequence[dict], out_dir: Path, summary: dict) -> str:
    """One list across the whole score: which measures to open first, page by page.

    The tiers are absolute (same heads and weights everywhere), so the numbers compare across
    pages; the order below is the score-wide ranking, which is what decides what to read first.
    """
    rows: list[tuple[float, int, str, str]] = []
    objective: list[dict] = []
    for report in reports:
        red = set(report["red"])
        yellow = set(report["yellow"])
        for entry in report["measure_scores"]:
            tier = (
                LIST_LABELS[0]
                if entry["measure"] in red
                else (LIST_LABELS[1] if entry["measure"] in yellow else "")
            )
            if tier:
                rows.append((entry.get("content_score", entry["score"]), entry["measure"], report["page"], tier))
        for measure in report["length_issues"]:
            objective.append({"measure": measure, "page": report["page"]})
    rows.sort(reverse=True)
    objective.sort(key=lambda item: (item["measure"], item["page"]))
    objective_measures = {item["measure"] for item in objective}
    printed_offset = summary.get("printed_offset") or 0

    def listed(measure: int) -> str:
        return f"measure {badge_label(measure, printed_offset)}"

    lines = ["# Score-wide review order", "", f"Status: **{summary['status']}**.", ""]
    if summary.get("outputs", {}).get("pdf"):
        lines.append(
            f"All {summary['pages']} page comparison(s) are bound into one file: "
            f"`{Path(summary['outputs']['pdf']).name}`."
        )
        lines.append("")
    if printed_offset:
        lines.append(
            f"Measure numbers are delivered numbers; the print numbers its bars {printed_offset} lower "
            f"(an unnumbered pickup), so each entry also shows the printed number in parentheses, "
            f"e.g. `133 (p132)`."
        )
        lines.append("")
    if summary["status"] == "incomplete":
        lines.append(
            "This review is incomplete; the list covers only what was processed and cannot be used "
            "to claim the rest is clean."
        )
        lines.append("")
    for failure in summary.get("failures", []):
        lines.append(f"- failed ({failure.get('page', 'global')}): {failure['message']}")
    for skipped in summary.get("skipped_pages", []):
        lines.append(f"- skipped ({skipped['page']}): {skipped['reason']}")
    if summary.get("failures") or summary.get("skipped_pages"):
        lines.append("")
    total = sum(report["measures"] for report in reports)
    reds = sum(len(report["red"]) for report in reports)
    yellows = sum(len(report["yellow"]) for report in reports)
    lines.append(f"{len(reports)} page(s), {total} measure(s); red {reds}, yellow {yellows}.")
    lines.append(
        "Tiers are absolute (red = the reader doubted a symbol exists, or a rewrite on top of "
        "that; yellow = a routine context rewrite), so they compare across pages. "
        "Routine voice/dot/onset fixes stay in the symbol heat map but do not tint a bar."
    )
    lines.append("The order below is by content score, across the whole score.")
    lines.append("")
    lines.extend(_alignment_table(reports, printed_offset))
    if objective:
        lines.append("## Objective errors: voices that do not add up to the metre")
        lines.append("")
        for detail in objective:
            lines.append(
                f"- {listed(detail['measure'])} ({detail['page']}): check for a missed or extra note"
            )
        lines.append("")
    lines.append("## By suspicion")
    lines.append("")
    if not rows:
        if summary["status"] == "incomplete":
            lines.append(
                "Nothing reached the yellow tier in what was processed, but the review is incomplete."
            )
        else:
            lines.append("No measure reached the yellow tier: nothing here looks doubtful.")
    for score, measure, page, tier in rows:
        mark = " (length also wrong)" if measure in objective_measures else ""
        lines.append(f"- {listed(measure)} ({page}, {tier}, score {score:.2f}){mark}")
    lines.append("")
    lines.append("Per page: `<page>.compare.png`; per page numbers: `<page>.compare.json`.")
    markdown = "\n".join(lines) + "\n"
    (out_dir / "review_sheet.md").write_text(markdown, encoding="utf-8")
    return markdown


def _short_page(page: str) -> str:
    """``score_xxx_p02`` -> ``p02``; a page id without that suffix is kept as it is."""
    match = re.search(r"_p(\d+)$", page or "")
    return f"p{match.group(1)}" if match else (page or "?")


def _tinted_cell(report: dict, measures: Sequence[int], printed_offset: int) -> str:
    """One table cell: the tinted measures, each with the heads that tinted it."""
    if not measures:
        return "—"
    heads_by_measure = {
        entry.get("measure"): (entry.get("heads") or {}) for entry in report.get("measure_scores") or []
    }
    parts = []
    for measure in measures:
        heads = heads_by_measure.get(measure) or {}
        detail = " ".join(f"{head}×{count}" for head, count in sorted(heads.items()))
        parts.append(f"m{badge_label(measure, printed_offset)}" + (f" ({detail})" if detail else ""))
    return ", ".join(parts)


def _alignment_table(reports: Sequence[dict], printed_offset: int) -> list[str]:
    """The page-by-page alignment facts, before the reading order.

    A reader's first question about a review packet is "were the two sides numbered alike?", and
    the answer used to need a crop-and-measure round: the page ids, the cell counts and the tinted
    bars are all in ``<page>.compare.json`` but were never summarised where the reader starts.
    """
    lines = ["## Page alignment", ""]
    lines.append("| page | scan cells | delivered | starts at | aligned | red | yellow |")
    lines.append("|---|---|---|---|---|---|---|")
    for report in reports:
        scan = report.get("scan_measures")
        delivered = report.get("measures")
        rendered = report.get("render_measures")
        cells = f"{scan}" if scan is not None else "?"
        shown = f"{delivered}" if delivered is not None else "?"
        if rendered is not None and rendered != delivered:
            shown = f"{delivered} ({rendered} rendered)"
        starts = (report.get("offset") or 0) + 1
        aligned = "yes" if report.get("aligned") else "**no**"
        if report.get("partial"):
            aligned += " (partial)"
        lines.append(
            f"| {_short_page(report.get('page'))} | {cells} | {shown} | m{starts} | {aligned} | "
            f"{_tinted_cell(report, report.get('red') or [], printed_offset)} | "
            f"{_tinted_cell(report, report.get('yellow') or [], printed_offset)} |"
        )
    lines.append("")
    lines.append(
        "`scan cells` is what the page's own barline grid holds, `delivered` what the score has on "
        "that page, `starts at` its first measure.  The bracketed heads say what tinted a bar: "
        "`cls` class, `pos` staff position, `alter` accidental, `tup` tuplet, `real` existence."
    )
    lines.append("")
    return lines


def _draw_text(draw, text: str, size: int, x: int, y: int, fill) -> None:
    """One cover line or table cell, drawn run by run so a CJK string gets a covering face.

    Every ``draw.text`` on the cover, the contents table and the packet footer goes through here:
    one face for the whole string is what printed the Han characters as boxes, because the face
    that covers Hangul does not cover simplified Chinese.
    """
    text_face.draw_left(draw, text, size, x=x, top=y, fill=fill, font_func=_font)


def _draw_text_right(draw, text: str, size: int, right: int, y: int, fill) -> None:
    """One right-aligned line (the packet footer's right cell), drawn run by run.

    The start is the anchor minus the *sum* of the run advances, so a mixed ``source · page i/N``
    keeps its right edge on the margin.
    """
    text_face.draw_right(draw, text, size, right=right, top=y, fill=fill, font_func=_font)


def _fit_text(text: str, size: int, width: int) -> str:
    """Trim ``text`` with an ellipsis until it fits ``width`` pixels.

    The measured width is the sum of the runs' advances (a mixed label is drawn run by run), not
    one face's measurement of the whole string, which would trim at the wrong place.
    """
    if text_face.text_width(text, size, font_func=_font) <= width:
        return text
    while text and text_face.text_width(text + "…", size, font_func=_font) > width:
        text = text[:-1]
    return text + "…"


# Design pixels at the 1754-px design width: the vertical rhythm the cover has always used.  The
# contents table's row capacity is derived from them, so a long list stops above the footer note
# instead of drawing past the bottom of the canvas.
_TITLE_Y = 96
_SUBTITLE_Y = 176
_SUBTITLE_STEP = 32
_SOURCE_STEP = 28
_DATE_STEP = 34
_SUMMARY_STEP = 34
_HEADINGS_STEP = 10
_RULE_STEP = 28
_ROWS_STEP = 10
_ROW_HEIGHT = 28
_NOTE_OFFSET = 128
_NOTE_RULE_GAP = 18
_COLUMN_OFFSETS = (0, 120, 620, 790, 1080)


def _toc_geometry(size: tuple[int, int], *, has_source: bool, has_entries: bool) -> dict:
    """Where the contents table starts and how many rows fit above the footer note.

    The y arithmetic is the one the cover already used, so a one-page contents list keeps its exact
    layout; only the capacity is new (it used to be unbounded, which is why past ~27 pages the last
    rows were painted over the footer and off the page).
    """
    scale = size[0] / 1754
    subtitle_y = round(_SUBTITLE_Y * scale)
    source_y = subtitle_y + round(_SUBTITLE_STEP * scale)
    date_y = source_y + (round(_SOURCE_STEP * scale) if has_source else 0)
    summary_y = date_y + round(_DATE_STEP * scale) if has_entries else None
    rows_top = date_y + round(_DATE_STEP * scale)
    if has_entries:
        rows_top += round(_SUMMARY_STEP * scale)
    rows_top += round(_HEADINGS_STEP * scale) + round(_RULE_STEP * scale) + round(_ROWS_STEP * scale)
    note_y = size[1] - round(_NOTE_OFFSET * scale)
    rows_bottom = note_y - round(_NOTE_RULE_GAP * scale) - round(_ROWS_STEP * scale)
    row_height = max(1, round(_ROW_HEIGHT * scale))
    return {
        "scale": scale,
        "margin": round(90 * scale),
        "row_height": row_height,
        "title_y": round(_TITLE_Y * scale),
        "subtitle_y": subtitle_y,
        "source_y": source_y,
        "date_y": date_y,
        "summary_y": summary_y,
        "headings_y": rows_top - round((_ROWS_STEP + _RULE_STEP) * scale),
        "rule_y": rows_top - round(_ROWS_STEP * scale),
        "rows_top": rows_top,
        "rows_bottom": rows_bottom,
        "note_y": note_y,
        "rows_per_page": max(1, (rows_bottom - rows_top) // row_height),
    }


def _paginate_rows(count: int, rows_per_page: int) -> list[int]:
    """Rows on each contents page: full pages while they last, the remainder on the last one."""
    if count <= 0:
        return []
    rows_per_page = max(1, rows_per_page)
    full, remainder = divmod(count, rows_per_page)
    pages = [rows_per_page] * full
    if remainder:
        pages.append(remainder)
    return pages


def _toc_page_number(entry: dict, toc_pages: int) -> int | str:
    """The PDF page an entry really lands on once the contents list needs ``toc_pages`` pages.

    Callers fill ``pdf_page`` counting **one** cover as page 1 (``pdf_page = index + 1``).  Every
    extra contents page shifts each comparison page by one, so the printed reference is
    ``pdf_page + toc_pages - 1``.  Falls back to the OMR page, then to the raw value.
    """
    page = entry.get("pdf_page", entry.get("page"))
    if page is None:
        return ""
    try:
        return int(page) + max(1, toc_pages) - 1
    except (TypeError, ValueError):
        return str(page)


def _draw_toc_row(
    draw,
    entry: dict,
    y: int,
    *,
    margin: int,
    columns: tuple,
    row_size: int,
    scale: float,
    toc_pages: int,
) -> None:
    """One contents row at ``y``, with the page reference re-based for extra contents pages.

    Each cell is drawn on its own (``_draw_text``), so a row whose label mixes Han and Hangul
    still prints: the page reference, the measure count and the status are Latin, only the label
    can be CJK.  Every cell is left-anchored on its column start, matching the left-anchored
    column headings above the rule; the cell's right edge is therefore the anchor plus the summed
    run advances, and it does not move with the script of the label beside it.
    """
    label = _fit_text(
        str(entry.get("label") or ""),
        row_size,
        columns[2] - columns[1] - round(20 * scale),
    )
    _draw_text(draw, str(_toc_page_number(entry, toc_pages)), row_size, margin + columns[0], y, (40, 40, 40))
    _draw_text(draw, label, row_size, margin + columns[1], y, (40, 40, 40))
    _draw_text(draw, str(entry.get("measures", "")), row_size, margin + columns[2], y, (40, 40, 40))
    _draw_text(
        draw,
        f"{entry.get('red', 0)} / {entry.get('yellow', 0)}",
        row_size,
        margin + columns[3],
        y,
        (40, 40, 40),
    )
    aligned = entry.get("aligned")
    if aligned:
        text, colour = "aligned", (60, 60, 60)
    elif entry.get("render_available") is False:
        text, colour = "scan only", (90, 90, 90)
    elif entry.get("partial"):
        text = f"partial {entry.get('tinted') or 0}/{entry.get('measures') or 0}"
        colour = (170, 110, 20)
    elif aligned is not None:
        text, colour = "not aligned", (180, 60, 60)
    else:
        text, colour = "", (60, 60, 60)
    _draw_text(draw, text, row_size, margin + columns[4], y, colour)


def _draw_cover_notes(
    draw,
    size: tuple[int, int],
    *,
    margin: int,
    note_y: int,
    scale: float,
    note_size: int,
    render_mode: str,
) -> None:
    """The two footer lines that explain the columns, above the bottom margin."""
    draw.line(
        (margin, note_y - round(_NOTE_RULE_GAP * scale), size[0] - margin, note_y - round(_NOTE_RULE_GAP * scale)),
        fill=(210, 210, 210),
        width=1,
    )
    if render_mode == "score-mscz":
        left_note = (
            "Left column: delivered MuseScore score (score.mscz), paginated to match the scan. "
            "Right column: the original scan."
        )
    elif render_mode == "score-musicxml":
        left_note = (
            "Left column: repaired MusicXML (score.musicxml), paginated to match the scan. "
            "Right column: the original scan."
        )
    else:
        left_note = (
            "Left column: MuseScore re-engraving of that page's raw OMR MusicXML. "
            "Right column: the original scan."
        )
    _draw_text(draw, left_note, note_size, margin, note_y, (90, 90, 90))
    _draw_text(
        draw,
        "Colour is a reading order, not a verdict: red = content doubt, yellow = attribute doubt, "
        "\u2260 = measure length violation.",
        note_size,
        margin,
        note_y + round(26 * scale),
        (90, 90, 90),
    )


def build_cover_pages(
    title: str | None,
    source_name: str | None,
    entries: Sequence[dict],
    *,
    size: tuple[int, int] = SHEET_PDF_SIZE,
    render_mode: str = "raw-pages",
) -> list:
    """The cover/contents page(s) so the printed packet explains itself.

    ``entries`` are per source page: ``page``, ``label``, ``measures``, ``red``, ``yellow``,
    ``aligned``.  Kept as plain images, so the PDF stays a Pillow-only job.  Every size is scaled
    from the 1754-px design width, so the cover stays proportional at 300 dpi.

    A long score does not fit one contents page: past ~27 pages the old code drew the extra rows
    over the footer note and off the canvas.  The table is split over as many pages as it needs
    rather than shrinking the type, because 26 rows at the design size stay readable; a short list
    still renders exactly as before.
    """
    from PIL import Image, ImageDraw

    entries = list(entries)
    has_source = bool(source_name)
    geometry = _toc_geometry(size, has_source=has_source, has_entries=bool(entries))
    scale = geometry["scale"]
    margin = geometry["margin"]
    chunk_sizes = _paginate_rows(len(entries), geometry["rows_per_page"]) or [0]
    page_count = len(chunk_sizes)
    title_text = title or "Score review"
    # Sizes, not faces: every string is cut into script runs and each run asks ``_font`` for a
    # face that covers it (see ``_draw_text``).  Choosing one face for the whole title is what
    # printed the Han characters of a mixed title as ``.notdef`` boxes.
    title_size = round(46 * scale)
    sub_size = round(20 * scale)
    head_size = round(16 * scale)
    row_size = round(17 * scale)
    note_size = round(15 * scale)
    columns = tuple(round(value * scale) for value in _COLUMN_OFFSETS)
    summary_bits: list[str] = []
    if entries:
        total_measures = sum(int(entry.get("measures") or 0) for entry in entries)
        reds = sum(int(entry.get("red") or 0) for entry in entries)
        yellows = sum(int(entry.get("yellow") or 0) for entry in entries)
        all_aligned = all(entry.get("aligned") for entry in entries)
        summary_bits = [
            f"{len(entries)} page(s)",
            f"{total_measures} measures",
            f"{reds} red / {yellows} yellow",
            "all aligned" if all_aligned else "some pages not aligned",
        ]
    pages = []
    first = 0
    for page_number, count in enumerate(chunk_sizes, start=1):
        canvas = Image.new("RGB", size, (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        _draw_text(draw, title_text, title_size, margin, geometry["title_y"], (28, 28, 28))
        if page_number == 1:
            _draw_text(
                draw,
                "OMR page review \u00b7 measure-level comparison",
                sub_size,
                margin,
                geometry["subtitle_y"],
                (90, 90, 90),
            )
            if source_name:
                _draw_text(
                    draw,
                    f"Source: {source_name}",
                    sub_size,
                    margin,
                    geometry["source_y"],
                    (90, 90, 90),
                )
            _draw_text(
                draw,
                f"Generated {datetime.date.today().isoformat()}",
                sub_size,
                margin,
                geometry["date_y"],
                (120, 120, 120),
            )
            if summary_bits:
                _draw_text(
                    draw,
                    "  \u00b7  ".join(summary_bits),
                    sub_size,
                    margin,
                    geometry["summary_y"],
                    (80, 80, 80),
                )
        else:
            _draw_text(
                draw,
                f"Contents \u00b7 page {page_number} of {page_count}",
                sub_size,
                margin,
                geometry["subtitle_y"],
                (90, 90, 90),
            )
        headings_y = geometry["headings_y"]
        _draw_text(draw, "PDF page", head_size, margin + columns[0], headings_y, (60, 60, 60))
        _draw_text(draw, "OMR page", head_size, margin + columns[1], headings_y, (60, 60, 60))
        _draw_text(draw, "Measures", head_size, margin + columns[2], headings_y, (60, 60, 60))
        _draw_text(draw, "Red / yellow", head_size, margin + columns[3], headings_y, (60, 60, 60))
        _draw_text(draw, "Alignment", head_size, margin + columns[4], headings_y, (60, 60, 60))
        draw.line(
            (margin, geometry["rule_y"], size[0] - margin, geometry["rule_y"]),
            fill=(200, 200, 200),
            width=1,
        )
        y = geometry["rows_top"]
        for entry in entries[first : first + count]:
            _draw_toc_row(
                draw,
                entry,
                y,
                margin=margin,
                columns=columns,
                row_size=row_size,
                scale=scale,
                toc_pages=page_count,
            )
            y += geometry["row_height"]
        first += count
        _draw_cover_notes(
            draw,
            size,
            margin=margin,
            note_y=geometry["note_y"],
            scale=scale,
            note_size=note_size,
            render_mode=render_mode,
        )
        pages.append(canvas)
    return pages


def build_cover_page(
    title: str | None,
    source_name: str | None,
    entries: Sequence[dict],
    *,
    size: tuple[int, int] = SHEET_PDF_SIZE,
    render_mode: str = "raw-pages",
):
    """The first cover/contents page (a one-page list is the common case)."""
    return build_cover_pages(
        title, source_name, entries, size=size, render_mode=render_mode
    )[0]


def write_sheet_pdf(
    images: Sequence[Path | str],
    out_path: Path | str,
    *,
    dpi: int = SHEET_PDF_DPI,
    title: str | None = None,
    source_name: str | None = None,
    entries: Sequence[dict] | None = None,
    render_mode: str = "raw-pages",
) -> Path | None:
    """Bind the per-page comparison images into one A4-landscape PDF, in page order.

    One file is what a human actually opens: a folder of ``*.compare.png`` is fine for tooling but
    nobody wants to click through ten PNGs.  With ``entries`` the PDF opens with a cover/contents
    page -- or several, when the score is long enough to need them (see
    :func:`build_cover_pages`); every comparison page is fitted on A4 landscape at 300 dpi and
    carries a footer with the score name, the source file name and ``page i/N``.  Pillow writes the
    multi-page PDF without any external dependency.
    """
    from PIL import Image, ImageDraw

    out_path = Path(out_path)
    opened = []
    for image in images:
        path = Path(image)
        if not path.is_file():
            continue
        with Image.open(path) as page_image:
            # ``convert`` builds an independent image, so the file handle can close here even
            # though the page is pasted into the PDF much later.
            opened.append(page_image.convert("RGB"))
    if not opened:
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    target = SHEET_PDF_SIZE
    scale = target[0] / 1754
    margin = round(28 * scale)
    pages = []
    try:
        if entries is not None:
            pages.extend(
                build_cover_pages(title, source_name, entries, size=target, render_mode=render_mode)
            )
        label_size = round(15 * scale)
        total = len(opened)
        for index, image in enumerate(opened, start=1):
            canvas = Image.new("RGB", target, (255, 255, 255))
            fitted = image.copy()
            fitted.thumbnail(
                (target[0] - 2 * margin, target[1] - 2 * margin - SHEET_FOOTER), Image.LANCZOS
            )
            canvas.paste(
                fitted,
                (
                    (target[0] - fitted.width) // 2,
                    margin + (target[1] - SHEET_FOOTER - 2 * margin - fitted.height) // 2,
                ),
            )
            fitted.close()
            draw = ImageDraw.Draw(canvas)
            top = target[1] - SHEET_FOOTER
            footer_y = top + round(12 * scale)
            draw.line((margin, top, target[0] - margin, top), fill=(205, 205, 205), width=1)
            left = _fit_text(
                f"{title or 'Score review'} \u2014 OMR review",
                label_size,
                target[0] // 2 - round(60 * scale),
            )
            _draw_text(draw, left, label_size, margin, footer_y, (90, 90, 90))
            right = f"page {index}/{total}"
            if source_name:
                fitted_source = _fit_text(
                    source_name, label_size, target[0] // 2 - round(160 * scale)
                )
                right = f"{fitted_source}  \u00b7  {right}"
            # Right-aligned on the margin: the start is the anchor minus the *sum* of the runs'
            # advances, because the source name can be CJK and a single-face measurement of the
            # whole cell would leave its right edge off the margin.
            _draw_text_right(draw, right, label_size, target[0] - margin, footer_y, (90, 90, 90))
            pages.append(canvas)
        pages[0].save(
            out_path,
            "PDF",
            resolution=dpi,
            save_all=True,
            append_images=pages[1:],
        )
    finally:
        for page in pages:
            page.close()
        for image in opened:
            image.close()
    return out_path
