"""Numeric page order for page-per-file outputs (``-1`` .. ``-10``), never plain ``sorted()``.

MuseScore, pdftoppm and the OMR converters all write un-zero-padded page numbers, so
lexicographic order puts page 10 between pages 1 and 2 (AGENTS.md, "MuseScore 多页导出排序").
The page number normally comes from the last run of digits in the file name, which covers
MuseScore's ``paginated_svg-10.svg``, ``rendered_10.png``, ``score.p7.png`` and a converter's
``score_p10.musicxml`` alike. A trailing rotation suffix (``_r90``/``_r180``/``_r270``) is stripped
before any of that, so ``rendered_10_r90.png`` is page 10 and not page 90; a name without digits
sorts first, by name.

Four private copies of this rule used to exist (``omr``, ``loader``, ``proof_sheet`` and
``proof_sheet.render``); the render one only looked at the segment after the last ``-`` and so
returned 0 for ``rendered_10.png``.  This is the one rule, and the old names re-export it.
"""

from __future__ import annotations

import re
from pathlib import Path

_PAGE_NUMBER = re.compile(r"\d+")
_ROTATION_SUFFIX = re.compile(r"_r(?:90|180|270)$", re.IGNORECASE)
_OMR_PAGE = re.compile(r"(?:^|_)p(\d+)$", re.IGNORECASE)


def page_number(path: str | Path) -> int:
    """Numeric page, ignoring a trailing rotation suffix; no digits means page 0."""
    stem = _ROTATION_SUFFIX.sub("", Path(path).stem)
    marked = _OMR_PAGE.search(stem)
    if marked:
        return int(marked.group(1))
    digits = _PAGE_NUMBER.findall(stem)
    return int(digits[-1]) if digits else 0


def page_sort_key(path: str | Path) -> tuple[int, str]:
    """``(page number, file name)`` for one page file; no digits means page 0."""
    name = Path(path)
    return (page_number(name), name.name)
