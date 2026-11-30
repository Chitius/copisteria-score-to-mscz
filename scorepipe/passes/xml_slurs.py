"""Slur endpoint sanitation: unmatched endpoints and accidental long spans."""

from __future__ import annotations

from ..core.document import Document
from ..core.pairing import Endpoint, pair_endpoints
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class SanitizeSlurs:
    spec = PassSpec(
        name="sanitize_slurs",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("slur-endpoints",),
        description="drop unmatched slur endpoints and pairs that span more than N bars",
        measure="unmatched or overlong slur endpoints",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        if getattr(ctx, "pages", None) is not None:
            # The page slurs are authoritative on a page run: re-pairing them here with the generic
            # staff/number pairing can orphan a valid page slur, which restore_page_slurs then
            # re-adds forever (one scan, m54).
            return PassResult()
        max_bars = int(ctx.options.get("max_slur_bars", 6))
        orphans = 0
        for _part_id, part in doc.iter_parts():
            endpoints: list[Endpoint] = []
            for number, measure in enumerate(doc.part_measures(part), start=1):
                for event in doc.events(measure):
                    for slur in event.element.findall("notations/slur"):
                        kind = slur.get("type")
                        if kind not in ("start", "stop"):
                            continue
                        endpoints.append(
                            Endpoint(
                                key=(event.staff, slur.get("number") or "1"),
                                position=(number, round(event.onset, 4)),
                                kind=kind,
                                payload=(event.element, slur),
                            )
                        )
            pairing = pair_endpoints(endpoints, max_span=max_bars)
            for endpoint in pairing.orphans:
                note, slur = endpoint.payload
                if _remove(note, slur):
                    orphans += 1
        return PassResult(changed=orphans)


def _remove(note, slur) -> bool:
    for notations in list(note.findall("notations")):
        if slur in list(notations):
            notations.remove(slur)
            if len(notations) == 0:
                note.remove(notations)
            return True
    return False


SLUR_PASS = SanitizeSlurs()
