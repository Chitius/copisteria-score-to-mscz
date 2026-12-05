"""Batch 4c-1: hot-spot call counts, cache invalidation, and external-process robustness.

Every performance claim here is proven by **counting calls**, never by timing: the audit's
hot spots are "the same work repeated N times", and a count is the only assertion that cannot
flake on a loaded machine.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from PIL import Image

from scorepipe import bbox_probe, confidence, copisteria, mscz_export, proof_sheet, vector_spans
from scorepipe.core import document as document_module
from scorepipe.core import process as process_module
from scorepipe.core.document import Document, measure_slots
from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from scorepipe.core.pipeline import run_phase, run_pipeline
from scorepipe.loader import load_pages
from scorepipe.passes import STRUCTURAL_PASSES
from scorepipe.passes.xml_rebase import _shrink_backups
from scorepipe.producers import pdf as pdf_producer
from scorepipe.proof_sheet import render as render_module
from scorepipe.proof_sheet.pdf import write_sheet_pdf
from scorepipe.review import helpers as review_helpers
from scorepipe.review.helpers import ReviewHooks
from scorepipe.review.runner import run_review
from scorepipe.review.stages import _copy_rendered_pages, _reusable_render
from scripts import agent_facts as agent_facts_script
from scripts import convert as convert_script
from scripts import preflight as preflight_script
from scripts import review as review_script

FIXTURE = Path(__file__).parent / "fixtures" / "tiny.musicxml"
CORPUS = Path(__file__).parent / "corpus" / "lieder" / "gute_nacht" / "ground_truth.musicxml"

PAGE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch>
        <duration>16</duration><voice>1</voice></note>
    </measure>
    <measure number="2">
      <note><pitch><step>D</step><octave>5</octave></pitch>
        <duration>16</duration><voice>1</voice></note>
    </measure>
  </part>
</score-partwise>
"""


# ---------------------------------------------------------------------------
# reference implementations: the pre-4c code, inlined, for differential tests
# ---------------------------------------------------------------------------


def _reference_owner(doc: Document, measure):
    for part in doc.parts():
        for candidate in part.findall("measure"):
            if candidate is measure:
                return part
    return None


def _reference_divisions(doc: Document, measure, part=None) -> float:
    """``effective_divisions`` as it was: scan from the part's first measure, every call."""
    declared = measure.findtext("attributes/divisions")
    if declared:
        try:
            value = float(declared)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
    owner = part if part is not None else _reference_owner(doc, measure)
    if owner is None:
        return doc.divisions()
    current = doc.divisions(owner)
    for candidate in owner.findall("measure"):
        declared = candidate.findtext("attributes/divisions")
        if declared:
            try:
                value = float(declared)
            except ValueError:
                value = 0.0
            if value > 0:
                current = value
        if candidate is measure:
            return current
    return current


def _reference_time_signature(doc: Document, measure, part=None):
    """``effective_time_signature`` as it was: scan from the part's first measure, every call."""
    owner = part if part is not None else _reference_owner(doc, measure)
    measures = owner.findall("measure") if owner is not None else doc.measures()
    current = (4.0, 4.0)
    for candidate in measures:
        declared = doc.time_signature(candidate)
        if declared is not None:
            current = declared
        if candidate is measure:
            return current
    return current


def _reference_slots(measure):
    """The cursor walk as it lived in ``notation_patches.common._measure_slots``."""
    slots = []
    cursor = 0.0
    previous = None
    for index, child in enumerate(measure):
        if child.tag in ("backup", "forward"):
            slots.append((index, float(cursor), child.tag, "", False))
            value = int(child.findtext("duration") or 0)
            cursor += -value if child.tag == "backup" else value
            previous = None
            continue
        if child.tag != "note":
            slots.append((index, float(cursor), child.tag, "", False))
            previous = None
            continue
        text = child.findtext("duration")
        if text is None:
            slots.append((index, float(cursor), child.tag, child.findtext("staff") or "1", False))
            previous = None
            continue
        chord = child.find("chord") is not None
        onset = previous if chord and previous is not None else cursor
        slots.append((index, float(onset), "note", child.findtext("staff") or "1", chord))
        if not chord:
            cursor += int(text)
        previous = onset
    return slots


def _reference_events(doc: Document, measure, divisions: float):
    """``Document.events`` as it was, before it shared :func:`measure_slots`."""
    cursor = 0
    previous_onset = None
    events = []
    for item in measure:
        if item.tag in ("backup", "forward"):
            text = item.findtext("duration")
            if text is None:
                continue
            value = int(text)
            cursor += -value if item.tag == "backup" else value
            previous_onset = None
            continue
        if item.tag != "note":
            previous_onset = None
            continue
        text = item.findtext("duration")
        if text is None:
            previous_onset = None
            continue
        duration = int(text)
        chord = item.find("chord") is not None
        onset = previous_onset if chord and previous_onset is not None else cursor
        if not chord:
            cursor += duration
        previous_onset = onset
        events.append(
            (
                id(item),
                item.findtext("staff") or "1",
                item.findtext("voice") or "1",
                onset / divisions,
                duration / divisions,
                item.find("rest") is not None,
                chord,
            )
        )
    return events


def _synthetic_score(measures: int = 6, divisions: int = 4) -> Document:
    """A score declaring its divisions and 4/4 in measure 1; every later measure inherits both."""
    body = []
    for number in range(1, measures + 1):
        attributes = ""
        if number == 1:
            attributes = (
                f"<attributes><divisions>{divisions}</divisions>"
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            )
        body.append(
            f'<measure number="{number}">{attributes}'
            "<note><pitch><step>C</step><octave>4</octave></pitch>"
            "<duration>8</duration><voice>1</voice></note>"
            "<backup><duration>8</duration></backup>"
            "<note><pitch><step>E</step><octave>3</octave></pitch>"
            "<duration>4</duration><voice>2</voice></note>"
            "<forward><duration>2</duration></forward>"
            "<note><pitch><step>G</step><octave>3</octave></pitch>"
            "<duration>2</duration><voice>2</voice></note>"
            "</measure>"
        )
    root = ElementTree.fromstring(
        '<score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
        f'<part id="P1">{"".join(body)}</part></score-partwise>'
    )
    return Document(root)


