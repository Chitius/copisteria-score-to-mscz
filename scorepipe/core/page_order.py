"""Numeric page order for page-per-file outputs (``-1`` .. ``-10``), never plain ``sorted()``.

MuseScore, pdftoppm and the OMR converters all write un-zero-padded page numbers, so
lexicographic order puts page 10 between pages 1 and 2 (AGENTS.md, "MuseScore 多页导出排序").
The page number is the **last** run of digits in the file name, which covers MuseScore's
``paginated_svg-10.svg``, ``rendered_10.png``, ``score.p7.png`` and a converter's
``score_p10.musicxml`` alike; a name without digits sorts first, by name.

Four private copies of this rule used to exist (``omr``, ``loader``, ``proof_sheet`` and
``proof_sheet.render``); the render one only looked at the segment after the last ``-`` and so
returned 0 for ``rendered_10.png``.  This is the one rule, and the old names re-export it.
"""

from __future__ import annotations

import re
from pathlib import Path

_PAGE_NUMBER = re.compile(r"\d+")


def page_sort_key(path: str | Path) -> tuple[int, str]:
    """``(page number, file name)`` for one page file; no digits means page 0."""
    name = Path(path)
    digits = _PAGE_NUMBER.findall(name.stem)
    return (int(digits[-1]), name.name) if digits else (0, name.name)
