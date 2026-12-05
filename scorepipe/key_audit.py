"""Printed key-signature glyphs versus the key each measure is in.

A key signature is printed at the start of every system and where the key changes; anywhere else
the glyphs standing there belong to the music -- on a scanned page they are usually the accidentals
of a chord.  When the detector labels such a cluster ``keySig_*`` the OMR keeps neither reading:
the cluster is not written as accidentals, and the notes keep the key that was already in force, so
a bar can sound in the wrong key while every verifier stays clean.

This module is the read-only way to see that.  It maps each ``keySig_*`` detection into its system
and measure, compares the sharps/flats the class implies with the key in force and with the score's
own key changes, and reports the glyphs that cannot be a printed key signature.  It never proposes
a pitch change: the finding says where to look, the page says what is printed.
"""

from __future__ import annotations

from xml.etree import ElementTree

from .bbox_probe import load_detections

#: Detector class prefix of every printed key signature glyph (``keySig_3s``, ``keySig_2f``, ...).
KEY_SIGNATURE_PREFIX = "keySig_"

#: A mid-system glyph identical to the key already in force: a key signature is never reprinted
#: there, so the cluster is (almost always) a chord's accidentals read as a key.
KIND_REDUNDANT = "redundant-mid-system"

#: A mid-system glyph that implies a key the score does not change to: either a key change the
#: transcription lost, or a cluster that happens to look like a key.  Both need the page.
KIND_UNRECORDED = "unrecorded-key-change"

#: A system-start glyph that disagrees with the key the measure is in.
KIND_MISMATCH = "system-start-key-mismatch"


def implied_fifths(cls: str) -> int | None:
    """Sharps/flats a detector class implies: ``keySig_3s`` -> 3, ``keySig_2f`` -> -2.

    ``None`` means the class carries no count (a named key, ``any``, or a class this module does
    not know), and such a glyph is never judged.
    """
    name = (cls or "").strip()
    if not name.startswith(KEY_SIGNATURE_PREFIX):
        return None
    suffix = name[len(KEY_SIGNATURE_PREFIX) :].strip().lower()
    digits = "".join(char for char in suffix if char.isdigit())
    if not digits or not suffix:
        return None
    count = int(digits)
    if suffix.endswith("s"):
        return count
    if suffix.endswith("f"):
        return -count
    return None


def score_key_changes(musicxml) -> dict[int, int]:
    """Measure number -> fifths, for every ``<key>`` the score prints (first part only)."""
    root = ElementTree.parse(str(musicxml)).getroot()
    part = root.find("part")
    if part is None:
        return {}
    changes: dict[int, int] = {}
    for measure in part.findall("measure"):
        fifths = measure.findtext("attributes/key/fifths")
        if fifths is None:
            continue
        try:
            changes[int(measure.get("number"))] = int(fifths)
        except (TypeError, ValueError):
            continue
    return changes


def key_in_force(changes: dict[int, int], measure: int | None) -> int | None:
    """The key a measure sounds in: the last printed change at or before it."""
    if not changes or measure is None:
        return None
    current = None
    for number in sorted(changes):
        if number > measure:
            break
        current = changes[number]
    return current


def detections_in_page_space(dets_path, page_width: float, detection_width: float) -> list[dict]:
    """Detection boxes moved from the OMR raster into the page image's pixels.

    The layout's cells are page pixels, so the boxes must be too.  Only the raster/page scale is
    applied here: the ink-crop origin the cell detector uses is not part of the page's geometry.
    """
    factor = float(page_width) / float(detection_width)
    return [
        {**item, "xyxy": [float(value) * factor for value in item["xyxy"]]}
        for item in load_detections(dets_path)
    ]


