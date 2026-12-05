"""``--page-breaks-from-scan``: the delivered .mscz turns pages like the printed edition.

The pagination itself is the proof sheets' ``prepare_paginated_mscz``; the review loop only has to
replace the delivered archive, redraw the PDF it describes, and record what it did.  These tests
drive that step with a fake MuseScore so they never need the real one.
"""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from argparse import Namespace
from pathlib import Path

from scorepipe.review.helpers import ReviewHooks
from scorepipe.review.runner import _paginate_delivery

MSCX = (
    '<museScore><Score><Staff id="1">'
    + "".join(
        f'<Measure><voice><Chord><durationType>whole</durationType>'
        f"<Note><pitch>{60 + index}</pitch></Note></Chord></voice></Measure>"
        for index in range(3)
    )
    + "</Staff></Score></museScore>"
)

PAGE = (
    '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name>'
    "</score-part></part-list><part id=\"P1\">{measures}</part></score-partwise>"
)


def write_mscz(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("score.mscx", MSCX)


def write_pages(directory: Path, counts: list[int]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for index, count in enumerate(counts, start=1):
        measures = "".join(
            f'<measure number="{number + 1}"><attributes><divisions>1</divisions></attributes>'
            "<note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration>"
            "<type>whole</type></note></measure>"
            for number in range(count)
        )
        (directory / f"s_p{index:02d}.musicxml").write_text(PAGE.format(measures=measures), encoding="utf-8")


class PaginateDeliveryTest(unittest.TestCase):
    def _args(self, **overrides) -> Namespace:
        values = {"no_pdf": False, "page_breaks_from_scan": True}
        values.update(overrides)
        return Namespace(**values)

    def test_breaks_are_baked_and_the_pdf_is_redrawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            outdir = work / "out"
            outdir.mkdir()
            mscz = outdir / "score.mscz"
            write_mscz(mscz)
            pages = work / "pages"
            write_pages(pages, [2, 1])

            rendered: list[Path] = []

            def fake_run(command: list[str], cwd: Path) -> int:
                Path(command[command.index("-o") + 1]).write_bytes(b"%PDF-1.4")
                return 0

            def fake_render(pdf: Path, target: Path) -> int:
                target.mkdir(parents=True, exist_ok=True)
                for index in (1, 2):
                    (target / f"source-{index}.png").write_bytes(b"png")
                rendered.append(target)
                return 2

            report = {"artifacts": {"mscz": str(mscz)}, "ready": True, "blockers": [], "findings": []}
            _paginate_delivery(
                report=report,
                args=self._args(),
                outdir=outdir,
                page_dir=pages,
                musescore="musescore",
                hooks=ReviewHooks(run=fake_run, render_pages=fake_render, pdf_pages=lambda path: 2),
                root=work,
            )

            self.assertTrue(report["ready"], report["blockers"])
            self.assertEqual(report["page_breaks"]["page_counts"], [2, 1])
            self.assertEqual(report["page_breaks"]["rendered_pages"], 2)
            self.assertEqual(report["rendered_after"], 2)
            self.assertFalse(any("laid out" in finding for finding in report["findings"]))
            self.assertEqual(rendered, [outdir / "rendered"])
            self.assertTrue((outdir / "score.pdf").is_file())
            with zipfile.ZipFile(mscz) as archive:
                self.assertEqual(archive.read("score.mscx").decode("utf-8").count("<LayoutBreak>"), 1)

    def test_a_page_count_that_does_not_add_up_blocks_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            outdir = work / "out"
            outdir.mkdir()
            mscz = outdir / "score.mscz"
            write_mscz(mscz)
            pages = work / "pages"
            write_pages(pages, [2])

            report = {"artifacts": {"mscz": str(mscz)}, "ready": True, "blockers": [], "findings": []}
            _paginate_delivery(
                report=report,
                args=self._args(),
                outdir=outdir,
                page_dir=pages,
                musescore="musescore",
                hooks=ReviewHooks(run=lambda command, cwd: 0, render_pages=lambda pdf, target: 0),
                root=work,
            )

            self.assertFalse(report["ready"])
            self.assertTrue(any("page breaks" in blocker for blocker in report["blockers"]))
            with zipfile.ZipFile(mscz) as archive:
                self.assertEqual(archive.read("score.mscx").decode("utf-8").count("<LayoutBreak>"), 0)

    def test_an_overflowing_pagination_keeps_the_score_layout(self):
        """The scan's page lengths only fit when the score needs no more room than the print.

        When they do not, the forced breaks cost pages instead of saving them, so the delivered
        archive goes back to MuseScore's own pagination and the mismatch is reported; the review
        sheets paginate their own copy and are unaffected.
        """
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            outdir = work / "out"
            outdir.mkdir()
            mscz = outdir / "score.mscz"
            write_mscz(mscz)
            pages = work / "pages"
            write_pages(pages, [2, 1])

            renders: list[Path] = []

            def fake_run(command: list[str], cwd: Path) -> int:
                rendered = Path(command[command.index("-o") + 1])
                rendered.write_bytes(b"%PDF-1.4")
                renders.append(rendered)
                return 0

            report = {"artifacts": {"mscz": str(mscz)}, "ready": True, "blockers": [], "findings": []}
            _paginate_delivery(
                report=report,
                args=self._args(),
                outdir=outdir,
                page_dir=pages,
                musescore="musescore",
                hooks=ReviewHooks(
                    run=fake_run,
                    render_pages=lambda pdf, target: 0,
                    pdf_pages=lambda path: 4,
                ),
                root=work,
            )

            self.assertTrue(report["ready"], "an optional pagination mismatch is not a blocker")
            self.assertFalse(report["page_breaks"]["applied"])
            self.assertEqual(report["page_breaks"]["rendered_pages"], 4)
            self.assertTrue(
                any("keeps MuseScore's pagination" in finding for finding in report["findings"]),
                report["findings"],
            )
            with zipfile.ZipFile(mscz) as archive:
                self.assertEqual(archive.read("score.mscx").decode("utf-8").count("<LayoutBreak>"), 0)
            self.assertTrue((outdir / "score.pdf").is_file())
            self.assertFalse((outdir / "score.unpaginated.mscz").exists())
            self.assertEqual(len(renders), 2, "the PDF is redrawn for the restored layout")

    def test_a_failed_render_blocks_rather_than_shipping_a_stale_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            outdir = work / "out"
            outdir.mkdir()
            mscz = outdir / "score.mscz"
            write_mscz(mscz)
            pages = work / "pages"
            write_pages(pages, [2, 1])

            report = {"artifacts": {"mscz": str(mscz)}, "ready": True, "blockers": [], "findings": []}
            _paginate_delivery(
                report=report,
                args=self._args(),
                outdir=outdir,
                page_dir=pages,
                musescore="musescore",
                hooks=ReviewHooks(run=lambda command, cwd: 1, render_pages=lambda pdf, target: 0),
                root=work,
            )

            self.assertFalse(report["ready"])
            self.assertTrue(any("renderer" in blocker for blocker in report["blockers"]))


if __name__ == "__main__":
    unittest.main()
