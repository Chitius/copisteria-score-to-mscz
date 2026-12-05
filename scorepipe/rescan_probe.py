"""Read-only system-strip and multi-view perturbation re-detection probe.

Runs ``copisteria.detect.Detector`` (via :mod:`scorepipe.omr_hooks.rescan_worker` in ``omr_python``)
on cropped system strips or flagged-measure windows, projects detections back to full-page pixel
coordinates, anchors findings onto :mod:`scorepipe.page_layout`, and surfaces missed or
reclassified marks (such as ``8va`` brackets on dense scores or ambiguous ``pedal``/``dynamic``
marks) as proposed evidence without mutating the score or cached detections.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Callable, Sequence

from .bbox_probe import (
    detection_image,
    discover_detection_image_sizes,
    discover_detection_paths,
    discover_page_images,
    load_detections,
    px_per_pt,
)
from .copisteria import check_copisteria_import
from .core.process import OMR_TIMEOUT, run_tool
from .ottava_audit import BEAT_GRID, START_SNAP_BEAT, score_octave_spans
from .page_layout import build_layout, locate, page_measure_ranges
from .review_excerpt import sha256_file

WORKER_SCRIPT = Path(__file__).resolve().with_name("omr_hooks") / "rescan_worker.py"
DEFAULT_FAMILIES = ("ottava", "dynamic", "pedal")
DEFAULT_MIN_CONF = 0.25
DEFAULT_FAMILY_MIN_CONF = {"ottava": 0.08, "dynamic": 0.25, "pedal": 0.25}
OTTAVA_CLASSES = frozenset({"octave_8", "octave_8a", "octave_8b", "octave_15a", "octave_15b"})
PEDAL_CLASSES = frozenset({"pedal"})


def _threshold_for(family: str | None, min_conf: float | None) -> float:
    if min_conf is not None:
        return float(min_conf)
    return float(DEFAULT_FAMILY_MIN_CONF.get(family or "", DEFAULT_MIN_CONF))


def mark_family(cls: str) -> str | None:
    """Map a copisteria detector class name to its probe mark family, or ``None``."""
    name = str(cls or "").strip()
    if name in OTTAVA_CLASSES or name.startswith("octave_"):
        return "ottava"
    if name in PEDAL_CLASSES:
        return "pedal"
    if name == "dynam" or name.startswith("dynam_"):
        return "dynamic"
    return None


def ottava_subtype(cls: str, side: str | None) -> str:
    """Resolve MusicXML/patch ottava subtype from detector class and staff side."""
    if cls == "octave_15a":
        return "15ma"
    if cls == "octave_15b":
        return "15mb"
    if cls == "octave_8a":
        return "8va"
    if cls == "octave_8b":
        return "8vb"
    return "8va" if side == "above" else "8vb"


def _median(values: Sequence[float], default: float) -> float:
    if not values:
        return default
    ordered = sorted(float(v) for v in values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def estimate_staff_space(dets: Sequence[dict] | None, layout: dict) -> float:
    """Estimate page staff space (in page pixels) from measure boxes or system geometry."""
    heights: list[float] = []
    for item in dets or ():
        if item.get("cls") != "measure" or float(item.get("conf", 0.0)) < 0.5:
            continue
        xyxy = item.get("xyxy") or ()
        if len(xyxy) < 4:
            continue
        h = float(xyxy[3]) - float(xyxy[1])
        if h > 0:
            heights.append(h / 4.0)
    if heights:
        return max(8.0, min(60.0, _median(heights, 20.0)))

    sys_estimates: list[float] = []
    for system in (layout or {}).get("systems") or []:
        bbox = system.get("bbox_px") or ()
        if len(bbox) < 4:
            continue
        staves = max(1, int(system.get("staves") or 1))
        h = float(bbox[3]) - float(bbox[1])
        if h > 0:
            sys_estimates.append((h / staves) / 10.0)
    if sys_estimates:
        return max(8.0, min(60.0, _median(sys_estimates, 20.0)))
    return 20.0


def box_iou(a: Sequence[float], b: Sequence[float]) -> float:
    """Axis-aligned IoU between two ``[x0, y0, x1, y1]`` boxes."""
    iw = min(float(a[2]), float(b[2])) - max(float(a[0]), float(b[0]))
    ih = min(float(a[3]), float(b[3])) - max(float(a[1]), float(b[1]))
    if iw <= 0.0 or ih <= 0.0:
        return 0.0
    inter = iw * ih
    area_a = max(1e-6, (float(a[2]) - float(a[0])) * (float(a[3]) - float(a[1])))
    area_b = max(1e-6, (float(b[2]) - float(b[0])) * (float(b[3]) - float(b[1])))
    return inter / (area_a + area_b - inter)


def box_center_dist(a: Sequence[float], b: Sequence[float]) -> float:
    """Euclidean distance between centers of two ``[x0, y0, x1, y1]`` boxes."""
    ax = 0.5 * (float(a[0]) + float(a[2]))
    ay = 0.5 * (float(a[1]) + float(a[3]))
    bx = 0.5 * (float(b[0]) + float(b[2]))
    by = 0.5 * (float(b[1]) + float(b[3]))
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


def _horizontal_overlap_ratio(a: Sequence[float], b: Sequence[float]) -> float:
    iw = min(float(a[2]), float(b[2])) - max(float(a[0]), float(b[0]))
    if iw <= 0.0:
        return 0.0
    wa = max(1e-6, float(a[2]) - float(a[0]))
    wb = max(1e-6, float(b[2]) - float(b[0]))
    return iw / min(wa, wb)


def scale_detections_to_page(
    dets: Sequence[dict],
    detection_size: tuple[int, int] | None,
    page_width: int,
    page_height: int,
) -> list[dict]:
    """Scale cached detection boxes when the OMR raster differs in size from the page image."""
    if not detection_size or not detection_size[0] or not detection_size[1]:
        return [dict(item) for item in dets]
    det_w, det_h = float(detection_size[0]), float(detection_size[1])
    if int(det_w) == int(page_width) and int(det_h) == int(page_height):
        return [dict(item) for item in dets]
    sx = float(page_width) / det_w
    sy = float(page_height) / det_h
    scaled: list[dict] = []
    for item in dets:
        x0, y0, x1, y1 = (float(v) for v in item["xyxy"])
        gx0, gy0, gx1, gy1 = round(x0 * sx, 1), round(y0 * sy, 1), round(x1 * sx, 1), round(y1 * sy, 1)
        scaled.append(
            {
                **item,
                "xyxy": [gx0, gy0, gx1, gy1],
                "bbox": [gx0, gy0, round(gx1 - gx0, 1), round(gy1 - gy0, 1)],
            }
        )
    return scaled


def _system_ownership_bands(layout: dict) -> list[dict]:
    width = int(layout.get("width_px") or 0)
    height = int(layout.get("height_px") or 0)
    ordered = sorted(
        (layout.get("systems") or []),
        key=lambda item: float((item.get("bbox_px") or (0, 0, 0, 0))[1]),
    )
    bands: list[dict] = []
    n_sys = len(ordered)
    for idx, system in enumerate(ordered):
        bbox = system.get("bbox_px") or (0.0, 0.0, float(width), float(height))
        sys_x0, sys_top, sys_x1, sys_bot = (float(v) for v in bbox[:4])
        prev_bot = float(ordered[idx - 1]["bbox_px"][3]) if idx > 0 else 0.0
        next_top = float(ordered[idx + 1]["bbox_px"][1]) if idx + 1 < n_sys else float(height)
        own_y0 = 0.0 if idx == 0 else 0.5 * (prev_bot + sys_top)
        own_y1 = float(height) if idx == n_sys - 1 else 0.5 * (sys_bot + next_top)
        bands.append(
            {
                "index": idx,
                "system": int(system["system"]),
                "sys_x0": sys_x0,
                "sys_x1": sys_x1,
                "sys_top": sys_top,
                "sys_bot": sys_bot,
                "prev_bot": prev_bot,
                "next_top": next_top,
                "own_y0": own_y0,
                "own_y1": own_y1,
                "width": width,
                "height": height,
                "raw": system,
            }
        )
    return bands


def _detection_image_size(
    dets_path: Path | None, cached_size: tuple[int, int] | None
) -> tuple[int, int] | None:
    if cached_size:
        return cached_size
    if dets_path is None:
        return None
    raster = detection_image(dets_path)
    if raster is None or not raster.is_file():
        return None
    from PIL import Image

    with Image.open(raster) as opened:
        return opened.size


def plan_system_strip_jobs(
    image_path: str | Path,
    page: int,
    layout: dict,
    staff_space: float,
    *,
    systems: Sequence[int] | None = None,
    multi_view: bool = False,
) -> list[dict]:
    """Plan non-overlapping system-strip crop jobs for one page using ``page_layout`` geometry."""
    wanted = {int(s) for s in systems} if systems else None
    sp = float(staff_space)
    jobs: list[dict] = []
    bands = _system_ownership_bands(layout)
    n_sys = len(bands)
    img_str = str(Path(image_path))
    for band in bands:
        sys_num = band["system"]
        if wanted is not None and sys_num not in wanted:
            continue
        idx = band["index"]
        pad_top = 8.0 * sp if idx == 0 else 6.0 * sp
        pad_bot = 8.0 * sp if idx == n_sys - 1 else 6.0 * sp
        cy0 = max(0, int(round(max(band["own_y0"], band["sys_top"] - pad_top))))
        cy1 = min(band["height"], int(round(min(band["own_y1"], band["sys_bot"] + pad_bot))))
        if cy1 <= cy0 + 32:
            cy0 = max(0, int(round(band["own_y0"])))
            cy1 = min(band["height"], int(round(band["own_y1"])))
        jobs.append(
            {
                "id": f"p{page:02d}:s{sys_num}:strip",
                "page": int(page),
                "system": sys_num,
                "variant": "system_strip",
                "image": img_str,
                "crop_box": [0, cy0, band["width"], cy1],
                "own_y0": band["own_y0"],
                "own_y1": band["own_y1"],
                "staff_space": sp,
            }
        )
        if multi_view:
            top_limit = 0.0 if idx == 0 else band["prev_bot"] + 1.0 * sp
            bot_limit = float(band["height"]) if idx == n_sys - 1 else band["next_top"] - 1.0 * sp
            cx0_tight = max(0, int(round(band["sys_x0"] - 2.0 * sp)))
            cx1_tight = min(band["width"], int(round(band["sys_x1"] + 2.0 * sp)))
            cy0_wide = max(0, int(round(max(top_limit, band["sys_top"] - 9.0 * sp))))
            cy1_wide = min(band["height"], int(round(min(bot_limit, band["sys_bot"] + 9.0 * sp))))
            if cy1_wide <= cy0_wide + 32:
                cy0_wide, cy1_wide = cy0, cy1
            jobs.append(
                {
                    "id": f"p{page:02d}:s{sys_num}:tight",
                    "page": int(page),
                    "system": sys_num,
                    "variant": "system_tight",
                    "image": img_str,
                    "crop_box": [cx0_tight, cy0_wide, cx1_tight, cy1_wide],
                    "own_y0": band["own_y0"],
                    "own_y1": band["own_y1"],
                    "staff_space": sp,
                }
            )
    return jobs


def plan_measure_perturbation_jobs(
    image_path: str | Path,
    page: int,
    layout: dict,
    measure: int,
    staff_space: float,
) -> list[dict]:
    """Plan 3 complementary crop views (``system_strip``, ``system_tight``, ``measure_window``) for a measure."""
    sp = float(staff_space)
    img_str = str(Path(image_path))
    bands = _system_ownership_bands(layout)
    n_sys = len(bands)

    target_band = None
    target_cell = None
    for band in bands:
        for cell in band["raw"].get("cells") or []:
            if cell.get("measure") is not None and int(cell["measure"]) == int(measure):
                target_band = band
                target_cell = cell
                break
        if target_cell is not None:
            break
    if target_band is None or target_cell is None:
        return []

    idx = target_band["index"]
    width = target_band["width"]
    height = target_band["height"]
    own_y0 = target_band["own_y0"]
    own_y1 = target_band["own_y1"]
    sys_x0 = target_band["sys_x0"]
    sys_x1 = target_band["sys_x1"]
    sys_top = target_band["sys_top"]
    sys_bot = target_band["sys_bot"]
    cell_box = [float(v) for v in target_cell["bbox_px"]]

    top_limit = 0.0 if idx == 0 else target_band["prev_bot"] + 1.0 * sp
    bot_limit = float(height) if idx == n_sys - 1 else target_band["next_top"] - 1.0 * sp

    strip_cy0 = max(0, int(round(max(top_limit, sys_top - 10.0 * sp))))
    strip_cy1 = min(height, int(round(min(bot_limit, sys_bot + 10.0 * sp))))
    if strip_cy1 <= strip_cy0 + 32:
        strip_cy0 = max(0, int(round(own_y0)))
        strip_cy1 = min(height, int(round(own_y1)))

    tight_cx0 = max(0, int(round(sys_x0 - 2.0 * sp)))
    tight_cx1 = min(width, int(round(sys_x1 + 2.0 * sp)))
    tight_cy0 = max(0, int(round(max(top_limit, sys_top - 8.0 * sp))))
    tight_cy1 = min(height, int(round(min(bot_limit, sys_bot + 10.0 * sp))))

    win_cx0 = max(0, int(round(cell_box[0] - 3.0 * sp)))
    win_cx1 = min(width, int(round(cell_box[2] + 3.0 * sp)))
    win_cy0 = max(0, int(round(max(top_limit, sys_top - 8.0 * sp))))
    win_cy1 = min(height, int(round(min(bot_limit, sys_bot + 10.0 * sp))))

    variants = (
        ("system_strip", [0, strip_cy0, width, strip_cy1]),
        ("system_tight", [tight_cx0, tight_cy0, tight_cx1, tight_cy1]),
        ("measure_window", [win_cx0, win_cy0, win_cx1, win_cy1]),
    )
    return [
        {
            "id": f"m{int(measure)}:p{int(page):02d}:{variant}",
            "page": int(page),
            "system": target_band["system"],
            "measure": int(measure),
            "variant": variant,
            "image": img_str,
            "crop_box": crop_box,
            "own_y0": own_y0,
            "own_y1": own_y1,
            "cell_box_px": cell_box,
            "staff_space": sp,
        }
        for variant, crop_box in variants
    ]


def filter_owned_detections(
    dets: Sequence[dict], own_y0: float, own_y1: float
) -> list[dict]:
    """Keep detections whose vertical center falls inside ``[own_y0, own_y1)``."""
    kept: list[dict] = []
    for item in dets:
        xyxy = item.get("xyxy") or ()
        if len(xyxy) < 4:
            continue
        cy = 0.5 * (float(xyxy[1]) + float(xyxy[3]))
        if own_y0 <= cy < own_y1:
            kept.append(item)
    return kept


def dedup_mark_detections(
    dets: Sequence[dict], *, iou_threshold: float = 0.40
) -> list[dict]:
    """Greedy NMS within the same mark family, keeping highest-confidence boxes."""
    ordered = sorted(dets, key=lambda item: -float(item.get("conf", 0.0)))
    kept: list[dict] = []
    for cand in ordered:
        fam = mark_family(cand.get("cls", ""))
        if fam is None:
            continue
        cbox = cand["xyxy"]
        if any(
            mark_family(prev.get("cls", "")) == fam and box_iou(prev["xyxy"], cbox) >= iou_threshold
            for prev in kept
        ):
            continue
        kept.append(cand)
    return kept


def _match_full_detection(
    strip_det: dict,
    full_marks: Sequence[dict],
    *,
    iou_threshold: float,
    center_radius_px: float,
) -> tuple[dict | None, float]:
    fam = mark_family(strip_det.get("cls", ""))
    sbox = strip_det["xyxy"]
    best: dict | None = None
    best_score = -1.0
    best_iou = 0.0
    for fdet in full_marks:
        ffam = mark_family(fdet.get("cls", ""))
        if ffam is None:
            continue
        fbox = fdet["xyxy"]
        iou = box_iou(sbox, fbox)
        dist = box_center_dist(sbox, fbox)
        matched = iou >= iou_threshold or dist <= center_radius_px
        if not matched and fam == "ottava" and ffam == "ottava":
            scy = 0.5 * (float(sbox[1]) + float(sbox[3]))
            fcy = 0.5 * (float(fbox[1]) + float(fbox[3]))
            if (
                _horizontal_overlap_ratio(sbox, fbox) >= 0.35
                and abs(scy - fcy) <= center_radius_px * 1.5
            ):
                matched = True
        if not matched:
            continue
        score = iou * 10.0 + (1.0 / (1.0 + dist)) + (0.2 if fam == ffam else 0.0)
        if score > best_score:
            best_score = score
            best = fdet
            best_iou = iou
    return best, best_iou


def diff_mark_detections(
    full_dets: Sequence[dict],
    strip_dets: Sequence[dict],
    *,
    families: Sequence[str] = DEFAULT_FAMILIES,
    min_conf: float | None = None,
    iou_threshold: float = 0.20,
    center_radius_px: float = 30.0,
) -> dict:
    """Compare system-strip mark detections against full-page detections."""
    allowed = set(families)
    full_marks = [d for d in full_dets if mark_family(d.get("cls", "")) in allowed]
    strip_marks = dedup_mark_detections(
        [d for d in strip_dets if mark_family(d.get("cls", "")) in allowed]
    )

    missed: list[dict] = []
    reclassified: list[dict] = []
    for sdet in strip_marks:
        sconf = float(sdet.get("conf", 0.0))
        fam = mark_family(sdet["cls"])
        if sconf < _threshold_for(fam, min_conf):
            continue
        matched, iou = _match_full_detection(
            sdet,
            full_marks,
            iou_threshold=iou_threshold,
            center_radius_px=center_radius_px,
        )
        if matched is None:
            missed.append(
                {
                    "kind": "missed",
                    "family": fam,
                    "cls": sdet["cls"],
                    "conf": round(sconf, 3),
                    "xyxy": [round(float(v), 1) for v in sdet["xyxy"]],
                }
            )
        elif matched.get("cls") != sdet.get("cls"):
            reclassified.append(
                {
                    "kind": "reclassified",
                    "family": fam,
                    "full_cls": matched.get("cls"),
                    "full_conf": round(float(matched.get("conf", 0.0)), 3),
                    "strip_cls": sdet["cls"],
                    "strip_conf": round(sconf, 3),
                    "iou": round(float(iou), 3),
                    "xyxy": [round(float(v), 1) for v in sdet["xyxy"]],
                    "full_xyxy": [round(float(v), 1) for v in matched["xyxy"]],
                }
            )
    return {"missed": missed, "reclassified": reclassified}


def _overlaps_score_span(
    start_measure: int | None,
    end_measure: int | None,
    staff: int | None,
    span: dict,
) -> bool:
    if start_measure is None or end_measure is None:
        return False
    span_start = span.get("start_measure")
    span_end = span.get("end_measure", span_start)
    if span_start is None:
        return False
    if not (int(span_start) <= int(end_measure) and int(span_end) >= int(start_measure)):
        return False
    span_staff = span.get("staff")
    if staff is not None and span_staff is not None and int(staff) != int(span_staff):
        return False
    return True


def anchor_finding(
    finding: dict,
    layout: dict,
    page: int,
    *,
    score_spans: Sequence[dict] = (),
) -> dict:
    """Place a finding's pixel bbox onto ``page_layout`` measures/staff/beats."""
    x0, y0, x1, y1 = (float(v) for v in finding["xyxy"])
    cy = 0.5 * (y0 + y1)
    factor = px_per_pt(layout["dpi"])
    bbox_pt = [round(v / factor, 1) for v in (x0, y0, x1, y1)]

    start_loc = locate(x0, cy, layout, bbox_space="image-px")
    end_loc = locate(x1, cy, layout, bbox_space="image-px", box_right=x1)

    trusted = layout.get("count_ok") is not False
    start_measure = start_loc.get("measure") if trusted else None
    end_measure = end_loc.get("measure") if trusted else None
    if end_measure is None and trusted:
        end_measure = start_measure

    staff_pos = start_loc.get("staff_position")
    pos_text = str(staff_pos or "").lower()
    side = "above" if pos_text.startswith("above") else "below" if pos_text.startswith("below") else None
    staff = start_loc.get("staff")

    anchored = {
        **finding,
        "page": int(page),
        "bbox_pt": bbox_pt,
        "system": start_loc.get("system"),
        "staff": int(staff) if str(staff).isdigit() else None,
        "staff_position": staff_pos,
        "side": side,
        "start_measure": int(start_measure) if start_measure is not None else None,
        "start_beat": start_loc.get("beat_estimate"),
        "start_metre": start_loc.get("metre_quarters"),
        "end_measure": int(end_measure) if end_measure is not None else None,
        "end_beat": end_loc.get("beat_estimate"),
        "end_metre": end_loc.get("metre_quarters"),
    }
    if not trusted:
        anchored["cell_trust"] = "unverified"
        if start_loc.get("measure") is not None:
            anchored["unverified_start_measure"] = int(start_loc["measure"])
        if end_loc.get("measure") is not None:
            anchored["unverified_end_measure"] = int(end_loc["measure"])

    if anchored.get("family") == "ottava":
        cls_name = anchored.get("cls") or anchored.get("strip_cls") or ""
        anchored["subtype"] = ottava_subtype(cls_name, side)
        covering = [
            span
            for span in score_spans
            if _overlaps_score_span(
                anchored.get("start_measure"),
                anchored.get("end_measure"),
                anchored.get("staff"),
                span,
            )
        ]
        anchored["covered"] = bool(covering)
        anchored["score_spans"] = [
            {
                "subtype": span.get("subtype"),
                "staff": span.get("staff"),
                "start_measure": span.get("start_measure"),
                "end_measure": span.get("end_measure"),
            }
            for span in covering
        ]
    return anchored


