from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from scripts import notation_patches as patch_script
from scripts import review as review_script
from scorepipe.cli import main as cli_main
from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.core.pipeline import run_pipeline
from scorepipe.corrections import apply_corrections, validate_corrections, verify_corrections
from scorepipe.passes import STRUCTURAL_PASSES


def _doc(measures_xml: str, *, extra_part: str = "") -> Document:
    part_list = '<score-part id="P1"><part-name>P1</part-name></score-part>'
    if extra_part:
        part_list += '<score-part id="P2"><part-name>P2</part-name></score-part>'
    return Document(
        ElementTree.fromstring(
            f"""<score-partwise version="4.0">
  <part-list>{part_list}</part-list>
  <part id="P1">{measures_xml}</part>
  {extra_part}
</score-partwise>"""
        )
    )


def _note(
    step: str,
    octave: int,
    *,
    alter: int = 0,
    duration: int = 4,
    note_type: str = "quarter",
    voice: str = "1",
    staff: int = 1,
    chord: bool = False,
) -> str:
    alter_xml = f"<alter>{alter}</alter>" if alter else ""
    acc = {1: "sharp", -1: "flat"}.get(alter)
    acc_xml = f"<accidental>{acc}</accidental>" if acc else ""
    chord_xml = "<chord/>" if chord else ""
    return (
        f"<note>{chord_xml}<pitch><step>{step}</step>{alter_xml}<octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><type>{note_type}</type>"
        f"{acc_xml}<staff>{staff}</staff></note>"
    )


def _correction(**overrides) -> dict:
    item = {
        "measure": 1,
        "beat": 0,
        "staff": 1,
        "from": "C8",
        "to": "C7",
        "status": "accepted",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "ledger line one octave too high",
    }
    item.update(overrides)
    return item


class CorrectionsCoreTest(unittest.TestCase):
    def test_ambiguous_anchor_is_rejected_and_voice_disambiguates(self):
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("C", 8, voice="1")
            + "<backup><duration>4</duration></backup>"
            + _note("C", 8, voice="2")
            + "</measure>"
        )
        ambiguous = [_correction()]
        problems = validate_corrections(ambiguous, doc, require_acceptance=True)
        self.assertTrue(any("ambiguous anchor" in p for p in problems), problems)
        with self.assertRaises(ValueError):
            apply_corrections(doc, ambiguous)

        specific = [_correction(voice="2")]
        self.assertEqual(validate_corrections(specific, doc, require_acceptance=True), [])
        self.assertEqual(apply_corrections(doc, specific), 1)
        self.assertEqual(verify_corrections(doc, specific), [])
        octaves = [
            (n.findtext("voice"), n.findtext("pitch/octave"))
            for n in doc.measures()[0].findall("note")
        ]
        self.assertEqual(octaves, [("1", "8"), ("2", "7")])

    def test_pitch_accidental_and_duration_corrections(self):
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("F", 4, alter=0, duration=4, note_type="quarter")
            + _note("G", 4, alter=1, duration=4, note_type="quarter")
            + _note("A", 4, alter=0, duration=4, note_type="quarter")
            + "</measure>"
        )
        items = [
            _correction(beat=0, **{"from": "F4", "to": "F#4", "kind": "pitch"}),
            _correction(beat=1, **{"from": "G#4", "to": "G4", "kind": "pitch"}),
            _correction(beat=2, **{"from": "quarter", "to": "eighth.", "kind": "duration"}),
        ]
        self.assertEqual(validate_corrections(items, doc, require_acceptance=True), [])
        self.assertEqual(apply_corrections(doc, items), 3)
        self.assertEqual(verify_corrections(doc, items), [])
        notes = doc.measures()[0].findall("note")
        self.assertEqual(notes[0].findtext("pitch/alter"), "1")
        self.assertEqual(notes[0].findtext("accidental"), "sharp")
        self.assertIsNone(notes[1].find("pitch/alter"))
        self.assertIsNone(notes[1].find("accidental"))
        self.assertEqual(notes[2].findtext("duration"), "3")
        self.assertEqual(notes[2].findtext("type"), "eighth")
        self.assertEqual(len(notes[2].findall("dot")), 1)

    def test_pitch_correction_does_not_reprint_a_key_signature_accidental(self):
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<key><fifths>3</fifths></key></attributes>"
            + _note("F", 4, alter=0, duration=4, note_type="quarter")
            + _note("C", 4, alter=0, duration=4, note_type="quarter")
            + "</measure>"
        )
        items = [
            _correction(beat=0, **{"from": "F4", "to": "F#4", "kind": "pitch"}),
            _correction(beat=1, **{"from": "C4", "to": "C#4", "kind": "pitch"}),
        ]
        self.assertEqual(apply_corrections(doc, items), 2)
        notes = doc.measures()[0].findall("note")
        self.assertEqual(notes[0].findtext("pitch/alter"), "1")
        self.assertIsNone(notes[0].find("accidental"))
        self.assertEqual(notes[1].findtext("pitch/alter"), "1")
        self.assertIsNone(notes[1].find("accidental"))

    def test_octave_kind_rejects_step_change_and_proposed_status(self):
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions></attributes>'
            + _note("C", 4)
            + "</measure>"
        )
        bad_kind = [_correction(**{"from": "C4", "to": "D3", "kind": "octave"})]
        self.assertTrue(
            any("preserve step" in p for p in validate_corrections(bad_kind, doc, require_acceptance=True))
        )
        proposed = [_correction(**{"from": "C4", "to": "C5", "status": "proposed"})]
        self.assertTrue(
            any("accepted before apply" in p for p in validate_corrections(proposed, doc, require_acceptance=True))
        )

    def test_correction_survives_pipeline_voice_renumbering(self):
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("C", 8, duration=16, note_type="whole", voice="3")
            + "</measure>"
        )
        items = [_correction(voice="3")]
        self.assertEqual(apply_corrections(doc, items), 1)
        run_pipeline(doc, Context(), structural=STRUCTURAL_PASSES, verifiers=[])
        # normalize_voice_numbers renumbered voice "3" -> "1"; verification still succeeds
        self.assertEqual(doc.measures()[0].find("note").findtext("voice"), "1")
        self.assertEqual(verify_corrections(doc, items), [])


