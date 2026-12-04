"""Lyric notation patch validation, application, verification, and inspection."""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from .common import (
    LYRIC_SYLLABICS,
    _find_base_events_at,
    _positive_integer,
    _resolve_patch_part,
    _validate_acceptance,
    _validate_evidence,
)


def _validate_lyric(
    patch: dict, doc: Document | None, prefix: str, require_acceptance: bool = False
) -> list[str]:
    problems: list[str] = []
    problems.extend(
        _validate_acceptance(patch, prefix, op="lyric", require_acceptance=require_acceptance)
    )
    _part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    problems.extend(part_problems)
    measure_count = len(doc.part_measures(part)) if doc is not None and part is not None else None
    mode = patch.get("mode") or "add"
    if patch.get("mode") not in (None, "add", "replace", "remove"):
        problems.append(f"{prefix}: mode must be add/replace/remove")
    measure_num = patch.get("measure")
    if not _positive_integer(measure_num):
        problems.append(f"{prefix}: measure must be a positive integer")
    elif measure_count is not None and measure_num > measure_count:
        problems.append(f"{prefix}: measure exceeds {measure_count}")
    beat = patch.get("beat")
    if isinstance(beat, bool) or not isinstance(beat, (int, float)) or beat < 0:
        problems.append(f"{prefix}: beat must be non-negative")
    if not _positive_integer(patch.get("staff")):
        problems.append(f"{prefix}: staff must be a positive integer")
    if patch.get("voice") is not None and (
        not isinstance(patch.get("voice"), str) or not patch["voice"].strip()
    ):
        problems.append(f"{prefix}: voice must be a non-empty string")
    verse = patch.get("verse", 1)
    if not _positive_integer(verse):
        problems.append(f"{prefix}: verse must be a positive integer")
    if mode != "remove":
        text = patch.get("text")
        if not isinstance(text, str) or not text.strip():
            problems.append(f"{prefix}: text must be a non-empty string")
        if patch.get("syllabic") not in (None, *LYRIC_SYLLABICS):
            problems.append(f"{prefix}: syllabic must be one of {'/'.join(LYRIC_SYLLABICS)}")
        if patch.get("extend") is not None and not isinstance(patch.get("extend"), bool):
            problems.append(f"{prefix}: extend must be a boolean")

    if (
        doc is not None
        and part is not None
        and _positive_integer(measure_num)
        and measure_num <= len(doc.part_measures(part))
        and not isinstance(beat, bool)
        and isinstance(beat, (int, float))
        and beat >= 0
        and _positive_integer(patch.get("staff"))
    ):
        measure = doc.part_measures(part)[measure_num - 1]
        events = _find_base_events_at(
            doc,
            measure,
            part,
            staff=str(patch["staff"]),
            beat=float(beat),
            voice=patch.get("voice"),
            include_rests=False,
        )
        if not events:
            problems.append(
                f"{prefix}: no pitched note anchor at m{measure_num} beat {beat} staff {patch['staff']}"
            )
    problems.extend(_validate_evidence(patch, prefix))
    return problems


def _remove_lyrics(note: ElementTree.Element, verse: str) -> int:
    removed = 0
    for child in list(note.findall("lyric")):
        if (child.get("number") or "1") == verse:
            note.remove(child)
            removed += 1
    return removed


def _apply_lyric(
    doc: Document,
    part_id: str,
    part: ElementTree.Element,
    patch: dict,
) -> int:
    measure = doc.part_measures(part)[patch["measure"] - 1]
    staff = str(patch["staff"])
    beat = float(patch["beat"])
    voice = patch.get("voice")
    mode = patch.get("mode") or "add"
    verse = str(patch.get("verse") or 1)
    events = _find_base_events_at(
        doc, measure, part, staff=staff, beat=beat, voice=voice, include_rests=False
    )
    if not events:
        return 0

    changed = 0
    if mode in ("replace", "remove"):
        for event in events:
            changed += _remove_lyrics(event.element, verse)
    if mode == "remove":
        return changed

    target = events[0].element
    text = str(patch["text"]).strip()
    syllabic = patch.get("syllabic") or "single"
    extend = bool(patch.get("extend", False))

    for existing in target.findall("lyric"):
        if (
            (existing.get("number") or "1") == verse
            and (existing.findtext("text") or "").strip() == text
            and (existing.findtext("syllabic") or "single") == syllabic
            and (existing.find("extend") is not None) == extend
        ):
            return changed

    lyric_el = ElementTree.Element("lyric", {"number": verse})
    ElementTree.SubElement(lyric_el, "syllabic").text = syllabic
    ElementTree.SubElement(lyric_el, "text").text = text
    if extend:
        ElementTree.SubElement(lyric_el, "extend")
    target.append(lyric_el)
    return changed + 1


def list_lyrics(doc: Document, *, part_id: str | None = None) -> list[dict]:
    """List every ``<lyric>`` attached to notes in ``doc``."""
    found: list[dict] = []
    for pid, part, measure_num, measure in doc.iter_part_measures():
        if part_id is not None and pid != part_id:
            continue
        divisions = doc.effective_divisions(measure, part)
        for event in doc.events(measure, divisions):
            if event.rest:
                continue
            for lyric in event.element.findall("lyric"):
                found.append(
                    {
                        "part": pid,
                        "measure": measure_num,
                        "beat": round(float(event.onset), 4),
                        "staff": event.staff,
                        "voice": event.voice,
                        "verse": lyric.get("number") or "1",
                        "syllabic": lyric.findtext("syllabic") or "single",
                        "text": (lyric.findtext("text") or "").strip(),
                        "extend": lyric.find("extend") is not None,
                    }
                )
    return found


def _verify_lyric(doc: Document, patch: dict, prefix: str) -> list[str]:
    part_id, part, part_problems = _resolve_patch_part(patch, doc, prefix)
    if part_problems or part is None:
        return part_problems
    mode = patch.get("mode") or "add"
    verse = str(patch.get("verse") or 1)
    measure = patch.get("measure")
    beat = float(patch.get("beat", 0))
    staff = str(patch.get("staff"))
    rows = [
        row
        for row in list_lyrics(doc, part_id=part_id)
        if row["measure"] == measure
        and row["staff"] == staff
        and row["verse"] == verse
        and abs(row["beat"] - beat) <= 1e-3
    ]
    if mode == "remove":
        if rows:
            return [f"{prefix}: lyric verse {verse} still present at m{measure} beat {beat} staff {staff}"]
        return []
    wanted_text = str(patch.get("text") or "").strip()
    if not any(row["text"] == wanted_text for row in rows):
        return [
            f"{prefix}: lyric {wanted_text!r} (verse {verse}) missing at m{measure} beat {beat} staff {staff}"
        ]
    return []
