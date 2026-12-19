"""``notehead_audit.propose_notehead_corrections``: a printed notehead becomes a reviewable ``add``.

The audit could already say "this printed notehead has no OMR detection, it sits at m12 staff 1".  The
step that cost a human a crop per notehead -- reading its pitch off the staff and deciding how to put
it back without guessing a duration -- is what this proposer does for the one case that can be
decided: an extra chord member at an onset the score already holds.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.notehead_audit import propose_notehead_corrections, score_onsets

HEADER = (
    '<?xml version="1.0"?><score-partwise version="4.0">'
    '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
)
ATTRS = (
    "<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time>"
    "<key><fifths>0</fifths></key>"
    '<clef number="1"><sign>G</sign><line>2</line></clef>'
    '<clef number="2"><sign>F</sign><line>4</line></clef>'
    "</attributes>"
)


def note(step: str, octave: int, *, staff: int = 1, chord: bool = False, kind: str = "quarter") -> str:
    return (
        f"<note>{'<chord/>' if chord else ''}<pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>4</duration><voice>1</voice><type>{kind}</type><staff>{staff}</staff></note>"
    )


def half(step: str, octave: int, *, staff: int = 1, chord: bool = False) -> str:
    return (
        f"<note>{'<chord/>' if chord else ''}<pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>8</duration><voice>1</voice><type>half</type><staff>{staff}</staff></note>"
    )


def MusicXML(body: str) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".musicxml", delete=False, encoding="utf-8")
    tmp.write(f'{HEADER}<part id="P1">{body}</part></score-partwise>')
    tmp.close()
    return Path(tmp.name)


def entry(**overrides) -> dict:
    base = {
        "page": 2,
        "bbox": [100.0, 200.0, 106.0, 238.0],
        "codepoints": ["U+0153"],
        "missing": 1,
        "measure": 1,
        "staff": 1,
        "beat_estimate": 2.0,
        "pitch": "G4",
    }
    base.update(overrides)
    return base


def report(*entries) -> dict:
    return {"pdf": "score.pdf", "detail": {"unmatched": list(entries)}}


class ScoreOnsetTest(unittest.TestCase):
    def test_chord_members_share_one_onset(self):
        path = MusicXML(
            f'<measure number="1">{ATTRS}'
            + note("C", 4)
            + note("E", 4, chord=True)
            + "<backup><duration>4</duration></backup>"
            + half("G", 3, staff=2)
            + "</measure>"
        )
        self.addCleanup(path.unlink, missing_ok=True)
        onsets = score_onsets(path)
        self.assertEqual(onsets[(1, 1)], {0.0: {"C4", "E4"}}, "a chord is one onset with both pitches")
        self.assertEqual(onsets[(1, 2)], {0.0: {"G3"}})

    def test_alterations_are_part_of_the_name(self):
        body = (
            f'<measure number="1">{ATTRS}'
            "<note><pitch><step>F</step><alter>1</alter><octave>5</octave></pitch>"
            "<duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>"
            "</measure>"
        )
        path = MusicXML(body)
        self.addCleanup(path.unlink, missing_ok=True)
        self.assertEqual(score_onsets(path)[(1, 1)][0.0], {"F#5"})


class ProposeCorrectionsTest(unittest.TestCase):
    def setUp(self):
        self.path = MusicXML(
            f'<measure number="1">{ATTRS}'
            + note("C", 4)
            + note("E", 4, chord=True)
            + half("C", 4)
            + "</measure>"
        )
        self.addCleanup(self.path.unlink, missing_ok=True)

    def test_an_extra_chord_member_becomes_a_chord_add(self):
        proposal = propose_notehead_corrections(
            report(entry(beat_estimate=0.0, pitch="G4")), self.path
        )
        self.assertEqual(len(proposal["corrections"]), 1)
        correction = proposal["corrections"][0]
        self.assertEqual(correction["kind"], "add")
        self.assertTrue(correction["chord"], "the member takes the chord's own duration")
        self.assertEqual(correction["pitch"], "G4")
        self.assertEqual(correction["measure"], 1)
        self.assertEqual(correction["beat"], 0.0)
        self.assertEqual(correction["staff"], 1)
        self.assertEqual(correction["status"], "proposed")
        self.assertEqual(correction["page"], 2)
        self.assertEqual(correction["bbox"], [100.0, 200.0, 106.0, 238.0])
        self.assertIn("no OMR detection", correction["evidence"])
        self.assertEqual(proposal["needs_crop"], [])

    def test_a_pitch_the_chord_already_has_needs_a_crop(self):
        proposal = propose_notehead_corrections(
            report(entry(beat_estimate=0.0, pitch="E4")), self.path
        )
        self.assertEqual(proposal["corrections"], [])
        self.assertIn("already holds that pitch", proposal["needs_crop"][0]["reason"])

    def test_an_ambiguous_onset_needs_a_crop(self):
        """Two onsets within the tolerance: the notehead cannot be pinned to one of them."""
        path = MusicXML(
            f'<measure number="1">{ATTRS}'
            + note("C", 4)
            + note("D", 4)
            + half("C", 4)
            + "</measure>"
        )
        self.addCleanup(path.unlink, missing_ok=True)
        proposal = propose_notehead_corrections(report(entry(beat_estimate=0.5, pitch="G4")), path)
        self.assertEqual(proposal["corrections"], [])
        self.assertIn("no unambiguous score onset", proposal["needs_crop"][0]["reason"])
        # The alternatives come with the row: the reviewer picks one without re-running the audit.
        candidates = proposal["needs_crop"][0]["candidates"]
        self.assertEqual([row["beat"] for row in candidates], [0.0, 1.0])
        self.assertEqual([row["pitches"] for row in candidates], [["C4"], ["D4"]])

    def test_an_unreadable_page_needs_a_crop(self):
        proposal = propose_notehead_corrections(report(entry(pitch=None)), self.path)
        self.assertEqual(proposal["corrections"], [])
        self.assertIn("could not be read", proposal["needs_crop"][0]["reason"])

    def test_a_missing_staff_needs_a_crop(self):
        proposal = propose_notehead_corrections(report(entry(staff=None)), self.path)
        self.assertIn("could not be read", proposal["needs_crop"][0]["reason"])

    def test_a_staff_ambiguous_notehead_needs_a_crop(self):
        proposal = propose_notehead_corrections(
            report(entry(beat_estimate=0.0, pitch="G4", staff_ambiguous=True)), self.path
        )
        self.assertEqual(proposal["corrections"], [])
        self.assertIn("staff attribution is ambiguous", proposal["needs_crop"][0]["reason"])

    def test_every_entry_is_accounted_for(self):
        proposal = propose_notehead_corrections(
            report(entry(beat_estimate=0.0, pitch="G4"), entry(beat_estimate=0.0, pitch="C4", page=3)),
            self.path,
        )
        self.assertEqual(len(proposal["corrections"]), 1)
        self.assertEqual(len(proposal["needs_crop"]), 1)
        self.assertEqual(proposal["schema"], "scorepipe-notehead-corrections/v1")


if __name__ == "__main__":
    unittest.main()
