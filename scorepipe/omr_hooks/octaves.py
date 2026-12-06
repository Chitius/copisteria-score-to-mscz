"""Octave spanners that the image layer read off a printed text line.

Upstream's writer treats any dashed line lying off a staff as an ``octave_8``-family spanner: it
draws an ``<octave-shift>`` and, in the same loop, moves the sounding octave of every note inside
the line (``write._attach``).  A printed ``cresc. ----`` / ``dim. ----`` line therefore produces
two defects at once -- a fake 8va bracket and an octave-transposed passage -- and nothing upstream
can tell the two apart when the page arrives without OCR text (no ``<page>.texts.json``, as on the
many exports that carry no text layer for their music font), because both are just "a dashed line
off the staff".

Two rules narrow that down, in order of how much evidence they have:

``fix_text_line_octaves``
    the page's words are known (copisteria got OCR texts, or ``scorepipe`` hands them over): a
    dashed line that opens a printed line word is that word's line, not an ottava -- an octave
    bracket always carries its own numeral.

``reconcile_octaves_with_print``
    the page's vector layer is known (``scorepipe.vector_spans`` reads every dashed stroke and the
    glyph or word it hangs off, and reports the printed brackets): a stroke no printed bracket
    corroborates is not an ottava, and a corroborated one takes the printed stroke's end, which can
    run past a bar line the image reader stopped at.

Both re-type the symbol (``cls`` -> ``TEXT_LINE_CLASS``) *before* the writer runs, which is the only
layer that can fix this: the octave the writer adds is a pitch change, and a mechanical pass is
forbidden from changing the sounding pitch (``sanity/contract.py``).  A notation patch cannot do it
either: ``shift_pitch`` is refused together with ``mode: "remove"``, and ``mode: "replace"`` would
transpose an already-shifted run a second time.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any


def _debug(fmt: str, *args: Any) -> None:
    if os.environ.get("SCOREPIPE_OCTAVE_HOOK_DEBUG", "").strip().lower() in ("1", "true", "yes"):
        print("octaves: " + (fmt % args), file=sys.stderr)


#: Printed words that own a dashed line (``cresc. ----``, ``rit. ----`` ...).  Matched against the
#: last word of the token, without the trailing period/colon, so ``cresc.``, ``Cresc`` and
#: ``poco a poco cresc.`` all hit.
LINE_WORDS = frozenset(
    {
        "cresc",
        "crescendo",
        "dim",
        "diminuendo",
        "rit",
        "ritardando",
        "riten",
        "rall",
        "rallentando",
        "accel",
        "accelerando",
        "string",
        "stringendo",
        "allarg",
        "allargando",
        "cal",
        "calando",
        "smorz",
        "smorzando",
        "sost",
        "sostenuto",
        "morendo",
        "lentando",
        "precipitando",
        "incalzando",
        "slargando",
    }
)

#: A line word sits immediately left of its dashes: the stroke starts a couple of points after the
#: word's right edge.  Text boxes here are measured on the page raster, so the tolerances are pixels.
GAP_PX = 30.0

#: Vertical band around the word's own box in which its dashes are printed.
BAND_PX = 30.0

#: Class the writer ignores: no branch of ``_attach``/``_cls`` claims it, so the symbol draws
#: nothing and -- the point of the exercise -- moves no pitch.
TEXT_LINE_CLASS = "textline"

#: How far a detected octave stroke may sit from the printed bracket it is supposed to be, in PDF
#: points.  The detected box covers the numeral *and* its dashes, so it starts to the left of the
#: stroke; matching is therefore an overlap test in x and a proximity test in y (which is what
#: separates one staff system from the next).
ANCHOR_X_TOLERANCE = 8.0
ANCHOR_Y_TOLERANCE = 12.0

#: Sidecar ``scorepipe.copisteria`` writes next to every page image it extracts from a vector PDF.
VECTOR_SIDECAR_SUFFIX = ".octava.json"


def _word_boxes(texts: Any) -> list[tuple[float, float, float, float]]:
    boxes: list[tuple[float, float, float, float]] = []
    for token in texts or ():
        if not isinstance(token, dict):
            continue
        raw = str(token.get("text") or "").strip().lower().rstrip(".:,;")
        if not raw:
            continue
        if raw.split()[-1] not in LINE_WORDS:
            continue
        box = token.get("xyxy")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        try:
            boxes.append(tuple(float(v) for v in box))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    return boxes


def _octave_records(rd: Any):
    """Yield ``(symbol, record)`` for every symbol the reading classes as an octave spanner."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or not isinstance(tok, dict):
        return
    for symbol in getattr(lay, "syms", []) or []:
        record = tok.get(getattr(symbol, "i", -1))
        if not isinstance(record, dict):
            continue
        cls_record = record.get("cls")
        if not isinstance(cls_record, dict):
            continue
        if not str(cls_record.get("v") or "").startswith("octave"):
            continue
        yield symbol, cls_record


def fix_text_line_octaves(rd: Any, texts: Any, *, gap_px: float = GAP_PX, band_px: float = BAND_PX) -> int:
    """Re-type octave spanners that a printed line word owns; return how many were re-typed."""
    boxes = _word_boxes(texts)
    if not boxes:
        return 0
    changed = 0
    for symbol, cls_record in _octave_records(rd):
        box = getattr(symbol, "box", None)
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        for wx0, wy0, wx1, wy1 in boxes:
            if not (wx1 - 0.2 * gap_px <= float(box[0]) <= wx1 + gap_px):
                continue
            if not (wy0 - band_px <= float(box[3]) and float(box[1]) <= wy1 + band_px):
                continue
            cls_record["v"] = TEXT_LINE_CLASS
            changed += 1
            break
    _debug("text-line rule: re-typed %d spanner(s) from %d word(s)", changed, len(boxes))
    return changed


