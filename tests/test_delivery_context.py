"""The delivery manifest is the one place a probe can learn its paths without being told again."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scorepipe.delivery_context import load_delivery_context

MEASURE = (
    '<measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch>'
    "<duration>4</duration><type>whole</type></note></measure>"
)
PAGE_XML = (
    '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name>'
    f"</score-part></part-list><part id=\"P1\">{MEASURE}</part></score-partwise>"
)


class DeliveryContextTest(unittest.TestCase):
    def _work(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _page(self, root: Path) -> None:
        (root / "work" / "pages").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (40, 30), "white").save(root / "work" / "pages" / "page-1.png")
        (root / "work" / "pages" / "s_p01.dets_v7_1.json").write_text("[]", encoding="utf-8")

    def _page_xml(self, root: Path) -> Path:
        target = root / "work" / "copisteria"
        target.mkdir(parents=True, exist_ok=True)
        (target / "s_p01.musicxml").write_text(PAGE_XML, encoding="utf-8")
        return target

    def test_a_manifest_resolves_every_path_it_declares(self):
        root = self._work()
        self._page(root)
        page_xml = self._page_xml(root)
        score = root / "score.musicxml"
        score.write_text(PAGE_XML, encoding="utf-8")
        report = root / "report.json"
        report.write_text("{}", encoding="utf-8")
        (root / "delivery.json").write_text(
            json.dumps(
                {
                    "page_dir": str(page_xml),
                    "artifacts": {
                        "musicxml": str(score),
                        "report": str(report),
                        "mscz": str(root / "score.mscz"),
                    },
                }
            ),
            encoding="utf-8",
        )

        context = load_delivery_context(root)

        self.assertEqual(context.musicxml, score)
        self.assertEqual(context.report, report)
        self.assertIsNone(context.mscz, "a path the manifest names but the disk lacks is not returned")
        self.assertEqual(context.page_xml_dir, page_xml)
        self.assertEqual(context.images_dir, root / "work" / "pages")
        self.assertEqual(context.dets_dir, root / "work" / "pages")

    def test_the_standard_layout_resolves_without_a_manifest(self):
        root = self._work()
        self._page(root)
        page_xml = self._page_xml(root)
        score = root / "score.musicxml"
        score.write_text(PAGE_XML, encoding="utf-8")

        context = load_delivery_context(root)

        self.assertEqual(context.musicxml, score)
        self.assertEqual(context.page_xml_dir, page_xml)
        self.assertEqual(context.images_dir, root / "work" / "pages")

    def test_a_review_manifest_source_pdf_is_a_mapping(self):
        root = self._work()
        pdf = root / "source.pdf"
        pdf.write_bytes(b"pdf")
        (root / "delivery.json").write_text(
            json.dumps({"source_pdf": {"path": str(pdf), "sha256": "0" * 64}}),
            encoding="utf-8",
        )

        self.assertEqual(load_delivery_context(root).pdf, pdf)

    def test_a_directory_that_holds_no_delivery_says_so(self):
        root = self._work()
        with self.assertRaises(RuntimeError) as caught:
            load_delivery_context(root)
        self.assertIn("not a delivery directory", str(caught.exception))

    def test_a_broken_manifest_is_reported_not_ignored(self):
        root = self._work()
        (root / "delivery.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(RuntimeError) as caught:
            load_delivery_context(root)
        self.assertIn("not valid JSON", str(caught.exception))

    def test_recorded_page_sources_win_over_what_the_directory_suggests(self):
        """A review delivery says where its rasters and detections are; guessing pairs strangers."""
        root = self._work()
        self._page(root)  # a decoy pair: base/pages has images, and no detections beside it
        recorded = root / "elsewhere"
        (recorded / "images").mkdir(parents=True)
        (recorded / "dets").mkdir(parents=True)
        Image.new("RGB", (40, 30), "white").save(recorded / "images" / "page-1.png")
        (recorded / "dets" / "s_p01.dets_v7_1.json").write_text("[]", encoding="utf-8")
        (root / "delivery.json").write_text(
            json.dumps(
                {
                    "page_sources": {
                        "images_dir": str(recorded / "images"),
                        "dets_dir": str(recorded / "dets"),
                    }
                }
            ),
            encoding="utf-8",
        )

        context = load_delivery_context(root)

        self.assertEqual(context.images_dir, recorded / "images")
        self.assertEqual(context.dets_dir, recorded / "dets")


class PageSourcesTest(unittest.TestCase):
    """The review run resolves its page sources once and records them."""

    def _work(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_a_review_layout_resolves_its_three_sources(self):
        from scorepipe.review.runner import resolve_page_sources

        work = self._work()
        page_xml = work / "copisteria"
        page_xml.mkdir()
        (page_xml / "s_p01.musicxml").write_text(PAGE_XML, encoding="utf-8")
        pages = work / "pages"
        pages.mkdir()
        Image.new("RGB", (40, 30), "white").save(pages / "page-1.png")
        (pages / "s_p01.dets_v7_1.json").write_text("[]", encoding="utf-8")

        sources = resolve_page_sources(page_xml)

        self.assertEqual(sources["page_xml_dir"], page_xml)
        self.assertEqual(sources["images_dir"], pages)
        self.assertEqual(sources["dets_dir"], pages)

    def test_a_directory_that_is_not_a_page_xml_dir_resolves_to_none(self):
        from scorepipe.review.runner import resolve_page_sources

        work = self._work()
        sources = resolve_page_sources(work / "missing")

        self.assertIsNone(sources["page_xml_dir"])
        self.assertIsNone(sources["images_dir"])
        self.assertIsNone(sources["dets_dir"])


if __name__ == "__main__":
    unittest.main()
