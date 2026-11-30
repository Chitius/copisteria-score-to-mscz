from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.core.mscz import MsczArchive
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_display, run_pipeline
from scorepipe.mscz_export import export_and_display, find_musescore
from scorepipe.passes import DISPLAY_PASSES, STRUCTURAL_PASSES

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"


class ExportAndDisplayTest(unittest.TestCase):
    def test_musicxml_becomes_mscz_and_display_passes_are_idempotent(self):
        try:
            musescore = find_musescore()
        except RuntimeError:
            self.skipTest("MuseScore is not available")

        from scorepipe.core.document import Document

        doc = Document.load(FIXTURE)
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.mscz"

            report = export_and_display(doc, target, Context(), musescore=musescore)
            self.assertTrue(target.is_file())
            self.assertTrue(report.phases[0].stable)
            self.assertEqual(report.verifier, [])

            archive = MsczArchive.open(target)
            again = run_display(archive.document, Context(), DISPLAY_PASSES)
            self.assertEqual(again.changes, 0)

    def test_forced_truncation_is_clean_after_musescore_roundtrip(self):
        try:
            musescore = find_musescore()
        except RuntimeError:
            self.skipTest("MuseScore is not available")

        from xml.etree import ElementTree

        from scorepipe.core.document import Document

        doc = Document(
            ElementTree.fromstring(
                """<score-partwise version="4.0">
                <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
                <part id="P1"><measure number="1">
                  <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                  <note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type></note>
                  <note><pitch><step>D</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type></note>
                </measure></part>
                </score-partwise>"""
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "forced.mscz"
            report = export_and_display(
                doc, target, Context(options={"truncate_overfull": True}), musescore=musescore
            )
            self.assertTrue(target.is_file())
            self.assertEqual(report.verifier, [])

    def test_ottava_and_mixed_tuplet_import_cleanly_in_musescore(self):
        try:
            musescore = find_musescore()
        except RuntimeError:
            self.skipTest("MuseScore is not available")

        from xml.etree import ElementTree

        from scorepipe.core.document import Document
        from scorepipe.notation_patches import apply_patches, validate_patches

        doc = Document(
            ElementTree.fromstring(
                """<score-partwise version="4.0">
                <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
                <part id="P1">
                  <measure number="1">
                    <attributes><divisions>12</divisions><staves>2</staves>
                      <time><beats>4</beats><beat-type>4</beat-type></time>
                      <clef number="1"><sign>G</sign><line>2</line></clef>
                      <clef number="2"><sign>F</sign><line>4</line></clef>
                    </attributes>
                    <note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><staff>1</staff></note>
                    <note><pitch><step>C</step><alter>1</alter><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><staff>1</staff></note>
                    <note><chord/><pitch><step>E</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><dot/><staff>1</staff></note>
                    <forward><duration>2</duration><voice>1</voice><staff>1</staff></forward>
                    <note><pitch><step>D</step><octave>5</octave></pitch><duration>2</duration><voice>1</voice><type>16th</type><staff>1</staff></note>
                    <note><rest/><duration>36</duration><voice>1</voice><type>half</type><dot/><staff>1</staff></note>
                    <backup><duration>48</duration></backup>
                    <note><pitch><step>F</step><octave>2</octave></pitch><duration>48</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
                  </measure>
                </part>
                </score-partwise>"""
            )
        )
        patches = {
            "patches": [
                {
                    "op": "tuplet",
                    "measure": 1,
                    "staff": 1,
                    "voice": "1",
                    "start": {"measure": 1, "beat": 0.0, "pitch": "D5"},
                    "end": {"measure": 1, "beat": 0.8333333333333334, "pitch": "D5"},
                    "actual_notes": 3,
                    "normal_notes": 2,
                    "note_count": 3,
                    "span_beats": 1,
                    "notes": [
                        {"pitch": "D5", "note_type": "eighth", "dots": 0},
                        {"pitch": "C#5", "note_type": "eighth", "dots": 1},
                        {"pitch": "D5", "note_type": "16th", "dots": 0},
                    ],
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 50, 50],
                    "evidence": "mixed triplet",
                },
                {
                    "op": "ottava",
                    "subtype": "8va",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 1, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 50, 50],
                    "evidence": "8va above staff 1",
                },
                {
                    "op": "ottava",
                    "subtype": "8vb",
                    "staff": 2,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 1, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 50, 50, 90],
                    "evidence": "8vb below staff 2",
                },
            ]
        }
        self.assertEqual(validate_patches(patches, doc, require_acceptance=True), [])
        apply_patches(doc, patches)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ottava_tuplet.mscz"
            report = export_and_display(doc, target, Context(), musescore=musescore)
            self.assertEqual(report.verifier, [])
            archive = MsczArchive.open(target)
            subtypes = [el.text for el in archive.document.root.iter("Ottava/subtype")]
            if not subtypes:
                subtypes = [ott.findtext("subtype") for ott in archive.document.root.iter("Ottava")]
            self.assertEqual(sorted(subtypes), ["8va", "8vb"])


if __name__ == "__main__":
    unittest.main()
