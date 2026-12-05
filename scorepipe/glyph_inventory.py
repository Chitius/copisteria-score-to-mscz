"""What a vector PDF prints as music-font glyphs: an inventory with positions.

A facts or patches list is decided by what the page prints -- how many parenthesised noteheads,
ottava brackets, staccato dots, pedal marks.  On a vector export every one of them is a
private-use codepoint of the music font in the text layer, so ``pdftotext -bbox`` already
counts them exactly; this module turns that into the table a reviewer would otherwise script by
hand, and places the rare glyphs (everything that is not a notehead, a flag or a rest) on the
score.

Coordinates: x comes from the text layer and is exact.  Its y is the font box (81.7 pt tall on a
MuseScore 3 export, 30-40 pt off on MuseScore 4), so the true y is taken from the page's SVG,
where each glyph is a ``<use>`` whose ``y`` is its baseline; a word is matched to the ``<use>``
elements at its left edge.  The words themselves are read by :mod:`scorepipe.core.pdftext`, whose
docstring states the font-box rule.  Nothing here touches a score: the result is proposed evidence.
"""

from __future__ import annotations

import collections
import re
from pathlib import Path

from .core import pdftext
from .core.process import ascii_safe_path, run_tool
from .vector_spans import PROBE_TIMEOUT, find_tool, page_svg

#: The SVG's glyph instances: ``(x, baseline y)`` of every ``<use>``.
_USE = re.compile(r'<use[^>]*\bx="([-\d.]+)" y="([-\d.]+)"')

#: The same instances with the glyph they draw, as ``(href, x, baseline y)``.
_USE_WITH_HREF = re.compile(
    r'<use[^>]*xlink:href="#([^"]+)"[^>]*\bx="([-\d.]+)" y="([-\d.]+)"'
)

#: The music font's private-use area.
PUA_MIN, PUA_MAX = 0xE000, 0xF8FF

#: Names of the codepoints a reviewer looks for by name (SMuFL).  Anything else is printed as
#: its codepoint; a wrong name would be worse than none, so only well-established ones are here.
GLYPH_NAMES = {
    "\ue050": "gClef",
    "\ue062": "fClef",
    "\ue0a2": "noteheadWhole",
    "\ue0a3": "noteheadHalf",
    "\ue0a4": "noteheadBlack",
    "\ue0a9": "noteheadHalfWhole",
    "\ue0aa": "noteheadWholeHalf",
    "\ue0f5": "noteheadParenthesisLeft",
    "\ue0f6": "noteheadParenthesisRight",
    "\ue1e7": "augmentationDot",
    "\ue240": "flag8thUp",
    "\ue241": "flag8thDown",
    "\ue244": "flag16thUp",
    "\ue245": "flag16thDown",
    "\ue246": "flag32ndUp",
    "\ue247": "flag32ndDown",
    "\ue260": "accidentalFlat",
    "\ue261": "accidentalNatural",
    "\ue262": "accidentalSharp",
    "\ue4a0": "articAccentAbove",
    "\ue4a1": "articAccentBelow",
    "\ue4a2": "articStaccatoAbove",
    "\ue4a3": "articStaccatoBelow",
    "\ue4c0": "fermataAbove",
    "\ue4c1": "fermataBelow",
    "\ue4e3": "restWhole",
    "\ue4e4": "restHalf",
    "\ue4e5": "restQuarter",
    "\ue4e6": "rest8th",
    "\ue4e7": "rest16th",
    "\ue4e8": "rest32nd",
    "\ue510": "ottava",
    "\ue511": "ottavaAlta",
    "\ue512": "ottavaBassa",
    "\ue513": "quindicesima",
    "\ue514": "quindicesimaAlta",
    "\ue515": "quindicesimaBassa",
    "\ue516": "ventiduesima",
    "\ue517": "ventiduesimaAlta",
    "\ue650": "keyboardPedalPed",
    "\ue651": "keyboardPedalPedAlt",
    "\ue652": "keyboardPedalAsterisk",
    "\ue653": "keyboardPedalAsteriskAlt",
    "\ue654": "keyboardPedalUp",
}

