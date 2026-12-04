"""Evidence for printed lines in a vector PDF: "anchor + line" spans, read with poppler only.

A dashed text line (8va/15ma brackets, ``rit. ----``, ``cresc. ----``) is stored by every
engraver as an anchor -- a music-font glyph or a word in the text layer -- followed by a dashed
horizontal stroke.  This module reads the two with poppler and pairs them:

* ``pdftotext -bbox`` gives the text-layer words with their x; the y it reports for music-font
  glyphs is the font box on MuseScore 4 exports (30-40 pt off), so only x and the vertical
  *order* are trusted.
* ``pdftocairo -svg`` gives every stroke; dashed horizontal ones are the lines, and the
  ``<use>`` elements give each glyph's true baseline y.

A span is emitted only when the line starts within :data:`MAX_GAP` points right of the anchor and
the anchors that share an x column pair one-to-one, top to bottom, with the lines starting there.
Anything else is returned as ``unresolved``.  Nothing here touches a score: the result is
proposed evidence with a bbox in PDF points, and a reviewer still confirms span and measure
anchors before writing a patch or a mark.

Pedal lines are solid, and a solid line cannot be found by x alone: MuseScore cuts the staff
into fragments, so on real pages 93 % of text-layer words have a solid stroke starting right
after them.  A pedal line is accepted only when the stroke starts right after a ``Ped.`` glyph,
the glyph's ``<use>`` baseline lies within :data:`PEDAL_TIE` points of the stroke, and the stroke
is not on a staff line.  Measured with every word of twelve real pages treated as a ``Ped.``
anchor: 0 false positives in 6821; all seven hooked, continued and plain pedal lines of five
MuseScore 4 mock files were found.  MuseScore 3 pedal lines are still unverified (no MuseScore 3
sample has been examined yet), so a miss there is reported unresolved, never guessed.
"""

from __future__ import annotations

import collections
import html
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .core.line_words import has_line_word, is_gradual_word
from .core.process import ascii_safe_path, run_tool

#: The line starts this many points right of the anchor.  True matches sit at 2.3-2.6 pt on both
#: MuseScore generations; 15 pt let systems that share a left margin pair with each other's lines.
MAX_GAP = 6.0

#: Anchors whose right edges are within this distance form one column.
COLUMN_TOLERANCE = 6.0

#: A pedal stroke must lie this close to the ``<use>`` baseline of its ``Ped.`` glyph.
PEDAL_TIE = 8.0

#: Seconds one poppler call may take.  Both probes read a single page, so this only trips on a
#: wedged binary; without it a hung reader blocks the whole probe with no diagnostic.
PROBE_TIMEOUT = 120.0

#: A number as the SVG and ``pdftotext -bbox`` prints it: optional minus, optional integer part,
#: optional fraction.  ``.5``, ``-3.25`` and ``10`` all have to parse, and they stay floats.
_NUMBER = r"-?(?:\d+(?:\.\d*)?|\.\d+)"

#: `stroke-width` may carry a CSS unit (``1.5pt``, ``.5``, ``0.75px``); widths only rank lines
#: against each other, so they are normalised to PDF points before use.
_LENGTH = re.compile(rf"\s*({_NUMBER})\s*(pt|px|mm|pc|in)?\s*\Z", re.IGNORECASE)
_UNIT_POINTS = {"": 1.0, "pt": 1.0, "px": 0.75, "pc": 12.0, "mm": 72 / 25.4, "in": 72.0}

#: SMuFL ottava numerals as MuseScore 4 prints them (measured on 4.6.5): 8va and 8vb both print
#: "8" (U+E510), 15ma and 15mb both "15" (U+E514), 22ma and 22mb both "22" (U+E517).  U+E511..E513
#: and U+E516 are the SMuFL alternates and are accepted too, in case another engraver uses them.
OTTAVA_NUMERALS = {
    "\ue510": "8", "\ue511": "8", "\ue512": "8", "\ue513": "8",
    "\ue514": "15", "\ue515": "15", "\ue516": "22", "\ue517": "22",
}

