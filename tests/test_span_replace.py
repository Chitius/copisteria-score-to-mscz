"""``span-replace``: rewrite one staff/voice beat span without retyping the whole measure.

A printed fast run -- eleven sixteenths in the space of eight, a quintuplet inside one beat -- is a
rhythm the OMR merges into plain notes, and no other correction kind can express it: ``tuplet`` does
not change the note count, ``add`` cannot split a duration, and ``measure-replace`` demands the whole
bar retyped (32 notes here) to fix two beats.  These tests pin the two halves that matter: the
validator refuses a span that does not fill itself exactly, and the applier leaves every other voice
of the measure as it found it.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.core.document import Document
from scorepipe.corrections import (
    apply_corrections,
    check_corrections_in_order,
    validate_corrections,
    verify_corrections,
)

HEADER = (
    '<?xml version="1.0"?><score-partwise version="4.0">'
    '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
)
ATTRS = (
    "<attributes><divisions>4</divisions>"
    "<time><beats>4</beats><beat-type>4</beat-type></time>"
    "<key><fifths>0</fifths></key>"
    '<clef number="1"><sign>G</sign><line>2</line></clef>'
    "</attributes>"
)


def sixteenth(step: str, octave: int, *, voice: str = "1") -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>1</duration><voice>{voice}</voice><type>16th</type><staff>1</staff></note>"
    )


def whole(step: str, octave: int, *, voice: str = "2") -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>16</duration><voice>{voice}</voice><type>whole</type><staff>1</staff></note>"
    )


def measure_one() -> str:
    """Four beats of sixteenths in voice 1 and a whole note in voice 2."""
    body = "".join(sixteenth("C", 4) for _ in range(16))
    body += "<backup><duration>16</duration></backup>"
    body += whole("E", 3)
    return f'<measure number="1">{ATTRS}{body}</measure>'


def grace(step: str, octave: int) -> str:
    return (
        f"<note><grace slash=\"yes\"/><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<voice>1</voice><type>16th</type><staff>1</staff></note>"
    )


def measure_with_two_graces() -> str:
    """Two grace notes before four beats of sixteenths in voice 1."""
    body = grace("E", 5) + grace("G", 5)
    body += "".join(sixteenth("C", 4) for _ in range(16))
    return f'<measure number="1">{ATTRS}{body}</measure>'


def document(body: str | None = None) -> Document:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".musicxml", delete=False, encoding="utf-8")
    tmp.write(f'{HEADER}<part id="P1">{body or measure_one()}</part></score-partwise>')
    tmp.close()
    path = Path(tmp.name)
    doc = Document.load(path)
    path.unlink(missing_ok=True)
    return doc


def span(**overrides) -> dict:
    """Eleven sixteenths in the space of eight (2 beats) written as an 11:8 tuplet."""
    pitches = ["G4", "A4", "B4", "C5", "D5", "E5", "F5", "G5", "A5", "B5", "C6"]
    base = {
        "kind": "span-replace",
        "measure": 1,
        "staff": 1,
        "voice": "1",
        "start_beat": 2,
        "end_beat": 4,
        "events": [{"pitch": p, "duration": "16th", "tuplet": "11:8"} for p in pitches],
        "page": 1,
        "bbox": [10.0, 10.0, 20.0, 20.0],
        "evidence": "eleven printed sixteenths in the space of eight",
        "status": "accepted",
    }
    base.update(overrides)
    return base


class SpanReplaceValidationTest(unittest.TestCase):
    def test_a_span_that_fills_itself_is_accepted(self):
        doc = document()
        self.assertEqual(validate_corrections([span()], doc), [])

    def test_a_span_that_does_not_fill_itself_is_refused(self):
        doc = document()
        short = span(events=[{"pitch": "C5", "duration": "quarter"}])
        problems = validate_corrections([short], doc)
        self.assertTrue(any("must fill it exactly" in problem for problem in problems), problems)

    def test_a_span_past_the_barline_is_refused(self):
        doc = document()
        problems = validate_corrections([span(start_beat=3, end_beat=5)], doc)
        self.assertTrue(any("the measure holds" in problem for problem in problems), problems)

    def test_an_inverted_span_is_refused(self):
        doc = document()
        problems = validate_corrections([span(start_beat=3, end_beat=2)], doc)
        self.assertTrue(any("end > start" in problem for problem in problems), problems)

    def test_voices_belong_to_measure_replace(self):
        doc = document()
        problems = validate_corrections([span(voices=[{"voice": "1", "events": []}])], doc)
        self.assertTrue(any("not voices/from/to" in problem for problem in problems), problems)

    def test_a_measure_rest_event_is_refused(self):
        doc = document()
        problems = validate_corrections(
            [span(events=[{"rest": True, "duration": "measure"}])], doc
        )
        self.assertTrue(any("measure rest" in problem for problem in problems), problems)

    def test_the_tuplet_ratio_must_be_readable(self):
        doc = document()
        events = [{"pitch": "C5", "duration": "16th", "tuplet": "eleven"} for _ in range(11)]
        problems = validate_corrections([span(events=events)], doc)
        self.assertTrue(any("tuplet must be" in problem for problem in problems), problems)

    def test_a_leading_grace_can_travel_with_the_span(self):
        doc = document(measure_with_two_graces())
        correction = span(
            start_beat=0,
            end_beat=0.25,
            events=[
                {"pitch": "E5", "grace": True, "duration": "16th"},
                {"pitch": "C4", "duration": "16th"},
            ],
        )
        self.assertEqual(validate_corrections([correction], doc), [])

    def test_a_grace_does_not_fill_the_span(self):
        doc = document(measure_with_two_graces())
        correction = span(
            start_beat=0,
            end_beat=0.25,
            events=[{"pitch": "E5", "grace": True, "duration": "16th"}],
        )
        problems = validate_corrections([correction], doc)
        self.assertTrue(any("must fill it exactly" in problem for problem in problems), problems)

    def test_an_unreadable_grace_duration_is_refused(self):
        doc = document(measure_with_two_graces())
        correction = span(
            start_beat=0,
            end_beat=0.25,
            events=[
                {"pitch": "E5", "grace": True, "duration": "banana"},
                {"pitch": "C4", "duration": "16th"},
            ],
        )
        problems = validate_corrections([correction], doc)
        self.assertTrue(any("invalid grace duration" in problem for problem in problems), problems)

    def test_an_ordered_error_names_the_real_index_once(self):
        doc = document()
        problems = check_corrections_in_order([span(), span(start_beat=3, end_beat=5)], doc)
        self.assertTrue(any(problem.startswith("corrections[1]: ") for problem in problems), problems)
        self.assertFalse(
            any("corrections[1]: corrections[" in problem for problem in problems), problems
        )


class SpanReplaceApplyTest(unittest.TestCase):
    def test_a_span_that_lost_its_bounds_fails_even_under_python_o(self):
        """``python -O`` strips ``assert``; a data check must not disappear with it.

        The applier's guards used to be asserts, so a span-replace that slipped past validation
        either crashed as a ``TypeError`` two lines later (``-O``) or, worse, continued with
        ``None`` in the four-arithmetic.  It now raises a ``ValueError`` that names the problem,
        whatever the interpreter flags are.
        """
        import subprocess
        import sys
        import tempfile

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "score.musicxml"
            path.write_text(
                HEADER + f'<part id="P1">{measure_one()}</part></score-partwise>', encoding="utf-8"
            )
            code = (
                "from pathlib import Path\n"
                "from scorepipe.core.document import Document\n"
                "from scorepipe.corrections import _apply_span_replace\n"
                f"doc = Document.load(Path({str(path)!r}))\n"
                "part = doc.parts()[0]\n"
                "doc.part_measures(part)\n"
                "_apply_span_replace(doc, part, {'kind': 'span-replace', 'measure': 1, "
                "'staff': 1, 'events': []})\n"
            )
            result = subprocess.run(
                [sys.executable, "-O", "-c", code],
                capture_output=True,
                text=True,
                cwd=str(root),
                check=False,
            )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("end > start", result.stderr, result.stderr)

    def test_a_chord_symbol_survives_the_rebuild(self):
        """The rebuild re-emits the cursor stream; a ``<harmony>`` is not part of it."""
        body = (
            "<harmony><root><root-step>D</root-step></root><kind>minor</kind><staff>1</staff></harmony>"
            + "".join(sixteenth("C", 4) for _ in range(16))
            + "<backup><duration>16</duration></backup>"
            + whole("E", 3)
        )
        doc = document(f'<measure number="1">{ATTRS}{body}</measure>')
        self.assertEqual(apply_corrections(doc, [span()]), 1)
        measure = doc.part_measures(doc.part)[0]
        harmonies = measure.findall("harmony")
        self.assertEqual(len(harmonies), 1, "span-replace dropped the printed chord symbol")
        self.assertEqual(harmonies[0].findtext("root/root-step"), "D")

    def test_apply_replaces_only_the_target_span(self):
        doc = document()
        self.assertEqual(apply_corrections(doc, [span()]), 1)
        measure = doc.part_measures(doc.part)[0]
        divisions = doc.effective_divisions(measure, doc.part)
        events = doc.events(measure, divisions)

        voice_one = [event for event in events if event.voice == "1" and not event.rest]
        voice_two = [event for event in events if event.voice == "2" and not event.rest]
        self.assertEqual(len(voice_two), 1, "the other voice survives untouched")
        self.assertEqual(voice_two[0].onset, 0.0)
        # 8 sixteenths before the span + 11 tuplet notes inside it.
        self.assertEqual(len(voice_one), 19)
        inside = [event for event in voice_one if event.onset >= 2.0 - 1e-9]
        self.assertEqual(len(inside), 11)
        self.assertAlmostEqual(sum(event.duration for event in inside), 2.0, places=6)
        self.assertAlmostEqual(
            sum(event.duration for event in voice_one if event.onset < 2.0 - 1e-9), 2.0, places=6
        )

    def test_the_bar_keeps_its_length_and_its_grid(self):
        doc = document()
        apply_corrections(doc, [span()])
        measure = doc.part_measures(doc.part)[0]
        divisions = doc.effective_divisions(measure, doc.part)
        self.assertEqual(divisions, 44, "the 11:8 grid needs eleven times the divisions")
        voice_one = [event for event in doc.events(measure, divisions) if event.voice == "1"]
        # Durations are floats (a 11:8 grid cannot be exact in binary), so this is a sum of
        # rational times; compare it to the bar length the way the line above compares onsets.
        self.assertAlmostEqual(sum(event.duration for event in voice_one), 4.0, places=9)

    def test_the_tuplet_is_written_with_its_time_modification(self):
        doc = document()
        apply_corrections(doc, [span()])
        measure = doc.part_measures(doc.part)[0]
        inside = [
            note
            for note in measure.findall("note")
            if (note.findtext("voice") or "1") == "1" and note.find("time-modification") is not None
        ]
        self.assertEqual(len(inside), 11)
        self.assertEqual(inside[0].findtext("time-modification/actual-notes"), "11")
        self.assertEqual(inside[0].findtext("time-modification/normal-notes"), "8")
        starts = [note for note in inside if note.find("notations/tuplet[@type='start']") is not None]
        stops = [note for note in inside if note.find("notations/tuplet[@type='stop']") is not None]
        self.assertEqual((len(starts), len(stops)), (1, 1), "one bracket over the run")

    def test_a_proposed_span_is_not_applied(self):
        doc = document()
        self.assertEqual(apply_corrections(doc, [span(status="proposed")]), 0)

    def test_verify_accepts_the_applied_span(self):
        doc = document()
        correction = span()
        apply_corrections(doc, [correction])
        self.assertEqual(verify_corrections(doc, [correction]), [])

    def test_a_grace_in_the_span_is_applied_and_not_an_expected_pitch(self):
        doc = document(measure_with_two_graces())
        correction = span(
            start_beat=0,
            end_beat=0.25,
            events=[
                {"pitch": "E5", "grace": True, "duration": "16th"},
                {"pitch": "C4", "duration": "16th"},
            ],
        )
        self.assertEqual(apply_corrections(doc, [correction]), 1)
        measure = doc.part_measures(doc.part)[0]
        graces = [note for note in measure.findall("note") if note.find("grace") is not None]
        self.assertEqual(len(graces), 1, "the rewritten span emitted exactly its one leading grace")
        self.assertEqual(graces[0].findtext("pitch/step"), "E")
        self.assertEqual(verify_corrections(doc, [correction]), [])

    def test_verify_reports_pitches_that_never_landed(self):
        doc = document()
        self.assertTrue(verify_corrections(doc, [span()]), "nothing was applied yet")


class AgentFactsAcceptanceTest(unittest.TestCase):
    """The facts producer must accept the new kind, or a proposed span can never be promoted."""

    def test_a_span_correction_without_a_beat_is_valid_agent_facts(self):
        from scorepipe.agent_facts import validate_agent_facts

        payload = {"corrections": [span(status="proposed")]}
        problems = validate_agent_facts(payload, page_count=1)
        self.assertEqual(problems, [])

    def test_an_unknown_kind_is_still_reported(self):
        from scorepipe.agent_facts import validate_agent_facts

        payload = {"corrections": [span(kind="span-shift")]}
        problems = validate_agent_facts(payload, page_count=1)
        self.assertTrue(any("kind must be" in problem for problem in problems), problems)


if __name__ == "__main__":
    unittest.main()
