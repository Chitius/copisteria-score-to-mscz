from __future__ import annotations

import unittest
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import (
    ADVISORY_VERIFIERS,
    VERIFIERS,
    chord_member_mismatches,
    chord_semantics,
    degenerate_octave_shifts,
    direction_conflicts,
    duplicate_dynamics,
    measure_lengths,
    part_measure_alignment,
    tie_tied_mismatch,
    tuplet_structure,
)
from scorepipe.core.pass_base import Context

BAD = """
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
<note><chord/><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice></note>
</measure></part></score-partwise>
"""

NEGATIVE = """
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>4</divisions></attributes>
<backup><duration>8</duration></backup>
</measure></part></score-partwise>
"""


class ChordSemanticsTest(unittest.TestCase):
    def test_orphan_chord_is_reported(self):
        doc = Document(ElementTree.fromstring(BAD))
        codes = [violation.code for violation in chord_semantics(doc, Context())]
        self.assertIn("orphan-chord", codes)

    def test_negative_cursor_is_reported(self):
        doc = Document(ElementTree.fromstring(NEGATIVE))
        codes = [violation.code for violation in chord_semantics(doc, Context())]
        self.assertIn("negative-cursor", codes)

    def test_empty_measure_is_reported(self):
        doc = Document(
            ElementTree.fromstring(
                '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
                '<time><beats>4</beats><beat-type>4</beat-type></time></attributes></measure></part></score-partwise>'
            )
        )
        self.assertTrue(measure_lengths(doc, Context()))

    def test_implicit_measure_may_be_short_but_not_overfull(self):
        root = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1" implicit="yes"><attributes><divisions>4</divisions>'
            '<time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
            '<note><pitch><step>C</step><octave>4</octave></pitch><duration>32</duration><voice>1</voice></note>'
            "</measure></part></score-partwise>"
        )
        self.assertTrue(measure_lengths(Document(root), Context()))

    def test_multi_part_musicxml_is_loaded_and_verified_across_all_parts(self):
        root = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list>'
            '<score-part id="P1"><part-name>Voice</part-name></score-part>'
            '<score-part id="P2"><part-name>Piano</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            '<time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
            '<note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice></note>'
            "</measure></part>"
            '<part id="P2"><measure number="1"><attributes><divisions>4</divisions>'
            '<staves>2</staves><time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
            '<note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>'
            "</measure></part>"
            "</score-partwise>"
        )
        doc = Document(root)
        self.assertEqual([pid for pid, _ in doc.iter_parts()], ["P1", "P2"])
        self.assertEqual(doc.part_staff_offsets(), {"P1": 0, "P2": 1})
        violations = measure_lengths(doc, Context())
        self.assertEqual(len(violations), 1)
        self.assertTrue(violations[0].detail.startswith("P2 "))

    def test_part_measure_alignment_reports_mismatch(self):
        root = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list>'
            '<score-part id="P1"><part-name>a</part-name></score-part>'
            '<score-part id="P2"><part-name>b</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"/><measure number="2"/></part>'
            '<part id="P2"><measure number="1"/></part>'
            "</score-partwise>"
        )
        violations = part_measure_alignment(Document(root), Context())
        self.assertEqual([v.code for v in violations], ["part-measure-mismatch"])

    def test_tuplet_structure_flags_m61_style_defects_and_passes_valid_mixed_tuplet(self):
        # Broken: chord dot mismatch, incomplete 2-note 3:2 bracket, forward adjacent, orphan tm
        broken = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>12</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
            '<notations><tuplet type="start"/></notations></note>'
            '<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
            '<notations><tuplet type="stop"/></notations></note>'
            '<note><chord/><pitch><step>E</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><dot/>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification></note>'
            '<forward><duration>2</duration><voice>1</voice><staff>1</staff></forward>'
            '<note><pitch><step>D</step><octave>5</octave></pitch><duration>2</duration><voice>1</voice><type>16th</type>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification></note>'
            '<note><rest/><duration>36</duration><voice>1</voice><type>half</type><dot/></note>'
            "</measure></part></score-partwise>"
        )
        mismatches = chord_member_mismatches(Document(broken), Context())
        self.assertEqual([v.code for v in mismatches], ["chord-member-mismatch"])
        self.assertIn("chord members disagree", mismatches[0].detail)

        details = [v.detail for v in tuplet_structure(Document(broken), Context())]
        self.assertFalse(any("chord members disagree" in d for d in details))
        self.assertTrue(any("forward adjacent to tuplet" in d for d in details))
        self.assertTrue(any("tuplet bracket sums to" in d for d in details))
        self.assertTrue(any("orphan time-modification" in d for d in details))

        # Valid mixed-duration triplet: eighth (4) + dotted eighth chord (6) + 16th (2) = 12 ticks
        clean = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>12</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
            '<notations><tuplet type="start"/></notations></note>'
            '<note><pitch><step>C</step><octave>5</octave></pitch><duration>6</duration><voice>1</voice><type>eighth</type><dot/>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification></note>'
            '<note><chord/><pitch><step>E</step><octave>5</octave></pitch><duration>6</duration><voice>1</voice><type>eighth</type><dot/>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification></note>'
            '<note><pitch><step>D</step><octave>5</octave></pitch><duration>2</duration><voice>1</voice><type>16th</type>'
            '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
            '<notations><tuplet type="stop"/></notations></note>'
            '<note><rest/><duration>36</duration><voice>1</voice><type>half</type><dot/></note>'
            "</measure></part></score-partwise>"
        )
        self.assertEqual(chord_member_mismatches(Document(clean), Context()), [])
        self.assertEqual(tuplet_structure(Document(clean), Context()), [])

    def test_plain_chord_type_disagreement_reports_chord_member_mismatch_only(self):
        doc = Document(
            ElementTree.fromstring(
                '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1"><measure number="18"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>A</step><octave>3</octave></pitch><duration>2</duration><voice>5</voice><type>eighth</type></note>'
                '<note><chord/><pitch><step>E</step><octave>3</octave></pitch><duration>2</duration><voice>5</voice><type>whole</type></note>'
                '<note><rest/><duration>14</duration><voice>5</voice><type>half</type></note>'
                "</measure></part></score-partwise>"
            )
        )
        mismatches = chord_member_mismatches(doc, Context())
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0].code, "chord-member-mismatch")
        self.assertEqual(mismatches[0].measure, 1)
        self.assertEqual(tuplet_structure(doc, Context()), [])

    def test_direction_conflicts_reads_a_stop_written_at_the_bar_head(self):
        """A relocated stop keeps its offset; its start is still the same span."""
        root = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<direction><direction-type><octave-shift type="stop" size="8" number="1"/>'
            "</direction-type><offset>8</offset><staff>1</staff></direction>"
            "<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration>"
            "<voice>1</voice><staff>1</staff></note>"
            '<direction><direction-type><octave-shift type="up" size="8" number="1"/>'
            "</direction-type><staff>1</staff></direction>"
            "</measure></part></score-partwise>"
        )
        self.assertEqual(direction_conflicts(Document(root), Context()), [])

    def test_direction_conflicts_flags_octave_and_pedal_collision_or_unpaired(self):
        root = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<direction placement="below"><direction-type><octave-shift type="up" size="8" number="1"/></direction-type><staff>2</staff></direction>'
            '<direction placement="below"><direction-type><pedal type="start" number="1"/></direction-type><staff>2</staff></direction>'
            '<note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>5</voice><staff>2</staff></note>'
            '<direction placement="below"><direction-type><pedal type="stop" number="1"/></direction-type><staff>2</staff></direction>'
            "</measure></part></score-partwise>"
        )
        details = [v.detail for v in direction_conflicts(Document(root), Context())]
        self.assertTrue(any("octave-shift and pedal start at the same onset" in d for d in details))
        self.assertTrue(any("unclosed octave-shift start" in d for d in details))

    def test_degenerate_octave_shifts_flags_collapsed_span(self):
        header = (
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name>'
            '</score-part></part-list><part id="P1"><measure number="1">'
            "<attributes><divisions>4</divisions>"
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        )
        start = (
            '<direction><direction-type><octave-shift type="up" size="8" number="1"/>'
            "</direction-type><staff>2</staff></direction>"
        )
        stop = (
            '<direction><direction-type><octave-shift type="stop" size="8" number="1"/>'
            "</direction-type><staff>2</staff></direction>"
        )
        note = (
            "<note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration>"
            "<voice>1</voice><staff>2</staff></note>"
        )
        footer = "</measure></part></score-partwise>"

        collapsed = ElementTree.fromstring(header + start + stop + note + footer)
        violations = degenerate_octave_shifts(Document(collapsed), Context())
        self.assertEqual([v.code for v in violations], ["degenerate-octave-shift"])
        self.assertEqual(violations[0].measure, 1)
        self.assertIn("start and stop at beat 0", violations[0].detail)

        spanning = ElementTree.fromstring(header + start + note + stop + footer)
        self.assertEqual(degenerate_octave_shifts(Document(spanning), Context()), [])

    def test_direction_conflicts_flags_overlapping_same_subtype_with_different_numbers(self):
        header = (
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name>'
            '</score-part></part-list><part id="P1"><measure number="1">'
            "<attributes><divisions>4</divisions>"
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        )
        note = (
            "<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration>"
            "<voice>1</voice><staff>1</staff></note>"
        )
        overlap = ElementTree.fromstring(
            header
            + '<direction><direction-type><octave-shift type="down" size="8" number="1"/></direction-type><staff>1</staff></direction>'
            + note
            + '<direction><direction-type><octave-shift type="down" size="8" number="2"/></direction-type><staff>1</staff></direction>'
            + note
            + '<direction><direction-type><octave-shift type="stop" size="8" number="1"/></direction-type><staff>1</staff></direction>'
            + '<direction><direction-type><octave-shift type="stop" size="8" number="2"/></direction-type><staff>1</staff></direction>'
            + "</measure></part></score-partwise>"
        )
        details = [v.detail for v in direction_conflicts(Document(overlap), Context())]
        self.assertTrue(any("overlapping octave-shift (down size=8) with number 1" in d for d in details))

        nested_15ma = ElementTree.fromstring(
            header
            + '<direction><direction-type><octave-shift type="down" size="8" number="1"/></direction-type><staff>1</staff></direction>'
            + note
            + '<direction><direction-type><octave-shift type="down" size="15" number="2"/></direction-type><staff>1</staff></direction>'
            + note
            + '<direction><direction-type><octave-shift type="stop" size="15" number="2"/></direction-type><staff>1</staff></direction>'
            + '<direction><direction-type><octave-shift type="stop" size="8" number="1"/></direction-type><staff>1</staff></direction>'
            + "</measure></part></score-partwise>"
        )
        self.assertEqual(direction_conflicts(Document(nested_15ma), Context()), [])

        abutting = ElementTree.fromstring(
            header
            + '<direction><direction-type><octave-shift type="down" size="8" number="1"/></direction-type><staff>1</staff></direction>'
            + note
            + '<direction><direction-type><octave-shift type="stop" size="8" number="1"/></direction-type><staff>1</staff></direction>'
            + '<direction><direction-type><octave-shift type="down" size="8" number="2"/></direction-type><staff>1</staff></direction>'
            + note
            + '<direction><direction-type><octave-shift type="stop" size="8" number="2"/></direction-type><staff>1</staff></direction>'
            + "</measure></part></score-partwise>"
        )
        self.assertEqual(direction_conflicts(Document(abutting), Context()), [])

    def test_duplicate_dynamics_flags_identical_same_onset_marks_only(self):
        root = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<direction><direction-type><dynamics><mf/></dynamics></direction-type><staff>1</staff></direction>'
            '<direction><direction-type><dynamics><mf/></dynamics></direction-type><staff>1</staff></direction>'
            '<direction><direction-type><dynamics><p/></dynamics></direction-type><staff>1</staff></direction>'
            '<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice><staff>1</staff></note>'
            "</measure></part></score-partwise>"
        )
        violations = duplicate_dynamics(Document(root), Context())
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].code, "duplicate-dynamic")
        self.assertIn("duplicate dynamic 'mf' (2x)", violations[0].detail)

        parenthesized = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<direction><direction-type><dynamics><other-dynamics>(</other-dynamics><mf/><other-dynamics>)</other-dynamics></dynamics></direction-type><staff>1</staff></direction>'
            '<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice><staff>1</staff></note>'
            "</measure></part></score-partwise>"
        )
        self.assertEqual(duplicate_dynamics(Document(parenthesized), Context()), [])

        dup_other = ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            '<direction><direction-type><dynamics><other-dynamics>sffz</other-dynamics></dynamics></direction-type><staff>1</staff></direction>'
            '<direction><direction-type><dynamics><other-dynamics>sffz</other-dynamics></dynamics></direction-type><staff>1</staff></direction>'
            '<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice><staff>1</staff></note>'
            "</measure></part></score-partwise>"
        )
        other_violations = duplicate_dynamics(Document(dup_other), Context())
        self.assertEqual(len(other_violations), 1)
        self.assertIn("duplicate dynamic 'other-dynamics:sffz' (2x)", other_violations[0].detail)


