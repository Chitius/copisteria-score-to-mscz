from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.cli import main as cli_main
from scorepipe.core.document import Document
from scorepipe.core.invariants import (
    ADVISORY_VERIFIERS,
    VERIFIERS,
    extreme_chord_spans,
    extreme_ledger_lines,
    ottava_with_transposing_clef,
)
from scorepipe.core.pass_base import Context


def _doc(measures_xml: str) -> Document:
    return Document(
        ElementTree.fromstring(
            f"""<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">{measures_xml}</part>
</score-partwise>"""
        )
    )


class StructuralAdvisoriesTest(unittest.TestCase):
    def test_advisories_are_non_blocking_and_not_in_verifiers(self):
        self.assertIn(extreme_chord_spans, ADVISORY_VERIFIERS)
        self.assertIn(extreme_ledger_lines, ADVISORY_VERIFIERS)
        self.assertIn(ottava_with_transposing_clef, ADVISORY_VERIFIERS)
        self.assertNotIn(extreme_chord_spans, VERIFIERS)
        self.assertNotIn(extreme_ledger_lines, VERIFIERS)
        self.assertNotIn(ottava_with_transposing_clef, VERIFIERS)

    def test_bb6_plus_f1_in_treble_triggers_both_advisories_while_normal_chords_are_clean(self):
        doc = _doc(
            """
            <measure number="1">
              <attributes>
                <divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time>
                <staves>2</staves>
                <clef number="1"><sign>G</sign><line>2</line></clef>
                <clef number="2"><sign>F</sign><line>4</line></clef>
              </attributes>
              <note><pitch><step>B</step><alter>-1</alter><octave>6</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
              <note><chord/><pitch><step>F</step><octave>1</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
              <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
              <note><chord/><pitch><step>C</step><octave>6</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
              <note><rest/><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <backup><duration>16</duration></backup>
              <note><pitch><step>G</step><alter>-1</alter><octave>1</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
            </measure>
            """
        )
        spans = extreme_chord_spans(doc, Context())
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].code, "extreme-chord-span")
        self.assertIn("65 semitones", spans[0].detail)

        ledgers = extreme_ledger_lines(doc, Context())
        # Bb6 is 5 ledgers above G2 (<= 6), Gb1 is 3 ledgers below F4 (<= 6), F1 is 10 ledgers below G2 (> 6).
        self.assertEqual(len(ledgers), 1)
        self.assertEqual(ledgers[0].code, "extreme-ledger-lines")
        self.assertIn("F1", ledgers[0].detail)
        self.assertIn("10 ledger lines below", ledgers[0].detail)

    def test_mid_measure_clef_change_and_percussion_clef(self):
        doc = _doc(
            """
            <measure number="1">
              <attributes>
                <divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time>
                <staves>2</staves>
                <clef number="1"><sign>G</sign><line>2</line></clef>
                <clef number="2"><sign>percussion</sign><line>2</line></clef>
              </attributes>
              <note><pitch><step>G</step><octave>2</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <attributes><clef number="1"><sign>F</sign><line>4</line></clef></attributes>
              <note><pitch><step>G</step><octave>2</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <backup><duration>16</duration></backup>
              <note><pitch><step>C</step><octave>1</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
            </measure>
            """
        )
        # First G2 is 6 ledgers below G2 (not > 6); second G2 is on F4 staff (0 ledgers); percussion staff skipped.
        self.assertEqual(extreme_ledger_lines(doc, Context()), [])

    def test_ottava_under_matching_transposing_clef_is_advisory(self):
        treble = _doc(
            """
            <measure number="1">
              <attributes>
                <divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time>
                <clef><sign>G</sign><line>2</line><clef-octave-change>1</clef-octave-change></clef>
              </attributes>
              <direction><direction-type><octave-shift type="down" size="8"/></direction-type><staff>1</staff></direction>
              <note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
            </measure>
            """
        )
        treble_hits = ottava_with_transposing_clef(treble, Context())
        self.assertEqual(len(treble_hits), 1)
        self.assertEqual(treble_hits[0].code, "ottava-with-transposing-clef")
        self.assertIn("8va", treble_hits[0].detail)
        self.assertIn("G clef", treble_hits[0].detail)

        bass = _doc(
            """
            <measure number="1">
              <attributes>
                <divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time>
                <clef><sign>F</sign><line>4</line><clef-octave-change>-1</clef-octave-change></clef>
              </attributes>
              <direction><direction-type><octave-shift type="up" size="8"/></direction-type><staff>1</staff></direction>
              <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
            </measure>
            """
        )
        bass_hits = ottava_with_transposing_clef(bass, Context())
        self.assertEqual(len(bass_hits), 1)
        self.assertIn("8vb", bass_hits[0].detail)

        plain = _doc(
            """
            <measure number="1">
              <attributes>
                <divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time>
                <clef><sign>G</sign><line>2</line></clef>
              </attributes>
              <direction><direction-type><octave-shift type="down" size="8"/></direction-type><staff>1</staff></direction>
              <note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
            </measure>
            """
        )
        self.assertEqual(ottava_with_transposing_clef(plain, Context()), [])

    def test_cli_reports_structural_anomalies_in_analysis_with_zero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages = work / "pages"
            pages.mkdir()
            (pages / "p01.musicxml").write_text(
                """<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
      </attributes>
      <note><pitch><step>B</step><alter>-1</alter><octave>6</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <note><chord/><pitch><step>F</step><octave>1</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
    </measure>
  </part>
</score-partwise>""",
                encoding="utf-8",
            )
            out_xml = work / "out.musicxml"
            out_rep = work / "report.json"
            exit_code = cli_main([str(pages), "-o", str(out_xml), "--report", str(out_rep)])
            self.assertEqual(exit_code, 0)
            rep = json.loads(out_rep.read_text(encoding="utf-8"))
            self.assertEqual(rep["verifier"], [])
            anom = [a for a in rep["analysis"] if a.get("pass") == "structural-anomalies"]
            self.assertEqual(len(anom), 1)
            self.assertTrue(any("extreme-chord-span" in n for n in anom[0]["notes"]))
            self.assertTrue(any("extreme-ledger-lines" in n for n in anom[0]["notes"]))

    def test_ottava_shift_pitch_and_ottava_aware_ledger_lines(self):
        from scorepipe.notation_patches import apply_patches, validate_patches, verify_patches

        doc = _doc(
            """
            <measure number="1">
              <attributes>
                <divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time>
                <staves>2</staves>
                <clef number="1"><sign>G</sign><line>2</line></clef>
                <clef number="2"><sign>F</sign><line>4</line></clef>
              </attributes>
              <note><pitch><step>B</step><alter>-1</alter><octave>6</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <note><pitch><step>A</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <backup><duration>16</duration></backup>
              <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
            </measure>
            <measure number="2">
              <note><pitch><step>B</step><alter>-1</alter><octave>6</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <note><pitch><step>C</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
              <backup><duration>16</duration></backup>
              <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
            </measure>
            """
        )
        payload = {
            "patches": [
                {
                    "op": "ottava",
                    "subtype": "8va",
                    "staff": 1,
                    "shift_pitch": True,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 2, "beat": 2},
                    "status": "accepted",
                    "accepted_by": "reviewer",
                    "page": 1,
                    "bbox": [10, 20, 30, 40],
                    "evidence": "8va from m1@0 to m2@2",
                }
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)
        self.assertEqual(verify_patches(doc, payload), [])

        octaves = [
            (m_idx, n.findtext("staff"), n.findtext("pitch/step"), n.findtext("pitch/octave"))
            for m_idx, meas in enumerate(doc.measures(), 1)
            for n in meas.findall("note")
        ]
        self.assertEqual(
            octaves,
            [
                (1, "1", "B", "7"),
                (1, "1", "A", "6"),
                (1, "2", "C", "3"),
                (2, "1", "B", "7"),
                (2, "1", "C", "5"),  # outside [start, end) -> unshifted
                (2, "2", "C", "3"),
            ],
        )
        # Bb7 under 8va draws visually as Bb6 (5 ledger lines above G2 <= 6): zero advisories.
        self.assertEqual(extreme_ledger_lines(doc, Context()), [])

        bad_payload = {
            "patches": [
                {
                    "op": "ottava",
                    "subtype": "8va",
                    "mode": "remove",
                    "staff": 1,
                    "shift_pitch": True,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 1, "beat": 2},
                    "page": 1,
                    "bbox": [10, 20, 30, 40],
                    "evidence": "bad remove+shift_pitch",
                }
            ]
        }
        self.assertTrue(any("shift_pitch" in p for p in validate_patches(bad_payload, doc)))


if __name__ == "__main__":
    unittest.main()
