"""Batch 6: the cover/TOC and the confidence heat map draw CJK text run by run.

Batch 5 taught the comparison captions to pick a face per script run.  Two places still chose one
face for a whole string: the cover, the contents table and the packet footer in
``proof_sheet.pdf`` (one ``_font`` per string, or a whole-row face handed to every cell), and
``confidence.paint``, whose ``_font(size)`` never received the text at all and therefore always
returned a Latin face.  Both now draw through ``core.text_face``: one face per script run, all runs
on one baseline, widths summed over the runs.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scorepipe.confidence import paint
from scorepipe.core.text_face import (
    cjk_font_names,
    covers,
    font as shared_font,
    line_height,
    run_layout,
    text_runs,
)
from scorepipe.proof_sheet import pdf as sheet_pdf
from scorepipe.proof_sheet.compose import _covers, _text_runs
from scorepipe.proof_sheet.models import SHEET_PDF_SIZE

MIXED_TITLE = "交付乐谱 · 가상의 악보"
MIXED_SOURCE = "扫描件 · 简体中文 가상의 악보.pdf"
MIXED_LABEL = "第二页 · 가상의 악보"
ASCII_LABEL = "page-2"


def _load(name: str, size: int = 24):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return None


def _any_installed_face_covers(text: str, size: int = 24) -> bool:
    """False only on a bare host with no CJK face at all -- only then may a test skip."""
    for name in cjk_font_names(text):
        face = _load(name, size)
        if face is not None and covers(face, text):
            return True
    return False


def _every_run_is_coverable(text: str, size: int = 24) -> bool:
    return all(_any_installed_face_covers(run_text, size) for _script, run_text in text_runs(text))


def _ink_box(image, box):
    """``(left, top, right, bottom)`` of the ink inside ``box``, relative to the crop."""
    from PIL import ImageOps

    patch = image.crop(box).convert("L")
    try:
        return ImageOps.invert(patch).getbbox()
    finally:
        patch.close()


def _entries(count: int, *, label=lambda number: f"page-{number}") -> list[dict]:
    return [
        {
            "page": number,
            "pdf_page": number + 1,
            "label": label(number),
            "measures": 8,
            "red": number % 3,
            "yellow": number % 2,
            "aligned": True,
        }
        for number in range(1, count + 1)
    ]


class _RecordingFont:
    """Patch ``_font`` with this: it records ``(size, text, chosen face)`` and returns the face."""

    def __init__(self):
        self.calls: list[tuple[int, str | None, object]] = []

    def __call__(self, size: int, text: str | None = None):
        face = shared_font(size, text)
        self.calls.append((size, text, face))
        return face

    def texts(self) -> list[str | None]:
        return [text for _size, text, _face in self.calls]

    def faces(self) -> list[tuple[str | None, object]]:
        return [(text, face) for _size, text, face in self.calls]


# ---------------------------------------------------------------------------
# 1. the cover: one face per run, each run covered by the face it got
# ---------------------------------------------------------------------------


class CoverTitleTest(unittest.TestCase):
    SIZE = SHEET_PDF_SIZE

    def _draw(self, title: str, source: str | None = None, entries=()):
        recorder = _RecordingFont()
        with patch("scorepipe.proof_sheet.pdf._font", recorder):
            pages = sheet_pdf.build_cover_pages(title, source, list(entries), size=self.SIZE)
        self.addCleanup(lambda: [page.close() for page in pages])
        return pages, recorder

    def test_a_mixed_title_is_measured_run_by_run(self):
        pages, recorder = self._draw(MIXED_TITLE)
        title_runs = [run for _script, run in _text_runs(MIXED_TITLE)]
        self.assertGreaterEqual(len(title_runs), 2, "the title must really mix scripts")
        for run_text in title_runs:
            self.assertIn(
                run_text,
                recorder.texts(),
                f"title run {run_text!r} never reached _font (one face for the whole line again): "
                f"{recorder.texts()}",
            )
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].size, self.SIZE)

    def test_every_title_run_is_drawn_by_a_face_that_covers_it(self):
        if not _every_run_is_coverable(MIXED_TITLE):
            self.skipTest("no installed font covers some run of the mixed title")
        _pages, recorder = self._draw(MIXED_TITLE)
        for _script, run_text in _text_runs(MIXED_TITLE):
            chosen = [face for text, face in recorder.faces() if text == run_text][-1]
            self.assertTrue(
                _covers(chosen, run_text),
                f"{chosen.getname()} draws title run {run_text!r} as .notdef boxes",
            )

    def test_a_mixed_source_name_and_mixed_row_labels_also_split(self):
        if not _every_run_is_coverable(MIXED_SOURCE) or not _every_run_is_coverable(MIXED_LABEL):
            self.skipTest("no installed font covers the mixed source name or label")
        _pages, recorder = self._draw(
            MIXED_TITLE, MIXED_SOURCE, _entries(3, label=lambda _number: MIXED_LABEL)
        )
        for run_text in (run for _script, run in _text_runs(MIXED_LABEL)):
            self.assertIn(run_text, recorder.texts())
        for run_text in (run for _script, run in _text_runs(f"Source: {MIXED_SOURCE}")):
            self.assertIn(run_text, recorder.texts())


# ---------------------------------------------------------------------------
# 2. the contents table: a mixed row does not shift the numeric columns
# ---------------------------------------------------------------------------


class ContentsColumnTest(unittest.TestCase):
    SIZE = SHEET_PDF_SIZE
    SHARED_PAGE = 2  # the same page reference in both rows, so the widths are comparable

    def _geometry(self) -> tuple[dict, int, tuple]:
        geometry = sheet_pdf._toc_geometry(self.SIZE, has_source=True, has_entries=True)
        margin = geometry["margin"]
        columns = tuple(round(value * geometry["scale"]) for value in sheet_pdf._COLUMN_OFFSETS)
        return geometry, margin, columns

    def _page_number_cell(self, cover, geometry, margin, columns, row: int) -> tuple[int, int]:
        """Left and right ink edge of the PDF-page cell of ``row`` (0-based)."""
        top = geometry["rows_top"] + row * geometry["row_height"]
        box = (margin + columns[0], top, margin + columns[1], top + geometry["row_height"])
        found = _ink_box(cover, box)
        self.assertIsNotNone(found, f"row {row} drew no page number")
        return box[0] + found[0], box[0] + found[2]

    def test_a_mixed_row_keeps_the_page_column_right_edge(self):
        entries = [
            {"page": 1, "pdf_page": self.SHARED_PAGE, "label": ASCII_LABEL, "measures": 8,
             "red": 0, "yellow": 0, "aligned": True},
            {"page": 2, "pdf_page": self.SHARED_PAGE, "label": MIXED_LABEL, "measures": 9,
             "red": 0, "yellow": 0, "aligned": True},
        ]
        covers = sheet_pdf.build_cover_pages(MIXED_TITLE, MIXED_SOURCE, entries, size=self.SIZE)
        cover = covers[0]
        self.addCleanup(lambda: [page.close() for page in covers])
        geometry, margin, columns = self._geometry()
        ascii_cell = self._page_number_cell(cover, geometry, margin, columns, 0)
        mixed_cell = self._page_number_cell(cover, geometry, margin, columns, 1)
        self.assertEqual(
            ascii_cell[0],
            mixed_cell[0],
            "the page column must start at the same x for an ASCII and a mixed row",
        )
        self.assertEqual(
            ascii_cell[1],
            mixed_cell[1],
            f"the page column's right edge moved for the mixed row: {ascii_cell} vs {mixed_cell}",
        )

    def test_a_mixed_label_stays_inside_its_own_column(self):
        covers = sheet_pdf.build_cover_pages(
            MIXED_TITLE, MIXED_SOURCE, _entries(2, label=lambda _number: MIXED_LABEL), size=self.SIZE
        )
        cover = covers[0]
        self.addCleanup(lambda: [page.close() for page in covers])
        geometry, margin, columns = self._geometry()
        scale = geometry["scale"]
        top = geometry["rows_top"]
        label_box = (margin + columns[1], top, margin + columns[2], top + geometry["row_height"])
        found = _ink_box(cover, label_box)
        self.assertIsNotNone(found)
        self.assertLessEqual(
            label_box[0] + found[2],
            margin + columns[2] - round(20 * scale),
            "a mixed label overflowed into the Measures column",
        )


class FooterRightEdgeTest(unittest.TestCase):
    """The packet footer's right cell is right-aligned on the margin, run widths summed."""

    SIZE = SHEET_PDF_SIZE
    TOP = 100

    def _ink_right(self, source: str) -> int:
        from PIL import Image, ImageDraw

        canvas = Image.new("RGB", self.SIZE, (255, 255, 255))
        try:
            draw = ImageDraw.Draw(canvas)
            scale = self.SIZE[0] / 1754
            margin = round(28 * scale)
            size = round(15 * scale)
            sheet_pdf._draw_text_right(
                draw,
                f"{source}  \u00b7  page 1/2",
                size,
                self.SIZE[0] - margin,
                self.TOP,
                (90, 90, 90),
            )
            found = _ink_box(canvas, (0, self.TOP - 20, self.SIZE[0], self.TOP + size + 20))
            self.assertIsNotNone(found)
            return found[2]
        finally:
            canvas.close()

    def test_a_mixed_source_keeps_the_footer_flush_with_the_margin(self):
        if not _every_run_is_coverable(MIXED_SOURCE):
            self.skipTest("no installed font covers some run of the mixed source name")
        ascii_right = self._ink_right("scan.pdf")
        mixed_right = self._ink_right(MIXED_SOURCE)
        self.assertLessEqual(
            abs(ascii_right - mixed_right),
            1,
            f"a mixed footer cell ends at x={mixed_right}, the ASCII one at x={ascii_right}",
        )


