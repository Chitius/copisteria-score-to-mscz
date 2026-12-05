"""Standalone worker executed by ``omr_python`` to run ``copisteria.detect.Detector`` on crops.

Strictly read-only with respect to input page images and source directories.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path


def _ensure_repo_on_sys_path() -> None:
    """Append the repository root so ``scorepipe`` stays behind ``copisteria`` on ``sys.path``."""
    repo_root = str(Path(__file__).resolve().parents[2])
    normalized = os.path.normcase(os.path.abspath(repo_root))
    if not any(
        os.path.normcase(os.path.abspath(entry or ".")) == normalized for entry in sys.path
    ):
        sys.path.append(repo_root)


def _clamp_crop_box(raw_box: list[float] | tuple[float, ...], width: int, height: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = (int(round(float(v))) for v in raw_box[:4])
    cx0 = max(0, min(width, x0))
    cy0 = max(0, min(height, y0))
    cx1 = max(0, min(width, x1))
    cy1 = max(0, min(height, y1))
    return cx0, cy0, cx1, cy1


def _project_detections(crop_dets: list[dict], cx0: int, cy0: int) -> list[dict]:
    projected: list[dict] = []
    for det in crop_dets:
        x0, y0, x1, y1 = (float(v) for v in det["xyxy"])
        gx0 = round(x0 + cx0, 1)
        gy0 = round(y0 + cy0, 1)
        gx1 = round(x1 + cx0, 1)
        gy1 = round(y1 + cy0, 1)
        item = copy.deepcopy(det)
        item["xyxy"] = [gx0, gy0, gx1, gy1]
        item["bbox"] = [gx0, gy0, round(gx1 - gx0, 1), round(gy1 - gy0, 1)]
        projected.append(item)
    return projected


def run_jobs(
    payload: dict,
    *,
    detector_override: str | None = None,
    device_override: str | None = None,
) -> dict:
    """Run ``Detector`` on all crop jobs in ``payload`` and project coordinates back to page pixels."""
    _ensure_repo_on_sys_path()
    detector_name = str(detector_override or payload.get("detector") or "28m")
    os.environ["COPISTERIA_DETECTOR"] = detector_name
    device = device_override or payload.get("device") or None
    conf = float(payload.get("conf", 0.05))

    from PIL import Image
    from copisteria.detect import Detector, imgsz_for

    det = Detector(device=device)
    image_cache: dict[str, Image.Image] = {}
    results: dict[str, dict] = {}

    try:
        for job in payload.get("jobs") or []:
            job_id = str(job["id"])
            img_path = str(Path(job["image"]).resolve())
            im = image_cache.get(img_path)
            if im is None:
                im = Image.open(img_path).convert("L")
                image_cache[img_path] = im

            cx0, cy0, cx1, cy1 = _clamp_crop_box(job["crop_box"], im.width, im.height)
            if cx1 - cx0 < 32 or cy1 - cy0 < 32:
                results[job_id] = {
                    "imgsz": None,
                    "scale": None,
                    "crop_box": [cx0, cy0, cx1, cy1],
                    "dets": [],
                }
                continue

            crop = im.crop((cx0, cy0, cx1, cy1))
            explicit_imgsz = job.get("imgsz")
            if explicit_imgsz is not None:
                imgsz = int(explicit_imgsz)
            else:
                staff_space = float(job.get("staff_space") or 20.0)
                imgsz = imgsz_for(staff_space, max(crop.width, crop.height))
            arr, scale = det.prepare(crop, imgsz)
            raw_dets = det.run_array(arr, scale, conf=conf)
            results[job_id] = {
                "imgsz": imgsz,
                "scale": round(float(scale), 6),
                "crop_box": [cx0, cy0, cx1, cy1],
                "dets": _project_detections(raw_dets, cx0, cy0),
            }
    finally:
        for im in image_cache.values():
            im.close()

    return {
        "schema": "scorepipe-rescan-worker/v1",
        "detector": detector_name,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run copisteria Detector on cropped page regions.")
    parser.add_argument("--job", required=True, help="Input job JSON path")
    parser.add_argument("--out", required=True, help="Output result JSON path")
    parser.add_argument("--detector", help="Optional detector override (e.g. 28m, 2m)")
    parser.add_argument("--device", help="Optional device override (e.g. cpu, cuda)")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.job).read_text(encoding="utf-8"))
    output = run_jobs(
        payload,
        detector_override=args.detector,
        device_override=args.device,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