def run_worker_jobs(
    jobs: Sequence[dict],
    *,
    omr_python: str,
    repo: str | Path,
    detector: str = "28m",
    device: str | None = None,
    conf: float = 0.05,
) -> dict[str, dict]:
    """Execute crop jobs in ``omr_python`` via :mod:`scorepipe.omr_hooks.rescan_worker`."""
    if not jobs:
        return {}
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise RuntimeError(f"copisteria repository not found: {repo_path}")
    check_copisteria_import(omr_python)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        job_path = tmp_dir / "rescan_job.json"
        out_path = tmp_dir / "rescan_out.json"
        payload = {
            "detector": detector,
            "device": device,
            "conf": float(conf),
            "jobs": list(jobs),
        }
        job_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        command = [
            omr_python,
            str(WORKER_SCRIPT),
            "--job",
            str(job_path),
            "--out",
            str(out_path),
        ]
        completed = run_tool(
            command,
            timeout=OMR_TIMEOUT,
            what="copisteria rescan worker",
            cwd=repo_path,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(
                f"rescan worker failed ({completed.returncode}): {detail[:600]}"
            )
        if not out_path.is_file():
            raise RuntimeError("rescan worker finished without writing output JSON")
        result_payload = json.loads(out_path.read_text(encoding="utf-8"))
        return dict(result_payload.get("results") or {})


def probe_pages(
    *,
    image: str | Path | None = None,
    pages_dir: str | Path | None = None,
    page: int | None = None,
    dets: str | Path | None = None,
    dets_dir: str | Path | None = None,
    musicxml: str | Path | None = None,
    musicxml_dir: str | Path | None = None,
    systems: Sequence[int] | None = None,
    families: Sequence[str] = DEFAULT_FAMILIES,
    min_conf: float | None = None,
    multi_view: bool = False,
    printed_offset: int = 0,
    dpi: float | None = None,
    omr_python: str | None = None,
    repo: str | Path | None = None,
    detector: str = "28m",
    device: str | None = None,
    runner: Callable[[Sequence[dict]], dict[str, dict]] | None = None,
) -> dict:
    """Run system-strip re-detection on one or more pages and return anchored findings."""
    if image is not None:
        img_path = Path(image)
        if not img_path.is_file():
            raise FileNotFoundError(f"page image not found: {img_path}")
        target_pages = {int(page or 1): img_path}
    elif pages_dir is not None:
        discovered = discover_page_images(pages_dir)
        if not discovered:
            raise RuntimeError(f"no page images found in {pages_dir}")
        if page is not None:
            if int(page) not in discovered:
                raise RuntimeError(f"page {page} image not found in {pages_dir}")
            target_pages = {int(page): discovered[int(page)]}
        else:
            target_pages = discovered
    else:
        raise ValueError("probe_pages requires image or pages_dir")

    dets_paths = discover_detection_paths(dets_dir) if dets_dir else {}
    det_sizes = discover_detection_image_sizes(dets_dir) if dets_dir else {}
    ranges = page_measure_ranges(musicxml_dir) if musicxml_dir else None
    spans = score_octave_spans(musicxml) if musicxml else []
    musicxml_sha = (
        sha256_file(musicxml) if musicxml is not None and Path(musicxml).is_file() else None
    )

    page_contexts: dict[int, dict] = {}
    all_jobs: list[dict] = []

    for p_num, img_path in sorted(target_pages.items()):
        layout = build_layout(
            img_path,
            page=p_num,
            dets_dir=dets_dir,
            musicxml_dir=musicxml_dir,
            dpi=dpi,
            printed_offset=printed_offset,
            ranges=ranges,
        )
        layout["page"] = p_num
        dets_path = Path(dets) if (dets and image is not None) else dets_paths.get(p_num)
        raw_dets = load_detections(dets_path) if dets_path and Path(dets_path).is_file() else []
        det_size = _detection_image_size(dets_path, det_sizes.get(p_num))
        full_dets = scale_detections_to_page(
            raw_dets,
            det_size,
            int(layout["width_px"]),
            int(layout["height_px"]),
        )
        sp = estimate_staff_space(full_dets, layout)
        jobs = plan_system_strip_jobs(
            img_path, p_num, layout, sp, systems=systems, multi_view=multi_view
        )
        all_jobs.extend(jobs)
        page_contexts[p_num] = {
            "page": p_num,
            "image": str(img_path),
            "dets_path": str(dets_path) if dets_path else None,
            "layout": layout,
            "full_dets": full_dets,
            "staff_space": sp,
            "jobs": jobs,
        }

    if runner is None:
        if not omr_python or not repo:
            raise ValueError("omr_python and repo are required when runner is not provided")
        worker_results = run_worker_jobs(
            all_jobs,
            omr_python=omr_python,
            repo=repo,
            detector=detector,
            device=device,
        )
    else:
        worker_results = runner(all_jobs)

    page_summaries: list[dict] = []
    all_findings: list[dict] = []
    systems_scanned = 0

    for p_num in sorted(page_contexts):
        ctx = page_contexts[p_num]
        layout = ctx["layout"]
        full_dets = ctx["full_dets"]
        jobs = ctx["jobs"]
        page_findings: list[dict] = []

        jobs_by_sys: dict[int, list[dict]] = {}
        for job in jobs:
            jobs_by_sys.setdefault(int(job["system"]), []).append(job)

        for sys_num, sys_jobs in sorted(jobs_by_sys.items()):
            systems_scanned += 1
            first_job = sys_jobs[0]
            combined_strip: list[dict] = []
            imgszs: list[int] = []
            variants: list[str] = []
            for job in sys_jobs:
                res = worker_results.get(job["id"]) or {}
                if res.get("imgsz") is not None:
                    imgszs.append(int(res["imgsz"]))
                variants.append(str(job.get("variant") or "system_strip"))
                owned = filter_owned_detections(
                    res.get("dets") or [], job["own_y0"], job["own_y1"]
                )
                combined_strip.extend(owned)
            band_full_dets = filter_owned_detections(
                full_dets, first_job["own_y0"], first_job["own_y1"]
            )
            diff = diff_mark_detections(
                band_full_dets,
                combined_strip,
                families=families,
                min_conf=min_conf,
            )
            for item in diff["missed"] + diff["reclassified"]:
                anchored = anchor_finding(item, layout, p_num, score_spans=spans)
                if anchored.get("system") is None:
                    anchored["system"] = sys_num
                anchored["job_id"] = first_job["id"]
                anchored["imgsz"] = imgszs[0] if imgszs else None
                if multi_view:
                    anchored["variants"] = variants
                page_findings.append(anchored)

        all_findings.extend(page_findings)
        page_summaries.append(
            {
                "page": p_num,
                "image": ctx["image"],
                "dets": ctx["dets_path"],
                "staff_space": round(ctx["staff_space"], 2),
                "layout_ok": layout.get("count_ok") is not False,
                "systems_scanned": len(jobs_by_sys),
                "findings": len(page_findings),
            }
        )

    missed_count = sum(1 for f in all_findings if f["kind"] == "missed")
    reclassified_count = sum(1 for f in all_findings if f["kind"] == "reclassified")
    uncovered_ottava = sum(
        1
        for f in all_findings
        if f["kind"] == "missed" and f.get("family") == "ottava" and f.get("covered") is False
    )

    report = {
        "schema": "scorepipe-rescan-probe/v1",
        "detector": detector,
        "families": list(families),
        "min_conf": float(min_conf) if min_conf is not None else dict(DEFAULT_FAMILY_MIN_CONF),
        "multi_view": bool(multi_view),
        "pages": page_summaries,
        "findings": all_findings,
        "summary": {
            "pages_scanned": len(page_summaries),
            "systems_scanned": systems_scanned,
            "missed_count": missed_count,
            "reclassified_count": reclassified_count,
            "uncovered_ottava_count": uncovered_ottava,
        },
    }
    if musicxml_sha:
        report["musicxml_sha256"] = musicxml_sha
    return report


def _extract_cell_marks(
    dets: Sequence[dict],
    cell_box_px: Sequence[float],
    own_y0: float,
    own_y1: float,
    sp: float,
    families: Sequence[str],
    min_conf: float,
    factor: float,
) -> list[dict]:
    allowed = set(families)
    hx0 = float(cell_box_px[0]) - sp
    hx1 = float(cell_box_px[2]) + sp
    marks: list[dict] = []
    for item in filter_owned_detections(dets, own_y0, own_y1):
        fam = mark_family(item.get("cls", ""))
        if fam not in allowed:
            continue
        conf = float(item.get("conf", 0.0))
        if conf < min_conf:
            continue
        x0, y0, x1, y1 = (float(v) for v in item["xyxy"])
        if x1 < hx0 or x0 > hx1:
            continue
        marks.append(
            {
                "family": fam,
                "cls": item["cls"],
                "conf": round(conf, 3),
                "xyxy": [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)],
                "bbox_pt": [round(v / factor, 1) for v in (x0, y0, x1, y1)],
            }
        )
    return dedup_mark_detections(marks)