#: Pedal marks: the glyph MuseScore prints for "Ped." and the asterisk that closes a no-line pedal.
PEDAL_GLYPHS = {"\ue650": "Ped.", "\ue651": "Ped.", "\ue652": "*", "\ue653": "*", "\ue654": "*"}

_WORD = re.compile(
    rf'<word xMin="({_NUMBER})" yMin="({_NUMBER})" xMax="({_NUMBER})" yMax="({_NUMBER})">([^<]*)</word>'
)
_PATH = re.compile(r"<path([^>]*)/>")
_STYLE = re.compile(r'style="([^"]*)"')
_D_ATTR = re.compile(r' d="([^"]*)"')
_MATRIX = re.compile(
    rf'transform="matrix\(({_NUMBER}),({_NUMBER}),({_NUMBER}),({_NUMBER}),({_NUMBER}),({_NUMBER})\)"'
)
_USE = re.compile(rf'<use[^>]*x="({_NUMBER})" y="({_NUMBER})"')
_TOKEN = re.compile(rf"[MLZ]|{_NUMBER}(?:[eE][-+]?\d+)?")
_CURVE = re.compile(r"[CcQqSsTtAa]")


@dataclass(frozen=True)
class Anchor:
    kind: str  # "ottava" | "line-word" | "gradual" | "pedal"
    label: str  # what to print: "8", "15", "cresc.", "rit.", "Ped.", "*"
    x0: float
    x1: float
    y_order: float  # only the order among anchors in a column is trusted
    codepoint: str = ""


@dataclass(frozen=True)
class Line:
    x0: float
    x1: float
    y: float


@dataclass(frozen=True)
class Stroke:
    """A solid, horizontal-led stroked subpath: the shape of a pedal line."""

    x0: float  # leftmost point (a start hook's tip if there is one)
    x1: float
    y: float
    points: int  # path points including hooks
    plain: bool  # no hooks at either end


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


@dataclass(frozen=True)
class Geometry:
    """What one page's SVG offers for matching."""

    dashed: tuple[Line, ...]
    strokes: tuple[Stroke, ...]
    uses: tuple[tuple[float, float], ...]  # glyph baselines (x, y)
    staves: tuple[tuple[float, float], ...]  # (top line y, bottom line y) per staff

    def side_of(self, y: float) -> str | None:
        """``"above"``/``"below"`` the nearest staff, or ``None`` when there is no staff."""
        if not self.staves:
            return None
        def distance(staff):
            top, bottom = staff
            return 0.0 if top <= y <= bottom else min(abs(y - top), abs(y - bottom))
        nearest = min(self.staves, key=distance)
        top, bottom = nearest
        if top <= y <= bottom:
            return "on"
        return "above" if y < top else "below"


def find_tool(name: str, explicit: str | None = None, env: str | None = None) -> str:
    if explicit:
        return explicit
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"{name} not found: install poppler or pass its path")


def page_bbox(pdf: str | Path, page: int, pdftotext: str | None = None) -> str:
    binary = find_tool("pdftotext", pdftotext)
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool(
            [binary, "-f", str(page), "-l", str(page), "-bbox", "-enc", "UTF-8", str(safe_pdf), "-"],
            timeout=PROBE_TIMEOUT,
            what="pdftotext",
        )
    if completed.returncode != 0:
        raise RuntimeError(f"pdftotext failed: {(completed.stderr or '').strip()[:500]}")
    return completed.stdout


def page_svg(pdf: str | Path, page: int, pdftocairo: str | None = None) -> str:
    binary = find_tool("pdftocairo", pdftocairo)
    with ascii_safe_path(pdf) as safe_pdf, tempfile.TemporaryDirectory() as tmp:
        stem = Path(tmp) / "page"
        completed = run_tool(
            [binary, "-svg", "-f", str(page), "-l", str(page), str(safe_pdf), str(stem)],
            timeout=PROBE_TIMEOUT,
            what="pdftocairo",
        )
        if completed.returncode != 0:
            raise RuntimeError(f"pdftocairo failed: {(completed.stderr or '').strip()[:500]}")
        produced = sorted(p for p in Path(tmp).glob("page*") if p.is_file())
        if not produced:
            raise RuntimeError("pdftocairo produced no SVG")
        # pdftocairo writes warnings to stderr and nothing to stdout, but capture_output keeps
        # any of it out of the ``--json`` report this feeds.
        return produced[0].read_text(encoding="utf-8", errors="replace")


