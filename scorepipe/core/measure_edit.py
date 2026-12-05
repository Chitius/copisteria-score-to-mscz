"""Measure-editing helpers shared by the passes that rebuild one measure's music-data."""

from __future__ import annotations

from xml.etree import ElementTree

#: Measure-level children anchored to a beat and/or a staff.  A rebuild re-emits the cursor stream
#: (notes, ``<backup>``, ``<forward>``) and nothing else, so these have to be carried over by hand.
TIME_POSITIONED_TAGS = frozenset({"harmony", "figured-bass"})


def duration_ticks(element: ElementTree.Element) -> int:
    """``<duration>`` in divisions; 0 when it is missing or not an integer.

    The one tolerant reader for the cursor walks that used to parse this text themselves, three of
    them with different tolerances: ``int(text)`` raised on the dirty values OMR leaves behind
    (``480.0``, ``1/2``), while the walks that guarded with ``s.isdigit()`` silently used 0.  A
    read-only verifier must not crash on the input it is auditing.
    """
    text = element.findtext("duration")
    if text is None:
        return 0
    try:
        return int(text)
    except ValueError:
        return 0


def positive_duration_ticks(element: ElementTree.Element) -> int:
    """``duration_ticks`` clamped at zero: the written length of something that sounds."""
    return max(0, duration_ticks(element))


def duration_beats(element: ElementTree.Element, divisions: float) -> float:
    """The ``<duration>`` of ``element`` in quarter beats; 0 when absent or unparsable."""
    return duration_ticks(element) / divisions if divisions else 0.0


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


def attributes_staff(attributes: ElementTree.Element) -> str | None:
    """Staff number targeted by ``<attributes>`` when all of its clefs name one staff."""
    numbers = {
        (clef.get("number") or "1").strip()
        for clef in attributes.findall("clef")
    }
    return next(iter(numbers)) if len(numbers) == 1 else None


def block_staffs(block) -> set[str]:
    """The staff numbers a rebuilt voice block carries (a block without ``<staff>`` is staff 1)."""
    return {child.findtext("staff") or "1" for child in block if child.tag == "note"}


def preserved_extras(
    measure: ElementTree.Element, divisions: float
) -> list[tuple[float, str | None, ElementTree.Element]]:
    """Measure content a voice rebuild must carry over: ``(onset, staff, element)``.

    A rebuild re-emits notes and the cursor elements; everything else in the bar would simply
    disappear.  Three things sit there and are read from their position in the stream:
    ``<harmony>`` and ``<figured-bass>`` (each anchored to a beat, usually to a staff) and a
    ``<barline location="middle">`` (where the music repeats).  A whitelist-based rebuild that
    forgets them does not fail -- it silently ships a bar without its chord symbols, or moves the
    repeat sign to the end of the bar.

    ``corrections`` (``measure-replace`` / ``span-replace``), ``rebuild_voice_layers`` and
    ``merge_staff_voices`` all re-emit a bar, so they all read this one set.
    """
    onsets = onset_of(measure, divisions)
    extras: list[tuple[float, str | None, ElementTree.Element]] = []
    for child in measure:
        if child.tag in TIME_POSITIONED_TAGS:
            staff = (child.findtext("staff") or "").strip() or None
            extras.append((onsets.get(id(child), 0.0), staff, child))
        elif child.tag == "barline" and (child.get("location") or "right") == "middle":
            extras.append((onsets.get(id(child), 0.0), None, child))
    return extras


def insert_at_onset(block, element, onset: float, divisions: float) -> None:
    """Insert ``element`` at ``onset`` in ``block`` without splitting chords, splitting ``<forward>`` when needed."""
    cursor = 0.0
    for index, child in enumerate(block):
        if child.tag == "backup":
            cursor -= duration_beats(child, divisions)
            continue
        if child.tag == "note" and child.find("chord") is not None:
            continue
        if cursor >= onset - 1e-6 and child.tag in ("note", "forward"):
            block.insert(index, element)
            return
        if child.tag == "forward":
            beats = duration_beats(child, divisions)
            if cursor < onset - 1e-6 < cursor + beats - 1e-6:
                text = (child.findtext("duration") or "").strip()
                total_ticks = int(text) if text.isdigit() else 0
                first_ticks = int(round((onset - cursor) * divisions))
                second_ticks = total_ticks - first_ticks
                if first_ticks > 0 and second_ticks > 0:
                    tail = ElementTree.fromstring(ElementTree.tostring(child))
                    duration_el = child.find("duration")
                    tail_duration = tail.find("duration")
                    if duration_el is not None and tail_duration is not None:
                        duration_el.text = str(first_ticks)
                        tail_duration.text = str(second_ticks)
                        block.insert(index + 1, element)
                        block.insert(index + 2, tail)
                        return
            cursor += beats
            continue
        if child.tag == "note":
            cursor += duration_beats(child, divisions)
    block.append(element)


def insert_grace_at_onset(
    block: list,
    element: ElementTree.Element,
    onset: float,
    divisions: float,
) -> None:
    """Insert a grace ``<note>`` before its host note at ``onset`` without splitting a chord."""
    starts: list[float] = []
    cursor = 0.0
    for child in block:
        starts.append(cursor)
        if child.tag == "backup":
            cursor -= duration_beats(child, divisions)
        elif child.tag == "forward":
            cursor += duration_beats(child, divisions)
        elif child.tag == "note" and child.find("chord") is None:
            cursor += duration_beats(child, divisions)
    index = next(
        (
            position
            for position, start in enumerate(starts)
            if start >= onset - 1e-6
            and block[position].tag == "note"
            and block[position].find("grace") is None
            and block[position].find("chord") is None
        ),
        None,
    )
    if index is None:
        index = next(
            (
                position
                for position, start in enumerate(starts)
                if start >= onset - 1e-6
                and not (
                    block[position].tag == "note"
                    and (
                        block[position].find("chord") is not None
                        or block[position].find("grace") is not None
                    )
                )
            ),
            len(block),
        )
    block.insert(index, element)
