from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.agent_facts import validate_agent_facts_bboxes
from scorepipe.bbox_probe import discover_detections, ink_bbox, render_grid, scan_ink_columns
from scorepipe.notation_patches import validate_patch_bboxes
from scorepipe.review_excerpt import sha256_file
from support import POPPLER_AVAILABLE as POPPLER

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

            # 2b) every system carries its staves' five line positions, in px and in pt.
            #     Reading a pitch needs these: the notehead's y is only meaningful against its
            #     own staff's lines, and a barline box is a stroke box that runs past them.
            first = sys_payload["systems"][0]
            self.assertEqual([len(staff) for staff in first["staff_lines_pt"]], [5, 5])
            for staff_px, staff_pt in zip(first["staff_lines_px"], first["staff_lines_pt"]):
                self.assertEqual(staff_px, sorted(staff_px), "lines run top to bottom")
                for px, pt in zip(staff_px, staff_pt):
                    self.assertAlmostEqual(pt, px * 72.0 / 150.0, places=1)

            lines = first["staff_lines_pt"]
            self.assertAlmostEqual(lines[0][0], 60 * 72.0 / 150.0, delta=1.0)
            # 9 px between neighbouring lines of one staff, 80 px from staff 1's top to staff 2's
            self.assertAlmostEqual(lines[0][1] - lines[0][0], 9 * 72.0 / 150.0, delta=0.3)
            self.assertAlmostEqual(lines[1][0] - lines[0][0], 80 * 72.0 / 150.0, delta=1.0)

            # the text output prints the same numbers, so a reviewer does not need --json
            res_text = run_probe("systems", "--image", str(img_path))
            self.assertEqual(res_text.returncode, 0, res_text.stderr)
            self.assertIn("staff 1 lines(pt, top->bottom):", res_text.stdout)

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


class EventsAndMscxSourceTest(unittest.TestCase):
    """The two read-only sources page_probe can point at: merged page files and an .mscz's .mscx."""

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(PAGE_PROBE), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def _write_pages(self, work: Path) -> Path:
        """A one-page OMR directory: divisions 4, measure 1 holds C4, measure 2 holds E4."""
        pages = work / "pages"
        pages.mkdir()
        measures = (
            '<measure number="1"><attributes><divisions>4</divisions></attributes>'
            "<note><pitch><step>C</step><octave>4</octave></pitch>"
            "<duration>16</duration><voice>1</voice></note></measure>"
            '<measure number="2">'
            "<note><pitch><step>E</step><octave>4</octave></pitch>"
            "<duration>16</duration><voice>1</voice></note></measure>"
        )
        (pages / "score_p01.musicxml").write_text(
            '<score-partwise version="4.0"><part-list>'
            '<score-part id="P1"><part-name>P</part-name></score-part>'
            f'</part-list><part id="P1">{measures}</part></score-partwise>',
            encoding="utf-8",
        )
        return pages

    def _write_mscz(self, work: Path) -> Path:
        """A tiny archive: two <Tempo> and one <RehearsalMark> inside a plausible .mscx."""
        mscx = (
            '<museScore version="4.60"><Score>'
            '<Staff id="1"><Measure><voice>'
            "<Tempo><tempo>2</tempo><text>Allegro</text></Tempo>"
            "</voice></Measure></Staff>"
            '<Staff id="2"><Measure><voice>'
            "<RehearsalMark><text>A</text></RehearsalMark>"
            "</voice></Measure></Staff>"
            '<Staff id="3"><Measure><voice>'
            "<Tempo><tempo>1.5</tempo><text>Andante</text></Tempo>"
            "</voice></Measure></Staff>"
            "</Score></museScore>"
        )
        mscz = work / "score.mscz"
        with zipfile.ZipFile(mscz, "w") as archive:
            archive.writestr("score.mscx", mscx)
        return mscz

    def test_events_pages_prints_the_merged_pre_pipeline_measure_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = self._write_pages(Path(tmp))
            second = self._run("events", "--pages", str(pages), "--measure", "2")
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("  0.00  note voice 1 staff 1 beats 4 E4", second.stdout)
            self.assertNotIn("C4", second.stdout)

            first = self._run("events", "--pages", str(pages), "--measure", "1")
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("  0.00  note voice 1 staff 1 beats 4 C4", first.stdout)

            # ``events`` has no measure header (its --musicxml output stays byte-compatible), so
            # the measure number is proved by the bar it selects and by the error that names a miss.
            missing = self._run("events", "--pages", str(pages), "--measure", "9")
            self.assertEqual(missing.returncode, 2)
            self.assertIn("measure 9 is not in this score", missing.stderr)

    def test_mscx_counts_tags_and_shows_the_context_of_find_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            mscz = self._write_mscz(Path(tmp))
            res = self._run("mscx", "--mscz", str(mscz), "--count", "Tempo,RehearsalMark,MissingTag")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(f"{'Tempo':<16} 2", res.stdout)
            self.assertIn(f"{'RehearsalMark':<16} 1", res.stdout)
            self.assertIn(f"{'MissingTag':<16} 0", res.stdout)

            # --find by a mark's printed text reports the element a patch would anchor on.
            found = self._run("mscx", "--mscz", str(mscz), "--count", "Tempo", "--find", "Allegro")
            self.assertEqual(found.returncode, 0, found.stderr)
            find_lines = [line for line in found.stdout.splitlines() if line.startswith("Tempo  <")]
            self.assertEqual(len(find_lines), 1)
            self.assertIn("Allegro", find_lines[0])
            self.assertLessEqual(len(find_lines[0].split("  ", 1)[1]), 120)

            # --limit caps the matches; the tag itself is a match too.
            limited = self._run(
                "mscx", "--mscz", str(mscz), "--count", "Tempo", "--find", "Tempo", "--limit", "1"
            )
            self.assertEqual(limited.returncode, 0, limited.stderr)
            self.assertEqual(len([line for line in limited.stdout.splitlines() if line.startswith("Tempo  <")]), 1)

    def test_mscx_rejects_a_non_zip_an_archive_without_a_score_and_an_empty_tag_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            broken = work / "broken.mscz"
            broken.write_text("not a zip", encoding="utf-8")
            not_zip = self._run("mscx", "--mscz", str(broken), "--count", "Tempo")
            self.assertNotEqual(not_zip.returncode, 0)
            self.assertIn("not a zip file", not_zip.stderr)
            self.assertEqual(len(not_zip.stderr.strip().splitlines()), 1)

            no_score_path = work / "no-score.mscz"
            with zipfile.ZipFile(no_score_path, "w") as archive:
                archive.writestr("style.mss", "<museScore/>")
            no_score = self._run("mscx", "--mscz", str(no_score_path), "--count", "Tempo")
            self.assertNotEqual(no_score.returncode, 0)
            self.assertIn("no .mscx score", no_score.stderr)
            self.assertEqual(len(no_score.stderr.strip().splitlines()), 1)

            empty_tags = self._run("mscx", "--mscz", str(self._write_mscz(work)), "--count", " , ")
            self.assertNotEqual(empty_tags.returncode, 0)
            self.assertIn("parsed no element tag", empty_tags.stderr)
            self.assertEqual(len(empty_tags.stderr.strip().splitlines()), 1)


