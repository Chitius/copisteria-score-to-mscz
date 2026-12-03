"""Batch 5: a caption that mixes CJK scripts is drawn run by run, one face per script.

``compose._font`` picks one face for a whole string, and no face installed on Windows covers both
simplified Han and Hangul (Malgun boxes the Han, msyh has no Hangul).  A caption such as
``右侧原始扫描 · 가상의 악보.pdf`` therefore used to fall back to Malgun and print its Chinese as
``.notdef`` boxes.  The fix cuts the caption into same-script runs, asks ``_font`` once per run, and
draws every run from one shared baseline (``top + ascent`` of the first run).
"""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scorepipe.proof_sheet.compose import (
    _covers,
    _cjk_font_names,
    _draw_caption,
    _font,
    _line_height,
    _run_layout,
    _script_of,
    _text_runs,
    _text_width,
)

COMPOSE_MODULE = importlib.import_module("scorepipe.proof_sheet.compose")

MIXED = "右侧原始扫描 · 가상의 악보.pdf"
TRULY_MIXED = "中文 가나"
HAN_CAPTION = "Sample - 简体中文.pdf"


def _load(name: str, size: int = 24):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return None


def _any_installed_face_covers(text: str, size: int = 24) -> bool:
    """False on a bare host with no CJK face at all -- only then may a test skip."""
    for name in _cjk_font_names(text):
        face = _load(name, size)
        if face is not None and _covers(face, text):
            return True
    return False


def _every_run_is_coverable(text: str, size: int = 24) -> bool:
    """True when some installed face can draw each run of ``text``."""
    return all(_any_installed_face_covers(run_text, size) for _script, run_text in _text_runs(text))


class _FakeFace:
    """A font stand-in with the two metrics the layout code reads."""

    def __init__(self, name: str, ascent: int, descent: int, advance: int):
        self.name = name
        self.ascent = ascent
        self.descent = descent
        self.advance = advance

    def getmetrics(self):
        return (self.ascent, self.descent)

    def getlength(self, text: str) -> int:
        return self.advance * len(text)

    def getname(self):
        return (self.name, "Regular")


HAN_FACE = _FakeFace("han", 20, 5, 10)
HANGUL_FACE = _FakeFace("hangul", 14, 6, 7)
COMMON_FACE = _FakeFace("common", 12, 4, 5)


def _fake_font(size: int, text: str | None = None):
    """Route a run to the fake face its dominant script would get."""
    scripts = {_script_of(character) for character in (text or "")}
    if "hangul" in scripts:
        return HANGUL_FACE
    if "han" in scripts:
        return HAN_FACE
    if "kana" in scripts:
        return HAN_FACE
    return COMMON_FACE


# ---------------------------------------------------------------------------
# 1. script classes and run splitting
# ---------------------------------------------------------------------------


class ScriptOfTest(unittest.TestCase):
    def test_each_cjk_family_has_its_own_class(self):
        self.assertEqual(_script_of("中"), "han")
        self.assertEqual(_script_of("\u3400"), "han", "CJK extension A")
        self.assertEqual(_script_of("\uf900"), "han", "CJK compatibility ideograph")
        self.assertEqual(_script_of("가"), "hangul")
        self.assertEqual(_script_of("\u1100"), "hangul", "Hangul Jamo")
        self.assertEqual(_script_of("\u3131"), "hangul", "Hangul compatibility Jamo")
        self.assertEqual(_script_of("ア"), "kana")
        self.assertEqual(_script_of("あ"), "kana")

    def test_spaces_punctuation_and_digits_are_common(self):
        for character in " ·.,:;!?()[]0123456789abcPDF_-":
            self.assertEqual(_script_of(character), "common", character)


class TextRunsTest(unittest.TestCase):
    def test_a_mixed_caption_splits_into_three_runs(self):
        self.assertEqual(
            _text_runs(MIXED),
            [("han", "右侧原始扫描"), ("hangul", " · 가상의 악보"), ("common", ".pdf")],
        )

    def test_a_caption_without_cjk_is_one_common_run(self):
        self.assertEqual(_text_runs("abc 123"), [("common", "abc 123")])

    def test_leading_punctuation_joins_the_run_it_introduces(self):
        self.assertEqual(_text_runs("·中文"), [("han", "·中文")])

    def test_a_real_cover_caption_keeps_its_ascii_prefix_on_the_han_run(self):
        self.assertEqual(_text_runs(HAN_CAPTION), [("han", "Sample - 简体中文"), ("common", ".pdf")])

    def test_adjacent_runs_of_the_same_script_stay_together(self):
        self.assertEqual(_text_runs("中文 ab 文가"), [("han", "中文 ab 文"), ("hangul", "가")])

    def test_empty_text_has_no_runs(self):
        self.assertEqual(_text_runs(""), [])


