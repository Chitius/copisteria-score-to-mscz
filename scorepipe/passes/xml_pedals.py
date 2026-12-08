"""Collapse overlapping or unpaired same-staff pedal directions."""

from __future__ import annotations

from ..core.directions import direction_onsets
from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


def normalize_pedal_entries(entries: list[dict]) -> list[dict]:
    """Filter an onset-ordered list of pedal entries so each staff holds at most one active pedal."""
    depth_by_staff: dict[str, int] = {}
    kept: list[dict] = []
    for entry in entries:
        staff = str(entry.get("staff") or "1")
        kind = str(entry.get("type") or "")
        depth = depth_by_staff.get(staff, 0)
        if kind == "start":
            if depth == 0:
                kept.append(entry)
            depth_by_staff[staff] = depth + 1
        elif kind == "stop":
            if depth <= 0:
                continue
            depth -= 1
            depth_by_staff[staff] = depth
            if depth == 0:
                kept.append(entry)
        else:
            kept.append(entry)
    return kept


class DedupePedalDirections:
    spec = PassSpec(
        name="dedupe_pedal_directions",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("pedal-conflicts",),
        description="collapse overlapping pedal starts and unpaired pedal stops on the same staff",
        measure="overlapping or unpaired pedal directions on the same staff",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        removed = 0
        for _part_id, part in doc.iter_parts():
            depth_by_staff: dict[str, int] = {}
            for measure in doc.part_measures(part):
                onsets = direction_onsets(measure)
                items = []
                for order, direction in enumerate(measure.findall("direction")):
                    pedal = direction.find("direction-type/pedal")
                    if pedal is None:
                        continue
                    kind = (pedal.get("type") or "").strip()
                    if kind not in ("start", "stop"):
                        continue
                    staff = direction.findtext("staff") or "1"
                    onset = onsets.get(id(direction), 0)
                    items.append((onset, 0 if kind == "stop" else 1, order, direction, staff, kind))
                items.sort(key=lambda row: (row[0], row[1], row[2]))
                for _onset, _pri, _order, direction, staff, kind in items:
                    depth = depth_by_staff.get(staff, 0)
                    if kind == "start":
                        if depth > 0:
                            measure.remove(direction)
                            removed += 1
                        depth_by_staff[staff] = depth + 1
                    else:
                        if depth <= 0:
                            measure.remove(direction)
                            removed += 1
                        else:
                            depth -= 1
                            depth_by_staff[staff] = depth
                            if depth > 0:
                                measure.remove(direction)
                                removed += 1
        return PassResult(changed=removed)


DEDUPE_PEDAL_DIRECTIONS = DedupePedalDirections()
