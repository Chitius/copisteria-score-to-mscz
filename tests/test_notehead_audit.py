from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scorepipe.notehead_audit import audit_pdf_noteheads, parse_bbox_noteheads

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"


class NoteheadAuditTest(unittest.TestCase):
    def test_parse_smufl_mscore2_and_empty_scan(self):
        smufl_html = (
            "<page><word>\ue0a2</word><word>\ue0a3\ue0a4\ue0a4</word></page>"
            "<page><word>\ue0a4</word></page>"
        )
        res_smufl = parse_bbox_noteheads(smufl_html)
        self.assertTrue(res_smufl["vector_layer"])
        self.assertEqual(res_smufl["encoding"], "smufl")
        self.assertEqual(res_smufl["total_pdf_noteheads"], 5)
        self.assertEqual(res_smufl["pages"][0]["whole"], 1)
        self.assertEqual(res_smufl["pages"][0]["half"], 1)
        self.assertEqual(res_smufl["pages"][0]["black"], 2)

        mscore2_html = "<page><word>\ue12b\ue12c\ue12d\ue12d</word></page>"
        res_m2 = parse_bbox_noteheads(mscore2_html)
        self.assertTrue(res_m2["vector_layer"])
        self.assertEqual(res_m2["encoding"], "mscore2")
        self.assertEqual(res_m2["total_pdf_noteheads"], 4)

        scan_html = "<page><word>Title</word></page>"
        res_scan = parse_bbox_noteheads(scan_html)
        self.assertFalse(res_scan["vector_layer"])
        self.assertIsNone(res_scan["encoding"])
        self.assertEqual(res_scan["total_pdf_noteheads"], 0)

    def test_audit_pdf_noteheads_compares_per_page_and_flags_drops(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            pages_dir = work / "pages"
            pages_dir.mkdir()
            (pages_dir / "s_p01.musicxml").write_text(
                '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch>'
                '<duration>4</duration><type>whole</type></note></measure></part></score-partwise>',
                encoding="utf-8",
            )
            (pages_dir / "s_p02.musicxml").write_text(
                '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"><note><pitch><step>D</step><octave>4</octave></pitch>'
                '<duration>4</duration><type>whole</type></note></measure></part></score-partwise>',
                encoding="utf-8",
            )
            merged = work / "score.musicxml"
            merged.write_text(
                '<score-partwise><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration><type>half</type><tie type="start"/></note>'
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration><type>half</type><tie type="stop"/></note></measure>'
                '<measure number="2"><note><pitch><step>D</step><octave>4</octave></pitch><duration>4</duration><type>whole</type></note></measure>'
                "</part></score-partwise>",
                encoding="utf-8",
            )
            fake_bbox = (
                "<page><word>\ue0a3</word></page>"
                "<page><word>\ue0a4\ue0a4</word></page>"
            )
            fake_proc = subprocess.CompletedProcess(["pdftotext"], 0, stdout=fake_bbox, stderr="")
            with (
                patch("scorepipe.notehead_audit.shutil.which", return_value="pdftotext"),
                patch("scorepipe.notehead_audit.run_tool", return_value=fake_proc),
            ):
                rep = audit_pdf_noteheads(pdf, musicxml_path=merged, pages_dir=pages_dir)

            self.assertTrue(rep["vector_layer"])
            self.assertEqual(rep["total_pdf_noteheads"], 3)
            self.assertEqual(rep["total_omr_notes"], 3)
            self.assertEqual(rep["total_omr_tie_stops"], 1)
            self.assertEqual(rep["pages"][0]["diff"], 1)
            self.assertFalse(rep["pages"][0]["possible_dropped_notes"])
            self.assertEqual(rep["pages"][1]["diff"], -1)
            self.assertTrue(rep["pages"][1]["possible_dropped_notes"])
            self.assertEqual(rep["pages_with_possible_drops"], [2])

    def test_page_probe_notehead_audit_cli_handles_missing_vector_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "scan.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            fake_pdftotext = work / "fake_pdftotext.py"
            fake_pdftotext.write_text("import sys\nprint('<page></page>')\n", encoding="utf-8")
            # Run directly via python import to avoid batch wrapper complexity on Windows
            fake_proc = subprocess.CompletedProcess(["pdftotext"], 0, stdout="<page></page>", stderr="")
            with (
                patch("scorepipe.notehead_audit.shutil.which", return_value="pdftotext"),
                patch("scorepipe.notehead_audit.run_tool", return_value=fake_proc),
            ):
                rep = audit_pdf_noteheads(pdf)
            self.assertFalse(rep["vector_layer"])
            res = subprocess.run(
                [sys.executable, str(PAGE_PROBE), "notehead-audit", "--help"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0)
            self.assertIn("--musicxml", res.stdout)


if __name__ == "__main__":
    unittest.main()