def _group_consensus_marks(views: Sequence[dict], total_views: int) -> list[dict]:
    groups: list[dict] = []
    for view in views:
        variant = view["variant"]
        for mark in view["marks"]:
            matched = None
            for grp in groups:
                if grp["cls"] == mark["cls"] and (
                    box_iou(grp["xyxy"], mark["xyxy"]) >= 0.25
                    or box_center_dist(grp["xyxy"], mark["xyxy"]) <= 28.0
                ):
                    matched = grp
                    break
            if matched is None:
                groups.append(
                    {
                        "cls": mark["cls"],
                        "family": mark["family"],
                        "views_seen": [variant],
                        "max_conf": mark["conf"],
                        "xyxy": mark["xyxy"],
                        "bbox_pt": mark["bbox_pt"],
                    }
                )
            else:
                if variant not in matched["views_seen"]:
                    matched["views_seen"].append(variant)
                if mark["conf"] > matched["max_conf"]:
                    matched["max_conf"] = mark["conf"]
                    matched["xyxy"] = mark["xyxy"]
                    matched["bbox_pt"] = mark["bbox_pt"]
    out: list[dict] = []
    for grp in groups:
        out.append(
            {
                "cls": grp["cls"],
                "family": grp["family"],
                "views_seen": grp["views_seen"],
                "view_count": len(grp["views_seen"]),
                "total_views": total_views,
                "max_conf": grp["max_conf"],
                "bbox_pt": grp["bbox_pt"],
            }
        )
    out.sort(key=lambda item: (-item["view_count"], -item["max_conf"], item["cls"]))
    return out