# ---------------------------------------------------------------------------
# 2. one _font call per run
# ---------------------------------------------------------------------------


class PerRunFontTest(unittest.TestCase):
    def _draw_and_record(self, text: str):
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (600, 80), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        calls: list[tuple[int, str | None]] = []
        real_font = _font

        def recorder(size, run_text=None):
            calls.append((size, run_text))
            return real_font(size, run_text)

        with patch.object(COMPOSE_MODULE, "_font", side_effect=recorder):
            _draw_caption(draw, text, 24, left=0, width=600, top=10, fill=(0, 0, 0))
        image.close()
        return calls

    def test_a_mixed_caption_asks_for_one_face_per_run(self):
        calls = self._draw_and_record(MIXED)
        self.assertGreaterEqual(len(calls), 2, f"one face for the whole line again: {calls}")
        self.assertEqual([text for _size, text in calls], [run for _script, run in _text_runs(MIXED)])

    def test_a_single_script_caption_still_asks_once(self):
        calls = self._draw_and_record("交付乐谱")
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0][1], "交付乐谱", "the caption text must reach _font")

    def test_a_hangul_caption_alone_asks_once(self):
        calls = self._draw_and_record("가상의 악보")
        self.assertEqual(len(calls), 1, calls)

    def test_a_glyphless_fallback_face_still_draws_every_run(self):
        """When no candidate covers a glyph, ``_font`` hands back a fallback: drawing must not raise."""
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", (600, 80), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        drawn: list[str | None] = []

        def fake_text(_self, xy, run_text=None, **kwargs):
            drawn.append(run_text)

        with patch.object(COMPOSE_MODULE, "_font", return_value=ImageFont.load_default()):
            with patch("PIL.ImageDraw.ImageDraw.text", fake_text):
                height = _draw_caption(draw, MIXED, 24, left=0, width=600, top=10, fill=(0, 0, 0))
        image.close()
        self.assertEqual(
            drawn,
            [run for _script, run in _text_runs(MIXED)],
            "a glyphless fallback must still draw every run instead of raising",
        )
        self.assertGreater(height, 0)


# ---------------------------------------------------------------------------
# 3. baseline alignment
# ---------------------------------------------------------------------------


class BaselineTest(unittest.TestCase):
    LEFT = 0
    WIDTH = 400
    TOP = 100
    #: What the first run's ink top is below the drawing origin (a real ``textbbox`` value).
    INK_TOP = 7

    def _draw_and_record(self, text: str):
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (self.WIDTH, 80), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        drawn: list[tuple[tuple[float, float], str, object]] = []

        def fake_text(_self, xy, run_text=None, **kwargs):
            drawn.append((xy, run_text, kwargs.get("font")))

        def fake_textbbox(_self, xy, run_text=None, **kwargs):
            return (0, self.INK_TOP, 10 * len(run_text or ""), 40)

        with patch("PIL.ImageDraw.ImageDraw.text", fake_text):
            with patch("PIL.ImageDraw.ImageDraw.textbbox", fake_textbbox):
                with patch.object(COMPOSE_MODULE, "_font", side_effect=_fake_font):
                    _draw_caption(
                        draw,
                        text,
                        24,
                        left=self.LEFT,
                        width=self.WIDTH,
                        top=self.TOP,
                        fill=(0, 0, 0),
                    )
        image.close()
        return drawn

    def test_every_run_hangs_from_the_first_runs_baseline(self):
        drawn = self._draw_and_record(TRULY_MIXED)
        self.assertEqual([run_text for _xy, run_text, _font in drawn], ["中文", " 가나"])
        y1 = drawn[0][0][1]
        y2 = drawn[1][0][1]
        self.assertEqual(
            y1 + self.INK_TOP,
            self.TOP,
            "the first run's ink top stays at the line top, as on the single-run path",
        )
        self.assertEqual(
            y2,
            y1 + HAN_FACE.ascent - HANGUL_FACE.ascent,
            "the second run must be pushed down to the shared baseline",
        )
        self.assertEqual(y1 + HAN_FACE.ascent, y2 + HANGUL_FACE.ascent)

    def test_the_single_run_path_places_its_ink_top_the_same_way(self):
        """A one-run caption is drawn by the old arithmetic, so both paths agree on ink top."""
        with patch.object(COMPOSE_MODULE, "_font", side_effect=_fake_font):
            drawn = self._draw_and_record("交付乐谱")
        self.assertEqual(drawn[0][0][1] + self.INK_TOP, self.TOP)

    def test_the_runs_advance_left_to_right_by_their_own_widths(self):
        drawn = self._draw_and_record(TRULY_MIXED)
        total = HAN_FACE.getlength("中文") + HANGUL_FACE.getlength(" 가나")
        (x1, _y1), (x2, _y2) = drawn[0][0], drawn[1][0]
        self.assertAlmostEqual(x1, (self.WIDTH - total) / 2)
        self.assertAlmostEqual(x2 - x1, HAN_FACE.getlength("中文"))

    def test_the_line_height_is_the_tallest_run(self):
        # The metric is script-agnostic, so fake faces keep the check independent of the host.
        with patch.object(COMPOSE_MODULE, "_font", side_effect=_fake_font):
            layout = _run_layout(TRULY_MIXED, 24)
        self.assertEqual(
            _line_height(layout),
            max(
                HAN_FACE.ascent + HAN_FACE.descent,
                HANGUL_FACE.ascent + HANGUL_FACE.descent,
            ),
        )
        self.assertEqual(_line_height([]), 0)


