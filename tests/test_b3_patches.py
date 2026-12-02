"""Batch 3-P regressions: where ``notation_patches`` writes and what it retracts.

Every case here failed before the batch 3-P fixes:

* a same-beat hairpin inserted its stop *inside* a chord (``orphan-chord``);
* ``_direction_insertion_index`` could land after the measure's right ``<barline>``, or inside a
  chord run / a cross-staff sonority;
* a tuplet rewrite changed how far a voice advances without correcting the following
  ``<backup>``, so the next voice started at a negative cursor;
* ``replace``/``remove`` on an ottava or glissando retracted *every* mark of that kind on the
  staff instead of only the ones overlapping the patch range.

The fixtures reuse the helpers of ``tests/test_pass_sanity.py`` so a patch product is measured
with exactly the verifiers the pipeline runs.
"""

from __future__ import annotations

import unittest

from scorepipe.core.document import Document
from scorepipe.core.invariants import VERIFIERS
from scorepipe.core.pass_base import Context
from scorepipe.notation_patches import (
    apply_patches,
    list_glissandos,
    list_octave_shifts,
    validate_patches,
    verify_patches,
)
from test_pass_sanity import build, note

RIGHT_BARLINE = '<barline location="right"><bar-style>light-heavy</bar-style></barline>'


def bar(number, body, *, divisions=4, barline=True, attributes=True):
    """A 4/4 measure with an explicit ``<divisions>`` (``measure()`` hardcodes 4)."""
    tail = RIGHT_BARLINE if barline else ""
    head = (
        f"<attributes><divisions>{divisions}</divisions>"
        f"<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        if attributes
        else ""
    )
    return f'<measure number="{number}">{head}{body}{tail}</measure>'


def verifier_codes(doc: Document) -> list[str]:
    """Every read-only verdict the pipeline would report for this document."""
    codes: list[str] = []
    for verifier in VERIFIERS:
        codes.extend(violation.code for violation in verifier(doc, Context()))
    return sorted(codes)


def evidence(**overrides) -> dict:
    value = {
        "status": "proposed",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "scan page 1, x=120 y=330",
    }
    value.update(overrides)
    return value


def promote(patch: dict) -> dict:
    """The ``proposed`` -> ``accepted`` step ``scripts/notation_patches.py accept`` performs."""
    return dict(patch, status="accepted")


def wedge(*, staff=1, start=(1, 0), end=(1, 0), subtype="crescendo", mode="add", **overrides):
    return {
        "op": "wedge",
        "subtype": subtype,
        "staff": staff,
        "mode": mode,
        "start": {"measure": start[0], "beat": start[1]},
        "end": {"measure": end[0], "beat": end[1]},
        **evidence(**overrides),
    }


def pedal(*, staff=1, start=(1, 0), end=(1, 0), mode="add", **overrides):
    return {
        "op": "pedal",
        "staff": staff,
        "mode": mode,
        "start": {"measure": start[0], "beat": start[1]},
        "end": {"measure": end[0], "beat": end[1]},
        **evidence(**overrides),
    }


def ottava(*, staff=1, subtype="8va", start=(1, 0), end=(1, 1), mode="add", **overrides):
    return {
        "op": "ottava",
        "subtype": subtype,
        "staff": staff,
        "mode": mode,
        "start": {"measure": start[0], "beat": start[1]},
        "end": {"measure": end[0], "beat": end[1]},
        **evidence(**overrides),
    }


def glissando(*, staff=1, start=(1, 0), end=(1, 1), mode="add", **overrides):
    return {
        "op": "glissando",
        "staff": staff,
        "mode": mode,
        "line_type": "wavy",
        "start": {"measure": start[0], "beat": start[1]},
        "end": {"measure": end[0], "beat": end[1]},
        **evidence(**overrides),
    }


def tuplet(*, staff=1, voice="2", start_beat=0.0, end_beat=3.2, **overrides):
    return {
        "op": "tuplet",
        "measure": 1,
        "staff": staff,
        "voice": voice,
        "start": {"measure": 1, "beat": start_beat, "pitch": "C3"},
        "end": {"measure": 1, "beat": end_beat, "pitch": "G3"},
        "actual_notes": 5,
        "normal_notes": 4,
        "note_count": 5,
        "span_beats": 2,
        **evidence(**overrides),
    }


def tags_of(measure_element) -> list[str]:
    return [child.tag for child in list(measure_element)]


