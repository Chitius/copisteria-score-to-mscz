from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.pass_base import Context, Phase
from scorepipe.core.pipeline import run_phase
from scorepipe.passes import DISPLAY_PASSES

MSCX = """
<museScore><Score><Staff id="1"><Measure>
  <voice><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>
</Measure></Staff></Score></museScore>
"""

FACTS = {
    "credits": [
        {"type": "title", "text": "Song Title"},
        {"type": "composer", "text": "Joe Hisaishi"},
    ]
}


class CreditsDisplayTest(unittest.TestCase):
    def test_credits_land_in_the_title_frame(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        run_phase(doc, DISPLAY_PASSES, Context(facts=FACTS), Phase.DISPLAY)
        boxes = doc.root.findall("Score/Staff/VBox")
        self.assertEqual(len(boxes), 2)
        styles = [box.findtext("Text/style") for box in boxes]
        self.assertEqual(styles, ["title", "composer"])

    def test_second_run_is_idempotent(self):
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        ctx = Context(facts=FACTS)
        run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        again = run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        self.assertEqual(again.changes, 0)

    def test_arranger_is_appended_to_the_composer_line(self):
        facts = {
            "credits": [
                {"type": "title", "text": "Song Title"},
                {"type": "composer", "text": "Joe Hisaishi"},
                {"type": "arranger", "text": "Arranger Name"},
            ]
        }
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        styles = [box.findtext("Text/style") for box in doc.root.findall("Score/Staff/VBox")]
        self.assertEqual(styles, ["title", "composer"])
        composer_text = doc.root.findtext(".//Text[style='composer']/text")
        self.assertIn("Joe Hisaishi", composer_text)
        self.assertIn("Arranger Name", composer_text)

    def test_imported_credit_frame_goes_before_the_first_measure(self):
        # MuseScore imports MusicXML credits as a VBox after the measures.  The credit order must
        # not matter: convert.py --arranger used to list the arranger first, which put the title
        # frame after measure 1 on one scan.
        imported = """
        <museScore><Score><Staff id="1">
          <Measure><voice><Chord><durationType>whole</durationType>
            <Note><pitch>60</pitch></Note></Chord></voice></Measure>
          <VBox><Text><style>title</style><text>Song Title</text></Text>
            <Text><style>composer</style><text>Joe Hisaishi</text></Text></VBox>
        </Staff></Score></museScore>
        """
        facts = {
            "credits": [
                {"type": "arranger", "text": "Arranger Name"},
                {"type": "title", "text": "Song Title"},
                {"type": "composer", "text": "Joe Hisaishi"},
            ]
        }
        doc = MsxcDocument(ElementTree.fromstring(imported))
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        staff = doc.root.find("Score/Staff")
        tags = [child.tag for child in staff]
        self.assertEqual(tags.index("VBox"), 0, tags)
        self.assertLess(tags.index("VBox"), tags.index("Measure"), tags)

    def test_left_justified_arranger_uses_poet_slot_and_stays_separate(self):
        facts = {
            "credits": [
                {"type": "title", "text": "Original Soundtrack"},
                {"type": "arranger", "text": "Arranged by: <arranger>", "justify": "left"},
                {"type": "composer", "text": "Composed by: <composer>", "justify": "right"},
            ]
        }
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        styles = [box.findtext("Text/style") for box in doc.root.findall("Score/Staff/VBox")]
        self.assertEqual(styles, ["title", "poet", "composer"])
        self.assertEqual(doc.root.findtext(".//Text[style='poet']/text"), "Arranged by: <arranger>")
        self.assertEqual(doc.root.findtext(".//Text[style='composer']/text"), "Composed by: <composer>")
        again = run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        self.assertEqual(again.changes, 0)

    def test_imported_multiline_same_side_credits_preserve_facts_order(self):
        imported = """
        <museScore><Score><Staff id="1">
          <Measure><voice><Chord><durationType>whole</durationType>
            <Note><pitch>60</pitch></Note></Chord></voice></Measure>
          <VBox>
            <Text><style>title</style><text>A Song Title</text></Text>
            <Text><text>Performed by A. Performer</text></Text>
            <Text><text>Sheets by Studio &amp; Co.</text></Text>
            <Text><style>composer</style><text>Revised by B. Editor</text></Text>
          </VBox>
        </Staff></Score></museScore>
        """
        facts = {
            "credits": [
                {"type": "title", "text": "A Song Title", "justify": "center"},
                {"type": "composer", "text": "Performed by A. Performer", "justify": "right"},
                {"type": "composer", "text": "Sheets by Studio & Co.", "justify": "right"},
                {"type": "composer", "text": "Revised by B. Editor", "justify": "right"},
            ]
        }
        doc = MsxcDocument(ElementTree.fromstring(imported))
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        staff = doc.root.find("Score/Staff")
        tags = [child.tag for child in staff]
        self.assertLess(tags.index("VBox"), tags.index("Measure"), tags)
        composer_nodes = [
            node for node in doc.root.iter("Text") if node.findtext("style") == "composer"
        ]
        self.assertEqual(len(composer_nodes), 1)
        self.assertEqual(
            composer_nodes[0].findtext("text"),
            "Performed by A. Performer\nSheets by Studio & Co.\nRevised by B. Editor",
        )
        again = run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        self.assertEqual(again.changes, 0)

    def test_multiline_side_credit_reaches_a_fixed_point(self):
        # A credit whose text already contains its own line break used to be compared against
        # the set of its joined lines, so every round appended the lines again and spawned a
        # second frame: the display phase ran to max_rounds and the whole run failed.
        facts = {
            "credits": [
                {"type": "title", "text": "A Song Title"},
                {"type": "arranger", "text": "Site Name\nwww.example.com", "justify": "left"},
                {"type": "composer", "text": "Studio Name\nExample Studio", "justify": "right"},
            ]
        }
        doc = MsxcDocument(ElementTree.fromstring(MSCX))
        ctx = Context(facts=facts)
        run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        texts = list(doc.root.iter("Text"))
        poet = [
            node.findtext("text") for node in texts if node.findtext("style") == "poet"
        ]
        composer = [
            node.findtext("text") for node in texts if node.findtext("style") == "composer"
        ]
        self.assertEqual(poet, ["Site Name\nwww.example.com"])
        self.assertEqual(composer, ["Studio Name\nExample Studio"])
        self.assertEqual(len(doc.root.findall("Score/Staff/VBox")), 3)
        again = run_phase(doc, DISPLAY_PASSES, ctx, Phase.DISPLAY)
        self.assertEqual(again.changes, 0)
        self.assertEqual(len(doc.root.findall("Score/Staff/VBox")), 3)

    def test_imported_multiline_side_credit_moves_before_the_measures(self):
        imported = """
        <museScore><Score><Staff id="1">
          <Measure><voice><Chord><durationType>whole</durationType>
            <Note><pitch>60</pitch></Note></Chord></voice></Measure>
          <VBox><Text><style>composer</style><text>Studio Name
Example Studio</text></Text></VBox>
        </Staff></Score></museScore>
        """
        facts = {
            "credits": [
                {"type": "composer", "text": "Studio Name\nExample Studio", "justify": "right"},
            ]
        }
        doc = MsxcDocument(ElementTree.fromstring(imported))
        run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        staff = doc.root.find("Score/Staff")
        tags = [child.tag for child in staff]
        self.assertEqual(tags.index("VBox"), 0, tags)
        self.assertLess(tags.index("VBox"), tags.index("Measure"), tags)
        again = run_phase(doc, DISPLAY_PASSES, Context(facts=facts), Phase.DISPLAY)
        self.assertEqual(again.changes, 0)


if __name__ == "__main__":
    unittest.main()