#: Codepoints printed hundreds of times per page; their positions are listed only on request.
COMMON_GLYPHS = frozenset(
    "\ue0a2\ue0a3\ue0a4\ue0a9\ue0aa\ue0ab\ue240\ue241\ue242\ue243\ue244\ue245\ue246\ue247"
    "\ue248\ue249\ue24a\ue24b\ue260\ue261\ue262\ue263\ue264\ue265\ue266\ue267\ue268\ue269"
    "\ue4e0\ue4e1\ue4e2\ue4e3\ue4e4\ue4e5\ue4e6\ue4e7\ue4e8\ue4e9\ue4ea\ue4eb"
)

#: How far a glyph's SVG origin may sit from its text-layer left edge.
BASELINE_X_TOLERANCE = 0.6

#: How far a glyph's baseline may lie outside its text-layer box (the box is the font's
#: ascent and descent, so the baseline of the glyph itself is always inside it).
BASELINE_Y_TOLERANCE = 2.0


def is_music_glyph(text: str) -> bool:
    return any(PUA_MIN <= ord(ch) <= PUA_MAX for ch in text or "")


#: Tokens a music font leaks into the text layer: a run of non-alphanumeric characters (``œ``,
#: ``Œ``, ``‰``, the legacy Chaconne letters) or a single lowercase letter (a stem or a flag).
#: ``p``/``f`` are real single-letter dynamics, so the caller decides about those.
MUSIC_FONT_JUNK = re.compile(r"^[^A-Za-z0-9=]+$|^[a-z]$")

#: One character repeated: ``ggg`` beaming bars, ``www``, ``nn``.  ``pp``/``ff``/``fff`` are
#: dynamics, so a run of a dynamic letter is text, not a leaked glyph.
REPEATED_CHAR = re.compile(r"^(?P<char>.)(?P=char)+$")

#: Letters a printed dynamic is built from (``p``, ``f``, ``mf``, ``sfz``, ``rf``...).
DYNAMIC_LETTERS = frozenset("pmfrsz")

#: Single characters that are music (dynamics) rather than leaked glyphs.
UNIT_TEXT_WORDS = frozenset({"p", "f", "P", "F"})


def is_text_word(text: str) -> bool:
    """True for a text-layer word that reads as language, not as a leaked music glyph.

    A single letter is deliberately *not* text: in a music-font text layer it is overwhelmingly a
    notehead or a stem, while a rehearsal letter is decided by its position and comes from
    ``agent_facts draft``.  Two or more characters (``leggiero``, ``sub.``, ``q»``, ``68``) are kept.
    """
    token = (text or "").strip()
    if not token or is_music_glyph(token):
        return False
    if token in UNIT_TEXT_WORDS:
        return True
    if MUSIC_FONT_JUNK.match(token):
        return False
    repeated = REPEATED_CHAR.match(token)
    if repeated and repeated.group("char").lower() not in DYNAMIC_LETTERS:
        return False
    return len(token) >= 2


STEPS = "CDEFGAB"
#: The pitch of a staff's bottom line for each clef sign (``C`` is read as alto clef).
BOTTOM_LINE = {"G": ("E", 4), "F": ("G", 2), "C": ("C", 4)}
FLAT_ORDER, SHARP_ORDER = "BEADGCF", "FCGDAEB"


def key_alterations(fifths: int) -> dict[str, int]:
    """The accidentals a key signature adds to each step: ``-3`` -> ``{B: -1, E: -1, A: -1}``."""
    if fifths < 0:
        return {step: -1 for step in FLAT_ORDER[:-fifths]}
    if fifths > 0:
        return {step: 1 for step in SHARP_ORDER[:fifths]}
    return {}


