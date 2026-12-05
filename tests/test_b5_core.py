"""Batch 5-core: the staff-offset cache, the trusted pass counter, and unreadable inputs.

Every performance claim is proven by counting calls, never by timing -- the hot spots this batch
removes are "the same scan repeated per note" and "the same serialisation repeated per pass", and
a count is the only assertion that cannot flake on a loaded machine.
"""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from scorepipe.cli import main as cli_main
from scorepipe.core import document as document_module
from scorepipe.core.document import Document
from scorepipe.core.mscz import MsczArchive
from scorepipe.core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from scorepipe.core.pipeline import run_phase

CORPUS = Path(__file__).parent / "corpus" / "lieder" / "gute_nacht" / "ground_truth.musicxml"

#: Three parts spanning 1, 2 and 3 staves: the offsets are 0, 1 and 3, the global staff ids 1..6.
TRIPART = """<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Voice</part-name></score-part>
    <score-part id="P2"><part-name>Piano</part-name></score-part>
    <score-part id="P3"><part-name>Organ</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice></note>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice></note>
    </measure>
    <measure number="2">
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice></note>
    </measure>
  </part>
  <part id="P2">
    <measure number="1">
      <attributes><divisions>4</divisions><staves>2</staves>
        <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>G</step><octave>3</octave></pitch><duration>8</duration>
        <voice>1</voice><staff>1</staff></note>
      <note><pitch><step>A</step><octave>3</octave></pitch><duration>8</duration>
        <voice>1</voice><staff>1</staff></note>
      <backup><duration>16</duration></backup>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration>
        <voice>2</voice><staff>2</staff></note>
    </measure>
    <measure number="2">
      <note><pitch><step>B</step><octave>3</octave></pitch><duration>8</duration>
        <voice>1</voice><staff>1</staff></note>
      <note><pitch><step>D</step><octave>3</octave></pitch><duration>8</duration>
        <voice>1</voice><staff>2</staff></note>
    </measure>
  </part>
  <part id="P3">
    <measure number="1">
      <attributes><divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration>
        <voice>1</voice><staff>1</staff></note>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>4</duration>
        <voice>1</voice><staff>2</staff></note>
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>4</duration>
        <voice>1</voice><staff>3</staff></note>
      <note><pitch><step>B</step><octave>4</octave></pitch><duration>4</duration>
        <voice>1</voice><staff>3</staff></note>
    </measure>
  </part>
</score-partwise>
"""


def _tripart() -> Document:
    return Document(ElementTree.fromstring(TRIPART))


# ---------------------------------------------------------------------------
# reference implementations: the pre-5 code, inlined, for differential tests
# ---------------------------------------------------------------------------


def _reference_staff_count(part) -> int:
    """``Document.staff_count`` as it was: scan the part, every time it is asked."""
    count = 1
    for attributes in part.iter("attributes"):
        text = attributes.findtext("staves")
        if text and text.strip().isdigit():
            count = max(count, int(text.strip()))
    for staff in part.iter("staff"):
        text = (staff.text or "").strip()
        if text.isdigit():
            count = max(count, int(text))
    return count


def _reference_offsets(doc: Document) -> dict[str, int]:
    """``part_staff_offsets`` as it was: re-scan every part on every call."""
    offsets: dict[str, int] = {}
    running = 0
    for part_id, part in doc.iter_parts():
        offsets[part_id] = running
        running += _reference_staff_count(part)
    return offsets


def _reference_global_staff_id(doc: Document, part_id: str, local_staff: str) -> str:
    """The pre-5 spelling: rescan the whole score on every single call."""
    offset = _reference_offsets(doc).get(part_id, 0)
    return _reference_id_from(offset, local_staff)


def _reference_id_from(offset: int, local_staff: str) -> str:
    staff_num = int(local_staff) if str(local_staff).isdigit() else 1
    return str(offset + staff_num)


# ---------------------------------------------------------------------------
# item 1: the offset table lives on the per-part cache
# ---------------------------------------------------------------------------


