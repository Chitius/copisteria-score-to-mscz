"""Mechanical MusicXML passes: ties, time signatures, hidden rests and part-name placeholders."""

from __future__ import annotations

import re
from xml.etree import ElementTree

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase

_GENERIC_PART_NAME_RE = re.compile(r"^(?:part(?:\s*\d+)?|music|staff|p\d+)$", re.IGNORECASE)


class DedupeTies:
    spec = PassSpec(
        name="dedupe_ties",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("tie-elements",),
        description="one <tie>/<tied> per type per note; duplicates draw a second arc",
        measure="duplicate tie elements",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, _part, _number, measure in doc.iter_part_measures():
            for note in measure.iter("note"):
                changed += _dedupe(note.findall("tie"), note)
                notations = note.find("notations")
                if notations is not None:
                    changed += _dedupe(notations.findall("tied"), notations)
        return PassResult(changed=changed)


def _dedupe(elements: list[ElementTree.Element], parent: ElementTree.Element) -> int:
    seen: set[str] = set()
    removed = 0
    for element in list(elements):
        kind = element.get("type") or ""
        if kind in seen:
            parent.remove(element)
            removed += 1
        else:
            seen.add(kind)
    return removed


class DropRedundantTimeSignatures:
    spec = PassSpec(
        name="drop_redundant_time_signatures",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("time-signatures",),
        description="remove a time signature that repeats the one already in force",
        measure="repeated identical time signatures",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part in doc.iter_parts():
            current: tuple[float, float] | None = None
            for measure in doc.part_measures(part):
                signature = doc.time_signature(measure)
                if signature is None:
                    continue
                if signature == current:
                    for attributes in measure.findall("attributes"):
                        time = attributes.find("time")
                        if time is not None:
                            attributes.remove(time)
                            if len(attributes) == 0:
                                measure.remove(attributes)
                            changed += 1
                            break
                    continue
                current = signature
        return PassResult(changed=changed)


class UnhideRests:
    spec = PassSpec(
        name="unhide_rests",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("rest-visibility",),
        description="a hidden rest is drawn grey in MuseScore; make it real notation",
        measure="hidden rests",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, _part, _number, measure in doc.iter_part_measures():
            for note in measure.iter("note"):
                if note.find("rest") is None:
                    continue
                if note.get("print-object") == "no":
                    note.attrib.pop("print-object", None)
                    changed += 1
        return PassResult(changed=changed)


class HideGenericSinglePartName:
    spec = PassSpec(
        name="hide_generic_single_part_name",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("part-name-visibility",),
        description="hide synthetic OMR placeholder part-names such as 'Part 1' on single-part scores",
        measure="visible generic part-name placeholder on single-part score",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        part_list = doc.root.find("part-list")
        if part_list is None:
            return PassResult(changed=0)
        score_parts = part_list.findall("score-part")
        if len(score_parts) != 1:
            return PassResult(changed=0)
        part_name = score_parts[0].find("part-name")
        if part_name is None:
            return PassResult(changed=0)
        text = (part_name.text or "").strip()
        if not text or not _GENERIC_PART_NAME_RE.match(text):
            return PassResult(changed=0)
        if part_name.get("print-object") == "no":
            return PassResult(changed=0)
        part_name.set("print-object", "no")
        return PassResult(changed=1)


class NormalizeUnprintedMeters:
    """An unprinted time signature has to earn its place: it must change the bar, or it goes.

    MuseScore draws an invisible time signature grey in the editor, and at a system break it
    repeats it as a grey courtesy signature at the end of the previous system, where it lands on
    that system's notes.  So a signature the page does not print cannot simply be carried along:
    one that leaves the bar its length only changes how the bar is grouped, which the reader cannot
    see and which the meter already in force expresses, so the element goes and the bar keeps its
    meter.  One that opens a bar of another length has to stay visible -- a reader who cannot see
    the change counts a bar that is not there.
    """

    spec = PassSpec(
        name="normalize_unprinted_meters",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("unprinted-meter-visibility",),
        description=(
            "drop an unprinted meter change that leaves the bar its length; show one that changes it"
        ),
        measure="unprinted time signatures",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        if (ctx.facts or {}).get("meters"):
            # The reviewer stated the printed map; the inject pass owns every meter from here.
            return PassResult(changed=0)
        changed = 0
        for _part_id, part in doc.iter_parts():
            current: float | None = None
            for measure in doc.part_measures(part):
                attributes = measure.find("attributes")
                time = attributes.find("time") if attributes is not None else None
                if time is None:
                    continue
                quarter_beats = _quarter_beats(time)
                if quarter_beats is None:
                    continue
                if time.get("print-object") == "no" and current is not None:
                    if abs(quarter_beats - current) < 1e-6:
                        attributes.remove(time)
                        if len(attributes) == 0:
                            measure.remove(attributes)
                        changed += 1
                        continue
                    time.attrib.pop("print-object", None)
                    changed += 1
                current = quarter_beats
        return PassResult(changed=changed)


NORMALIZE_METERS = NormalizeUnprintedMeters()


def _quarter_beats(time: ElementTree.Element) -> float | None:
    """A time signature's bar length in quarter notes, or ``None`` when it cannot be read.

    Additive signatures (``<beats>3+2</beats>``) count all of their parts, and a signature that
    changes beat type part way through counts each pair on its own.
    """
    beats = time.findall("beats")
    beat_types = time.findall("beat-type")
    if not beats or len(beats) != len(beat_types):
        return None
    total = 0.0
    for count, beat_type in zip(beats, beat_types):
        try:
            parts = (count.text or "").split("+")
            total += sum(float(part) for part in parts) * 4.0 / float(beat_type.text)
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    return total


STRUCTURAL_PASSES = [
    DedupeTies(),
    DropRedundantTimeSignatures(),
    UnhideRests(),
    HideGenericSinglePartName(),
]
