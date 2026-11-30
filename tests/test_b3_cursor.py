"""Batch 3-X2 regressions: MusicXML measure-cursor surgery and tie/slur conversion.

Three audit findings are pinned here:

* 17-d  deleting a middle voice block removed the *preceding* ``<backup>`` (which belongs to the
  block before it) instead of the one that closes the deleted block, so every later voice slid by
  the difference and a longer block produced ``negative-cursor``;
* 17-e  ``_tie_shaped_slurs_to_ties`` compared ``start.end`` with ``stop.onset`` without looking
  at the measure numbers, so a slur across an empty measure could become a tie while a real
  tie-shaped slur over the barline was never converted;
* 17-f  dropping a non-``<chord/>`` base note (with or without its chord members) left the cursor
  one chord too far, which shifted the following voice or produced ``negative-cursor``.

Every case asserts the resulting structure *and* that the read-only verifiers stay silent.
"""

from __future__ import annotations

import unittest
from xml.etree import ElementTree

from test_pass_sanity import build, measure, note

from scorepipe.core.invariants import VERIFIERS
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_duplicates import DropDuplicateNotes
from scorepipe.passes.xml_junk_voices import DropJunkVoices
from scorepipe.passes.xml_merge import MergeAlignedVoices
from scorepipe.passes.xml_overflow import DropOverflowDuplicates
from scorepipe.passes.xml_redundant_voices import DropRedundantVoices
from scorepipe.passes.xml_tie_slurs import ReconcileTieSlurs

SLUR = '<notations><slur type="{kind}" number="1"/></notations>'


def backup(ticks: int) -> str:
    return f"<backup><duration>{ticks}</duration></backup>"


def slurred(step: str = "C", *, duration: int = 16, kind: str = "start", voice: str = "1") -> str:
    return note(step, duration=duration, voice=voice, extra=SLUR.format(kind=kind))


def meter_measure(body: str, *, number: int = 1, beats: int = 1) -> str:
    """A one-beat bar at divisions 4, so a single quarter-note chord fills it exactly."""
    return (
        f'<measure number="{number}"><attributes><divisions>4</divisions>'
        f"<time><beats>{beats}</beats><beat-type>4</beat-type></time></attributes>{body}</measure>"
    )


def verifier_codes(doc) -> list[str]:
    """The read-only verifier findings, as sorted codes (empty means the structure is sound)."""
    return sorted({violation.code for verifier in VERIFIERS for violation in verifier(doc, Context())})


def events_of(doc, index: int = 0):
    return doc.events(doc.measures()[index])


def onsets_by_voice(doc, index: int = 0) -> dict[tuple[str, str, str], float]:
    return {
        (event.staff, event.voice, event.element.findtext("pitch/step") or "rest"): round(event.onset, 4)
        for event in events_of(doc, index)
    }


def serialized(doc) -> bytes:
    return ElementTree.tostring(doc.root)


