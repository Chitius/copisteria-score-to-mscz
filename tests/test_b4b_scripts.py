"""Batch 4b-2 regressions: cross-script interface drift and the page-probe tray of traps.

Every test here failed against the audit's baseline for the reason in its docstring:

* ``scripts/review.py`` had no ``--arranger`` while ``scripts/convert.py`` did, so an arranger
  credit could only be delivered through the convert path.
* ``scorepipe/review/stages.py`` checked ``check_source_hashes`` for ``--patches`` but not for
  ``--corrections``, so a corrections file written against another PDF was applied silently.
* ``scripts/convert.py`` crashed with a bare ``FileNotFoundError`` on a missing ``--env`` while
  ``scripts/preflight.py`` only warned — an explicit path must be an error, an autodetected
  ``env.local.json`` must not.
* ``scripts/review_sheet.py`` ignored ``--env``/``env.local.json`` entirely.
* ``scripts/page_probe.py`` matched page files by literal name (``page-3.png``), so a 10-page
  ``pdftoppm`` export (``page-01.png`` .. ``page-10.png``) and copisteria's ``<stem>_p01_r90.png``
  were invisible; leaving ``--page`` out raised an uncaught ``TypeError``.
* ``scripts/preflight.py`` did not probe ``pdftotext``/``pdftocairo`` although
  ``references/environment.md`` lists them as optional tools.
* PDF-points bboxes were converted with a fixed 150 dpi although copisteria renders the OMR pages
  at 300 dpi (capped per page), which cropped half of the page.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from scorepipe import copisteria
from scorepipe.bbox_probe import (
    check_bbox_alignment,
    crop_page,
    discover_detection_image_sizes,
    discover_detection_paths,
    discover_detections,
    discover_page_images,
    image_dpi,
    resolve_dpi,
)
from scripts import convert as convert_script
from scripts import preflight as preflight_script
from scripts import review as review_script
from scripts import review_sheet as review_sheet_script

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"
ENV_VARIABLES = ("SCOREPIPE_PYTHON", "COPISTERIA_PYTHON", "COPISTERIA_REPO", "MUSESCORE_EXE")


@contextmanager
def isolated_environment(**values):
    """Set exactly the SCOREPIPE_*/COPISTERIA_* variables a test needs (as in test_b2_scripts)."""
    saved = {name: os.environ.get(name) for name in ENV_VARIABLES}
    for name in ENV_VARIABLES:
        os.environ.pop(name, None)
    try:
        for name, value in values.items():
            os.environ[name] = value
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


class _TempCase(unittest.TestCase):
    def _tmp(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)


def _page_png(path: Path, size: tuple[int, int] = (40, 60), *, dpi: int | None = None) -> Path:
    image = Image.new("L", size, 255)
    if dpi is None:
        image.save(path)
    else:
        image.save(path, dpi=(dpi, dpi))
    return path


def _run_page_probe(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(PAGE_PROBE), *args],
        capture_output=True,
        text=True,
        check=False,
    )


# ---------------------------------------------------------------------------
# review.py --arranger (same channel as convert.py)
# ---------------------------------------------------------------------------


class ReviewArrangerCreditTest(_TempCase):
    """``review.py`` lacked ``--arranger``: the credit it must write is the facts one."""

    def _drive_review(self, work: Path, extra_args: list[str]) -> tuple[int, Path]:
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}), encoding="utf-8"
        )
        env_file = work / "env.local.json"
        env_file.write_text("{}", encoding="utf-8")
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"

        def fake_run(command, cwd):
            if "scorepipe.cli" in command:
                musicxml = Path(command[command.index("-o") + 1])
                musicxml.parent.mkdir(parents=True, exist_ok=True)
                musicxml.write_text("musicxml", encoding="utf-8")
                Path(command[command.index("--report") + 1]).write_text(
                    json.dumps({"verifier": []}), encoding="utf-8"
                )
                if "--mscz-out" in command:
                    Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 0
            Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
            return 0

        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", return_value=1),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", side_effect=fake_run),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts),
                    "--outdir",
                    str(outdir),
                    "--env",
                    str(env_file),
                    "--musescore",
                    "musescore",
                    "--no-mechanical",
                    "--no-forced-truncation",
                    "--no-sheets",
                    "--allow-incomplete-delivery",
                    *extra_args,
                ]
            )
        return code, outdir

    def test_arranger_reaches_the_facts_credits_in_printed_order(self):
        work = self._tmp()
        code, outdir = self._drive_review(
            work,
            ["--title", "T", "--composer", "C", "--arranger", "A"],
        )

        self.assertEqual(code, 0, code)
        facts = json.loads((outdir / "facts.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [(credit["type"], credit["text"]) for credit in facts["credits"]],
            [("title", "T"), ("composer", "C"), ("arranger", "A")],
        )

    def test_arranger_alone_still_produces_a_facts_credit(self):
        work = self._tmp()
        code, outdir = self._drive_review(work, ["--arranger", "Arranged by Someone"])

        self.assertEqual(code, 0, code)
        facts = json.loads((outdir / "facts.json").read_text(encoding="utf-8"))
        self.assertEqual(facts["credits"], [{"type": "arranger", "text": "Arranged by Someone"}])

    def test_the_parser_exposes_arranger_like_convert(self):
        parser = review_script._build_parser()
        args = parser.parse_args(["x.pdf", "--pages", "p", "--outdir", "o", "--arranger", "A"])
        self.assertEqual(args.arranger, "A")


# ---------------------------------------------------------------------------
# --corrections must pass the same source-hash gate as --patches
# ---------------------------------------------------------------------------


class CorrectionsSourceHashTest(_TempCase):
    """``--corrections`` loaded the envelope and threw it away, skipping check_source_hashes."""

    def _drive(self, work: Path, corrections_payload) -> tuple[int, dict]:
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir(parents=True, exist_ok=True)
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}), encoding="utf-8"
        )
        env_file = work / "env.local.json"
        env_file.write_text("{}", encoding="utf-8")
        corrections = work / "corrections.json"
        corrections.write_text(json.dumps(corrections_payload), encoding="utf-8")
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"

        with (
            patch.object(review_script, "_pdf_pages", return_value=1),
            patch.object(review_script, "_render_pages", return_value=1),
            patch.object(review_script, "find_musescore", return_value="musescore"),
            patch.object(review_script, "_run", return_value=0),
        ):
            code = review_script.main(
                [
                    str(source),
                    "--pages",
                    str(pages),
                    "--facts-dir",
                    str(facts),
                    "--outdir",
                    str(outdir),
                    "--env",
                    str(env_file),
                    "--musescore",
                    "musescore",
                    "--corrections",
                    str(corrections),
                    "--no-mechanical",
                    "--no-forced-truncation",
                    "--no-sheets",
                    "--allow-incomplete-delivery",
                ]
            )
        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        return code, report

    def test_corrections_for_another_pdf_are_blocked(self):
        work = self._tmp()
        code, report = self._drive(work, {"producer": {"pdf_sha256": "0" * 64}, "corrections": []})

        self.assertEqual(code, 2)
        self.assertFalse(report["ready"])
        self.assertIn(
            "correction: source_pdf_sha256 mismatch", "\n".join(report["blockers"])
        )

    def test_corrections_for_this_pdf_pass_the_gate(self):
        work = self._tmp()
        digest = hashlib.sha256(b"draft").hexdigest()
        code, report = self._drive(
            work, {"source_pdf_sha256": digest, "corrections": []}
        )

        self.assertEqual(code, 0, report["blockers"])  # the hash gate must not fire here
        self.assertFalse(
            any("source_pdf_sha256 mismatch" in blocker for blocker in report["blockers"])
        )

    def test_a_plain_corrections_list_needs_no_envelope(self):
        work = self._tmp()
        code, report = self._drive(work, [])

        self.assertEqual(code, 0, report["blockers"])
        self.assertFalse(
            any("source_pdf_sha256" in blocker for blocker in report["blockers"]), report["blockers"]
        )


# ---------------------------------------------------------------------------
# --env: explicit missing file is an error, autodetected missing file is not
# ---------------------------------------------------------------------------


class ExplicitEnvFileTest(_TempCase):
    """``convert.py`` crashed on a missing ``--env``; ``preflight.py`` only warned."""

    EXPECTED = "error: env file not found: {path}"

    def _convert(self, work: Path, env: str | None) -> tuple[int, str, str]:
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        outdir = work / "out"
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = [str(source), "--pages", str(pages), "--outdir", str(outdir)]
        if env is not None:
            argv.extend(["--env", env])
        with (
            patch.object(convert_script, "_run", return_value=(0, "")),
            patch.object(convert_script, "_pdf_pages", return_value=None),
            patch.object(convert_script, "_find_musescore", return_value=None),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = convert_script.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_convert_rejects_an_explicitly_missing_env_file(self):
        work = self._tmp()
        missing = work / "nope.json"
        code, _out, err = self._convert(work, str(missing))

        self.assertEqual(code, 1)
        self.assertIn(self.EXPECTED.format(path=missing), err)
        self.assertFalse((work / "out" / "delivery.json").exists())

    def test_preflight_rejects_an_explicitly_missing_env_file(self):
        work = self._tmp()
        missing = work / "nope.json"
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = preflight_script.main(["--env", str(missing), "--json"])

        self.assertEqual(code, 1)
        self.assertIn(self.EXPECTED.format(path=missing), stderr.getvalue())
        self.assertEqual(stdout.getvalue().strip(), "")

    def test_review_sheet_rejects_an_explicitly_missing_env_file(self):
        work = self._tmp()
        missing = work / "nope.json"
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = review_sheet_script.main(["--pages", str(pages), "--env", str(missing)])

        self.assertEqual(code, 1)
        self.assertIn(self.EXPECTED.format(path=missing), stderr.getvalue())

    def test_a_missing_autodetected_env_file_is_just_no_defaults(self):
        work = self._tmp()
        with patch.object(convert_script, "_default_env_file", return_value=None):
            code, _out, err = self._convert(work, None)

        self.assertEqual(code, 0, err)
        self.assertNotIn("env file not found", err)

    def test_load_env_tolerates_a_missing_path(self):
        work = self._tmp()
        self.assertEqual(preflight_script.load_env(work / "nope.json"), {})
        self.assertEqual(preflight_script.load_env(None), {})


# ---------------------------------------------------------------------------
# review_sheet.py --env / env.local.json
# ---------------------------------------------------------------------------


class ReviewSheetEnvTest(_TempCase):
    """``review_sheet.py`` had no way to receive the MuseScore path ``preflight.py --save`` found."""

    def _pages(self, work: Path) -> Path:
        pages = work / "pages"
        pages.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        (pages / "page1.reading.json").write_text("{}", encoding="utf-8")
        _page_png(pages / "page1.png", (40, 60))
        return pages

    def _run(self, work: Path, argv: list[str], *, raw: bool = True) -> tuple[int, dict, str]:
        pages = self._pages(work)
        out = work / "sheet"
        seen: dict = {}

        def fake_review_sheets(pages_arg, out_arg, **kwargs):
            seen.update(kwargs)
            seen["pages"] = len(pages_arg)
            return {
                "status": "complete",
                "pages": 1,
                "requested_pages": 1,
                "outputs": {"pages": [], "markdown": str(out / "review_sheet.md")},
                "failures": [],
            }

        stdout = io.StringIO()
        with (
            patch.object(review_sheet_script.proof_sheet, "review_sheets", side_effect=fake_review_sheets),
            patch.object(review_sheet_script, "find_musescore", side_effect=lambda explicit: explicit) as probe,
            patch.object(review_sheet_script, "_default_env_file", return_value=None),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stdout),
        ):
            command = ["--pages", str(pages), "--out", str(out), *argv]
            if raw:
                command.append("--raw-pages")
            code = review_sheet_script.main(command)
            seen["probe"] = probe.call_args
        return code, seen, stdout.getvalue()

    def test_env_file_supplies_the_musescore_path(self):
        work = self._tmp()
        env_file = work / "env.local.json"
        env_file.write_text(json.dumps({"musescore": "file-mscore"}), encoding="utf-8")

        with isolated_environment():
            code, seen, text = self._run(work, ["--env", str(env_file)])

        self.assertEqual(code, 0, text)
        self.assertEqual(seen["probe"].args[0], "file-mscore")
        self.assertEqual(seen["musescore"], "file-mscore")

    def test_cli_musescore_beats_the_env_file(self):
        work = self._tmp()
        env_file = work / "env.local.json"
        env_file.write_text(json.dumps({"musescore": "file-mscore"}), encoding="utf-8")

        with isolated_environment():
            code, seen, text = self._run(work, ["--env", str(env_file), "--musescore", "cli-mscore"])

        self.assertEqual(code, 0, text)
        self.assertEqual(seen["musescore"], "cli-mscore")

    def test_environment_variable_beats_the_env_file(self):
        work = self._tmp()
        env_file = work / "env.local.json"
        env_file.write_text(json.dumps({"musescore": "file-mscore"}), encoding="utf-8")

        with isolated_environment(MUSESCORE_EXE="env-mscore"):
            code, seen, text = self._run(work, ["--env", str(env_file)])

        self.assertEqual(code, 0, text)
        self.assertEqual(seen["musescore"], "env-mscore")

    def test_default_mode_requires_a_final_score(self):
        work = self._tmp()
        with self.assertRaises(SystemExit) as raised:
            self._run(work, [], raw=False)
        self.assertEqual(raised.exception.code, 2)

    def test_default_mode_requires_musescore(self):
        work = self._tmp()
        shutil.copyfile(FIXTURE, work / "score.musicxml")
        with self.assertRaises(SystemExit) as raised:
            self._run(work, [], raw=False)
        self.assertEqual(raised.exception.code, 2)


# ---------------------------------------------------------------------------
# review_sheet.py numeric page order
# ---------------------------------------------------------------------------


class ReviewSheetPageOrderTest(_TempCase):
    def test_page_stems_are_ordered_numerically_past_nine(self):
        pages = self._tmp()
        for stem in ("p10", "p2", "p1"):
            (pages / f"{stem}.musicxml").write_text("", encoding="utf-8")
            (pages / f"{stem}.reading.json").write_text("{}", encoding="utf-8")

        self.assertEqual(review_sheet_script._stems(pages), ["p1", "p2", "p10"])


# ---------------------------------------------------------------------------
# page_probe.py page-number matching (zero padding + rotation suffix)
# ---------------------------------------------------------------------------


class PageImageResolutionTest(_TempCase):
    """Literal-name matching missed ``page-01.png`` and copisteria's ``_p01_r90`` suffix."""

    def test_zero_padded_pages_resolve_numerically(self):
        work = self._tmp()
        pages = work / "pages"
        pages.mkdir()
        for page in range(1, 11):
            _page_png(pages / f"page-{page:02d}.png")
        out = work / "crop.png"

        result = _run_page_probe(
            "crop", "--pages-dir", str(pages), "--page", "1", "--bbox", "0", "0", "4", "4", "-o", str(out)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.is_file())

    def test_three_digit_padding_and_unpadded_names_agree(self):
        work = self._tmp()
        for name in ("page-1.png", "page-001.png", "input_p001.png"):
            directory = work / Path(name).stem
            directory.mkdir()
            _page_png(directory / name)
            out = work / f"{Path(name).stem}.crop.png"
            result = _run_page_probe(
                "crop",
                "--pages-dir",
                str(directory),
                "--page",
                "1",
                "--bbox",
                "0",
                "0",
                "4",
                "4",
                "-o",
                str(out),
            )
            self.assertEqual(result.returncode, 0, f"{name}: {result.stderr}")
            self.assertTrue(out.is_file())

    def test_rotation_suffix_is_the_same_page(self):
        work = self._tmp()
        pages = work / "pages"
        pages.mkdir()
        _page_png(pages / "input_30f7e226a2_p01_r90.png", (60, 40))
        out = work / "crop.png"

        result = _run_page_probe(
            "crop", "--pages-dir", str(pages), "--page", "1", "--bbox", "0", "0", "4", "4", "-o", str(out)
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_unrotated_image_wins_over_the_rotated_one(self):
        work = self._tmp()
        pages = work / "pages"
        pages.mkdir()
        _page_png(pages / "input_p01.png", (100, 200))
        _page_png(pages / "input_p01_r90.png", (200, 100))
        out = work / "grid.png"

        result = _run_page_probe("grid", "--pages-dir", str(pages), "--page", "1", "-o", str(out))

        self.assertEqual(result.returncode, 0, result.stderr)
        with Image.open(out) as canvas:
            # render_grid pads a full-page grid by 60x40; only the unrotated raster is 100x200.
            self.assertEqual(canvas.size, (160, 240))

    def test_page_is_discovered_when_the_directory_holds_one_page(self):
        work = self._tmp()
        pages = work / "pages"
        pages.mkdir()
        _page_png(pages / "source-3.png")
        out = work / "crop.png"

        result = _run_page_probe(
            "crop", "--pages-dir", str(pages), "--bbox", "0", "0", "4", "4", "-o", str(out)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.is_file())

    def test_a_multi_page_directory_without_page_exits_2_and_lists_pages(self):
        work = self._tmp()
        pages = work / "pages"
        pages.mkdir()
        for page in (1, 2, 3):
            _page_png(pages / f"page-{page}.png")

        result = _run_page_probe(
            "crop", "--pages-dir", str(pages), "--bbox", "0", "0", "4", "4", "-o", str(work / "x.png")
        )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--page is required", result.stderr)
        self.assertIn("1, 2, 3", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_an_empty_page_directory_is_a_clear_error(self):
        work = self._tmp()
        pages = work / "pages"
        pages.mkdir()

        result = _run_page_probe(
            "crop", "--pages-dir", str(pages), "--page", "1", "--bbox", "0", "0", "4", "4",
            "-o", str(work / "x.png"),
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("no page image found", result.stderr)

    def test_detection_files_resolve_numerically_and_through_rotation(self):
        work = self._tmp()
        dets_dir = work / "pages"
        dets_dir.mkdir()
        dets = [{"cls": "noteheadBlack", "xyxy": [10, 10, 20, 20], "conf": 0.9}]
        (dets_dir / "score_p010.dets_v7_1856.json").write_text(json.dumps(dets), encoding="utf-8")
        (dets_dir / "score_p01_r90.dets_v7_1856.json").write_text(json.dumps(dets), encoding="utf-8")

        for page in ("10", "1"):
            result = _run_page_probe("notes", "--dets-dir", str(dets_dir), "--page", page, "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("noteheadBlack", result.stdout)

    def test_detections_json_follows_the_page_when_it_is_the_only_one(self):
        work = self._tmp()
        dets_dir = work / "pages"
        dets_dir.mkdir()
        (dets_dir / "score_p01.dets.json").write_text(
            json.dumps([{"cls": "noteheadBlack", "xyxy": [1, 1, 2, 2]}]), encoding="utf-8"
        )

        result = _run_page_probe("notes", "--dets-dir", str(dets_dir), "--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("noteheadBlack", result.stdout)


class RotationAwareDiscoveryTest(_TempCase):
    """``bbox_probe.discover_page_images``/``discover_detections`` must see the same files."""

    def test_rotation_suffix_is_mapped_to_its_page(self):
        work = self._tmp()
        _page_png(work / "score_p01.png")
        _page_png(work / "score_p02_r270.png", (60, 40))

        found = discover_page_images(work)

        self.assertEqual(sorted(found), [1, 2])
        self.assertEqual(found[1].name, "score_p01.png")
        self.assertEqual(found[2].name, "score_p02_r270.png")

    def test_unrotated_beats_rotated_for_the_same_page(self):
        work = self._tmp()
        _page_png(work / "score_p01_r90.png", (60, 40))
        _page_png(work / "score_p01.png")

        self.assertEqual(discover_page_images(work)[1].name, "score_p01.png")

    def test_detections_and_sizes_follow_the_rotated_raster(self):
        work = self._tmp()
        _page_png(work / "score_p01_r90.png", (60, 40))
        (work / "score_p01_r90.dets_v7_1856.json").write_text(
            json.dumps([{"cls": "barLine", "xyxy": [1, 1, 2, 2]}]), encoding="utf-8"
        )

        self.assertEqual(sorted(discover_detection_paths(work)), [1])
        self.assertEqual(sorted(discover_detections(work)), [1])
        self.assertEqual(discover_detection_image_sizes(work)[1], (60, 40))


# ---------------------------------------------------------------------------
# dpi inference: pHYs first, then --dpi, then 150
# ---------------------------------------------------------------------------


class ImageDpiTest(_TempCase):
    """The fixed 150 dpi default cropped half of a 300 dpi page."""

    def test_a_png_written_with_300_dpi_reads_back_as_300(self):
        work = self._tmp()
        page = _page_png(work / "a4-300.png", (620, 880), dpi=300)

        self.assertEqual(image_dpi(page), 300.0)
        self.assertEqual(image_dpi(page, 72), 300.0)

    def test_a_png_without_phys_falls_back(self):
        work = self._tmp()
        page = _page_png(work / "bare.png", (620, 880))

        self.assertEqual(image_dpi(page), 150.0)
        self.assertEqual(image_dpi(page, 72), 72.0)

    def test_an_already_open_image_is_accepted(self):
        work = self._tmp()
        page = _page_png(work / "a4-300.png", (620, 880), dpi=300)
        with Image.open(page) as opened:
            self.assertEqual(image_dpi(opened), 300.0)

    def test_a_missing_or_unreadable_path_falls_back(self):
        work = self._tmp()
        non_image = work / "notes.txt"
        non_image.write_text("not a png", encoding="utf-8")

        self.assertEqual(image_dpi(work / "missing.png"), 150.0)
        self.assertEqual(image_dpi(non_image, 96), 96.0)
        self.assertEqual(resolve_dpi(None, work / "missing.png"), 150.0)

    def test_resolve_dpi_prefers_the_explicit_value_and_ignores_it_for_pixels(self):
        work = self._tmp()
        page = _page_png(work / "a4-300.png", (620, 880), dpi=300)

        self.assertEqual(resolve_dpi(200, page, "pdf-points"), 200.0)
        self.assertEqual(resolve_dpi(None, page, "pdf-points"), 300.0)
        self.assertEqual(resolve_dpi(None, page, "image-px"), 150.0)


class CropDpiInferenceTest(_TempCase):
    """``crop_page``/``page_probe crop`` must use the page's own resolution when ``--dpi`` is absent."""

    def test_a_300_dpi_page_crops_the_full_page_not_half_of_it(self):
        work = self._tmp()
        page = _page_png(work / "page.png", (620, 880), dpi=300)

        crop = crop_page(page, [0, 0, 144, 204])  # 144x204 pt = 2x2.83 in = 600x850 px at 300 dpi

        self.assertEqual(crop.size, (600, 850))

    def test_an_explicit_dpi_still_wins(self):
        work = self._tmp()
        page = _page_png(work / "page.png", (620, 880), dpi=300)

        self.assertEqual(crop_page(page, [0, 0, 72, 72], dpi=150).size, (150, 150))
        self.assertEqual(crop_page(page, [0, 0, 72, 72], dpi=300).size, (300, 300))

    def test_the_cli_infers_and_falls_back(self):
        work = self._tmp()
        tagged = _page_png(work / "tagged.png", (620, 880), dpi=300)
        bare = _page_png(work / "bare.png", (620, 880))

        cases = (
            (tagged, [], (300, 300)),
            (bare, [], (150, 150)),
            (bare, ["--dpi", "200"], (200, 200)),
        )
        for image, extra, expected in cases:
            out = work / f"{image.stem}-{'-'.join(extra) or 'auto'}.png"
            result = _run_page_probe(
                "crop", "--image", str(image), "--bbox", "0", "0", "72", "72", *extra, "-o", str(out)
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(out) as crop:
                self.assertEqual(crop.size, expected, f"{image.name} {extra}")

    def test_bbox_alignment_infers_the_page_dpi_when_it_is_not_given(self):
        work = self._tmp()
        page = work / "page.png"
        image = Image.new("L", (2480, 3509), 255)
        image.paste(0, (1200, 1000, 1400, 1200))  # ink at 288..336 pt x 240..288 pt at 300 dpi
        image.save(page, dpi=(300, 300))
        items = [
            (
                "marks[0]",
                {"op": "ottava", "page": 1, "bbox": [288, 240, 336, 288], "bbox_space": "pdf-points"},
            )
        ]

        self.assertEqual(check_bbox_alignment(items, page_images={1: page}), [])
        # An explicit 150 dpi keeps the old, fixed-factor reading, which lands on blank paper.
        warnings = check_bbox_alignment(items, page_images={1: page}, dpi=150)
        self.assertTrue(any("contains no ink" in warning for warning in warnings), warnings)


class CopisteriaRasterDpiTest(_TempCase):
    """copisteria must record the points-to-pixels factor it actually produced."""

    def test_raster_dpi_is_pixels_per_point_times_72(self):
        self.assertEqual(copisteria.raster_dpi((144.0, 204.0), (600, 850)), (300.0, 300.0))
        self.assertIsNone(copisteria.raster_dpi(None, (600, 850)))
        self.assertIsNone(copisteria.raster_dpi((0.0, 0.0), (600, 850)))
        # a /Rotate 90 page is saved rotated, so the axes swap with it
        self.assertEqual(copisteria.raster_dpi((144.0, 204.0), (850, 600), turn=90), (300.0, 300.0))

    def test_extracted_pages_carry_their_real_dpi(self):

        work = self._tmp()
        pdf = work / "Sample.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        out = work / "pages"

        def fake_pdftoppm(_pdf, number, prefix, dpi):
            target = prefix.parent / f"{prefix.name}-{number}.png"
            Image.new("RGB", (600, 850), (255, 255, 255)).save(target)
            return [target]

        with (
            patch.object(copisteria, "pdf_page_count", return_value=1),
            patch.object(copisteria, "pdf_page_rotations", return_value={1: 0}),
            patch.object(copisteria, "pdf_page_sizes", return_value={1: (144.0, 204.0)}),
            patch.object(copisteria, "_run_pdfimages", return_value=[]),
            patch.object(copisteria, "_run_pdftoppm", side_effect=fake_pdftoppm),
        ):
            paths = copisteria.extract_pdf_pages(pdf, out)

        with Image.open(paths[0]) as saved:
            self.assertEqual(saved.size, (600, 850))
            self.assertEqual(image_dpi(saved), 300.0)
        self.assertEqual(image_dpi(paths[0]), 300.0)


# ---------------------------------------------------------------------------
# preflight.py: pdftotext / pdftocairo are optional poppler tools
# ---------------------------------------------------------------------------


class PreflightPopplerToolsTest(_TempCase):
    """``references/environment.md`` lists both as optional; the probe table did not."""

    def _args(self, work: Path):
        return preflight_script.argparse.Namespace(
            repo=None,
            converter=None,
            python="py",
            omr_python="omr-py",
            musescore=None,
        )

    def _which(self, name: str) -> str | None:
        return f"/poppler/bin/{name}" if name in ("pdftotext", "pdftocairo") else None

    def test_probe_reports_pdftotext_and_pdftocairo_as_optional(self):
        work = self._tmp()
        with (
            patch.object(preflight_script, "_run", return_value=(True, "ok")),
            patch.object(preflight_script, "_find_musescore", return_value=None),
            patch.object(preflight_script, "_find_repo", return_value=None),
            patch.object(preflight_script.shutil, "which", side_effect=self._which),
        ):
            checks = preflight_script.probe(self._args(work), {})

        by_name = {check.name: check for check in checks}
        for tool in ("pdftotext", "pdftocairo"):
            self.assertIn(tool, by_name)
            self.assertTrue(by_name[tool].ok)
            self.assertFalse(by_name[tool].required)

    def test_json_output_contains_the_new_tools(self):
        work = self._tmp()
        repo = work / "copisteria"
        (repo / "src").mkdir(parents=True)
        env_file = work / "env.local.json"
        env_file.write_text("{}", encoding="utf-8")
        stdout = io.StringIO()
        with (
            patch.object(preflight_script, "_run", return_value=(True, "ok")),
            patch.object(preflight_script, "_find_musescore", return_value=None),
            patch.object(preflight_script, "_find_repo", return_value=repo),
            patch.object(preflight_script.shutil, "which", side_effect=self._which),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = preflight_script.main(["--env", str(env_file), "--json"])

        checks = json.loads(stdout.getvalue())
        names = [check["name"] for check in checks]
        self.assertEqual(code, 1, "missing OMR weights and core poppler tools now fail the gate")
        self.assertIn("pdftotext", names)
        self.assertIn("pdftocairo", names)


if __name__ == "__main__":
    unittest.main()
