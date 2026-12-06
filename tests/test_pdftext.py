"""The shared ``pdftotext -bbox`` reader: well-formed XHTML, bare fragments, and control bytes."""

from __future__ import annotations

import unittest

from scorepipe.core.pdftext import parse_bbox_pages


def _word(text: str, x0: float = 10.0, x1: float = 20.0) -> str:
    return (
        f'<word xMin="{x0}" yMin="5" xMax="{x1}" yMax="15">{text}</word>'
    )


def _document(words: str) -> str:
    return (
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body>'
        f'<page width="595" height="842">{words}</page></body></html>'
    )


class ParseBboxPagesTest(unittest.TestCase):
    def test_a_full_xhtml_document_is_read(self):
        pages = parse_bbox_pages(_document(_word("Andante")))
        self.assertEqual(len(pages), 1)
        self.assertEqual([w.text for w in pages[0].words], ["Andante"])
        self.assertEqual((pages[0].words[0].x0, pages[0].words[0].x1), (10.0, 20.0))

    def test_a_bare_fragment_is_wrapped(self):
        fragment = f'<page width="595" height="842">{_word("mf")}</page>'
        pages = parse_bbox_pages(fragment, first_page=7)
        self.assertEqual(pages[0].page, 7)
        self.assertEqual([w.text for w in pages[0].words], ["mf"])

    def test_control_bytes_in_the_text_layer_do_not_lose_the_page(self):
        # A LilyPond export writes music-font runs whose character codes are control bytes; poppler
        # copies them verbatim and the document is then ill-formed XML.
        pages = parse_bbox_pages(_document(_word("\x07\x07\x07\x07") + _word("Copyright")))
        self.assertEqual(len(pages), 1)
        self.assertEqual([w.text for w in pages[0].words], ["", "Copyright"])

    def test_the_first_page_number_shifts_every_page(self):
        two = (
            f'<page width="595" height="842">{_word("a")}</page>'
            f'<page width="595" height="842">{_word("b")}</page>'
        )
        pages = parse_bbox_pages(two, first_page=3)
        self.assertEqual([p.page for p in pages], [3, 4])


if __name__ == "__main__":
    unittest.main()
