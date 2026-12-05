"""``page_breaks``: opt-in delivery pagination copied from the scan's pages."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from scorepipe.page_breaks import apply_scan_page_breaks, scan_page_counts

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


def write_mscz(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("score.mscx", MSCX)
        archive.writestr("META-INF/container.xml", (
            '<?xml version="1.0" encoding="UTF-8"?><container><rootfiles>'
            '<rootfile full-path="score.mscx"/></rootfiles></container>'
        ))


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


if __name__ == "__main__":
    unittest.main()
