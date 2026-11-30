"""Give a staff that is silent for a whole measure a proper measure rest.

An empty staff in the MusicXML makes MuseScore show nothing at all, and a hand-built rest made of
quarter notes looks like a placeholder. A measure rest (`<rest measure="yes"/>`) is what a printed
score uses, and it keeps the staff visible in the system.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class PadEmptyStaves:
    spec = PassSpec(
        name="pad_empty_staves",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("empty-staff-rests",),
        description="insert a measure rest for a staff that has no note in the measure",
        measure="staves missing a whole-measure rest",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        added = 0
        for _part_id, part in doc.iter_parts():
            measures = doc.part_measures(part)
            staves = {
                event.staff
                for measure in measures
                for event in doc.events(measure, doc.effective_divisions(measure, part))
            }
            if not staves:
                continue
            for measure in measures:
                if measure.get("implicit") == "yes":
                    continue  # an anacrusis is intentionally short; do not fill it with a measure rest
                # Read the metre of *this* measure, not of the last measure that happened to spell
                # one out: a pickup bar carries the score's first <time> and an implicit bar is
                # skipped above, so a running local meter would keep the 4/4 default for the whole
                # score of a 3/4 or 6/8 anacrusis and pad every later bar with a wrong rest.
                meter = doc.effective_time_signature(measure, part)
                bar = meter[0] * 4.0 / meter[1]
                divisions = doc.effective_divisions(measure, part)
                events = doc.events(measure, divisions)
                present = {event.staff for event in events}
                missing = sorted(staves - present)
                if not missing:
                    continue
                if not events:
                    # copisteria writes an empty bar as a bare <forward>; replace it cleanly
                    # with a measure rest so the rest starts at beat 0 instead of past the barline.
                    for forward in list(measure.findall("forward")):
                        measure.remove(forward)
                for staff in missing:
                    cursor_ticks = _measure_cursor_ticks(measure)
                    if cursor_ticks > 0:
                        backup = ElementTree.Element("backup")
                        ElementTree.SubElement(backup, "duration").text = str(cursor_ticks)
                        _insert_before_right_barline(measure, backup)
                    rest = ElementTree.Element("note")
                    ElementTree.SubElement(rest, "rest", {"measure": "yes"})
                    ElementTree.SubElement(rest, "duration").text = str(int(round(bar * divisions)))
                    ElementTree.SubElement(rest, "voice").text = "1"
                    # No ``<type>``: MuseScore exports a whole-bar rest as
                    # ``<note><rest measure="yes"/><duration>…</duration>`` and writes no type at
                    # all (measured on 4.6.5, e.g. a 3/4 bar).  ``<type>whole</type>`` claimed four
                    # beats for a three-beat rest and disagreed with ``<duration>``.
                    ElementTree.SubElement(rest, "staff").text = staff
                    _insert_before_right_barline(measure, rest)
                    added += 1
        return PassResult(changed=added)


def _insert_before_right_barline(measure: ElementTree.Element, element: ElementTree.Element) -> None:
    """Append at the end of ``music-data``, but keep a right ``<barline>`` last (XSD order)."""
    position = _right_barline_index(measure)
    measure.insert(position, element)


def _right_barline_index(measure: ElementTree.Element) -> int:
    for index, child in enumerate(measure):
        if child.tag == "barline" and child.get("location", "right") != "left":
            return index
    return len(measure)


def _measure_cursor_ticks(measure: ElementTree.Element) -> int:
    cursor = 0
    for item in measure:
        if item.tag == "backup":
            text = item.findtext("duration")
            if text:
                cursor -= int(text)
        elif item.tag == "forward":
            text = item.findtext("duration")
            if text:
                cursor += int(text)
        elif item.tag == "note" and item.find("chord") is None:
            text = item.findtext("duration")
            if text:
                cursor += int(text)
    return cursor


PAD_EMPTY_STAVES = PadEmptyStaves()
