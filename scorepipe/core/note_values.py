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


def dot_multiplier(dots: int) -> Fraction:
    """Length multiplier of ``dots`` augmentation dots: ``1``, ``3/2``, ``7/4``, ``15/8``, ...

    One spelling for the arithmetic every layer used to write its own way (``1 + (1 - 0.5**dots)``,
    ``2 - 0.5**dots``, ``sum(0.5**i ...)``); a negative count is no dot at all.
    """
    return sum(
        (Fraction(1, 2) ** index for index in range(max(0, int(dots)) + 1)), Fraction(0)
    )


def set_written_type(note, note_type: str, dots: int) -> None:
    """Rewrite a note's ``<type>``/``<dot>`` in place, keeping MusicXML's element order.

    ``<type>`` follows ``<duration>``/``<voice>`` and the dots follow the type.  A note that lost
    its ``<type>`` gets one inserted at that position, not appended: a type after ``<staff>`` is
    where a strict reader stops looking for it.  Shared by the notation-patch compiler and the
    chord-type pass so the two cannot write the element in different orders.
    """
    from xml.etree import ElementTree

    for existing_dot in list(note.findall("dot")):
        note.remove(existing_dot)
    type_el = note.find("type")
    if type_el is None:
        type_el = ElementTree.Element("type")
        children = list(note)
        insert_at = len(children)
        for index, child in enumerate(children):
            if child.tag in ("voice", "duration"):
                insert_at = index + 1
        note.insert(insert_at, type_el)
    type_el.text = note_type
    type_index = list(note).index(type_el)
    for offset in range(dots):
        note.insert(type_index + 1 + offset, ElementTree.Element("dot"))