class WedgeChordInsertionTest(unittest.TestCase):
    def test_same_beat_wedge_brackets_the_whole_chord(self):
        """A same-beat hairpin must not put its stop between a base note and a <chord/> member."""
        doc = build(
            bar(
                1,
                note("C", 5, 8, note_type="half")
                + note("E", 5, 8, chord=True, note_type="half")
                + note("G", 5, 8, note_type="half"),
            )
        )
        proposed = wedge(start=(1, 0), end=(1, 0))
        self.assertTrue(
            validate_patches({"patches": [proposed]}, doc, require_acceptance=True),
            "a proposed patch must not be applied without acceptance",
        )
        payload = {"patches": [promote(proposed)]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 2)
        self.assertEqual(verify_patches(doc, payload), [])
        self.assertEqual(verifier_codes(doc), [])
        self.assertEqual(
            tags_of(doc.measures()[0]),
            ["attributes", "direction", "note", "note", "direction", "note", "barline"],
        )


class DirectionPlacementTest(unittest.TestCase):
    def test_directions_stay_inside_the_measure(self):
        """Anchors past the last note may not push directions behind the right <barline>."""
        doc = build(
            bar(
                1,
                note("C", 5, 8, note_type="half") + note("G", 5, 8, note_type="half"),
            )
        )
        payload = {
            "patches": [
                promote(wedge(start=(1, 3), end=(1, 3))),
                # A zero-length octave bracket is a defect (``degenerate-octave-shift``), so the
                # span runs from the second half note to a beat past the last one.
                promote(ottava(start=(1, 2), end=(1, 3))),
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)
        elements = list(doc.measures()[0])
        self.assertEqual(elements[-1].tag, "barline")
        self.assertEqual(
            [element.tag for element in elements],
            [
                "attributes",
                "note",
                "direction",
                "note",
                "direction",
                "direction",
                "direction",
                "barline",
            ],
        )
        self.assertEqual(verifier_codes(doc), [])

    def test_direction_does_not_split_a_cross_staff_sonority(self):
        """Staff 2's direction joins the head of the vertical group instead of riding inside it."""
        doc = build(
            bar(
                1,
                note("C", 5, 16, note_type="whole")
                + "<backup><duration>16</duration></backup>"
                + note("C", 3, 16, staff=2, note_type="whole"),
            )
        )
        payload = {"patches": [promote(pedal(staff=2, start=(1, 0), end=(1, 4)))]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)
        self.assertEqual(
            tags_of(doc.measures()[0]),
            ["attributes", "direction", "note", "backup", "note", "direction", "barline"],
        )
        self.assertEqual(verifier_codes(doc), [])

    def test_direction_for_a_chord_member_on_another_staff_keeps_it_attached(self):
        """A MuseScore cross-staff chord writes staff 2 as a <chord/> member of a staff-1 base."""
        doc = build(
            bar(
                1,
                note("C", 5, 16, note_type="whole")
                + note("E", 5, 16, chord=True, note_type="whole")
                + note("C", 3, 16, chord=True, staff=2, note_type="whole"),
            )
        )
        before = verifier_codes(doc)
        self.assertEqual(before, ["chord-context"])  # the cross-staff export itself, unchanged
        payload = {
            "patches": [promote(wedge(staff=2, start=(1, 0), end=(1, 0)))],
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)
        self.assertEqual(
            tags_of(doc.measures()[0]),
            ["attributes", "direction", "note", "note", "note", "direction", "barline"],
        )
        after = verifier_codes(doc)
        self.assertNotIn("orphan-chord", after)
        self.assertEqual(after, before, "the patch must not add a violation")


class TupletCursorTest(unittest.TestCase):
    @staticmethod
    def _three_voices(backup_ticks: int) -> Document:
        """4/4 at divisions 20: voice 2 is a 5:4 bracket that the OMR wrote as plain eighths."""
        body = (
            note("C", 4, 80, voice="1", note_type="whole")
            + "<backup><duration>80</duration></backup>"
            + "".join(note(step, 3, 16, voice="2", note_type="eighth") for step in "CDEFG")
            + note("C", 3, 20, voice="2")
            + note("D", 3, 20, voice="2")
            + f"<backup><duration>{backup_ticks}</duration></backup>"
            + note("C", 2, 80, voice="3", note_type="whole")
        )
        return build(bar(1, body, divisions=20))

    def test_tuplet_rewrite_keeps_the_next_voice_on_its_grid(self):
        doc = self._three_voices(120)
        payload = {"patches": [promote(tuplet())]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 1)
        self.assertEqual(verify_patches(doc, payload), [])
        self.assertEqual(verifier_codes(doc), [])
        measure_element = doc.measures()[0]
        backups = [int(child.findtext("duration")) for child in measure_element.findall("backup")]
        self.assertEqual(backups, [80, 80], "the second voice is two beats shorter")
        starts = {(event.staff, event.voice): event.onset for event in doc.events(measure_element)}
        self.assertEqual(starts[("1", "3")], 0.0, "voice 3 keeps its downbeat")

    def test_tuplet_rewrite_refuses_when_the_backup_cannot_absorb_the_shift(self):
        doc = self._three_voices(20)  # the OMR backup is already too short for this voice
        payload = {"patches": [promote(tuplet())]}
        problems = validate_patches(payload, doc, require_acceptance=True)
        self.assertTrue(
            any("cannot keep the voice after the tuplet in place" in problem for problem in problems),
            problems,
        )
        before = doc.state_hash()
        self.assertEqual(apply_patches(doc, payload), 0)
        self.assertEqual(doc.state_hash(), before, "a refused tuplet must not touch the document")


class ScopedRemovalTest(unittest.TestCase):
    @staticmethod
    def _quarters() -> Document:
        return build(
            bar(1, "".join(note(step, 5, 4) for step in "CDEF"))
            + bar(2, note("G", 5, 16, note_type="whole"), attributes=False)
        )

    def test_two_non_overlapping_ottava_replaces_both_survive(self):
        doc = self._quarters()
        first = {"patches": [promote(ottava(start=(1, 0), end=(1, 1)))]}
        second = {
            "patches": [promote(ottava(subtype="8vb", start=(1, 2), end=(2, 0), mode="replace"))]
        }
        self.assertEqual(validate_patches(first, doc), [])
        self.assertEqual(validate_patches(second, doc), [])
        apply_patches(doc, first)
        apply_patches(doc, second)
        self.assertEqual(
            [(shift["measure"], shift["type"], shift["size"]) for shift in list_octave_shifts(doc)],
            [(1, "down", "8"), (1, "stop", None), (1, "up", "8"), (2, "stop", None)],
        )
        self.assertEqual(verify_patches(doc, first), [])
        self.assertEqual(verify_patches(doc, second), [])
        self.assertEqual(verifier_codes(doc), [])

    def test_glissando_remove_only_retracts_lines_inside_the_range(self):
        doc = self._quarters()
        both = {
            "patches": [
                promote(glissando(start=(1, 0), end=(1, 1))),
                promote(glissando(start=(1, 2), end=(1, 3))),
            ]
        }
        self.assertEqual(validate_patches(both, doc, require_acceptance=True), [])
        apply_patches(doc, both)
        self.assertEqual(len(list_glissandos(doc)), 4)
        removal = {"patches": [promote(glissando(start=(1, 0), end=(1, 1), mode="remove"))]}
        self.assertEqual(validate_patches(removal, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, removal), 2)
        self.assertEqual(
            [(item["measure"], item["beat"], item["type"]) for item in list_glissandos(doc)],
            [(1, 2.0, "start"), (1, 3.0, "stop")],
        )
        self.assertEqual(verify_patches(doc, removal), [])
        self.assertEqual(verify_patches(doc, {"patches": [both["patches"][1]]}), [])
        self.assertEqual(verifier_codes(doc), [])

    def test_retracted_ottava_spans_are_written_to_the_trace(self):
        doc = self._quarters()
        apply_patches(doc, {"patches": [promote(ottava(start=(1, 0), end=(1, 1)))]})
        trace: list[dict] = []
        replacement = {
            "patches": [promote(ottava(subtype="8vb", start=(1, 0), end=(1, 1), mode="replace"))]
        }
        apply_patches(doc, replacement, trace=trace)
        self.assertEqual(
            trace,
            [
                {
                    "op": "ottava",
                    "action": "remove-span",
                    "staff": "1",
                    "number": "1",
                    "start": {"measure": 1, "beat": 0.0},
                    "end": {"measure": 1, "beat": 1.0},
                }
            ],
        )
        self.assertEqual(
            [shift["type"] for shift in list_octave_shifts(doc)], ["up", "stop"]
        )


if __name__ == "__main__":
    unittest.main()