class DirtyDurationTest(unittest.TestCase):
    """A read-only verifier must not crash on the input it is auditing.

    OMR leaves ``<duration>`` values that are not integers (``480.0``, ``1/2``).  ``events()`` and
    three of the four verifier walks parsed that text with ``int()``, so one dirty note ended the run
    with a traceback instead of a finding; the walks that guarded with ``isdigit()`` used 0.  They
    all go through ``measure_edit.duration_ticks`` now.
    """

    DIRTY = """
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
<note><pitch><step>C</step><octave>4</octave></pitch><duration>480.0</duration><voice>1</voice></note>
</measure></part></score-partwise>
"""

    def test_a_dirty_duration_is_not_an_event_and_does_not_raise(self):
        doc = Document(ElementTree.fromstring(self.DIRTY))
        measure = doc.measures()[0]
        self.assertEqual(doc.events(measure), [], "a note that advances nothing is not an event")
        # The verifiers walk the same measure without raising; the short bar is what reports it.
        self.assertEqual(chord_semantics(doc, Context()), [])
        self.assertIn("measure-length", {v.code for v in measure_lengths(doc, Context())})

    def test_a_negative_duration_is_kept_for_cursors_and_clamped_for_sums(self):
        from scorepipe.core.measure_edit import duration_ticks, positive_duration_ticks

        element = ElementTree.fromstring("<note><duration>-480</duration></note>")
        self.assertEqual(duration_ticks(element), -480)
        self.assertEqual(positive_duration_ticks(element), 0)
        self.assertEqual(duration_ticks(ElementTree.fromstring("<note/>")), 0)


