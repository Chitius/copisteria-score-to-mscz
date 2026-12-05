"""Printed octave brackets (``8va``/``8vb``/``15ma``/``15mb``) versus the score's octave shifts.

The OMR writes an ``octave-shift`` when it recognises the printed bracket; a bracket it missed
leaves the notes at their printed (written) staff position, so the page still looks right while
playback is an octave off.  Nothing else in the pipeline can see that: the verifier only checks the
shifts that exist, never the ones the page prints and the score lacks.

This module pairs the two lists page by page: every dashed line ``page_probe.py vector-spans``
found (a *proposed* bracket, its side and x range) is placed on the page layout, and the score's own
``<octave-shift>`` spans are compared with it.  A candidate no shift overlaps is reported as
``covered: false``.

:func:`propose_ottava_patches` then turns those uncovered candidates into ready ``ottava`` patches.
The printed numeral is not decodable, so the *side* of the line decides the subtype (above the staff
is ``8va``, below it ``8vb``), segments of one split dashed line are merged first, and a line that
opens a printed ``cresc.``/``rit.`` word is left out -- that is text, not an octave bracket.
"""

from __future__ import annotations

from pathlib import Path

from .core.document import Document, measure_slots


#: A printed ``cresc.``/``rit.`` word sits this far left of the dashed stroke it opens.
TEXT_LINE_WORD_GAP_PT = 20.0
#: A word's text-layer box is the font box, far taller than the glyphs, so the row is matched loosely.
TEXT_LINE_ROW_TOLERANCE_PT = 8.0


