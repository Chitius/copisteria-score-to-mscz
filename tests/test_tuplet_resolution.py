"""A tuplet ratio has to divide the score's ``<divisions>``.

The compiler writes each rewritten note as ``divisions * nominal * normal / actual`` ticks, so a
5:4 group only exists on a grid that is a multiple of 5 and an 11:8 group only on a multiple of
11.  A page written on a 1/48 grid cannot hold either, which is what makes the merged-resolution
override meaningful rather than cosmetic.
"""

from __future__ import annotations

import unittest

from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.notation_patches import apply_patches, validate_patches, verify_patches
from test_pass_sanity import note

STEPS = ("C5", "D5", "E5", "F5", "G5")


def document(divisions: int, tick: int) -> Document:
    body = "".join(note(step[0], 5, tick) for step in STEPS)
    return Document(
        ElementTree.fromstring(
            '<?xml version="1.0"?><score-partwise version="4.0">'
            '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            f'<part id="P1"><measure number="1"><attributes><divisions>{divisions}</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            f"{body}"
            '<barline location="right"><bar-style>light-heavy</bar-style></barline>'
            "</measure></part></score-partwise>"
        )
    )


def quintuplet(doc: Document, divisions: int) -> dict:
    part = doc.part_by_id(None)
    onsets = [
        event.onset
        for event in doc.events(doc.part_measures(part)[0], divisions)
        if not event.rest
    ]
    return {
        "op": "tuplet",
        "measure": 1,
        "staff": 1,
        "voice": "1",
        "start": {"measure": 1, "beat": 0.0, "pitch": "C5"},
        "end": {"measure": 1, "beat": round(onsets[-1], 4), "pitch": "G5"},
        "actual_notes": 5,
        "normal_notes": 4,
        "note_count": 5,
        "span_beats": 0.5,
        "notes": [{"pitch": step, "note_type": "32nd"} for step in STEPS],
        "status": "accepted",
        "accepted_by": "test",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "one printed 5 bracket over these five notes",
    }


class TupletResolutionTest(unittest.TestCase):
    def test_a_quintuplet_is_rejected_on_a_grid_that_cannot_hold_it(self):
        doc = document(divisions=48, tick=6)  # 32nd = 6 ticks; 6 * 4/5 = 4.8
        problems = validate_patches({"patches": [quintuplet(doc, 48)]}, doc, require_acceptance=True)
        self.assertTrue(
            any("not an integer tick" in problem for problem in problems), problems
        )

    def test_the_same_quintuplet_is_writable_once_the_grid_is_raised(self):
        doc = document(divisions=240, tick=30)  # 32nd = 30 ticks; 30 * 4/5 = 24
        payload = {"patches": [quintuplet(doc, 240)]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])

        apply_patches(doc, payload)

        self.assertEqual(verify_patches(doc, payload), [])
        part = doc.part_by_id(None)
        ticks = [int(note.findtext("duration")) for note in part.find("measure").findall("note")]
        self.assertEqual(ticks, [24, 24, 24, 24, 24])
        self.assertEqual(sum(ticks), 120, "five 32nd-quintuplets fill half a beat at 240")

    def test_the_bracket_and_the_time_modification_follow_the_ratio(self):
        doc = document(divisions=240, tick=30)
        apply_patches(doc, {"patches": [quintuplet(doc, 240)]})
        part = doc.part_by_id(None)
        notes = part.find("measure").findall("note")
        bracket = [
            tuplet.get("type")
            for note in notes
            for tuplet in note.findall("notations/tuplet")
        ]
        self.assertEqual(bracket, ["start", "stop"])
        modification = notes[0].find("time-modification")
        self.assertEqual(modification.findtext("actual-notes"), "5")
        self.assertEqual(modification.findtext("normal-notes"), "4")


if __name__ == "__main__":
    unittest.main()
