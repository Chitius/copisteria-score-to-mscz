from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from scorepipe import copisteria
from scorepipe.omr_hooks.octaves import sidecar_path
from scripts import convert as convert_script
from scripts import preflight as preflight_script
from support import write_at


class CopisteriaAdapterTest(unittest.TestCase):
    def test_parse_page_range_variants_and_bounds(self):
        self.assertEqual(copisteria.parse_page_range(None, 5), (1, 5))
        self.assertEqual(copisteria.parse_page_range("3", 5), (3, 3))
        self.assertEqual(copisteria.parse_page_range("2-4", 5), (2, 4))
        self.assertEqual(copisteria.parse_page_range("-3", 5), (1, 3))
        self.assertEqual(copisteria.parse_page_range("3-", 5), (3, 5))
        with self.assertRaises(ValueError):
            copisteria.parse_page_range("4-2", 5)
        with self.assertRaises(ValueError):
            copisteria.parse_page_range("1-6", 5)

    def test_safe_page_stem_keeps_ascii_and_disambiguates_non_ascii(self):
        self.assertEqual(copisteria.safe_page_stem(Path("SampleScore.pdf")), "SampleScore")
        a = copisteria.safe_page_stem(Path("テスト楽譜.pdf"))
        b = copisteria.safe_page_stem(Path("测试乐谱.pdf"))
        self.assertTrue(a.isascii())
        self.assertTrue(b.isascii())
        self.assertNotEqual(a, b)
        self.assertEqual(a, copisteria.safe_page_stem(Path("テスト楽譜.pdf")))

    def test_extract_pdf_pages_applies_rotation_and_falls_back_to_pdftoppm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "Sample.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            out = root / "pages"

            def fake_pdftoppm(_pdf, number, prefix, dpi):
                target = prefix.parent / f"{prefix.name}-{number}.png"
                Image.new("RGB", (40, 20), (255, 255, 255)).save(target)
                return [target]

            with (
                patch.object(copisteria, "pdf_page_count", return_value=2),
                patch.object(copisteria, "pdf_page_rotations", return_value={1: 0, 2: 90}),
                patch.object(copisteria, "pdf_page_sizes", return_value={}),
                patch.object(copisteria, "_run_pdfimages", return_value=[]),
                patch.object(copisteria, "_run_pdftoppm", side_effect=fake_pdftoppm),
            ):
                paths = copisteria.extract_pdf_pages(pdf, out)

            self.assertEqual([p.name for p in paths], ["Sample_p01.png", "Sample_p02_r90.png"])
            with Image.open(paths[0]) as first, Image.open(paths[1]) as second:
                self.assertEqual(first.mode, "L")
                self.assertEqual(first.size, (40, 20))
                self.assertEqual(second.mode, "L")
                self.assertEqual(second.size, (20, 40))

    def test_force_reextracts_an_existing_page_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "Sample.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            out = root / "pages"
            out.mkdir()
            target = out / "Sample_p01.png"
            Image.new("L", (8, 8), 255).save(target)

            def fake_pdftoppm(_pdf, number, prefix, dpi):
                part = prefix.parent / f"{prefix.name}-{number}.png"
                Image.new("RGB", (8, 8), (0, 0, 0)).save(part)
                return [part]

            with (
                patch.object(copisteria, "pdf_page_count", return_value=1),
                patch.object(copisteria, "pdf_page_rotations", return_value={1: 0}),
                patch.object(copisteria, "pdf_page_sizes", return_value={}),
                patch.object(copisteria, "_run_pdfimages", return_value=[]),
                patch.object(copisteria, "_run_pdftoppm", side_effect=fake_pdftoppm) as render,
            ):
                copisteria.extract_pdf_pages(pdf, out)
                self.assertEqual(render.call_count, 0)
                copisteria.extract_pdf_pages(pdf, out, force=True)
                self.assertEqual(render.call_count, 1)
            with Image.open(target) as image:
                self.assertEqual(image.getpixel((0, 0)), 0)

    def test_page_render_dpi_keeps_a4_and_caps_oversized_pages(self):
        # A4 at 300 dpi is the target; a 5x-A4 page (2976x4209 pt) must not rasterise to 217 MP.
        self.assertEqual(copisteria.page_render_dpi(595.28, 841.89), 300)
        self.assertEqual(copisteria.page_render_dpi(2976, 4209), 72)
        self.assertLessEqual(copisteria.page_render_dpi(11904, 16836), 18)
        self.assertEqual(copisteria.page_render_dpi(0, 0), 300)
        for width, height in ((2976, 4209), (11904, 16836), (595.28, 841.89)):
            dpi = copisteria.page_render_dpi(width, height)
            self.assertLessEqual(
                (width / 72 * dpi) * (height / 72 * dpi), copisteria.MAX_PAGE_PIXELS
            )

    def test_extract_pdf_pages_renders_oversized_page_with_pdftoppm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "Big.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            out = root / "pages"
            seen = {}

            def forbidden_pdfimages(*_args, **_kwargs):
                raise AssertionError("an oversized page must not go through pdfimages")

            def fake_pdftoppm(_pdf, number, prefix, dpi):
                seen["dpi"] = dpi
                target = prefix.parent / f"{prefix.name}-{number}.png"
                Image.new("RGB", (30, 40), (255, 255, 255)).save(target)
                return [target]

            with (
                patch.object(copisteria, "pdf_page_count", return_value=1),
                patch.object(copisteria, "pdf_page_rotations", return_value={1: 0}),
                patch.object(copisteria, "pdf_page_sizes", return_value={1: (2976.0, 4209.0)}),
                patch.object(copisteria, "_run_pdfimages", side_effect=forbidden_pdfimages),
                patch.object(copisteria, "_run_pdftoppm", side_effect=fake_pdftoppm),
            ):
                paths = copisteria.extract_pdf_pages(pdf, out)

            self.assertEqual(seen["dpi"], 72)
            self.assertEqual([p.name for p in paths], ["Big_p01.png"])

    def test_extract_pdf_pages_falls_back_when_embedded_scan_is_a_decompression_bomb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "Bomb.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            out = root / "pages"
            real_open = Image.open
            calls = {"pdftoppm": 0}

            def fake_pdfimages(_pdf, _number, prefix):
                target = prefix.parent / f"{prefix.name}-000.png"
                Image.new("RGB", (8, 8), (255, 255, 255)).save(target)
                return [target]

            def fake_open(path, *args, **kwargs):
                if Path(path).name.endswith("-000.png"):
                    raise Image.DecompressionBombError("too many pixels")
                return real_open(path, *args, **kwargs)

            def fake_pdftoppm(_pdf, number, prefix, dpi):
                calls["pdftoppm"] += 1
                target = prefix.parent / f"{prefix.name}-{number}.png"
                Image.new("RGB", (30, 40), (255, 255, 255)).save(target)
                return [target]

            with (
                patch.object(copisteria, "pdf_page_count", return_value=1),
                patch.object(copisteria, "pdf_page_rotations", return_value={1: 0}),
                patch.object(copisteria, "pdf_page_sizes", return_value={1: (595.28, 841.89)}),
                patch.object(copisteria, "_run_pdfimages", side_effect=fake_pdfimages),
                patch.object(copisteria, "_run_pdftoppm", side_effect=fake_pdftoppm),
                patch("PIL.Image.open", side_effect=fake_open),
            ):
                paths = copisteria.extract_pdf_pages(pdf, out)

            self.assertEqual(calls["pdftoppm"], 1)
            self.assertEqual([p.name for p in paths], ["Bomb_p01.png"])
            with Image.open(paths[0]) as saved:
                self.assertEqual(saved.mode, "L")
                self.assertEqual(saved.size, (30, 40))

    def test_run_copisteria_invokes_upstream_pipeline_in_repo_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "copisteria"
            repo.mkdir()
            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            work = root / "work"
            recorded = {}

            def fake_extract(_pdf, out_dir, **_kwargs):
                out_dir.mkdir(parents=True, exist_ok=True)
                p1 = out_dir / "score_p01.png"
                p1.write_bytes(b"png")
                return [p1]

            def fake_subproc(cmd, cwd=None, **_kwargs):
                recorded["cmd"] = cmd
                recorded["cwd"] = cwd
                out_idx = cmd.index("--out") + 1
                raw_dir = Path(cmd[out_idx])
                raw_dir.mkdir(parents=True, exist_ok=True)
                (raw_dir / "score_p01.musicxml").write_text("<score-partwise/>", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

            with (
                patch.object(copisteria, "check_copisteria_import"),
                patch.object(copisteria, "extract_pdf_pages", side_effect=fake_extract) as extract,
                patch("subprocess.run", side_effect=fake_subproc),
            ):
                raw_dir, cmd = copisteria.run_copisteria(
                    pdf,
                    work,
                    omr_python="omr-py",
                    repo=repo,
                    detector="2m",
                    device="cuda",
                    force=True,
                )

            self.assertTrue(extract.call_args.kwargs["force"])
            self.assertEqual(raw_dir, (work / "copisteria").resolve())
            self.assertEqual(recorded["cwd"], str(repo.resolve()))
            self.assertEqual(cmd[:2], ["omr-py", str(copisteria.HOOKS_SCRIPT)])
            self.assertIn("--detector", cmd)
            self.assertEqual(cmd[cmd.index("--detector") + 1], "2m")
            self.assertIn("--device", cmd)
            self.assertEqual(cmd[cmd.index("--device") + 1], "cuda")

            direct = copisteria.build_copisteria_command(
                "omr-py",
                [work / "pages" / "score_p01.png"],
                work / "copisteria",
                detector="2m",
                hooks=False,
            )
            self.assertEqual(direct[:3], ["omr-py", "-m", "copisteria.pipeline"])

    def test_convert_uses_builtin_adapter_without_external_converter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "copisteria"
            repo.mkdir()
            pdf = root / "source.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            outdir = root / "out"
            raw_dir = outdir / "work" / "copisteria"
            raw_dir.mkdir(parents=True)
            (raw_dir / "source_p01.musicxml").write_text("<score-partwise/>", encoding="utf-8")

            def fake_run(command, cwd, tolerate=False):
                write_at(command, "-o", "musicxml")
                write_at(command, "--report", "{}")
                return 0, ""

            with (
                patch.object(
                    convert_script,
                    "_run_copisteria",
                    return_value=(raw_dir, ["omr-py", "-m", "copisteria.pipeline"]),
                ) as adapter,
                patch.object(convert_script, "_pdf_pages", return_value=1),
                patch.object(convert_script, "_run", side_effect=fake_run),
            ):
                code = convert_script.main(
                    [
                        str(pdf),
                        "--repo",
                        str(repo),
                        "--omr-python",
                        "omr-py",
                        "--detector",
                        "2m",
                        "--outdir",
                        str(outdir),
                        "--no-mscz",
                        "--force",
                    ]
                )

            self.assertEqual(code, 0)
            adapter.assert_called_once()
            self.assertTrue(adapter.call_args.kwargs["force"])
            manifest = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["omr_command"], ["omr-py", "-m", "copisteria.pipeline"])

    def test_preflight_no_longer_requires_external_converter_or_music21(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "copisteria"
            (repo / "src").mkdir(parents=True)
            (repo / "models" / "small").mkdir(parents=True)
            (repo / "models" / "evidence-2m.pt").write_bytes(b"pt")
            (repo / "models" / "small" / "v7_obj-recall-30m_best.pt").write_bytes(b"pt")

            args = preflight_script.argparse.Namespace(
                repo=str(repo),
                converter=None,
                python="py",
                omr_python="omr-py",
                musescore=None,
            )
            probes = []

            def fake_run(interpreter, code):
                probes.append((interpreter, code))
                return True, "ok"

            with (
                patch.object(preflight_script, "_run", side_effect=fake_run),
                patch.object(preflight_script, "_find_musescore", return_value=None),
            ):
                checks = preflight_script.probe(args, {})

            names = {check.name: check for check in checks}
            self.assertNotIn("copisteria converter", names)
            self.assertNotIn("copisteria + music21", names)
            self.assertIn("copisteria import", names)
            self.assertTrue(names["copisteria weights"].ok)
            self.assertIn("2 .pt file(s)", names["copisteria weights"].detail)
            self.assertTrue(names["copisteria weights"].required)
            self.assertTrue(names["MuseScore 4"].required)
            self.assertTrue(names["pdfinfo"].required)
            self.assertTrue(names["pdftoppm"].required)
            self.assertFalse(names["pdfimages"].required)
            self.assertFalse(names["pdftotext"].required)
            self.assertFalse(names["pdftocairo"].required)
            self.assertFalse(any("music21" in code for _, code in probes))

            args.musicxml_only = True
            with patch.object(preflight_script, "_find_musescore", return_value=None):
                musicxml_checks = preflight_script.probe(args, {})
            musicxml_names = {check.name: check for check in musicxml_checks}
            self.assertFalse(musicxml_names["MuseScore 4"].required)
            self.assertTrue(musicxml_names["pdfinfo"].required)
            self.assertTrue(musicxml_names["pdftoppm"].required)


class VectorSidecarTest(unittest.TestCase):
    """The octave sidecar is evidence, so a probe failure may never fail the conversion."""

    def _page(self, root: Path) -> Path:
        page = root / "score_p01.png"
        Image.new("L", (4, 4)).save(page)
        return page

    def test_a_probe_that_raises_leaves_no_sidecar_and_no_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(Path(tmp))
            with patch("scorepipe.vector_spans.probe_pdf", side_effect=RuntimeError("no poppler")):
                copisteria._write_vector_sidecar(Path("score.pdf"), 1, page, (300.0, 300.0))
            self.assertFalse(sidecar_path(page).is_file())

    def test_a_text_layer_with_no_words_writes_no_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(Path(tmp))
            report = {"vector_layer": False, "spans": [], "ottava_candidates": []}
            with patch("scorepipe.vector_spans.probe_pdf", return_value=report):
                copisteria._write_vector_sidecar(Path("score.pdf"), 1, page, (300.0, 300.0))
            self.assertFalse(sidecar_path(page).is_file())

    def test_a_vector_page_writes_its_anchors_and_no_host_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(Path(tmp))
            report = {
                "vector_layer": True,
                "spans": [{"kind": "ottava", "line": [10.0, 90.0, 20.0], "extra": {"side": "above"}}],
                "ottava_candidates": [],
            }
            with patch("scorepipe.vector_spans.probe_pdf", return_value=report):
                copisteria._write_vector_sidecar(Path("score.pdf"), 1, page, (300.0, 300.0))
            payload = json.loads(sidecar_path(page).read_text(encoding="utf-8"))
        self.assertEqual(payload["page"], 1)
        self.assertEqual(payload["dpi"], 300.0)
        self.assertEqual([a["line"] for a in payload["anchors"]], [[10.0, 90.0, 20.0]])
        self.assertNotIn("source", payload)  # a work directory must not carry a host path


class DeskewAndParallelTest(unittest.TestCase):
    def test_deskew_scan_image_levels_tilted_staves_and_leaves_flat_untouched(self):
        import math
        import numpy as np
        from PIL import ImageDraw
        from scorepipe.proof_sheet.geometry import estimate_skew, ink_mask

        flat = Image.new("L", (1000, 400), 255)
        d_flat = ImageDraw.Draw(flat)
        for i in range(5):
            d_flat.line((50, 150 + i * 15, 950, 150 + i * 15), fill=0, width=2)
        out_flat, angle_flat = copisteria.deskew_scan_image(flat)
        self.assertEqual(angle_flat, 0.0)
        self.assertIs(out_flat, flat)

        # Mild tilts (< 2.0 deg) stay untouched so resampling blur does not hurt OMR.
        mild = Image.new("L", (1000, 400), 255)
        d_mild = ImageDraw.Draw(mild)
        mild_shear = math.tan(math.radians(1.0))
        for base_y in (60, 140, 220, 300):
            for i in range(5):
                y0 = base_y + i * 10
                d_mild.line((50, y0, 950, y0 + 900 * mild_shear), fill=0, width=2)
        out_mild, angle_mild = copisteria.deskew_scan_image(mild)
        self.assertEqual(angle_mild, 0.0)
        self.assertIs(out_mild, mild)

        # Severe tilts (>= 2.0 deg) whose staff bands collapse are levelled without white corners
        # or stretched black border wedges on dark-edged scans.
        tilted = Image.new("L", (1000, 600), 200)
        d_tilt = ImageDraw.Draw(tilted)
        d_tilt.rectangle((0, 0, 999, 2), fill=10)
        shear = math.tan(math.radians(2.5))
        for base_y in (80, 190, 300, 410):
            for i in range(5):
                y0 = base_y + i * 10
                d_tilt.line((50, y0, 950, y0 + 900 * shear), fill=20, width=2)
        leveled, angle = copisteria.deskew_scan_image(tilted)
        self.assertGreaterEqual(abs(angle), 2.0)
        arr = np.asarray(leveled)
        self.assertLessEqual(int(arr.max()), 200)
        self.assertGreaterEqual(int(arr[0, 0]), 180)
        ink_after, _ = ink_mask(leveled)
        self.assertEqual(estimate_skew(ink_after), 0.0)

    def test_resolve_omr_jobs_and_partition_shards(self):
        self.assertEqual(copisteria.resolve_omr_jobs(1, 10), 1)
        self.assertEqual(copisteria.resolve_omr_jobs(8, 3), 3)
        self.assertGreaterEqual(copisteria.resolve_omr_jobs("auto", 10), 1)
        self.assertLessEqual(copisteria.resolve_omr_jobs("auto", 10), 6)
        with self.assertRaises(ValueError):
            copisteria.resolve_omr_jobs("0", 5)

        pages = [Path(f"p{i}.png") for i in range(1, 6)]
        shards = copisteria.partition_page_shards(pages, 2)
        self.assertEqual(len(shards), 2)
        self.assertEqual([p.name for p in shards[0]], ["p1.png", "p3.png", "p5.png"])
        self.assertEqual([p.name for p in shards[1]], ["p2.png", "p4.png"])

    def test_auto_jobs_are_bounded_by_available_memory(self):
        with (
            patch.object(copisteria, "_available_memory_bytes", return_value=5 * 1024**3),
            patch.object(copisteria.os, "cpu_count", return_value=24),
        ):
            self.assertEqual(copisteria.resolve_omr_jobs("auto", 10), 2)
        with (
            patch.object(copisteria, "_available_memory_bytes", return_value=12 * 1024**3),
            patch.object(copisteria.os, "cpu_count", return_value=24),
        ):
            self.assertEqual(copisteria.resolve_omr_jobs("auto", 10), 5)
        with (
            patch.object(copisteria, "_available_memory_bytes", return_value=None),
            patch.object(copisteria.os, "cpu_count", return_value=24),
        ):
            self.assertEqual(copisteria.resolve_omr_jobs("auto", 10), 6)
        with (
            patch.object(copisteria, "_available_memory_bytes", return_value=512 * 1024**2),
            patch.object(copisteria.os, "cpu_count", return_value=24),
        ):
            self.assertEqual(copisteria.resolve_omr_jobs("auto", 10), 1)

    def test_vector_texts_sidecar_keeps_numbers_and_margin_labels_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "score_p01.png"
            from PIL import ImageDraw

            im = Image.new("L", (1000, 400), 255)
            d = ImageDraw.Draw(im)
            for i in range(5):
                d.line((200, 120 + i * 15, 900, 120 + i * 15), fill=0, width=2)
            d.line((200, 120, 200, 180), fill=0, width=3)
            d.line((900, 120, 900, 180), fill=0, width=3)
            im.save(page)
            words = [
                {"text": "Violin", "x0": 10.0, "y0": 30.0, "x1": 40.0, "y1": 40.0},
                {"text": "8", "x0": 100.0, "y0": 25.0, "x1": 108.0, "y1": 35.0},
                {"text": "Allegro", "x0": 60.0, "y0": 10.0, "x1": 95.0, "y1": 20.0},
            ]
            with patch("scorepipe.producers.pdf.extract_words", return_value=words):
                copisteria._write_vector_texts_sidecar(Path("score.pdf"), 1, page, 300.0)
            payload = json.loads(copisteria._texts_sidecar_path(page).read_text(encoding="utf-8"))
            roles = {(item["text"], item["role"]) for item in payload}
            self.assertEqual(roles, {("Violin", "label"), ("8", "number")})

    def test_convert_review_flag_runs_review_script_and_records_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            pages = root / "pages"
            pages.mkdir()
            (pages / "score_p01.musicxml").write_text("<score-partwise/>", encoding="utf-8")
            outdir = root / "out"
            recorded: list[list[str]] = []

            def fake_run(cmd, cwd=None, tolerate=False):
                recorded.append([str(c) for c in cmd])
                if "scorepipe.cli" in cmd:
                    out_xml = Path(cmd[cmd.index("-o") + 1])
                    out_xml.parent.mkdir(parents=True, exist_ok=True)
                    out_xml.write_text("<score-partwise/>", encoding="utf-8")
                    rep = Path(cmd[cmd.index("--report") + 1])
                    rep.write_text("{}", encoding="utf-8")
                elif any(str(c).endswith("review.py") for c in cmd):
                    rev_dir = Path(cmd[cmd.index("--outdir") + 1])
                    rev_dir.mkdir(parents=True, exist_ok=True)
                    (rev_dir / "review-report.json").write_text(
                        json.dumps({"ready": True, "verifier": []}),
                        encoding="utf-8",
                    )
                return 0, ""

            with (
                patch.object(convert_script, "_run", side_effect=fake_run),
                patch.object(convert_script, "_pdf_pages", return_value=1),
                patch.object(convert_script, "_find_musescore", return_value=None),
            ):
                rc = convert_script.main(
                    [str(pdf), "--pages", str(pages), "--outdir", str(outdir), "--no-mscz", "--no-pdf", "--review"]
                )
            self.assertEqual(rc, 0)
            manifest = json.loads((outdir / "delivery.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["review_exit"], 0)
            self.assertEqual(manifest["review_outdir"], str((outdir / "review").resolve()))
            review_cmds = [c for c in recorded if any(str(part).endswith("review.py") for part in c)]
            self.assertEqual(len(review_cmds), 1)
            self.assertIn("--skip-facts", review_cmds[0])


if __name__ == "__main__":
    unittest.main()
