"""Restore ties in the mscx from tie pairs recorded on the MusicXML side.

MuseScore's importer drops ties on chord members, so the pairs are carried across the conversion
as data (`Context.options["ties"]`) and attached to the matching Note elements here, in MuseScore's
own Spanner/Tie form.
"""

from __future__ import annotations

import uuid
from fractions import Fraction
from xml.etree import ElementTree

from ..core.mscx import MsxcDocument
from ..core.mscx_invariants import iter_measures_with_meter
from ..core.musescore_ticks import voice_timeline
from ..core.note_values import DURATION_TYPE_BEATS
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase

# Kept for callers that imported the old module-level duration map. Tie indexing itself now uses
# the exact tick model above rather than this float table.
DURATIONS = DURATION_TYPE_BEATS


class RestoreMscxTies:
    spec = PassSpec(
        name="restore_mscx_ties",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("mscx-ties",),
        description="attach tie spanners that the MuseScore importer dropped",
        measure="ties missing from the mscx",
    )

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        pairs = (ctx.options or {}).get("ties") or []
        if not pairs:
            return PassResult()
        index = _note_index(doc)
        added = 0
        for pair in pairs:
            start_entry = index.get(
                _key(pair["start_measure"], pair["staff"], pair["pitch"], pair["start_onset"])
            )
            stop_entry = index.get(
                _key(pair["stop_measure"], pair["staff"], pair["pitch"], pair["stop_onset"])
            )
            if start_entry is None or stop_entry is None:
                continue
            start, start_onset = start_entry
            stop, stop_onset = stop_entry
            if _has_tie(start, "next") or _has_tie(stop, "prev"):
                continue
            distance = int(pair["stop_measure"]) - int(pair["start_measure"])
            # MuseScore stores a spanner end as a *relative* location: ``measures`` is the measure
            # delta and ``fractions`` the whole-note offset accumulated inside that measure.  Ties
            # are contiguous, so the fraction is the difference between the two note onsets --
            # omitting it pinned every tie whose start is not on a downbeat to the wrong tick.
            # Verified against MuseScore 4.6.5's own export: a tie from beat 2 of a bar to the next
            # barline is written ``<measures>1</measures><fractions>-1/2</fractions>``.
            fractions = stop_onset - start_onset
            _add_spanner(start, "next", distance, fractions)
            _add_spanner(stop, "prev", -distance, -fractions)
            added += 1
        return PassResult(changed=added)


def _key(measure: int, staff: str, pitch: int, onset: float) -> tuple:
    return (measure, staff, pitch, round(onset, 4))


def _has_tie(note, side: str) -> bool:
    return any(spanner.find(side) is not None for spanner in note.findall("Spanner"))


def _add_spanner(note, side: str, measures: int, fractions: Fraction) -> None:
    spanner = ElementTree.Element("Spanner", {"type": "Tie"})
    if side == "next":
        # MuseScore writes the object id once, on the start spanner; the end spanner is a bare
        # ``<prev>``.  A second, different ``<eid>`` on the end makes the reader see two objects.
        tie = ElementTree.SubElement(spanner, "Tie")
        ElementTree.SubElement(tie, "eid").text = uuid.uuid4().hex[:20]
    location = ElementTree.Element(side)
    _append_location(location, measures, fractions)
    spanner.append(location)
    children = list(note)
    position = 1 if children and children[0].tag == "eid" else 0
    note.insert(position, spanner)


def _append_location(parent, measures: int, fractions: Fraction) -> None:
    """Write MuseScore's ``<location>``: ``<measures>`` first, then ``<fractions>``, zeros omitted."""
    location = ElementTree.SubElement(parent, "location")
    if measures:
        ElementTree.SubElement(location, "measures").text = str(measures)
    if fractions:
        ElementTree.SubElement(location, "fractions").text = (
            f"{fractions.numerator}/{fractions.denominator}"
        )


def _note_index(doc: MsxcDocument) -> dict[tuple, tuple]:
    """``(measure, staff, pitch, onset) -> (note, exact whole-note onset)``."""
    index = {}
    for staff, measure_number, measure, meter in iter_measures_with_meter(doc):
        staff_id = staff.get("id") or "1"
        for voice in measure.findall("voice"):
            for item in voice_timeline(voice, meter).items:
                if item.kind != "chord":
                    continue
                onset = float(item.start * 4)
                for note in item.element.findall("Note"):
                    pitch = int(note.findtext("pitch") or 0)
                    index[_key(measure_number, staff_id, pitch, onset)] = (note, item.start)
    return index


MSXC_TIES = RestoreMscxTies()