def probe_measures(
    flagged_measures: Sequence[dict],
    *,
    page_layouts: dict[int, dict],
    page_images: dict[int, Path],
    dets_by_page: dict[int, list[dict]] | None = None,
    families: Sequence[str] = DEFAULT_FAMILIES,
    min_conf: float = 0.15,
    omr_python: str | None = None,
    repo: str | Path | None = None,
    detector: str = "28m",
    device: str | None = None,
    runner: Callable[[Sequence[dict]], dict[str, dict]] | None = None,
) -> dict[int, dict]:
    """Run 3-view perturbation re-detection for flagged measures (for ``triage --rescan``)."""
    dets_map = dets_by_page or {}
    all_jobs: list[dict] = []
    measure_meta: dict[int, dict] = {}

    for item in flagged_measures:
        m = int(item["measure"])
        p = item.get("page")
        if p is None:
            continue
        p = int(p)
        layout = page_layouts.get(p)
        img_path = page_images.get(p)
        if layout is None or img_path is None:
            continue
        full_dets = dets_map.get(p) or []
        sp = estimate_staff_space(full_dets, layout)
        jobs = plan_measure_perturbation_jobs(img_path, p, layout, m, sp)
        if not jobs:
            continue
        all_jobs.extend(jobs)
        measure_meta[m] = {
            "page": p,
            "layout": layout,
            "full_dets": full_dets,
            "staff_space": sp,
            "jobs": jobs,
        }

    if not all_jobs:
        return {}

    if runner is None:
        if not omr_python or not repo:
            raise ValueError("omr_python and repo are required when runner is not provided")
        worker_results = run_worker_jobs(
            all_jobs,
            omr_python=omr_python,
            repo=repo,
            detector=detector,
            device=device,
        )
    else:
        worker_results = runner(all_jobs)

    out: dict[int, dict] = {}
    for m, meta in measure_meta.items():
        layout = meta["layout"]
        sp = meta["staff_space"]
        factor = px_per_pt(layout["dpi"])
        jobs = meta["jobs"]
        first = jobs[0]
        full_marks = _extract_cell_marks(
            meta["full_dets"],
            first["cell_box_px"],
            first["own_y0"],
            first["own_y1"],
            sp,
            families,
            min_conf,
            factor,
        )
        views: list[dict] = []
        disagreements: list[dict] = []
        seen_disagreements: set[tuple[str, str, str | None]] = set()
        for job in jobs:
            res = worker_results.get(job["id"]) or {}
            vmarks = _extract_cell_marks(
                res.get("dets") or [],
                job["cell_box_px"],
                job["own_y0"],
                job["own_y1"],
                sp,
                families,
                min_conf,
                factor,
            )
            views.append(
                {
                    "variant": job["variant"],
                    "crop_box": res.get("crop_box") or job["crop_box"],
                    "imgsz": res.get("imgsz"),
                    "marks": vmarks,
                }
            )
            diff = diff_mark_detections(
                full_marks,
                vmarks,
                families=families,
                min_conf=min_conf,
            )
            for item in diff["missed"]:
                key = ("missed", item["cls"], job["variant"])
                if key not in seen_disagreements:
                    seen_disagreements.add(key)
                    disagreements.append({**item, "variant": job["variant"]})
            for item in diff["reclassified"]:
                key = ("reclassified", item["strip_cls"], job["variant"])
                if key not in seen_disagreements:
                    seen_disagreements.add(key)
                    disagreements.append({**item, "variant": job["variant"]})

        out[m] = {
            "detector": detector,
            "views": views,
            "full_page_marks": full_marks,
            "consensus_marks": _group_consensus_marks(views, len(views)),
            "disagreements": disagreements,
        }
    return out


