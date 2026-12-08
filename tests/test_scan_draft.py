from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.scan_draft import draft_scan_symbols


class ScanDraftTest(unittest.TestCase):
    def test_scan_draft_reconciles_missing_present_duplicate_and_doubtful(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages_dir = root / "pages"
            pages_dir.mkdir()
            page_img = pages_dir / "score_p01.png"
            dets_path = pages_dir / "score_p01.dets_v7_1000.json"

            im = Image.new("L", (1000, 400), 255)
            d = ImageDraw.Draw(im)
            for y in (120, 135, 150, 165, 180):
                d.line((80, y, 920, y), fill=0, width=2)
            d.line((80, 120, 80, 180), fill=0, width=3)
            d.line((500, 120, 500, 180), fill=0, width=3)
            d.line((920, 120, 920, 180), fill=0, width=3)
            im.save(page_img, dpi=(300.0, 300.0))

            dets = [
                {"cls": "measure", "conf": 0.99, "xyxy": [80.0, 120.0, 500.0, 180.0]},
                {"cls": "measure", "conf": 0.99, "xyxy": [500.0, 120.0, 920.0, 180.0]},
                {"cls": "barLine", "conf": 0.99, "xyxy": [79.0, 120.0, 81.0, 180.0]},
                {"cls": "barLine", "conf": 0.99, "xyxy": [499.0, 120.0, 501.0, 180.0]},
                {"cls": "barLine", "conf": 0.99, "xyxy": [919.0, 120.0, 921.0, 180.0]},
                {"cls": "dynam_f", "conf": 0.92, "xyxy": [120.0, 190.0, 145.0, 210.0]},
                {"cls": "dynam_p", "conf": 0.88, "xyxy": [540.0, 190.0, 565.0, 210.0]},
                {"cls": "dynam", "conf": 0.90, "xyxy": [650.0, 190.0, 675.0, 210.0]},
                {"cls": "dynam_ff", "conf": 0.12, "xyxy": [700.0, 190.0, 725.0, 210.0]},
            ]
            dets_path.write_text(json.dumps(dets), encoding="utf-8")

            score_xml = root / "score.musicxml"
            xml_text = """<score-partwise version="4.0">
                  <part-list><score-part id="P1"><part-name>P1</part-name></score-part></part-list>
                  <part id="P1">
                    <measure number="1">
                      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                      <direction placement="below"><direction-type><dynamics><f/></dynamics></direction-type><staff>1</staff></direction>
                      <note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice></note>
                    </measure>
                    <measure number="2">
                      <note><pitch><step>D</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice></note>
                    </measure>
                  </part>
                </score-partwise>"""
            score_xml.write_text(xml_text, encoding="utf-8")
            mxml_dir = root / "copisteria"
            mxml_dir.mkdir()
            (mxml_dir / "score_p01.musicxml").write_text(xml_text, encoding="utf-8")

            patches_out = root / "patches.draft.json"
            symbols_out = root / "draft-symbols"
            res = draft_scan_symbols(
                pages_dir=pages_dir,
                dets_dir=pages_dir,
                musicxml=score_xml,
                musicxml_dir=mxml_dir,
                patches_out=patches_out,
                symbols_outdir=symbols_out,
            )
            by_cls = {e["cls"]: e for e in res["entries"]}
            self.assertEqual(by_cls["dynam_f"]["verdict"], "present")
            self.assertEqual(by_cls["dynam_p"]["verdict"], "missing")
            self.assertEqual(by_cls["dynam"]["verdict"], "doubtful")
            self.assertEqual(by_cls["dynam_ff"]["verdict"], "doubtful")
            patches = json.loads(patches_out.read_text(encoding="utf-8"))
            self.assertEqual(len(patches["patches"]), 1)
            self.assertEqual(patches["patches"][0]["op"], "dynamic")
            self.assertEqual(patches["patches"][0]["mark"], "p")
            self.assertEqual(patches["patches"][0]["status"], "proposed")
            self.assertTrue((symbols_out / "page-01.json").is_file())


if __name__ == "__main__":
    unittest.main()