class WordsTextOnlyTest(unittest.TestCase):
    """``words --text-only`` is the cheap listing of printed text: glyphs out, language in."""

    ROWS = [
        {"page": 1, "text": "Allegro", "x0": 10.0, "y0": 20.0, "x1": 40.0, "y1": 30.0},
        {"page": 1, "text": "\u0153\u0153", "x0": 50.0, "y0": 20.0, "x1": 56.0, "y1": 30.0},
        {"page": 1, "text": "ggg", "x0": 60.0, "y0": 20.0, "x1": 66.0, "y1": 30.0},
        {"page": 1, "text": "p", "x0": 70.0, "y0": 20.0, "x1": 74.0, "y1": 30.0},
    ]

    def _run(self, argv):
        from scripts import page_probe as probe

        sink = io.StringIO()
        with unittest.mock.patch.object(probe, "extract_words", return_value=self.ROWS):
            with contextlib.redirect_stdout(sink):
                probe.main(["words", "--pdf", "any.pdf", *argv])
        return sink.getvalue()

    def test_glyph_runs_are_dropped_and_words_kept(self):
        text = self._run(["--text-only"])
        self.assertIn("Allegro", text)
        self.assertIn("p", text)
        self.assertNotIn("\u0153\u0153", text)
        self.assertNotIn("ggg", text)

    def test_without_the_flag_every_word_is_listed(self):
        text = self._run([])
        self.assertIn("\u0153\u0153", text)
        self.assertIn("ggg", text)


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