def pitch_on_staff(y: float, staff: tuple[float, float], clef_sign: str, fifths: int = 0) -> str | None:
    """The note a glyph at baseline ``y`` sits on, for a staff whose lines are at ``staff``.

    ``staff`` is the ``(top line y, bottom line y)`` pair the SVG gives; a baseline half a line
    spacing apart is the next diatonic step.  The key signature's accidentals are applied, so a
    notehead on the ``B`` line of a three-flat key reads ``Bb``; an accidental printed before the
    note is not read here.
    """
    top, bottom = staff
    if not top < bottom:
        return None
    step_letter, octave = BOTTOM_LINE.get(clef_sign, ("E", 4))
    half = (bottom - top) / 8.0
    index = octave * 7 + STEPS.index(step_letter) + round((bottom - y) / half)
    step = STEPS[index % 7]
    alter = key_alterations(fifths).get(step, 0)
    accidental = "b" * -alter if alter < 0 else "#" * alter
    return f"{step}{accidental}{index // 7}"


def parse_words(bbox_html: str, *, first_page: int = 1) -> list[dict]:
    """Music-font words of ``pdftotext -bbox`` output: ``{page, codepoints, x0, y0, x1, y1}``.

    ``first_page`` is the number of the page the output starts with: a single-page ``pdftotext``
    run numbers its only ``<page>`` 1 whatever page of the PDF it was.  The words are read by
    :func:`scorepipe.core.pdftext.parse_bbox_words`.
    """
    words: list[dict] = []
    for word in pdftext.parse_bbox_words(bbox_html, first_page=first_page):
        codepoints = [ch for ch in word.text if PUA_MIN <= ord(ch) <= PUA_MAX]
        if not codepoints:
            continue
        words.append(
            {
                "page": word.page,
                "codepoints": codepoints,
                "x0": word.x0, "y0": word.y0, "x1": word.x1, "y1": word.y1,
            }
        )
    return words


def inventory(words: list[dict], *, page: int | None = None) -> list[dict]:
    """Per codepoint: how often the page(s) print it, most frequent first."""
    counts: collections.Counter[str] = collections.Counter()
    for word in words:
        if page is not None and word["page"] != page:
            continue
        counts.update(word["codepoints"])
    return [
        {
            "codepoint": f"U+{ord(ch):04X}",
            "name": GLYPH_NAMES.get(ch),
            "count": count,
            "pages": sorted(
                {
                    word["page"]
                    for word in words
                    if ch in word["codepoints"] and (page is None or word["page"] == page)
                }
            ),
        }
        for ch, count in counts.most_common()
    ]


def attach_baselines(words: list[dict], svg: str) -> list[dict]:
    """Add to every word the SVG baseline y of the glyphs at its left edge.

    Only ``<use>`` elements inside the word's own vertical extent count: the left margin stacks
    the clefs of every system at one x, and without that limit each clef reported the whole page.
    A word that carries several glyphs (a chord's noteheads, the numeral above a chord) shares
    one text-layer box, so ``baselines`` lists every glyph there and the placed result says
    which staff each one sits on.  An empty list means the SVG places nothing at that edge.
    """
    uses = [(float(x), float(y)) for x, y in _USE.findall(svg)]
    out: list[dict] = []
    for word in words:
        low, high = word["y0"] - BASELINE_Y_TOLERANCE, word["y1"] + BASELINE_Y_TOLERANCE
        baselines = sorted(
            {
                round(y, 2)
                for x, y in uses
                if abs(x - word["x0"]) <= BASELINE_X_TOLERANCE and low <= y <= high
            }
        )
        out.append({**word, "baselines": baselines})
    return out


def svg_uses(svg: str) -> list[dict]:
    """Every glyph the SVG draws, with the glyph it references and its baseline.

    An ``<use>`` is one printed glyph: ``x`` is where it starts and ``y`` its baseline.  The
    ``href`` names the glyph in the font subset, so two instances of the same character share one,
    which is what makes a notehead distinguishable from the numeral above it.  Which references
    are noteheads is a music-font question, answered in :mod:`scorepipe.notehead_audit`.
    """
    return [
        {"href": href, "x": float(x), "y": float(y)}
        for href, x, y in _USE_WITH_HREF.findall(svg)
    ]