class TieTiedMismatchTest(unittest.TestCase):
    """One end of a tie written in only one of the two places MusicXML needs it.

    ``<tie>`` is the sound, ``<notations><tied>`` is the engraved line.  The check is advisory: a
    missing engraving is a rendering doubt, not a wrong note, so it must never gate a delivery.
    """

    def _doc(self, inner: str) -> Document:
        return Document(
            ElementTree.fromstring(
                '<score-partwise version="4.0"><part-list>'
                '<score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1"><measure number="1">'
                '<attributes><divisions>4</divisions></attributes>'
                "<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration>"
                f"{inner}<voice>1</voice><type>quarter</type></note>"
                "</measure></part></score-partwise>"
            )
        )

    def test_a_sounded_tie_without_its_line_is_reported(self):
        doc = self._doc('<tie type="start"/>')
        violations = tie_tied_mismatch(doc, Context())
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0].code, "tie-tied-mismatch")
        self.assertIn("tie start has no counterpart", violations[0].detail)

    def test_a_drawn_tie_without_its_sound_is_reported(self):
        doc = self._doc('<notations><tied type="stop"/></notations>')
        violations = tie_tied_mismatch(doc, Context())
        self.assertEqual([violation.code for violation in violations], ["tie-tied-mismatch"])
        self.assertIn("notations/tied stop has no counterpart", violations[0].detail)

    def test_a_complete_tie_is_quiet(self):
        doc = self._doc('<tie type="start"/><notations><tied type="start"/></notations>')
        self.assertEqual(tie_tied_mismatch(doc, Context()), [])

    def test_it_is_advisory_and_can_never_block(self):
        self.assertIn(tie_tied_mismatch, ADVISORY_VERIFIERS)
        self.assertNotIn(tie_tied_mismatch, VERIFIERS)


if __name__ == "__main__":
    unittest.main()
