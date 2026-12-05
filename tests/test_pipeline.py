from __future__ import annotations

import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.cli import main
from scorepipe.core.document import Document
from scorepipe.core.invariants import (
    duplicate_ties,
    hidden_rests,
    measure_lengths,
    redundant_time_signatures,
)
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_phase, run_pipeline
from scorepipe.passes import DISPLAY_PASSES, STRUCTURAL_PASSES

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"

MSCX_ONE_MEASURE = (
    '<museScore><Score><Staff id="1"><Measure>'
    "<voice><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>"
    "</Measure></Staff></Score></museScore>"
)


class PipelineTest(unittest.TestCase):
    def test_repairs_and_reaches_fixed_point(self):
        doc = Document.load(FIXTURE)
        ctx = Context()
        report = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])

        self.assertEqual(report.trace[0].pass_name, "dedupe_ties")
        by_name = {entry.pass_name: entry.changed for entry in report.trace}
        self.assertEqual(by_name["dedupe_ties"], 2)  # one <tie>, one <tied>
        self.assertEqual(by_name["drop_redundant_time_signatures"], 1)
        self.assertEqual(by_name["unhide_rests"], 1)
        self.assertTrue(report.phases[0].stable)

        # a second pass over the repaired document must find nothing
        second = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        self.assertEqual(second.phases[0].changes, 0)

    def test_unstable_phase_makes_cli_fail_even_when_verifier_is_clean(self):
        code = main([str(FIXTURE), "--check", "--max-rounds", "1"])
        self.assertEqual(code, 1)

    def test_nonpositive_max_rounds_is_rejected(self):
        for value in ("0", "-1"):
            with self.subTest(value=value), self.assertRaises(SystemExit) as raised:
                main([str(FIXTURE), "--check", "--max-rounds", value])
            self.assertEqual(raised.exception.code, 2)

    def test_verifiers_are_clean_after_repair(self):
        doc = Document.load(FIXTURE)
        ctx = Context()
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        for verifier in (duplicate_ties, hidden_rests, redundant_time_signatures):
            self.assertEqual(verifier(doc, ctx), [], verifier.__name__)
        self.assertEqual(measure_lengths(doc, ctx), [])

    def test_measure_length_violation_is_reported(self):
        doc = Document.load(FIXTURE)
        ctx = Context()
        run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        # delete the rest and shorten the C4 to a quarter: the bar is now three beats
        measure = doc.measures()[0]
        notes = measure.findall("note")
        measure.remove(notes[0])  # the rest
        notes[1].find("duration").text = "4"  # C4 becomes a quarter
        violations = measure_lengths(doc, ctx)
        self.assertTrue(any(v.code == "measure-length" for v in violations))

    def test_each_owned_property_has_one_writer(self):
        # the two IRs are separate documents, so the same property name may be owned once in
        # each phase list; within one phase it must be unique
        for phase_passes in (STRUCTURAL_PASSES, DISPLAY_PASSES):
            owner: dict[str, str] = {}
            for one_pass in phase_passes:
                for property_name in one_pass.spec.owns:
                    self.assertNotIn(
                        property_name,
                        owner,
                        f"{property_name} owned by {owner.get(property_name)} and {one_pass.spec.name}",
                    )
                    owner[property_name] = one_pass.spec.name

    def test_trace_records_which_element_a_pass_removed(self):
        """``changed`` alone cannot answer "which pass ate my Tempo?" -- the delta can."""
        doc = Document.load(FIXTURE)
        ctx = Context()
        report = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        dedupe = next(entry for entry in report.trace if entry.pass_name == "dedupe_ties")
        self.assertEqual(dedupe.changed, 2)
        self.assertEqual(dedupe.deltas, {"tie": -1, "tied": -1})

    def test_trace_reports_a_tempo_deleted_by_a_display_pass(self):
        mscx = (
            "<museScore><Score><Staff id=\"1\"><Measure>"
            "<voice><Tempo><tempo>1.1</tempo><text><sym>noteQuarterUp</sym> = 68</text></Tempo>"
            "<Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord></voice>"
            "</Measure></Staff></Score></museScore>"
        )
        from scorepipe.core.mscx import MsxcDocument
        from scorepipe.core.pass_base import Kind, PassResult, PassSpec, Phase

        class DropTempo:
            spec = PassSpec(
                name="drop_tempo_for_test",
                phase=Phase.DISPLAY,
                kind=Kind.MECHANICAL,
                owns=("test-tempo",),
                description="remove every Tempo",
                measure="tempos",
            )

            def run(self, doc, ctx):
                removed = 0
                for voice in doc.root.iter("voice"):
                    for tempo in list(voice.findall("Tempo")):
                        voice.remove(tempo)
                        removed += 1
                return PassResult(changed=removed)

        doc = MsxcDocument(ElementTree.fromstring(mscx))
        trace = []
        run_phase(doc, [DropTempo()], Context(), Phase.DISPLAY, trace=trace)
        self.assertEqual(trace[-1].deltas, {"Tempo": -1})

    def test_unstable_phase_names_the_pass_that_keeps_editing(self):
        # Without this note the only evidence of a pass that never settles is a per-round trace,
        # so the reader has to diff rounds to find it (a real run burned two reviews that way).
        from scorepipe.core.mscx import MsxcDocument
        from scorepipe.core.pass_base import Kind, PassResult, PassSpec, Phase

        class AlwaysEdits:
            spec = PassSpec(
                name="always_edits_for_test",
                phase=Phase.DISPLAY,
                kind=Kind.MECHANICAL,
                owns=("test-always",),
                description="report one edit every round",
                measure="edits",
            )

            def run(self, doc, ctx):
                return PassResult(changed=1)

        doc = MsxcDocument(ElementTree.fromstring(MSCX_ONE_MEASURE))
        notes: list[dict] = []
        run_phase(doc, [AlwaysEdits()], Context(), Phase.DISPLAY, max_rounds=3, analysis=notes)
        entry = next(item for item in notes if item["pass"] == "unstabilized")
        self.assertEqual(entry["phase"], "display")
        self.assertIn("always_edits_for_test", entry["notes"][0])

    def test_stable_phase_writes_no_unstabilized_note(self):
        from scorepipe.core.pass_base import Phase

        notes: list[dict] = []
        run_phase(
            Document.load(FIXTURE),
            STRUCTURAL_PASSES,
            Context(),
            Phase.STRUCTURAL,
            max_rounds=32,
            analysis=notes,
        )
        self.assertNotIn("unstabilized", [item.get("pass") for item in notes])


if __name__ == "__main__":
    unittest.main()