class CorrectionsScriptsAndReviewTest(unittest.TestCase):
    def _work(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_notation_patches_accept_and_apply_corrections_with_dry_run(self):
        work = self._work()
        xml_in = work / "score.musicxml"
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("C", 8, duration=16, note_type="whole")
            + "</measure>"
        )
        doc.save(xml_in)
        facts_in = work / "facts.json"
        facts_in.write_text(
            json.dumps({"corrections": [_correction(status="proposed")]}),
            encoding="utf-8",
        )
        facts_accepted = work / "facts-accepted.json"
        self.assertEqual(
            patch_script.main(
                [
                    "accept",
                    "--corrections",
                    str(facts_in),
                    "--musicxml",
                    str(xml_in),
                    "--indices",
                    "0",
                    "--reviewer",
                    "alice",
                    "-o",
                    str(facts_accepted),
                ]
            ),
            0,
        )
        accepted_payload = json.loads(facts_accepted.read_text(encoding="utf-8"))
        self.assertEqual(accepted_payload["corrections"][0]["status"], "accepted")
        self.assertEqual(accepted_payload["corrections"][0]["accepted_by"], "alice")

        xml_out = work / "corrected.musicxml"
        self.assertEqual(
            patch_script.main(
                [
                    "apply",
                    "--input",
                    str(xml_in),
                    "--corrections",
                    str(facts_accepted),
                    "--dry-run",
                    "-o",
                    str(xml_out),
                ]
            ),
            0,
        )
        self.assertFalse(xml_out.exists())

        self.assertEqual(
            patch_script.main(
                [
                    "apply",
                    "--input",
                    str(xml_in),
                    "--corrections",
                    str(facts_accepted),
                    "-o",
                    str(xml_out),
                ]
            ),
            0,
        )
        out_doc = Document.load(xml_out)
        self.assertEqual(out_doc.measures()[0].find("note").findtext("pitch/octave"), "7")

    def test_cli_applies_accepted_corrections_from_facts_json(self):
        work = self._work()
        xml_in = work / "score.musicxml"
        _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("C", 8, duration=16, note_type="whole")
            + "</measure>"
        ).save(xml_in)
        facts = work / "facts.json"
        facts.write_text(
            json.dumps(
                {
                    "corrections": [
                        _correction(status="accepted"),
                        _correction(beat=2, status="proposed", **{"from": "D4", "to": "D5"}),
                    ]
                }
            ),
            encoding="utf-8",
        )
        xml_out = work / "out.musicxml"
        self.assertEqual(
            cli_main([str(xml_in), "--facts", str(facts), "-o", str(xml_out)]),
            0,
        )
        out_doc = Document.load(xml_out)
        self.assertEqual(out_doc.measures()[0].find("note").findtext("pitch/octave"), "7")

    def test_review_unblocks_accepted_corrections_and_blocks_proposed_or_bad_anchors(self):
        work = self._work()
        pages = work / "pages"
        pages.mkdir()
        shutil.copyfile(Path(__file__).parent / "fixtures" / "tiny.musicxml", pages / "page1.musicxml")
        source = work / "source.pdf"
        source.write_bytes(b"draft")

        def run_with_corrections(items):
            facts = work / "facts"
            facts.mkdir(exist_ok=True)
            (facts / "agent-page1.json").write_text(
                json.dumps({"producer": {"name": "agent-visual", "pages": [1]}, "corrections": items}),
                encoding="utf-8",
            )
            outdir = work / f"out_{len(list(work.glob('out_*')))}"

            def fake_run(command, cwd):
                if any("review_sheet.py" in part for part in command):
                    return 0
                if "scorepipe.cli" in command:
                    out = Path(command[command.index("-o") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("musicxml", encoding="utf-8")
                    Path(command[command.index("--report") + 1]).write_text(
                        json.dumps({"verifier": []}), encoding="utf-8"
                    )
                    if "--mscz-out" in command:
                        Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
                return 0

            with (
                patch.object(review_script, "_pdf_pages", return_value=1),
                patch.object(review_script, "_render_pages", return_value=1),
                patch.object(review_script, "find_musescore", return_value="musescore"),
                patch.object(review_script, "_run", side_effect=fake_run),
            ):
                code = review_script.main(
                    [
                        str(source),
                        "--pages",
                        str(pages),
                        "--facts-dir",
                        str(facts),
                        "--outdir",
                        str(outdir),
                        "--musescore",
                        "musescore",
                    ]
                )
            return code, json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))

        # tiny.musicxml has C4 half note at m1 beat 2 staff 1
        code_ok, report_ok = run_with_corrections(
            [
                _correction(beat=2, status="accepted", **{"from": "C4", "to": "C5"}),
                _correction(status="rejected", **{"from": "D4", "to": "D5"}),
            ]
        )
        self.assertEqual(code_ok, 0)
        self.assertTrue(report_ok["ready"], report_ok["blockers"])
        self.assertEqual(report_ok["corrections_summary"], {"proposed": 0, "accepted": 1, "rejected": 1})

        code_proposed, report_proposed = run_with_corrections(
            [_correction(status="proposed", **{"from": "C4", "to": "C5"})]
        )
        self.assertNotEqual(code_proposed, 0)
        self.assertFalse(report_proposed["ready"])
        self.assertIn("1 proposed correction(s)", report_proposed["blockers"])

        code_bad, report_bad = run_with_corrections(
            [_correction(status="accepted", **{"from": "G9", "to": "G8"})]
        )
        self.assertNotEqual(code_bad, 0)
        self.assertFalse(report_bad["ready"])
        self.assertTrue(any(b.startswith("correction:") for b in report_bad["blockers"]))

    def test_review_accepts_external_corrections_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = Path(__file__).parent / "fixtures" / "tiny.musicxml"
            source = root / "score.pdf"
            source.write_bytes(b"%PDF-1.4\n")
            pages = root / "pages"
            pages.mkdir()
            shutil.copyfile(fixture, pages / "page01.musicxml")
            facts = root / "facts"
            facts.mkdir()
            (facts / "agent-page01.json").write_text(
                json.dumps(
                    {
                        "credits": [],
                        "marks": [],
                        "corrections": [_correction(beat=2, status="proposed", **{"from": "C4", "to": "C5"})],
                        "unresolved": [],
                        "producer": {"name": "agent-visual", "pages": [1]},
                    }
                ),
                encoding="utf-8",
            )
            accepted_file = root / "facts-corrections.accepted.json"
            accepted_file.write_text(
                json.dumps([_correction(beat=2, status="accepted", accepted_by="reviewer", **{"from": "C4", "to": "C5"})]),
                encoding="utf-8",
            )
            outdir = root / "out"

            def fake_run(command, cwd):
                if any("review_sheet.py" in part for part in command):
                    return 0
                if "scorepipe.cli" in command:
                    out = Path(command[command.index("-o") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(fixture, out)
                    Path(command[command.index("--report") + 1]).write_text(
                        json.dumps({"phases": [{"phase": "structural", "stable": True}], "verifier": []}),
                        encoding="utf-8",
                    )
                    if "--mscz-out" in command:
                        Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                    return 0
                Path(command[command.index("-o") + 1]).write_bytes(b"pdf")
                return 0

            with (
                patch.object(review_script, "_pdf_pages", return_value=1),
                patch.object(review_script, "_render_pages", return_value=1),
                patch.object(review_script, "find_musescore", return_value="musescore"),
                patch.object(review_script, "_run", side_effect=fake_run),
            ):
                code = review_script.main(
                    [
                        str(source),
                        "--pages",
                        str(pages),
                        "--facts-dir",
                        str(facts),
                        "--corrections",
                        str(accepted_file),
                        "--outdir",
                        str(outdir),
                        "--musescore",
                        "musescore",
                    ]
                )
            report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
            merged_facts = json.loads((outdir / "facts.json").read_text(encoding="utf-8"))
            self.assertEqual(code, 0)
            self.assertTrue(report["ready"], report["blockers"])
            self.assertEqual(report["corrections_summary"], {"proposed": 0, "accepted": 1, "rejected": 0})
            self.assertEqual(merged_facts["corrections"][0]["status"], "accepted")

    def test_delete_correction_handles_chord_member_head_backup_overlap_and_standalone(self):
        # 1) Chord member deletion
        doc_member = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("B", 6, alter=-1, duration=16, note_type="whole")
            + _note("F", 1, duration=16, note_type="whole", chord=True)
            + "</measure>"
        )
        del_f1 = [_correction(beat=0, kind="delete", **{"from": "F1", "to": None})]
        del_f1[0].pop("to")
        self.assertEqual(validate_corrections(del_f1, doc_member, require_acceptance=True), [])
        self.assertEqual(apply_corrections(doc_member, del_f1), 1)
        self.assertEqual(verify_corrections(doc_member, del_f1), [])
        self.assertEqual(len(doc_member.measures()[0].findall("note")), 1)

        # 2) Chord head deletion promotes next chord member
        doc_head = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("F", 1, duration=16, note_type="whole")
            + _note("B", 6, alter=-1, duration=16, note_type="whole", chord=True)
            + "</measure>"
        )
        self.assertEqual(apply_corrections(doc_head, del_f1), 1)
        self.assertEqual(verify_corrections(doc_head, del_f1), [])
        rem = doc_head.measures()[0].findall("note")
        self.assertEqual(len(rem), 1)
        self.assertIsNone(rem[0].find("chord"))

        # 3) Raw OMR <backup>-overlapped simultaneous note (Again m32 pattern)
        doc_overlap = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("F", 4, duration=4, note_type="quarter")
            + _note("G", 4, duration=4, note_type="quarter")
            + _note("B", 6, alter=-1, duration=4, note_type="quarter")
            + "<backup><duration>4</duration></backup>"
            + _note("F", 1, duration=4, note_type="quarter")
            + "<backup><duration>3</duration></backup>"
            + _note("D", 5, duration=1, note_type="16th")
            + "<forward><duration>6</duration></forward>"
            + "</measure>"
        )
        del_m32 = [_correction(beat=2, kind="delete", **{"from": "F1"})]
        del_m32[0].pop("to")
        self.assertEqual(apply_corrections(doc_overlap, del_m32), 1)
        self.assertEqual(verify_corrections(doc_overlap, del_m32), [])
        d5_events = [
            ev for ev in doc_overlap.events(doc_overlap.measures()[0], 4.0)
            if not ev.rest and ev.element.findtext("pitch/step") == "D"
        ]
        self.assertEqual(len(d5_events), 1)
        self.assertAlmostEqual(d5_events[0].onset, 2.25)

        # 4) Standalone note deletion converts to equal-duration rest
        doc_single = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("F", 1, duration=16, note_type="whole")
            + "</measure>"
        )
        self.assertEqual(apply_corrections(doc_single, del_f1), 1)
        self.assertEqual(verify_corrections(doc_single, del_f1), [])
        single_notes = doc_single.measures()[0].findall("note")
        self.assertEqual(len(single_notes), 1)
        self.assertIsNotNone(single_notes[0].find("rest"))
        self.assertEqual(single_notes[0].findtext("duration"), "16")

        # 5) Validation rejects delete with 'to'
        bad_del = [_correction(beat=0, kind="delete", **{"from": "F1", "to": "G1"})]
        self.assertTrue(any("must not specify to" in p for p in validate_corrections(bad_del, doc_member)))


