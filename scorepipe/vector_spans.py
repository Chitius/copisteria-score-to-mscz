"""Evidence for printed lines in a vector PDF: "anchor + line" spans, read with poppler only.

A dashed text line (8va/15ma brackets, ``rit. ----``, ``cresc. ----``) is stored by every
engraver as an anchor -- a music-font glyph or a word in the text layer -- followed by a dashed
horizontal stroke.  This module reads the two with poppler and pairs them:

* ``pdftotext -bbox`` gives the text-layer words with their x; the y it reports for music-font
  glyphs is the font box on MuseScore 4 exports (30-40 pt off), so only x and the vertical
  *order* are trusted.
* ``pdftocairo -svg`` gives every stroke; dashed horizontal ones are the lines.

A span is emitted only when the line starts within :data:`MAX_GAP` points right of the anchor and
the anchors that share an x column pair one-to-one, top to bottom, with the lines starting there.
Anything else is returned as ``unresolved``.  Nothing here touches a score: the result is
proposed evidence with a bbox in PDF points, and a reviewer still confirms subtype (8va vs 8vb
share the glyph "8"), span and measure anchors before writing a patch or a mark.

Measured on MuseScore 3 (Gurenge, 27/27 brackets) and MuseScore 4 (8va/15ma/8vb, including two
stacked at one x); the dashed ``cresc.`` lines of Suzume p4 carry no ottava glyph and are not
reported as one.  Pedal lines are solid and are not matched by this version.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .core.line_words import has_line_word, is_gradual_word

#: The line starts this many points right of the anchor.  True matches sit at 2.3-2.6 pt on both
#: MuseScore generations; 15 pt let systems that share a left margin pair with each other's lines.
MAX_GAP = 6.0

#: Anchors whose right edges are within this distance form one column.
COLUMN_TOLERANCE = 6.0

#: Ottava numerals as MuseScore 4 prints them (measured on 4.6.5): 8va and 8vb both print "8"
#: (U+E510), 15ma and 15mb both "15" (U+E514), 22ma and 22mb both "22" (U+E517).  U+E511..E513
#: and U+E516 are the SMuFL alternates and are accepted too, in case another engraver uses them.
OTTAVA_NUMERALS = {
    "\ue510": "8", "\ue511": "8", "\ue512": "8", "\ue513": "8",
    "\ue514": "15", "\ue515": "15", "\ue516": "22", "\ue517": "22",
}

#: Pedal marks are anchors too, but their line is solid; they are reported so nothing is silently
#: skipped, and never matched here.
PEDAL_GLYPHS = {"\ue650": "Ped.", "\ue651": "Ped.", "\ue652": "*", "\ue653": "*", "\ue654": "*"}

_WORD = re.compile(
    r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>'
)
_DASHED_PATH = re.compile(r"<path[^>]*stroke-dasharray[^>]*>")
_SEGMENT = re.compile(r'd="M ([\d.\-]+) ([\d.\-]+) L ([\d.\-]+) ([\d.\-]+)\s*"')
_MATRIX = re.compile(
    r'transform="matrix\(([\d.\-]+),([\d.\-]+),([\d.\-]+),([\d.\-]+),([\d.\-]+),([\d.\-]+)\)"'
)


@dataclass(frozen=True)
class Anchor:
    kind: str  # "ottava" | "line-word" | "gradual" | "pedal"
    label: str  # what to print: "8", "15", "cresc.", "rit.", "Ped."
    x0: float
    x1: float
    y_order: float  # only the order among anchors in a column is trusted
    codepoint: str = ""


@dataclass(frozen=True)
class Line:
    x0: float
    x1: float
    y: float


@dataclass
class Span:
    kind: str
    label: str
    anchor: list[float]  # [x0, x1] of the glyph/word
    line: list[float]  # [x0, x1, y]
    bbox: list[float]  # PDF points, a crop window around the whole span
    status: str = "proposed"
    bbox_space: str = "pdf-points"
    note: str = ""
    extra: dict = field(default_factory=dict)


def find_tool(name: str, explicit: str | None = None, env: str | None = None) -> str:
    if explicit:
        return explicit
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"{name} not found: install poppler or pass its path")


def page_bbox(pdf: str | Path, page: int, pdftotext: str | None = None) -> str:
    binary = find_tool("pdftotext", pdftotext)
    completed = subprocess.run(
        [binary, "-f", str(page), "-l", str(page), "-bbox", "-enc", "UTF-8", str(pdf), "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        raise RuntimeError(f"pdftotext failed: {(completed.stderr or '').strip()[:500]}")
    return completed.stdout


def page_svg(pdf: str | Path, page: int, pdftocairo: str | None = None) -> str:
    binary = find_tool("pdftocairo", pdftocairo)
    with tempfile.TemporaryDirectory() as tmp:
        stem = Path(tmp) / "page"
        subprocess.run([binary, "-svg", "-f", str(page), "-l", str(page), str(pdf), str(stem)], check=True)
        produced = sorted(p for p in Path(tmp).glob("page*") if p.is_file())
        return produced[0].read_text(encoding="utf-8", errors="replace")


def parse_anchors(bbox_xml: str) -> list[Anchor]:
    """Text-layer anchors: ottava numerals, pedal glyphs, cresc./dim. words and gradual words."""
    anchors: list[Anchor] = []
    for m in _WORD.findall(bbox_xml):
        text = m[4]
        x0, x1 = float(m[0]), float(m[2])
        numeral = next((OTTAVA_NUMERALS[c] for c in text if c in OTTAVA_NUMERALS), None)
        pedal = next((PEDAL_GLYPHS[c] for c in text if c in PEDAL_GLYPHS), None)
        if numeral:
            anchors.append(Anchor("ottava", numeral, x0, x1, float(m[1]), f"U+{ord(text[0]):04X}"))
        elif pedal:
            anchors.append(Anchor("pedal", pedal, x0, x1, float(m[1])))
        elif not any(0xE000 <= ord(c) <= 0xF8FF for c in text):
            word = text.strip()
            if has_line_word(word):
                anchors.append(Anchor("line-word", word, x0, x1, float(m[1])))
            elif is_gradual_word(word):
                anchors.append(Anchor("gradual", word, x0, x1, float(m[1])))
    return anchors


def parse_dashed_lines(svg: str) -> list[Line]:
    lines: list[Line] = []
    for tag in _DASHED_PATH.findall(svg):
        segment, matrix = _SEGMENT.search(tag), _MATRIX.search(tag)
        if not segment or not matrix:
            continue
        sx, sy, tx, ty = float(matrix[1]), float(matrix[4]), float(matrix[5]), float(matrix[6])
        x0, y0, x1, y1 = (float(v) for v in segment.groups())
        ax, ay, bx, by = tx + x0 * sx, ty + y0 * sy, tx + x1 * sx, ty + y1 * sy
        if abs(ay - by) < 0.5 and abs(bx - ax) > 2:
            lines.append(Line(round(ax, 3), round(bx, 3), round(ay, 3)))
    return lines


def match_spans(
    anchors: list[Anchor], lines: list[Line], *, max_gap: float = MAX_GAP,
    column_tolerance: float = COLUMN_TOLERANCE,
) -> tuple[list[Span], list[dict]]:
    """Pair dashed lines with anchors; returns ``(spans, unresolved)``.

    Anchors whose right edges fall within ``column_tolerance`` of each other form one column
    (systems share a left margin).  A column pairs only when exactly as many lines start within
    ``max_gap`` right of its anchors; they are matched top to bottom.  Pedal anchors never pair
    (their line is solid) and are always reported unresolved.
    """
    dashed = [a for a in anchors if a.kind in ("ottava", "line-word", "gradual")]
    spans: list[Span] = []
    unresolved: list[dict] = []
    used: set[int] = set()
    for i, a in enumerate(dashed):
        if i in used:
            continue
        group = [j for j, b in enumerate(dashed) if abs(b.x1 - a.x1) <= column_tolerance]
        for j in group:
            used.add(j)
        candidates = sorted(
            {k for j in group for k, line in enumerate(lines) if -1 <= line.x0 - dashed[j].x1 <= max_gap},
            key=lambda k: lines[k].y,
        )
        if len(candidates) == len(group):
            for j, k in zip(sorted(group, key=lambda j: dashed[j].y_order), candidates):
                b, line = dashed[j], lines[k]
                note = (
                    "8va and 8vb share the numeral 8: confirm the subtype from the line's side of the staff"
                    if b.kind == "ottava" and b.label == "8"
                    else ""
                )
                spans.append(Span(b.kind, b.label, [b.x0, b.x1], [line.x0, line.x1, line.y],
                                  _bbox(b, line), note=note, extra={"codepoint": b.codepoint}))
        else:
            for j in group:
                b = dashed[j]
                unresolved.append({
                    "kind": b.kind, "label": b.label, "anchor": [b.x0, b.x1],
                    "reason": f"{len(group)} anchor(s) vs {len(candidates)} dashed line start(s) in this column",
                })
    for a in anchors:
        if a.kind == "pedal":
            unresolved.append({
                "kind": "pedal", "label": a.label, "anchor": [a.x0, a.x1],
                "reason": "pedal lines are solid; this probe matches dashed lines only",
            })
    spans.sort(key=lambda s: (s.line[2], s.line[0]))
    return spans, unresolved


def _bbox(anchor: Anchor, line: Line) -> list[float]:
    return [round(min(anchor.x0, line.x0), 1), round(line.y - 10, 1), round(line.x1, 1), round(line.y + 10, 1)]


def probe_pdf(
    pdf: str | Path, page: int, *, pdftotext: str | None = None, pdftocairo: str | None = None
) -> dict:
    """Run both tools on one page and return a JSON-ready report.

    ``vector_layer`` is false when the page has no text layer at all (a scan): nothing can be
    said about it, and the report says so instead of implying "no lines".
    """
    bbox_xml = page_bbox(pdf, page, pdftotext)
    anchors = parse_anchors(bbox_xml)
    lines = parse_dashed_lines(page_svg(pdf, page, pdftocairo))
    words = len(_WORD.findall(bbox_xml))
    spans, unresolved = match_spans(anchors, lines)
    notes: list[str] = []
    if not words:
        notes.append("no text layer on this page (a scan?): no vector evidence, review it by eye")
    matched_lines = {(s.line[0], s.line[1], s.line[2]) for s in spans}
    for line in lines:
        if (line.x0, line.x1, line.y) not in matched_lines:
            notes.append(
                f"a dashed line at x {line.x0:.1f}..{line.x1:.1f}, y {line.y:.1f} has no anchor; "
                "not reported as a span"
            )
    return {
        "page": page,
        "source": str(pdf),
        "vector_layer": bool(words),
        "bbox_space": "pdf-points",
        "spans": [asdict(s) for s in spans],
        "unresolved": unresolved,
        "notes": notes,
    }