class _RecordingPass:
    """A mechanical pass that runs its action on every round."""

    def __init__(self, name: str, action):
        self.spec = PassSpec(
            name=name,
            phase=Phase.STRUCTURAL,
            kind=Kind.MECHANICAL,
            owns=(name,),
            measure="nothing",
        )
        self.action = action

    def run(self, doc: Document, ctx: Context) -> PassResult:
        return self.action(doc)


class _CountingPass:
    """A mechanical pass that changes the document once and then reports nothing."""

    def __init__(self, name: str, action=None):
        self.spec = PassSpec(
            name=name,
            phase=Phase.STRUCTURAL,
            kind=Kind.MECHANICAL,
            owns=(name,),
            measure="nothing",
        )
        self.action = action

    def run(self, doc: Document, ctx: Context) -> PassResult:
        if self.action is not None:
            action, self.action = self.action, None
            return action(doc)
        return PassResult()


# ---------------------------------------------------------------------------
# item 1: one walk per part, and the cache dies with the tree
# ---------------------------------------------------------------------------


class EffectiveQueryCacheTest(unittest.TestCase):
    def test_divisions_and_meter_match_the_from_the_first_measure_scan(self):
        doc = Document.load(CORPUS)
        self.assertGreater(len(doc.measures()), 100)
        compared = 0
        for _part_id, part in doc.iter_parts():
            for measure in doc.part_measures(part):
                self.assertEqual(
                    doc.effective_divisions(measure, part),
                    _reference_divisions(doc, measure, part),
                )
                self.assertEqual(
                    doc.effective_time_signature(measure, part),
                    _reference_time_signature(doc, measure, part),
                )
                # the owning-part lookup (no part argument) must agree with it
                self.assertEqual(
                    doc.effective_divisions(measure), _reference_divisions(doc, measure)
                )
                self.assertEqual(
                    doc.effective_time_signature(measure),
                    _reference_time_signature(doc, measure),
                )
                compared += 1
        self.assertGreater(compared, 200)

    def test_slots_and_events_match_the_old_cursor_walk(self):
        doc = _synthetic_score(4)
        for part in doc.parts():
            for measure in doc.part_measures(part):
                self.assertEqual(doc.measure_slots(measure), _reference_slots(measure))
                divisions = doc.effective_divisions(measure)
                self.assertEqual(
                    [
                        (id(event.element), event.staff, event.voice, event.onset,
                         event.duration, event.rest, event.chord)
                        for event in doc.events(measure, divisions)
                    ],
                    _reference_events(doc, measure, divisions),
                )

    def test_the_module_helper_and_the_method_are_the_same_walk(self):
        measure = ElementTree.fromstring(
            "<measure><note><duration>4</duration></note>"
            "<backup><duration>4</duration></backup>"
            "<note><chord/><duration>4</duration><staff>2</staff></note></measure>"
        )
        self.assertEqual(
            measure_slots(measure), Document(ElementTree.Element("score")).measure_slots(measure)
        )

    def test_one_timeline_per_part_answers_every_measure_query(self):
        doc = Document.load(CORPUS)
        built: list = []
        real = document_module._PartTimeline

        class Counting(real):
            def __init__(self, document, part):
                built.append(part)
                super().__init__(document, part)

        with mock.patch.object(document_module, "_PartTimeline", Counting):
            for _part_id, part in doc.iter_parts():
                for measure in doc.part_measures(part):
                    doc.effective_divisions(measure, part)
                    doc.effective_time_signature(measure, part)
            states = list(doc.iter_measure_states())

        self.assertEqual(len(built), 2, "one walk per part, not one per measure")
        self.assertEqual(len(states), len(doc.measures()) * 2)
        first = doc.measures()[0]
        self.assertEqual(states[0].divisions, _reference_divisions(doc, first))
        self.assertEqual(states[0].meter, _reference_time_signature(doc, first))

    def test_iter_measure_states_carries_the_active_values(self):
        doc = _synthetic_score(3)
        states = list(doc.iter_measure_states())
        self.assertEqual([state.index for state in states], [1, 2, 3])
        self.assertEqual({state.part_id for state in states}, {"P1"})
        self.assertEqual(states[2].meter, (4.0, 4.0))
        self.assertEqual(states[2].divisions, 4.0)

    def test_invalidate_refreshes_an_edited_attribute(self):
        doc = _synthetic_score(3)
        first, second = doc.measures()[0], doc.measures()[1]
        self.assertEqual(doc.effective_divisions(second), 4.0)  # builds the timeline
        first.find("attributes/divisions").text = "2"
        self.assertEqual(doc.effective_divisions(first), 2.0, "the measure's own value is read fresh")
        self.assertEqual(doc.effective_divisions(second), 4.0, "stale until invalidated")
        doc.invalidate()
        self.assertEqual(doc.effective_divisions(second), 2.0, "the inherited value follows")

    def test_run_phase_invalidates_after_every_pass_that_edits_the_tree(self):
        doc = _synthetic_score(6)
        seen: list[tuple[str, tuple]] = []

        def add_meter(document: Document) -> PassResult:
            measure = document.measures()[1]
            attributes = measure.find("attributes")
            if attributes is None:
                attributes = ElementTree.Element("attributes")
                measure.insert(0, attributes)
            time = ElementTree.SubElement(attributes, "time")
            ElementTree.SubElement(time, "beats").text = "3"
            ElementTree.SubElement(time, "beat-type").text = "4"
            return PassResult(changed=1)

        def record(label: str):
            def action(document: Document) -> PassResult:
                seen.append((label, document.effective_time_signature(document.measures()[3])))
                return PassResult()

            return action

        passes = [
            _RecordingPass("record_before", record("before")),
            _CountingPass("add_meter", add_meter),
            _RecordingPass("record_after", record("after")),
        ]
        report = run_phase(doc, passes, Context(), Phase.STRUCTURAL, max_rounds=4)
        self.assertEqual(report.rounds, 2)
        self.assertEqual(
            seen,
            [
                ("before", (4.0, 4.0)),
                ("after", (3.0, 4.0)),
                ("before", (3.0, 4.0)),
                ("after", (3.0, 4.0)),
            ],
        )

    def test_a_measure_the_cache_never_saw_is_still_answered(self):
        doc = _synthetic_score(2)
        doc.effective_divisions(doc.measures()[0])  # build the timelines
        added = ElementTree.fromstring(
            '<measure number="3">'
            "<note><pitch><step>A</step><octave>4</octave></pitch>"
            "<duration>8</duration><voice>1</voice></note></measure>"
        )
        doc.part.append(added)
        self.assertEqual(doc.effective_divisions(added), 4.0, "inherited from the previous measure")
        self.assertEqual(doc.effective_time_signature(added), (4.0, 4.0))
        self.assertEqual(len(doc.measures()), 3)


