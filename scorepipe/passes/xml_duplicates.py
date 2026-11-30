"""Duplicate notes at the same staff/voice/onset/pitch are OMR noise."""

from __future__ import annotations

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from .xml_redundant_voices import remove_cursor_span


class DropDuplicateNotes:
    spec = PassSpec(
        name="drop_duplicate_notes",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("duplicate-notes",),
        description="remove repeated notes with the same staff, voice, onset and pitch",
        measure="duplicate notes at one position",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        changed = 0
        for _part_id, _part, _number, measure in doc.iter_part_measures():
            groups: dict[tuple[str, str, float, str], list] = {}
            for event in doc.events(measure):
                if event.rest:
                    continue
                pitch = event.element.find("pitch")
                if pitch is None:
                    continue
                name = (
                    (pitch.findtext("step") or "")
                    + (pitch.findtext("alter") or "0")
                    + (pitch.findtext("octave") or "")
                )
                key = (event.staff, event.voice, round(event.onset, 4), name)
                groups.setdefault(key, []).append(event)
            losers = []
            for events in groups.values():
                if len(events) < 2:
                    continue
                keeper = max(events, key=lambda event: event.duration)
                losers.extend(event for event in events if event is not keeper)
            changed += _remove_notes(measure, losers)
        return PassResult(changed=changed)


def _remove_notes(measure, losers: list) -> int:
    """Delete the duplicate notes and give the cursor back the time they carried.

    A base note takes its ``<chord/>`` members with it (a member without its base is an
    ``orphan-chord``), and :func:`remove_cursor_span` restores the cursor so the following notes
    and voices keep their onsets instead of sliding one chord earlier.
    """
    doomed = {id(event.element) for event in losers}
    removed = 0
    for event in losers:
        group = _note_group(measure, event.element, doomed)
        if group is None:
            continue
        removed += remove_cursor_span(measure, group)
    return removed


def _note_group(measure, note, doomed: set[int]) -> list | None:
    """The note plus the ``<chord/>`` members hanging on it, or ``None`` when it cannot go.

    A base note may only be removed together with *all* of its members: keeping a member would
    orphan it and silently drop a sounding pitch that nothing else doubles.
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
        if id(child) not in doomed:
            return None
        group.append(child)
    return group


DROP_DUPLICATE_NOTES = DropDuplicateNotes()
