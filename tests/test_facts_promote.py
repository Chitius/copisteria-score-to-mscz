"""`agent_facts.py promote`: move one confirmed draft entry into its per-page facts file."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scorepipe.agent_facts import merge_agent_facts, validate_agent_facts


def _agent_facts_script():
    """Load `scripts/agent_facts.py` as a module so the CLI can be called without a subprocess."""
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "agent_facts.py"
    spec = importlib.util.spec_from_file_location("_agent_facts_promote_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _draft() -> dict:
    return {
        "producer": {"name": "agent-visual", "pages": [1, 2], "pdf_sha256": "sha256-of-pdf"},
        "entries": [
            {
                "kind": "metronome", "text": "q = 68", "page": 1, "measure": 1,
                "printed_measure": 1, "state": "missing", "action": "add-fact",
                "confidence": "medium",
                "suggested": {
                    "measure": 1, "beat": 1.24, "placement": "above", "page": 1,
                    "bbox": [69.07, 168.0, 91.44, 199.12],
                    "evidence": "text-layer word 'q = 68' printed above staff 1 (system 1)",
                    "status": "proposed", "text": "q = 68", "tempo": 68,
                    "beat_unit": "quarter",
                },
            },
            {
                "kind": "gradual", "text": "poco rit.", "page": 1, "measure": 3,
                "printed_measure": 3, "state": "missing", "action": "add-fact",
                "confidence": "medium",
                "suggested": {
                    "measure": 3, "beat": 2.59, "placement": "above", "page": 1,
                    "bbox": [331.51, 168.87, 363.59, 180.12],
                    "evidence": "text-layer word 'poco rit.' printed above staff 1 (system 1)",
                    "status": "proposed", "text": "poco rit.", "gradual": "ritardando",
                },
            },
            {
                "kind": "rehearsal", "text": "A", "page": 1, "measure": 5,
                "printed_measure": 5, "state": "missing", "action": "confirm-then-add-fact",
                "confidence": "low",
                "suggested": {
                    "measure": 5, "beat": 0.75, "placement": "above", "page": 1,
                    "bbox": [60.57, 296.52, 68.8, 313.09],
                    "evidence": "text-layer word 'A' printed above staff 1 (system 2)",
                    "status": "proposed", "needs_confirmation": True, "rehearsal": "A",
                },
            },
            {
                "kind": "rehearsal", "text": "C", "page": 2, "measure": 25,
                "printed_measure": 25, "state": "missing", "action": "confirm-then-add-fact",
                "confidence": "low",
                "suggested": {
                    "measure": 25, "beat": 0, "placement": "above", "page": 2,
                    "bbox": [64.28, 176.98, 71.54, 193.55],
                    "evidence": "text-layer word 'C' printed above staff 1 (system 2)",
                    "status": "proposed", "rehearsal": "C",
                },
            },
        ],
    }


class PromoteTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.draft = self.root / "draft.json"
        self.draft.write_text(json.dumps(_draft()), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def script(self):
        return _agent_facts_script()

    def promote(self, *extra: str) -> int:
        return self.script().main(["promote", "--draft", str(self.draft), *extra])

    def page(self, number: int) -> dict:
        return json.loads((self.root / f"agent-page{number:02d}.json").read_text(encoding="utf-8"))

    def test_a_missing_page_file_is_created_from_the_draft_producer(self):
        self.assertEqual(self.promote("--page", "1", "--index", "0"), 0)
        page = self.page(1)
        self.assertEqual(
            page["producer"],
            {"name": "agent-visual", "pages": [1], "pdf_sha256": "sha256-of-pdf"},
        )
        (mark,) = page["marks"]
        self.assertEqual(mark["text"], "q = 68")
        self.assertEqual(mark["tempo"], 68)
        self.assertEqual(mark["beat_unit"], "quarter")
        self.assertEqual(mark["bbox"], [69.07, 168.0, 91.44, 199.12])
        self.assertEqual(
            mark["evidence"], "text-layer word 'q = 68' printed above staff 1 (system 1)"
        )
        # Draft review state never becomes fact data.
        self.assertNotIn("status", mark)
        self.assertNotIn("needs_confirmation", mark)

    def test_an_existing_page_file_keeps_its_credit_and_marks(self):
        existing = {
            "producer": {"name": "agent-visual", "pages": [1], "pdf_sha256": "sha256-of-pdf"},
            "credits": [
                {
                    "type": "title", "text": "Song Title", "page": 1,
                    "bbox": [200, 20, 400, 60], "evidence": "top centre title",
                }
            ],
            "marks": [
                {
                    "measure": 1, "beat": 0, "rehearsal": "INTRO", "page": 1,
                    "bbox": [10, 10, 20, 20], "evidence": "printed INTRO box",
                }
            ],
        }
        (self.root / "agent-page01.json").write_text(json.dumps(existing), encoding="utf-8")
        self.assertEqual(self.promote("--page", "1", "--index", "2"), 0)
        page = self.page(1)
        self.assertEqual(len(page["credits"]), 1)
        self.assertEqual([mark.get("rehearsal") for mark in page["marks"]], ["INTRO", "A"])
        self.assertNotIn("needs_confirmation", page["marks"][1])
        self.assertEqual(page["producer"], existing["producer"])

    def test_beat_zero_override_is_honoured(self):
        self.assertEqual(self.promote("--page", "1", "--index", "1", "--beat", "0"), 0)
        (mark,) = self.page(1)["marks"]
        self.assertEqual(mark["beat"], 0.0)
        self.assertIn("beat", mark)

    def test_measure_and_beat_overrides_replace_the_draft_anchor(self):
        self.assertEqual(
            self.promote("--page", "1", "--index", "2", "--measure", "12", "--beat", "1.5"), 0
        )
        (mark,) = self.page(1)["marks"]
        self.assertEqual((mark["measure"], mark["beat"]), (12, 1.5))
        # evidence/bbox stay the draft's own.
        self.assertEqual(mark["bbox"], [60.57, 296.52, 68.8, 313.09])

    def test_an_output_override_writes_the_given_file(self):
        output = self.root / "elsewhere" / "page.json"
        self.assertEqual(
            self.promote("--page", "1", "--index", "0", "-o", str(output)), 0
        )
        self.assertTrue(output.is_file())
        self.assertFalse((self.root / "agent-page01.json").exists())

    def test_drop_records_nothing_and_creates_no_file(self):
        self.assertEqual(self.promote("--page", "1", "--index", "0", "--drop"), 0)
        self.assertFalse((self.root / "agent-page01.json").exists())
        # ...even for a page that has no entry and no file.
        self.assertEqual(self.promote("--page", "9", "--index", "1", "--drop"), 0)
        self.assertFalse((self.root / "agent-page09.json").exists())

    def test_an_out_of_range_index_is_refused(self):
        self.assertEqual(self.promote("--page", "1", "--index", "99"), 1)
        self.assertFalse((self.root / "agent-page01.json").exists())

    def test_a_missing_draft_is_refused(self):
        code = self.script().main(
            ["promote", "--draft", str(self.root / "nope.json"), "--page", "1", "--index", "0"]
        )
        self.assertEqual(code, 1)

    def test_a_page_without_entries_and_without_a_file_is_refused(self):
        self.assertEqual(self.promote("--page", "9", "--index", "0"), 1)
        self.assertFalse((self.root / "agent-page09.json").exists())

    def test_promoted_files_pass_validate_and_merge(self):
        self.assertEqual(self.promote("--page", "1", "--index", "0"), 0)
        self.assertEqual(self.promote("--page", "1", "--index", "2"), 0)
        self.assertEqual(self.promote("--page", "2", "--index", "3"), 0)
        page1, page2 = self.page(1), self.page(2)
        self.assertEqual(validate_agent_facts(page1, page_count=2), [])
        self.assertEqual(validate_agent_facts(page2, page_count=2), [])
        merged = merge_agent_facts([page1, page2])
        self.assertEqual(merged["producer"]["pages"], [1, 2])
        self.assertEqual(len(merged["marks"]), 3)
        for mark in merged["marks"]:
            self.assertNotIn("needs_confirmation", mark)
            self.assertNotIn("status", mark)


if __name__ == "__main__":
    unittest.main()
