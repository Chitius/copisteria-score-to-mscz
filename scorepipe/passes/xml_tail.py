"""A final bar that repeats a shorter leading prefix of the previous bar is OMR noise."""

from __future__ import annotations

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class DropTrailingDuplicateMeasure:
    spec = PassSpec(
        name="drop_trailing_duplicate_measure",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("measure-list",),
        description="drop a shorter final bar that repeats the previous bar's leading events",
        measure="trailing duplicate final measures",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        if not ctx.options.get("drop_trailing_duplicate", True):
            return PassResult()
        parts = list(doc.iter_parts())
        if not parts:
            return PassResult()
        part_measures = [(part, doc.part_measures(part)) for _part_id, part in parts]
        if any(len(measures) < 2 for _part, measures in part_measures):
            return PassResult()
        if len({len(measures) for _part, measures in part_measures}) > 1:
            return PassResult()

        any_shorter = False
        for part, measures in part_measures:
            last = _profile(doc, measures[-1])
            previous = _profile(doc, measures[-2])
            if not last or not previous:
                return PassResult()
            meter = doc.effective_time_signature(measures[-2], part)
            bar = meter[0] * 4.0 / meter[1]
            if previous["total"] < bar - 1e-6:
                # only a *complete* penultimate bar may own a truncated duplicate tail; otherwise a
                # run of short bars would delete itself one bar per fixpoint round (12/8/4 ticks)
                return PassResult()
            if set(last["pitches"]) != set(previous["pitches"]):
                return PassResult()
            if not _is_truncated_prefix(last, previous):
                return PassResult()
            if last["pitches"] and last["total"] >= previous["total"] - 1e-6:
                return PassResult()
            if last["total"] < previous["total"] - 1e-6:
                any_shorter = True
        if not any_shorter:
            return PassResult()
        for part, measures in part_measures:
            part.remove(measures[-1])
        return PassResult(changed=1)


def _is_truncated_prefix(last: dict, previous: dict) -> bool:
    """The tail must repeat the previous bar's leading events in the same voices and onsets.

    All complete events must keep their written durations; only the final repeated event may be
    shorter. This still accepts a whole-note bar followed by a half-note duplicate, without
    treating an arbitrary rearrangement of the same pitch set as OMR noise.
    """
    events = last["events"]
    source = previous["events"]
    if len(events) > len(source):
        return False
    for index, event in enumerate(events):
        other = source[index]
        if event[0] != other[0] or event[3:] != other[3:]:
            return False
        if abs(event[1] - other[1]) > 1e-6:
            return False
        if index < len(events) - 1 and abs(event[2] - other[2]) > 1e-6:
            return False
    if events and events[-1][2] > source[len(events) - 1][2] + 1e-6:
        return False
    return True


def _profile(doc: Document, measure) -> dict:
    pitches: list[str] = []
    events: list[tuple] = []
    total = 0.0
    for event in doc.events(measure):
        total = max(total, event.end)
        pitch_name = None
        pitch = event.element.find("pitch")
        if pitch is not None:
            pitch_name = (pitch.findtext("step") or "") + (pitch.findtext("octave") or "")
        else:
            unpitched = event.element.find("unpitched")
            if unpitched is not None:
                pitch_name = "U:" + (unpitched.findtext("display-step") or "") + (
                    unpitched.findtext("display-octave") or ""
                )
        if pitch_name is not None:
            pitches.append(pitch_name)
            events.append((pitch_name, event.onset, event.duration, event.staff, event.voice))
    return {"pitches": tuple(pitches), "events": tuple(events), "total": total}


DROP_DUPLICATE_TAIL = DropTrailingDuplicateMeasure()
