"""Batch 4b-4: probabilities as JSON integers, render-page order, caption fonts, TOC pages.

Each test here pins one of the four medium-severity audit items in the visual/confidence path:
a probability written back as ``0``/``1`` must still score, ``page-10`` must not sort before
``page-2``, a CJK caption must get a font that can draw it, and a contents list longer than one
page must paginate instead of running off the canvas.
"""

from __future__ import annotations

import importlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scorepipe.confidence import classify, plan, summarise
from scorepipe.proof_sheet import build_cover_pages, page_sort_key
from scorepipe.proof_sheet import pdf as sheet_pdf
from scorepipe.proof_sheet.compose import _covers, _cjk_font_names, _font, _text_runs
from scorepipe.proof_sheet.compose import compose as sheet_compose
from scorepipe.proof_sheet.models import DESIGN_WIDTH

COMPOSE_MODULE = importlib.import_module("scorepipe.proof_sheet.compose")


def _page_image(path: Path, size: tuple[int, int] = (40, 40)) -> Path:
    from PIL import Image

    Image.new("RGB", size, (255, 255, 255)).save(path)
    return path


def _reading(path: Path) -> Path:
    path.write_text(
        json.dumps({"tokens": {"1": {"real": {"p": 0.5}}}, "changes": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# 1. a probability written as a JSON integer
# ---------------------------------------------------------------------------


class IntegerProbabilityTest(unittest.TestCase):
    def test_integer_zero_and_one_score_like_their_float_forms(self):
        self.assertEqual(summarise({"cls": {"p": 0}}), summarise({"cls": {"p": 0.0}}))
        self.assertEqual(summarise({"cls": {"p": 1}}), summarise({"cls": {"p": 1.0}}))
        self.assertEqual(summarise({"chord": 0}), summarise({"chord": 0.0}))
        self.assertEqual(summarise({"chord": 1}), summarise({"chord": 1.0}))

    def test_a_json_file_that_wrote_one_as_an_int_still_flags_the_symbol(self):
        tokens = json.loads('{"7": {"real": {"p": 0}}, "8": {"cls": {"p": 1}}}')
        self.assertIsInstance(tokens["7"]["real"]["p"], int)
        result = summarise(tokens["7"])
        self.assertEqual(result["reasons"][0]["head"], "real")
        self.assertEqual(classify(result["score"], result["reasons"]), "existence")
        self.assertEqual(summarise(tokens["8"]), {"score": 0.0, "reasons": []})

    def test_booleans_are_not_probabilities(self):
        self.assertEqual(summarise({"cls": {"p": True}}), {"score": 0.0, "reasons": []})
        self.assertEqual(summarise({"cls": {"p": False}}), {"score": 0.0, "reasons": []})
        self.assertEqual(summarise({"chord": True}), {"score": 0.0, "reasons": []})

    def test_a_value_outside_zero_to_one_is_not_a_probability(self):
        self.assertEqual(summarise({"cls": {"p": 1.4}}), {"score": 0.0, "reasons": []})
        self.assertEqual(summarise({"cls": {"p": -0.2}}), {"score": 0.0, "reasons": []})
        self.assertEqual(summarise({"cls": {"p": "0.5"}}), {"score": 0.0, "reasons": []})

    def test_the_half_probability_case_is_unchanged(self):
        result = summarise({"real": {"p": 0.5}})
        self.assertEqual(result["score"], 2.0)
        low = summarise({"cls": {"det": "note", "v": "note", "p": 0.5}})
        self.assertGreater(low["score"], 0)
        self.assertEqual(low["reasons"][0]["head"], "cls")


# ---------------------------------------------------------------------------
# 2. render pages past nine
# ---------------------------------------------------------------------------


class RenderPageOrderTest(unittest.TestCase):
    def test_the_shared_key_reads_the_last_number_in_the_name(self):
        names = [Path(name) for name in ("page-10.png", "page-2.png", "page-1.png")]
        self.assertEqual(
            [path.name for path in sorted(names, key=page_sort_key)],
            ["page-1.png", "page-2.png", "page-10.png"],
        )
        self.assertEqual(page_sort_key(Path("render_09.png")), (9, "render_09.png"))
        self.assertEqual(page_sort_key(Path("score.p7.png")), (7, "score.p7.png"))
        self.assertEqual(page_sort_key(Path("cover.png")), (0, "cover.png"))

    def test_plan_pairs_past_nine_renders_in_page_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readings = root / "work" / "copisteria"
            readings.mkdir(parents=True)
            rendered = root / "rendered"
            rendered.mkdir()
            for number in range(1, 12):
                _reading(readings / f"page-{number}.reading.json")
                _page_image(rendered / f"page-{number}.png")

            jobs = plan(work_dir=root / "work", rendered_dir=rendered, positional_rendered=True)

        expected = [f"page-{number}" for number in range(1, 12)]
        self.assertEqual([job.stem for job in jobs], expected)
        self.assertEqual([job.rendered.name for job in jobs], [f"{stem}.png" for stem in expected])


# ---------------------------------------------------------------------------
# 3. the caption font follows the caption's script
# ---------------------------------------------------------------------------


def _load_font(name: str, size: int = 24):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return None


class CaptionFontTest(unittest.TestCase):
    CHINESE = "Sample - 简体中文.pdf"
    HANGUL = "가상의 악보 - Song 악보(최종).pdf"
    WIDTH = 1200

    def _compose_and_record(self):
        from PIL import Image

        calls: list[tuple[int, str | None]] = []
        real_font = _font

        def recorder(size, text=None):
            font = real_font(size, text)
            calls.append((size, text, font))
            return font

        left = Image.new("RGB", (600, 800), (255, 255, 255))
        right = Image.new("RGB", (600, 800), (250, 250, 250))
        # ``scorepipe.proof_sheet.compose`` is shadowed by the re-exported ``compose`` function;
        # patch the explicitly imported module object so Python 3.10 resolves the same target.
        with patch.object(COMPOSE_MODULE, "_font", side_effect=recorder):
            canvas = sheet_compose(
                left,
                right,
                self.CHINESE,
                self.HANGUL,
                red=0,
                yellow=0,
                length_count=0,
                width=self.WIDTH,
            )
        left.close()
        right.close()
        return canvas, calls

    def _caption_fonts(self, calls) -> list[tuple[str, object]]:
        caption_size = round(24 * self.WIDTH / DESIGN_WIDTH)
        return [(text, font) for size, text, font in calls if size == caption_size]

    def _require_covering_face(self, text: str) -> None:
        """Skip only on a host with no CJK face at all, so a real regression cannot skip away."""
        size = round(24 * self.WIDTH / DESIGN_WIDTH)
        for name in _cjk_font_names(text):
            face = _load_font(name, size)
            if face is not None and _covers(face, text):
                return
        self.skipTest(f"no installed font covers {text!r}")

    def test_each_caption_run_is_measured_with_its_own_text(self):
        """A caption mixing Han and Hangul is drawn run by run, so each run reaches ``_font``.

        Batch 5 replaced the single-face-per-caption call: no installed face covers both scripts,
        so the caption is cut into runs and each run picks its own face.  Asserting the whole
        caption string reaches ``_font`` would pin the behaviour that printed boxes.
        """
        canvas, calls = self._compose_and_record()
        canvas.close()
        texts = [text for text, _ in self._caption_fonts(calls)]
        for caption in (self.CHINESE, self.HANGUL):
            for _script, run_text in _text_runs(caption):
                self.assertIn(run_text, texts, f"caption run {run_text!r} never reached _font: {texts}")

    def test_every_chinese_caption_run_gets_a_font_that_covers_it(self):
        canvas, calls = self._compose_and_record()
        canvas.close()
        for _script, run_text in _text_runs(self.CHINESE):
            chosen = [font for text, font in self._caption_fonts(calls) if text == run_text][-1]
            if not _covers(chosen, run_text):
                self._require_covering_face(run_text)
                self.fail(f"{chosen.getname()} draws {run_text!r} as .notdef boxes")

    def test_every_hangul_caption_run_gets_a_font_that_covers_it(self):
        canvas, calls = self._compose_and_record()
        canvas.close()
        for _script, run_text in _text_runs(self.HANGUL):
            chosen = [font for text, font in self._caption_fonts(calls) if text == run_text][-1]
            if not _covers(chosen, run_text):
                self._require_covering_face(run_text)
                self.fail(f"{chosen.getname()} draws {run_text!r} as .notdef boxes")

    def test_a_chinese_caption_never_lands_on_the_hangul_face(self):
        malgun = _load_font("malgun.ttf")
        if malgun is None or _covers(malgun, "简"):
            self.skipTest("no Korean-only face that lacks simplified Chinese glyphs")
        canvas, calls = self._compose_and_record()
        canvas.close()
        han_run = next(run for _script, run in _text_runs(self.CHINESE) if "简" in run)
        chosen = [font for text, font in self._caption_fonts(calls) if text == han_run][-1]
        self.assertNotEqual(chosen.getname(), malgun.getname())
        reference = _font(round(24 * self.WIDTH / DESIGN_WIDTH), "简体中文")
        self.assertEqual(
            chosen.getname(),
            reference.getname(),
            "a Han caption must pick the same face the font tests expect for Han text",
        )


# ---------------------------------------------------------------------------
# 4. contents pages
# ---------------------------------------------------------------------------


def _entries(count: int) -> list[dict]:
    return [
        {
            "page": number,
            "pdf_page": number + 1,  # callers count one cover as PDF page 1
            "label": f"page-{number}",
            "measures": 8,
            "red": 0,
            "yellow": 0,
            "aligned": True,
        }
        for number in range(1, count + 1)
    ]


class ContentsPaginationTest(unittest.TestCase):
    SIZE = (3508, 2480)  # A4 landscape at 300 dpi

    def _geometry(self, *, has_source: bool = True, has_entries: bool = True) -> dict:
        return sheet_pdf._toc_geometry(self.SIZE, has_source=has_source, has_entries=has_entries)

    def test_a_full_page_of_rows_stays_above_the_footer_note(self):
        geometry = self._geometry()
        self.assertGreater(geometry["rows_per_page"], 1)
        last_row_bottom = geometry["rows_top"] + geometry["rows_per_page"] * geometry["row_height"]
        self.assertLessEqual(
            last_row_bottom,
            geometry["rows_bottom"],
            "a full contents page must end above the footer note",
        )
        self.assertLessEqual(geometry["note_y"], self.SIZE[1])

    def test_a_sixty_page_score_gets_several_contents_pages(self):
        entries = _entries(60)
        pages = build_cover_pages("Long score", "scan - 简体中文.pdf", entries)
        try:
            rows_per_page = self._geometry()["rows_per_page"]
            expected = -(-60 // rows_per_page)
            self.assertGreaterEqual(len(pages), 2)
            self.assertEqual(len(pages), expected)
            self.assertEqual(sum(sheet_pdf._paginate_rows(60, rows_per_page)), 60)
            for page in pages:
                self.assertEqual(page.size, self.SIZE)
                self.assertEqual(page.mode, "RGB")
        finally:
            for page in pages:
                page.close()

    def test_no_table_row_crosses_the_gap_before_the_footer_note(self):
        entries = _entries(60)
        pages = build_cover_pages("Long score", "scan.pdf", entries)
        try:
            geometry = self._geometry()
            gap_top = geometry["rows_bottom"]
            gap_bottom = geometry["note_y"] - round(sheet_pdf._NOTE_RULE_GAP * geometry["scale"])
            self.assertLess(gap_top, gap_bottom)
            for index, page in enumerate(pages, start=1):
                band = page.crop((0, gap_top, page.width, gap_bottom)).convert("L")
                try:
                    self.assertGreaterEqual(
                        band.getextrema()[0],
                        200,
                        f"contents page {index} draws outside the table area",
                    )
                finally:
                    band.close()
        finally:
            for page in pages:
                page.close()

    def test_extra_contents_pages_shift_the_printed_page_references(self):
        rows_per_page = self._geometry()["rows_per_page"]
        toc_pages = len(sheet_pdf._paginate_rows(60, rows_per_page))
        first = _entries(60)[0]
        self.assertEqual(first["pdf_page"], 2)
        self.assertEqual(sheet_pdf._toc_page_number(first, 1), 2, "one cover keeps the old numbers")
        self.assertEqual(sheet_pdf._toc_page_number(first, toc_pages), 2 + toc_pages - 1)
        last = _entries(60)[-1]
        self.assertEqual(sheet_pdf._toc_page_number(last, toc_pages), last["pdf_page"] + toc_pages - 1)

    def test_a_short_list_still_renders_one_page(self):
        pages = build_cover_pages("Short score", "scan.pdf", _entries(3))
        try:
            self.assertEqual(len(pages), 1)
        finally:
            for page in pages:
                page.close()

    def test_every_contents_page_is_bound_into_the_pdf(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            image = _page_image(work / "one.png", (400, 300))
            covers = [Image.new("RGB", (60, 40), (255, 255, 255)) for _ in range(2)]
            with patch.object(sheet_pdf, "build_cover_pages", return_value=covers):
                packet = sheet_pdf.write_sheet_pdf(
                    [image], work / "packet.pdf", title="Test", entries=_entries(1)
                )
            self.assertIsNotNone(packet)
            data = packet.read_bytes()
        self.assertEqual(data[:5], b"%PDF-")
        self.assertEqual(re.findall(rb"/Count (\d+)", data), [b"3"], "two contents pages plus one sheet")


if __name__ == "__main__":
    unittest.main()
