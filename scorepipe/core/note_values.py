"""MusicXML written note values in quarter notes -- one table for every layer.

``<type>`` (``maxima`` .. ``1024th``) is the written note value; this maps it to its length in
quarter notes, *before* dots (callers multiply) and before ``<time-modification>`` (tuplets).  It
does not cover ``<grace>`` (no duration at all) or ``durationType="measure"``; the callers decide
those themselves.

The same 14-row table used to live in ``core/invariants.py`` (the length verifier),
``notation_patches/common.py`` (tuplet durations) and ``passes/xml_junk_voices.py`` (bar overflow).
Three copies of a lookup table are three chances to forget a row, so the read-only verifier, the
patch compiler and the passes now share this one.  The display layer (``passes/mscx_ties``,
``passes/mscx_fragments``) writes mscx ``durationType`` values and works in floats; it uses
:data:`DURATION_TYPE_BEATS`, the same rows seen as floats.
"""

from __future__ import annotations

from fractions import Fraction

#: Written note value -> length in quarter notes (dots are added by the caller).
NOTE_TYPE_BEATS = {
    "maxima": Fraction(32),
    "long": Fraction(16),
    "breve": Fraction(8),
    "whole": Fraction(4),
    "half": Fraction(2),
    "quarter": Fraction(1),
    "eighth": Fraction(1, 2),
    "16th": Fraction(1, 4),
    "32nd": Fraction(1, 8),
    "64th": Fraction(1, 16),
    "128th": Fraction(1, 32),
    "256th": Fraction(1, 64),
    "512th": Fraction(1, 128),
    "1024th": Fraction(1, 256),
}

#: The same rows as floats, for mscx ``durationType`` arithmetic (the display layer is float based;
#: an unknown value still falls back to one quarter at the call sites).
DURATION_TYPE_BEATS = {name: float(beats) for name, beats in NOTE_TYPE_BEATS.items()}