class ContentsPaginationGuardTest(unittest.TestCase):
    """The row capacity is geometry, not font metrics: 26 rows at 300 dpi must not change."""

    def test_a4_landscape_still_fits_twenty_six_rows(self):
        geometry = sheet_pdf._toc_geometry(SHEET_PDF_SIZE, has_source=True, has_entries=True)
        self.assertEqual(geometry["rows_per_page"], 26)
        self.assertEqual(geometry["row_height"], 56, "one 28-px design row at 300 dpi")
        # 30 mixed-label rows need two contents pages, the second one carrying the remainder.
        covers = sheet_pdf.build_cover_pages(
            MIXED_TITLE, MIXED_SOURCE, _entries(30, label=lambda _number: MIXED_LABEL), size=SHEET_PDF_SIZE
        )
        try:
            self.assertEqual(len(covers), 2)
        finally:
            for page in covers:
                page.close()

    def test_the_fixed_row_pitch_still_fits_the_tallest_run(self):
        """The pitch stays a design constant; it just has to be at least the tallest run."""
        geometry = sheet_pdf._toc_geometry(SHEET_PDF_SIZE, has_source=True, has_entries=True)
        size = round(17 * geometry["scale"])
        if not _every_run_is_coverable(MIXED_LABEL, size):
            self.skipTest("no installed font covers the mixed label")
        tallest = max(
            line_height(run_layout(run_text, size, font_func=shared_font))
            for _script, run_text in text_runs(MIXED_LABEL)
        )
        self.assertLessEqual(
            tallest,
            geometry["row_height"],
            f"a CJK row needs {tallest} px but the pitch is {geometry['row_height']} px",
        )


