from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from scorepipe.cli import main
from scorepipe.core.invariants import Violation
from scorepipe.core.pipeline import PhaseReport, RunReport, TraceEntry

SCORE = """<?xml version="1.0" encoding="UTF-8"?>
<museScore version="4.4">
  <Score><Staff id="1"><Measure>
    <voice><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>
    <voice><Rest><visible>0</visible><durationType>measure</durationType></Rest></voice>
  </Measure></Staff></Score>
</museScore>
"""
CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container><rootfiles><rootfile full-path="score.mscx"/></rootfiles></container>
"""


class CliTest(unittest.TestCase):
    def _work(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_mscz_display_pipeline_runs_end_to_end(self):
        work = self._work()
        source = work / "in.mscz"
        target = work / "out.mscz"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("META-INF/container.xml", CONTAINER)
            archive.writestr("score.mscx", SCORE)

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main([str(source), "-o", str(target)])
        output = buffer.getvalue()

        self.assertEqual(code, 0, output)
        self.assertIn("verifier: clean", output)
        self.assertTrue(target.is_file())
        with zipfile.ZipFile(target) as archive:
            score = archive.read("score.mscx").decode("utf-8")
        self.assertNotIn("<visible>0</visible>", score)
        self.assertEqual(score.count("<voice>"), 1)

    def test_list_passes(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--list-passes"])
        self.assertEqual(code, 0)
        output = buffer.getvalue()
        self.assertIn("dedupe_ties", output)
        self.assertIn("canonical_voice_order", output)

    def test_check_mode_never_writes(self):
        work = self._work()
        source = work / "check_in.mscz"
        target = work / "check_out.mscz"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("META-INF/container.xml", CONTAINER)
            archive.writestr("score.mscx", SCORE)
        if target.exists():
            target.unlink()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main([str(source), "--check", "-o", str(target)])
        self.assertEqual(code, 0, buffer.getvalue())
        self.assertFalse(target.exists())

    def test_display_failure_is_written_to_final_report(self):
        work = self._work()
        source = Path(__file__).parent / "fixtures" / "tiny.musicxml"
        output = work / "display_report.musicxml"
        report_path = work / "display_report.json"
        display_report = RunReport(
            phases=[PhaseReport(phase="display", rounds=2, changes=1, stable=True)],
            trace=[TraceEntry("display", 1, "mock_display", 1, "before", "after")],
            verifier=[Violation("mscx-measure-length", 8, "mock failure")],
        )
        with patch("scorepipe.cli.export_and_display", return_value=display_report):
            code = main(
                [
                    str(source),
                    "-o",
                    str(output),
                    "--mscz-out",
                    str(work / "display_report.mscz"),
                    "--report",
                    str(report_path),
                ]
            )

        self.assertEqual(code, 1)
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [phase["phase"] for phase in payload["phases"]],
            ["structural", "inject", "display"],
        )
        self.assertEqual(payload["verifier"][0]["code"], "mscx-measure-length")
        self.assertEqual(payload["trace"][-1]["pass"], "mock_display")

    def test_tuplet_precedes_pipeline_and_ottava_follows_it(self):
        work = self._work()
        patch_path = work / "mixed-patches.json"
        patch_path.write_text(
            json.dumps(
                {
                    "patches": [
                        {"op": "tuplet"},
                        {"op": "ottava"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        events = []

        def fake_apply(doc, payload, trace=None):
            events.append(payload["patches"][0]["op"])
            return 1

        def fake_pipeline(*args, **kwargs):
            events.append("pipeline")
            return RunReport()

        with (
            patch("scorepipe.cli.validate_patches", return_value=[]),
            patch("scorepipe.cli.apply_patches", side_effect=fake_apply),
            patch("scorepipe.cli.run_pipeline", side_effect=fake_pipeline),
        ):
            code = main(
                [
                    str(Path(__file__).parent / "fixtures" / "tiny.musicxml"),
                    "--patches",
                    str(patch_path),
                    "--check",
                ]
            )

        self.assertEqual(code, 1)
        self.assertEqual(events, ["tuplet", "pipeline", "ottava"])

    def test_truncate_overfull_requires_an_mscz_output(self):
        with self.assertRaises(SystemExit) as raised:
            main([str(Path(__file__).parent / "fixtures" / "tiny.musicxml"), "--truncate-overfull"])
        self.assertNotEqual(raised.exception.code, 0)

    def test_pad_last_measure_flag_pads_short_final_bar(self):
        work = self._work()
        source = work / "short_end.musicxml"
        source.write_text(
            """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff></note>
    </measure>
    <measure number="2">
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
    </measure>
  </part>
