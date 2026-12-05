"""``chord-normalize``: one written value for every member of a chord, without retiming it.

OMR writes a chord whose members disagree on ``<type>`` while carrying one ``<duration>``; MuseScore
then draws mixed flags and the bar's written length stops reconciling at import.  The patch only
rewrites ``<type>``/``<dot>``, and refuses any value that would change a member's duration.
"""

from __future__ import annotations

import unittest

from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.notation_patches import apply_patches, validate_patches, verify_patches

HEADER = (
    '<?xml version="1.0"?><score-partwise version="4.0">'
    '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
)


def note(
    step: str,
    octave: int,
    duration: int,
    *,
    voice: str = "1",
    staff: int = 1,
    chord: bool = False,
    note_type: str | None = None,
    dots: int = 0,
    tuplet: tuple[int, int] | None = None,
    rest: bool = False,
) -> str:
    """A MusicXML note with its children in the order the schema requires."""
    parts = ["<note>"]
    if chord:
        parts.append("<chord/>")
    parts.append("<rest/>" if rest else f"<pitch><step>{step}</step><octave>{octave}</octave></pitch>")
    parts.append(f"<duration>{duration}</duration>")
    parts.append(f"<voice>{voice}</voice>")
    if note_type:
        parts.append(f"<type>{note_type}</type>")
    parts.extend("<dot/>" for _ in range(dots))
    if tuplet:
        actual, normal = tuplet
        parts.append(
            "<time-modification>"
            f"<actual-notes>{actual}</actual-notes>"
            f"<normal-notes>{normal}</normal-notes>"
            "</time-modification>"
        )
    parts.append(f"<staff>{staff}</staff>")
    parts.append("</note>")
    return "".join(parts)


def score(body: str, *, divisions: int = 48) -> Document:
    xml = (
        f"{HEADER}"
        f'<part id="P1"><measure number="1"><attributes><divisions>{divisions}</divisions>'
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure></part></score-partwise>"
    )
    return Document(ElementTree.fromstring(xml))


def patch(*, beat: float = 0.0, note_type: str = "16th", dots: int = 0, **overrides) -> dict:
    value = {
        "op": "chord-normalize",
        "measure": 1,
        "beat": beat,
        "staff": 1,
        "note_type": note_type,
        "dots": dots,
        "status": "accepted",
        "accepted_by": "test",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "the printed chord is four 16ths, but one member was read as a 32nd",
    }
    value.update(overrides)
    return value


#: A triplet-sixteenth chord: the head is written as a 16th, two members as 32nds, all 8 ticks.
TRIO_CHORD = (
    note("C", 5, 8, note_type="16th", tuplet=(3, 2))
    + note("E", 5, 8, chord=True, note_type="32nd", tuplet=(3, 2))
    + note("G", 5, 8, chord=True, note_type="32nd", tuplet=(3, 2))
    + note("C", 4, 184, rest=True)
)


