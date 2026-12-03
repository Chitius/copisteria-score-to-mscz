from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scorepipe.agent_facts import (
    merge_agent_facts,
    normalize_agent_facts,
    validate_agent_facts,
)
from scorepipe.facts import load_facts


def payload(**extra):
    base = {
        "producer": {"name": "agent-visual", "pages": [1]},
        "credits": [
            {
                "type": "title",
                "text": "Song Title",
                "page": 1,
                "bbox": [240, 20, 360, 60],
                "evidence": "top centre title",
                "confidence": 0.98,
            }
        ],
        "marks": [
            {
                "measure": 1,
                "beat": 0,
                "placement": "above",
                "text": "q = 72",
                "tempo": 72,
                "page": 1,
                "bbox": [60, 70, 110, 95],
                "evidence": "tempo above the first system",
                "confidence": 0.95,
            }
        ],
        "unresolved": [],
    }
    base.update(extra)
    return base


class AgentFactsTest(unittest.TestCase):
    def test_valid_evidence_is_accepted(self):
        self.assertEqual(validate_agent_facts(payload(), page_count=1, measure_count=31), [])

    def test_missing_evidence_and_crop_are_rejected(self):
        bad = payload()
        del bad["marks"][0]["evidence"]
        del bad["marks"][0]["bbox"]
        problems = validate_agent_facts(bad)
        self.assertTrue(any("evidence is required" in problem for problem in problems))
        self.assertTrue(any("bbox or crop is required" in problem for problem in problems))

    def test_page_and_measure_bounds_are_checked(self):
        bad = payload()
        bad["marks"][0]["page"] = 3
        bad["marks"][0]["measure"] = 40
        problems = validate_agent_facts(bad, page_count=2, measure_count=31)
        self.assertTrue(any("exceeds 2" in problem for problem in problems))
        self.assertTrue(any("exceeds 31" in problem for problem in problems))

    def test_valid_correction_is_accepted_but_not_a_mark(self):
        data = payload(
            corrections=[
                {
                    "measure": 30,
                    "beat": 3.5,
                    "staff": 1,
                    "from": "C8",
                    "to": "C7",
                    "page": 1,
                    "bbox": [1, 2, 3, 4],
                    "evidence": "ledger-line octave looks one too high",
                    "confidence": 0.4,
                    "status": "proposed",
                }
            ]
        )
        self.assertEqual(validate_agent_facts(data, page_count=1, measure_count=31), [])
        merged = merge_agent_facts([data])
        self.assertEqual(len(merged["corrections"]), 1)
        self.assertEqual(len(merged["marks"]), 1)

    def test_identical_pitch_correction_is_rejected(self):
        data = payload(
            corrections=[
                {
                    "measure": 30,
                    "from": "C8",
                    "to": "C8",
                    "page": 1,
                    "bbox": [1, 2, 3, 4],
                    "evidence": "no change",
                }
            ]
        )
        problems = validate_agent_facts(data)
        self.assertTrue(any("identical" in problem for problem in problems))

    def test_merge_deduplicates_same_claim(self):
        merged = merge_agent_facts([payload(), payload()])
        self.assertEqual(len(merged["credits"]), 1)
        self.assertEqual(len(merged["marks"]), 1)
        self.assertEqual(merged["producer"]["pages"], [1])

    def test_printed_credit_labels_are_preserved(self):
        data = payload(
            credits=[
                {"type": "composer", "text": "Original Artist: <artist>", "justify": "right", "page": 1,
                 "bbox": [1, 2, 3, 4], "evidence": "credit"},
                {"type": "arranger", "text": "Arranged by Someone", "justify": "left", "page": 1,
                 "bbox": [1, 2, 3, 4], "evidence": "credit"},
                {"type": "transcriber", "text": "Transcribed by <transcriber>", "page": 1,
                 "bbox": [1, 2, 3, 4], "evidence": "credit"},
            ]
        )
        normalized = normalize_agent_facts(data)
        self.assertEqual(validate_agent_facts(normalized), [])
        self.assertEqual(
            [credit["text"] for credit in normalized["credits"]],
            ["Original Artist: <artist>", "Arranged by Someone", "Transcribed by <transcriber>"],
        )

    def test_invalid_credit_justify_is_rejected(self):
        data = payload(
            credits=[
                {"type": "arranger", "text": "Arranged by Someone", "justify": "top",
                 "page": 1, "bbox": [1, 2, 3, 4], "evidence": "credit"},
            ]
        )
        problems = validate_agent_facts(data)
        self.assertTrue(any("justify" in problem for problem in problems))

    def test_legacy_unresolved_note_becomes_reason(self):
        data = payload(unresolved=[{"page": 1, "note": "too small"}])
        self.assertEqual(validate_agent_facts(normalize_agent_facts(data)), [])

    def test_facts_loader_normalizes_agent_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "facts.json"
            path.write_text(
                json.dumps(
                    payload(
                        credits=[
                            {
                                "type": "composer",
                                "text": "  Original Artist: <artist>  ",
                                "page": 1,
                                "bbox": [1, 2, 3, 4],
                                "evidence": "credit",
                            }
                        ]
                    )
                ),
                encoding="utf-8",
            )
            loaded = load_facts(path)
        self.assertEqual(loaded["credits"][0]["text"], "Original Artist: <artist>")

    def test_mark_staff_validation(self):
        base_mark = {"measure": 1, "text": "L.R.", "page": 1, "bbox": [1, 2, 3, 4], "evidence": "mark"}
        self.assertEqual(validate_agent_facts(payload(marks=[{**base_mark, "staff": 2}])), [])
        for bad in (0, -1, True, "2"):
            problems = validate_agent_facts(payload(marks=[{**base_mark, "staff": bad}]))
            self.assertTrue(any("staff" in problem for problem in problems), bad)

    def test_raw_text_for_dedicated_notation_symbols_is_rejected_unless_literal_text(self):
        def mk(text: str, **extra):
            return {
                "measure": 1,
                "text": text,
                "page": 1,
                "bbox": [1, 2, 3, 4],
                "evidence": "printed mark",
                **extra,
            }

        for bad_text in ("8va - - - - ->", "- - - - end 8va.", "Ped.", "*", "mf"):
            problems = validate_agent_facts(payload(marks=[mk(bad_text)]))
            self.assertTrue(any("mark-should-use-patch" in p for p in problems), (bad_text, problems))
            self.assertEqual(validate_agent_facts(payload(marks=[mk(bad_text, literal_text=True)])), [])

        problems_rit = validate_agent_facts(payload(marks=[mk("rit.")]))
        self.assertTrue(any("mark-missing-gradual" in p for p in problems_rit), problems_rit)
        self.assertEqual(
            validate_agent_facts(payload(marks=[mk("rit.", gradual="ritardando")])), []
        )
        self.assertEqual(validate_agent_facts(payload(marks=[mk("rit.", literal_text=True)])), [])

        for ok_text in ("tranquil", "M.D.", "L.R.", "dolce", "poco a poco"):
            self.assertEqual(validate_agent_facts(payload(marks=[mk(ok_text)])), [], ok_text)


    def test_prepare_scaffold_creates_valid_skeletons_and_never_overwrites(self):
        import subprocess
        import sys
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            imgs = root / "imgs"
            imgs.mkdir()
            for name in ("page-1.png", "page-2.png"):
                Image.new("RGB", (20, 20), "white").save(imgs / name)
            out = root / "packet"
            script = Path(__file__).resolve().parents[1] / "scripts" / "agent_facts.py"
            res = subprocess.run(
                [sys.executable, str(script), "prepare", "--pdf", str(pdf), "--images", str(imgs), "--outdir", str(out), "--scaffold"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            p1 = out / "facts" / "agent-page01.json"
            p2 = out / "facts" / "agent-page02.json"
            self.assertTrue(p1.is_file())
            self.assertTrue(p2.is_file())
            d1 = json.loads(p1.read_text(encoding="utf-8"))
            self.assertEqual(validate_agent_facts(d1, page_count=2), [])
            self.assertEqual(d1["producer"]["pages"], [1])

            # Edit page 1 and re-run --scaffold: must not overwrite existing file
            d1["credits"].append({"type": "title", "text": "Edited", "page": 1, "bbox": [0, 0, 10, 10], "evidence": "ok", "confidence": 0.9})
            p1.write_text(json.dumps(d1), encoding="utf-8")
            res2 = subprocess.run(
                [sys.executable, str(script), "prepare", "--pdf", str(pdf), "--images", str(imgs), "--outdir", str(out), "--scaffold"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr + res2.stdout)
            self.assertIn("2 existing skipped", res2.stdout)
            reloaded = json.loads(p1.read_text(encoding="utf-8"))
            self.assertEqual(len(reloaded["credits"]), 1)


if __name__ == "__main__":
    unittest.main()
