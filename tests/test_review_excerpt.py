from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.review_excerpt import (
    check_source_hashes,
    extract_review_excerpt,
    inherited_attributes_at,
    page_measure_ranges,
    sha256_file,
)

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"

PIANO_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <key><fifths>-2</fifths><mode>major</mode></key>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <staves>2</staves>
        <clef number="1"><sign>G</sign><line>2</line></clef>
        <clef number="2"><sign>F</sign><line>4</line></clef>
      </attributes>
      <note><pitch><step>B</step><alter>-1</alter><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <backup><duration>16</duration></backup>
      <note><pitch><step>B</step><alter>-1</alter><octave>2</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
    </measure>
    <measure number="2">
      <attributes>
        <divisions>8</divisions>
        <key><fifths>1</fifths><mode>major</mode></key>
        <clef number="2"><sign>G</sign><line>2</line></clef>
      </attributes>
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>32</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <backup><duration>32</duration></backup>
      <note><pitch><step>G</step><octave>3</octave></pitch><duration>32</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
    </measure>
    <measure number="3">
      <direction placement="above"><direction-type><words>Vivace</words></direction-type></direction>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>half</type><staff>1</staff></note>
      <note><rest/><duration>16</duration><voice>1</voice><type>half</type><staff>1</staff></note>
    </measure>
  </part>
</score-partwise>
"""


class ReviewExcerptTest(unittest.TestCase):
    def test_inherited_attributes_tracks_divisions_key_time_and_clefs(self):
        doc = Document(ElementTree.fromstring(PIANO_XML))
        part = doc.part_by_id("P1")
        inh_m2 = inherited_attributes_at(doc, part, 2)
        self.assertEqual(inh_m2["divisions"], 4)
        self.assertEqual(inh_m2["key"], {"fifths": "-2", "mode": "major"})
        self.assertEqual(inh_m2["time"], {"beats": "4", "beat_type": "4", "symbol": None})
        self.assertEqual(inh_m2["staves"], 2)
        self.assertEqual(
            inh_m2["clefs"],
            [
                {"number": "1", "sign": "G", "line": "2", "clef_octave_change": None},
                {"number": "2", "sign": "F", "line": "4", "clef_octave_change": None},
            ],
        )

        inh_m3 = inherited_attributes_at(doc, part, 3)
        self.assertEqual(inh_m3["divisions"], 8)
        self.assertEqual(inh_m3["key"], {"fifths": "1", "mode": "major"})
        self.assertEqual(inh_m3["clefs"][1]["sign"], "G")

    def test_extract_review_excerpt_produces_valid_review_xml_with_dual_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            xml_path = work / "score.musicxml"
            pdf_path = work / "score.pdf"
            xml_path.write_text(PIANO_XML, encoding="utf-8")
            pdf_path.write_bytes(b"%PDF-1.4\n%fake-pdf\n")

            excerpt = extract_review_excerpt(
                xml_path,
                start_measure=2,
                end_measure=3,
                page=2,
                source_pdf=pdf_path,
            )
            self.assertEqual(excerpt["musicxml_sha256"], sha256_file(xml_path))
            self.assertEqual(excerpt["source_pdf_sha256"], sha256_file(pdf_path))
            root = ElementTree.fromstring(excerpt["xml"])
            self.assertEqual(root.tag, "review")
            self.assertEqual(root.get("page"), "2")
            self.assertEqual(root.get("musicxml-sha256"), sha256_file(xml_path))
            self.assertEqual(root.get("source-pdf-sha256"), sha256_file(pdf_path))
            self.assertEqual(root.findtext("inherited-attributes/divisions"), "4")
            self.assertEqual(root.findtext("inherited-attributes/key/fifths"), "-2")
            measures = root.findall("measure-range/measure")
            self.assertEqual([m.get("number") for m in measures], ["2", "3"])

    def test_page_measure_ranges_and_cli_excerpt(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages_dir = work / "copisteria"
            pages_dir.mkdir()
            (pages_dir / "score_p01.musicxml").write_text(
                PIANO_XML.replace('<measure number="3">', "<!--").replace("</part>", "--></part>"),
                encoding="utf-8",
            )
            # Build clean 2-page fixtures: page 1 has 1 measure, page 2 has 2 measures
            (pages_dir / "score_p01.musicxml").write_text(
                '<?xml version="1.0"?><score-partwise version="4.0"><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"/></part></score-partwise>',
                encoding="utf-8",
            )
            (pages_dir / "score_p02.musicxml").write_text(
                '<?xml version="1.0"?><score-partwise version="4.0"><part-list><score-part id="P1"><part-name>P</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"/><measure number="2"/></part></score-partwise>',
                encoding="utf-8",
            )
            ranges = page_measure_ranges(pages_dir)
            self.assertEqual(
                [(r["page"], r["start_measure"], r["end_measure"]) for r in ranges],
                [(1, 1, 1), (2, 2, 3)],
            )

            score_xml = work / "score.musicxml"
            score_xml.write_text(PIANO_XML, encoding="utf-8")
            out_xml = work / "p2-review.xml"
            res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "excerpt",
                    "--musicxml",
                    str(score_xml),
                    "--pages-dir",
                    str(pages_dir),
                    "--page",
                    "2",
                    "-o",
                    str(out_xml),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(out_xml.is_file())
            parsed = ElementTree.parse(out_xml).getroot()
            self.assertEqual([m.get("number") for m in parsed.findall("measure-range/measure")], ["2", "3"])

            summary_res = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "excerpt",
                    "--musicxml",
                    str(score_xml),
                    "--measures",
                    "3",
                    "--summary",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(summary_res.returncode, 0, summary_res.stderr)
            self.assertIn("inherited before m3: divisions=8 key=fifths=1", summary_res.stdout)
            self.assertIn("dirs=words:Vivace", summary_res.stdout)

    def test_check_source_hashes_detects_mismatches(self):
        payload = {"source_pdf_sha256": "aaa", "musicxml_sha256": "bbb"}
        self.assertEqual(check_source_hashes(payload, pdf_sha256="aaa", musicxml_sha256="bbb"), [])
        errs = check_source_hashes(payload, pdf_sha256="ccc", musicxml_sha256="ddd")
        self.assertEqual(len(errs), 2)
        self.assertTrue(any("source_pdf_sha256" in e for e in errs))
        self.assertTrue(any("musicxml_sha256" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