# ---------------------------------------------------------------------------
# item 2: page MusicXML is parsed once per run, not once per pass and round
# ---------------------------------------------------------------------------


class PageParseCacheTest(unittest.TestCase):
    def test_ten_pages_are_parsed_ten_times_for_the_whole_fixpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "pages"
            directory.mkdir()
            for page in range(1, 11):
                (directory / f"score_p{page}.musicxml").write_text(PAGE_XML, encoding="utf-8")
            merged = load_pages(directory)

            def change_once(document: Document) -> PassResult:
                document.measures()[0].set("number", "1b")
                return PassResult(changed=1)

            structural = list(STRUCTURAL_PASSES) + [_CountingPass("change_once", change_once)]
            parsed: list[str] = []
            real_parse = ElementTree.parse

            def counting_parse(source, *args, **kwargs):
                parsed.append(str(source))
                return real_parse(source, *args, **kwargs)

            with mock.patch.object(ElementTree, "parse", side_effect=counting_parse):
                report = run_pipeline(
                    merged.document,
                    Context(pages=merged),
                    structural=structural,
                    verifiers=[],
                )

            self.assertGreaterEqual(report.phases[0].rounds, 2, "the fixpoint runs several rounds")
            self.assertEqual(len(parsed), 10, "one parse per page for the whole run")


# ---------------------------------------------------------------------------
# item 3: one serialisation per pass, not two
# ---------------------------------------------------------------------------


class RunPhaseHashTest(unittest.TestCase):
    def _hashes(self, doc: Document, passes: list, rounds: int = 8) -> int:
        count = 0
        real = Document.state_hash

        def counting(self):
            nonlocal count
            count += 1
            return real(self)

        with mock.patch.object(Document, "state_hash", counting):
            run_phase(doc, passes, Context(), Phase.STRUCTURAL, max_rounds=rounds)
        return count

    def test_a_stable_round_serialises_only_for_the_passes_that_report_changes(self):
        doc = _synthetic_score(2)
        passes = [_CountingPass("one"), _CountingPass("two"), _CountingPass("three")]
        # Batch 5-core: ``run_phase`` trusts a pass that reports ``changed == 0`` (the guard now
        # lives in ``tests/test_pass_sanity.py``), so a quiet pass costs no serialisation at all:
        # the round-start hash answers for every one of them.  Was 3 passes + 1 = 4.
        self.assertEqual(self._hashes(doc, passes), 1, "1 round-start hash + 0 changed passes")

    def test_the_hash_is_carried_into_the_next_round(self):
        doc = _synthetic_score(2)

        def change(document: Document) -> PassResult:
            document.measures()[0].set("number", "1b")
            return PassResult(changed=1)

        passes = [_CountingPass("change_once", change), _CountingPass("quiet")]
        # round 1: the round-start hash + one hash for ``change_once`` (1 + 1 = 2); the quiet
        # pass reuses the carried hash, and round 2 is stable with no serialisation at all.
        self.assertEqual(self._hashes(doc, passes), 2, "round 1: 1 + 1 changed, round 2: carried")

    def test_trace_hashes_still_describe_each_pass(self):
        doc = _synthetic_score(2)

        def change(document: Document) -> PassResult:
            document.measures()[0].set("number", "1b")
            return PassResult(changed=1)

        trace: list = []
        run_phase(doc, [_CountingPass("change_once", change)], Context(), Phase.STRUCTURAL, trace=trace)
        self.assertEqual(len(trace), 1)
        self.assertNotEqual(trace[0].hash_before, trace[0].hash_after)
        self.assertEqual(trace[0].hash_after, doc.state_hash()[:12])


# ---------------------------------------------------------------------------
# item 4: one pdfinfo for the count + one for the page layout (was three calls)
# ---------------------------------------------------------------------------

PDFINFO_OUTPUT = (
    "Pages:          3\n"
    "Page    1 size: 595.28 x 841.89 pts\n"
    "Page    1 rot:  0\n"
    "Page    2 size: 595.28 x 841.89 pts\n"
    "Page    2 rot:  90\n"
    "Page    3 size: 595.28 x 841.89 pts\n"
    "Page    3 rot:  0\n"
)


class PdfinfoCallCountTest(unittest.TestCase):
    def test_an_extraction_runs_pdfinfo_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "Sample.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            commands: list[list[str]] = []

            def fake_run(args, **kwargs):
                commands.append([str(part) for part in args])
                return subprocess.CompletedProcess(list(args), 0, PDFINFO_OUTPUT, "")

            def fake_pdftoppm(_pdf, number, prefix, dpi):
                target = prefix.parent / f"{prefix.name}-{number}.png"
                Image.new("RGB", (40, 20), (255, 255, 255)).save(target)
                return [target]

            with (
                mock.patch.object(
                    copisteria.shutil, "which", side_effect=lambda name: f"/poppler/{name}"
                ),
                mock.patch("subprocess.run", side_effect=fake_run),
                mock.patch.object(copisteria, "_run_pdfimages", return_value=[]),
                mock.patch.object(copisteria, "_run_pdftoppm", side_effect=fake_pdftoppm),
            ):
                paths = copisteria.extract_pdf_pages(pdf, root / "pages", page_range="1-2")

            pdfinfo = [command for command in commands if Path(command[0]).name == "pdfinfo"]
            self.assertEqual(len(pdfinfo), 2, pdfinfo)
            self.assertNotIn("-f", pdfinfo[0], "the page count needs no range")
            self.assertIn("-f", pdfinfo[1], "one ranged call answers rotation *and* size")
            self.assertEqual(len(pdfinfo[1]) - len(pdfinfo[0]), 4)  # -f N -l M
            # the rotation and the size from that one call both reached the raster
            self.assertEqual([path.name for path in paths], ["Sample_p01.png", "Sample_p02_r90.png"])
            with Image.open(paths[1]) as rotated:
                self.assertEqual(rotated.size, (20, 40))

    def test_the_public_accessors_still_read_their_own_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "a.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            calls: list[list[str]] = []

            def fake_run(args, **kwargs):
                calls.append([str(part) for part in args])
                return subprocess.CompletedProcess(list(args), 0, PDFINFO_OUTPUT, "")

            with (
                mock.patch.object(
                    copisteria.shutil, "which", side_effect=lambda name: f"/poppler/{name}"
                ),
                mock.patch("subprocess.run", side_effect=fake_run),
            ):
                self.assertEqual(copisteria.pdf_page_rotations(pdf, 1, 3)[2], 90)
                self.assertEqual(copisteria.pdf_page_sizes(pdf, 1, 3)[1], (595.28, 841.89))
            self.assertEqual(len(calls), 2)