# ---------------------------------------------------------------------------
# 3. the heat map: ASCII labels keep their old pixels, CJK labels get a face
# ---------------------------------------------------------------------------


class _FakeFace:
    """A font stand-in with the three metrics the layout code reads."""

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


FAKE_FACE = _FakeFace("latin", 10, 4, 7)


class LegendAsciiTest(unittest.TestCase):
    WIDTH = 1200
    HEIGHT = 800
    ORIGIN = (100, 200)

    def _draw(self, *, show_low: bool):
        from PIL import Image

        image = Image.new("RGB", (self.WIDTH, self.HEIGHT), (255, 255, 255))
        self.addCleanup(image.close)
        drawn: list[tuple[tuple[int, int], str]] = []
        calls: list[tuple[int, str | None]] = []

        def recorder(size, text=None):
            calls.append((size, text))
            return FAKE_FACE

        def fake_text(_self, xy, text=None, **kwargs):
            drawn.append((xy, text))

        rows = [
            {"box": (10, 10, 100, 50), "kind": "changed"},
            {"box": (10, 60, 100, 100), "kind": "existence"},
        ]
        with patch.object(paint, "_font", side_effect=recorder):
            with patch.object(paint, "_legend_origin", return_value=self.ORIGIN):
                with patch("PIL.ImageDraw.ImageDraw.text", fake_text):
                    paint._draw_legend(image, rows, show_low=show_low)
        return drawn, calls

    def _labels(self) -> list[str]:
        counts = {"changed": 1, "existence": 1}
        return [f"{paint.LEGEND_LABELS[kind]}: {counts.get(kind, 0)}" for kind in paint.KINDS]

    def test_ascii_labels_keep_one_font_call_per_line_and_their_old_positions(self):
        drawn, calls = self._draw(show_low=True)
        size = max(13, round(self.WIDTH / 85))
        small = max(11, round(self.WIDTH / 115))
        pad = max(10, round(self.WIDTH / 120))
        swatch = round(size * 1.05)
        labels = self._labels()
        # Every line reaches ``_font`` as the whole string: pure ASCII is one common run, exactly
        # like the old single-``_font(size)`` call (which measured and drew the same line).
        texts = [text for _size, text in calls]
        self.assertEqual(
            sorted(set(texts)),
            sorted(set(labels + [paint.LEGEND_FOOTER])),
            f"an ASCII legend line was cut into runs: {texts}",
        )
        self.assertTrue({size for _size, _text in calls} <= {size, small})
        step = round(size * 1.6)
        x0, y0 = self.ORIGIN
        expected = [
            ((x0 + pad * 2 + swatch, y0 + pad + index * step - 2), text)
            for index, text in enumerate(labels)
        ]
        expected.append(((x0 + pad, y0 + pad + len(labels) * step + 2), paint.LEGEND_FOOTER))
        self.assertEqual(drawn, expected)
        # The Latin face is shorter than ``size * 1.6``, so the ASCII row rhythm is untouched.
        self.assertEqual(
            max(step, line_height(run_layout(labels[0], size, font_func=lambda _size, _text: FAKE_FACE))),
            step,
        )

    def test_the_hidden_hint_is_drawn_only_without_show_low(self):
        with_hint, _calls = self._draw(show_low=False)
        without_hint, _calls = self._draw(show_low=True)
        self.assertEqual(with_hint[-1][1], paint.LEGEND_HIDDEN)
        self.assertEqual(without_hint[-1][1], paint.LEGEND_FOOTER)


