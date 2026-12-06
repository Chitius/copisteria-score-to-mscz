"""Flagged-measure triage packet builder for targeted visual review and surgical repair.

Collects only the small subset of measures that need closer inspection (verifier/length
failures, forced-truncation unresolved bars, red proof-sheet measures, notehead-audit gaps,
or reviewer-selected bars from ``review-viewer.html``) and packages each measure with:

- ``source-clean.png``: zoomed source scan crop with generous horizontal/vertical margin;
- ``source-guides.png``: the same crop overlaid with color-coded 5-line staff guides;
- ``current-render.png``: corresponding crop from the delivered render (when available);
- ``context.json``: current MusicXML element stream, effective meter/divisions, page/bbox
  coordinates, and source hashes.

Read-only with respect to the score: never mutates MusicXML or ``.mscz`` files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Sequence

from .bbox_probe import (
    clamp_box,
    crop_page,
    discover_detection_image_sizes,
    discover_detection_paths,
    discover_page_images,
    load_detections,
    overlay_staff_guides,
)
from .core.document import Document
from .core.imaging import save_png
from .core.invariants import LENGTH_CODES
from .notation_probe import measure_events
from .page_layout import page_cells, page_measure_ranges
from .review_excerpt import sha256_file

_MEASURE_TOKEN_RE = re.compile(r"\bm(\d+)\b", re.IGNORECASE)
_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}
_P0_VERIFIER_CODES = set(LENGTH_CODES) | {"chord-member-mismatch", "tuplet-structure"}


def parse_measure_list(spec: str | None) -> list[int]:
    """Parse comma-separated measure numbers and inclusive ranges, e.g. ``'18,79,90-92'``."""
    if not spec:
        return []
    found: set[int] = set()
    for part in re.split(r"[\s,]+", str(spec).strip()):
        if not part:
            continue
        token = part.lstrip("mM")
        if "-" in token:
            left, right = token.split("-", 1)
            start, end = int(left), int(right)
            if end < start:
                raise ValueError(f"invalid measure range {part!r}: end < start")
            found.update(range(start, end + 1))
        else:
            found.add(int(token))
    return sorted(m for m in found if m >= 1)


def _bump_priority(current: str | None, candidate: str) -> str:
    if current is None:
        return candidate
    return candidate if _PRIORITY_ORDER[candidate] < _PRIORITY_ORDER[current] else current


def _record(
    buckets: dict[int, dict],
    measure: int,
    *,
    priority: str,
    reason: str,
    page: int | None = None,
    note: str | None = None,
) -> None:
    if measure < 1:
        return
    entry = buckets.setdefault(
        measure,
        {
            "measure": measure,
            "priority": priority,
            "reasons": set(),
            "page": page,
            "note": "",
        },
    )
    entry["priority"] = _bump_priority(entry["priority"], priority)
    entry["reasons"].add(reason)
    if page is not None and entry["page"] is None:
        entry["page"] = page
    if note:
        entry["note"] = f"{entry['note']}; {note}".lstrip("; ") if entry["note"] else note


def _load_sheets_index(sheets_dir: Path | None) -> tuple[dict[int, dict], list[dict]]:
    """Index per-measure viewer boxes and page reports from ``review/sheets/``."""
    if sheets_dir is None:
        return {}, []
    summary_path = Path(sheets_dir) / "review_sheet_summary.json"
    if not summary_path.is_file():
        return {}, []
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    page_reports: list[dict] = []
    by_measure: dict[int, dict] = {}
    for page_idx, entry in enumerate((summary.get("outputs") or {}).get("pages") or [], start=1):
        json_path = Path(entry["json"]) if entry.get("json") else None
        if json_path is None or not json_path.is_file():
            continue
        report = json.loads(json_path.read_text(encoding="utf-8"))
        page_reports.append(report)
        viewer = report.get("viewer") or {}
        scan_rel = viewer.get("scan_image")
        render_rel = viewer.get("render_image")
        scan_path = (Path(sheets_dir) / scan_rel) if scan_rel else None
        render_path = (Path(sheets_dir) / render_rel) if render_rel else None
        for cell in viewer.get("cells") or []:
            m = int(cell["measure"])
            by_measure[m] = {
                "page": page_idx,
                "stem": report.get("page"),
                "scan_panel": scan_path if scan_path and scan_path.is_file() else None,
                "render_panel": render_path if render_path and render_path.is_file() else None,
                "scan_box": cell.get("scan_box"),
                "render_box": cell.get("render_box"),
                "tier": cell.get("tier") or "none",
                "length_issue": bool(cell.get("length_issue")),
                "content_score": float(cell.get("content_score") or 0.0),
            }
    return by_measure, page_reports


def collect_flagged_measures(
    *,
    report_path: str | Path | None = None,
    sheets_dir: str | Path | None = None,
    selection_path: str | Path | None = None,
    explicit_measures: Sequence[int] | None = None,
    include_yellow: bool = False,
) -> tuple[list[dict], dict[int, dict]]:
    """Aggregate and prioritize flagged measures across review artifacts.

    Returns ``(flagged_list, sheets_measure_index)``.
    """
    buckets: dict[int, dict] = {}
    sheets_index, page_reports = _load_sheets_index(Path(sheets_dir) if sheets_dir else None)

    for page_idx, report in enumerate(page_reports, start=1):
        for m in report.get("length_issues") or []:
            _record(buckets, int(m), priority="P0", reason="sheet:length", page=page_idx)
        for m in report.get("red") or []:
            _record(buckets, int(m), priority="P1", reason="sheet:red", page=page_idx)
        if include_yellow:
            for m in report.get("yellow") or []:
                _record(buckets, int(m), priority="P2", reason="sheet:yellow", page=page_idx)

    if report_path is not None and Path(report_path).is_file():
        data = json.loads(Path(report_path).read_text(encoding="utf-8"))
        for violation in data.get("verifier") or []:
            if not isinstance(violation, dict) or violation.get("measure") is None:
                continue
            code = str(violation.get("code") or "violation")
            prio = "P0" if code in _P0_VERIFIER_CODES else "P1"
            _record(buckets, int(violation["measure"]), priority=prio, reason=f"verifier:{code}")
        forced = data.get("forced_truncation")
        if isinstance(forced, dict):
            for note in forced.get("unresolved") or []:
                for match in _MEASURE_TOKEN_RE.findall(str(note)):
                    _record(buckets, int(match), priority="P0", reason="forced:unresolved")
        for advisory in data.get("advisories") or []:
            if isinstance(advisory, dict) and advisory.get("measure") is not None:
                code = str(advisory.get("code") or "advisory")
                _record(buckets, int(advisory["measure"]), priority="P1", reason=f"advisory:{code}")
        nh_audit = data.get("notehead_audit")
        if isinstance(nh_audit, dict):
            for item in (nh_audit.get("detail") or {}).get("unmatched") or []:
                if isinstance(item, dict) and item.get("measure") is not None:
                    _record(buckets, int(item["measure"]), priority="P1", reason="audit:notehead-missing")

    if selection_path is not None and Path(selection_path).is_file():
        sel = json.loads(Path(selection_path).read_text(encoding="utf-8"))
        entries = sel.get("measures") if isinstance(sel, dict) else sel
        for item in entries or []:
            if isinstance(item, int):
                _record(buckets, item, priority="P1", reason="selection:manual")
            elif isinstance(item, dict) and item.get("measure") is not None:
                reasons = [str(r) for r in (item.get("reasons") or ["manual"])]
                prio = "P0" if "length" in reasons else "P1"
                page = int(item["page"]) if item.get("page") is not None else None
                note = str(item.get("note") or "").strip() or None
                for reason in reasons:
                    _record(
                        buckets,
                        int(item["measure"]),
                        priority=prio,
                        reason=f"selection:{reason}",
                        page=page,
                        note=note,
                    )

    for m in explicit_measures or ():
        _record(buckets, int(m), priority="P1", reason="explicit")

    ordered = [
        {
            "measure": entry["measure"],
            "priority": entry["priority"],
            "reasons": sorted(entry["reasons"]),
            "page": entry["page"],
            "note": entry["note"],
        }
        for entry in buckets.values()
    ]
    ordered.sort(key=lambda item: (_PRIORITY_ORDER[item["priority"]], item["measure"]))
    return ordered, sheets_index


def _padded_crop_image(
    image_path: Path,
    box_px: Sequence[float],
    *,
    zoom: float,
    pad_x_frac: float = 0.16,
    pad_y_frac: float = 0.35,
):
    from PIL import Image

    with Image.open(image_path) as opened:
        width, height = opened.size
    x0, y0, x1, y1 = (float(v) for v in box_px)
    bw = max(1.0, x1 - x0)
    bh = max(1.0, y1 - y0)
    pad_x = max(16.0, bw * pad_x_frac)
    pad_y = max(24.0, bh * pad_y_frac)
    padded = clamp_box(
        (round(x0 - pad_x), round(y0 - pad_y), round(x1 + pad_x), round(y1 + pad_y)),
        width,
        height,
    )
    clean = crop_page(image_path, padded, bbox_space="image-px", dpi=None, zoom=zoom, staff_guides=False)
    guided = overlay_staff_guides(clean, line_width=max(1, round(zoom * 0.85)))
    return clean, guided, list(padded)


def _page_layout_bundle(
    pages_needed: set[int],
    *,
    pages_dir: Path | None,
    musicxml_dir: Path | None,
    dets_dir: Path | None,
    dpi: float | None,
) -> tuple[dict[int, dict], dict[int, int], dict[int, dict], dict[int, Path]]:
    """Build cell index, measure->page map, per-page layouts, and page images."""
    if pages_dir is None:
        return {}, {}, {}, {}
    page_images = discover_page_images(pages_dir)
    if not page_images:
        return {}, {}, {}, {}
    dets_paths = discover_detection_paths(dets_dir) if dets_dir is not None else {}
    det_sizes = discover_detection_image_sizes(dets_dir) if dets_dir is not None else {}

    ranges: list[dict] = []
    if musicxml_dir is not None and Path(musicxml_dir).is_dir():
        try:
            ranges = page_measure_ranges(musicxml_dir)
        except ValueError:
            ranges = []
    range_by_page = {idx: item for idx, item in enumerate(ranges, start=1)}
    measure_to_page: dict[int, int] = {}
    for p_idx, item in range_by_page.items():
        for m in range(int(item["start_measure"]), int(item["end_measure"]) + 1):
            measure_to_page[m] = p_idx

    target_pages = set(pages_needed)
    if not target_pages:
        target_pages = set(page_images)

    cell_index: dict[int, dict] = {}
    page_layouts: dict[int, dict] = {}
    selected_images: dict[int, Path] = {}
    for p_idx in sorted(target_pages):
        img_path = page_images.get(p_idx)
        if img_path is None:
            continue
        rng = range_by_page.get(p_idx)
        first_m = int(rng["start_measure"]) if rng else 1
        expected = int(rng["measure_count"]) if rng else None
        reading_path = None
        if rng and rng.get("path"):
            cand = Path(rng["path"]).with_suffix(".reading.json")
            if cand.is_file():
                reading_path = cand
        layout = page_cells(
            img_path,
            dets_path=dets_paths.get(p_idx),
            detection_size=det_sizes.get(p_idx),
            dpi=dpi,
            first_measure=first_m,
            expected=expected,
            reading=reading_path,
        )
        layout["page"] = p_idx
        page_layouts[p_idx] = layout
        selected_images[p_idx] = img_path
        for system in layout.get("systems") or []:
            for cell in system.get("cells") or []:
                m = int(cell["measure"])
                cell_index[m] = {
                    "page": p_idx,
                    "image": img_path,
                    "bbox_px": cell.get("bbox_px"),
                    "bbox_pt": cell.get("bbox_pt"),
                    "system": system.get("system"),
                }
    return cell_index, measure_to_page, page_layouts, selected_images


def _page_layout_index(
    pages_needed: set[int],
    *,
    pages_dir: Path | None,
    musicxml_dir: Path | None,
    dets_dir: Path | None,
    dpi: float | None,
) -> tuple[dict[int, dict], dict[int, int]]:
    """Build ``measure -> {page, image, bbox_px, bbox_pt}`` for the requested pages."""
    cell_index, measure_to_page, _, _ = _page_layout_bundle(
        pages_needed,
        pages_dir=pages_dir,
        musicxml_dir=musicxml_dir,
        dets_dir=dets_dir,
        dpi=dpi,
    )
    return cell_index, measure_to_page


def _render_atlas_index(render_dir) -> tuple[dict[int, dict], list[str]]:
    """``measure -> delivered-render crop``, plus the pages whose bars could not be numbered.

    A page whose barline count disagrees with its page MusicXML reports ``measure: None`` (the
    running number would be a guess).  ``int(None)`` used to raise inside the loop, and the handler
    around it then threw away *every* crop of the score, so one dubious page silently downgraded
    the whole packet set to sheet-panel crops with no record of why.
    """
    index: dict[int, dict] = {}
    notes: list[str] = []
    if render_dir is None or not Path(render_dir).is_dir():
        return index, notes
    try:
        from .proof_sheet.svg import render_atlas

        atlas = render_atlas(render_dir)
    except Exception as error:  # noqa: BLE001 - optional render crop falls back to sheet panels
        return index, [f"render atlas unavailable ({error}); crops fall back to the sheet panels"]
    unverified: set[int] = set()
    for row in atlas.get("measures") or []:
        measure = row.get("measure")
        if measure is None:
            page = row.get("page")
            if page is not None:
                unverified.add(int(page))
            continue
        try:
            index[int(measure)] = row
        except (TypeError, ValueError):
            continue
    if unverified:
        pages = ", ".join(str(page) for page in sorted(unverified))
        notes.append(
            f"render page(s) {pages}: the SVG barline count does not match the page MusicXML, so "
            "those measures are unnumbered and their crops come from the sheet panels"
        )
    return index, notes


def build_triage_packets(
    musicxml_path: str | Path,
    outdir: str | Path,
    *,
    pages_dir: str | Path | None = None,
    musicxml_dir: str | Path | None = None,
    dets_dir: str | Path | None = None,
    sheets_dir: str | Path | None = None,
    render_dir: str | Path | None = None,
    report_path: str | Path | None = None,
    selection_path: str | Path | None = None,
    explicit_measures: Sequence[int] | None = None,
    include_yellow: bool = False,
    printed_offset: int = 0,
    zoom: float = 2.5,
    dpi: float | None = None,
    rescan: bool = False,
    omr_python: str | None = None,
    repo: str | Path | None = None,
    detector: str = "28m",
    device: str | None = None,
    rescan_runner=None,
) -> dict:
    """Create zoomed visual+XML triage packets for flagged measures and write ``manifest.json``."""
    musicxml_path = Path(musicxml_path)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    doc = Document.load(musicxml_path)
    parts = doc.parts()
    part_ids = [part.get("id") or f"P{idx}" for idx, part in enumerate(parts, start=1)]
    first_part = parts[0] if parts else None
    measures_el = doc.part_measures(first_part) if first_part is not None else []
    total_measures = len(measures_el)
    xml_hash = sha256_file(musicxml_path)

    flagged, sheets_index = collect_flagged_measures(
        report_path=report_path,
        sheets_dir=sheets_dir,
        selection_path=selection_path,
        explicit_measures=explicit_measures,
        include_yellow=include_yellow,
    )
    # Clamp to valid measure numbers present in the score.
    flagged = [item for item in flagged if 1 <= item["measure"] <= total_measures]

    ranges: list[dict] = []
    if musicxml_dir is not None and Path(musicxml_dir).is_dir():
        try:
            ranges = page_measure_ranges(musicxml_dir)
        except ValueError:
            ranges = []
    measure_to_page_from_xml: dict[int, int] = {}
    for p_idx, item in enumerate(ranges, start=1):
        for m in range(int(item["start_measure"]), int(item["end_measure"]) + 1):
            measure_to_page_from_xml[m] = p_idx

    pages_needed: set[int] = set()
    for item in flagged:
        m = item["measure"]
        p = item["page"] or measure_to_page_from_xml.get(m) or (sheets_index.get(m) or {}).get("page")
        if p is not None:
            pages_needed.add(int(p))
            item["page"] = int(p)

    layout_index, _, page_layouts, selected_images = _page_layout_bundle(
        pages_needed,
        pages_dir=Path(pages_dir) if pages_dir else None,
        musicxml_dir=Path(musicxml_dir) if musicxml_dir else None,
        dets_dir=Path(dets_dir) if dets_dir else None,
        dpi=dpi,
    )

    rescan_by_measure: dict[int, dict] = {}
    if rescan and flagged and page_layouts and selected_images:
        from .rescan_probe import probe_measures, scale_detections_to_page

        dets_by_page: dict[int, list[dict]] = {}
        if dets_dir is not None:
            dets_paths = discover_detection_paths(dets_dir)
            det_sizes = discover_detection_image_sizes(dets_dir)
            for p_idx, layout in page_layouts.items():
                dp = dets_paths.get(p_idx)
                if dp is not None and dp.is_file():
                    dets_by_page[p_idx] = scale_detections_to_page(
                        load_detections(dp),
                        det_sizes.get(p_idx),
                        int(layout["width_px"]),
                        int(layout["height_px"]),
                    )
        rescan_by_measure = probe_measures(
            flagged,
            page_layouts=page_layouts,
            page_images=selected_images,
            dets_by_page=dets_by_page,
            omr_python=omr_python,
            repo=repo,
            detector=detector,
            device=device,
            runner=rescan_runner,
        )

    atlas_by_measure, atlas_notes = _render_atlas_index(render_dir)

    packets_summary: list[dict] = []
    width_digits = max(3, len(str(max(total_measures, 1))))

    for item in flagged:
        m = int(item["measure"])
        folder_name = f"m{m:0{width_digits}d}"
        pkt_dir = outdir / folder_name
        pkt_dir.mkdir(parents=True, exist_ok=True)

        measure_el = measures_el[m - 1]
        ts = doc.effective_time_signature(measure_el, first_part)
        meter_str = f"{int(round(ts[0]))}/{int(round(ts[1]))}" if ts else "4/4"
        divisions = doc.effective_divisions(measure_el, first_part)
        events = measure_events(doc, m)

        layout_cell = layout_index.get(m)
        sheet_cell = sheets_index.get(m)
        files: dict[str, str | None] = {
            "source_clean": None,
            "source_guides": None,
            "current_render": None,
            "context": str(pkt_dir / "context.json"),
        }

        bbox_pt = layout_cell["bbox_pt"] if layout_cell else None
        bbox_px = layout_cell["bbox_px"] if layout_cell else None

        if layout_cell and layout_cell.get("bbox_px") and Path(layout_cell["image"]).is_file():
            clean_im, guided_im, _ = _padded_crop_image(
                Path(layout_cell["image"]), layout_cell["bbox_px"], zoom=zoom
            )
            clean_path = pkt_dir / "source-clean.png"
            guided_path = pkt_dir / "source-guides.png"
            save_png(clean_im, clean_path)
            save_png(guided_im, guided_path)
            files["source_clean"] = str(clean_path)
            files["source_guides"] = str(guided_path)
        elif sheet_cell and sheet_cell.get("scan_panel") and sheet_cell.get("scan_box"):
            clean_im, guided_im, _ = _padded_crop_image(
                Path(sheet_cell["scan_panel"]), sheet_cell["scan_box"], zoom=zoom
            )
            clean_path = pkt_dir / "source-clean.png"
            guided_path = pkt_dir / "source-guides.png"
            save_png(clean_im, clean_path)
            save_png(guided_im, guided_path)
            files["source_clean"] = str(clean_path)
            files["source_guides"] = str(guided_path)

        atlas_row = atlas_by_measure.get(m)
        if atlas_row and atlas_row.get("bbox_px") and Path(atlas_row["image"]).is_file():
            render_im, _, _ = _padded_crop_image(
                Path(atlas_row["image"]), atlas_row["bbox_px"], zoom=min(zoom, 2.0)
            )
            render_path = pkt_dir / "current-render.png"
            save_png(render_im, render_path)
            files["current_render"] = str(render_path)
        elif sheet_cell and sheet_cell.get("render_panel") and sheet_cell.get("render_box"):
            render_im, _, _ = _padded_crop_image(
                Path(sheet_cell["render_panel"]), sheet_cell["render_box"], zoom=min(zoom, 2.0)
            )
            render_path = pkt_dir / "current-render.png"
            save_png(render_im, render_path)
            files["current_render"] = str(render_path)

        context = {
            "schema": "scorepipe-triage-packet/v1",
            "measure": m,
            "printed_measure": (m - printed_offset) if printed_offset else m,
            "page": item["page"],
            "priority": item["priority"],
            "reasons": item["reasons"],
            "note": item["note"] or None,
            "meter": meter_str,
            "divisions": divisions,
            "part_ids": part_ids,
            "bbox_pdf_pt": bbox_pt,
            "bbox_image_px": bbox_px,
            "musicxml": str(musicxml_path),
            "musicxml_sha256": xml_hash,
            "events": events,
            "files": files,
        }
        if rescan and m in rescan_by_measure:
            context["rescan"] = rescan_by_measure[m]
        (pkt_dir / "context.json").write_text(
            json.dumps(context, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        packets_summary.append(
            {
                "measure": m,
                "printed_measure": context["printed_measure"],
                "page": item["page"],
                "priority": item["priority"],
                "reasons": item["reasons"],
                "note": item["note"] or None,
                "meter": meter_str,
                "event_count": len(events),
                "dir": folder_name,
                "files": files,
            }
        )

    manifest = {
        "schema": "scorepipe-triage-manifest/v1",
        "musicxml": str(musicxml_path),
        "musicxml_sha256": xml_hash,
        "total_measures": total_measures,
        "flagged_count": len(packets_summary),
        "flagged_ratio": round(len(packets_summary) / total_measures, 4) if total_measures else 0.0,
        "printed_offset": printed_offset,
        "render_atlas": {"measures_indexed": len(atlas_by_measure), "notes": atlas_notes},
        "packets": packets_summary,
    }
    if rescan:
        manifest["rescan"] = {
            "enabled": True,
            "detector": detector,
            "measures_probed": len(rescan_by_measure),
            "disagreement_measures": sorted(
                m for m, entry in rescan_by_measure.items() if entry.get("disagreements")
            ),
        }
    (outdir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest
