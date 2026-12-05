"""``page_breaks``: opt-in delivery pagination copied from the scan's pages."""

from __future__ import annotations

import math
import tempfile
import unittest
import zipfile
from pathlib import Path

from scorepipe.page_breaks import (
    apply_scan_page_breaks,
    apply_spatium,
    fit_page_scale,
    fit_to_pages,
    read_spatium,
    scan_page_counts,
)

PAGE_HEAD = (
    '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name>'
    "</score-part></part-list><part id=\"P1\">"
)
PAGE_TAIL = "</part></score-partwise>"


def page_xml(count: int) -> str:
    measures = "".join(
        f'<measure number="{index + 1}"><attributes><divisions>1</divisions></attributes>'
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration>"
        "<type>whole</type></note></measure>"
        for index in range(count)
    )
    return PAGE_HEAD + measures + PAGE_TAIL


MSCX = (
    '<museScore><Score><Staff id="1">'
    + "".join(
        f'<Measure><voice><Chord><durationType>whole</durationType>'
        f"<Note><pitch>{60 + index}</pitch></Note></Chord></voice></Measure>"
        for index in range(3)
    )
    + "</Staff></Score></museScore>"
)


def write_pages(directory: Path, counts: list[int]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for index, count in enumerate(counts, start=1):
        (directory / f"s_p{index:02d}.musicxml").write_text(page_xml(count), encoding="utf-8")


def write_mscz(path: Path, *, style: str | None = None) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("score.mscx", MSCX)
        archive.writestr("META-INF/container.xml", (
            '<?xml version="1.0" encoding="UTF-8"?><container><rootfiles>'
            '<rootfile full-path="score.mscx"/></rootfiles></container>'
        ))
        if style is not None:
            archive.writestr("score_style.mss", style)


STYLE = (
    '<?xml version="1.0" encoding="UTF-8"?><museScore version="4.60"><Style>'
    "<pageWidth>8.27</pageWidth><pageHeight>11.69</pageHeight>"
    "<spatium>1.7500</spatium></Style></museScore>"
)


class PageBreaksTest(unittest.TestCase):
    def test_scan_page_counts_follow_the_page_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            pages = Path(tmp) / "pages"
            write_pages(pages, [2, 1])
            self.assertEqual(scan_page_counts(pages), [2, 1])

    def test_page_breaks_are_written_at_the_scan_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages = work / "pages"
            write_pages(pages, [2, 1])
            source = work / "score.mscz"
            write_mscz(source)
            out = work / "paginated.mscz"
            info = apply_scan_page_breaks(source, pages, out)
            self.assertEqual(info["page_counts"], [2, 1])
            with zipfile.ZipFile(out) as archive:
                mscx = archive.read("score.mscx").decode("utf-8")
            self.assertEqual(mscx.count("<LayoutBreak>"), 1, "one break between two scan pages")
            measures = mscx.split("</Measure>")
            self.assertNotIn("<LayoutBreak>", measures[0], "the first measure is not a page end")
            self.assertIn("<LayoutBreak>", measures[1], "the break closes the second (last) measure of page 1")

    def test_a_page_count_that_does_not_add_up_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages = work / "pages"
            write_pages(pages, [2])
            source = work / "score.mscz"
            write_mscz(source)
            with self.assertRaises(ValueError):
                apply_scan_page_breaks(source, pages, work / "out.mscz")

    def test_an_empty_page_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "pages").mkdir()
            source = work / "score.mscz"
            write_mscz(source)
            with self.assertRaises(ValueError):
                apply_scan_page_breaks(source, work / "pages", work / "out.mscz")


class PageStyleFitTest(unittest.TestCase):
    """`--fit-pages`: shrink the page style until the scan's page lengths fit."""

    def test_the_staff_size_is_read_and_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "score.mscz"
            write_mscz(source, style=STYLE)
            self.assertAlmostEqual(read_spatium(source), 1.75, places=4)
            out = work / "fitted.mscz"
            apply_spatium(source, out, 1.4)
            self.assertAlmostEqual(read_spatium(out), 1.4, places=4)
            with zipfile.ZipFile(out) as archive:
                # Only the style changes: every measure is still there.
                self.assertEqual(archive.read("score.mscx").decode("utf-8").count("<Measure>"), 3)

    def test_a_score_without_a_page_style_cannot_be_fitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "score.mscz"
            write_mscz(source)
            self.assertIsNone(read_spatium(source))
            result = fit_to_pages(source, 2, lambda _path: 3, out_path=work / "fitted.mscz")
        self.assertFalse(result["fitted"])
        self.assertIn("no page style", result["reason"])

    def test_the_first_scale_is_target_over_rendered(self):
        self.assertAlmostEqual(fit_page_scale(6, 3), 0.5, places=4)
        self.assertAlmostEqual(fit_page_scale(6, 3, floor=0.75), 0.75, places=4)
        self.assertAlmostEqual(fit_page_scale(2, 4), 1.0, places=4, msg="never enlarges")

    def test_the_loop_shrinks_until_the_render_fits(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "score.mscz"
            write_mscz(source, style=STYLE)

            def render(path):
                # A synthetic MuseScore: pages scale with the staff size.
                return max(1, math.ceil(read_spatium(path) / 0.6))

            result = fit_to_pages(source, 2, render, out_path=work / "fitted.mscz")
            self.assertTrue(result["fitted"], result)
            self.assertLessEqual(result["pages"], 2)
            self.assertLess(result["spatium"], 1.75)
            self.assertGreaterEqual(len(result["attempts"]), 2)
            self.assertAlmostEqual(
                read_spatium(work / "fitted.mscz"), result["spatium"], places=4
            )

    def test_a_style_that_cannot_fit_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "score.mscz"
            write_mscz(source, style=STYLE)
            result = fit_to_pages(source, 2, lambda _path: 9, out_path=work / "fitted.mscz")
        self.assertFalse(result["fitted"])
        self.assertIsNone(result["path"])
        self.assertIn("still lays out 9 page(s)", result["reason"])

    def test_the_fit_is_bisected_back_up_to_the_legible_size(self):
        # One shrink lands well under the target (fewer measures per system also buys room), so
        # the loop must grow back to the largest size that still fits instead of shipping tiny.
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "score.mscz"
            write_mscz(source, style=STYLE)
            rendered: list[float] = []

            def render(path):
                spatium = read_spatium(path)
                rendered.append(spatium)
                return 2 if spatium <= 1.5 else 3

            result = fit_to_pages(source, 2, render, out_path=work / "fitted.mscz")
            self.assertTrue(result["fitted"], result)
            self.assertEqual(result["pages"], 2)
            # The first shrink alone would be 1.75 * 2/3 = 1.1665; the bisection must beat it.
            self.assertGreater(result["spatium"], 1.35, result["attempts"])
            self.assertLessEqual(result["spatium"], 1.5)
            self.assertAlmostEqual(read_spatium(work / "fitted.mscz"), result["spatium"], places=4)


class FitPageStyleWiringTest(unittest.TestCase):
    """The review step replaces the delivered `.mscz` with the fitted copy and says what it did."""

    def test_the_fitted_style_reaches_the_delivered_archive(self):
        from types import SimpleNamespace

        from scorepipe.review.runner import _fit_page_style

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mscz = work / "score.mscz"
            write_mscz(mscz, style=STYLE)
            pdf = work / "score.pdf"
            state: dict[str, Path] = {}

            def run(command, _cwd):
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
                state["score"] = Path(command[-1])
                return 0

            def pdf_pages(_path):
                return max(1, math.ceil(read_spatium(state["score"]) / 0.6))

            report = {"findings": [], "page_breaks": {}}
            pages = _fit_page_style(
                report=report,
                args=SimpleNamespace(),
                mscz=mscz,
                pdf_out=pdf,
                target_pages=2,
                rendered_pages=3,
                musescore="musescore",
                hooks=SimpleNamespace(run=run, pdf_pages=pdf_pages),
                root=work,
            )
            self.assertEqual(pages, 2)
            fit = report["page_breaks"]["fit"]
            self.assertTrue(fit["fitted"], fit)
            self.assertAlmostEqual(read_spatium(mscz), fit["spatium"], places=4)
            self.assertTrue(
                any("page style scaled to" in item for item in report["findings"]),
                report["findings"],
            )


if __name__ == "__main__":
    unittest.main()