def audit_layout(
    layout: dict,
    detections,
    changes: dict[int, int],
    *,
    page: int = 1,
) -> dict:
    """Judge every ``keySig_*`` detection of one page against the score's key changes."""
    systems = layout.get("systems") or []
    trusted = layout.get("count_ok") is not False
    findings: list[dict] = []
    detections, merged = _merge_duplicates(detections)
    candidates = [
        item
        for item in detections
        if (item.get("cls") or "").strip().startswith(KEY_SIGNATURE_PREFIX)
        and (item.get("xyxy") or None)
        and len(item.get("xyxy") or []) == 4
    ]
    if not systems:
        # Without a page layout no glyph can be placed, and one "outside every system" finding per
        # glyph buries the one thing the reader needs to know.  Say it once.
        return {
            "page": page,
            "systems": 0,
            "key_signature_glyphs": len(candidates),
            "duplicate_boxes_merged": merged,
            "measure_numbers_trusted": False,
            "findings": [
                {
                    "page": page,
                    "system": None,
                    "measure": None,
                    "measure_trusted": False,
                    "kind": "no-page-layout",
                    "cls": "",
                    "implied_fifths": None,
                    "conf": None,
                    "bbox_px": [],
                    "detail": (
                        "no staff system was detected on this page, so its "
                        f"{len(candidates)} key-signature glyph(s) cannot be placed; "
                        "check the page layout with `page_probe.py measures`"
                    ),
                }
            ],
        }
    glyphs = 0
    for item in detections:
        cls = (item.get("cls") or "").strip()
        if not cls.startswith(KEY_SIGNATURE_PREFIX):
            continue
        box = item.get("xyxy")
        if not box or len(box) != 4:
            continue
        glyphs += 1
        x = (float(box[0]) + float(box[2])) / 2.0
        y = (float(box[1]) + float(box[3])) / 2.0
        system = _system_at(systems, y)
        if system is None:
            findings.append(
                _finding(
                    page=page,
                    system=None,
                    measure=None,
                    cls=cls,
                    item=item,
                    implied=implied_fifths(cls),
                    trusted=trusted,
                    kind="outside-system",
                    detail="the glyph is not inside any detected system band",
                )
            )
            continue
        cell = _cell_at(system, x)
        measure = cell.get("measure") if cell else None
        finding = _judge(page, system, cell, measure, cls, item, changes, trusted)
        if finding is not None:
            findings.append(finding)
    return {
        "page": page,
        "systems": len(systems),
        "key_signature_glyphs": glyphs,
        "duplicate_boxes_merged": merged,
        "measure_numbers_trusted": trusted,
        "findings": findings,
    }


#: Two boxes of the same class this similar are one printed glyph: the detector emits overlapping
#: candidates for a single key signature (the same glyph came back twice, 0.999 and 0.993).
DUPLICATE_IOU = 0.5


def _merge_duplicates(detections) -> tuple[list[dict], int]:
    """Keep the strongest box of each overlapping pair of same-class detections."""
    kept: list[dict] = []
    merged = 0
    for item in sorted(detections or [], key=lambda one: -float(one.get("conf") or 0.0)):
        box = item.get("xyxy")
        if not box or len(box) != 4:
            kept.append(item)
            continue
        if any(
            other.get("cls") == item.get("cls") and _iou(box, other.get("xyxy")) >= DUPLICATE_IOU
            for other in kept
        ):
            merged += 1
            continue
        kept.append(item)
    return kept, merged


def _iou(left, right) -> float:
    if not left or not right or len(left) != 4 or len(right) != 4:
        return 0.0
    x0 = max(float(left[0]), float(right[0]))
    y0 = max(float(left[1]), float(right[1]))
    x1 = min(float(left[2]), float(right[2]))
    y1 = min(float(left[3]), float(right[3]))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    overlap = (x1 - x0) * (y1 - y0)
    area_left = (float(left[2]) - float(left[0])) * (float(left[3]) - float(left[1]))
    area_right = (float(right[2]) - float(right[0])) * (float(right[3]) - float(right[1]))
    union = area_left + area_right - overlap
    return overlap / union if union > 0 else 0.0