# ---------------------------------------------------------------------------
# 4. width is the sum of the runs
# ---------------------------------------------------------------------------


class TextWidthTest(unittest.TestCase):
    def test_width_is_the_sum_of_the_run_advances(self):
        expected = (
            HAN_FACE.getlength("右侧原始扫描")
            + HANGUL_FACE.getlength(" · 가상의 악보")
            + COMMON_FACE.getlength(".pdf")
        )
        with patch.object(COMPOSE_MODULE, "_font", side_effect=_fake_font):
            self.assertEqual(_text_width(MIXED, 24), expected)
            per_run = sum(
                face.getlength(run_text)
                for run_text, face, _ascent, _descent in _run_layout(MIXED, 24)
            )
        self.assertEqual(expected, round(per_run))

    def test_width_is_not_a_single_face_measurement_of_the_whole_line(self):
        with patch.object(COMPOSE_MODULE, "_font", side_effect=_fake_font):
            self.assertNotEqual(_text_width(MIXED, 24), HAN_FACE.getlength(MIXED))


# ---------------------------------------------------------------------------
# 5. real fonts: the delivery captions must draw with no .notdef boxes
# ---------------------------------------------------------------------------


class RealFontCaptionTest(unittest.TestCase):
    CAPTIONS = ("左侧交付 · 交付乐谱.mscz", "右侧原始扫描 · 가상의 악보.pdf")
    SIZE = 30
    WIDTH = 760
    ROW = 70

    def test_every_run_of_both_captions_is_covered_by_its_face(self):
        for caption in self.CAPTIONS:
            if not _every_run_is_coverable(caption, self.SIZE):
                self.skipTest(f"no installed font covers some run of {caption!r}")
            for _script, run_text in _text_runs(caption):
                face = _font(self.SIZE, run_text)
                self.assertTrue(
                    _covers(face, run_text),
                    f"{face.getname()} draws {run_text!r} as .notdef boxes",
                )

    def test_the_two_caption_lines_render_ink_in_the_han_and_hangul_runs(self):
        from PIL import Image, ImageDraw

        for caption in self.CAPTIONS:
            if not _every_run_is_coverable(caption, self.SIZE):
                self.skipTest(f"no installed font covers some run of {caption!r}")

        image = Image.new("RGB", (self.WIDTH, self.ROW * len(self.CAPTIONS)), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        for index, caption in enumerate(self.CAPTIONS):
            _draw_caption(
                draw,
                caption,
                self.SIZE,
                left=0,
                width=self.WIDTH,
                top=round(self.ROW * index + (self.ROW - self.SIZE) / 2),
                fill=(52, 52, 50),
            )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "captions.png"
            image.save(path)
            self.assertTrue(path.is_file() and path.stat().st_size > 0)
            with Image.open(path) as saved:
                grey = saved.convert("L")
                try:
                    for index in range(len(self.CAPTIONS)):
                        band = grey.crop((0, self.ROW * index, self.WIDTH, self.ROW * (index + 1)))
                        try:
                            self.assertLess(
                                band.getextrema()[0],
                                150,
                                f"caption {index + 1} drew nothing",
                            )
                        finally:
                            band.close()
                finally:
                    grey.close()
        image.close()


class LongCaptionFitTest(unittest.TestCase):
    def test_long_caption_scales_down_without_clipping_left_edge(self):
        from PIL import Image
        import numpy as np
        from scorepipe.proof_sheet.compose import compose
        from scorepipe.proof_sheet.models import BACKGROUND

        panel = Image.new("RGB", (400, 200), (255, 255, 255))
        long_left = (
            "delivered score · MuseScore render of a_very_long_score_filename.mscz "
            "(system breaks differ; compare by bar numbers across pages)"
        )
        out = compose(
            panel,
            panel,
            long_left,
            "original page",
            red=0,
            yellow=0,
            length_count=0,
            width=900,
        )
        arr = np.asarray(out)
        # Leftmost 4px margin in the caption band must stay pure background (no left-edge clip).
        caption_strip = arr[450:, :4]
        self.assertTrue((caption_strip == BACKGROUND).all())


if __name__ == "__main__":
    unittest.main()
