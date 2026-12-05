"""Reconcile ties and slurs when OMR confuses the two.

Rules:

1. if a slur and a tie have the same start/end notes, the tie wins and the slur is removed;
2. a tie that has another pitch between its endpoints in the same voice cannot be a tie
   (a tie is contiguous on one pitch), so it becomes a slur;
3. a slur whose endpoints are the same pitch and contiguous, with no note between them in the
   same voice, is a tie -- "contiguous" is checked in (measure, onset) space, so a slur over a
   barline only becomes a tie when the two bars are adjacent, the start note is held to the
   barline and the stop note is the first note of the next bar;
4. a tie between two grace notes is dropped: MuseScore cannot engrave it and materialises the
   second grace as a real note, which lengthens the bar.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from ..core.pairing import Endpoint, pair_endpoints
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from ..core.pitch import pitch_parts
from ..core.positions import between
from .xml_slur_chains import _free_slur_number as _part_free_slur_number


class ReconcileTieSlurs:
    spec = PassSpec(
        name="reconcile_tie_slurs",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("tie-slur-reconciliation",),
        description="remove a slur duplicated by a tie; drop ties between grace notes; turn "
        "non-contiguous ties into slurs and contiguous same-pitch slurs into ties",
        measure="slurs duplicated by ties, ties between grace notes, ties that span other "
        "pitches, tie-shaped slurs",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        # A page run owns its slurs: ``restore_page_slurs`` rebuilds the whole set from the page
        # MusicXML, so a slur invented here is deleted again on the next round -- and by then the
        # tie it replaced is gone too, which silently leaves *neither* articulation in the delivery.
        # ``sanitize_slurs`` skips page runs for the same reason.  The removals below stay: page
        # restoration drops a slur that a tie already covers on its own.
        page_run = getattr(ctx, "pages", None) is not None
        for part_id, part in doc.iter_parts():
            changed += _drop_ties_between_graces(doc, part)
            changed += _drop_slurs_under_ties(doc, part)
            if not page_run:
                changed += _ties_with_other_pitches_to_slurs(doc, part_id, part, ctx)
                changed += _tie_shaped_slurs_to_ties(doc, part)
            changed += _drop_orphan_slurs(doc, part)
        return PassResult(changed=changed)


def _drop_ties_between_graces(doc: Document, part: ElementTree.Element) -> int:
    """Remove a tie whose two ends are grace notes.

    MuseScore cannot engrave a tied grace pair: on import it turns the second grace into a real
    note, which silently lengthens the bar (one scan, m111/m112).  A tie between graces carries no
    rhythmic meaning, so it is removed at the source instead.

    ``Document.events`` skips notes without ``<duration>``, so graces are scanned directly.
    """
    removed = 0
    for measure in doc.part_measures(part):
        open_ties: dict[tuple, ElementTree.Element] = {}
        for note in measure.iter("note"):
            key = (
                note.findtext("staff") or "1",
                note.findtext("voice") or "1",
                _pitch(note),
            )
            for tie in note.findall("tie"):
                kind = tie.get("type")
                if kind == "start":
                    open_ties[key] = note
                elif kind == "stop" and key in open_ties:
                    start = open_ties.pop(key)
                    if start.find("grace") is not None and note.find("grace") is not None:
                        _remove_tie(start, "start")
                        _remove_tie(note, "stop")
                        removed += 2
    return removed


def _drop_orphan_slurs(doc: Document, part: ElementTree.Element) -> int:
    _events, _ties, slurs = _collect(doc, part)
    removed = 0
    for endpoint in pair_endpoints(slurs).orphans:
        note = endpoint.payload[1].element
        _remove_slur(note, endpoint.payload[2])
        removed += 1
    return removed


def _lies_between(
    number: int,
    onset: float,
    start_measure: int,
    start_onset: float,
    stop_measure: int,
    stop_onset: float,
) -> bool:
    """True when (number, onset) is strictly inside the endpoint span.

    Delegates to the shared absolute-position contract; comparing measure-local onsets alone makes
    a note in the next measure look like it lies between two notes of the current measure (one scan
    m59: it turned a contiguous D4 tie into a slur because m60 had an onset between 0 and 2).
    """
    return between(number, onset, start_measure, start_onset, stop_measure, stop_onset)


def _pitch(note) -> tuple[str, str, str] | None:
    """``(step, alter, octave)`` of a pitched note, ``None`` for a rest/percussion note."""
    return pitch_parts(note)


def _collect(doc: Document, part: ElementTree.Element):
    ties: list[Endpoint] = []
    slurs: list[Endpoint] = []
    events = []
    for number, measure in enumerate(doc.part_measures(part), start=1):
        for event in doc.events(measure):
            if event.rest:
                continue
            events.append((number, event))
            pitch = _pitch(event.element)
            for tie in event.element.findall("tie"):
                kind = tie.get("type")
                if kind in ("start", "stop") and pitch is not None:
                    ties.append(
                        Endpoint(
                            key=(event.staff, event.voice, pitch),
                            position=(number, round(event.onset, 4)),
                            kind=kind,
                            payload=(number, event, tie),
                        )
                    )
            notations = event.element.find("notations")
            if notations is None:
                continue
            for slur in notations.findall("slur"):
                kind = slur.get("type")
                if kind not in ("start", "stop"):
                    continue
                number_text = slur.get("number") or "1"
                slurs.append(
                    Endpoint(
                        key=(event.staff, number_text),
                        position=(number, round(event.onset, 4)),
                        kind=kind,
                        payload=(number, event, slur),
                    )
                )
    ties.sort(key=lambda endpoint: (endpoint.position, 0 if endpoint.kind == "stop" else 1))
    slurs.sort(key=lambda endpoint: (endpoint.position, 0 if endpoint.kind == "stop" else 1))
    return events, ties, slurs


def _drop_slurs_under_ties(doc: Document, part: ElementTree.Element) -> int:
    _events, ties, slurs = _collect(doc, part)
    tie_pairs = pair_endpoints(ties).pairs
    slur_pairs = pair_endpoints(slurs).pairs
    removed = 0
    for slur_start, slur_stop in slur_pairs:
        start_note = slur_start.payload[1].element
        stop_note = slur_stop.payload[1].element
        if not _tie_covers_slur(
            slur_start, slur_stop, tie_pairs
        ):
            continue
        _remove_slur(start_note, slur_start.payload[2])
        _remove_slur(stop_note, slur_stop.payload[2])
        removed += 1
    return removed


def _tie_covers_slur(slur_start, slur_stop, tie_pairs) -> bool:
    """A slur is the tie's duplicate when one endpoint is the tie note and the other endpoint
    lands at the tie's other end (the chord may put the other endpoint on a different pitch)."""
    slur_start_event = slur_start.payload[1]
    slur_stop_event = slur_stop.payload[1]
    slur_start_note = slur_start_event.element
    slur_stop_note = slur_stop_event.element
    start_position = (slur_start.payload[0], round(slur_start_event.onset, 4))
    stop_position = (slur_stop.payload[0], round(slur_stop_event.onset, 4))
    for tie_start, tie_stop in tie_pairs:
        tie_start_event = tie_start.payload[1]
        tie_stop_event = tie_stop.payload[1]
        tie_start_position = (tie_start.payload[0], round(tie_start_event.onset, 4))
        tie_stop_position = (tie_stop.payload[0], round(tie_stop_event.onset, 4))
        if (
            slur_start_note is tie_start_event.element
            and slur_stop_event.staff == tie_stop_event.staff
            and stop_position == tie_stop_position
        ):
            return True
        if (
            slur_stop_note is tie_stop_event.element
            and slur_start_event.staff == tie_start_event.staff
            and start_position == tie_start_position
        ):
            return True
    return False