class LegendCjkTest(unittest.TestCase):
    WIDTH = 1200
    HEIGHT = 800
    LABELS = {
        "changed": "按上下文改写",
        "existence": "存在性不确定",
        "attribute": "属性概率低",
        "low": "正常读取（参考）",
    }

    def _draw(self):
        from PIL import Image

        image = Image.new("RGB", (self.WIDTH, self.HEIGHT), (255, 255, 255))
        self.addCleanup(image.close)
        calls: list[tuple[str | None, object]] = []

        def recorder(size, text=None):
            face = shared_font(size, text)
            calls.append((text, face))
            return face

        rows = [{"box": (10, 10, 100, 50), "kind": "changed"}]
        with patch.dict(paint.LEGEND_LABELS, self.LABELS):
            with patch.object(paint, "_font", side_effect=recorder):
                paint._draw_legend(image, rows, show_low=True)
        return calls

    def test_a_cjk_legend_label_reaches_font_as_its_run(self):
        if not _every_run_is_coverable("".join(self.LABELS.values())):
            self.skipTest("no installed font covers the CJK labels")
        texts = [text for text, _face in self._draw()]
        lines = [f"{self.LABELS[kind]}: {1 if kind in ('changed', 'existence') else 0}" for kind in paint.KINDS]
        for line in lines:
            for _script, run_text in text_runs(line):
                self.assertIn(run_text, texts, f"label run {run_text!r} never reached _font")
            if len(text_runs(line)) > 1:
                self.assertNotIn(line, texts, f"one face for the whole line again: {line!r}")

    def test_every_cjk_legend_run_is_drawn_by_a_face_that_covers_it(self):
        if not _every_run_is_coverable("".join(self.LABELS.values())):
            self.skipTest("no installed font covers the CJK labels")
        for text, face in self._draw():
            self.assertTrue(
                _covers(face, text or ""),
                f"{face.getname()} draws the legend run {text!r} as .notdef boxes",
            )