class MiddleVoiceBlockTest(unittest.TestCase):
    """17-d: the ``<backup>`` that closes the deleted block is the one that must go."""

    def test_deleting_the_middle_voice_keeps_the_last_voice_at_the_measure_start(self):
        body = (
            note("C", duration=16)
            + backup(16)
            + note(duration=16, rest=True, voice="2")
            + backup(16)
            + note("G", duration=16, voice="3")
        )
        doc = build(measure(1, body) + measure(2, note("D", duration=16), time=False))
        result = DropRedundantVoices().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual({event.voice for event in events_of(doc)}, {"1", "3"})
        self.assertEqual(onsets_by_voice(doc), {("1", "1", "C"): 0.0, ("1", "3", "G"): 0.0})
        self.assertEqual(verifier_codes(doc), [])

    def test_a_shorter_middle_block_does_not_shift_the_last_voice(self):
        # The deleted block is two beats long but the block before it fills the bar, so deleting
        # the *preceding* backup leaves the closing backup rewinding from the wrong place.
        body = (
            note("C", duration=16)
            + backup(16)
            + note(duration=8, rest=True, voice="2")
            + backup(8)
            + note("G", duration=16, voice="3")
        )
        doc = build(measure(1, body) + measure(2, note("D", duration=16), time=False))
        result = DropRedundantVoices().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(onsets_by_voice(doc), {("1", "1", "C"): 0.0, ("1", "3", "G"): 0.0})
        self.assertEqual(verifier_codes(doc), [])

    def test_a_mixed_block_is_refused_and_the_measure_is_untouched(self):
        # One block holds the primary voice *and* the redundant all-rest voice: deleting the block
        # would take the primary voice's note with it.  The fixture is itself a broken measure (the
        # two streams share one cursor), so the check is "nothing moved", not "no findings".
        body = note("C", duration=16) + note(duration=16, rest=True, voice="2")
        doc = build(measure(1, body) + measure(2, note("D", duration=16), time=False))
        before = serialized(doc)
        findings = verifier_codes(doc)
        result = DropRedundantVoices().run(doc, Context())
        self.assertEqual(result.changed, 0)
        self.assertEqual(serialized(doc), before)
        self.assertEqual(len(list(doc.measures()[0].iter("note"))), 2)
        self.assertEqual(verifier_codes(doc), findings)

    def test_junk_voice_block_longer_than_the_preceding_one_does_not_go_negative(self):
        # 18 ticks of junk (a measure rest plus a stray note) after a 16-tick block: the closing
        # backup is 18, so deleting the preceding one leaves the cursor at -2.
        body = (
            note("C", duration=16)
            + backup(16)
            + '<note><rest measure="yes"/><duration>16</duration><voice>2</voice></note>'
            + note("G", duration=2, voice="2", octave=2)
            + backup(18)
            + note("B", duration=16, voice="3", octave=3)
        )
        doc = build(measure(1, body) + measure(2, note("D", duration=16), time=False))
        result = DropJunkVoices().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual({event.voice for event in events_of(doc)}, {"1", "3"})
        self.assertEqual(onsets_by_voice(doc)[("1", "3", "B")], 0.0)
        self.assertEqual(verifier_codes(doc), [])

    def test_merging_a_middle_voice_block_keeps_the_last_block_at_the_measure_start(self):
        # voice 2 is a short middle block: its closing backup is 8 while the block before it is 16.
        body = (
            note("C", duration=8)
            + note("D", duration=8)
            + backup(16)
            + note("E", duration=8, voice="2")
            + backup(8)
            + note("G", duration=16, voice="4", octave=3)
        )
        doc = build(measure(1, body) + measure(2, note("A", duration=16), time=False))
        result = MergeAlignedVoices().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(onsets_by_voice(doc)[("1", "4", "G")], 0.0)
        self.assertEqual(verifier_codes(doc), [])


class DeletedBaseNoteCursorTest(unittest.TestCase):
    """17-f: dropping a base note (and its chord members) must give the cursor back."""

    def test_dropping_a_duplicate_quarter_chord_keeps_the_second_voice_at_the_measure_start(self):
        chord = note("C", duration=4) + note("E", duration=4, chord=True) + note("G", duration=4, chord=True)
        body = chord + backup(4) + chord + backup(4) + note("A", duration=4, voice="2")
        doc = build(meter_measure(body))
        result = DropDuplicateNotes().run(doc, Context())
        self.assertEqual(result.changed, 3)
        self.assertEqual(
            onsets_by_voice(doc),
            {("1", "1", "C"): 0.0, ("1", "1", "E"): 0.0, ("1", "1", "G"): 0.0, ("1", "2", "A"): 0.0},
        )
        self.assertEqual(len(doc.measures()[0].findall(".//note/chord")), 2)
        self.assertEqual(len(list(doc.measures()[0].iter("note"))), 4)
        self.assertEqual(verifier_codes(doc), [])

    def test_dropping_a_duplicate_base_note_does_not_leave_a_negative_cursor(self):
        body = (
            note("C", duration=4)
            + backup(4)
            + note("C", duration=4)
            + backup(4)
            + note("A", duration=4, voice="2")
        )
        doc = build(meter_measure(body))
        result = DropDuplicateNotes().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(onsets_by_voice(doc), {("1", "1", "C"): 0.0, ("1", "2", "A"): 0.0})
        self.assertEqual(verifier_codes(doc), [])

    def test_a_base_note_whose_chord_member_is_unique_is_kept(self):
        # Removing the duplicate C4 would orphan the E4 chord member and lose a sounding pitch.
        body = (
            note("C", duration=4)
            + backup(4)
            + note("C", duration=4)
            + note("E", duration=4, chord=True)
            + backup(4)
            + note("A", duration=4, voice="2")
        )
        doc = build(meter_measure(body))
        before = serialized(doc)
        result = DropDuplicateNotes().run(doc, Context())
        self.assertEqual(result.changed, 0)
        self.assertEqual(serialized(doc), before)
        self.assertEqual(verifier_codes(doc), [])

    def test_dropping_an_overflow_chord_keeps_the_next_voice_at_the_measure_start(self):
        # The overflow chord sits past the barline; the 20-tick backup puts voice 2 back at 0 and
        # must shrink to 16 when the chord is gone.
        body = (
            note("C", duration=16)
            + note("G", duration=4)
            + note("B", duration=4, chord=True)
            + backup(20)
            + note(duration=16, rest=True, voice="2")
        )
        doc = build(measure(1, body) + measure(2, note("G", duration=16), time=False))
        result = DropOverflowDuplicates().run(doc, Context())
        self.assertEqual(result.changed, 2)
        self.assertEqual(len(doc.measures()[0].findall(".//note/chord")), 0)
        self.assertEqual(onsets_by_voice(doc), {("1", "1", "C"): 0.0, ("1", "2", "rest"): 0.0})
        self.assertEqual(verifier_codes(doc), [])


