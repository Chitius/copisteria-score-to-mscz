"""Italian tempo words and the BPM MuseScore's Tempo palette assigns to them.

Kept in ``core`` so both the passes (which write a tempo) and the read-only verifiers (which look
for a tempo word stored as plain text) share one table without the verifier importing a pass.

A printed "Vivace" with no metronome number is a tempo indication, but MusicXML only makes a
``<words>`` element a tempo through ``<sound tempo>``, which needs a number.  The numbers below
are MuseScore's convention (``src/palette/internal/palettecreator.cpp`` in MuseScore 4), not a
reading of the page, and reports must say so.
"""

from __future__ import annotations

import re

#: Quarter-note BPM per Italian word, as in MuseScore 4's Tempo palette.
TEMPO_WORDS = {
    "Grave": 35.0,
    "Largo": 50.0,
    "Lento": 52.5,
    "Larghetto": 63.0,
    "Adagio": 71.0,
    "Andante": 92.0,
    "Andantino": 94.0,
    "Moderato": 114.0,
    "Allegretto": 116.0,
    "Allegro": 144.0,
    "Vivace": 172.0,
    "Presto": 187.0,
    "Prestissimo": 200.0,
}

#: Longest first so "Prestissimo" is not read as "Presto" and "Allegretto" as "Allegro".
_TEMPO_WORD_PATTERN = re.compile(
    r"^\s*(?P<word>" + "|".join(sorted(TEMPO_WORDS, key=len, reverse=True)) + r")(?![A-Za-z])",
    re.IGNORECASE,
)


def canonical_tempo_word(name: str) -> str | None:
    """The palette spelling of ``name`` (case-insensitive), or ``None`` when it is not one."""
    if not isinstance(name, str):
        return None
    stripped = name.strip()
    for word in TEMPO_WORDS:
        if word.lower() == stripped.lower():
            return word
    return None


def leading_tempo_word(text: str) -> str | None:
    """The tempo word a printed text starts with, in palette spelling ("Andante Misterioso" ->
    "Andante"), or ``None``.  Used by both the inject pass and the verifier."""
    match = _TEMPO_WORD_PATTERN.match(text or "")
    return canonical_tempo_word(match.group("word")) if match else None