class PageProbeCommandLineContractTest(unittest.TestCase):
    """The traps that used to cost a full round trip each.

    Each one is a *silent* mismatch between what the caller typed and what the tool did: an
    abbreviated option that bound to another flag, a ``.json`` capture that held a human report,
    and a delivery whose paths had to be retyped (and mixed up) per command.  None is visible in
    the exit code, so each gets an assertion here.
    """

    def _page(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / "page-1.png"
        art = Image.new("RGB", (400, 300), "white")
        ImageDraw.Draw(art).rectangle([100, 80, 300, 220], fill="black")
        art.save(image)
        return image

    @staticmethod
    def _score_xml() -> str:
        measure = (
            '<measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch>'
            "<duration>4</duration><type>whole</type></note></measure>"
        )
        return (
            '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name>'
            f'</score-part></part-list><part id="P1">{measure}</part></score-partwise>'
        )

    def _delivery(self, root: Path) -> Path:
        """A minimal delivery: manifest, page image + detections, page XML and merged score."""
        pages = root / "work" / "pages"
        self._page(pages)
        (pages / "s_p01.dets_v7_1.json").write_text("[]", encoding="utf-8")
        xml_dir = root / "work" / "copisteria"
        xml_dir.mkdir(parents=True, exist_ok=True)
        page_xml = self._score_xml()
        (xml_dir / "s_p01.musicxml").write_text(page_xml, encoding="utf-8")
        (root / "score.musicxml").write_text(page_xml, encoding="utf-8")
        (root / "delivery.json").write_text(
            json.dumps(
                {
                    "page_dir": str(xml_dir),
                    "artifacts": {"musicxml": str(root / "score.musicxml")},
                }
            ),
            encoding="utf-8",
        )
        return root

    def test_an_abbreviated_option_is_rejected_and_named(self):
        """``--musicxml`` is a real option of *another* subcommand; here it must not bind."""
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "measures",
                    "--pages-dir",
                    tmp,
                    "--page",
                    "1",
                    "--musicxml",
                    "score.musicxml",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn("unrecognized arguments: --musicxml", res.stderr)
        self.assertIn("--musicxml-dir", res.stderr, "the suggestion must name the real flag")

    def test_a_json_capture_holds_json_even_without_the_json_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            image = self._page(work)
            target = work / "columns.json"
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "-o",
                    str(target),
                    "columns",
                    "--image",
                    str(image),
                    "--bbox-space",
                    "image-px",
                    "--bbox",
                    "80",
                    "60",
                    "320",
                    "240",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(target.is_file())
            payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 1)

    def test_ink_bbox_says_when_it_only_found_the_window(self):
        """A window that is all ink returns itself; the caller must not read that as a mark."""
        with tempfile.TemporaryDirectory() as tmp:
            image = self._page(Path(tmp))
            inside = ink_bbox(image, [120, 100, 280, 200], bbox_space="image-px")
            around = ink_bbox(image, [80, 60, 320, 240], bbox_space="image-px")
        self.assertTrue(inside["clipped"])
        self.assertFalse(around["clipped"])
        self.assertAlmostEqual(around["bbox"][0], 100.0, delta=2.0)
        self.assertAlmostEqual(around["bbox"][2], 300.0, delta=2.0)

    def test_run_fills_the_paths_a_command_accepts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._delivery(Path(tmp))
            survey = subprocess.run(
                [sys.executable, str(PAGE_PROBE), "survey", "--run", str(root), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            crop_out = root / "crop.png"
            crop = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "crop",
                    "--run",
                    str(root),
                    "--page",
                    "1",
                    "--bbox-space",
                    "image-px",
                    "--bbox",
                    "0",
                    "0",
                    "10",
                    "10",
                    "-o",
                    str(crop_out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            crop_written = crop_out.is_file()
        self.assertEqual(survey.returncode, 0, survey.stderr)
        self.assertEqual(json.loads(survey.stdout)["measure_count"], 1)
        self.assertEqual(crop.returncode, 0, crop.stderr)
        self.assertTrue(crop_written, "the page image directory from --run must reach crop")

    def test_the_run_option_works_before_the_subcommand(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._delivery(Path(tmp))
            res = subprocess.run(
                [sys.executable, str(PAGE_PROBE), "--run", str(root), "survey", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["measure_count"], 1)

    def test_an_explicit_flag_beats_the_run_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._delivery(Path(tmp))
            missing = root / "missing.musicxml"
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "survey",
                    "--run",
                    str(root),
                    "--musicxml",
                    str(missing),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(res.returncode, 1)
        self.assertIn("missing.musicxml", res.stderr)

    def test_words_place_says_what_it_needs_before_reading_the_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "words",
                    "--pdf",
                    str(Path(tmp) / "missing.pdf"),
                    "--place",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(res.returncode, 1)
        self.assertIn("--page", res.stderr)

    @unittest.skipUnless(POPPLER, "pdftotext (poppler) is not installed")
    def test_an_output_file_named_like_a_command_does_not_redirect_the_injection(self):
        """``-o survey`` names a file; the subcommand is still the first bare token after it."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            root = self._delivery(work / "delivery")
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "-o",
                    "survey",
                    "words",
                    "--pdf",
                    str(root / "missing.pdf"),
                    "--run",
                    str(root),
                ],
                cwd=work,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotIn("unrecognized arguments", res.stderr)
        self.assertEqual(res.returncode, 1)
        self.assertIn("missing.pdf", res.stderr)

    def test_the_image_directory_is_not_offered_as_the_page_musicxml(self):
        """``--pages-dir`` is an alias of ``--page-xml-dir`` on commands that read page XML."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages = root / "pages"
            self._page(pages)
            (pages / "s_p01.dets_v7_1.json").write_text("[]", encoding="utf-8")
            (root / "score.musicxml").write_text(self._score_xml(), encoding="utf-8")
            (root / "delivery.json").write_text(
                json.dumps(
                    {
                        "artifacts": {
                            "musicxml": str(root / "score.musicxml"),
                            "pages": str(pages),
                        }
                    }
                ),
                encoding="utf-8",
            )
            res = subprocess.run(
                [sys.executable, str(PAGE_PROBE), "survey", "--run", str(root), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["measure_count"], 1)


if __name__ == "__main__":
    unittest.main()