def _text_line_word(words, x: float, y: float, has_line_word, is_gradual_word) -> str | None:
    """The printed cresc./rit. word this dashed stroke opens, if it opens one.

    The stroke of ``cresc. ----`` starts a few points right of the word, on the word's own row.  A
    text-layer word box is the font box (tall), so the row test is loose; the x test is not.
    """
    for word in words:
        text = (word.get("text") or "").strip()
        if not text or not (has_line_word(text) or is_gradual_word(text)):
            continue
        try:
            x1 = float(word["x1"])
            y0, y1 = float(word["y0"]), float(word["y1"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (y0 - TEXT_LINE_ROW_TOLERANCE_PT <= y <= y1 + TEXT_LINE_ROW_TOLERANCE_PT):
            continue
        if x1 - TEXT_LINE_WORD_GAP_PT <= x <= x1 + TEXT_LINE_WORD_GAP_PT:
            return text
    return None


def score_octave_spans(musicxml) -> list[dict]:
    """Every ``<octave-shift>`` pair of a MusicXML score as ``measure/beat`` ranges.

    ``subtype`` follows MusicXML's own spelling (a ``type="down"`` direction prints an ``8va``), so
    a caller never has to invert it again.
    """
    doc = Document.load(musicxml)
    spans: list[dict] = []
    open_by_number: dict[str, dict] = {}
    for part_id, part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, part)
        if not divisions:
            continue
        for index, onset, tag, staff, _chord in measure_slots(measure):
            if tag != "direction":
                continue
            node = measure[index]
            for shift in node.iter("octave-shift"):
                kind = shift.get("type") or ""
                size = shift.get("size") or "8"
                # ``number`` pairs the stop with its start; the type differs between the two, so it
                # must not take part in the key.
                key = f"{part_id}:{shift.get('number') or ''}:{size}"
                beat = onset / divisions
                if kind == "stop":
                    opened = open_by_number.pop(key, None)
                    if opened is not None:
                        spans.append({**opened, "end_measure": number, "end_beat": beat})
                    continue
                open_by_number[key] = {
                    "part": part_id,
                    "staff": int(staff) if str(staff).isdigit() else 1,
                    "start_measure": number,
                    "start_beat": beat,
                    "subtype": _subtype(kind, size),
                    "size": int(size) if str(size).isdigit() else 8,
                }
    for opened in open_by_number.values():
        spans.append({**opened, "end_measure": opened["start_measure"], "end_beat": None})
    return spans


def _subtype(kind: str, size: str) -> str:
    """The printed bracket a MusicXML ``octave-shift`` draws (``down`` is the printed ``8va``)."""
    double = str(size) == "15"
    if kind == "down":
        return "15ma" if double else "8va"
    return "15mb" if double else "8vb"


def _overlaps(candidate: dict, span: dict) -> bool:
    """True when a score span covers any part of the candidate's measure range."""
    start = candidate.get("start_measure")
    end = candidate.get("end_measure", start)
    span_start = span.get("start_measure")
    span_end = span.get("end_measure", span_start)
    if start is None or span_start is None:
        return False
    return span_start <= end and span_end >= start


def annotate_candidates(candidates: list[dict], spans: list[dict]) -> list[dict]:
    """Mark each printed bracket candidate as covered, and by which score span."""
    rows: list[dict] = []
    for candidate in candidates:
        covering = [span for span in spans if _overlaps(candidate, span)]
        rows.append(
            {
                **candidate,
                "covered": bool(covering),
                "score_spans": [
                    {
                        "subtype": span["subtype"],
                        "staff": span["staff"],
                        "start_measure": span["start_measure"],
                        "start_beat": round(span["start_beat"], 3) if span.get("start_beat") is not None else None,
                        "end_measure": span["end_measure"],
                        "end_beat": round(span["end_beat"], 3) if span.get("end_beat") is not None else None,
                    }
                    for span in covering
                ],
            }
        )
    return rows


def audit_octave_shifts(
    pdf,
    pages_dir,
    musicxml,
    *,
    dets_dir=None,
    musicxml_dir=None,
    printed_offset: int = 0,
) -> dict:
    """Compare every printed octave bracket with the score's octave shifts, page by page.

    The page images come from ``pages_dir`` (the facts packet), the layout from the same
    ``page_layout`` the measure cells use, and the bracket candidates from
    :func:`scorepipe.vector_spans.probe_pdf`.  A page whose layout cannot number its measures keeps
    the candidate but reports ``measure: None`` -- a number that looks right is worse than none.
    """
    from .bbox_probe import discover_page_images
    from .core.line_words import has_line_word, is_gradual_word
    from .page_layout import build_layout, locate
    from .producers.pdf import extract_words
    from .vector_spans import probe_pdf

    spans = score_octave_spans(musicxml)
    images = discover_page_images(pages_dir)
    page_numbers = sorted(images)
    rows: list[dict] = []
    pages: list[dict] = []
    for page in page_numbers:
        probe = probe_pdf(pdf, page)
        candidates = probe.get("ottava_candidates") or []
        page_words = extract_words(pdf, page=page)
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
        except Exception:  # a missing raster or a broken page must not hide the other pages
            layout = None
        annotated: list[dict] = []
        for candidate in candidates:
            x0, x1, y = candidate["line"][0], candidate["line"][1], candidate["line"][2]
            start = locate(x0, y, layout, placement=candidate.get("side")) if layout else {}
            end = locate(x1, y, layout, placement=candidate.get("side")) if layout else {}
            start_measure = start.get("measure")
            end_measure = end.get("measure", start_measure)
            annotated.append(
                {
                    "page": page,
                    "side": candidate.get("side"),
                    "x0": round(float(x0), 1),
                    "x1": round(float(x1), 1),
                    "y": round(float(y), 1),
                    "length": round(float(candidate.get("length") or 0), 1),
                    "start_measure": start_measure,
                    "start_beat": start.get("beat_estimate"),
                    "end_measure": end_measure,
                    "end_beat": end.get("beat_estimate"),
                    "staff": start.get("staff"),
                    "staff_position": start.get("staff_position"),
                    "system": start.get("system"),
                    # A printed numeral just left of the stroke raises confidence; its absence only
                    # lowers it, because the legacy music fonts do not always decode the numeral.
                    "glyph": bool(candidate.get("glyph")),
                    # A dashed stroke that opens a printed cresc./rit. word is a text line, not an
                    # octave bracket; the word itself decides, on the same row and just left of it.
                    "text_line": _text_line_word(page_words, float(x0), float(y), has_line_word, is_gradual_word),
                    "bbox": candidate.get("bbox"),
                }
            )
        rows.extend(annotate_candidates(annotated, spans))
        system_first: dict[int, int] = {}
        for system in (layout or {}).get("systems") or []:
            cells = system.get("cells") or []
            if cells and cells[0].get("measure") is not None:
                system_first[int(system["system"])] = int(cells[0]["measure"])
        pages.append(
            {
                "page": page,
                "system_first_measure": system_first,
                "candidates": len(annotated),
                "uncovered": sum(1 for row in annotated if not any(_overlaps(row, s) for s in spans)),
                "layout_ok": bool(layout) and layout.get("count_ok") is not False,
            }
        )
    uncovered = [row for row in rows if not row["covered"]]
    return {
        "schema": "scorepipe-ottava-audit/v1",
        "candidates": rows,
        "score_spans": spans,
        "pages": pages,
        "uncovered_count": len(uncovered),
        "uncovered_measures": sorted(
            {f"m{row['start_measure']}" for row in uncovered if row.get("start_measure") is not None}
        ),
        "source_pdf": str(Path(pdf)),
    }


#: Dashed segments of one bracket sit on nearly the same row (the renderer splits the stroke where a
#: glyph or a barline crosses it, and MuseScore slopes the line with the beam), so they are merged
#: before a patch is proposed.
SEGMENT_Y_TOLERANCE_PT = 24.0
SEGMENT_GAP_PT = 60.0
#: A stroke that starts within the first beat and a half of a system's *first* measure begins at the
#: barline: the clef and the key signature take that room, so a linear x-to-beat reading overstates
#: the start there.
START_SNAP_BEAT = 1.5
BEAT_GRID = 0.25


def _subtype_for_side(side: str | None) -> str:
    """The bracket a line prints: the numeral is undecodable, the side of the staff is not."""
    return "8va" if side == "above" else "8vb"


def _decorated_staff(row: dict) -> int:
    """The staff a bracket decorates.

    ``page_layout.locate`` already reports the staff the row sits against: above staff 1 and between
    the staves are both staff 1 (a bracket printed under the treble staff belongs to it), below
    staff 2 is staff 2.
    """
    staff = row.get("staff")
    return int(staff) if str(staff).isdigit() else 1


def _anchor_beat(beat, *, start: bool, at_system_head: bool = False) -> float:
    """Round an x-derived beat onto the quarter-beat grid, snapping a system head to the barline."""
    if beat is None:
        return 0.0
    value = float(beat)
    if start and at_system_head and value <= START_SNAP_BEAT:
        return 0.0
    return round(value / BEAT_GRID) * BEAT_GRID


def _is_system_head(row: dict, system_first: dict[tuple[int, int], int]) -> bool:
    """True when the stroke starts in the first measure of its system."""
    measure = row.get("start_measure")
    system = row.get("system")
    if measure is None or system is None:
        return False
    first = system_first.get((int(row["page"]), int(system)))
    return first is not None and int(measure) == int(first)


def _merge_segments(rows: list[dict]) -> list[dict]:
    """Join the dashed segments of one bracket: same page and side, one row, a short x gap."""
    groups: list[dict] = []
    for row in sorted(rows, key=lambda item: (item["page"], item.get("y") or 0.0, item["x0"])):
        for group in groups:
            same_row = abs((row.get("y") or 0.0) - (group.get("y") or 0.0)) <= SEGMENT_Y_TOLERANCE_PT
            overlaps = (
                row["x0"] <= group["x1"] + SEGMENT_GAP_PT
                and row["x1"] >= group["x0"] - SEGMENT_GAP_PT
            )
            if (
                row["page"] == group["page"]
                and row.get("side") == group.get("side")
                and same_row
                and overlaps
            ):
                group["x0"] = min(group["x0"], row["x0"])
                group["x1"] = max(group["x1"], row["x1"])
                group["rows"].append(row)
                if row["x1"] >= group["end_row"]["x1"]:
                    group["end_row"] = row
                if row["x0"] <= group["start_row"]["x0"]:
                    group["start_row"] = row
                break
        else:
            groups.append(
                {
                    "page": row["page"],
                    "side": row.get("side"),
                    "y": row.get("y"),
                    "x0": row["x0"],
                    "x1": row["x1"],
                    "rows": [row],
                    "start_row": row,
                    "end_row": row,
                }
            )
    return groups


def _bbox_of(group: dict) -> list[float]:
    boxes = [row["bbox"] for row in group["rows"] if row.get("bbox")]
    if not boxes:
        return [
            round(group["x0"], 1),
            round((group.get("y") or 0.0) - 10.0, 1),
            round(group["x1"], 1),
            round((group.get("y") or 0.0) + 10.0, 1),
        ]
    return [
        round(min(box[0] for box in boxes), 1),
        round(min(box[1] for box in boxes), 1),
        round(max(box[2] for box in boxes), 1),
        round(max(box[3] for box in boxes), 1),
    ]


def propose_ottava_patches(report: dict) -> dict:
    """Turn the uncovered bracket candidates of an audit report into ``ottava`` patches.

    Every proposal is a *draft*: it carries page, bbox and evidence, and a reviewer still confirms
    the printed numeral with a crop before accepting it.  A group is skipped -- with the reason kept
    in ``skipped`` -- when the bracket is already covered by a score span, when it opens a printed
    text line, when the layout could not number its measures, or when it runs off a page edge so
    that no barline ends it.
    """
    candidates = [row for row in report.get("candidates") or [] if not row.get("covered")]
    system_first: dict[tuple[int, int], int] = {}
    for page in report.get("pages") or []:
        for system, measure in (page.get("system_first_measure") or {}).items():
            system_first[(int(page["page"]), int(system))] = int(measure)
    patches: list[dict] = []
    skipped: list[dict] = []
    for group in _merge_segments(candidates):
        start_row = group["start_row"]
        end_row = group["end_row"]
        word = start_row.get("text_line")
        reason = None
        if word:
            reason = f"the line opens the printed '{word}' text line, not an octave bracket"
        elif start_row.get("start_measure") is None or end_row.get("end_measure") is None:
            reason = "the page layout could not number the measures of this line"
        elif end_row.get("end_beat") is None:
            reason = "the bracket runs to a page edge, so no barline ends it"
        if reason is not None:
            skipped.append(
                {
                    "page": group["page"],
                    "side": group.get("side"),
                    "x0": round(group["x0"], 1),
                    "x1": round(group["x1"], 1),
                    "y": group.get("y"),
                    "reason": reason,
                }
            )
            continue
        patches.append(
            {
                "op": "ottava",
                "subtype": _subtype_for_side(group.get("side")),
                "staff": _decorated_staff(start_row),
                "start": {
                    "measure": int(start_row["start_measure"]),
                    "beat": _anchor_beat(
                        start_row.get("start_beat"),
                        start=True,
                        at_system_head=_is_system_head(start_row, system_first),
                    ),
                },
                "end": {
                    "measure": int(end_row["end_measure"]),
                    "beat": _anchor_beat(end_row.get("end_beat"), start=False),
                },
                "page": group["page"],
                "bbox": _bbox_of(group),
                "evidence": (
                    f"{len(group['rows'])} dashed segment(s) on one row "
                    f"{'above' if group.get('side') == 'above' else 'below'} the staff, with no "
                    "octave shift in the score and no text line opening it; the printed numeral is "
                    "not decodable, so the side decides the subtype"
                    + (
                        "; no numeral glyph was found left of the line, so confirm with a crop "
                        "(a cresc./rit. line on the previous measure can continue here)"
                        if not start_row.get("glyph")
                        else ""
                    )
                ),
                "confidence": (
                    0.85 if len(group["rows"]) > 1 else 0.75
                ) if start_row.get("glyph") else 0.6,
            }
        )
    return {
        "schema": "scorepipe-ottava-patches/v1",
        "source_pdf": report.get("source_pdf"),
        "patches": patches,
        "skipped": skipped,
    }