</score-partwise>
""".strip(),
            encoding="utf-8",
        )
        default_out = work / "default.musicxml"
        padded_out = work / "padded.musicxml"
        self.assertEqual(main([str(source), "-o", str(default_out)]), 1)
        self.assertEqual(main([str(source), "-o", str(padded_out), "--pad-last-measure"]), 0)

    def test_direction_patch_refreshes_verifiers(self):
        work = self._work()
        source = work / "conflict.musicxml"
        source.write_text(
            """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <direction placement="above">
        <direction-type><octave-shift type="down" size="8" number="1"/></direction-type>
        <staff>2</staff>
      </direction>
      <direction placement="below">
        <direction-type><pedal type="start" line="yes"/></direction-type>
        <staff>2</staff>
      </direction>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice><staff>2</staff></note>
      <direction placement="above">
        <direction-type><octave-shift type="stop" size="8" number="1"/></direction-type>
        <staff>2</staff>
      </direction>
      <direction placement="below">
        <direction-type><pedal type="stop" line="yes"/></direction-type>
        <staff>2</staff>
      </direction>
    </measure>
  </part>
</score-partwise>
""".strip(),
            encoding="utf-8",
        )
        initial_report = work / "initial-report.json"
        self.assertEqual(main([str(source), "--check", "--report", str(initial_report)]), 1)
        self.assertTrue(
            any(
                v["code"] == "direction-conflict"
                for v in json.loads(initial_report.read_text(encoding="utf-8"))["verifier"]
            )
        )

        remove_patch = work / "remove-pedal.json"
        remove_patch.write_text(
            json.dumps(
                {
                    "patches": [
                        {
                            "op": "pedal",
                            "mode": "remove",
                            "status": "accepted",
                            "staff": 2,
                            "start": {"measure": 1, "beat": 0},
                            "end": {"measure": 1, "beat": 4},
                            "page": 1,
                            "bbox": [10, 20, 30, 40],
                            "evidence": "misread 8vb as pedal",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        out_xml = work / "clean.musicxml"
        out_report = work / "clean-report.json"
        code = main(
            [
                str(source),
                "--patches",
                str(remove_patch),
                "-o",
                str(out_xml),
                "--report",
                str(out_report),
            ]
        )
        self.assertEqual(code, 0)
        report_payload = json.loads(out_report.read_text(encoding="utf-8"))
        self.assertEqual(report_payload["verifier"], [])

        add_patch = work / "add-pedal.json"
        add_patch.write_text(
            json.dumps(
                {
                    "patches": [
                        {
                            "op": "pedal",
                            "mode": "add",
                            "status": "accepted",
                            "staff": 2,
                            "start": {"measure": 1, "beat": 0},
                            "end": {"measure": 1, "beat": 4},
                            "page": 1,
                            "bbox": [10, 20, 30, 40],
                            "evidence": "add conflicting pedal at same beat",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        bad_report = work / "bad-report.json"
        bad_code = main(
            [
                str(out_xml),
                "--patches",
                str(add_patch),
                "--check",
                "--report",
                str(bad_report),
            ]
        )
        self.assertEqual(bad_code, 1)
        bad_payload = json.loads(bad_report.read_text(encoding="utf-8"))
        self.assertTrue(any(v["code"] == "direction-conflict" for v in bad_payload["verifier"]))

    def test_ottava_patch_is_renumbered_after_the_pipeline(self):
        """Direction patches land after the fixpoint, so their numbering must be recycled too.

        A patch picks ``max + 1`` for its octave shift.  MuseScore tracks the open spans in a fixed
        table and silently drops the pitch fold above it, so the CLI runs the recycling pass once
        more after the patches: here the patched span reuses the free slot 1 instead of keeping 2.
        """
        work = self._work()
        source = work / "eight-va.musicxml"
        source.write_text(
            """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <direction placement="above">
        <direction-type><octave-shift type="down" size="8" number="1"/></direction-type>
        <staff>1</staff>
      </direction>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff></note>
      <direction placement="above">
        <direction-type><octave-shift type="stop" size="8" number="1"/></direction-type>
        <staff>1</staff>
      </direction>
    </measure>
    <measure number="2">
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff></note>
    </measure>
  </part>