class TieShapedSlurScopeTest(unittest.TestCase):
    """17-e: a tie has to be contiguous *in the same part*, not merely equal as numbers."""

    def test_a_contiguous_slur_inside_one_measure_becomes_a_tie(self):
        doc = build(measure(1, slurred("C", duration=8) + slurred("C", duration=8, kind="stop")))
        result = ReconcileTieSlurs().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(len(list(doc.root.iter("slur"))), 0)
        self.assertEqual(len(list(doc.root.iter("tie"))), 2)
        self.assertEqual(verifier_codes(doc), [])

    def test_a_slur_from_the_barline_into_the_next_measure_becomes_a_tie(self):
        doc = build(
            measure(1, slurred("C", duration=16))
            + measure(2, slurred("C", duration=16, kind="stop"), time=False)
        )
        result = ReconcileTieSlurs().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(len(list(doc.root.iter("slur"))), 0)
        self.assertEqual(len(list(doc.root.iter("tie"))), 2)
        self.assertEqual(verifier_codes(doc), [])

    def test_a_slur_from_an_anacrusis_into_the_first_bar_becomes_a_tie(self):
        # The anacrusis is short, so "the note reaches the barline" is checked against the end of
        # the voice there instead of the metre.
        doc = build(
            measure(1, slurred("C", duration=8))
            + measure(2, slurred("C", duration=16, kind="stop"), time=False)
        )
        doc.measures()[0].set("implicit", "yes")
        result = ReconcileTieSlurs().run(doc, Context())
        self.assertEqual(result.changed, 1)
        self.assertEqual(len(list(doc.root.iter("slur"))), 0)
        self.assertEqual(len(list(doc.root.iter("tie"))), 2)
        self.assertEqual(verifier_codes(doc), [])

    def test_a_slur_over_an_empty_measure_is_not_a_tie(self):
        # m1 is an anacrusis ending on beat 3, m2 is empty for voice 1 and m3 resumes on beat 3
        # behind a forward: 2.0 == 2.0 must not turn this into a tie.
        doc = build(
            measure(1, slurred("C", duration=8))
            + measure(2, note(duration=16, rest=True, voice="2"), time=False)
            + measure(
                3,
                '<forward><duration>8</duration><voice>1</voice></forward>'
                + slurred("C", duration=8, kind="stop"),
                time=False,
            )
        )
        doc.measures()[0].set("implicit", "yes")
        result = ReconcileTieSlurs().run(doc, Context())
        self.assertEqual(result.changed, 0)
        self.assertEqual(len(list(doc.root.iter("slur"))), 2)
        self.assertEqual(len(list(doc.root.iter("tie"))), 0)
        self.assertEqual(verifier_codes(doc), [])

    def test_an_adjacent_slur_that_does_not_start_the_measure_is_not_a_tie(self):
        # start.end == stop.onset (2.0) but the stop note is on beat 3 of the next bar, so the
        # note is not continued over the barline.
        doc = build(
            measure(1, slurred("C", duration=8) + note(duration=8, rest=True))
            + measure(
                2,
                '<forward><duration>8</duration><voice>1</voice></forward>'
                + slurred("C", duration=8, kind="stop"),
                time=False,
            )
        )
        result = ReconcileTieSlurs().run(doc, Context())
        self.assertEqual(result.changed, 0)
        self.assertEqual(len(list(doc.root.iter("tie"))), 0)
        self.assertEqual(verifier_codes(doc), [])


if __name__ == "__main__":
    unittest.main()
