"""Writing a tie onto a note without breaking MusicXML's ``<note>`` sequence.

``<notations>`` has to precede ``<lyric>``/``<play>``/``<listen>``.  Three passes appended it with
``SubElement`` — which lands it *after* the lyric — and the bundled MusicXML XSD rejects exactly that
note:

    Element 'notations': This element is not expected. Expected is one of ( lyric, play, listen ).

A sung note is the common case (a lieder page has a lyric on nearly every note), so these tests pin
the order, the two-element contract of a tie, and the guards around it.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.notation_edits import (
    add_tie,
    ensure_notations,
    insert_notation_child,
    remove_tie,
)

SCHEMA = Path(__file__).parent / "fixtures" / "musicxml" / "sanity_schema.xsd"

WRAPPER = (
    '<score-partwise version="4.0"><part-list>'
    '<score-part id="P1"><part-name>v</part-name></score-part></part-list>'
    '<part id="P1"><measure number="1">'
    '<attributes><divisions>4</divisions>'
    "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
    "{note}</measure></part></score-partwise>"
)


def sung_note(*, tie: str | None = None, tied: str | None = None) -> ElementTree.Element:
    """A note with a lyric: the shape every vocal score produces, and the one that used to be invalid."""
    inner = f'<tie type="{tie}"/>' if tie else ""
    notations = f"<notations><tied type=\"{tied}\"/></notations>" if tied else ""
    xml = (
        "<note><pitch><step>C</step><octave>5</octave></pitch>"
        f"<duration>16</duration>{inner}<voice>1</voice><type>whole</type>"
        f"<staff>1</staff>{notations}"
        '<lyric number="1"><syllabic>single</syllabic><text>la</text></lyric></note>'
    )
    return ElementTree.fromstring(xml)


def validate(note: ElementTree.Element) -> tuple[bool, str]:
    try:
        from lxml import etree
    except ImportError:  # pragma: no cover - optional dependency
        return True, ""
    schema = etree.XMLSchema(etree.parse(str(SCHEMA)))
    document = etree.fromstring(
        WRAPPER.replace("{note}", ElementTree.tostring(note, encoding="unicode")).encode()
    )
    ok = schema.validate(document)
    return ok, "" if ok else str(schema.error_log.last_error)


class NotationsOrderTest(unittest.TestCase):
    def test_the_inserted_notations_precedes_the_lyric(self):
        note = sung_note()
        add_tie(note, "start")
        tags = [child.tag for child in note]
        self.assertLess(tags.index("notations"), tags.index("lyric"))

    def test_the_result_is_schema_valid(self):
        """The whole point: the XSD must accept a tie added to a sung note."""
        note = sung_note()
        add_tie(note, "start")
        ok, error = validate(note)
        self.assertTrue(ok, error)

    def test_a_missing_notations_is_created_before_play_and_listen_too(self):
        note = sung_note()
        for tag in ("play", "listen"):
            note.append(ElementTree.Element(tag))
        ensure_notations(note)
        tags = [child.tag for child in note]
        self.assertLess(tags.index("notations"), tags.index("lyric"))
        self.assertLess(tags.index("notations"), tags.index("play"))

    def test_children_inside_notations_follow_the_spec_order(self):
        note = sung_note()
        insert_notation_child(note, ElementTree.Element("slur", {"type": "start"}))
        insert_notation_child(note, ElementTree.Element("tied", {"type": "start"}))
        tags = [child.tag for child in note.find("notations")]
        self.assertEqual(tags, ["tied", "slur"], "a tied element belongs before a slur")


class TiePairTest(unittest.TestCase):
    def test_a_tie_is_sound_and_engraving_together(self):
        note = sung_note()
        self.assertEqual(add_tie(note, "start"), 2)
        self.assertEqual([tie.get("type") for tie in note.findall("tie")], ["start"])
        self.assertEqual([tied.get("type") for tied in note.findall("notations/tied")], ["start"])

    def test_a_second_call_adds_nothing(self):
        note = sung_note()
        add_tie(note, "start")
        self.assertEqual(add_tie(note, "start"), 0)

    def test_an_existing_tie_gets_its_missing_engraving(self):
        """The asymmetry the advisory verifier reports; the writer repairs it."""
        note = sung_note(tie="start")
        self.assertEqual(add_tie(note, "start"), 1)
        self.assertEqual(len(note.findall("notations/tied")), 1)
        ok, error = validate(note)
        self.assertTrue(ok, error)

    def test_a_rest_is_never_tied(self):
        rest = ElementTree.fromstring('<note><rest/><duration>4</duration><voice>1</voice></note>')
        self.assertEqual(add_tie(rest, "start"), 0)
        self.assertEqual(rest.findall("tie"), [])

    def test_removing_a_tie_clears_both_places_and_the_empty_notations(self):
        note = sung_note()
        add_tie(note, "start")
        self.assertEqual(remove_tie(note, "start"), 2)
        self.assertEqual(note.findall("tie"), [])
        self.assertIsNone(note.find("notations"), "an empty <notations> must not stay behind")
        tags = [child.tag for child in note]
        self.assertLess(tags.index("staff"), tags.index("lyric"))


if __name__ == "__main__":
    unittest.main()
