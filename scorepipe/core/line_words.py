"""Printed words that stand for a *line*, not for a lone text.

``cresc. ----`` and ``dim. ----`` are dashed text lines in MuseScore (``TextLine``), and
``rit. ----`` / ``rall. ----`` are gradual tempo changes.  Written as bare ``<words>`` they lose
the span and the dashes; a verifier must therefore recognise the words.  Kept in ``core`` so the
passes that write the line and the read-only verifiers share one table.
"""

from __future__ import annotations

import re

#: Words that introduce a dashed line.  Matched anywhere in the text so "poco a poco cresc." counts.
_LINE_WORD = re.compile(
    r"\b(cresc\.?|crescendo|dim\.?|diminuendo|decresc\.?|decrescendo)\b", re.IGNORECASE
)

#: Printed abbreviations of MuseScore's gradual tempo changes, lower-case, dot included.  The
#: dotted spellings are what engravers print for the ones that would otherwise collide with plain
#: words ("cal." must not turn "calm" into a tempo change, "lent." not "lentissimo").
GRADUAL_ABBREVIATIONS = (
    "rit.", "rit", "rall.", "rall", "accel.", "accel", "string.", "string",
    "allarg.", "allarg", "cal.", "lent.", "morendo", "precip.", "precip",
    "smorz.", "smorz", "sost.", "sost",
)


def has_line_word(text: str) -> bool:
    """True when ``text`` contains a cresc./dim. family word."""
    return bool(_LINE_WORD.search(text or ""))


def is_gradual_word(text: str) -> bool:
    """True when ``text`` *starts* with a printed gradual-tempo abbreviation ("rit.", "rall.", …)."""
    lowered = (text or "").strip().lower()
    return any(lowered.startswith(word) for word in GRADUAL_ABBREVIATIONS)