def _judge(page, system, cell, measure, cls, item, changes, trusted) -> dict | None:
    """The finding for one glyph, or ``None`` when it cannot be a misread key signature."""
    implied = implied_fifths(cls)
    system_number = system.get("system")
    if cell is None or measure is None:
        return _finding(
            page=page,
            system=system_number,
            measure=None,
            cls=cls,
            item=item,
            implied=implied,
            trusted=trusted,
            kind="no-measure-cell",
            detail="the glyph sits in a system but outside every measure cell",
        )
    at_start = bool(system.get("cells")) and system["cells"][0] is cell
    before = key_in_force(changes, measure - 1)
    current = key_in_force(changes, measure)
    if at_start:
        if implied is None or current is None or implied == current:
            return None
        return _finding(
            page=page,
            system=system_number,
            measure=measure,
            cls=cls,
            item=item,
            implied=implied,
            trusted=trusted,
            kind=KIND_MISMATCH,
            detail=f"the measure is in {_key_words(current)} but the glyph reads {_key_words(implied)}",
        )
    if implied is None:
        return None
    if before is not None and implied == before:
        return _finding(
            page=page,
            system=system_number,
            measure=measure,
            cls=cls,
            item=item,
            implied=implied,
            trusted=trusted,
            kind=KIND_REDUNDANT,
            detail=(
                f"the key in force is already {_key_words(implied)}; a key signature is not "
                "reprinted mid-system, so these glyphs are probably the accidentals of a chord"
            ),
        )
    if current is not None and implied == current:
        return None
    detail = f"the glyph reads {_key_words(implied)} but the score does not change key here"
    if current is not None:
        detail += f" (it stays in {_key_words(current)})"
    return _finding(
        page=page,
        system=system_number,
        measure=measure,
        cls=cls,
        item=item,
        implied=implied,
        trusted=trusted,
        kind=KIND_UNRECORDED,
        detail=detail,
    )


def _finding(*, page, system, measure, cls, item, implied, trusted, kind, detail) -> dict:
    box = item.get("xyxy") or [0.0, 0.0, 0.0, 0.0]
    return {
        "page": page,
        "system": system,
        "measure": measure,
        "measure_trusted": trusted and measure is not None,
        "kind": kind,
        "cls": cls,
        "implied_fifths": implied,
        "conf": item.get("conf"),
        "bbox_px": [round(float(value), 1) for value in box],
        "detail": detail,
    }


def _key_words(fifths: int) -> str:
    if fifths == 0:
        return "no sharps or flats"
    if fifths > 0:
        return f"{fifths} sharp(s)"
    return f"{-fifths} flat(s)"


def _system_at(systems, y: float) -> dict | None:
    for system in systems:
        box = system.get("bbox_px") or []
        if len(box) == 4 and float(box[1]) <= y <= float(box[3]):
            return system
    return None


def _cell_at(system, x: float) -> dict | None:
    """The measure cell holding ``x``, or the nearest cell to its left when it lands on a barline."""
    cells = system.get("cells") or []
    if not cells:
        return None
    for cell in cells:
        box = cell.get("bbox_px") or []
        if len(box) == 4 and float(box[0]) <= x <= float(box[2]):
            return cell
    nearest = cells[0]
    for cell in cells:
        box = cell.get("bbox_px") or []
        if len(box) == 4 and float(box[0]) <= x:
            nearest = cell
    return nearest


def format_report(report: dict) -> str:
    """The text form of one page's audit, for the CLI and for a reviewer's log."""
    merged = report.get("duplicate_boxes_merged") or 0
    duplicates = f" ({merged} duplicate box(es) merged)" if merged else ""
    lines = [
        f"page {report['page']}: {report['systems']} system(s), "
        f"{report['key_signature_glyphs']} key-signature glyph(s){duplicates}, "
        f"{len(report['findings'])} to check"
    ]
    if not report["measure_numbers_trusted"]:
        lines.append("warning: the page's measure cells disagree with its MusicXML count; treat the "
                     "measure numbers below as estimates")
    for finding in report["findings"]:
        if finding.get("measure"):
            where = f"m{finding['measure']}"
        elif finding.get("system"):
            where = f"system {finding['system']} (no measure cell)"
        else:
            where = "unplaced"
        label = f" {finding['cls']}" if finding.get("cls") else ""
        confidence = f" (conf {finding['conf']})" if finding.get("conf") is not None else ""
        lines.append(f"  {where}{label}{confidence} {finding['kind']}: {finding['detail']}")
    return "\n".join(lines)
