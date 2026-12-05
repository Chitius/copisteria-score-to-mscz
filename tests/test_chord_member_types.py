"""``normalize_chord_member_types``: one written value per chord, decided by the shared duration.

This is the mechanical twin of the ``chord-member-mismatch`` verifier.  The OMR cases that needed a
hand-written ``chord-normalize`` patch (an eighth head beside a printed quarter, a half chord with
one member left as an eighth) are not musical decisions: every member already shares its
``<duration>``, so the written value is literal.  The pass must never retime a note and must leave
genuinely different durations (or different tuplet ratios) to a human.
"""

from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import chord_member_mismatches
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_chords import NormalizeChordMemberTypes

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


def members(doc: Document) -> list:
    return [note for note in doc.root.iter("note") if note.find("rest") is None]


def run(doc: Document):
    return NormalizeChordMemberTypes().run(doc, Context())


class ChordMemberTypesTest(unittest.TestCase):
    def test_an_eighth_member_of_an_eighth_chord_becomes_an_eighth(self):
        # The m57 shape: A3 eighth + B2 typed quarter, both duration 24 at 48 divisions.
        doc = score(
            note("A", 3, 24, note_type="eighth")
            + note("B", 2, 24, chord=True, note_type="quarter")
            + note("C", 3, 168, rest=True)
        )
        self.assertEqual([v.code for v in chord_member_mismatches(doc, Context())], ["chord-member-mismatch"])
        result = run(doc)
        self.assertGreater(result.changed, 0)
        self.assertEqual([m.findtext("type") for m in members(doc)], ["eighth", "eighth"])
        self.assertEqual([m.findtext("duration") for m in members(doc)], ["24", "24"])
        self.assertEqual(chord_member_mismatches(doc, Context()), [])

    def test_a_half_chord_member_written_as_an_eighth_becomes_a_half(self):
        # The m58 shape: F#3 half + C#3 typed eighth, both duration 96.
        doc = score(
            note("F", 3, 96, note_type="half")
            + note("C", 3, 96, chord=True, note_type="eighth")
            + note("D", 3, 96, rest=True)
        )
        run(doc)
        self.assertEqual([m.findtext("type") for m in members(doc)], ["half", "half"])
        self.assertEqual(chord_member_mismatches(doc, Context()), [])

    def test_a_triplet_chord_uses_the_tuplet_ratio_when_it_picks_the_value(self):
        # duration 8 at 48 divisions under 3:2 is a written 16th (12 ticks * 2/3).
        doc = score(
            note("C", 5, 8, note_type="16th", tuplet=(3, 2))
            + note("E", 5, 8, chord=True, note_type="32nd", tuplet=(3, 2))
            + note("C", 4, 184, rest=True)
        )
        run(doc)
        self.assertEqual([m.findtext("type") for m in members(doc)], ["16th", "16th"])

    def test_different_durations_are_left_to_a_human(self):
        doc = score(
            note("C", 5, 24, note_type="eighth")
            + note("E", 5, 48, chord=True, note_type="quarter")
            + note("C", 4, 168, rest=True)
        )
        before = [ElementTree.tostring(m) for m in members(doc)]
        self.assertEqual(run(doc).changed, 0)
        self.assertEqual([ElementTree.tostring(m) for m in members(doc)], before)
        self.assertEqual(len(chord_member_mismatches(doc, Context())), 1)

    def test_different_tuplet_ratios_are_left_to_a_human(self):
        doc = score(
            note("C", 5, 16, note_type="eighth", tuplet=(5, 4))
            + note("E", 5, 16, chord=True, note_type="eighth")
            + note("C", 4, 176, rest=True)
        )
        self.assertEqual(run(doc).changed, 0)

    def test_a_consistent_chord_is_not_touched_and_the_pass_is_idempotent(self):
        doc = score(
            note("C", 5, 24, note_type="eighth")
            + note("E", 5, 24, chord=True, note_type="eighth")
            + note("C", 4, 168, rest=True)
        )
        before = doc.state_hash()
        self.assertEqual(run(doc).changed, 0)
        self.assertEqual(doc.state_hash(), before)

        doc = score(
            note("A", 3, 24, note_type="eighth")
            + note("B", 2, 24, chord=True, note_type="quarter")
            + note("C", 3, 168, rest=True)
        )
        run(doc)
        settled = doc.state_hash()
        self.assertEqual(run(doc).changed, 0)
        self.assertEqual(doc.state_hash(), settled)

    def test_pitches_and_onsets_are_untouched(self):
        doc = score(
            note("A", 3, 24, note_type="eighth")
            + note("B", 2, 24, chord=True, note_type="quarter")
            + note("C", 3, 168, rest=True)
        )
        before = [(m.findtext("pitch/step"), m.findtext("pitch/octave")) for m in members(doc)]
        run(doc)
        after = [(m.findtext("pitch/step"), m.findtext("pitch/octave")) for m in members(doc)]
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