# ---------------------------------------------------------------------------
# item 5: the promoted copy reuses the forced render
# ---------------------------------------------------------------------------


class ForcedRenderReuseTest(unittest.TestCase):
    def _work(self, name: str) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name) / name
        work.mkdir(parents=True, exist_ok=True)
        return work

    def test_reuse_needs_the_same_pdf_bytes_and_real_pages(self):
        work = self._work("reuse")
        forced = work / "forced"
        forced.mkdir()
        rendered = forced / "rendered"
        rendered.mkdir()
        (rendered / "source-1.png").write_bytes(b"png")
        pdf = forced / "score.pdf"
        pdf.write_bytes(b"%PDF same")
        delivered = work / "score.pdf"
        shutil.copy2(pdf, delivered)

        self.assertEqual(_reusable_render(forced, pdf, 0, delivered), rendered)
        self.assertIsNone(_reusable_render(forced, pdf, 1, delivered), "a failed render is redone")
        self.assertIsNone(_reusable_render(forced, None, 0, delivered), "no forced pdf, no reuse")

        delivered.write_bytes(b"%PDF different")
        self.assertIsNone(_reusable_render(forced, pdf, 0, delivered), "another PDF must be redrawn")

        delivered.write_bytes(b"%PDF same")
        shutil.rmtree(rendered)
        rendered.mkdir()
        self.assertIsNone(_reusable_render(forced, pdf, 0, delivered), "no pages to copy")

    def test_promoting_the_forced_copy_copies_the_rendered_pages(self):
        work = self._work("promote")
        pages = work / "pages"
        pages.mkdir()
        shutil.copyfile(FIXTURE, pages / "page1.musicxml")
        facts = work / "facts"
        facts.mkdir()
        (facts / "agent-page1.json").write_text(
            json.dumps({"producer": {"name": "agent-visual", "pages": [1]}}),
            encoding="utf-8",
        )
        source = work / "source.pdf"
        source.write_bytes(b"draft")
        outdir = work / "out"
        rendered_into: list[str] = []

        def fake_run(command, cwd):
            if "scorepipe.cli" in command:
                out = Path(command[command.index("-o") + 1])
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("musicxml", encoding="utf-8")
                report_path = Path(command[command.index("--report") + 1])
                if "--truncate-overfull" in command:
                    payload = {
                        "verifier": [],
                        "trace": [
                            {
                                "pass": "truncate_overfull_mscx",
                                "notes": ["m1 staff 1: 4.25->4 beats; remove 0.25"],
                            }
                        ],
                    }
                else:
                    payload = {"verifier": []}
                report_path.write_text(json.dumps(payload), encoding="utf-8")
                Path(command[command.index("--mscz-out") + 1]).write_bytes(b"mscz")
                return 0
            target = Path(command[command.index("-o") + 1])
            target.write_bytes(b"pdf:" + str(target).encode("utf-8"))
            return 0

        def fake_render_pages(pdf, out_pages):
            out_pages = Path(out_pages)
            rendered_into.append(str(out_pages))
            out_pages.mkdir(parents=True, exist_ok=True)
            for old in out_pages.glob("source-*.png"):
                old.unlink()
            (out_pages / "source-1.png").write_bytes(Path(pdf).read_bytes())
            return 1

        with (
            mock.patch.object(review_script, "_pdf_pages", return_value=1),
            mock.patch.object(review_script, "_render_pages", side_effect=fake_render_pages),
            mock.patch.object(review_script, "find_musescore", return_value="musescore"),
            mock.patch.object(review_script, "_run", side_effect=fake_run),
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
                    "--no-mechanical",
                    "--always-forced-truncation",
                    "--no-confidence",
                    "--no-sheets",
                    "--allow-incomplete-delivery",
                ]
            )

        report = json.loads((outdir / "review-report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0, report.get("blockers"))
        self.assertTrue(report["ready"], report.get("blockers"))
        self.assertEqual(report["semantic_authority"], False, "the forced copy became the delivery")
        # source pages + reviewed pages + forced pages, and *not* a fourth rasterisation of the
        # promoted copy
        self.assertEqual(len(rendered_into), 3, rendered_into)
        self.assertEqual(report["rendered_after"], 1)
        self.assertNotIn("render_error", report)
        promoted = (outdir / "rendered" / "source-1.png").read_bytes()
        self.assertEqual(promoted, (outdir / "score.pdf").read_bytes(), "the pages came from the copy")

    def test_copy_rendered_pages_replaces_a_stale_directory(self):
        work = self._work("copy")
        source = work / "forced" / "rendered"
        source.mkdir(parents=True)
        (source / "source-1.png").write_bytes(b"a")
        (source / "source-2.png").write_bytes(b"b")
        target = work / "rendered"
        target.mkdir()
        (target / "source-9.png").write_bytes(b"stale")
        self.assertEqual(_copy_rendered_pages(source, target), 2)
        self.assertEqual(sorted(path.name for path in target.iterdir()), ["source-1.png", "source-2.png"])


# ---------------------------------------------------------------------------
# item 6: the source PDF digest is streamed
# ---------------------------------------------------------------------------


class StreamedPdfDigestTest(unittest.TestCase):
    def test_the_source_pdf_is_never_read_into_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "source.pdf"
            pdf.write_bytes(b"%PDF-1.4 small")
            seen: list[Path] = []

            def fake_sha256(path):
                seen.append(Path(path))
                return "d" * 64

            def forbidden(self, *args, **kwargs):
                raise AssertionError("read_bytes() must not be used for a digest")

            args = mock.Mock()
            args.pdf = str(pdf)
            args.pages = str(root / "pages")
            args.outdir = str(root / "out")
            args.facts_dir = None
            args.accept_verifier = None
            args.accept_reason = None

            hooks = ReviewHooks(pdf_pages=lambda _pdf: None)
            with (
                mock.patch("pathlib.Path.read_bytes", forbidden),
                mock.patch("scorepipe.review.runner.sha256_file", side_effect=fake_sha256),
            ):
                with self.assertRaisesRegex(RuntimeError, "pdfinfo is required"):
                    run_review(
                        args,
                        python="py",
                        musescore=None,
                        root=root,
                        scripts_dir=root,
                        hooks=hooks,
                    )
            self.assertEqual(seen, [pdf.resolve()])


# ---------------------------------------------------------------------------
# item 7: the slot walk lives on Document and rebase uses it
# ---------------------------------------------------------------------------

BACKUP_MEASURE = (
    "<measure>"
    "<note><duration>8</duration></note>"
    "<note><chord/><duration>8</duration></note>"
    "<backup><duration>12</duration></backup>"
    "<note><duration>4</duration></note>"
    "<forward><duration>2</duration></forward>"
    "<note><duration>6</duration></note>"
    "<backup><duration>99</duration></backup>"
    "<note><duration>3</duration></note>"
    "</measure>"
)


class MeasureSlotsMoveTest(unittest.TestCase):
    def test_patch_modules_still_import_a_walk(self):
        from scorepipe.notation_patches.common import _measure_slots

        measure = ElementTree.fromstring(
            "<measure><attributes/><note><duration>4</duration></note>"
            "<forward><duration>2</duration></forward>"
            "<note><chord/><duration>4</duration><staff>2</staff></note></measure>"
        )
        self.assertEqual(_measure_slots(measure), Document(ElementTree.Element("score")).measure_slots(measure))

    def test_shrink_backups_matches_the_manual_block_sum(self):
        expected = self._manual_reference(ElementTree.fromstring(BACKUP_MEASURE))
        measure = ElementTree.fromstring(BACKUP_MEASURE)
        _shrink_backups(Document(ElementTree.Element("score")), measure)
        self.assertEqual([element.text for element in measure.iter("duration")], expected)
        # 12 is a legitimate partial rewind of a 6-tick... no: the block before the first
        # backup advances 8 ticks, so 12 shrinks to 8; the trailing 99 shrinks to 12.
        self.assertEqual(expected, ["8", "8", "8", "4", "2", "6", "12", "3"])

    @staticmethod
    def _manual_reference(measure) -> list[str]:
        """The pre-4c block sum, verbatim, used as the oracle."""
        children = list(measure)
        start = 0
        for index, child in enumerate(children):
            if child.tag != "backup":
                continue
            end = 0
            for item in children[start:index]:
                if item.tag == "note" and item.find("chord") is not None:
                    continue
                if item.tag in ("note", "forward", "rest"):
                    text = item.findtext("duration")
                    if text is not None:
                        end += int(text)
            duration = child.find("duration")
            if duration is not None:
                current = int(duration.text or 0)
                if end < current:
                    duration.text = str(end)
            start = index + 1
        return [child.text for child in measure.iter("duration")]


# ---------------------------------------------------------------------------
# item 8: one runner for external tools, every call with a budget
# ---------------------------------------------------------------------------


class RunToolTest(unittest.TestCase):
    def test_the_budgets_are_named_per_tool(self):
        self.assertEqual(process_module.MUSESCORE_TIMEOUT, 600.0)
        self.assertEqual(process_module.POPPLER_TIMEOUT, 120.0)
        self.assertEqual(process_module.PDFINFO_TIMEOUT, 60.0)
        self.assertEqual(process_module.OMR_TIMEOUT, 3600.0)

    def test_a_timeout_becomes_a_runtime_error_naming_the_tool(self):
        expired = subprocess.TimeoutExpired(cmd=["pdfinfo"], timeout=1.0)
        with mock.patch("subprocess.run", side_effect=expired):
            with self.assertRaisesRegex(RuntimeError, r"pdfinfo timed out after 1s"):
                process_module.run_tool(["pdfinfo", "a.pdf"], timeout=1.0, what="pdfinfo")

    def test_a_binary_that_cannot_start_becomes_a_runtime_error(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError(2, "not found")):
            with self.assertRaisesRegex(RuntimeError, "MuseScore export could not start"):
                process_module.run_tool(["mscore"], timeout=1.0, what="MuseScore export")

    def test_a_real_hung_process_is_killed(self):
        try:
            process_module.run_tool(
                [sys.executable, "-c", "print('alive')"], timeout=30.0, what="spawn probe"
            )
        except RuntimeError as error:  # pragma: no cover - depends on the host
            self.skipTest(f"cannot spawn a subprocess here: {error}")
        with self.assertRaisesRegex(RuntimeError, "timed out after 0.4s"):
            process_module.run_tool(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                timeout=0.4,
                what="sleeping tool",
            )

    def _capture(self, calls: list, *, returncode: int = 0, stdout: str = "", write=None):
        def fake_run(args, **kwargs):
            command = [str(part) for part in args]
            calls.append((command, kwargs))
            if write is not None:
                write(command)
            return subprocess.CompletedProcess(command, returncode, stdout, "")

        return mock.patch("subprocess.run", side_effect=fake_run)

    def _assert_contract(self, kwargs: dict, timeout: float) -> None:
        self.assertEqual(kwargs["timeout"], timeout)
        self.assertIs(kwargs["capture_output"], True)
        self.assertIs(kwargs["text"], True)
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")

    def test_every_converted_call_site_passes_its_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")

            calls: list = []

            def write_mscz(command):
                Path(command[command.index("-o") + 1]).write_bytes(b"mscz")

            with (
                mock.patch.object(mscz_export, "find_musescore", return_value="musescore"),
                self._capture(calls, write=write_mscz),
            ):
                mscz_export.convert(pdf, root / "score.mscz", "musescore")
            self._assert_contract(calls[-1][1], process_module.MUSESCORE_TIMEOUT)

            calls.clear()
            with (
                mock.patch.object(
                    copisteria.shutil, "which", side_effect=lambda name: f"/poppler/{name}"
                ),
                self._capture(calls, stdout="Pages: 2\n"),
            ):
                self.assertEqual(copisteria.pdf_page_count(pdf), 2)
            self._assert_contract(calls[-1][1], process_module.PDFINFO_TIMEOUT)

            calls.clear()
            with (
                mock.patch.object(
                    copisteria.shutil, "which", side_effect=lambda name: f"/poppler/{name}"
                ),
                self._capture(calls),
            ):
                self.assertEqual(copisteria._run_pdfimages(pdf, 1, root / "page"), [])
            self._assert_contract(calls[-1][1], process_module.POPPLER_TIMEOUT)

            calls.clear()

            def write_png(command):
                Path(command[-1] + "-1.png").write_bytes(b"png")

            with (
                mock.patch.object(
                    copisteria.shutil, "which", side_effect=lambda name: f"/poppler/{name}"
                ),
                self._capture(calls, write=write_png),
            ):
                self.assertEqual(len(copisteria._run_pdftoppm(pdf, 1, root / "page", 300)), 1)
            self._assert_contract(calls[-1][1], process_module.POPPLER_TIMEOUT)

            calls.clear()
            with self._capture(calls):
                copisteria.check_copisteria_import("omr-py")
            self._assert_contract(calls[-1][1], process_module.ENV_PROBE_TIMEOUT)

            calls.clear()
            with (
                mock.patch.object(
                    copisteria.shutil, "which", side_effect=lambda name: f"/poppler/{name}"
                ),
                self._capture(calls, stdout=PDFINFO_OUTPUT),
            ):
                copisteria.pdf_page_layout(pdf, 1, 1)
            self._assert_contract(calls[-1][1], process_module.PDFINFO_TIMEOUT)

    def test_the_omr_run_keeps_its_hour_and_its_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "copisteria"
            repo.mkdir()
            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            calls: list = []

            def write_page(command):
                raw_dir = Path(command[command.index("--out") + 1])
                raw_dir.mkdir(parents=True, exist_ok=True)
                (raw_dir / "score_p01.musicxml").write_text("<score-partwise/>", encoding="utf-8")

            with (
                mock.patch.object(copisteria, "check_copisteria_import"),
                mock.patch.object(
                    copisteria,
                    "extract_pdf_pages",
                    side_effect=lambda *_a, **_k: [root / "page.png"],
                ),
                self._capture(calls, write=write_page),
            ):
                copisteria.run_copisteria(pdf, root / "work", omr_python="omr-py", repo=repo)
            _command, kwargs = calls[-1]
            self.assertEqual(kwargs["timeout"], process_module.OMR_TIMEOUT)
            self.assertEqual(Path(kwargs["cwd"]), repo.resolve())

    def test_the_fact_producers_and_vector_probes_pass_their_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "a.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            calls: list = []
            with self._capture(calls, stdout="<html><body></body></html>"):
                pdf_producer.extract_words(pdf, "pdftotext")
            self._assert_contract(calls[-1][1], process_module.POPPLER_TIMEOUT)

            calls.clear()
            with self._capture(calls, stdout="<html><body></body></html>"):
                vector_spans.page_bbox(pdf, 1, pdftotext="pdftotext")
            self._assert_contract(calls[-1][1], vector_spans.PROBE_TIMEOUT)

            calls.clear()

            def write_svg(command):
                Path(command[-1] + ".svg").write_text("<svg/>", encoding="utf-8")

            with self._capture(calls, write=write_svg):
                vector_spans.page_svg(pdf, 1, pdftocairo="pdftocairo")
            self._assert_contract(calls[-1][1], vector_spans.PROBE_TIMEOUT)


# ---------------------------------------------------------------------------
# item 9: Pillow handles are released by a context manager, even on failure
# ---------------------------------------------------------------------------


class _ImageHandles:
    """Patch ``PIL.Image.open`` so every handle it hands out can be inspected."""

    def __init__(self):
        self.opened: list = []
        self._real = Image.open

    def __call__(self, *args, **kwargs):
        image = self._real(*args, **kwargs)
        self.opened.append(image)
        return image


class ImageHandleTest(unittest.TestCase):
    def _assert_closed_even_when_the_work_fails(self, call):
        """A *failing* convert is the case that distinguishes ``with`` from a bare open.

        Loading the pixels releases the file pointer as a side effect, so a successful
        ``Image.open(path).convert(...)`` looks closed even without a context manager; when the
        work inside raises, only the ``with`` block still closes it.
        """
        handles = _ImageHandles()

        def exploding_convert(self, *args, **kwargs):
            raise RuntimeError("boom")

        with (
            mock.patch.object(Image, "open", side_effect=handles),
            mock.patch.object(Image.Image, "convert", exploding_convert),
        ):
            with self.assertRaises(RuntimeError):
                call()
        self.assertTrue(handles.opened, "the call must have opened a page image")
        for image in handles.opened:
            self.assertIsNone(image.fp, "the file handle must be closed by the with-block")

    def test_bbox_probe_helpers_close_their_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "page.png"
            Image.new("RGB", (120, 90), (255, 255, 255)).save(page)
            dets = root / "page.dets.json"
            dets.write_text(
                json.dumps([{"cls": "note", "xyxy": [10, 10, 30, 30], "conf": 0.9}]),
                encoding="utf-8",
            )
            calls = {
                "crop_page": lambda: bbox_probe.crop_page(page, [0, 0, 60, 60]),
                "render_grid": lambda: bbox_probe.render_grid(page),
                "scan_ink_columns": lambda: bbox_probe.scan_ink_columns(page, [0, 0, 90, 60]),
                "ink_bbox": lambda: bbox_probe.ink_bbox(page, [0, 0, 90, 60]),
                "annotate_page": lambda: bbox_probe.annotate_page(page, dets),
                "check_bbox_alignment": lambda: bbox_probe.check_bbox_alignment(
                    [("mark", {"page": 1, "bbox": [0, 0, 60, 60]})],
                    page_images={1: page},
                ),
            }
            for name, call in calls.items():
                with self.subTest(helper=name):
                    self._assert_closed_even_when_the_work_fails(call)

    def test_confidence_pages_close_their_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "sheet-1.png"
            Image.new("RGB", (200, 120), (255, 255, 255)).save(page)
            rendered = root / "render-1.png"
            Image.new("RGB", (100, 120), (255, 255, 255)).save(rendered)
            reading = root / "sheet-1.reading.json"
            reading.write_text(
                json.dumps(
                    {
                        "tokens": {"1": {"real": {"p": 0.5}}},
                        "changes": [{"sym": 1, "box": [5, 5, 25, 25]}],
                    }
                ),
                encoding="utf-8",
            )
            job = confidence.PageJob(stem="sheet-1", reading=reading, page=page, rendered=rendered)
            out = root / "out"
            self._assert_closed_even_when_the_work_fails(
                lambda: confidence.build_page(job, out, top=1, crops=0)
            )
            annotated = Image.new("RGB", (200, 120), (255, 255, 255))
            self._assert_closed_even_when_the_work_fails(
                lambda: confidence.paint._compose(rendered, annotated)
            )

    def test_proof_sheet_pages_close_their_handle(self):
        from PIL import ImageDraw

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scan = root / "p1.png"
            image = Image.new("RGB", (700, 260), (255, 255, 255))
            draw = ImageDraw.Draw(image)
            for line in range(5):
                draw.line((30, 40 + line * 9, 670, 40 + line * 9), fill=(0, 0, 0), width=2)
            for x in (40, 300, 620):
                draw.line((x, 40, x, 76), fill=(0, 0, 0), width=3)
            image.save(scan)
            reading = root / "p1.reading.json"
            reading.write_text(
                json.dumps({"tokens": {"1": {"real": {"p": 0.5}}}, "changes": []}),
                encoding="utf-8",
            )
            musicxml = root / "p1.musicxml"
            musicxml.write_text(
                '<score-partwise><part-list><score-part id="P1"><part-name>t</part-name>'
                '</score-part></part-list><part id="P1">'
                '<measure number="1"><note/></measure><measure number="2"><note/></measure>'
                "</part></score-partwise>",
                encoding="utf-8",
            )
            sheet_page = proof_sheet.SheetPage(
                stem="p1", scan=scan, musicxml=musicxml, reading=reading
            )
            self._assert_closed_even_when_the_work_fails(
                lambda: proof_sheet.analyze_page(sheet_page)
            )

            analysis = proof_sheet.analyze_page(sheet_page)
            panel = root / "panel.png"
            Image.new("RGB", (400, 200), (255, 255, 255)).save(panel)
            prerendered = {
                "render_mode": "score-mscz",
                "source_path": str(musicxml),
                "png_pages": [panel],
                "svg_pages": [],
                "delivered_measures": 2,
            }
            self._assert_closed_even_when_the_work_fails(
                lambda: proof_sheet.build_sheet(
                    sheet_page,
                    analysis,
                    root / "out",
                    musescore=None,
                    width=420,
                    prerendered=prerendered,
                )
            )


    def test_sheet_pdf_images_close_their_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages = []
            for index in (1, 2):
                path = root / f"compare-{index}.png"
                Image.new("RGB", (80, 60), (255, 255, 255)).save(path)
                pages.append(path)
            self._assert_closed_even_when_the_work_fails(
                lambda: write_sheet_pdf(pages, root / "sheets.pdf")
            )


# ---------------------------------------------------------------------------
# item 10: the SVG barline matcher does not depend on attribute order
# ---------------------------------------------------------------------------


class SvgBarLineTest(unittest.TestCase):
    def _svg(self, *lines: str) -> str:
        return '<svg xmlns="http://www.w3.org/2000/svg">\n' + "\n".join(lines) + "\n</svg>"

    def test_points_before_class_still_match(self):
        from scorepipe.proof_sheet.models import SVG_BARLINE

        svg = self._svg(
            '<polyline fill="none" points="100,100 100,350" class="BarLine" />',
            "<polyline class='BarLine' stroke-width=\"0.5\" points=\"300,100 300,350\"/>",
            '<polyline points="500,100 500,350" class="BarLine stem"/>',
        )
        self.assertEqual(
            SVG_BARLINE.findall(svg), ["100,100 100,350", "300,100 300,350", "500,100 500,350"]
        )

    def test_other_polylines_are_ignored(self):
        from scorepipe.proof_sheet.models import SVG_BARLINE

        svg = self._svg(
            '<polyline class="StaffLines" points="0,0 10,0"/>',
            '<polyline class="BarLine" points="10,0 10,50"/>',
        )
        self.assertEqual(SVG_BARLINE.findall(svg), ["10,0 10,50"])

    def test_the_real_export_order_still_works(self):
        from scorepipe.proof_sheet.models import SVG_BARLINE

        svg = self._svg(
            '<polyline class="BarLine" fill="none" points="100,100 100,350" />',
            '<polyline class="BarLine" fill="none" points="300,340 300,470" />',
        )
        self.assertEqual(len(SVG_BARLINE.findall(svg)), 2)


def _capture_subprocess(calls: list, *, stdout: str = "", returncode: int = 0, write=None):
    """Patch ``subprocess.run`` and record every ``(argv, kwargs)`` pair."""

    def fake_run(args, **kwargs):
        command = [str(part) for part in args]
        calls.append((command, kwargs))
        if write is not None:
            write(command)
        return subprocess.CompletedProcess(command, returncode, stdout, "")

    return mock.patch("subprocess.run", side_effect=fake_run)


class BudgetTableTest(unittest.TestCase):
    """The one place that decides how long a child of unknown kind may take."""

    def test_the_budget_follows_the_documented_table(self):
        self.assertEqual(
            process_module.budget_for(
                ["C:/Program Files/MuseScore 4/bin/MuseScore4.exe", "-f"], default=1.0
            ),
            process_module.MUSESCORE_TIMEOUT,
        )
        self.assertEqual(
            process_module.budget_for([sys.executable, "-m", "scorepipe.cli", "pages"], default=1.0),
            process_module.ENV_PROBE_TIMEOUT,
        )
        self.assertEqual(
            process_module.budget_for([sys.executable, "/repo/scripts/review_sheet.py"], default=1.0),
            process_module.MUSESCORE_TIMEOUT,
        )
        self.assertEqual(
            process_module.budget_for(["omr-wrapper", "{pdf}"], default=process_module.OMR_TIMEOUT),
            process_module.OMR_TIMEOUT,
        )
        self.assertEqual(process_module.budget_for([], default=7.0), 7.0)

    def test_the_label_names_the_child(self):
        self.assertEqual(
            process_module.command_label([sys.executable, "-m", "scorepipe.cli"]), "scorepipe.cli"
        )
        self.assertEqual(
            process_module.command_label([sys.executable, "/repo/scripts/review_sheet.py"]),
            "review_sheet.py",
        )
        self.assertEqual(
            process_module.command_label(["/ms/MuseScore4.exe", "-f"]), "MuseScore4.exe"
        )


class OperatorScriptBudgetTest(unittest.TestCase):
    """Every child the operator scripts launch now carries a wall-clock budget."""

    def _assert_contract(self, kwargs: dict, timeout: float) -> None:
        self.assertEqual(kwargs["timeout"], timeout)
        self.assertIs(kwargs["capture_output"], True)
        self.assertIs(kwargs["text"], True)
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")

    def test_proof_sheet_render_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "page.musicxml"
            source.write_text("<score-partwise/>", encoding="utf-8")
            target = root / "page.pdf"
            calls: list = []
            with _capture_subprocess(calls, write=lambda command: target.write_bytes(b"pdf")):
                render_module._run_musescore(source, "musescore", root, target, tall=False)
            self._assert_contract(calls[-1][1], process_module.MUSESCORE_TIMEOUT)

            def fake_musescore(_musicxml, _musescore, _out_dir, pdf, *, tall):
                Path(pdf).write_bytes(b"pdf")
                return subprocess.CompletedProcess(["musescore"], 0, "", "")

            calls.clear()
            with (
                mock.patch.object(render_module, "_run_musescore", side_effect=fake_musescore),
                mock.patch.object(render_module.shutil, "which", return_value="/poppler/pdftoppm"),
                _capture_subprocess(
                    calls, write=lambda command: Path(command[-1] + "-1.png").write_bytes(b"png")
                ),
            ):
                pages = render_module._render(source, "musescore", root, tall=False)
            self.assertEqual(len(pages), 1)
            self._assert_contract(calls[-1][1], process_module.POPPLER_TIMEOUT)

    def test_review_helper_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls: list = []
            with _capture_subprocess(calls):
                self.assertEqual(
                    review_helpers._run([sys.executable, "-m", "scorepipe.cli", "pages"], root), 0
                )
                review_helpers._run([str(root / "MuseScore4.exe"), "-f", "-o", "a", "b"], root)
                review_helpers._run([sys.executable, str(root / "review_sheet.py")], root)
            self.assertEqual(
                [kwargs["timeout"] for _command, kwargs in calls],
                [
                    process_module.ENV_PROBE_TIMEOUT,
                    process_module.MUSESCORE_TIMEOUT,
                    process_module.MUSESCORE_TIMEOUT,
                ],
            )
            self.assertEqual([kwargs["cwd"] for _command, kwargs in calls], [str(root)] * 3)

            pdf = root / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            outdir = root / "pages"
            calls.clear()
            with (
                mock.patch.object(review_helpers.shutil, "which", return_value="/poppler/pdftoppm"),
                _capture_subprocess(
                    calls, write=lambda command: (outdir / "source-1.png").write_bytes(b"png")
                ),
            ):
                self.assertEqual(review_helpers._render_pages(pdf, outdir), 1)
            self._assert_contract(calls[-1][1], process_module.POPPLER_TIMEOUT)

    def test_agent_facts_page_raster(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "source.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            outdir = root / "images"
            calls: list = []
            with (
                mock.patch.object(agent_facts_script.shutil, "which", return_value="/poppler/pdftoppm"),
                _capture_subprocess(
                    calls, write=lambda command: (outdir / "page-1.png").write_bytes(b"png")
                ),
            ):
                self.assertEqual(len(agent_facts_script._render(pdf, outdir, 150)), 1)
            self._assert_contract(calls[-1][1], process_module.POPPLER_TIMEOUT)

    def test_convert_script_sites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls: list = []
            with _capture_subprocess(calls):
                convert_script._run([sys.executable, "-m", "scorepipe.cli", "pages"], root, tolerate=True)
                convert_script._run([str(root / "MuseScore4.exe"), "-f"], root, tolerate=True)
                convert_script._run(["omr-wrapper", "{pdf}"], root, tolerate=True)
            self.assertEqual(
                [kwargs["timeout"] for _command, kwargs in calls],
                [
                    process_module.ENV_PROBE_TIMEOUT,
                    process_module.MUSESCORE_TIMEOUT,
                    process_module.OMR_TIMEOUT,
                ],
            )

            pdf = root / "source.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            calls.clear()
            with (
                mock.patch("shutil.which", return_value="/poppler/pdfinfo"),
                _capture_subprocess(calls, stdout="Pages:          2\n"),
            ):
                self.assertEqual(convert_script._pdf_pages(pdf), 2)
            self._assert_contract(calls[-1][1], process_module.PDFINFO_TIMEOUT)
            with (
                mock.patch("shutil.which", return_value="/poppler/pdfinfo"),
                _capture_subprocess(calls, returncode=1, stdout="broken PDF"),
            ):
                with self.assertRaisesRegex(RuntimeError, "pdfinfo failed: broken PDF"):
                    convert_script._pdf_pages(pdf)

    def test_preflight_probe_keeps_its_failed_check_contract(self):
        calls: list = []
        with _capture_subprocess(calls, stdout="ok\n"):
            self.assertEqual(preflight_script._run("py", "print(1)"), (True, "ok"))
        self._assert_contract(calls[-1][1], process_module.ENV_PROBE_TIMEOUT)

        expired = subprocess.TimeoutExpired(cmd=["py"], timeout=1.0)
        with mock.patch("subprocess.run", side_effect=expired):
            ok, detail = preflight_script._run("py", "print(1)")
        self.assertFalse(ok, "a hung probe is a failed check, not a crash")
        self.assertIn("timed out after 300s", detail)

    def test_a_non_zero_exit_is_still_the_callers_decision(self):
        calls: list = []
        with _capture_subprocess(calls, returncode=3, stdout="boom\n"):
            self.assertEqual(review_helpers._run([sys.executable, "-m", "scorepipe.cli"], Path()), 3)
            self.assertEqual(
                convert_script._run(["omr-wrapper"], Path(), tolerate=True)[0], 3
            )
            with self.assertRaisesRegex(RuntimeError, r"command failed \(3\)"):
                convert_script._run(["omr-wrapper"], Path())


class DisplayIrInvalidationTest(unittest.TestCase):
    def test_the_display_ir_answers_the_invalidation_protocol(self):
        doc = MsxcDocument(ElementTree.fromstring("<museScore><Score/></museScore>"))
        doc.invalidate()  # documented no-op: the display IR derives no state
        report = run_phase(doc, [], Context(), Phase.DISPLAY, max_rounds=2)
        self.assertTrue(report.stable)

    def test_run_phase_invalidates_once_per_pass(self):
        doc = _synthetic_score(2)
        calls: list = []
        real = Document.invalidate

        def counting(self):
            calls.append(1)
            return real(self)

        with mock.patch.object(Document, "invalidate", counting):
            run_phase(
                doc,
                [_CountingPass("one"), _CountingPass("two")],
                Context(),
                Phase.STRUCTURAL,
                max_rounds=4,
            )
        self.assertEqual(len(calls), 2, "both passes of the single stable round")


if __name__ == "__main__":
    unittest.main()
