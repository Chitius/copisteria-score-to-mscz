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
    "rit.", "rit", "ritard.", "riten.", "rall.", "rall", "accel.", "accel",
    "string.", "string", "allarg.", "allarg", "cal.", "lent.", "morendo",
    "precip.", "precip", "smorz.", "smorz", "sost.", "sost",
)

#: The full spellings MuseScore's palette uses for the same changes, so a printed "ritardando"
#: is a gradual tempo change too (and "Ritmico" is not).
GRADUAL_SPELLINGS = (
    "ritardando",
    "rallentando",
    "accelerando",
    "stringendo",
    "allargando",
    "calando",
    "lentando",
    "morendo",
    "precipitando",
    "smorzando",
    "sostenuto",
)

#: A gradual word must be a **whole word**: ``str.startswith`` turned "Strings" (a section name)
#: and "Ritmico" (a character mark) into tempo changes and hid the printed text behind a spanner.
#: The dot is optional because "rit." and "rit" are both printed; the look-ahead stops a longer
#: word that merely begins with an abbreviation.
_GRADUAL_WORD = re.compile(
    r"^(?:"
    + "|".join(
        sorted(
            {word.rstrip(".") for word in GRADUAL_ABBREVIATIONS} | set(GRADUAL_SPELLINGS),
            key=len,
            reverse=True,
        )
    )
    + r")\.?(?![a-z])",
    re.IGNORECASE,
)


def has_line_word(text: str) -> bool:
    """True when ``text`` contains a cresc./dim. family word."""
    return bool(_LINE_WORD.search(text or ""))


def is_gradual_word(text: str) -> bool:
    """True when ``text`` *starts with the whole word* of a gradual-tempo abbreviation.

    "rit." / "ritardando" / "rall. molto" match; "Strings" and "Ritmico" do not, and neither does
    "lentissimo" (which is a tempo word of its own, not "lent.").
    """
    return bool(_GRADUAL_WORD.match((text or "").strip()))
