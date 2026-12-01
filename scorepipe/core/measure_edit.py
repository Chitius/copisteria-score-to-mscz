"""Measure-editing helpers shared by the passes that rebuild one measure's music-data."""

from __future__ import annotations

from xml.etree import ElementTree


def duration_beats(element: ElementTree.Element, divisions: float) -> float:
    """The ``<duration>`` of ``element`` in quarter beats; 0 when absent or unparsable."""
    text = element.findtext("duration")
    if not text or not divisions:
        return 0.0
    try:
        return int(text) / divisions
    except ValueError:
        return 0.0


def onset_of(measure, divisions: float) -> dict[int, float]:
    """``{id(child): onset}`` for every direct child of ``measure``.

    The cursor advances on ``<note>``/``<forward>`` and rewinds on ``<backup>``; an element's onset
    is the cursor where it stands, which is what ``<attributes>`` applies from.
    """
    onsets: dict[int, float] = {}
    cursor = 0.0
    for child in measure:
        onsets[id(child)] = cursor
        if child.tag == "backup":
            cursor -= duration_beats(child, divisions)
        elif child.tag == "forward":
            cursor += duration_beats(child, divisions)
        elif child.tag == "note" and child.find("chord") is None:
            cursor += duration_beats(child, divisions)
    return onsets


def insert_at_onset(block, element, onset: float, divisions: float) -> None:
    """Put ``element`` in front of the first note of ``block`` that starts at or after ``onset``."""
    cursor = 0.0
    for index, child in enumerate(block):
        if child.tag == "forward":
            cursor += duration_beats(child, divisions)
            continue
        if child.tag != "note" or child.find("chord") is not None:
            continue
        if cursor >= onset - 1e-6:
            block.insert(index, element)
            return
        cursor += duration_beats(child, divisions)
    block.append(element)
