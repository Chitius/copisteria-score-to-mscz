"""The working document: a MusicXML tree plus the queries passes need."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from xml.etree import ElementTree

from .measure_edit import duration_ticks as _duration_ticks


@dataclass(frozen=True)
class Event:
    element: ElementTree.Element
    staff: str
    voice: str
    onset: float
    duration: float
    rest: bool
    chord: bool

    @property
    def end(self) -> float:
        return self.onset + self.duration


#: ``(child index, onset in ticks, tag, staff, is-chord)`` -- see :func:`measure_slots`.
MeasureSlot = tuple[int, float, str, str, bool]


def measure_slots(measure: ElementTree.Element) -> list[MeasureSlot]:
    """``(index, onset in ticks, tag, staff, is-chord)`` for every child of one measure.

    The cursor walk is *the* reading order of a MusicXML measure: ``backup`` and ``forward``
    move the cursor, a ``<chord/>`` member keeps the onset of the chord it belongs to, and
    ``<attributes>``/``<direction>``/``<barline>`` sit at the cursor without moving it.  Every
    consumer (``Document.events``, notation patches, ``rebase_measures``) shares this one
    implementation, so an element's onset is the same number everywhere -- a second copy of
    the walk is exactly how a direction ends up a duration late.
    """
    slots: list[MeasureSlot] = []
    cursor = 0.0
    previous = None
    for index, child in enumerate(measure):
        if child.tag in ("backup", "forward"):
            slots.append((index, float(cursor), child.tag, "", False))
            value = _duration_ticks(child)
            cursor += -value if child.tag == "backup" else value
            previous = None
            continue
        if child.tag != "note":
            slots.append((index, float(cursor), child.tag, "", False))
            previous = None
            continue
        text = child.findtext("duration")
        if text is None:
            slots.append((index, float(cursor), child.tag, child.findtext("staff") or "1", False))
            previous = None
            continue
        chord = child.find("chord") is not None
        onset = previous if chord and previous is not None else cursor
        slots.append((index, float(onset), "note", child.findtext("staff") or "1", chord))
        if not chord:
            cursor += _duration_ticks(child)
        previous = onset
    return slots



def _positive_float(text: str | None) -> float | None:
    """``"480"`` -> ``480.0``; text that is not a positive number -> ``None``."""
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value > 0 else None


def parse_time_signature(time: ElementTree.Element | None) -> tuple[float, float] | None:
    """``<time>`` -> ``(beats, beat-type)``, or ``None`` when it declares no usable metre.

    MusicXML writes an additive metre as ``<beats>3+2</beats>`` (and some exporters as
    ``3 + 2``).  ``float()`` on that string raised ``ValueError``, and the per-part timeline asks
    for the metre of *every* measure, so a single additive bar took the whole run down instead of
    reporting anything.  Beats per measure is the sum, which is what every caller computes with
    (``beats * 4 / beat-type`` quarters); the score still prints its own additive grouping.

    One parser, used by :meth:`Document.time_signature` and by ``loader`` when it has to rebuild a
    measure's attributes.
    """
    if time is None:
        return None
    beats_text = time.findtext("beats")
    beat_type = _positive_float(time.findtext("beat-type"))
    if beats_text is None or beat_type is None:
        return None
    total = 0.0
    for chunk in beats_text.replace(" ", "").split("+"):
        value = _positive_float(chunk)
        if value is None:
            return None
        total += value
    return (total, beat_type) if total > 0 else None


def _staff_count(part: ElementTree.Element) -> int:
    """How many staves one part spans, from ``<attributes><staves>`` and every ``<staff>``.

    One definition for both spellings of the query: :meth:`Document.staff_count` (the per-call
    form, still used by ``review_excerpt`` and the percussion pass) and the cached value on
    :class:`_PartTimeline` that :meth:`Document.part_staff_offsets` derives from.
    """
    count = 1
    for attributes in part.iter("attributes"):
        text = attributes.findtext("staves")
        if text and text.strip().isdigit():
            count = max(count, int(text.strip()))
    for staff in part.iter("staff"):
        text = (staff.text or "").strip()
        if text.isdigit():
            count = max(count, int(text))
    return count


@dataclass(frozen=True)
class MeasureState:
    """The ``<divisions>`` and meter in force at one measure of one part."""

    part_id: str
    part: ElementTree.Element
    index: int
    measure: ElementTree.Element
    divisions: float
    meter: tuple[float, float]


class _PartTimeline:
    """Divisions, meter and staff count of one part, from one build per part.

    MusicXML only writes ``<attributes><divisions>`` and ``<time>`` where the value *changes*,
    so the value in force at a measure is the last declaration at or before it.  Building the
    whole part once turns "scan from measure 1" (what fifteen passes used to do for every
    measure) into one array lookup.

    ``staff_count`` lives here for the same reason: :meth:`Document.part_staff_offsets` used to
    re-scan every part of the score on every call, and the per-note global-staff queries
    (:meth:`Document.global_staff_id`, ``mscz_export``'s tie/fragment extraction) ask for it once
    per note -- O(notes x parts).  It is computed on first use and cached next to the
    divisions/meter arrays, because only the callers that ask for global staff ids pay for it;
    the structural passes never do.
    """

    __slots__ = ("divisions", "meters", "positions", "part", "_staff_count")

    def __init__(self, document: "Document", part: ElementTree.Element) -> None:
        self.positions: dict[ElementTree.Element, int] = {}
        self.divisions: list[float] = []
        self.meters: list[tuple[float, float]] = []
        self.part = part
        self._staff_count: int | None = None
        divisions = document.divisions(part)
        meter = (4.0, 4.0)
        for position, measure in enumerate(part.findall("measure")):
            declared = _positive_float(measure.findtext("attributes/divisions"))
            if declared is not None:
                divisions = declared
            declared_meter = document.time_signature(measure)
            if declared_meter is not None:
                meter = declared_meter
            self.divisions.append(divisions)
            self.meters.append(meter)
            self.positions[measure] = position

    @property
    def staff_count(self) -> int:
        """How many staves this part spans; scanned once per part, right here."""
        count = self._staff_count
        if count is None:
            count = self._staff_count = _staff_count(self.part)
        return count


class Document:
    """A parsed score. The root element is the single source of truth."""

    def __init__(self, root: ElementTree.Element):
        self.root = root
        self._timelines: dict[ElementTree.Element, _PartTimeline] = {}
        self._owners: dict[ElementTree.Element, ElementTree.Element] | None = None
        self._staff_offsets: dict[str, int] | None = None

    # -- loading / saving -------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "Document":
        return cls(ElementTree.parse(str(path)).getroot())

    def save(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        ElementTree.ElementTree(self.root).write(
            str(destination), encoding="UTF-8", xml_declaration=True
        )

    def invalidate(self) -> None:
        """Drop the cached per-part timelines and the staff-offset table derived from them.

        The tree is the source of truth and ``ElementTree`` cannot observe an edit, so the
        cache is invalidated explicitly.  :func:`scorepipe.core.pipeline.run_phase` calls
        this after every pass (the only writers in a run); anything else that adds, removes
        or re-attributes a measure -- or adds a ``<staff>`` (which changes a part's staff
        count and therefore every later part's offset) -- must call it too.  A *new* measure
        or a *new* part the tables never saw is also self-healing: the lookup rebuilds once
        before falling back to a full scan.
        """
        self._timelines = {}
        self._owners = None
        self._staff_offsets = None

    # -- structure --------------------------------------------------------
    def parts(self) -> list[ElementTree.Element]:
        return self.root.findall("part")

    def iter_parts(self) -> Iterator[tuple[str, ElementTree.Element]]:
        for index, part in enumerate(self.parts(), start=1):
            yield part.get("id") or f"P{index}", part

    def part_by_id(self, part_id: str | None = None) -> ElementTree.Element:
        if part_id is None:
            return self.part
        for current_id, part in self.iter_parts():
            if current_id == part_id:
                return part
        raise ValueError(f"MusicXML has no <part id={part_id!r}>")

    @property
    def part(self) -> ElementTree.Element:
        part = self.root.find("part")
        if part is None:
            raise ValueError("MusicXML has no <part>")
        return part

    def part_measures(self, part: ElementTree.Element) -> list[ElementTree.Element]:
        return part.findall("measure")

    def measures(self, part_id: str | None = None) -> list[ElementTree.Element]:
        return self.part_by_id(part_id).findall("measure")

    def _measure_owners(self) -> dict[ElementTree.Element, ElementTree.Element]:
        owners = self._owners
        if owners is None:
            owners = {
                measure: part for part in self.parts() for measure in part.findall("measure")
            }
            self._owners = owners
        return owners

    def _owning_part(self, measure: ElementTree.Element) -> ElementTree.Element | None:
        part = self._measure_owners().get(measure)
        if part is None:
            # A measure that did not exist when the map was built (a pass appended or padded
            # one): rebuild once, so a caller never has to remember to invalidate for this.
            self.invalidate()
            part = self._measure_owners().get(measure)
        return part

    def _timeline(self, part: ElementTree.Element) -> _PartTimeline:
        timeline = self._timelines.get(part)
        if timeline is None:
            timeline = _PartTimeline(self, part)
            self._timelines[part] = timeline
        return timeline

    def divisions(self, part: ElementTree.Element | None = None) -> float:
        if part is not None:
            text = part.findtext(".//divisions")
            if text:
                return float(text)
        text = self.root.findtext(".//divisions")
        return float(text) if text else 10080.0

    def effective_divisions(
        self,
        measure: ElementTree.Element,
        part: ElementTree.Element | None = None,
    ) -> float:
        """The active ``<divisions>`` at ``measure`` within its owning part."""
        declared = _positive_float(measure.findtext("attributes/divisions"))
        if declared is not None:
            return declared
        owner = part if part is not None else self._owning_part(measure)
        if owner is None:
            return self.divisions()
        timeline = self._timeline(owner)
        position = timeline.positions.get(measure)
        if position is None:
            # Not a measure of ``owner`` (or part of no part at all): the old answer was the
            # value the scan ended on, which is the part's last declaration.
            return timeline.divisions[-1] if timeline.divisions else self.divisions(owner)
        return timeline.divisions[position]

    def staff_count(self, part: ElementTree.Element) -> int:
        """The uncached spelling of the question; see :func:`_staff_count`."""
        return _staff_count(part)

    def part_staff_offsets(self) -> dict[str, int]:
        """0-based global staff offset for each part (matching MuseScore's global Staff ids).

        Read-only: the mapping is the cache, rebuilt in place whenever it no longer covers the
        score's parts.  The per-part staff counts come from the part's timeline, so this is a
        table lookup rather than a scan of every ``<attributes>``/``<staff>`` in the score --
        which is what made :meth:`global_staff_id` O(notes x parts).
        """
        offsets = self._staff_offsets
        if offsets is None or set(offsets) != self._part_ids():
            offsets = self._build_staff_offsets()
        return offsets

    def _part_ids(self) -> set[str]:
        return {part_id for part_id, _part in self.iter_parts()}

    def _build_staff_offsets(self) -> dict[str, int]:
        offsets: dict[str, int] = {}
        running = 0
        for part_id, part in self.iter_parts():
            offsets[part_id] = running
            running += self._timeline(part).staff_count
        self._staff_offsets = offsets
        return offsets

    def global_staff_id(self, part_id: str, local_staff: str) -> str:
        offset = self.part_staff_offsets().get(part_id, 0)
        staff_num = int(local_staff) if str(local_staff).isdigit() else 1
        return str(offset + staff_num)

    def state_hash(self) -> str:
        return hashlib.sha1(ElementTree.tostring(self.root)).hexdigest()

    # -- measure helpers --------------------------------------------------
    def measure_slots(self, measure: ElementTree.Element) -> list[MeasureSlot]:
        """See :func:`measure_slots`; the method spelling the passes call."""
        return measure_slots(measure)

    def events(
        self,
        measure: ElementTree.Element,
        divisions: float | None = None,
    ) -> list[Event]:
        """Walk one measure with cursor semantics (backup/forward/chord aware)."""
        active_divisions = divisions if divisions is not None else self.effective_divisions(measure)
        events: list[Event] = []
        for index, onset, tag, staff, chord in measure_slots(measure):
            if tag != "note":
                continue
            item = measure[index]
            # A note whose ``<duration>`` is absent or unreadable is not an event: ``measure_slots``
            # already advanced the cursor by 0 for it, so the bar reads short and the length verifier
            # reports it.  ``int(text)`` here used to raise on exactly that input instead.
            duration = _duration_ticks(item)
            if duration <= 0:
                continue
            events.append(
                Event(
                    element=item,
                    staff=staff,
                    voice=item.findtext("voice") or "1",
                    onset=onset / active_divisions,
                    duration=duration / active_divisions,
                    rest=item.find("rest") is not None,
                    chord=chord,
                )
            )
        return events

    def time_signature(self, measure: ElementTree.Element) -> tuple[float, float] | None:
        return parse_time_signature(measure.find("attributes/time"))

    def effective_time_signature(
        self,
        measure: ElementTree.Element,
        part: ElementTree.Element | None = None,
    ) -> tuple[float, float]:
        """The active meter at ``measure``; MusicXML only prints the declaration when it changes."""
        owner = part if part is not None else self._owning_part(measure)
        if owner is None:
            # Not in any part: the old scan used the score's first part.
            owner = self.root.find("part")
            if owner is None:
                return (4.0, 4.0)
        timeline = self._timeline(owner)
        position = timeline.positions.get(measure)
        if position is None:
            return timeline.meters[-1] if timeline.meters else (4.0, 4.0)
        return timeline.meters[position]

    def iter_measure_states(self) -> Iterator[MeasureState]:
        """Every measure with the divisions and meter in force at it, in document order.

        One walk per part instead of one walk per measure: this is the pass-facing spelling of
        the cached timelines, and the shape a pass wants when it needs both values anyway.
        """
        for part_id, part in self.iter_parts():
            timeline = self._timeline(part)
            for position, measure in enumerate(part.findall("measure")):
                yield MeasureState(
                    part_id=part_id,
                    part=part,
                    index=position + 1,
                    measure=measure,
                    divisions=timeline.divisions[position],
                    meter=timeline.meters[position],
                )

    def iter_measures(
        self, part_id: str | None = None
    ) -> Iterator[tuple[int, ElementTree.Element]]:
        for index, measure in enumerate(self.measures(part_id), start=1):
            yield index, measure

    def iter_part_measures(
        self,
    ) -> Iterator[tuple[str, ElementTree.Element, int, ElementTree.Element]]:
        for part_id, part in self.iter_parts():
            for index, measure in enumerate(part.findall("measure"), start=1):
                yield part_id, part, index, measure
