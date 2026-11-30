"""Overflow notes that only repeat the next bar's opening are OMR bleed, not music."""

from __future__ import annotations

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from .xml_redundant_voices import remove_cursor_span


class DropOverflowDuplicates:
    spec = PassSpec(
        name="drop_overflow_duplicates",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("overflow-notes",),
        description="drop a note past the barline when the next bar starts with the same pitch there",
        measure="overflow notes duplicated at the next barline",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, part in doc.iter_parts():
            measures = doc.part_measures(part)
            meter = (4.0, 4.0)
            for index, measure in enumerate(measures):
                declared = doc.time_signature(measure)
                if declared is not None:
                    meter = declared
                bar = meter[0] * 4.0 / meter[1]
                if index + 1 >= len(measures):
                    continue
                next_measure = measures[index + 1]
                following = _index_by_key(doc, next_measure)
                for event in doc.events(measure):
                    if event.rest or event.onset < bar - 1e-6:
                        continue
                    pitch = _pitch(event.element)
                    if pitch is None:
                        continue
                    target_onset = round(event.onset - bar, 4)
                    key = (event.staff, event.voice, target_onset, pitch)
                    if key not in following:
                        continue
                    group = _note_group(measure, event.element)
                    if group is None:
                        continue
                    changed += remove_cursor_span(measure, group)
        return PassResult(changed=changed)


def _note_group(measure, note) -> list | None:
    """The overflow note plus the ``<chord/>`` members that hang on it.

    The members have to go with the base note (kept on their own they would be an
    ``orphan-chord``), and :func:`remove_cursor_span` gives the chord's whole time back to the
    cursor so the voices after it do not slide.
    """
    children = list(measure)
    index = next((position for position, child in enumerate(children) if child is note), None)
    if index is None:
        return None
    if note.find("chord") is not None:
        return [note]
    group = [note]
    for child in children[index + 1:]:
        if child.tag != "note" or child.find("chord") is None:
            break
        group.append(child)
    return group


def _index_by_key(doc: Document, measure) -> set[tuple[str, str, float, str]]:
    keys: set[tuple[str, str, float, str]] = set()
    for event in doc.events(measure):
        if event.rest:
            continue
        pitch = _pitch(event.element)
        if pitch is None:
            continue
        keys.add((event.staff, event.voice, round(event.onset, 4), pitch))
    return keys


def _pitch(note) -> str | None:
    pitch = note.find("pitch")
    if pitch is None:
        return None
    return (
        (pitch.findtext("step") or "")
        + (pitch.findtext("alter") or "0")
        + (pitch.findtext("octave") or "")
    )


DROP_OVERFLOW_DUPLICATES = DropOverflowDuplicates()
