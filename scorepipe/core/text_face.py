"""Script-aware font choice and run-by-run text drawing for the Pillow sheets.

Windows has no single installed face that covers simplified Han *and* Hangul: Malgun Gothic (the
Korean face) draws simplified Chinese as ``.notdef`` boxes -- measured on "简体中文", which the
cover printed as four boxes -- while msyh has no Hangul.  A caption such as
``右侧原始扫描 · 가상의 악보.pdf`` therefore has to be split into same-script runs, each run asking
for a face that really contains its glyphs, and the runs drawn from one shared baseline.

This module is the one home for that logic.  It lives in ``core`` because both drawing packages
need it and one of them already depends on the other: ``proof_sheet.scoring`` imports
``confidence``, so ``confidence.paint`` cannot import ``proof_sheet`` without a circular import.
``proof_sheet.compose`` keeps its historical private names as aliases/wrappers over these
functions, so patching ``scorepipe.proof_sheet.compose._font`` still steers every drawing call.
"""

from __future__ import annotations

#: Ranges that make a line need a CJK face.  The script table below is finer (it says *which*
#: CJK family a run belongs to); this coarser table also covers CJK punctuation and full-width
#: forms, which ride along with the CJK text around them.
CJK_RANGES = (
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x2E80, 0x2FFF),  # CJK radicals
    (0x3000, 0x303F),  # CJK punctuation
    (0x3040, 0x30FF),  # kana
    (0x4E00, 0x9FFF),  # CJK unified
    (0xAC00, 0xD7AF),  # Hangul syllables
    (0xFF00, 0xFFEF),  # full-width forms
)

#: Font candidates per script, most specific first.  Windows ships all of them; a file that is
#: not installed simply falls through to the next candidate.  Ordering matters: Malgun Gothic is
#: a Korean face and draws simplified-Chinese characters as ``.notdef`` boxes (measured on
#: "简体中文", which the cover printed as four boxes), so the Chinese faces must come first for
#: Han text.
LATIN_FONTS = (
    "DejaVuSans.ttf",
    "arial.ttf",
    "segoeui.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)
HAN_FONTS = (
    "msyh.ttc",
    "simsun.ttc",
    "msyhbd.ttc",
    "NotoSansCJK-Regular.ttc",
    "NotoSansSC-Regular.otf",
    "wqy-zenhei.ttc",
    "wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "malgun.ttf",
    "YuGothR.ttc",
    "msgothic.ttc",
)
HANGUL_FONTS = (
    "malgun.ttf",
    "malgunbd.ttf",
    "NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "msyh.ttc",
    "simsun.ttc",
    "YuGothR.ttc",
)
KANA_FONTS = (
    "YuGothR.ttc",
    "msgothic.ttc",
    "NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "msyh.ttc",
    "malgun.ttf",
)

_HAN_CHARS = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x2E80, 0x2FFF))
_HANGUL_CHARS = ((0x1100, 0x11FF), (0xAC00, 0xD7AF))
_KANA_CHARS = ((0x3040, 0x30FF),)

#: A private-use code point no text font maps: its bitmap is that font's ``.notdef`` box, which
#: is how a loaded-but-glyphless candidate is detected.
NOTDEF_PROBE = "\ue000"

#: Script classes that need different faces on Windows, with the code-point ranges that define
#: them.  Everything outside these ranges -- Latin letters, digits, spaces, punctuation, and CJK
#: symbols such as ``·`` -- is ``COMMON_SCRIPT`` and rides along with the CJK text around it.
SCRIPT_RANGES = (
    ("hangul", ((0xAC00, 0xD7AF), (0x1100, 0x11FF), (0x3130, 0x318F))),
    ("kana", ((0x3040, 0x30FF),)),
    ("han", ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))),
)
COMMON_SCRIPT = "common"


def in_ranges(text: str, ranges) -> bool:
    return any(any(low <= ord(character) <= high for low, high in ranges) for character in text)


def needs_cjk(text: str) -> bool:
    """True when ``text`` contains a character outside the Latin repertoire."""
    return in_ranges(text, CJK_RANGES)


