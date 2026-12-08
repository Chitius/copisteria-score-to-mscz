"""Reconcile OMR symbol detections (``dets``) on scanned pages against ``score.musicxml``."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Sequence

from .bbox_probe import (
    discover_detection_image_sizes,
    discover_detection_paths,
    discover_page_images,
    load_detections,
    px_per_pt,
)
from .core.document import Document
from .marks_draft import omr_index
from .page_layout import build_layout, locate, page_measure_ranges
from .rescan_probe import scale_detections_to_page
from .review_excerpt import sha256_file

DEFAULT_MIN_CONF = 0.30
BEAT_TOLERANCE = 0.55

_SUPPORTED_PREFIXES = ("dynam", "pedal", "hairpin_", "fermata", "tupletNum")


def _symbol_kind(cls: str) -> tuple[str, str | None] | None:
    name = str(cls or "").strip()
    if name == "dynam":
        return "dynamic", None
    if name.startswith("dynam_"):
        return "dynamic", name[len("dynam_") :]
    if name == "pedal":
        return "pedal", "pedal"
    if name in ("hairpin_cres", "hairpin_dim"):
        return "wedge", "crescendo" if name == "hairpin_cres" else "diminuendo"
    if name == "fermata":
        return "fermata", "fermata"
    if name == "tupletNum":
        return "tuplet", "tuplet"
    return None


def _score_symbol_index(musicxml_path: str | Path) -> dict[int, list[dict]]:
    """Index existing dynamics, pedals, wedges, fermatas, and tuplets per measure."""
    doc = Document.load(musicxml_path)
    idx = omr_index(doc)
    for _pid, part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, part) or 1
        rows = idx.setdefault(int(number), [])
        for ev in doc.events(measure, divisions):
            el = ev.element
            if el.find("notations/fermata") is not None:
                rows.append(
                    {
                        "kind": "fermata",
                        "text": "fermata",
                        "staff": ev.staff,
                        "onset": ev.onset,
                    }
                )
            if el.find("time-modification") is not None or el.find("notations/tuplet") is not None:
                rows.append(
                    {
                        "kind": "tuplet",
                        "text": "tuplet",
                        "staff": ev.staff,
                        "onset": ev.onset,
                    }
                )
    return idx


def _match_score_symbol(
    kind: str,
    mark_value: str | None,
    beat: float | None,
    rows: Sequence[dict],
) -> tuple[str, int]:
    """Return ``(verdict, match_count)`` for one symbol in one measure."""
    matches: list[dict] = []
    for row in rows:
        rkind = row.get("kind")
        if kind == "dynamic" and rkind == "dynamics":
            if mark_value is None or str(row.get("text") or "").lower() == mark_value.lower():
                if beat is None or abs(float(row.get("onset") or 0.0) - beat) <= BEAT_TOLERANCE:
                    matches.append(row)
        elif kind == "pedal" and rkind == "pedal" and row.get("text") in (None, "start"):
            # `omr_index` stores pedal type in `text` as None unless element.text exists;
            # check onset proximity or count all pedal starts.
            if beat is None or abs(float(row.get("onset") or 0.0) - beat) <= BEAT_TOLERANCE:
                matches.append(row)
        elif kind == "wedge" and rkind == "wedge":
            if beat is None or abs(float(row.get("onset") or 0.0) - beat) <= BEAT_TOLERANCE:
                matches.append(row)
        elif kind == "fermata" and rkind == "fermata":
            if beat is None or abs(float(row.get("onset") or 0.0) - beat) <= BEAT_TOLERANCE:
                matches.append(row)
        elif kind == "tuplet" and rkind == "tuplet":
            if beat is None or abs(float(row.get("onset") or 0.0) - beat) <= BEAT_TOLERANCE:
                matches.append(row)
    if len(matches) > 1:
        return "duplicate", len(matches)
    if len(matches) == 1:
        return "present", 1
    return "missing", 0


def _proposed_patch(entry: dict) -> dict | None:
    """Build a schema-valid ``status: proposed`` patch suggestion for a missing symbol."""
    kind = entry["kind"]
    measure = entry.get("measure")
    if measure is None:
        return None
    beat = float(entry.get("beat") or 0.0)
    staff = int(entry.get("staff") or 1)
    page = int(entry["page"])
    evidence = f"scan det '{entry['cls']}' (conf={entry['conf']:.2f}) at {entry.get('staff_position') or 'page'}"

    if kind == "dynamic" and entry.get("mark"):
        return {
            "op": "dynamic",
            "mode": "add",
            "mark": entry["mark"],
            "measure": int(measure),
            "beat": round(beat, 3),
            "staff": staff,
            "placement": "below" if staff >= 2 else "above",
            "page": page,
            "bbox": entry["bbox_pt"],
            "evidence": evidence,
            "status": "proposed",
        }
    if kind == "pedal":
        return {
            "op": "pedal",
            "mode": "add",
            "measure": int(measure),
            "beat": round(beat, 3),
            "end_measure": int(measure),
            "end_beat": round(float(entry.get("end_beat") or (beat + 1.0)), 3),
            "staff": staff,
            "page": page,
            "bbox": entry["bbox_pt"],
            "evidence": evidence,
            "status": "proposed",
        }
    if kind == "wedge" and entry.get("mark") in ("crescendo", "diminuendo"):
        return {
            "op": "wedge",
            "mode": "add",
            "kind": entry["mark"],
            "measure": int(measure),
            "beat": round(beat, 3),
            "end_measure": int(measure),
            "end_beat": round(float(entry.get("end_beat") or (beat + 1.0)), 3),
            "staff": staff,
            "page": page,
            "bbox": entry["bbox_pt"],
            "evidence": evidence,
            "status": "proposed",
        }
    if kind == "fermata":
        return {
            "op": "fermata",
            "mode": "add",
            "measure": int(measure),
            "beat": round(beat, 3),
            "staff": staff,
            "page": page,
            "bbox": entry["bbox_pt"],
            "evidence": evidence,
            "status": "proposed",
        }
    return None


def draft_scan_symbols(
    *,
    pdf: str | Path | None = None,
    pages_dir: str | Path,
    dets_dir: str | Path,
    musicxml: str | Path,
    musicxml_dir: str | Path | None = None,
    pages: Sequence[int] | None = None,
    printed_offset: int = 0,
    min_conf: float = DEFAULT_MIN_CONF,
    symbols_outdir: str | Path | None = None,
    patches_out: str | Path | None = None,
) -> dict:
    """Reconcile OMR ``dets`` across pages against ``musicxml`` and emit proposed draft patches."""
    page_images = discover_page_images(pages_dir)
    if not page_images:
        raise RuntimeError(f"no page images found in {pages_dir}")
    dets_paths = discover_detection_paths(dets_dir)
    det_sizes = discover_detection_image_sizes(dets_dir)
    ranges = page_measure_ranges(musicxml_dir) if musicxml_dir else None
    score_idx = _score_symbol_index(musicxml)

    target_pages = sorted(pages) if pages else sorted(page_images)
    all_entries: list[dict] = []
    proposed_patches: list[dict] = []
    verdict_counts: Counter = Counter()
    kind_counts: Counter = Counter()

    symbols_dir = Path(symbols_outdir) if symbols_outdir else None
    if symbols_dir is not None:
        symbols_dir.mkdir(parents=True, exist_ok=True)

    for p_num in target_pages:
        img_path = page_images.get(p_num)
        dp = dets_paths.get(p_num)
        if img_path is None or dp is None or not dp.is_file():
            continue
        layout = build_layout(
            img_path,
            page=p_num,
            dets_dir=dets_dir,
            musicxml_dir=musicxml_dir,
            printed_offset=printed_offset,
            ranges=ranges,
        )
        factor = px_per_pt(layout["dpi"])
        det_size = det_sizes.get(p_num)
        if det_size is None:
            det_size = (int(layout["width_px"]), int(layout["height_px"]))
        scaled_dets = scale_detections_to_page(
            load_detections(dp),
            det_size,
            int(layout["width_px"]),
            int(layout["height_px"]),
        )
        page_entries: list[dict] = []
        for det in scaled_dets:
            cls_name = str(det.get("cls") or "")
            parsed = _symbol_kind(cls_name)
            if parsed is None:
                continue
            kind, mark_val = parsed
            conf = float(det.get("conf") or 0.0)
            x0, y0, x1, y1 = (float(v) for v in det["xyxy"])
            cx = 0.5 * (x0 + x1)
            cy = 0.5 * (y0 + y1)
            loc = locate(cx, cy, layout, bbox_space="image-px", box_right=x1)
            if loc.get("measure") is None and loc.get("system") is not None:
                sys_obj = next(
                    (s for s in layout.get("systems") or [] if s.get("system") == loc["system"]),
                    None,
                )
                if sys_obj and sys_obj.get("bbox_px"):
                    sy0, sy1 = float(sys_obj["bbox_px"][1]), float(sys_obj["bbox_px"][3])
                    clamped_y = max(sy0 + 1.0, min(sy1 - 1.0, cy))
                    loc = locate(cx, clamped_y, layout, bbox_space="image-px", box_right=x1)
                    end_loc = locate(x1, clamped_y, layout, bbox_space="image-px", box_right=x1)
                else:
                    end_loc = locate(x1, cy, layout, bbox_space="image-px", box_right=x1)
            else:
                end_loc = locate(x1, cy, layout, bbox_space="image-px", box_right=x1)
            measure = loc.get("measure")
            beat = loc.get("beat_estimate")
            staff = loc.get("staff") or 1
            bbox_pt = [round(v / factor, 1) for v in (x0, y0, x1, y1)]

            if conf < min_conf or mark_val is None or measure is None:
                verdict = "doubtful"
                match_count = 0
            else:
                verdict, match_count = _match_score_symbol(
                    kind,
                    mark_val,
                    float(beat) if beat is not None else None,
                    score_idx.get(int(measure), []),
                )

            entry = {
                "page": p_num,
                "cls": cls_name,
                "kind": kind,
                "mark": mark_val,
                "conf": round(conf, 3),
                "bbox_pt": bbox_pt,
                "system": loc.get("system"),
                "staff": int(staff) if str(staff).isdigit() else 1,
                "staff_position": loc.get("staff_position"),
                "measure": int(measure) if measure is not None else None,
                "beat": beat,
                "end_beat": end_loc.get("beat_estimate"),
                "verdict": verdict,
                "score_matches": match_count,
                "status": "proposed",
            }
            page_entries.append(entry)
            all_entries.append(entry)
            verdict_counts[verdict] += 1
            kind_counts[kind] += 1
            if verdict == "missing":
                patch = _proposed_patch(entry)
                if patch is not None:
                    proposed_patches.append(patch)

        if symbols_dir is not None:
            (symbols_dir / f"page-{p_num:02d}.json").write_text(
                json.dumps(
                    {
                        "page": p_num,
                        "count": len(page_entries),
                        "entries": page_entries,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

    pdf_sha = sha256_file(pdf) if pdf is not None and Path(pdf).is_file() else None
    patches_payload = {
        "schema": "scorepipe-notation-patches/v1",
        **({"pdf_sha256": pdf_sha} if pdf_sha else {}),
        "patches": proposed_patches,
    }
    if patches_out is not None:
        out_p = Path(patches_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(patches_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "schema": "scorepipe-scan-draft/v1",
        "mode": "scan",
        **({"source_pdf": {"path": str(Path(pdf).resolve()), "sha256": pdf_sha}} if pdf_sha else {}),
        "pages": target_pages,
        "entries": all_entries,
        "summary": {
            "total": len(all_entries),
            "by_verdict": dict(verdict_counts),
            "by_kind": dict(kind_counts),
            "proposed_patches": len(proposed_patches),
        },
        "patches_payload": patches_payload,
    }