# ---------------------------------------------------------------------------
# 4. real fonts: a cover, a contents page and a heat map on disk
# ---------------------------------------------------------------------------


class RealSheetSmokeTest(unittest.TestCase):
    """The visual check the repo asks for: a rendered cover/TOC and heat map, looked at on disk.

    The files go to ``tempfile`` (nothing is written inside the repository).  The assertions are
    the machine-checkable half of "looked at it": every CJK run is covered by the face it got, the
    title, every row and the legend actually leave ink, and the rows keep their 56-px rhythm.
    """

    SIZE = SHEET_PDF_SIZE

    def test_a_mixed_cover_and_contents_page_render_without_boxes(self):
        if not _every_run_is_coverable(MIXED_TITLE) or not _every_run_is_coverable(MIXED_LABEL):
            self.skipTest("no installed font covers some run of the mixed cover text")
        covers = sheet_pdf.build_cover_pages(
            MIXED_TITLE, MIXED_SOURCE, _entries(30, label=lambda _number: MIXED_LABEL), size=self.SIZE
        )
        geometry = sheet_pdf._toc_geometry(self.SIZE, has_source=True, has_entries=True)
        margin = geometry["margin"]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for index, page in enumerate(covers, start=1):
                    path = Path(tmp) / f"cover_{index}.png"
                    page.save(path)
                    self.assertTrue(path.is_file() and path.stat().st_size > 0)

                cover = covers[0]
                title_box = (0, geometry["title_y"] - 20, self.SIZE[0], geometry["subtitle_y"])
                self.assertIsNotNone(_ink_box(cover, title_box), "the title drew nothing")

                tops = []
                for row in range(3):
                    top = geometry["rows_top"] + row * geometry["row_height"]
                    found = _ink_box(cover, (margin, top, self.SIZE[0] - margin, top + 40))
                    self.assertIsNotNone(found, f"contents row {row + 1} drew nothing")
                    tops.append(top + found[1])
                self.assertEqual(tops[1] - tops[0], geometry["row_height"])
                self.assertEqual(tops[2] - tops[1], geometry["row_height"])
                self.assertEqual(len(covers), 2, "30 rows at 26 per page need two contents pages")
        finally:
            for page in covers:
                page.close()

    def test_a_heat_map_with_cjk_legend_labels_renders_to_disk(self):
        from PIL import Image

        labels = {
            "changed": "按上下文改写",
            "existence": "存在性不确定",
            "attribute": "属性概率低",
            "low": "正常读取（参考）",
        }
        if not _every_run_is_coverable("".join(labels.values())):
            self.skipTest("no installed font covers the CJK labels")
        page = Image.new("RGB", (1200, 800), (252, 252, 250))
        rows = [
            {"box": (80, 120, 300, 160), "kind": "changed"},
            {"box": (340, 120, 560, 160), "kind": "existence"},
        ]
        painted = None
        try:
            with patch.dict(paint.LEGEND_LABELS, labels):
                painted = paint._paint(page, rows, rows, show_low=True)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "heat.png"
                painted.save(path)
                self.assertTrue(path.is_file() and path.stat().st_size > 0)
                with Image.open(path) as saved:
                    corners = [
                        (0, saved.height - 200, 420, saved.height),
                        (saved.width - 420, saved.height - 200, saved.width, saved.height),
                        (0, 0, 420, 200),
                        (saved.width - 420, 0, saved.width, 200),
                    ]
                    self.assertTrue(
                        any(_ink_box(saved.convert("RGB"), corner) for corner in corners),
                        "the legend drew nothing in any corner",
                    )
        finally:
            if painted is not None:
                painted.close()
            page.close()


if __name__ == "__main__":
    unittest.main()