def cjk_font_names(text: str) -> list[str]:
    """CJK candidates, ordered by the script the text actually uses."""
    if in_ranges(text, _HANGUL_CHARS):
        primary = HANGUL_FONTS
    elif in_ranges(text, _KANA_CHARS):
        primary = KANA_FONTS
    else:
        primary = HAN_FONTS
    names: list[str] = []
    for name in primary + HAN_FONTS + HANGUL_FONTS + KANA_FONTS:
        if name not in names:
            names.append(name)
    return names


def covers(font, text: str) -> bool:
    """False when the font draws its ``.notdef`` box for one of the non-Latin characters."""
    try:
        notdef = bytes(font.getmask(NOTDEF_PROBE))
    except Exception:  # a bitmap font without masks; nothing better to check
        return True
    for character in text:
        if ord(character) < 0x2E80:
            continue
        try:
            if bytes(font.getmask(character)) == notdef:
                return False
        except Exception:
            return False
    return True


def font(size: int, text: str | None = None):
    """A font that can actually render ``text`` (CJK/Hangul files otherwise print as boxes)."""
    from PIL import ImageFont

    needs = bool(text) and needs_cjk(text)
    names = cjk_font_names(text) if needs else []
    names += [name for name in LATIN_FONTS if name not in names]
    fallback = None
    for name in names:
        try:
            face = ImageFont.truetype(name, size)
        except OSError:
            continue
        if not needs or covers(face, text):
            return face
        fallback = fallback or face  # loadable but glyphless: last resort before the default
    if fallback is not None:
        return fallback
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow < 10
        return ImageFont.load_default()


def script_of(character: str) -> str:
    """The script class of one character: ``"han"``, ``"hangul"``, ``"kana"`` or ``"common"``."""
    code = ord(character)
    for script, ranges in SCRIPT_RANGES:
        if any(low <= code <= high for low, high in ranges):
            return script
    return COMMON_SCRIPT


def text_runs(text: str) -> list[tuple[str, str]]:
    """Cut ``text`` into ``(script, run_text)`` runs, one face per run.

    A caption like ``右侧原始扫描 · 가상의 악보.pdf`` mixes Han and Hangul, and no single installed
    face covers both (Malgun draws the simplified Chinese as ``.notdef`` boxes, msyh has no
    Hangul), so the line has to be drawn in pieces.  Common characters wait for the next CJK run
    and join it, so a caption that opens with punctuation keeps it on the face of the text it
    introduces.  A Common tail that nothing follows (``.pdf`` after the Hangul name) becomes a run
    of its own and gets the Latin face it was written for.
    """
    runs: list[list[str]] = []
    pending = ""
    for character in text:
        script = script_of(character)
        if script == COMMON_SCRIPT:
            pending += character
            continue
        if runs and runs[-1][0] == script:
            runs[-1][1] += pending + character
        else:
            runs.append([script, pending + character])
        pending = ""
    if pending:
        runs.append([COMMON_SCRIPT, pending])
    return [(script, run_text) for script, run_text in runs]


def run_layout(text: str, size: int, *, font_func) -> list[tuple[str, object, int, int]]:
    """``(run_text, font, ascent, descent)`` for every run of ``text`` at ``size``.

    ``font_func`` is passed in by the caller (``proof_sheet`` passes its own ``_font``), so the
    tests that patch a package's ``_font`` to inspect which face each run asks for keep working.
    """
    layout: list[tuple[str, object, int, int]] = []
    for _script, run_text in text_runs(text):
        face = font_func(size, run_text)
        ascent, descent = face.getmetrics()
        layout.append((run_text, face, ascent, descent))
    return layout


def runs_width(layout) -> float:
    """Advance width of an already-laid-out line: the sum of its runs' ``getlength``."""
    return sum(face.getlength(run_text) for run_text, face, _ascent, _descent in layout)