class ChordNormalizeTest(unittest.TestCase):
    def test_every_member_is_rewritten_to_the_same_written_value(self):
        doc = score(TRIO_CHORD)
        payload = {"patches": [patch(note_type="16th")]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])

        apply_patches(doc, payload)

        self.assertEqual(verify_patches(doc, payload), [])
        measure = doc.part_by_id(None).find("measure")
        members = measure.findall("note")[:3]
        self.assertEqual([member.findtext("type") for member in members], ["16th", "16th", "16th"])
        self.assertEqual([len(member.findall("dot")) for member in members], [0, 0, 0])
        self.assertEqual([member.findtext("duration") for member in members], ["8", "8", "8"])

    def test_a_value_that_would_retime_a_member_is_refused(self):
        doc = score(TRIO_CHORD)
        problems = validate_patches(
            {"patches": [patch(note_type="quarter")]}, doc, require_acceptance=True
        )
        self.assertTrue(any("never retimes" in problem for problem in problems), problems)

    def test_an_anchor_with_no_onset_names_the_nearest_one(self):
        doc = score(TRIO_CHORD)
        problems = validate_patches(
            {"patches": [patch(beat=2.0)]}, doc, require_acceptance=True
        )
        self.assertTrue(any("nearest onset" in problem for problem in problems), problems)

    def test_a_lone_note_is_not_a_chord(self):
        doc = score(note("C", 5, 12, note_type="16th") + note("C", 4, 180, rest=True))
        problems = validate_patches({"patches": [patch()]}, doc, require_acceptance=True)
        self.assertTrue(any("at least two" in problem for problem in problems), problems)

    def test_a_voice_argument_leaves_the_other_voice_alone(self):
        body = (
            TRIO_CHORD
            + "<backup><duration>8</duration></backup>"
            + note("C", 3, 8, voice="2", note_type="32nd", tuplet=(3, 2))
            + note("G", 3, 8, voice="2", chord=True, note_type="32nd", tuplet=(3, 2))
        )
        doc = score(body)
        payload = {"patches": [patch(voice="1")]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)

        members = doc.part_by_id(None).find("measure").findall("note")
        voice_1 = [
            m.findtext("type")
            for m in members
            if m.findtext("voice") == "1" and m.find("rest") is None
        ]
        voice_2 = [m.findtext("type") for m in members if m.findtext("voice") == "2"]
        self.assertEqual(voice_1, ["16th", "16th", "16th"])
        self.assertEqual(voice_2, ["32nd", "32nd"], "the other voice keeps what it had")

    def test_a_dotted_value_carries_its_dot(self):
        # A dotted eighth is 36 ticks at 48 divisions; two members were written undotted.
        body = (
            note("C", 5, 36, note_type="eighth", dots=1)
            + note("E", 5, 36, chord=True, note_type="eighth")
            + note("C", 4, 132, rest=True)
        )
        doc = score(body)
        payload = {"patches": [patch(note_type="eighth", dots=1)]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)

        self.assertEqual(verify_patches(doc, payload), [])
        members = doc.part_by_id(None).find("measure").findall("note")[:2]
        self.assertEqual([len(member.findall("dot")) for member in members], [1, 1])

    def test_an_unknown_note_value_is_rejected_before_anything_is_written(self):
        doc = score(TRIO_CHORD)
        problems = validate_patches(
            {"patches": [patch(note_type="quaver")]}, doc, require_acceptance=True
        )
        self.assertTrue(any("note_type must be" in problem for problem in problems), problems)

    def test_pitches_anchor_survives_a_voice_renumber(self):
        """Validation sees the page voice, application sees the pipeline's renumbered voice.

        That is exactly the m58 case: ``normalize_voice_numbers`` moves the chord from voice 5 to 6
        between the two stages, so a ``voice`` anchor cannot match both.  A pitch-set anchor can.
        """
        page = score(
            note("C", 5, 24, voice="5", note_type="eighth")
            + note("E", 5, 24, chord=True, voice="5", note_type="16th")
            + note("C", 4, 168, rest=True)
        )
        payload = {"patches": [patch(note_type="eighth", pitches=["C5", "E5"], voice="5")]}
        self.assertEqual(validate_patches(payload, page, require_acceptance=True), [])

        # The structural passes renumbered the voice; drop the stale ``voice`` the way a reviewer
        # would after reading the pipeline's mismatch message.
        del payload["patches"][0]["voice"]
        pipelined = score(
            note("C", 5, 24, voice="6", note_type="eighth")
            + note("E", 5, 24, chord=True, voice="6", note_type="16th")
            + note("C", 4, 168, rest=True)
        )
        self.assertEqual(validate_patches(payload, pipelined, require_acceptance=True), [])
        apply_patches(pipelined, payload)
        self.assertEqual(verify_patches(pipelined, payload), [])
        members = pipelined.part_by_id(None).find("measure").findall("note")[:2]
        self.assertEqual([member.findtext("type") for member in members], ["eighth", "eighth"])

    def test_a_pitch_that_is_not_in_the_chord_is_refused(self):
        doc = score(TRIO_CHORD)
        problems = validate_patches(
            {"patches": [patch(pitches=["C5", "G5", "B5"])]}, doc, require_acceptance=True
        )
        self.assertTrue(any("no note with pitch(es) B5" in problem for problem in problems), problems)

    def test_a_single_pitch_is_not_a_chord_anchor(self):
        doc = score(TRIO_CHORD)
        problems = validate_patches(
            {"patches": [patch(pitches=["C5"])]}, doc, require_acceptance=True
        )
        self.assertTrue(any("at least two written pitch names" in problem for problem in problems), problems)

    def test_verify_reports_a_pitch_that_disappeared_after_the_pipeline(self):
        page = score(
            note("C", 5, 24, note_type="eighth")
            + note("E", 5, 24, chord=True, note_type="16th")
            + note("C", 4, 168, rest=True)
        )
        payload = {"patches": [patch(note_type="eighth", pitches=["C5", "E5"])]}
        self.assertEqual(validate_patches(payload, page, require_acceptance=True), [])
        apply_patches(page, payload)

        shrunk = score(
            note("C", 5, 24, note_type="eighth")
            + note("C", 4, 168, rest=True)
        )
        self.assertTrue(verify_patches(shrunk, payload))


if __name__ == "__main__":
    unittest.main()
