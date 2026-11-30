from __future__ import annotations

import unittest
from pathlib import Path

from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_pipeline
from scorepipe.passes import INJECT_PASSES, STRUCTURAL_PASSES

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"

FACTS = {
    "marks": [],
    "credits": [
        {"type": "title", "text": "Song Title"},
        {"type": "composer", "text": "Joe Hisaishi"},
    ],
}


class CreditsTest(unittest.TestCase):
    def test_credits_are_inserted_before_part_list(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts=FACTS)
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        texts = [credit.findtext("credit-words") for credit in doc.root.findall("credit")]
        self.assertIn("Song Title", texts)
        self.assertIn("Joe Hisaishi", texts)
        tags = [child.tag for child in doc.root]
        self.assertLess(tags.index("credit"), tags.index("part-list"))

    def test_credits_are_idempotent(self):
        doc = Document.load(FIXTURE)
        ctx = Context(facts=FACTS)
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        again = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        self.assertEqual(again.changes, 0)
        self.assertEqual(len(doc.root.findall("credit")), 2)

    def test_copyright_and_translator_are_accepted_and_styled(self):
        from xml.etree import ElementTree

        from scorepipe.agent_facts import validate_agent_facts
        from scorepipe.core.mscx import MsxcDocument
        from scorepipe.passes.mscx_facts import ApplyCreditsDisplay

        facts = {
            "credits": [
                {"type": "translator", "text": "Translator", "justify": "right"},
                {"type": "copyright", "text": "© YXY Piano Covers 2023"},
            ]
        }
        evidence = {
            "credits": [
                {**credit, "page": 1, "bbox": [0, 0, 10, 10], "evidence": "printed"}
                for credit in facts["credits"]
            ]
        }
        self.assertEqual(validate_agent_facts(evidence), [])
        doc = Document.load(FIXTURE)
        run_pipeline(doc, Context(facts=facts), structural=STRUCTURAL_PASSES, inject=INJECT_PASSES, verifiers=[])
        types = [credit.findtext("credit-type") for credit in doc.root.findall("credit")]
        self.assertEqual(types, ["translator", "copyright"])
        # MuseScore imports every credit as an unstyled Text in a trailing frame (4.6); the
        # display pass moves the frame before measure 1 and gives each Text its style.
        mscx = """
        <museScore><Score><Staff id="1"><Measure>
          <voice><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>
        </Measure><VBox><Text><text>Translator</text></Text><Text><text>© YXY Piano Covers 2023</text></Text></VBox>
        </Staff></Score></museScore>
        """
        display = MsxcDocument(ElementTree.fromstring(mscx))
        ApplyCreditsDisplay().run(display, Context(facts=facts))
        styles = {
            (node.findtext("text") or "").strip(): node.findtext("style")
            for node in display.root.findall(".//VBox/Text")
        }
        self.assertEqual(styles, {"Translator": "translator", "© YXY Piano Covers 2023": "copyright"})
        staff = display.root.find("Score/Staff")
        self.assertEqual([child.tag for child in staff][:2], ["VBox", "Measure"])
        self.assertEqual(ApplyCreditsDisplay().run(display, Context(facts=facts)).changed, 0)

    def test_copyright_line_must_use_the_copyright_type(self):
        from scorepipe.agent_facts import validate_agent_facts

        def credit(credit_type: str) -> dict:
            return {"type": credit_type, "text": "© 2023 Someone", "page": 1, "bbox": [0, 0, 10, 10], "evidence": "printed"}

        bad = {"credits": [credit("composer")]}
        self.assertTrue(any("credit-type-mismatch" in p for p in validate_agent_facts(bad)))
        good = {"credits": [credit("copyright")]}
        self.assertEqual(validate_agent_facts(good), [])


if __name__ == "__main__":
    unittest.main()