def _snap_beat(beat: float | None, *, start: bool, at_system_head: bool = False) -> float:
    if beat is None:
        return 0.0
    value = float(beat)
    if start and at_system_head and value <= START_SNAP_BEAT:
        return 0.0
    return round(round(value / BEAT_GRID) * BEAT_GRID, 3)


def propose_rescan_patches(report: dict) -> dict:
    """Convert uncovered missed ``ottava`` findings into draft ``ottava`` patches (proposed only)."""
    patches: list[dict] = []
    skipped: list[dict] = []

    for finding in report.get("findings") or []:
        if finding.get("kind") != "missed" or finding.get("family") != "ottava":
            continue
        if finding.get("covered") is True:
            continue
        start_m = finding.get("start_measure")
        end_m = finding.get("end_measure")
        if start_m is None or end_m is None:
            skipped.append(
                {
                    "page": finding.get("page"),
                    "system": finding.get("system"),
                    "cls": finding.get("cls"),
                    "conf": finding.get("conf"),
                    "bbox": finding.get("bbox_pt"),
                    "reason": "page layout withheld measure numbers (layout count mismatch)",
                }
            )
            continue

        start_m = int(start_m)
        end_m = int(end_m)
        if end_m < start_m:
            start_m, end_m = end_m, start_m
        start_len = float(finding.get("start_metre") or 4.0)
        end_len = float(finding.get("end_metre") or start_len)
        start_beat = max(0.0, min(round(start_len, 3), _snap_beat(finding.get("start_beat"), start=True)))
        end_beat = max(0.0, min(round(end_len, 3), _snap_beat(finding.get("end_beat"), start=False)))
        if end_m == start_m:
            bar_len = round(end_len, 3)
            if start_beat >= bar_len:
                start_beat = max(0.0, round(bar_len - 0.5, 3))
            if end_beat <= start_beat:
                end_beat = min(bar_len, round(start_beat + 1.0, 3))

        staff = finding.get("staff")
        staff_num = int(staff) if isinstance(staff, int) and staff >= 1 else 1
        subtype = finding.get("subtype") or ottava_subtype(
            finding.get("cls") or "", finding.get("side")
        )
        conf = float(finding.get("conf") or 0.5)
        patches.append(
            {
                "op": "ottava",
                "subtype": subtype,
                "staff": staff_num,
                "shift_pitch": True,
                "start": {"measure": start_m, "beat": start_beat},
                "end": {"measure": end_m, "beat": end_beat},
                "page": int(finding["page"]),
                "bbox": list(finding.get("bbox_pt") or [0.0, 0.0, 0.0, 0.0]),
                "bbox_space": "pdf-points",
                "evidence": (
                    f"system-strip rescan ({report.get('detector', '28m')}) detected "
                    f"{finding.get('cls')} (conf={conf:.3f}) on p{int(finding['page']):02d} "
                    f"system {finding.get('system')}, absent from full-page detections and score XML"
                ),
                "confidence": round(min(1.0, max(0.0, conf)), 3),
            }
        )

    envelope = {
        "schema": "scorepipe-rescan-patches/v1",
        "detector": report.get("detector"),
        "patches": patches,
        "skipped": skipped,
    }
    if report.get("musicxml_sha256"):
        envelope["musicxml_sha256"] = report["musicxml_sha256"]
    return envelope


