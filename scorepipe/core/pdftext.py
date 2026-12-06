"""The one reader for ``pdftotext -bbox`` XML: text-layer words with their PDF-point boxes.

``pdftotext -bbox`` writes one ``<word>`` element per text-layer word inside a ``<page>``.  Four
probes need those words -- ``vector_spans`` for the anchors of printed lines, ``glyph_inventory``
for the music-font codepoints, ``notehead_audit`` for the notehead count, and
``producers.pdf`` for marks -- and each used to re-implement the same regex over that XML.  This
module is the one reader they share.  It walks the document with ``ElementTree`` (the approach
``producers.pdf`` already took), so the character references poppler writes (``&amp;``, ``&apos;``,
``&#xE510;``) are decoded by the XML parser instead of by a regex plus ``html.unescape``.

The y of a box is the font's ascent+descent box, not the word's baseline: it is roughly 1.56x the
music point size (37.5 pt for a 24 pt font) and on MuseScore 4 exports it sits 30-40 pt off, which
is why the probes that use it trust only x and the *order* of y values.  A true baseline has to come
from the page's SVG ``<use>`` element.  What a box means in a given report -- PDF points for the
printed evidence, image pixels plus a dpi for the raster audits -- is the consumer's business;
nothing here converts a coordinate space or filters a word.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from xml.etree import ElementTree


@dataclass(frozen=True)
class BboxWord:
    """One text-layer word of ``pdftotext -bbox`` output, in PDF points.

    ``text`` is entity-decoded and otherwise unchanged: it is not stripped, because a caller's
    word test may care about spaces (``notehead_audit`` reads a word of whole noteheads, ``p``/``f``
    dynamics are single letters).
    """

    page: int
    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class BboxPage:
    """One ``<page>`` element and the words it holds, both in document order."""

    page: int  # 1-based number of the page in the output (``first_page`` shifts it)
    words: tuple[BboxWord, ...]


#: The box attributes ``pdftotext`` writes on a ``<word>``.
_BOX_ATTRIBUTES = ("xMin", "yMin", "xMax", "yMax")


def _local_name(element: ElementTree.Element) -> str:
    """The tag without its ``{namespace}`` part; the output is XHTML, so tags are namespaced."""
    tag = element.tag
    if not isinstance(tag, str):  # a comment or processing-instruction node, which has none
        return ""
    return tag.rsplit("}", 1)[-1]


def _bbox_word(element: ElementTree.Element, page: int) -> BboxWord | None:
    """``element`` as a word, or ``None`` when its box is missing or not numeric.

    The regex this replaces did not match a word whose numbers were not plain decimals either, so
    a malformed box drops the word instead of inventing a 0 coordinate for it.
    """
    try:
        x0, y0, x1, y1 = (float(element.get(name, "")) for name in _BOX_ATTRIBUTES)
    except ValueError:
        return None
    return BboxWord(page, element.text or "", x0, y0, x1, y1)


#: Characters XML 1.0 forbids outright.  ``pdftotext`` copies whatever the text layer holds, and a
#: LilyPond export carries glyphs whose character codes are control bytes (``\x07`` inside a
#: music-font run), which makes its XHTML ill-formed: ``ElementTree`` then rejects the whole page.
_ILLEGAL_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_safe(xml: str) -> str:
    """``xml`` with the characters XML cannot carry removed (a control byte carries no text)."""
    return _ILLEGAL_XML.sub("", xml)


def _document(xml: str) -> ElementTree.Element:
    """The document element of ``xml``, tolerating a bare sequence of ``<page>`` fragments.

    ``pdftotext`` writes one well-formed XHTML document, but these probes are also handed a
    fragment: a report built page by page, or a fixture that is just ``<page>..</page>`` repeated.
    A fragment has no single root, so it is wrapped in one rather than rejected -- the regexes this
    reader replaces accepted that shape too.  Characters XML 1.0 forbids are dropped first: some
    exports put raw control bytes in the text layer, and one of them is enough to lose the page.
    """
    xml = _xml_safe(xml)
    try:
        return ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return ElementTree.fromstring(f"<bbox-pages>{xml}</bbox-pages>")


def parse_bbox_pages(xml: str, *, first_page: int = 1) -> list[BboxPage]:
    """Every page of ``pdftotext -bbox`` output with its words, numbered from ``first_page``.

    ``first_page`` is the number of the first page in the output: a single-page ``pdftotext`` run
    (``-f N -l N``) numbers its only ``<page>`` 1 whatever page of the PDF it was, so a caller that
    asked for page 7 passes ``first_page=7``.

    Words that sit outside any ``<page>`` element are not returned; ``pdftotext`` never writes any.
    """
    root = _document(xml)
    pages: list[BboxPage] = []
    for element in root.iter():
        if _local_name(element) != "page":
            continue
        number = int(first_page) + len(pages)
        words: list[BboxWord] = []
        for child in element.iter():
            if _local_name(child) != "word":
                continue
            word = _bbox_word(child, number)
            if word is not None:
                words.append(word)
        pages.append(BboxPage(number, tuple(words)))
    return pages


def parse_bbox_words(xml: str, *, first_page: int = 1) -> list[BboxWord]:
    """Every word of ``pdftotext -bbox`` output, flattened, numbered from ``first_page``.

    The order is the document's: page by page, and within a page the order ``pdftotext`` wrote,
    which is the vertical order the text layer uses.
    """
    return [word for page in parse_bbox_pages(xml, first_page=first_page) for word in page.words]
