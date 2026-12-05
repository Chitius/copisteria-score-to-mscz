"""Anacrusis: place the opening short bar at the end of its printed bar.

copisteria writes a pickup as beat 1 of a full bar and pads the remainder with rests.  The old
skill moved the sounding events to the end of the bar (``paddingLeft``), which is also how the
printed source often shows a short upbeat at the end of the first bar.  Do the same in MusicXML and
leave the measure non-implicit, so no courtesy time signature is introduced.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.directions import direction_onsets, set_direction_offset
from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class MarkPickup:
    spec = PassSpec(
        name="mark_pickup",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("pickup-marking",),
        description="move a short opening pickup to the end of its printed bar",
        measure="opening bars whose sounding music stops before the barline",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        first_measures: list[tuple[ElementTree.Element, ElementTree.Element]] = []
        for _part_id, part in doc.iter_parts():
            measures = doc.part_measures(part)
            if not measures:
                return PassResult()
            first_measures.append((part, measures[0]))
        if not first_measures:
            return PassResult()
        if all(first.get("implicit") == "yes" for _part, first in first_measures):
            return PassResult()

        # A part that does not spell out the opening <time> cannot veto the parts that do, so pick
        # the widest metre among the parts that declared one; the value itself always comes from
        # ``effective_time_signature`` (a pickup bar carries the score's first <time>).
        declared = [
            doc.effective_time_signature(first, part)
            for part, first in first_measures
            if doc.time_signature(first) is not None
        ]
        meters = declared or [
            doc.effective_time_signature(first, part) for part, first in first_measures
        ]
        meter = max(meters, key=lambda signature: signature[0] * 4.0 / signature[1])
        bar = meter[0] * 4.0 / meter[1]
        part_events = [
            (part, first, doc.events(first, doc.effective_divisions(first, part)))
            for part, first in first_measures
        ]
        all_events = [event for _part, _first, events in part_events for event in events]
        if not all_events:
            return PassResult()
        all_sounding = [event for event in all_events if not event.rest]
        if not all_sounding:
            return PassResult()
        if min(event.onset for event in all_sounding) > 1e-6:
            return PassResult()  # starts with a rest: not a pickup
        end = max(event.end for event in all_sounding)
        if end >= bar - 1e-6:
            return PassResult()
        total_end = max(event.end for event in all_events)
        if total_end < bar - 1e-6:
            # A genuinely short pickup bar: keep it implicit across every part.
            changed = 0
            for _part, first, _events in part_events:
                if first.get("implicit") != "yes":
                    first.set("implicit", "yes")
                    changed += 1
            return PassResult(changed=changed)
        if any(first.get("implicit") == "yes" for _part, first in first_measures):
            return PassResult()
        shift = bar - end
        if shift <= 1e-6:
            return PassResult()
        changed = 0
        for part, first, events in part_events:
            if any(not event.rest for event in events):
                _move_to_bar_end(first, shift, doc.effective_divisions(first, part))
                changed += 1
        return PassResult(changed=changed)


def _move_to_bar_end(measure, shift: float, divisions: float) -> None:
    measure[:] = _blocks(measure, shift, divisions)


def _is_sounding_note(child: ElementTree.Element) -> bool:
    return child.tag == "note" and child.find("rest") is None


def _is_rest_note(child: ElementTree.Element) -> bool:
    return child.tag == "note" and child.find("rest") is not None


def _is_grace_note(child: ElementTree.Element) -> bool:
    return child.tag == "note" and child.find("grace") is not None


def _blocks(measure, shift: float, divisions: float) -> list:
    """Rebuild each voice block with a leading forward of ``shift`` and no padding rests.

    Only the rests (and forwards) that pad the bar *after* the last sounding note are removed: an
    interior rest is part of the printed rhythm, and removing it would pull the notes behind it to
    the left. Nothing else is dropped. ``<attributes>``, ``<print>``, ``<sound>`` and a left
    ``<barline>`` lead; ``<direction>`` keeps its musical position through an ``<offset>``; a right
    ``<barline>`` must stay the last element of ``music-data`` (XSD), so it trails the rebuilt
    voices. A voice that only holds padding rests is dropped, but a voice holding grace notes
    survives: grace notes take no time and must not disappear with their block.
    """
    shift_ticks = int(round(shift * divisions))
    onsets = direction_onsets(measure)
    header: list = []
    trailer: list = []
    hoisted: set[int] = set()
    for child in list(measure):
        if child.tag == "barline":
            location = child.get("location") or "right"
            if location == "right":
                trailer.append(child)
            elif location == "left":
                header.append(child)
            else:
                # A ``location="middle"`` barline marks where the music repeats inside the bar: it
                # belongs to the music, so let it shift with its voice instead of hoisting it into
                # the header (which would move the repeat sign to the start of the bar).
                continue
            hoisted.add(id(child))
        elif child.tag in ("attributes", "print", "sound", "direction"):
            if child.tag == "direction":
                set_direction_offset(child, onsets.get(id(child), 0) + shift_ticks)
            header.append(child)
            hoisted.add(id(child))

    segments: list[list] = []
    segment: list = []
    for child in list(measure):
        if child.tag == "backup":
            segments.append(segment)
            segment = []
        elif id(child) not in hoisted:
            # notes, forwards and anything else (harmony, figured-bass, ...) stay with their voice
            segment.append(child)
    segments.append(segment)

    result: list = list(header)
    rescued: list = []
    previous: list | None = None
    for segment in segments:
        segment = _trim_padding(segment)
        has_music = any(_is_sounding_note(child) for child in segment)
        if not has_music and not any(_is_grace_note(child) for child in segment):
            # A silent voice of the pickup: nothing to place at the bar end, but its notation
            # elements are not ours to delete.
            rescued.extend(
                child for child in segment if child.tag not in ("note", "forward")
            )
            continue
        if has_music and shift_ticks > 0:
            position = next(index for index, child in enumerate(segment) if child.tag == "note")
            forward = ElementTree.Element("forward")
            ElementTree.SubElement(forward, "duration").text = str(shift_ticks)
            segment.insert(position, forward)
        if previous is not None:
            ticks = int(round(_segment_end(previous, divisions) * divisions))
            if ticks > 0:
                backup = ElementTree.Element("backup")
                ElementTree.SubElement(backup, "duration").text = str(ticks)
                result.append(backup)
        result.extend(segment)
        previous = segment
    # Rescued notation (a chord symbol of a silent voice) takes no time: keep it in front of the
    # music, where it still attaches to the first sounding note instead of trailing the barline.
    if rescued:
        result[len(header):len(header)] = rescued
    result.extend(trailer)
    return result


def _trim_padding(segment: list) -> list:
    """Drop what pads the bar after the last sounding note: trailing rests and forwards.

    A notation element that takes no time (a ``<harmony>`` at the end of the voice) does not stop
    the scan: it is kept where it is, and the padding rest behind it still goes.
    """
    kept: list = []
    reached_music = False
    for child in reversed(segment):
        if child.tag in ("note", "forward"):
            if not reached_music and (_is_rest_note(child) or child.tag == "forward"):
                continue
            reached_music = True
        kept.append(child)
    kept.reverse()
    return kept


def _segment_end(segment: list, divisions: float) -> float:
    total = 0
    for child in segment:
        if child.tag in ("note", "forward"):
            text = child.findtext("duration")
            if text and (child.tag != "note" or child.find("chord") is None):
                total += int(text)
    return total / divisions


MARK_PICKUP = MarkPickup()
