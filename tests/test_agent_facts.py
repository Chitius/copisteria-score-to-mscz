from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scorepipe.agent_facts import (
    merge_agent_facts,
    normalize_agent_facts,
    validate_agent_facts,
)
from scorepipe.facts import load_facts


def _agent_facts_script():
    """Load `scripts/agent_facts.py` as a module so its CLI functions can be called directly."""
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "agent_facts.py"
    spec = importlib.util.spec_from_file_location("_agent_facts_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _draft_entry(kind, text, page, measure, action, suggested):
    return {
        "kind": kind,
        "text": text,
        "page": page,
        "measure": measure,
        "printed_measure": measure,
        "state": "missing",
        "action": action,
        "confidence": "low" if action.startswith("confirm-then") else "medium",
        "suggested": suggested,
    }


def _suggested(text, page, measure, **payload):
    return {
        "measure": measure,
        "beat": 0,
        "placement": "above",
        "page": page,
        "bbox": [50.0, 60.0, 90.0, 75.0],
        "evidence": f"text-layer word '{text}' printed above staff 1",
        "status": "proposed",
        "text": text,
        **payload,
    }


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

    def test_merge_keeps_distinct_span_replace_specs_in_one_measure(self):
        first = {
            "kind": "span-replace",
            "measure": 12,
            "staff": 2,
            "voice": "5",
            "start_beat": 1,
            "end_beat": 1.5,
            "events": [{"pitch": "Db3", "duration": "eighth"}],
            "page": 1,
            "bbox": [1, 2, 3, 4],
            "evidence": "first bass eighth",
        }
        second = {
            **first,
            "start_beat": 2,
            "end_beat": 2.5,
            "events": [{"pitch": "C4", "duration": "eighth"}],
            "evidence": "second bass eighth",
        }
        merged = merge_agent_facts([payload(corrections=[first, second])])
        self.assertEqual(
            [(item["start_beat"], item["events"][0]["pitch"]) for item in merged["corrections"]],
            [(1, "Db3"), (2, "C4")],
        )

    def test_merge_keeps_distinct_add_corrections_at_one_anchor(self):
        first = {
            "kind": "add",
            "measure": 4,
            "beat": 1,
            "staff": 1,
            "voice": "1",
            "pitch": "C5",
            "duration": "quarter",
            "page": 1,
            "bbox": [1, 2, 3, 4],
            "evidence": "added third",
        }
        second = {**first, "pitch": "E5", "evidence": "added fifth"}
        merged = merge_agent_facts([payload(corrections=[first, second])])
        self.assertEqual([item["pitch"] for item in merged["corrections"]], ["C5", "E5"])

    def test_merge_still_deduplicates_identical_span_replace_claims(self):
        correction = {
            "kind": "span-replace",
            "measure": 12,
            "staff": 2,
            "voice": "5",
            "start_beat": 1,
            "end_beat": 1.5,
            "events": [{"pitch": "Db3", "duration": "eighth"}],
            "page": 1,
            "bbox": [1, 2, 3, 4],
            "evidence": "same claim",
        }
        merged = merge_agent_facts(
            [payload(corrections=[correction]), payload(corrections=[correction])]
        )
        self.assertEqual(len(merged["corrections"]), 1)

    def test_merge_deduplicates_nested_dict_key_order_and_float_spelling(self):
        first = {
            "kind": "span-replace",
            "measure": 12,
            "staff": 2,
            "voice": "5",
            "start_beat": 0,
            "end_beat": 0.5,
            "events": [{"pitch": "Db3", "duration": "eighth"}],
            "page": 1,
            "bbox": [1, 2, 3, 4],
            "evidence": "first page",
        }
        second = {
            "kind": "span-replace",
            "measure": 12,
            "staff": 2,
            "voice": "5",
            "start_beat": 0.0,
            "end_beat": 0.5,
            "events": [{"duration": "eighth", "pitch": "Db3"}],
            "page": 2,
            "bbox": [5, 6, 7, 8],
            "evidence": "second page",
        }
        merged = merge_agent_facts([payload(corrections=[first]), payload(corrections=[second])])
        self.assertEqual(len(merged["corrections"]), 1)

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


class DraftFactsOutTest(unittest.TestCase):
    """`draft --facts-out` must write every fact proposal, not only the confident ones."""

    RESULTS = {
        "entries": [
            _draft_entry(
                "rehearsal", "A", 1, 5, "confirm-then-add-fact",
                {
                    "measure": 5, "beat": 0, "placement": "above", "page": 1,
                    "bbox": [50.0, 60.0, 90.0, 75.0],
                    "evidence": "text-layer word 'A' printed above staff 1 (system 2)",
                    "status": "proposed", "rehearsal": "A",
                },
            ),
            _draft_entry(
                "gradual", "rit.", 1, 7, "add-fact",
                _suggested("rit.", 1, 7, gradual="ritardando"),
            ),
            _draft_entry(
                "dynamic", "mp", 1, 8, "add-patch",
                {"op": "dynamic", "mode": "add", "mark": "mp", "measure": 8, "beat": 0,
                 "staff": 1, "page": 1, "bbox": [50.0, 80.0, 58.0, 95.0],
                 "evidence": "text-layer word 'mp'", "status": "proposed"},
            ),
        ],
        "credits": [],
        "warnings": [],
        "pages": [1, 2],
        "summary": {
            "total": 3,
            "by_state": {"missing": 3},
            "by_kind": {"dynamic": 1, "gradual": 1, "rehearsal": 1},
            "todo": [],
        },
        "source_pdf": {"path": "score.pdf", "sha256": "unused"},
    }

    def test_confirm_then_add_proposals_are_written_with_needs_confirmation(self):
        script = _agent_facts_script()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            facts_out = root / "facts"
            with patch("scorepipe.marks_draft.draft_pages", return_value=dict(self.RESULTS)):
                code = script.main(
                    [
                        "draft", "--pdf", str(pdf), "--pages-dir", str(root),
                        "--musicxml", str(pdf), "-o", str(root / "draft.json"),
                        "--facts-out", str(facts_out),
                    ]
                )
            self.assertEqual(code, 0)
            page1 = json.loads((facts_out / "agent-page01.json").read_text(encoding="utf-8"))
            page2 = json.loads((facts_out / "agent-page02.json").read_text(encoding="utf-8"))
            self.assertEqual(page2["marks"], [], "a page with no proposal still gets an empty file")
            self.assertEqual(page2["producer"]["pages"], [2])

            marks = page1["marks"]
            self.assertEqual(len(marks), 2, "the dynamic patch must not become a text mark")
            rehearsal = next(mark for mark in marks if "rehearsal" in mark)
            self.assertTrue(rehearsal["needs_confirmation"])
            gradual = next(mark for mark in marks if mark.get("text") == "rit.")
            self.assertNotIn("needs_confirmation", gradual)
            self.assertEqual(rehearsal["bbox"], [50.0, 60.0, 90.0, 75.0])

            # The produced files must still pass the validators the review loop calls directly.
            self.assertEqual(validate_agent_facts(page1, page_count=2), [])
            self.assertEqual(validate_agent_facts(page2, page_count=2), [])
            merged = merge_agent_facts([page1, page2])
            self.assertEqual(merged["producer"]["pages"], [1, 2])
            self.assertEqual(len(merged["marks"]), 2)
            for mark in merged["marks"]:
                self.assertNotIn("needs_confirmation", mark)

    def test_an_invalid_needs_confirmation_is_rejected(self):
        payload = {
            "producer": {"name": "agent-visual", "pages": [1]},
            "marks": [
                {
                    "measure": 1, "beat": 0, "text": "q = 68", "tempo": 68,
                    "page": 1, "bbox": [1, 2, 3, 4], "evidence": "tempo",
                    "needs_confirmation": "yes",
                }
            ],
        }
        problems = validate_agent_facts(payload)
        self.assertTrue(any("needs_confirmation" in problem for problem in problems))


class BboxEvidenceGateTest(unittest.TestCase):
    """The bbox check must describe the images it was given, and say when it did not run."""

    def _run(self, *argv: str):
        import subprocess
        import sys

        script = Path(__file__).resolve().parents[1] / "scripts" / "agent_facts.py"
        return subprocess.run(
            [sys.executable, str(script), *argv],
            capture_output=True,
            text=True,
            check=False,
        )

    def _facts(self, root: Path) -> Path:
        facts = root / "agent-page01.json"
        facts.write_text(
            json.dumps(
                {
                    "producer": {"name": "agent-visual", "pages": [1]},
                    "credits": [
                        {
                            "type": "title",
                            "text": "Title",
                            "page": 1,
                            "bbox": [10.0, 10.0, 40.0, 30.0],
                            "evidence": "title printed above the first system",
                            "confidence": 0.9,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return facts

    def test_prepare_records_the_resolution_of_the_images_it_was_given(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            images = root / "imgs"
            images.mkdir()
            # copisteria renders the OMR pages at 300 dpi; the packet has to say so, because
            # ``bbox`` is measured in PDF points and every later check converts with this number.
            for name in ("page-1.png", "page-2.png"):
                Image.new("RGB", (620, 880), "white").save(images / name, dpi=(300, 300))

            out = root / "packet"
            result = self._run(
                "prepare", "--pdf", str(root / "score.pdf"), "--images", str(images), "--outdir", str(out)
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["dpi"], 300.0)
            self.assertEqual(manifest["page_count"], 2)

    def test_validate_says_when_it_had_no_page_images_to_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            facts = self._facts(root)
            empty = root / "no-page-images"
            empty.mkdir()

            result = self._run(
                "validate", "--facts", str(facts), "--pages", "1", "--images-dir", str(empty)
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertIn("bbox check did not run", result.stdout)

            strict = self._run(
                "validate",
                "--facts",
                str(facts),
                "--pages",
                "1",
                "--images-dir",
                str(empty),
                "--strict-bbox",
            )
            self.assertEqual(strict.returncode, 1, strict.stdout)
            self.assertIn("bbox check did not run", strict.stdout)

    def test_validate_stays_quiet_when_the_images_are_there(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            facts = self._facts(root)
            Image.new("RGB", (620, 880), "white").save(root / "page-1.png", dpi=(300, 300))

            result = self._run("validate", "--facts", str(facts), "--pages", "1", "--strict-bbox")
            self.assertNotIn("bbox check did not run", result.stdout)

    def test_detections_without_page_images_do_not_crash_the_bbox_check(self):
        """The check can work from detections alone; it used to open a ``None`` image."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            facts = self._facts(root)
            dets = root / "dets"
            dets.mkdir()
            (dets / "score_p01.dets_v7_1.json").write_text(
                json.dumps([{"cls": "noteheadBlack", "xyxy": [10, 20, 30, 40], "conf": 0.9}]),
                encoding="utf-8",
            )

            result = self._run(
                "validate",
                "--facts",
                str(facts),
                "--pages",
                "1",
                "--dets-dir",
                str(dets),
                "--strict-bbox",
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
