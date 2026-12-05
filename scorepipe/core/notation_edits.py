"""Writing notation elements onto a note, in MusicXML order.

A ``<note>`` is a *sequence*: ``… <staff>?, <beam>*, <notations>*, <lyric>*, <play>?, <listen>?``.
``<notations>`` appended with ``SubElement`` therefore lands after ``<lyric>``, which the bundled
MusicXML XSD rejects:

    Element 'notations': This element is not expected. Expected is one of ( lyric, play, listen ).

Three passes wrote it that way (adding a tie to a sung note is enough to trigger it); the notation
patch compiler had the ordered insert.  This module is that one implementation, shared by both.

A tie is two elements with different jobs, and both are needed: ``<tie>`` (a direct child of
``<note>``) tells a player the sound continues into the next note of the same pitch, while
``<notations><tied>`` tells the engraver to draw the line.  Writing one without the other gives a
score that sustains but does not print, or prints but does not sustain.
"""

from __future__ import annotations

from xml.etree import ElementTree

#: ``<notations>`` child order (MusicXML 4.0); a child not listed sorts last.
NOTATIONS_ORDER = {
    "footnote": 0,
    "level": 1,
    "tied": 2,
    "slur": 3,
    "tuplet": 4,
    "glissando": 5,
    "slide": 6,
    "ornaments": 7,
    "technical": 8,
    "articulations": 9,
    "dynamics": 10,
    "fermata": 11,
    "arpeggiate": 12,
    "non-arpeggiate": 13,
    "accidental-mark": 14,
    "other-notation": 15,
}

#: ``<note>`` children that follow ``<notations>``; the insert point when there is none yet.
_AFTER_NOTATIONS = frozenset({"lyric", "play", "listen"})


def ensure_notations(note: ElementTree.Element) -> ElementTree.Element:
    """The note's ``<notations>``, created before ``<lyric>``/``<play>``/``<listen>`` when missing."""
    notations = note.find("notations")
    if notations is not None:
        return notations
    notations = ElementTree.Element("notations")
    insert_at = len(note)
    for index, child in enumerate(list(note)):
        if child.tag in _AFTER_NOTATIONS:
            insert_at = index
            break
    note.insert(insert_at, notations)
    return notations


def insert_notation_child(
    note: ElementTree.Element, child: ElementTree.Element
) -> ElementTree.Element:
    """Insert ``child`` into the note's ``<notations>`` at its MusicXML position."""
    notations = ensure_notations(note)
    order = NOTATIONS_ORDER.get(child.tag, 99)
    insert_at = len(notations)
    for index, existing in enumerate(list(notations)):
        if NOTATIONS_ORDER.get(existing.tag, 99) > order:
            insert_at = index
            break
    notations.insert(insert_at, child)
    return notations


def add_tie(note: ElementTree.Element, kind: str) -> int:
    """Write one end of a tie (``kind`` is ``start`` or ``stop``); returns the elements added.

    Unpitched notes (a ``<rest>``) are skipped: a tie carries no meaning there, and MuseScore
    rejects the element.  A missing ``<tied>`` beside an existing ``<tie>`` is added, so the engraving
    and the playback agree even when the source wrote only one of them.
    """
    if note.find("pitch") is None:
        return 0
    added = 0
    if not any(tie.get("type") == kind for tie in note.findall("tie")):
        duration = note.find("duration")
        position = list(note).index(duration) + 1 if duration is not None else 0
        note.insert(position, ElementTree.Element("tie", {"type": kind}))
        added += 1
    if not any(tied.get("type") == kind for tied in note.findall("notations/tied")):
        insert_notation_child(note, ElementTree.Element("tied", {"type": kind}))
        added += 1
    return added


def remove_tie(note: ElementTree.Element, kind: str) -> int:
    """Remove one end of a tie from both places; returns the elements removed."""
    removed = 0
    for tie in list(note.findall("tie")):
        if tie.get("type") == kind:
            note.remove(tie)
            removed += 1
    notations = note.find("notations")
    if notations is None:
        return removed
    for tied in list(notations.findall("tied")):
        if tied.get("type") == kind:
            notations.remove(tied)
            removed += 1
    if len(notations) == 0:
        note.remove(notations)
    return removed