def page_words(pdf, page: int | None = None, *, pdftotext: str | None = None) -> tuple[str, list[dict]]:
    """The text-layer music glyphs of one page (or of every page), with the raw bbox output."""
    binary = find_tool("pdftotext", pdftotext)
    command = [binary, "-bbox", "-enc", "UTF-8"]
    if page is not None:
        command.extend(["-f", str(int(page)), "-l", str(int(page))])
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool(
            [*command, str(safe_pdf), "-"], timeout=PROBE_TIMEOUT, what="pdftotext"
        )
    if completed.returncode != 0:
        raise RuntimeError(f"pdftotext failed: {(completed.stderr or '').strip()[:500]}")
    return completed.stdout, parse_words(completed.stdout, first_page=page or 1)


def glyph_report(
    pdf,
    *,
    page: int | None = None,
    codepoints: list[str] | None = None,
    max_count: int = 20,
    with_baselines: bool = True,
    pdftotext: str | None = None,
    pdftocairo: str | None = None,
) -> dict:
    """Inventory of the music glyphs a vector PDF prints, with the positions of the rare ones.

    ``codepoints`` (like ``E0F5``) restricts the positions to those codepoints; otherwise every
    glyph printed at most ``max_count`` times is positioned and the common ones (noteheads,
    flags, rests, accidentals) are only counted.  ``with_baselines`` reads one SVG per page to
    give each glyph its true y.
    """
    pdf = Path(pdf)
    if not pdf.is_file():
        raise RuntimeError(f"PDF not found: {pdf}")
    if page is not None:
        _, page_words_list = page_words(pdf, page, pdftotext=pdftotext)
    else:
        _, page_words_list = page_words(pdf, None, pdftotext=pdftotext)
    words = page_words_list
    counts = inventory(words)
    wanted = {int(item, 16) for item in (codepoints or [])}
    rare = {
        int(item["codepoint"][2:], 16)
        for item in counts
        if item["count"] <= max_count and chr(int(item["codepoint"][2:], 16)) not in COMMON_GLYPHS
    }
    selected = wanted or rare
    positions = [word for word in words if selected & {ord(ch) for ch in word["codepoints"]}]
    baseline_note = None
    if with_baselines and positions:
        by_page: dict[int, list[dict]] = {}
        for word in positions:
            by_page.setdefault(word["page"], []).append(word)
        placed_words: list[dict] = []
        try:
            for number, group in by_page.items():
                placed_words.extend(attach_baselines(group, page_svg(pdf, number, pdftocairo)))
            positions = placed_words
        except RuntimeError as error:
            baseline_note = f"SVG baselines unavailable ({error}); y below is the text-layer font box centre"
    rows = []
    for word in sorted(positions, key=lambda word: (word["page"], word["y0"], word["x0"])):
        row = {
            "page": word["page"],
            "codepoints": [f"U+{ord(ch):04X}" for ch in word["codepoints"]],
            "names": [GLYPH_NAMES.get(ch) for ch in word["codepoints"]],
            "x": round((word["x0"] + word["x1"]) / 2, 2),
            "y_box_centre": round((word["y0"] + word["y1"]) / 2, 2),
            "bbox": [round(word["x0"], 2), round(word["y0"], 2), round(word["x1"], 2), round(word["y1"], 2)],
            "bbox_space": "pdf-points",
            "status": "proposed",
        }
        if "baselines" in word:
            row["baselines"] = word["baselines"]
        rows.append(row)
    return {
        "source_pdf": str(pdf),
        "page": page,
        "vector_layer": bool(words),
        "glyph_words": len(words),
        "glyphs": sum(len(word["codepoints"]) for word in words),
        "inventory": counts,
        "positions": rows,
        "positioned_codepoints": sorted(f"U+{value:04X}" for value in selected),
        "note": baseline_note or (
            "y is the glyph's SVG baseline (the notehead's centre); x is exact from the text layer"
            if with_baselines and rows
            else "positions list only the glyphs printed at most "
            f"{max_count} times; pass --codepoints for others"
        ),
    }