class AddCorrectionTest(unittest.TestCase):
    """``add``: a printed notehead the OMR never wrote, restored without moving the bar."""

    def _doc(self) -> Document:
        return _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + _note("C", 4)
            + '<note><rest/><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>'
            + _note("E", 4)
            + _note("G", 4, chord=True)
            + '<forward><duration>4</duration><voice>1</voice></forward>'
            + "</measure>"
        )

    @staticmethod
    def _add(**overrides) -> dict:
        item = {
            "kind": "add", "measure": 1, "beat": 1, "staff": 1, "voice": "1",
            "pitch": "D4", "duration": "quarter", "status": "accepted",
            "page": 1, "bbox": [10, 20, 30, 40], "evidence": "printed notehead without an OMR detection",
        }
        item.update(overrides)
        return item

    def _pitches_at(self, doc: Document, beat: float) -> list[str]:
        return [
            f"{event.element.findtext('pitch/step')}{event.element.findtext('pitch/octave')}"
            for event in doc.events(doc.measures()[0], 4)
            if not event.rest and abs(event.onset - beat) <= 1e-6
        ]

    def test_a_rest_becomes_the_printed_note_of_the_same_duration(self):
        doc = self._doc()
        correction = self._add()
        self.assertEqual(validate_corrections([correction], doc, require_acceptance=True), [])
        self.assertEqual(apply_corrections(doc, [correction]), 1)
        self.assertEqual(self._pitches_at(doc, 1), ["D4"])
        self.assertEqual(verify_corrections(doc, [correction]), [])
        # the bar's timing did not move: the notes before and after keep their onsets and lengths
        spans = [
            (event.onset, event.duration)
            for event in doc.events(doc.measures()[0], 4)
            if event.voice == "1" and not event.rest
        ]
        self.assertEqual(sorted({span[0] for span in spans}), [0.0, 1.0, 2.0])
        self.assertEqual({span[1] for span in spans}, {1.0})

    def test_an_invisible_padding_rest_becomes_a_printed_note_with_its_written_value(self):
        # The OMR's rest at that beat carries no <type> and is print-object="no"; the note that
        # replaces it must be visible and say what it is.
        doc = _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>2</beats><beat-type>4</beat-type></time></attributes>"
            + _note("C", 4)
            + '<note print-object="no"><rest/><duration>4</duration><voice>1</voice><staff>1</staff></note>'
            + "</measure>"
        )
        correction = self._add(beat=1)
        self.assertEqual(apply_corrections(doc, [correction]), 1)
        added = doc.measures()[0].findall("note")[1]
        self.assertIsNone(added.get("print-object"))
        self.assertEqual(added.findtext("type"), "quarter")
        self.assertEqual([child.tag for child in added][:5], ["pitch", "duration", "voice", "type", "staff"])

    def test_a_silent_gap_of_the_same_length_becomes_the_note(self):
        # The OMR wrote <forward> (nothing sounds) where the print has a note.
        doc = self._doc()
        correction = self._add(beat=3, pitch="F4")
        self.assertEqual(validate_corrections([correction], doc, require_acceptance=True), [])
        self.assertEqual(apply_corrections(doc, [correction]), 1)
        self.assertEqual(self._pitches_at(doc, 3), ["F4"])
        added = doc.measures()[0].findall("note")[-1]
        self.assertEqual((added.findtext("type"), added.findtext("voice"), added.findtext("staff")), ("quarter", "1", "1"))
        self.assertEqual(doc.measures()[0].findall("forward"), [])
        self.assertEqual(verify_corrections(doc, [correction]), [])
        wrong = self._add(beat=3, pitch="F4", duration="eighth")
        self.assertTrue(any("no rest or silent gap" in p for p in validate_corrections([wrong], self._doc())))

    def test_a_chord_member_joins_the_note_printed_at_the_anchor(self):
        doc = self._doc()
        correction = self._add(beat=2, pitch="B4", chord=True, duration=None)
        self.assertEqual(apply_corrections(doc, [correction]), 1)
        self.assertEqual(sorted(self._pitches_at(doc, 2)), ["B4", "E4", "G4"])
        added = [n for n in doc.measures()[0].findall("note") if n.findtext("pitch/step") == "B"][0]
        self.assertIsNotNone(added.find("chord"))
        self.assertEqual(added.findtext("duration"), "4")
        self.assertEqual(verify_corrections(doc, [correction]), [])

    def test_a_member_can_join_a_note_an_earlier_entry_just_wrote(self):
        doc = self._doc()
        base = self._add(beat=3, pitch="F4")
        member = self._add(beat=3, pitch="A4", chord=True, duration=None)
        self.assertEqual(apply_corrections(doc, [base, member]), 2)
        self.assertEqual(sorted(self._pitches_at(doc, 3)), ["A4", "F4"])

    def test_shapes_that_would_move_the_bar_are_refused(self):
        doc = self._doc()
        refused = {
            "rest of another length": self._add(beat=3, duration="eighth"),
            "note already stands": self._add(beat=2),
            "nothing to join": self._add(beat=1, pitch="F4", chord=True),
            "already in the chord": self._add(beat=2, pitch="G4", chord=True),
            "no rest there": self._add(beat=0),
            "voice missing": self._add(voice=None),
            "duration missing": self._add(duration=None),
            "from/to given": self._add(**{"from": "C4"}),
            "bad pitch": self._add(pitch="H9"),
        }
        for label, correction in refused.items():
            with self.subTest(label):
                self.assertTrue(validate_corrections([correction], doc, require_acceptance=True), label)
        with self.assertRaises(ValueError):
            apply_corrections(doc, [refused["rest of another length"]])
        self.assertEqual(self._pitches_at(doc, 1), [])


