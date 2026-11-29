from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.agent_facts import validate_agent_facts_bboxes
from scorepipe.bbox_probe import ink_bbox, scan_ink_columns
from scorepipe.notation_patches import validate_patch_bboxes

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"
AGENT_FACTS = ROOT / "scripts" / "agent_facts.py"


class PageProbeAndBboxValidationTest(unittest.TestCase):
    def _make_synthetic_page(self, dir_path: Path) -> tuple[Path, Path]:
        # 150 DPI page: 100 PDF pt = 208.33 px; make 600x400 PDF pt -> 1250x833 px
        img_path = dir_path / "page-1.png"
        im = Image.new("RGB", (1250, 833), "white")
        draw = ImageDraw.Draw(im)
        # Draw dark ink at PDF x=100..130, y=200..230 -> px ~ 208..271, 417..479
        scale = 150.0 / 72.0
        draw.rectangle(
            [round(100 * scale), round(200 * scale), round(130 * scale), round(230 * scale)],
            fill="black",
        )
        im.save(img_path)

        dets_path = dir_path / "score_p01.dets_v7_1792.json"
        dets = [
            {"cls": "barLine", "xyxy": [90, 180, 92, 240], "conf": 0.95},
            {"cls": "noteheadBlack", "xyxy": [105, 205, 125, 225], "conf": 0.92},
        ]
        dets_path.write_text(json.dumps(dets), encoding="utf-8")
        return img_path, dets_path

    def test_ink_columns_and_ink_bbox_locate_drawn_glyph(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_path, _ = self._make_synthetic_page(Path(tmp))
            runs = scan_ink_columns(img_path, [80, 190, 200, 240])
            self.assertEqual(len(runs), 1)
            self.assertAlmostEqual(runs[0]["x0"], 100.0, delta=1.5)
            self.assertAlmostEqual(runs[0]["x1"], 130.0, delta=1.5)
            found = ink_bbox(img_path, [80, 190, 200, 240])
            self.assertIsNotNone(found)
            self.assertAlmostEqual(found["bbox"][0], 100.0, delta=1.5)
            self.assertAlmostEqual(found["bbox"][2], 130.0, delta=1.5)

    def test_page_probe_cli_subcommands_run_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            img_path, dets_path = self._make_synthetic_page(work)
            crop_out = work / "crop.png"
            ruler_out = work / "ruler.png"
            ann_out = work / "ann.png"
            stack_out = work / "stack.png"

            for cmd in (
                [sys.executable, str(PAGE_PROBE), "crop", "--image", str(img_path), "--bbox", "90", "190", "140", "240", "-o", str(crop_out)],
                [sys.executable, str(PAGE_PROBE), "ruler", "--image", str(img_path), "--bbox", "80", "190", "160", "240", "-o", str(ruler_out)],
                [sys.executable, str(PAGE_PROBE), "columns", "--image", str(img_path), "--bbox", "80", "190", "160", "240", "--json"],
                [sys.executable, str(PAGE_PROBE), "ink-bbox", "--image", str(img_path), "--bbox", "80", "190", "160", "240", "--json"],
                [sys.executable, str(PAGE_PROBE), "notes", "--dets", str(dets_path), "--y0", "190", "--y1", "240", "--json"],
                [sys.executable, str(PAGE_PROBE), "annotate", "--image", str(img_path), "--dets", str(dets_path), "--bbox", "80", "180", "160", "250", "-o", str(ann_out)],
                [sys.executable, str(PAGE_PROBE), "stack", "--src-image", str(img_path), "--src-bbox", "80", "190", "160", "240", "--dst-image", str(img_path), "--dst-bbox", "80", "190", "160", "240", "-o", str(stack_out)],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            for out in (crop_out, ruler_out, ann_out, stack_out):
                self.assertTrue(out.is_file())

    def test_bbox_validation_warns_on_blank_and_out_of_bounds_boxes(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            img_path, dets_path = self._make_synthetic_page(work)
            dets = json.loads(dets_path.read_text(encoding="utf-8"))
            page_images = {1: img_path}
            detections = {1: dets}

            good_facts = {
                "producer": {"name": "agent-visual", "pages": [1]},
                "marks": [{"measure": 1, "text": "mf", "page": 1, "bbox": [98, 198, 132, 232], "evidence": "mf"}],
            }
            self.assertEqual(
                validate_agent_facts_bboxes(good_facts, page_images=page_images, detections=detections),
                [],
            )

            blank_facts = {
                "producer": {"name": "agent-visual", "pages": [1]},
                "marks": [{"measure": 1, "text": "mf", "page": 1, "bbox": [300, 300, 340, 340], "evidence": "blank"}],
            }
            warnings = validate_agent_facts_bboxes(blank_facts, page_images=page_images, detections=detections)
            self.assertTrue(any("contains no ink" in w for w in warnings))

            bad_patch = {
                "patches": [
                    {
                        "op": "ottava",
                        "subtype": "8vb",
                        "staff": 2,
                        "start": {"measure": 1, "beat": 0},
                        "end": {"measure": 1, "beat": 0},
                        "page": 1,
                        "bbox": [900, 900, 950, 950],
                        "evidence": "off page",
                    }
                ]
            }
            p_warnings = validate_patch_bboxes(bad_patch, page_images=page_images, detections=detections)
            self.assertTrue(any("outside image bounds" in w for w in p_warnings))

            facts_json = work / "agent-page01.json"
            facts_json.write_text(json.dumps(blank_facts), encoding="utf-8")
            strict = subprocess.run(
                [sys.executable, str(AGENT_FACTS), "validate", "--facts", str(facts_json), "--strict-bbox"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(strict.returncode, 1)
            self.assertIn("contains no ink", strict.stdout)


if __name__ == "__main__":
    unittest.main()