def _length_points(value: str) -> float:
    """``"1.5pt"`` / ``"0.75"`` / ``".5"`` -> points; an unknown unit or garbage is ``0.0``.

    ``stroke-width`` only ranks strokes against each other (the modal width is the staff line), so
    a wrong unit costs a grouping comparison, not a coordinate.  Units are normalised because a
    page may mix ``pt`` with ``px``/``mm``/``pc``/``in``; ``%``/``em`` have no absolute meaning
    here and fall back to 0.
    """
    match = _LENGTH.match(value or "")
    if not match:
        return 0.0
    return float(match.group(1)) * _UNIT_POINTS[(match.group(2) or "").lower()]


def parse_anchors(bbox_xml: str) -> list[Anchor]:
    """Text-layer anchors: ottava numerals, pedal glyphs, cresc./dim. words and gradual words.

    The XML is read with a regex, not ``ElementTree``, so the character references ``pdftotext``
    writes (``&amp;`` and ``&#xE510;``) are still encoded here and are unescaped explicitly.
    """
    anchors: list[Anchor] = []
    for m in _WORD.findall(bbox_xml):
        text = html.unescape(m[4])
        x0, x1 = float(m[0]), float(m[2])
        numeral_char = next((c for c in text if c in OTTAVA_NUMERALS), None)
        numeral = OTTAVA_NUMERALS[numeral_char] if numeral_char else None
        pedal = next((PEDAL_GLYPHS[c] for c in text if c in PEDAL_GLYPHS), None)
        if numeral:
            anchors.append(
                Anchor("ottava", numeral, x0, x1, float(m[1]), f"U+{ord(numeral_char):04X}")
            )
        elif pedal:
            anchors.append(Anchor("pedal", pedal, x0, x1, float(m[1])))
        elif not any(0xE000 <= ord(c) <= 0xF8FF for c in text):
            word = text.strip()
            if has_line_word(word):
                anchors.append(Anchor("line-word", word, x0, x1, float(m[1])))
            elif is_gradual_word(word):
                anchors.append(Anchor("gradual", word, x0, x1, float(m[1])))
    return anchors


def _subpaths(d: str) -> list[list[tuple[float, float]]]:
    """``'M x y L x y L x y'`` -> point lists; a path with curves or arcs yields nothing."""
    if _CURVE.search(d):
        return []
    toks = _TOKEN.findall(d)
    subs: list[list[tuple[float, float]]] = []
    current = None
    i = 0
    while i < len(toks):
        tok = toks[i]
        if tok == "M":
            current = [(float(toks[i + 1]), float(toks[i + 2]))]
            subs.append(current)
            i += 3
        elif tok == "L":
            if current is None:
                return []
            current.append((float(toks[i + 1]), float(toks[i + 2])))
            i += 3
        else:
            i += 1
    return subs


def _stroked_subpaths(svg: str):
    """Yield ``(style, points)`` for every stroked (non-filled) subpath in page points."""
    for attrs in _PATH.findall(svg):
        style = dict(re.findall(r"([\w-]+):([^;]+)", (_STYLE.search(attrs) or [None, ""])[1]))
        if style.get("fill", "none") != "none":
            continue
        m = _MATRIX.search(attrs)
        a, b, c, d_, e, f = (float(m.group(i)) for i in range(1, 7)) if m else (1, 0, 0, 1, 0, 0)
        path_d = (_D_ATTR.search(attrs) or [None, ""])[1]
        for points in _subpaths(path_d):
            yield style, [(a * x + c * y + e, b * x + d_ * y + f) for x, y in points]