class PitchCorrectionElementOrderTest(unittest.TestCase):
    """A corrected note must still be schema-valid MusicXML, not only correct-sounding.

    ``<accidental>`` is part of MusicXML's ``<note>`` *sequence*: after ``<type>``/``<dot>`` and
    before ``<time-modification>``/``<staff>``/``<notations>``.  Appending it (the old behaviour)
    produced a note the bundled MusicXML XSD rejects, and OMR notes carry ``<staff>``, so that was
    the common case.
    """

    def _document(self, note_xml: str) -> Document:
        return _doc(
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            + note_xml
            + "</measure>"
        )

    def _correction(self) -> dict:
        return _correction(
            **{
                "kind": "pitch",
                "measure": 1,
                "beat": 0,
                "staff": 1,
                "voice": "1",
                "from": "F4",
                "to": "F#4",
            }
        )

    def test_accidental_is_written_before_staff_and_notations(self):
        doc = self._document(
            '<note><pitch><step>F</step><octave>4</octave></pitch>'
            "<duration>16</duration><voice>1</voice><type>whole</type>"
            "<staff>1</staff><notations><fermata/></notations></note>"
        )
        corrections = [self._correction()]
        self.assertEqual(validate_corrections(corrections, doc, require_acceptance=True), [])
        self.assertEqual(apply_corrections(doc, corrections), 1)

        note = doc.measures()[0].find("note")
        tags = [child.tag for child in note]
        self.assertIn("accidental", tags)
        self.assertLess(tags.index("accidental"), tags.index("staff"))
        self.assertLess(tags.index("accidental"), tags.index("notations"))
        self.assertEqual(tags[-1], "notations", "nothing was appended after the tail group")

    def test_a_misplaced_accidental_is_moved_not_duplicated(self):
        doc = self._document(
            '<note><pitch><step>F</step><octave>4</octave></pitch>'
            "<duration>16</duration><voice>1</voice><type>whole</type>"
            "<staff>1</staff><accidental>sharp</accidental></note>"
        )
        self.assertEqual(apply_corrections(doc, [self._correction()]), 1)
        note = doc.measures()[0].find("note")
        tags = [child.tag for child in note]
        self.assertEqual(tags.count("accidental"), 1)
        self.assertLess(tags.index("accidental"), tags.index("staff"))

    def test_corrected_note_validates_against_the_musicxml_schema(self):
        doc = self._document(
            '<note><pitch><step>F</step><octave>4</octave></pitch>'
            "<duration>16</duration><voice>1</voice><type>whole</type>"
            "<staff>1</staff><notations><fermata/></notations></note>"
        )
        self.assertEqual(apply_corrections(doc, [self._correction()]), 1)
        try:
            from lxml import etree

            schema = etree.XMLSchema(
                etree.parse(str(Path(__file__).parent / "fixtures" / "musicxml" / "sanity_schema.xsd"))
            )
            document = etree.fromstring(ElementTree.tostring(doc.root, encoding="utf-8"))
            self.assertTrue(schema.validate(document), schema.error_log)
        except ImportError:
            pass


if __name__ == "__main__":
    unittest.main()