</score-partwise>
""".strip(),
            encoding="utf-8",
        )
        patch_path = work / "add-ottava.json"
        patch_path.write_text(
            json.dumps(
                {
                    "patches": [
                        {
                            "op": "ottava",
                            "subtype": "8va",
                            "staff": 1,
                            "start": {"measure": 2, "beat": 0},
                            "end": {"measure": 2, "beat": 4},
                            "status": "accepted",
                            "accepted_by": "reviewer",
                            "page": 1,
                            "bbox": [10, 20, 30, 40],
                            "evidence": "printed 8va over m2",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        out_xml = work / "out.musicxml"
        out_report = work / "report.json"
        code = main(
            [
                str(source),
                "--patches",
                str(patch_path),
                "-o",
                str(out_xml),
                "--report",
                str(out_report),
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out_report.read_text(encoding="utf-8"))["verifier"], [])
        numbers = [
            element.get("number")
            for element in ElementTree.parse(str(out_xml)).getroot().iter("octave-shift")
        ]
        self.assertEqual(numbers, ["1", "1", "1", "1"], "the patched span reuses the freed slot")

    def test_mscz_rejects_options_the_display_branch_would_ignore(self):
        work = self._work()
        source = work / "input.mscz"
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("META-INF/container.xml", CONTAINER)
            archive.writestr("score.mscx", SCORE)
        cases = {
            "--facts": "facts.json",
            "--layout": "layout.json",
            "--patches": "patches.json",
            "--title": "Title",
            "--composer": "Composer",
            "--omr": "omr {pdf} {outdir}",
            "--omr-dir": "omr-pages",
            "--compare-golden": "golden.musicxml",
            "--truncate-overfull": None,
            "--mscz-out": "other.mscz",
            "--musescore": "musescore",
            "--repair-measure-length": None,
            "--pad-last-measure": None,
        }
        for option, value in cases.items():
            with self.subTest(option=option):
                argv = [str(source), option] + ([value] if value is not None else [])
                stderr = io.StringIO()
                with (
                    patch("scorepipe.cli._read_mscz") as read_mscz,
                    contextlib.redirect_stderr(stderr),
                ):
                    with self.assertRaises(SystemExit) as raised:
                        main(argv)
                self.assertNotEqual(raised.exception.code, 0)
                self.assertIn(f"{option} is not supported for .mscz input", stderr.getvalue())
                read_mscz.assert_not_called()

    def test_invalid_facts_return_nonzero_before_writing_output(self):
        work = self._work()
        facts = work / "invalid-facts.json"
        facts.write_text(
            json.dumps({"marks": [{"measure": 0, "text": "bad"}]}), encoding="utf-8"
        )
        output = work / "must-not-exist.musicxml"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(
                [str(Path(__file__).parent / "fixtures" / "tiny.musicxml"), "--facts", str(facts), "-o", str(output)]
            )
        self.assertEqual(code, 1)
        self.assertIn("marks[0]: measure must be a positive integer", stdout.getvalue())
        self.assertFalse(output.exists())

    def test_unknown_fact_targets_return_nonzero_before_writing_output(self):
        work = self._work()
        source = Path(__file__).parent / "fixtures" / "tiny.musicxml"
        cases = (
            ({"part": "P9", "measure": 1, "text": "bad"}, "unknown part 'P9'"),
            ({"measure": 99, "text": "bad"}, "measure 99 exceeds"),
        )
        for index, (mark, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                facts = work / f"bad-target-{index}.json"
                facts.write_text(json.dumps({"marks": [mark]}), encoding="utf-8")
                output = work / f"must-not-exist-{index}.musicxml"
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    code = main([str(source), "--facts", str(facts), "-o", str(output)])
                self.assertEqual(code, 1)
                self.assertIn(expected, stdout.getvalue())
                self.assertFalse(output.exists())

    def test_musicxml_hash_mismatch_blocks_facts_and_patches(self):
        work = self._work()
        source = Path(__file__).parent / "fixtures" / "tiny.musicxml"
        for option, payload in (
            ("--facts", {"producer": {"musicxml_sha256": "0" * 64}, "marks": []}),
            ("--patches", {"musicxml_sha256": "0" * 64, "patches": []}),
        ):
            with self.subTest(option=option):
                payload_path = work / f"{option[2:]}.json"
                payload_path.write_text(json.dumps(payload), encoding="utf-8")
                output = work / f"{option[2:]}-output.musicxml"
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    code = main([str(source), option, str(payload_path), "-o", str(output)])
                self.assertEqual(code, 1)
                self.assertIn("musicxml_sha256 mismatch", stdout.getvalue())
                self.assertFalse(output.exists())

    def test_missing_and_matching_musicxml_hashes_keep_the_normal_flow(self):
        work = self._work()
        source = Path(__file__).parent / "fixtures" / "tiny.musicxml"
        matching = hashlib.sha256(source.read_bytes()).hexdigest()
        for name, payload in (
            ("without-hash", {"marks": []}),
            ("matching-hash", {"musicxml_sha256": matching, "marks": []}),
        ):
            with self.subTest(name=name):
                facts = work / f"{name}.json"
                facts.write_text(json.dumps(payload), encoding="utf-8")
                code = main([str(source), "--facts", str(facts), "--check"])
                self.assertEqual(code, 0)

    def test_page_directory_hash_declaration_warns_instead_of_blocking(self):
        work = self._work()
        pages = Path(__file__).parent / "fixtures" / "pages"
        for option, payload in (
            ("--facts", {"producer": {"musicxml_sha256": "0" * 64}, "marks": []}),
            ("--patches", {"musicxml_sha256": "0" * 64, "patches": []}),
        ):
            with self.subTest(option=option):
                payload_path = work / f"directory-{option[2:]}.json"
                payload_path.write_text(json.dumps(payload), encoding="utf-8")
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    code = main([str(pages), option, str(payload_path), "--check"])
                self.assertEqual(code, 0, stdout.getvalue())
                self.assertIn("warning:", stdout.getvalue())
                self.assertIn("cannot be independently verified", stdout.getvalue())

    def test_pdf_input_hash_is_checked_before_omr(self):
        work = self._work()
        source = work / "source.pdf"
        source.write_bytes(b"pdf source")
        facts = work / "wrong-pdf.json"
        facts.write_text(
            json.dumps({"producer": {"pdf_sha256": "0" * 64}, "marks": []}), encoding="utf-8"
        )
        stdout = io.StringIO()
        with patch("scorepipe.cli.run_omr") as run_omr, contextlib.redirect_stdout(stdout):
            code = main([str(source), "--omr", "unused", "--facts", str(facts), "--check"])
        self.assertEqual(code, 1)
        self.assertIn("source_pdf_sha256 mismatch", stdout.getvalue())
        run_omr.assert_not_called()


if __name__ == "__main__":
    unittest.main()