def _ties_with_other_pitches_to_slurs(
    doc: Document, part_id: str, part: ElementTree.Element, ctx: Context
) -> int:
    events, ties, _slurs = _collect(doc, part)
    marker = ctx.options.setdefault("tie_to_slur", set())
    marker_ends = ctx.options.setdefault("tie_to_slur_ends", set())
    changed = 0
    for start, stop in pair_endpoints(ties).pairs:
        start_event = start.payload[1]
        stop_event = stop.payload[1]
        pitch = _pitch(start_event.element)
        if pitch is None or pitch != _pitch(stop_event.element):
            continue
        if start_event.voice != stop_event.voice:
            continue
        between = [
            event
            for number, event in events
            if event.staff == start_event.staff
            and event.voice == start_event.voice
            and _lies_between(
                number,
                event.onset,
                start.payload[0],
                start_event.onset,
                stop.payload[0],
                stop_event.onset,
            )
            and _pitch(event.element) != pitch
        ]
        if not between:
            continue
        number = _free_slur_number(doc, part, start_event.staff)
        if number is None:
            continue
        _remove_tie(start_event.element, "start")
        _remove_tie(stop_event.element, "stop")
        _add_slur(start_event.element, "start", number)
        _add_slur(stop_event.element, "stop", number)
        start_key = _marker_key(part_id, start, start_event, pitch)
        stop_key = _marker_key(part_id, stop, stop_event, pitch)
        marker.add(start_key)
        marker.add(stop_key)
        marker_ends.add((start_key, "start"))
        marker_ends.add((stop_key, "stop"))
        changed += 1
    return changed


def _marker_key(part_id: str, endpoint, event, pitch) -> tuple:
    number = endpoint.payload[0]
    return (part_id, number, event.staff, round(event.onset, 4), "".join(pitch))


