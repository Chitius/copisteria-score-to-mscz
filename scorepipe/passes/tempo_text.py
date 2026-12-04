"""Printed metronome notation: recognise it, and expand the ASCII beat-unit shorthand.

Facts document the shorthand (``q = 72``) because a JSON claim should not have to carry a music
glyph, but MuseScore prints a ``<words>`` text verbatim: a delivery therefore showed a literal
"q = 135" where the source had a quarter note (one scan, page 1).  Expanding the shorthand before the
text is written gives MuseScore the character it prints with its own music font.

Italian tempo words (:data:`TEMPO_WORDS`, :func:`canonical_tempo_word`, :func:`leading_tempo_word`)
live in :mod:`scorepipe.core.tempo_words` so the verifiers can share them; they are re-exported
here because every tempo-text writer goes through this module.
"""

from __future__ import annotations

import re

from ..core.tempo_words import TEMPO_WORDS, canonical_tempo_word, leading_tempo_word

__all__ = [
    "BEAT_UNIT_CHARACTERS",
    "BEAT_UNIT_GLYPHS",
    "TEMPO_WORDS",
    "UNICODE_BEAT_UNITS",
    "canonical_tempo_word",
    "leading_tempo_word",
    "looks_like_tempo_text",
    "normalize_tempo_text",
]

#: ASCII beat-unit shorthand -> the character MuseScore prints.  The characters are the music
#: font's own codepoints (SMuFL ``noteQuarterUp`` and friends): MuseScore draws a private-use
#: codepoint in a ``<words>`` text with its music font.  The Unicode musical symbols (``♩`` U+2669,
#: ``♪`` U+266A, ...) do not work there -- measured on MuseScore 4.6.5, ``♩ = 152`` in a plain
#: ``<words>`` printed as ``J = 152`` in a delivered score, while ``\ue1d5 = 110`` printed as a
#: quarter note.  MuseScore writes the Unicode symbol again when it exports MusicXML itself, so a
#: re-exported file is not evidence either way; only the render is.
BEAT_UNIT_GLYPHS = {"q": "\ue1d5", "e": "\ue1d7", "h": "\ue1d9", "w": "\ue1db"}

#: The Unicode musical symbols a facts file may carry for the same units, -> the music font's.
UNICODE_BEAT_UNITS = {"\u2669": "\ue1d5", "\u266a": "\ue1d7", "\U0001d15d": "\ue1d9", "\U0001d15c": "\ue1db"}
BEAT_UNIT_CHARACTERS = frozenset(UNICODE_BEAT_UNITS) | frozenset(BEAT_UNIT_GLYPHS.values())

_SHORTHAND = re.compile(r"(?<![A-Za-z])([qehw])(\.?)(?=\s*=)")
_UNICODE_UNIT = re.compile("[" + "".join(UNICODE_BEAT_UNITS) + "]")


def looks_like_tempo_text(text: str) -> bool:
    """True for ``q = 72``-style notation (and for text that already carries a beat-unit glyph)."""
    lowered = (text or "").lower()
    return "=" in text or any(ch in BEAT_UNIT_CHARACTERS for ch in text) or lowered.startswith(("q ", "q."))


def normalize_tempo_text(text: str) -> str:
    """Write the beat unit with the music font: ``q = 72`` and ``♩ = 72`` both -> ``\\ue1d5 = 72``."""
    if not text:
        return text
    expanded = _SHORTHAND.sub(
        lambda match: BEAT_UNIT_GLYPHS[match.group(1)] + match.group(2), text
    )
    return _UNICODE_UNIT.sub(lambda match: UNICODE_BEAT_UNITS[match.group(0)], expanded)