class StaffOffsetCacheTest(unittest.TestCase):
    def test_the_offsets_match_the_per_call_rescan(self):
        doc = _tripart()
        self.assertEqual(doc.part_staff_offsets(), _reference_offsets(doc))
        for part_id, _part, _number, measure in doc.iter_part_measures():
            for note in measure.iter("note"):
                local = note.findtext("staff") or "1"
                # both sides are the old code path: the table rescans, this call rescans again
                self.assertEqual(
                    doc.global_staff_id(part_id, local),
                    _reference_global_staff_id(doc, part_id, local),
                )

    def test_the_corpus_offsets_match_the_per_call_rescan(self):
        doc = Document.load(CORPUS)
        reference = _reference_offsets(doc)  # the old logic, one full rescan
        self.assertEqual(doc.part_staff_offsets(), reference)
        compared = 0
        for part_id, _part, _number, measure in doc.iter_part_measures():
            for note in measure.iter("note"):
                local = note.findtext("staff") or "1"
                self.assertEqual(
                    doc.global_staff_id(part_id, local),
                    _reference_id_from(reference.get(part_id, 0), local),
                )
                compared += 1
        self.assertGreater(compared, 2000)

    def test_the_corpus_offsets_are_the_two_part_map(self):
        doc = Document.load(CORPUS)
        self.assertGreater(len(doc.measures()), 100)
        self.assertEqual(doc.part_staff_offsets(), {"P1": 0, "P2": 1})
        self.assertEqual(doc.global_staff_id("P2", "2"), "3", "the piano's lower staff is global 3")

    def test_every_note_query_scans_the_staves_once_per_part(self):
        doc = _tripart()
        scanned: list = []
        real = document_module._staff_count

        def counting(part):
            scanned.append(part)
            return real(part)

        with mock.patch.object(document_module, "_staff_count", counting):
            # divisions/meter never need the staff count, so building those timelines scans nothing
            for _part_id, part in doc.iter_parts():
                for measure in doc.part_measures(part):
                    doc.effective_divisions(measure, part)
                    doc.effective_time_signature(measure, part)
            self.assertEqual(scanned, [])
            queried = [
                doc.global_staff_id(part_id, note.findtext("staff") or "1")
                for part_id, _part, _number, measure in doc.iter_part_measures()
                for note in measure.iter("note")
            ]

        self.assertGreater(len(queried), 10, "the fixture must ask many times to prove anything")
        self.assertEqual(len(scanned), 3, "one <staff> scan per part, not one per note")

    def test_a_new_staff_is_picked_up_after_invalidate(self):
        doc = _tripart()
        self.assertEqual(doc.part_staff_offsets(), {"P1": 0, "P2": 1, "P3": 3})
        first_note = doc.part_by_id("P1").findall(".//note")[0]
        ElementTree.SubElement(first_note, "staff").text = "2"
        self.assertEqual(
            doc.part_staff_offsets(),
            {"P1": 0, "P2": 1, "P3": 3},
            "the table is a cache: without invalidate() it cannot see the new staff",
        )
        doc.invalidate()
        self.assertEqual(
            doc.part_staff_offsets(),
            {"P1": 0, "P2": 2, "P3": 4},
            "every later part shifts by the staff P1 gained",
        )
        self.assertEqual(doc.global_staff_id("P2", "1"), "3")

    def test_a_part_the_table_never_saw_offsets_itself(self):
        doc = _tripart()
        self.assertEqual(doc.part_staff_offsets(), {"P1": 0, "P2": 1, "P3": 3})
        doc.root.append(
            ElementTree.fromstring(
                '<part id="P4"><measure number="1">'
                "<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration>"
                "<voice>1</voice></note></measure></part>"
            )
        )
        self.assertEqual(
            doc.part_staff_offsets(),
            {"P1": 0, "P2": 1, "P3": 3, "P4": 6},
            "a new part rebuilds the table once, like _owning_part does for a new measure",
        )
        self.assertEqual(doc.global_staff_id("P4", "1"), "7")

    def test_invalidate_drops_the_table_with_the_timelines(self):
        doc = _tripart()
        doc.part_staff_offsets()
        self.assertIsNotNone(doc._staff_offsets)
        doc.invalidate()
        self.assertIsNone(doc._staff_offsets)
        self.assertIsNone(doc._timelines.get(doc.part))


# ---------------------------------------------------------------------------
# item 2: run_phase trusts the pass counter, so the trace hashes are carried
# ---------------------------------------------------------------------------


class _OncePass:
    """A mechanical pass that edits the tree on its first run and reports nothing after."""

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
        action, self.action = self.action, None
        if action is None:
            return PassResult()
        return action(doc)


def _rename(measure_index: int, number: str):
    def action(document: Document) -> PassResult:
        document.measures()[measure_index].set("number", number)
        return PassResult(changed=1)

    return action