def _tie_shaped_slurs_to_ties(doc: Document, part: ElementTree.Element) -> int:
    events, _ties, slurs = _collect(doc, part)
    measures = doc.part_measures(part)
    changed = 0
    for start, stop in pair_endpoints(slurs).pairs:
        start_event = start.payload[1]
        stop_event = stop.payload[1]
        pitch = _pitch(start_event.element)
        if pitch is None or pitch != _pitch(stop_event.element):
            continue
        if start_event.voice != stop_event.voice:
            continue
        if not _is_tie_shaped(doc, part, measures, start, stop, events):
            continue
        _remove_slur(start_event.element, start.payload[2])
        _remove_slur(stop_event.element, stop.payload[2])
        _add_tie(start_event.element, "start")
        _add_tie(stop_event.element, "stop")
        changed += 1
    return changed


def _is_tie_shaped(
    doc: Document,
    part: ElementTree.Element,
    measures: list[ElementTree.Element],
    start,
    stop,
    events: list,
) -> bool:
    """True when a slur is drawn exactly like a tie: the same note held with nothing in between.

    Same-measure endpoints must meet at the very same position (``start.end == stop.onset``).  A
    slur over a barline is a tie only when the two measures are *adjacent* in the same part, the
    start note fills its bar and the stop note is the first thing that voice plays in the next bar.
    Comparing the numbers alone (as this check used to) treats a phrase that resumes at the same
    beat of a later bar as a continuation, and never converts a note that is really held over the
    barline.
    """
    start_number = start.payload[0]
    stop_number = stop.payload[0]
    start_event = start.payload[1]
    stop_event = stop.payload[1]
    if start_number == stop_number:
        if abs(start_event.end - stop_event.onset) > 1e-6:
            return False
    elif stop_number == start_number + 1:
        if abs(stop_event.onset) > 1e-6:
            return False
        if not _ends_at_barline(doc, part, measures[start_number - 1], start_number, start_event, events):
            return False
        if not _starts_measure(events, stop_number, stop_event):
            return False
    else:
        return False
    return not any(
        event.staff == start_event.staff
        and event.voice == start_event.voice
        and _lies_between(
            number,
            event.onset,
            start_number,
            start_event.onset,
            stop_number,
            stop_event.onset,
        )
        for number, event in events
    )


def _ends_at_barline(
    doc: Document,
    part: ElementTree.Element,
    measure: ElementTree.Element,
    number: int,
    event,
    events: list,
) -> bool:
    """True when the start note is held to the barline (or to the end of an anacrusis)."""
    beats, beat_type = doc.effective_time_signature(measure, part)
    bar = beats * 4.0 / beat_type
    if abs(event.end - bar) <= 1e-6:
        return True
    if measure.get("implicit") != "yes":
        return False
    ends = [
        candidate.end
        for candidate_number, candidate in events
        if candidate_number == number
        and candidate.staff == event.staff
        and candidate.voice == event.voice
    ]
    return bool(ends) and event.end >= max(ends) - 1e-6


def _starts_measure(events: list, number: int, event) -> bool:
    """True when ``event`` is the first sounding note of its voice in measure ``number``."""
    stream = [
        candidate
        for candidate_number, candidate in events
        if candidate_number == number
        and candidate.staff == event.staff
        and candidate.voice == event.voice
    ]
    return bool(stream) and all(candidate.onset >= event.onset - 1e-6 for candidate in stream)


def _remove_slur(note, slur) -> None:
    for notations in list(note.findall("notations")):
        if slur in list(notations):
            notations.remove(slur)
            if len(notations) == 0:
                note.remove(notations)
            return


def _add_slur(note, kind: str, number: str) -> None:
    notations = note.find("notations")
    if notations is None:
        notations = ElementTree.SubElement(note, "notations")
    if any(
        slur.get("type") == kind and (slur.get("number") or "1") == number
        for slur in notations.findall("slur")
    ):
        return
    ElementTree.SubElement(notations, "slur", {"type": kind, "number": number})


def _remove_tie(note, kind: str) -> None:
    for tie in list(note.findall("tie")):
        if tie.get("type") == kind:
            note.remove(tie)
    notations = note.find("notations")
    if notations is None:
        return
    for tied in list(notations.findall("tied")):
        if tied.get("type") == kind:
            notations.remove(tied)
    if len(notations) == 0:
        note.remove(notations)


def _add_tie(note, kind: str) -> None:
    if not any(tie.get("type") == kind for tie in note.findall("tie")):
        duration = note.find("duration")
        position = list(note).index(duration) + 1 if duration is not None else 0
        note.insert(position, ElementTree.Element("tie", {"type": kind}))
    notations = note.find("notations")
    if notations is None:
        notations = ElementTree.SubElement(note, "notations")
    if not any(tied.get("type") == kind for tied in notations.findall("tied")):
        ElementTree.SubElement(notations, "tied", {"type": kind})


def _free_slur_number(doc: Document, part: ElementTree.Element, staff: str) -> str | None:
    """The smallest slur number free in the whole ``part`` (``staff`` is kept for the caller).

    MuseScore resolves slur numbers per part, not per staff; filtering by staff let a new
    tie-shaped slur take a number the other staff of the same part already used.
    """
    return _part_free_slur_number(doc, part)


RECONCILE_TIE_SLURS = ReconcileTieSlurs()