def printed_ottavas(report: dict) -> list[dict]:
    """The printed brackets a ``scorepipe.vector_spans`` page report carries, as match anchors.

    Both decodable spans (``kind: ottava``) and undecodable candidates count: a Sibelius/Finale
    export sets the numeral in a font without ``ToUnicode``, so the stroke is printed evidence even
    when its numeral cannot be read -- dropping an image spanner there would lose a real bracket.
    """
    anchors: list[dict] = []
    for span in report.get("spans") or ():
        if not isinstance(span, dict) or span.get("kind") != "ottava":
            continue
        line = span.get("line")
        if isinstance(line, (list, tuple)) and len(line) == 3:
            anchors.append({"line": [float(v) for v in line], "side": (span.get("extra") or {}).get("side")})
    for cand in report.get("ottava_candidates") or ():
        if not isinstance(cand, dict):
            continue
        line = cand.get("line")
        if isinstance(line, (list, tuple)) and len(line) == 3:
            anchors.append({"line": [float(v) for v in line], "side": cand.get("side")})
    return anchors


def _printed_bracket(
    box: Any,
    dpi: float,
    anchors: list[dict],
    x_tolerance: float = ANCHOR_X_TOLERANCE,
    y_tolerance: float = ANCHOR_Y_TOLERANCE,
) -> dict | None:
    """The printed bracket a detected octave stroke belongs to, if the page shows one there.

    The detected box covers the numeral *and* its dashes, so it starts to the left of the stroke;
    the stroke is matched by horizontal overlap plus vertical proximity (which is what separates one
    staff system from the next).  ``None`` means no printed bracket is anywhere near it.
    """
    try:
        scale = 72.0 / dpi
        x0 = float(box[0]) * scale
        x1 = float(box[2]) * scale
        y_mid = (float(box[1]) + float(box[3])) / 2.0 * scale
    except (TypeError, ValueError, ZeroDivisionError, IndexError):
        return {}  # nothing measurable: leave upstream alone rather than guess
    for anchor in anchors:
        line = anchor.get("line") or ()
        if len(line) != 3:
            continue
        ax0, ax1, ay = (float(v) for v in line)
        if abs(ay - y_mid) > y_tolerance:
            continue
        if ax0 <= x1 + x_tolerance and ax1 >= x0 - x_tolerance:
            return anchor
    return None


def reconcile_octaves_with_print(
    rd: Any,
    anchors: list[dict],
    dpi: float,
    *,
    x_tolerance: float = ANCHOR_X_TOLERANCE,
    y_tolerance: float = ANCHOR_Y_TOLERANCE,
) -> tuple[int, int]:
    """Trust the printed bracket for every octave spanner; return ``(dropped, extended)``.

    ``anchors`` is :func:`printed_ottavas` output (PDF points) and the symbols are measured on the
    page raster, so ``dpi`` converts between them.

    * a stroke no printed bracket corroborates is re-typed -- it was a text line the image reader
      mistook for an ottava (``dropped``);
    * a corroborated stroke keeps its span but takes the printed stroke's end, because the reader
      stops the dashes at the bar line while the engraver runs them on to the last note they cover
      (``extended``).

    An empty anchor list means "the page prints no bracket at all".  A caller that could not read
    the vector layer must pass ``None`` instead, which leaves the reading untouched -- the upstream
    behaviour, and the only safe answer when there is no evidence.
    """
    if anchors is None or not dpi or dpi <= 0:
        return 0, 0
    dropped = extended = 0
    for symbol, cls_record in _octave_records(rd):
        box = getattr(symbol, "box", None)
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        anchor = _printed_bracket(box, dpi, anchors, x_tolerance, y_tolerance)
        if anchor is None:
            cls_record["v"] = TEXT_LINE_CLASS
            dropped += 1
            continue
        line = anchor.get("line") or ()
        if len(line) != 3:  # unmeasurable box: keep the span, change nothing
            continue
        printed_px = float(line[1]) * dpi / 72.0
        if printed_px > float(box[2]) + 0.5:
            symbol.box = (float(box[0]), float(box[1]), printed_px, float(box[3]))
            extended += 1
    _debug("print rule: %d anchor(s), dropped %d, extended %d", len(anchors), dropped, extended)
    return dropped, extended


def sidecar_path(page: str | Path) -> Path:
    """Where a page image's vector sidecar lives (``<stem>.octava.json`` beside the PNG)."""
    path = Path(page)
    return path.with_name(path.stem + VECTOR_SIDECAR_SUFFIX)


def load_printed_ottavas(page: str | Path) -> tuple[list[dict] | None, float]:
    """``(anchors, dpi)`` for one page image, from the sidecar ``scorepipe.copisteria`` writes.

    ``anchors`` is ``None`` when the sidecar is absent (an older page directory, a scan, or a run
    without poppler): the caller then leaves the reading alone, which is the upstream behaviour.
    """
    try:
        import json

        payload = json.loads(sidecar_path(page).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, 0.0
    if not isinstance(payload, dict):
        return None, 0.0
    anchors = payload.get("anchors")
    if not isinstance(anchors, list):
        return None, 0.0
    try:
        dpi = float(payload.get("dpi") or 0.0)
    except (TypeError, ValueError):
        dpi = 0.0
    return anchors, dpi


__all__ = [
    "ANCHOR_X_TOLERANCE",
    "ANCHOR_Y_TOLERANCE",
    "BAND_PX",
    "GAP_PX",
    "LINE_WORDS",
    "TEXT_LINE_CLASS",
    "VECTOR_SIDECAR_SUFFIX",
    "fix_text_line_octaves",
    "load_printed_ottavas",
    "printed_ottavas",
    "reconcile_octaves_with_print",
    "sidecar_path",
]