class TrustedPassCounterTest(unittest.TestCase):
    def test_trace_hashes_are_carried_from_one_pass_to_the_next(self):
        doc = _tripart()
        trace: list = []
        run_phase(
            doc,
            [_OncePass("first", _rename(0, "1b")), _OncePass("second", _rename(1, "2b"))],
            Context(),
            Phase.STRUCTURAL,
            max_rounds=1,
            trace=trace,
        )
        self.assertEqual([entry.pass_name for entry in trace], ["first", "second"])
        self.assertEqual(trace[0].hash_after, trace[1].hash_before, "the carried hash")
        self.assertNotEqual(trace[0].hash_before, trace[0].hash_after)

    def test_a_quiet_round_serialises_the_score_once(self):
        doc = _tripart()
        hashes = 0
        real = Document.state_hash

        def counting(self):
            nonlocal hashes
            hashes += 1
            return real(self)

        with mock.patch.object(Document, "state_hash", counting):
            report = run_phase(
                doc,
                [_OncePass("one", _rename(0, "1b")), _OncePass("two", _rename(1, "2b"))],
                Context(),
                Phase.STRUCTURAL,
                max_rounds=4,
            )
        # round 1: round-start + one hash per pass that reported a change (1 + 2); round 2 is
        # stable and re-hashes nothing at all.
        self.assertEqual(report.rounds, 2)
        self.assertTrue(report.stable)
        self.assertEqual(hashes, 3)


# ---------------------------------------------------------------------------
# item 3: an unreadable score is one stderr line and exit 1, not a traceback
# ---------------------------------------------------------------------------

TRUNCATED = '<?xml version="1.0"?><score-partwise><part-list><score-part id="P1">'


class UnreadableInputTest(unittest.TestCase):
    def _work(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _run_cli(self, path: Path) -> tuple[int, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = cli_main([str(path)])
        return code, stderr.getvalue()

    def test_a_truncated_musicxml_is_reported_not_raised(self):
        source = self._work() / "truncated.musicxml"
        source.write_text(TRUNCATED, encoding="utf-8")
        code, message = self._run_cli(source)
        self.assertEqual(code, 1)
        self.assertIn("cannot read", message)
        self.assertIn(str(source), message)
        self.assertIn("not a valid XML/MuseScore file", message)
        self.assertNotIn("Traceback", message)
        # the library still raises: only the CLI converts the parser error
        with self.assertRaises(ElementTree.ParseError):
            Document.load(source)

    def test_an_mscz_that_is_not_a_zip_is_reported_not_raised(self):
        source = self._work() / "fake.mscz"
        source.write_bytes(b"this is not a zip container")
        code, message = self._run_cli(source)
        self.assertEqual(code, 1)
        self.assertIn("cannot read", message)
        self.assertIn(str(source), message)
        self.assertIn("not a valid XML/MuseScore file", message)
        self.assertNotIn("Traceback", message)
        with self.assertRaises(zipfile.BadZipFile):
            MsczArchive.open(source)

    def test_a_truncated_page_in_a_directory_is_reported_too(self):
        pages = self._work() / "pages"
        pages.mkdir()
        (pages / "page1.musicxml").write_text(TRUNCATED, encoding="utf-8")
        code, message = self._run_cli(pages)
        self.assertEqual(code, 1)
        self.assertIn("cannot read", message)
        self.assertNotIn("Traceback", message)


class CompoundMeterTest(unittest.TestCase):
    """``<beats>3+2</beats>`` is legal MusicXML; it must not decide the fate of the whole run.

    The per-part timeline asks for the metre of every measure, so a single ``float("3+2")``
    ``ValueError`` used to end the process before any verifier could report anything.
    """

    XML = """<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <time><beats>3 + 2</beats><beat-type>8</beat-type></time>
      </attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration>
        <voice>1</voice><type>quarter</type></note>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>6</duration>
        <voice>1</voice><type>quarter</type><dot/></note>
    </measure>
  </part>
</score-partwise>"""

    def test_an_additive_metre_is_read_as_its_sum(self):
        from scorepipe.core.invariants import measure_lengths

        doc = Document(ElementTree.fromstring(self.XML))
        measure = doc.measures()[0]
        self.assertEqual(doc.time_signature(measure), (5.0, 8.0))
        self.assertEqual(doc.effective_time_signature(measure), (5.0, 8.0))
        # 5/8 is 2.5 quarters: a verifier must agree the bar is neither overfull nor short.
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_a_metre_the_parser_cannot_read_falls_back_instead_of_raising(self):
        broken = self.XML.replace("<beats>3 + 2</beats>", "<beats>allegro</beats>")
        doc = Document(ElementTree.fromstring(broken))
        measure = doc.measures()[0]
        self.assertIsNone(doc.time_signature(measure))
        self.assertEqual(doc.effective_time_signature(measure), (4.0, 4.0))


if __name__ == "__main__":
    unittest.main()