def text_width(text: str, size: int, *, font_func) -> int:
    """Advance width of ``text`` at ``size``, summed over its runs.

    ``face.getlength(whole_caption)`` measures the whole string with one face, but a mixed caption
    is drawn run by run, so centring or right-aligning on that single measurement drifts by the
    width difference between the faces.
    """
    return round(runs_width(run_layout(text, size, font_func=font_func)))


def line_height(layout) -> int:
    """Height of a laid-out line: the tallest run's ``ascent + descent``.

    Runs share one baseline, so the line box is as tall as the run with the deepest descent plus
    the tallest ascent.
    """
    return max((ascent + descent for _text, _face, ascent, descent in layout), default=0)


def _draw_runs(draw, layout, *, x: float, top: int, fill) -> None:
    """Draw laid-out runs left to right on one shared baseline.

    The first run's *ink* top sits at ``top`` and every later run is drawn at ``baseline - ascent``
    of its own face, so faces with different ascenders stay on one baseline.
    """
    first_text, first_face, first_ascent, _first_descent = layout[0]
    baseline = top - draw.textbbox((0, 0), first_text, font=first_face)[1] + first_ascent
    for run_text, face, ascent, _descent in layout:
        draw.text((x, baseline - ascent), run_text, font=face, fill=fill)
        x += face.getlength(run_text)


def draw_left(draw, text: str, size: int, *, x: float, top: int, fill, font_func) -> int:
    """Draw ``text`` with its left edge at ``x`` and its first run's ink top at ``top``.

    A one-run line is drawn with the plain single anchor (``draw.text((x, top))``), so every
    existing Latin line keeps its exact pixels; a mixed line hangs from the shared baseline.
    Returns the line height (the tallest run's ``ascent + descent``).
    """
    layout = run_layout(text, size, font_func=font_func)
    if not layout:
        return 0
    if len(layout) == 1:
        run_text, face, _ascent, _descent = layout[0]
        draw.text((x, top), run_text, font=face, fill=fill)
        return line_height(layout)
    _draw_runs(draw, layout, x=x, top=top, fill=fill)
    return line_height(layout)


def draw_right(draw, text: str, size: int, *, right: float, top: int, fill, font_func) -> int:
    """Draw ``text`` with its right edge at ``right`` and its ink top at ``top``.

    The start is ``right`` minus the *sum* of the run advances: measuring the whole string with
    one face leaves a mixed line's right edge short or long by the width difference between the
    faces, which shows up immediately in the right-aligned footer cell.
    """
    layout = run_layout(text, size, font_func=font_func)
    if not layout:
        return 0
    if len(layout) == 1:
        run_text, face, _ascent, _descent = layout[0]
        draw.text((right - draw.textlength(run_text, font=face), top), run_text, font=face, fill=fill)
        return line_height(layout)
    _draw_runs(draw, layout, x=right - runs_width(layout), top=top, fill=fill)
    return line_height(layout)


def draw_caption(draw, text: str, size: int, *, left: int, width: int, top: int, fill, font_func) -> int:
    """Draw one centred caption under its column; returns the line height.

    The line keeps the single-run anchor: the first run's *ink* top sits at ``top``, so a caption
    does not jump by the ascent difference the moment a second script run appears.  Its baseline is
    therefore ``top - ink_top + ascent`` of that run, and every later run is drawn at
    ``baseline - ascent`` of its own face -- one shared baseline for faces with different
    ascenders.  The line is as tall as the tallest run's ``ascent + descent``.  A caption that has
    one run keeps the old ``textbbox`` arithmetic pixel for pixel, so existing sheets do not move.
    """
    layout = run_layout(text, size, font_func=font_func)
    if not layout:
        return 0
    if len(layout) == 1:
        run_text, face, _ascent, _descent = layout[0]
        box = draw.textbbox((0, 0), run_text, font=face)
        draw.text(
            (left + (width - (box[2] - box[0])) / 2 - box[0], top - box[1]),
            run_text,
            font=face,
            fill=fill,
        )
        return line_height(layout)
    _draw_runs(draw, layout, x=left + (width - runs_width(layout)) / 2, top=top, fill=fill)
    return line_height(layout)
