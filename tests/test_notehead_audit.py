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


def word(text: str, *, y0: float = 100.0, height: float = 37.5, x0: float = 10.0, width: float = 7.0) -> str:
    """One ``pdftotext -bbox`` word, with the font box the legacy-font gate reads."""
    return (
        f'<word xMin="{x0}" yMin="{y0}" xMax="{x0 + width}" yMax="{y0 + height}">{text}</word>'
    )


def page(*words: str) -> str:
    return "<page>" + "".join(words) + "</page>"


class NoteheadAuditTest(unittest.TestCase):
    def test_parse_smufl_mscore2_and_empty_scan(self):
        smufl_html = page(word("\ue0a2"), word("\ue0a3\ue0a4\ue0a4")) + page(word("\ue0a4"))
        res_smufl = parse_bbox_noteheads(smufl_html)
        self.assertTrue(res_smufl["vector_layer"])
        self.assertEqual(res_smufl["encoding"], "smufl")
        self.assertEqual(res_smufl["total_pdf_noteheads"], 5)
        self.assertEqual(res_smufl["pages"][0]["whole"], 1)
        self.assertEqual(res_smufl["pages"][0]["half"], 1)
        self.assertEqual(res_smufl["pages"][0]["black"], 2)

        mscore2_html = page(word("\ue12b\ue12c\ue12d\ue12d"))
        res_m2 = parse_bbox_noteheads(mscore2_html)
        self.assertTrue(res_m2["vector_layer"])
        self.assertEqual(res_m2["encoding"], "mscore2")
        self.assertEqual(res_m2["total_pdf_noteheads"], 4)

        scan_html = page(word("Title"))
        res_scan = parse_bbox_noteheads(scan_html)
        self.assertFalse(res_scan["vector_layer"])
        self.assertIsNone(res_scan["encoding"])
        self.assertEqual(res_scan["total_pdf_noteheads"], 0)

    def test_legacy_macroman_noteheads_need_a_music_font_box(self):
        """Chaconne/Opus draw noteheads as ``œ``/``˙``/``w`` at ordinary Latin code points.

        The 37.5 pt boxes are the font metric of a 24 pt music font; a title (28 pt) and a lyric
        (12 pt) obviously are not, and a 19 pt box is too short to be audited (undercount, never
        a false count).
        """
        html = page(
            word("œ"),
            word("œœ"),
            word("˙"),
            word("w"),
            word("ww"),
            word("Whole Word", height=28.0),
            word("cœur", height=12.0),
            word("œ", height=19.0),
        )
        res = parse_bbox_noteheads(html)
        self.assertTrue(res["vector_layer"])
        self.assertEqual(res["encoding"], "legacy")
        self.assertEqual(res["pages"][0]["black"], 3)
        self.assertEqual(res["pages"][0]["half"], 1)
        self.assertEqual(res["pages"][0]["whole"], 3)
        self.assertEqual(res["total_pdf_noteheads"], 7)

    def test_legacy_whole_note_w_only_counts_a_word_of_whole_notes(self):
        mixed = parse_bbox_noteheads(page(word("œw")))
        self.assertEqual(mixed["pages"][0]["black"], 1)
        self.assertEqual(mixed["pages"][0]["whole"], 0, "a 'w' in a mixed word is a letter")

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
            fake_bbox = page(word("\ue0a3")) + page(word("\ue0a4\ue0a4"))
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

    def test_pairing_names_the_printed_noteheads_without_a_detection(self):
        from scorepipe.notehead_audit import match_printed_noteheads

        scale = 300.0 / 72.0
        words = [
            # a three-note chord sharing one text-layer word, and a lone notehead
            {"page": 1, "x0": 100.0, "x1": 106.5, "y0": 190.0, "y1": 271.7,
             "codepoints": ["\ue0a4", "\ue0a4", "\ue0a4"]},
            {"page": 1, "x0": 200.0, "x1": 206.5, "y0": 190.0, "y1": 271.7, "codepoints": ["\ue0a3"]},
        ]
        detections = [
            {"cls": "note_quarter", "xyxy": [100 * scale, 221 * scale, 112 * scale, 240 * scale]},
            {"cls": "note_eighth", "xyxy": [99 * scale, 226 * scale, 111 * scale, 250 * scale]},
            {"cls": "note_half", "xyxy": [200 * scale, 221 * scale, 212 * scale, 240 * scale]},
            {"cls": "barLine_single", "xyxy": [300 * scale, 200 * scale, 302 * scale, 312 * scale]},
        ]
        unmatched, spare, y_offset = match_printed_noteheads(words, detections, scale)
        self.assertEqual(spare, 0)
        self.assertAlmostEqual(y_offset, -0.35, places=2)
        self.assertEqual(len(unmatched), 1)
        self.assertEqual(unmatched[0]["missing"], 1)
        self.assertEqual(unmatched[0]["x0"], 100.0)

    def test_detail_places_an_undetected_notehead_in_its_measure(self):
        with tempfile.TemporaryDirectory() as tmp:
            from PIL import Image, ImageDraw

            work = Path(tmp)
            pdf = work / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            musicxml_dir = work / "copisteria"
            musicxml_dir.mkdir()
            dets_dir = work / "pages"
            dets_dir.mkdir()
            # one system, two bars (100..300 and 300..500 px at 150 dpi)
            image = Image.new("RGB", (800, 400), "white")
            draw = ImageDraw.Draw(image)
            for line in range(5):
                draw.line([(100, 200 + line * 8), (500, 200 + line * 8)], fill="black")
            for x in (100, 300, 500):
                draw.line([(x, 200), (x, 232)], fill="black", width=2)
            image.save(dets_dir / "s_p01.png", dpi=(150, 150))
            scale = 150.0 / 72.0
            (dets_dir / "s_p01.dets_v7_1760.json").write_text(
                json.dumps([
                    {"cls": "barLine_single", "xyxy": [x * scale - 1, 200, x * scale + 1, 232]}
                    for x in (100, 300, 500)
                ] + [{"cls": "note_quarter", "xyxy": [196 * scale, 204 * scale, 208 * scale, 226 * scale]}]),
                encoding="utf-8",
            )
            (musicxml_dir / "s_p01.musicxml").write_text(
                '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>P</part-name>'
                "</score-part></part-list><part id=\"P1\">"
                '<measure number="1"><attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
                "<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><type>whole</type></note></measure>"
                '<measure number="2"><note><pitch><step>D</step><octave>4</octave></pitch><duration>4</duration><type>whole</type></note></measure>'
                "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = musicxml_dir / "merged.musicxml"
            merged.write_text((musicxml_dir / "s_p01.musicxml").read_text(encoding="utf-8"), encoding="utf-8")
            bbox = (
                "<page>"
                '<word xMin="198" yMin="184" xMax="204.5" yMax="265.7">\ue0a4</word>'
                '<word xMin="398" yMin="184" xMax="404.5" yMax="265.7">\ue0a4</word>'
                "</page>"
            )
            fake_proc = subprocess.CompletedProcess(["pdftotext"], 0, stdout=bbox, stderr="")
            with (
                patch("scorepipe.notehead_audit.shutil.which", return_value="pdftotext"),
                patch("scorepipe.notehead_audit.run_tool", return_value=fake_proc),
            ):
                rep = audit_pdf_noteheads(
                    pdf, musicxml_path=merged, pages_dir=musicxml_dir, dets_dir=dets_dir
                )

            self.assertEqual(rep["total_diff"], 0)
            detail = rep["detail"]
            self.assertEqual(detail["pages"][0]["noteheads_without_detection"], 1)
            self.assertEqual(detail["pages"][0]["still_missing"], 0)  # printed 2, score 2: the rest replaced
            self.assertEqual(len(detail["unmatched"]), 1)
            placed = detail["unmatched"][0]
            self.assertEqual((placed["page"], placed["measure"]), (1, 2))
            self.assertEqual(placed["staff"], 1)
            self.assertEqual(placed["codepoints"], ["U+E0A4"])

    def test_page_probe_notehead_audit_cli_handles_missing_vector_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "scan.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            fake_pdftotext = work / "fake_pdftotext.py"
            fake_pdftotext.write_text("import sys\nprint('<page></page>')\n", encoding="utf-8")
            # Run via a direct Python import to avoid shell-wrapper complexity on Windows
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
