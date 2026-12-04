"""Key-signature notation patch: validate, apply, verify, and read back.

A key signature the OMR read wrong (or missed entirely) transposes every following note, and
until now the only supported repairs were clefs and meters -- there was no way to fix a key
without hand-editing the MusicXML, which the review contract forbids.  This patch is the
``clef`` op's counterpart: it writes a standard ``<attributes><key><fifths>`` at an anchor
measure, and reads it back so the delivery can be verified.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from .common import (
    KEY_MODES,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_evidence,
)

#: MusicXML ``<fifths>`` is signed: -7 (7 flats) .. +7 (7 sharps).
_FIFTHS_RANGE = (-7, 7)


def _validate_key(patch: dict, doc: Document | None, prefix: str) -> list[str]:
    problems: list[str] = []
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    if not _positive_integer(patch.get("measure")):
        problems.append(f"{prefix}: measure must be a positive integer")
    elif measure_count is not None and patch["measure"] > measure_count:
        problems.append(f"{prefix}: measure exceeds {measure_count}")
    fifths = patch.get("fifths")
    if isinstance(fifths, bool) or not isinstance(fifths, int):
        problems.append(f"{prefix}: fifths must be an integer")
    elif not _FIFTHS_RANGE[0] <= fifths <= _FIFTHS_RANGE[1]:
        problems.append(f"{prefix}: fifths must be {_FIFTHS_RANGE[0]}..{_FIFTHS_RANGE[1]}")
    if "mode" in patch and patch["mode"] not in KEY_MODES:
        problems.append(f"{prefix}: mode must be one of {sorted(KEY_MODES)}")
    if "staff" in patch and not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
    problems.extend(_validate_acceptance(patch, prefix, op="key", always=True))
    from_measure = patch.get("from_measure")
    if from_measure is not None:
        if not _positive_integer(from_measure):
            problems.append(f"{prefix}: from_measure must be a positive integer")
        elif measure_count is not None and from_measure > measure_count:
            problems.append(f"{prefix}: from_measure exceeds {measure_count}")
        elif from_measure == patch.get("measure"):
            problems.append(f"{prefix}: from_measure must differ from measure")
    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _apply_key(doc: Document, patch: dict) -> int:
    _part_id, part, _problems = _resolve_patch_part(patch, doc, "key")
    assert part is not None
    measures = doc.part_measures(part)
    changed = 0
    from_measure = patch.get("from_measure")
    if from_measure and 1 <= from_measure <= len(measures):
        # The OMR put the change on another bar; retire that copy first so the file carries one
        # key per change instead of two in a row.
        changed += _remove_keys(measures[from_measure - 1], patch.get("staff"))
    target = measures[patch["measure"] - 1]
    fifths = str(int(patch["fifths"]))
    mode = patch.get("mode")
    existing = _key_elements(target, patch.get("staff"))
    if existing:
        for key in existing:
            same = key.findtext("fifths") == fifths and (mode is None or key.findtext("mode") == mode)
            if same:
                continue
            _set_text(key, "fifths", fifths)
            if mode is not None:
                _set_text(key, "mode", mode)
            changed += 1
        return changed
    attributes = target.find("attributes")
    if attributes is None:
        attributes = ElementTree.Element("attributes")
        target.insert(0, attributes)
    key = ElementTree.SubElement(attributes, "key")
    staff = patch.get("staff")
    if staff is not None:
        key.set("number", str(staff))
    ElementTree.SubElement(key, "fifths").text = fifths
    if mode is not None:
        ElementTree.SubElement(key, "mode").text = mode
    return changed + 1


def _verify_key(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    problems: list[str] = []
    keys = list_keys(doc, part_id=part_id)
    wanted = int(patch.get("fifths"))
    staff = str(patch["staff"]) if patch.get("staff") is not None else None
    at_measure = [
        key
        for key in keys
        if key["measure"] == patch.get("measure") and (staff is None or key["staff"] == staff)
    ]
    if not at_measure:
        problems.append(f"{prefix}: no key signature at measure {patch.get('measure')}")
    elif not any(key["fifths"] == wanted for key in at_measure):
        problems.append(
            f"{prefix}: key signature at measure {patch.get('measure')} has fifths "
            f"{[key['fifths'] for key in at_measure]}, expected {wanted}"
        )
    from_measure = patch.get("from_measure")
    if from_measure and any(
        key["measure"] == from_measure and key["fifths"] == wanted for key in keys
    ):
        problems.append(f"{prefix}: the superseded key signature at measure {from_measure} is still present")
    return problems


def _set_text(parent, tag: str, value: str) -> None:
    element = parent.find(tag)
    if element is None:
        element = ElementTree.SubElement(parent, tag)
    element.text = value


def _key_elements(measure, staff) -> list:
    keys = list(measure.iter("key"))
    if staff is None:
        return keys
    wanted = str(staff)
    return [key for key in keys if (key.get("number") or "1") == wanted]


def _remove_keys(measure, staff) -> int:
    removed = 0
    for attributes in list(measure.findall("attributes")):
        for key in list(attributes.findall("key")):
            if staff is not None and (key.get("number") or "1") != str(staff):
                continue
            attributes.remove(key)
            removed += 1
        if len(attributes) == 0:
            measure.remove(attributes)
    return removed


def list_keys(doc: Document, part_id: str | None = None) -> list[dict]:
    """Read back every key signature so a review can compare them with the page."""
    result = []
    for current_part, _part, number, measure in doc.iter_part_measures():
        if part_id is not None and current_part != part_id:
            continue
        for key in measure.iter("key"):
            fifths = key.findtext("fifths")
            try:
                value = int(fifths)
            except (TypeError, ValueError):
                value = None
            result.append(
                {
                    "part": current_part,
                    "measure": number,
                    "staff": key.get("number") or "1",
                    "fifths": value,
                    "mode": key.findtext("mode"),
                }
            )
    return result