def format_rescan_report(report: dict) -> str:
    """Render a concise human-readable summary of ``probe_pages`` output."""
    summary = report.get("summary") or {}
    lines = [
        f"rescan ({report.get('detector', '28m')}): "
        f"{summary.get('pages_scanned', 0)} page(s), "
        f"{summary.get('systems_scanned', 0)} system(s) scanned; "
        f"{summary.get('missed_count', 0)} missed, "
        f"{summary.get('reclassified_count', 0)} reclassified "
        f"({summary.get('uncovered_ottava_count', 0)} uncovered ottava)"
    ]
    for finding in report.get("findings") or []:
        sm = finding.get("start_measure")
        em = finding.get("end_measure")
        if sm is not None:
            where = f"m{sm}" if em in (None, sm) else f"m{sm}-m{em}"
        else:
            where = "m?"
        page_str = f"p{int(finding['page']):02d} s{finding.get('system') or '?'}"
        if finding["kind"] == "missed":
            extra = ""
            if finding.get("family") == "ottava":
                extra = f" [{finding.get('subtype')}, {'covered' if finding.get('covered') else 'UNCOVERED'}]"
            lines.append(
                f"  [missed]       {page_str} {where:10s} {finding.get('cls')} "
                f"conf={finding.get('conf'):.3f}{extra}"
            )
        else:
            lines.append(
                f"  [reclassified] {page_str} {where:10s} "
                f"{finding.get('full_cls')}({finding.get('full_conf'):.3f}) -> "
                f"{finding.get('strip_cls')}({finding.get('strip_conf'):.3f})"
            )
    for page in report.get("pages") or []:
        if page.get("layout_ok") is False:
            lines.append(f"  p{int(page['page']):02d}: measure numbers withheld (layout count mismatch)")
    return "\n".join(lines) + "\n"
