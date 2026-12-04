from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.agent_facts import validate_agent_facts_bboxes
from scorepipe.bbox_probe import discover_detections, ink_bbox, render_grid, scan_ink_columns
from scorepipe.notation_patches import validate_patch_bboxes
from scorepipe.review_excerpt import sha256_file

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"
AGENT_FACTS = ROOT / "scripts" / "agent_facts.py"
NOTATION_PATCHES = ROOT / "scripts" / "notation_patches.py"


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
            grid_full_out = work / "grid_full.png"
            grid_crop_out = work / "grid_crop.png"
            ann_out = work / "ann.png"
            stack_out = work / "stack.png"
            stack_px_out = work / "stack_px.png"

            for cmd in (
                [sys.executable, str(PAGE_PROBE), "crop", "--image", str(img_path), "--bbox", "90", "190", "140", "240", "-o", str(crop_out)],
                [sys.executable, str(PAGE_PROBE), "ruler", "--image", str(img_path), "--bbox", "80", "190", "160", "240", "-o", str(ruler_out)],
                [sys.executable, str(PAGE_PROBE), "grid", "--image", str(img_path), "--step", "100", "-o", str(grid_full_out)],
                [sys.executable, str(PAGE_PROBE), "grid", "--image", str(img_path), "--bbox-space", "image-px", "--bbox", "200", "400", "400", "600", "--step", "50", "-o", str(grid_crop_out)],
                [sys.executable, str(PAGE_PROBE), "columns", "--image", str(img_path), "--bbox", "80", "190", "160", "240", "--json"],
                [sys.executable, str(PAGE_PROBE), "ink-bbox", "--image", str(img_path), "--bbox", "80", "190", "160", "240", "--json"],
                [sys.executable, str(PAGE_PROBE), "notes", "--dets", str(dets_path), "--y0", "190", "--y1", "240", "--json"],
                [sys.executable, str(PAGE_PROBE), "annotate", "--image", str(img_path), "--dets", str(dets_path), "--bbox", "80", "180", "160", "250", "-o", str(ann_out)],
                [sys.executable, str(PAGE_PROBE), "stack", "--src-image", str(img_path), "--src-bbox", "80", "190", "160", "240", "--dst-image", str(img_path), "--dst-bbox", "80", "190", "160", "240", "-o", str(stack_out)],
                [sys.executable, str(PAGE_PROBE), "stack", "--src-image", str(img_path), "--src-bbox", "200", "400", "400", "600", "--src-bbox-space", "image-px", "--dst-image", str(img_path), "--dst-bbox", "200", "400", "400", "600", "--dst-bbox-space", "image-px", "-o", str(stack_px_out)],
            ):
                res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, res.stderr)

            for out in (crop_out, ruler_out, grid_full_out, grid_crop_out, ann_out, stack_out, stack_px_out):
                self.assertTrue(out.is_file())

            full_grid_img = render_grid(img_path, step=100)
            self.assertEqual(full_grid_img.size, (1250 + 60, 833 + 40))
            crop_grid_img = render_grid(img_path, [200, 400, 400, 600], bbox_space="image-px", step=50)
            self.assertEqual(crop_grid_img.size, (200 + 60, 200 + 40))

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

    def test_discover_detections_supports_both_dets_naming_schemes(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "score_p01.dets.json").write_text(
                json.dumps([{"cls": "noteheadBlack", "xyxy": [10, 10, 20, 20]}]),
                encoding="utf-8",
            )
            (work / "score_p02.dets_v7_1792.json").write_text(
                json.dumps([{"cls": "barLine", "xyxy": [30, 10, 32, 80]}]),
                encoding="utf-8",
            )
            found = discover_detections(work)
            self.assertEqual(sorted(found), [1, 2])
            self.assertEqual(found[1][0]["cls"], "noteheadBlack")
            self.assertEqual(found[2][0]["cls"], "barLine")

    def test_bbox_alignment_scales_detection_image_pixels_against_150dpi_pdf_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # 150 DPI page image: 1250x833 px; ink at PDF x=100..130, y=200..230
            img_path, _ = self._make_synthetic_page(work)
            # 300 DPI OMR detections (2x pixel space of 150 DPI, where 100..130, 200..230 pt = 208..271, 417..479 px):
            dets_300 = [{"cls": "noteheadBlack", "xyxy": [420, 840, 520, 940], "conf": 0.9}]
            patch = {
                "patches": [
                    {
                        "op": "ottava",
                        "subtype": "8va",
                        "staff": 1,
                        "start": {"measure": 1, "beat": 0},
                        "end": {"measure": 1, "beat": 0},
                        "page": 1,
                        "bbox": [98, 198, 132, 232],
                        "evidence": "8va",
                    }
                ]
            }
            self.assertEqual(
                validate_patch_bboxes(
                    patch,
                    page_images={1: img_path},
                    detections={1: dets_300},
                    detection_image_sizes={1: (2500, 1666)},
                ),
                [],
            )

    def test_prepare_writes_manifest_hashes_and_apply_blocks_stale_musicxml_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            img_path, _ = self._make_synthetic_page(work)
            pdf_path = work / "score.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%test\n")
            prep_dir = work / "facts"
            res = subprocess.run(
                [
                    sys.executable,
                    str(AGENT_FACTS),
                    "prepare",
                    "--pdf",
                    str(pdf_path),
                    "--images",
                    str(work),
                    "--outdir",
                    str(prep_dir),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            manifest = json.loads((prep_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["pdf_sha256"], sha256_file(pdf_path))
            self.assertEqual(manifest["dpi"], 150)
            self.assertEqual(manifest["images"][0]["width"], 1250)
            self.assertEqual(manifest["images"][0]["height"], 833)

            xml_path = work / "score.musicxml"
            xml_path.write_text(
                '<?xml version="1.0"?><score-partwise version="4.0"><part-list><score-part id="P1">'
                '<part-name>P</part-name></score-part></part-list><part id="P1"><measure number="1">'
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice></note>'
                "</measure></part></score-partwise>",
                encoding="utf-8",
            )
            stale_patches = work / "patches.json"
            stale_patches.write_text(
                json.dumps({"musicxml_sha256": "0" * 64, "patches": []}),
                encoding="utf-8",
            )
            apply_res = subprocess.run(
                [
                    sys.executable,
                    str(NOTATION_PATCHES),
                    "apply",
                    "--input",
                    str(xml_path),
                    "--patches",
                    str(stale_patches),
                    "-o",
                    str(work / "out.musicxml"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(apply_res.returncode, 1)
            self.assertIn("musicxml_sha256 mismatch", apply_res.stdout)

    def test_bbox_string_systems_crop_stack_and_excerpt_page_plus_measures(self):
        from PIL import Image, ImageDraw

        def run_probe(*args: str):
            return subprocess.run(
                [sys.executable, str(PAGE_PROBE), *args],
                capture_output=True,
                text=True,
                check=False,
            )

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            img_path = work / "page-1.png"
            im = Image.new("RGB", (1000, 700), (255, 255, 255))
            draw = ImageDraw.Draw(im)
            for top in (60, 360):
                for staff in range(2):
                    base = top + staff * 80
                    for line in range(5):
                        y = base + line * 9
                        draw.line((40, y, 940, y), fill=(0, 0, 0), width=2)
                for bx in (40, 480, 940):
                    draw.line((bx, top, bx, top + 80 + 36), fill=(0, 0, 0), width=3)
            im.save(img_path, dpi=(150, 150))

            # 1) String --bbox forms
            crop_str = work / "crop-str.png"
            res_str = run_probe("crop", "--image", str(img_path), "--bbox", "10,20,110,120", "-o", str(crop_str))
            self.assertEqual(res_str.returncode, 0, res_str.stderr)
            self.assertTrue(crop_str.is_file())

            crop_bad = work / "crop-bad.png"
            res_bad = run_probe("crop", "--image", str(img_path), "--bbox", "10,20,30", "-o", str(crop_bad))
            self.assertNotEqual(res_bad.returncode, 0)

            # 2) systems --json
            res_sys = run_probe("systems", "--image", str(img_path), "--json")
            self.assertEqual(res_sys.returncode, 0, res_sys.stderr)
            sys_payload = json.loads(res_sys.stdout)
            self.assertEqual(sys_payload["system_count"], 2)

            # 3) crop --system & out-of-range
            crop_sys = work / "crop-sys2.png"
            res_c2 = run_probe("crop", "--image", str(img_path), "--system", "2", "-o", str(crop_sys))
            self.assertEqual(res_c2.returncode, 0, res_c2.stderr)
            self.assertTrue(crop_sys.is_file())
            res_oob = run_probe("crop", "--image", str(img_path), "--system", "99", "-o", str(work / "oob.png"))
            self.assertNotEqual(res_oob.returncode, 0)

            # 4) stack --system and --src-system/--dst-system
            stack_out = work / "stack-sys.png"
            res_st = run_probe(
                "stack",
                "--src-image", str(img_path),
                "--dst-image", str(img_path),
                "--src-system", "1",
                "--dst-system", "2",
                "-o", str(stack_out),
            )
            self.assertEqual(res_st.returncode, 0, res_st.stderr)
            self.assertTrue(stack_out.is_file())

            # 5) excerpt --page + --measures (with and without --pages-dir)
            pages_dir = work / "pages"
            pages_dir.mkdir()
            p1_xml = pages_dir / "s_p01.musicxml"
            mxml = work / "score.musicxml"
            measures = "".join(f'<measure number="{i}"><note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><type>whole</type></note></measure>' for i in range(1, 5))
            p1_xml.write_text(f'<score-partwise><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list><part id="P1">{measures}</part></score-partwise>', encoding="utf-8")
            mxml.write_text(p1_xml.read_text(encoding="utf-8"), encoding="utf-8")

            res_exc = run_probe(
                "excerpt", "--musicxml", str(mxml), "--page", "1", "--measures", "2-3", "--pages-dir", str(pages_dir), "--json"
            )
            self.assertEqual(res_exc.returncode, 0, res_exc.stderr)
            exc_payload = json.loads(res_exc.stdout)
            self.assertEqual(exc_payload["page"], 1)
            self.assertEqual(exc_payload["page_measures"], [1, 4])
            self.assertEqual([m["number"] for m in exc_payload["measures_summary"]], ["2", "3"])

            res_exc2 = run_probe("excerpt", "--musicxml", str(mxml), "--page", "1", "--measures", "2-3", "--summary")
            self.assertEqual(res_exc2.returncode, 0, res_exc2.stderr)
            self.assertIn("page=1", res_exc2.stdout)

    def test_notes_pdf_points_and_words_subcommands(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            # 300 DPI detection at (416.67, 833.33)..(500, 916.67) px == (100, 200)..(120, 220) pt
            dets_path = work / "score_p01.dets.json"
            dets_path.write_text(
                json.dumps([{"cls": "noteheadBlack", "xyxy": [416.67, 833.33, 500.0, 916.67], "conf": 0.9}]),
                encoding="utf-8",
            )
            res_px = subprocess.run(
                [sys.executable, str(PAGE_PROBE), "notes", "--dets", str(dets_path), "--y0", "800", "--y1", "950", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_px.returncode, 0, res_px.stderr)
            px_rows = json.loads(res_px.stdout)
            self.assertEqual(len(px_rows), 1)
            self.assertEqual(px_rows[0]["bbox_space"], "image-px")

            res_pt = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "notes",
                    "--dets",
                    str(dets_path),
                    "--bbox-space",
                    "pdf-points",
                    "--bbox",
                    "90,190,130,230",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_pt.returncode, 0, res_pt.stderr)
            pt_rows = json.loads(res_pt.stdout)
            self.assertEqual(len(pt_rows), 1)
            self.assertEqual(pt_rows[0]["bbox_space"], "pdf-points")
            self.assertAlmostEqual(pt_rows[0]["cx"], 110.0, delta=0.5)
            self.assertAlmostEqual(pt_rows[0]["cy"], 210.0, delta=0.5)

            from scripts import page_probe as pp_mod

            pdf_path = work / "score.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n")
            fake_words = [
                {"page": 1, "text": "Allegro", "x0": 50.0, "y0": 60.0, "x1": 100.0, "y1": 75.0},
                {"page": 1, "text": "p", "x0": 300.0, "y0": 200.0, "x1": 310.0, "y1": 212.0},
            ]
            with unittest.mock.patch.object(pp_mod, "extract_words", return_value=fake_words):
                import io
                from contextlib import redirect_stdout

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = pp_mod.main(
                        ["words", "--pdf", str(pdf_path), "--page", "1", "--bbox", "40,50,120,90", "--json"]
                    )
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["count"], 1)
                self.assertEqual(payload["words"][0]["text"], "Allegro")


class PlaceCellTrustTest(unittest.TestCase):
    """``place`` must not answer with a bar number its own layout does not trust.

    When the cell segmentation disagrees with the measure count the page's MusicXML declares,
    ``page_layout`` says so with ``count_ok: false``.  A per-point number still reads like a
    fact, and a patch anchor written from it lands in the wrong bar, so the number moves to
    ``unverified_measure`` and ``measure`` stays empty.
    """

    LAYOUT = {
        "dpi": 150.0,
        "width_px": 1250,
        "count_ok": False,
        "expected": 15,
        "count": 36,
        "warnings": ["cells do not reconcile with the score"],
        "systems": [
            {
                "system": 1,
                "bbox_px": [0, 0, 1250, 420],
                "bbox_pt": [0.0, 0.0, 600.0, 200.0],
                "staff_bands_px": [[60, 140]],
                "cells": [
                    {
                        "bbox_px": [0, 0, 600, 420],
                        "bbox_pt": [0.0, 0.0, 288.0, 201.6],
                        "measure": 4,
                        "printed_measure": 4,
                    }
                ],
            }
        ],
    }

    def _place(self, layout: dict) -> dict:
        from unittest.mock import patch

        from scripts import page_probe as probe

        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        buffer = io.StringIO()
        with patch.object(probe, "_build_layout", return_value=(1, layout)):
            with contextlib.redirect_stdout(buffer):
                code = probe.main(
                    ["place", "--pages-dir", work.name, "--x", "10", "--y", "10", "--json"]
                )
        self.assertEqual(code, 0, buffer.getvalue())
        return json.loads(buffer.getvalue())

    def test_an_untrusted_cell_never_reads_as_a_measure_number(self):
        payload = self._place({**self.LAYOUT})
        point = payload["points"][0]
        self.assertIsNone(point["measure"])
        self.assertEqual(point["unverified_measure"], 4)
        self.assertEqual(point["cell_trust"], "unverified")
        self.assertIsNotNone(payload["cell_warning"])

    def test_a_reconciled_layout_still_answers_with_its_measure(self):
        payload = self._place({**self.LAYOUT, "count_ok": True, "count": 15})
        point = payload["points"][0]
        self.assertEqual(point["measure"], 4)
        self.assertNotIn("unverified_measure", point)
        self.assertIsNone(payload["cell_warning"])


if __name__ == "__main__":
    unittest.main()
