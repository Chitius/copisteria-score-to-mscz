from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.benchmark import evaluate_pair, evaluate_suite, format_comparison_markdown


class BenchmarkTest(unittest.TestCase):
    def test_evaluate_pair_and_comparison_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gold = root / "gold.musicxml"
            base = root / "base.musicxml"
            cand = root / "cand.musicxml"

            gold.write_text(
                """<score-partwise version="4.0">
                  <part-list><score-part id="P1"><part-name>P1</part-name></score-part></part-list>
                  <part id="P1"><measure number="1">
                    <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                    <direction><direction-type><octave-shift type="down" size="8"/></direction-type></direction>
                    <note><pitch><step>C</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice></note>
                    <note><pitch><step>D</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice></note>
                    <direction><direction-type><octave-shift type="stop" size="8"/></direction-type></direction>
                  </measure></part>
                </score-partwise>""",
                encoding="utf-8",
            )
            base.write_text(
                """<score-partwise version="4.0">
                  <part-list><score-part id="P1"><part-name>P1</part-name></score-part></part-list>
                  <part id="P1"><measure number="1">
                    <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                    <note><pitch><step>C</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice></note>
                    <note><pitch><step>E</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice></note>
                  </measure></part>
                </score-partwise>""",
                encoding="utf-8",
            )
            cand.write_text(gold.read_text(encoding="utf-8"), encoding="utf-8")

            b_suite = evaluate_suite([{"name": "sample", "golden": gold, "candidate": base}])
            c_suite = evaluate_suite([{"name": "sample", "golden": gold, "candidate": cand}])
            self.assertEqual(c_suite["macro_avg"]["pitch_onset_f1"], 1.0)
            self.assertLess(b_suite["macro_avg"]["pitch_onset_f1"], 1.0)
            self.assertEqual(c_suite["scores"][0]["marks"]["octave-shift"]["recall_est"], 1.0)
            md = format_comparison_markdown(b_suite, c_suite)
            self.assertIn("sample", md)
            self.assertIn("1.0000", md)

    def test_grand_staff_aligns_with_split_two_part_piano(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            split_gt = root / "split.musicxml"
            grand_cand = root / "grand.musicxml"
            split_gt.write_text(
                """<score-partwise version="4.0">
                  <part-list>
                    <score-part id="P1"><part-name>RH</part-name></score-part>
                    <score-part id="P2"><part-name>LH</part-name></score-part>
                  </part-list>
                  <part id="P1"><measure number="1">
                    <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                    <note><pitch><step>E</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice></note>
                  </measure></part>
                  <part id="P2"><measure number="1">
                    <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                    <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice></note>
                  </measure></part>
                </score-partwise>""",
                encoding="utf-8",
            )
            grand_cand.write_text(
                """<score-partwise version="4.0">
                  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
                  <part id="P1"><measure number="1">
                    <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves></attributes>
                    <note><pitch><step>E</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff></note>
                    <backup><duration>16</duration></backup>
                    <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>5</voice><staff>2</staff></note>
                  </measure></part>
                </score-partwise>""",
                encoding="utf-8",
            )
            metrics = evaluate_pair(split_gt, grand_cand)
            self.assertEqual(metrics["pitch_onset"]["f1"], 1.0)
            self.assertEqual(metrics["pitch_onset_duration"]["f1"], 1.0)


if __name__ == "__main__":
    unittest.main()