def _hook(p: tuple[float, float], q: tuple[float, float]) -> float:
    return ((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2) ** 0.5


def parse_geometry(svg: str) -> Geometry:
    """Dashed lines, pedal-shaped strokes, glyph baselines and staff positions of one page."""
    dashed: list[Line] = []
    strokes: list[Stroke] = []
    widths: collections.Counter = collections.Counter()
    rows: dict[float, set[float]] = collections.defaultdict(set)
    for style, pts in _stroked_subpaths(svg):
        if len(pts) < 2:
            continue
        start = 0
        if (
            abs(pts[0][1] - pts[1][1]) > 0.5
            and len(pts) >= 3
            and abs(pts[1][1] - pts[2][1]) <= 0.5
            and 2 <= _hook(pts[0], pts[1]) <= 15
        ):
            start = 1  # angled start hook: tip first, the horizontal segment begins at point 1
        body = pts[start:]
        if abs(body[0][1] - body[1][1]) > 0.5:
            continue
        length = abs(body[1][0] - body[0][0])
        y = body[0][1]
        x0, x1 = sorted((pts[0][0], body[1][0]))
        if "stroke-dasharray" in style:
            if length > 2:
                dashed.append(Line(round(x0, 3), round(x1, 3), round(y, 3)))
            continue
        hooks = body[2:]
        hooks_ok = len(hooks) <= 2 and all(2 <= _hook(p, q) <= 15 for p, q in zip(body[1:], hooks))
        if not hooks_ok:
            continue
        width = round(_length_points(style.get("stroke-width", "0")), 2)
        if length >= 20:
            widths[width] += 1
            rows[width].add(round(y, 1))
        # A plain line must be long: ledger-line fragments beside a notehead are about 16 pt.
        if length >= (10 if hooks or start else 20):
            strokes.append(Stroke(round(x0, 3), round(x1, 3), round(y, 3), len(pts), not hooks and not start))
    staves: list[tuple[float, float]] = []
    if widths:
        ys = sorted(rows[widths.most_common(1)[0][0]])
        i = 0
        while i < len(ys):
            j = i
            while j + 1 < len(ys) and 2 < ys[j + 1] - ys[j] < 8:
                j += 1
            if j - i + 1 >= 5:
                staves.append((ys[i], ys[j]))
            i = j + 1
    uses = tuple((float(x), float(y)) for x, y in _USE.findall(svg))
    # Staff-line segments start right after glyphs too (MuseScore cuts the staff around them);
    # dropping them here keeps the pedal candidates to what sits off the staff.
    strokes = [s for s in strokes if not any(top - 1 <= s.y <= bottom + 1 for top, bottom in staves)]
    return Geometry(tuple(dashed), tuple(strokes), uses, tuple(staves))


def parse_dashed_lines(svg: str) -> list[Line]:
    """Dashed horizontal strokes, in page points."""
    return list(parse_geometry(svg).dashed)


def match_spans(
    anchors: list[Anchor], lines: list[Line], *, max_gap: float = MAX_GAP,
    column_tolerance: float = COLUMN_TOLERANCE,
) -> tuple[list[Span], list[dict]]:
    """Pair dashed lines with anchors; returns ``(spans, unresolved)``.

    Anchors whose right edges fall within ``column_tolerance`` of each other form one column
    (systems share a left margin).  Columns are taken greedily, left to right: the smallest
    remaining right edge opens a column, every anchor not yet in a column whose right edge is
    within ``column_tolerance`` of it joins that column, and claimed anchors are skipped, so an
    anchor belongs to exactly one column.  With right edges 100, 105 and 110 and a 6 pt tolerance
    that is ``{100, 105}`` then ``{110}``; the old code put 105 into both columns and paired its
    line twice.  A column pairs only when exactly as many lines start within ``max_gap`` right of
    its anchors; they are matched top to bottom, and a line pairs at most once.  Pedal anchors are
    not dashed lines and are ignored here (:func:`match_pedal` handles them).
    """
    dashed = [a for a in anchors if a.kind in ("ottava", "line-word", "gradual")]
    spans: list[Span] = []
    unresolved: list[dict] = []
    used: set[int] = set()
    used_lines: set[int] = set()
    for i in sorted(range(len(dashed)), key=lambda k: (dashed[k].x1, dashed[k].y_order)):
        if i in used:
            continue
        a = dashed[i]
        group = [
            j for j, b in enumerate(dashed)
            if j not in used and abs(b.x1 - a.x1) <= column_tolerance
        ]
        used.update(group)
        candidates = sorted(
            {
                k for j in group for k, line in enumerate(lines)
                if k not in used_lines and -1 <= line.x0 - dashed[j].x1 <= max_gap
            },
            key=lambda k: lines[k].y,
        )
        if len(candidates) == len(group):
            for j, k in zip(sorted(group, key=lambda j: dashed[j].y_order), candidates):
                b, line = dashed[j], lines[k]
                used_lines.add(k)
                note = (
                    "8va and 8vb share the numeral 8: confirm the subtype from the line's side of the staff"
                    if b.kind == "ottava" and b.label == "8"
                    else ""
                )
                spans.append(Span(b.kind, b.label, [b.x0, b.x1], [line.x0, line.x1, line.y],
                                  _bbox(b.x0, line), note=note, extra={"codepoint": b.codepoint}))
        else:
            for j in group:
                b = dashed[j]
                entry = {
                    "kind": b.kind, "label": b.label, "anchor": [b.x0, b.x1],
                    "reason": f"{len(group)} anchor(s) vs {len(candidates)} dashed line start(s) in this column",
                }
                if b.kind == "ottava" and not candidates:
                    # A numeral with nothing after it is the printed form of a one-chord ottava
                    # (numeral and end hook only, no dashed line); the ottava patch accepts
                    # ``start == end`` for it.  It is still a candidate: an export that draws the
                    # line in an unknown way looks the same, so the crop decides.
                    entry["candidate"] = "ottava-single-chord"
                    entry["hint"] = (
                        "no dashed line starts after this numeral: a single-chord ottava prints only the "
                        "numeral and an end hook (an ottava patch may set start == end), or this export draws "
                        "the line differently -- confirm with crop"
                    )
                unresolved.append(entry)
    spans.sort(key=lambda s: (s.line[2], s.line[0]))
    return spans, unresolved


def match_pedal(anchors: list[Anchor], geometry: Geometry, *, max_gap: float = MAX_GAP) -> tuple[list[Span], list[dict]]:
    """Pair ``Ped.`` glyphs with solid pedal lines; returns ``(spans, unresolved)``.

    Three conditions, all measured (see the module docstring): the stroke starts within
    ``max_gap`` right of the glyph; a ``<use>`` baseline at the glyph's x lies within
    :data:`PEDAL_TIE` of the stroke's y; the stroke is not on a staff line.  A ``Ped.`` glyph
    without a line is the asterisk style and is reported as such, never guessed.
    """
    spans: list[Span] = []
    unresolved: list[dict] = []
    for a in anchors:
        if a.kind != "pedal" or a.label != "Ped.":
            continue
        candidates = [s for s in geometry.strokes if -1 <= s.x0 - a.x1 <= max_gap]
        tied = [
            s for s in candidates
            if any(abs(ux - a.x0) < 0.6 and abs(uy - s.y) <= PEDAL_TIE for ux, uy in geometry.uses)
        ]
        off_staff = [s for s in tied if not any(top - 1 <= s.y <= bottom + 1 for top, bottom in geometry.staves)]
        entry = {"kind": "pedal", "label": a.label, "anchor": [a.x0, a.x1]}
        if not candidates:
            unresolved.append({**entry, "reason": "no solid line starts after Ped. (asterisk style or an unknown export)"})
        elif len(off_staff) == 1:
            s = off_staff[0]
            side = geometry.side_of(s.y)
            spans.append(Span(
                "pedal", a.label, [a.x0, a.x1], [s.x0, s.x1, s.y], _bbox(a.x0, Line(s.x0, s.x1, s.y)),
                note="pedal line: confirm the release mark and any change (∧) with crop",
                extra={"shape": f"{s.points}pt", "plain": s.plain, "side": side},
            ))
        elif not off_staff:
            unresolved.append({**entry, "reason": "a stroke starts after Ped. but lies on a staff line or is not tied to the glyph"})
        else:
            unresolved.append({**entry, "reason": f"{len(off_staff)} pedal-shaped strokes start after Ped.; ambiguous"})
    spans.sort(key=lambda s: (s.line[2], s.line[0]))
    return spans, unresolved


def _bbox(anchor_x0: float, line: Line) -> list[float]:
    return [round(min(anchor_x0, line.x0), 1), round(line.y - 10, 1), round(line.x1, 1), round(line.y + 10, 1)]


GLYPH_GAP = 22.0   # a numeral sits within this distance left of its dashes
GLYPH_RISE = 9.0   # ... and within this vertical distance of the stroke


def ottava_candidates(geometry: Geometry, lines: list[Line]) -> list[dict]:
    """Dashed lines no decodable word anchors on, with the glyph that precedes them.

    Sibelius and Finale set ``8va`` in a font whose encoding carries no ``ToUnicode`` map, so
    ``pdftotext`` returns nothing to anchor the bracket on and the span would otherwise be dropped
    even though the page prints one.  The SVG still places the numeral's glyph immediately left of
    the dashes, so naming that glyph keeps the bracket reviewable: ``gap`` is how far its baseline
    sits from the stroke, and ``side`` repeats which side of the staff the line lies on.
    """
    candidates: list[dict] = []
    for line in sorted(lines, key=lambda item: (item.y, item.x0)):
        nearest: tuple[float, float, float] | None = None
        for x, y in geometry.uses:
            if x > line.x0 + 2.0 or abs(y - line.y) > GLYPH_RISE:
                continue
            gap = line.x0 - x
            if gap > GLYPH_GAP:
                continue
            if nearest is None or gap < nearest[0]:
                nearest = (gap, x, y)
        glyph = None
        if nearest is not None:
            gap, x, y = nearest
            glyph = {"x": round(x, 1), "y": round(y, 1), "gap": round(gap, 1)}
        left = glyph["x"] if glyph else line.x0
        candidates.append(
            {
                "kind": "ottava-candidate",
                "status": "proposed",
                "line": [round(line.x0, 1), round(line.x1, 1), round(line.y, 1)],
                "length": round(line.x1 - line.x0, 1),
                "side": geometry.side_of(line.y),
                "glyph": glyph,
                "bbox": [
                    round(left - 2.0, 1),
                    round(line.y - 10.0, 1),
                    round(line.x1 + 2.0, 1),
                    round(line.y + 10.0, 1),
                ],
                "note": (
                    "no decodable word anchors this dashed line; the glyph just before it is "
                    "usually the printed numeral -- confirm the bracket with crop"
                ),
            }
        )
    return candidates


def probe_pdf(
    pdf: str | Path, page: int, *, pdftotext: str | None = None, pdftocairo: str | None = None
) -> dict:
    """Run both tools on one page and return a JSON-ready report.

    ``vector_layer`` is false when the page has no text layer at all (a scan): nothing can be
    said about it, and the report says so instead of implying "no lines".
    """
    bbox_xml = page_bbox(pdf, page, pdftotext)
    anchors = parse_anchors(bbox_xml)
    geometry = parse_geometry(page_svg(pdf, page, pdftocairo))
    words = len(_WORD.findall(bbox_xml))
    spans, unresolved = match_spans(anchors, list(geometry.dashed))
    pedal_spans, pedal_unresolved = match_pedal(anchors, geometry)
    spans += pedal_spans
    unresolved += pedal_unresolved
    for span in spans:
        side = geometry.side_of(span.line[2])
        span.extra["side"] = side
        if span.kind == "ottava" and span.label == "8" and side in ("above", "below"):
            span.note = f"line {side} the staff: {'8va' if side == 'above' else '8vb'} if the numeral reads 8; confirm with crop"
    notes: list[str] = []
    if not words:
        notes.append("no text layer on this page (a scan?): no vector evidence, review it by eye")
    matched_lines = {(s.line[0], s.line[1], s.line[2]) for s in spans}
    unmatched = [
        line
        for line in geometry.dashed
        if (line.x0, line.x1, line.y) not in matched_lines
    ]
    candidates = ottava_candidates(geometry, unmatched)
    if candidates:
        notes.append(
            f"{len(candidates)} dashed line(s) have no anchor (no decodable word); each is listed "
            "as an ottava candidate together with the glyph that precedes it"
        )
    return {
        "page": page,
        "source": str(pdf),
        "vector_layer": bool(words),
        "bbox_space": "pdf-points",
        "spans": [asdict(s) for s in spans],
        "ottava_candidates": candidates,
        "unresolved": unresolved,
        "notes": notes,
    }
