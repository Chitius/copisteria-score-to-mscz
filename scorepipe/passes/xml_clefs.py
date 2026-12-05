"""Clefs and key signatures that merely restate the one already in force."""

from __future__ import annotations

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


class DropRedundantClefs:
    spec = PassSpec(
        name="drop_redundant_clefs",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("clefs",),
        description="remove a clef that repeats the clef already in force on that staff",
        measure="repeated identical clefs",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        synthesized = _drop_synthesized_start_clefs(doc)
        repeated = _drop_repeated(
            doc,
            tag="clef",
            identity=lambda element: (
                element.findtext("sign"),
                element.findtext("line"),
                element.findtext("clef-octave-change"),
            ),
        )
        return PassResult(changed=synthesized + repeated.changed)


class DropRedundantKeySignatures:
    spec = PassSpec(
        name="drop_redundant_key_signatures",
        phase=Phase.STRUCTURAL,
        kind=Kind.MECHANICAL,
        owns=("key-signatures",),
        description="remove a key signature that repeats the one already in force",
        measure="repeated identical key signatures",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        return _drop_repeated(
            doc,
            tag="key",
            identity=lambda element: (element.findtext("fifths"), element.findtext("mode")),
        )


def _clef_signature(element):
    return (
        element.findtext("sign"),
        element.findtext("line"),
        element.findtext("clef-octave-change"),
    )


def _clef_events(measure, divisions: float) -> list[tuple[float, object, object]]:
    """Every clef in ``measure`` with the cursor position where it takes effect.

    OMR output writes a clef change twice when it occurs inside a measure: once at the
    measure start (the writer's "current clef") and once at the detected beat.  The
    start copy is the **new** clef, not the inherited one, so it silently transposes every
    note before the real change.  The two copies are otherwise identical; only their
    onsets tell them apart, which is why this pass has to read the cursor rather than
    only the clef value.
    """
    cursor = 0
    events: list[tuple[float, object, object]] = []
    for child in measure:
        if child.tag in ("backup", "forward"):
            try:
                value = int(child.findtext("duration") or 0)
            except (TypeError, ValueError):
                value = 0
            cursor += -value if child.tag == "backup" else value
        elif child.tag == "note":
            if child.find("chord") is not None:
                continue
            try:
                cursor += int(child.findtext("duration") or 0)
            except (TypeError, ValueError):
                pass
        elif child.tag == "attributes":
            for clef in child.findall("clef"):
                events.append((cursor / divisions if divisions else 0.0, child, clef))
    return events


def _drop_synthesized_start_clefs(doc: Document) -> int:
    """Drop a measure-start clef that the OMR writer duplicated from a later change.

    A real clef is either inherited (no element at the barline) or printed exactly where
    it changes.  The writer's barline copy is recognisable when the same clef also appears
    later in the same measure and the clef in force before the measure is different: the
    later copy is the real change, the barline copy would make the whole measure use the
    new clef too early.  ``DropRedundantClefs`` runs afterwards and would otherwise delete
    the real later copy as a repeat of the synthesized one.
    """
    changed = 0
    for _part_id, part in doc.iter_parts():
        active: dict[str, tuple] = {}
        for measure in doc.part_measures(part):
            divisions = doc.effective_divisions(measure, part)
            events = _clef_events(measure, divisions)
            before = dict(active)
            for onset, attributes, clef in events:
                staff = clef.get("number") or attributes.findtext("staff") or "1"
                signature = _clef_signature(clef)
                later = any(
                    other_onset > onset + 1e-9
                    and (other_clef.get("number") or other_attrs.findtext("staff") or "1") == staff
                    and _clef_signature(other_clef) == signature
                    for other_onset, other_attrs, other_clef in events
                )
                if (
                    onset <= 1e-9
                    and later
                    and before.get(staff) is not None
                    and before[staff] != signature
                ):
                    attributes.remove(clef)
                    if len(attributes) == 0:
                        measure.remove(attributes)
                    changed += 1
                    continue
                active[staff] = signature
    return changed


def _drop_repeated(doc: Document, tag: str, identity) -> PassResult:
    changed = 0
    for _part_id, part in doc.iter_parts():
        current: dict[str, tuple] = {}
        for measure in doc.part_measures(part):
            for attributes in list(measure.findall("attributes")):
                for element in list(attributes.findall(tag)):
                    # MusicXML puts the staff on the clef (<clef number="2">), not on <attributes>
                    staff = element.get("number") or attributes.findtext("staff") or "1"
                    signature = identity(element)
                    if signature == current.get(staff):
                        attributes.remove(element)
                        changed += 1
                        if len(attributes) == 0:
                            measure.remove(attributes)
                        continue
                    current[staff] = signature
    return PassResult(changed=changed)


DROP_REDUNDANT_CLEFS = DropRedundantClefs()
DROP_REDUNDANT_KEYS = DropRedundantKeySignatures()
