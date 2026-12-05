from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import direction_conflicts, measure_lengths
from scorepipe.core.pass_base import Context
from scorepipe.core.pairing import Endpoint, pair_endpoints
from scorepipe.core.pipeline import run_pipeline
from scorepipe.loader import load_pages, merge_pages
from scorepipe.notation_patches import apply_patches, verify_patches
from scorepipe.passes import STRUCTURAL_PASSES
from scorepipe.passes.page_restore import _direction_entries, _musical_order, _slur_signature

PAGES = Path(__file__).parent / "fixtures" / "pages_restore"


def run() -> tuple:
    merged = load_pages(PAGES)
    ctx = Context(pages=merged)
    report = run_pipeline(merged.document, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
    return merged.document, ctx, report


class PageRunLeavesForeignArticulationsAloneTest(unittest.TestCase):
    """A page run rebuilds the slur set from the pages; it must not delete what it cannot replace."""

    XML = """<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1"><measure number="1">
    <attributes><divisions>4</divisions>
      <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
    <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration>
      <tie type="start"/><notations><tied type="start"/></notations>
      <voice>1</voice><type>quarter</type><staff>1</staff></note>
    <note><pitch><step>D</step><octave>4</octave></pitch><duration>4</duration>
      <voice>1</voice><type>quarter</type><staff>1</staff></note>
    <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration>
      <tie type="stop"/><notations><tied type="stop"/></notations>
      <voice>1</voice><type>quarter</type><staff>1</staff></note>
    <note><pitch><step>E</step><octave>4</octave></pitch><duration>4</duration>
      <voice>1</voice><type>quarter</type><staff>1</staff></note>
  </measure></part>
</score-partwise>
"""

    def test_a_dubious_tie_is_left_for_review_instead_of_being_deleted_with_its_slur(self):
        """``reconcile_tie_slurs`` used to turn this tie into a slur; page restoration then cleared
        its slurs (the page has none here), so the round ended with neither articulation and the
        pipeline still reported a stable fixpoint."""
        with tempfile.TemporaryDirectory() as tmp:
            pages = Path(tmp) / "pages"
            pages.mkdir()
            (pages / "page1.musicxml").write_text(self.XML, encoding="utf-8")
            merged = load_pages(pages)
            context = Context(pages=merged)
            report = run_pipeline(
                merged.document, context, structural=STRUCTURAL_PASSES, verifiers=[]
            )

        doc = merged.document
        self.assertTrue(all(phase.stable for phase in report.phases))
        ties = [tie.get("type") for tie in doc.root.iter("tie")]
        self.assertIn("start", ties, "the tie disappeared")
        self.assertIn("stop", ties, "the tie disappeared")
        self.assertEqual(
            list(doc.root.iter("slur")), [], "a slur was invented that page restoration cannot keep"
        )


class PageRestoreTest(unittest.TestCase):
    def test_tie_crosses_the_page_boundary(self):
        doc, _ctx, _report = run()
        second = doc.measures()[1]
        third = doc.measures()[2]
        start = next(n for n in second.iter("note") if n.findtext("pitch/step") == "C")
        stop = next(n for n in third.iter("note") if n.findtext("pitch/step") == "C")
        self.assertTrue(any(tie.get("type") == "start" for tie in start.findall("tie")))
        self.assertTrue(any(tie.get("type") == "stop" for tie in stop.findall("tie")))

    def test_slur_duplicating_a_tie_is_removed(self):
        doc, _ctx, _report = run()
        slurs = [(slur.get("type"), slur.get("number")) for slur in doc.root.iter("slur")]
        self.assertNotIn(("start", "1"), slurs)
        self.assertNotIn(("stop", "1"), slurs)
        third = doc.measures()[2]
        start = next(note for note in doc.measures()[1].iter("note") if note.findtext("pitch/step") == "C")
        stop = next(note for note in third.iter("note") if note.findtext("pitch/step") == "C")
        self.assertTrue(any(tie.get("type") == "start" for tie in start.findall("tie")))
        self.assertTrue(any(tie.get("type") == "stop" for tie in stop.findall("tie")))

    def test_a_slur_may_end_on_a_tied_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><rest/><duration>12</duration><voice>1</voice></note>'
                '<note><pitch><step>G</step><octave>5</octave></pitch><duration>4</duration>'
                '<voice>1</voice><notations><slur type="start" number="1"/></notations></note></measure>'
                '<measure number="2"><attributes><divisions>4</divisions></attributes>'
                '<note><pitch><step>E</step><octave>5</octave></pitch><duration>8</duration>'
                '<tie type="start"/><voice>1</voice><notations><tied type="start"/></notations></note>'
                '<note><pitch><step>E</step><octave>5</octave></pitch><duration>8</duration>'
                '<tie type="stop"/><voice>1</voice>'
                '<notations><tied type="stop"/><slur type="stop" number="1"/></notations></note></measure>'
                "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
        starts = []
        stops = []
        for _number, measure in merged.document.iter_measures():
            for event in merged.document.events(measure):
                for slur in event.element.findall("notations/slur"):
                    text = event.element.findtext("pitch/step")
                    if slur.get("type") == "start":
                        starts.append(text)
                    else:
                        stops.append(text)
        self.assertIn("G", starts)
        self.assertIn("E", stops)

    def test_tie_propagation_respects_note_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>C</step><octave>5</octave></pitch><duration>2</duration>'
                '<voice>1</voice><type>eighth</type></note>'
                '<note><rest/><duration>14</duration><voice>1</voice></note>'
                "<backup><duration>16</duration></backup>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
                '<tie type="start"/><voice>2</voice><notations><tied type="start"/></notations></note>'
                "</measure>"
                '<measure number="2"><attributes><divisions>4</divisions></attributes>'
                '<note><pitch><step>C</step><octave>5</octave></pitch><duration>2</duration>'
                '<voice>1</voice><type>eighth</type></note>'
                '<note><rest/><duration>14</duration><voice>1</voice></note>'
                "<backup><duration>16</duration></backup>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
                '<tie type="stop"/><voice>2</voice><notations><tied type="stop"/></notations></note>'
                "</measure></part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
        for _number, measure in merged.document.iter_measures():
            for event in merged.document.events(measure):
                octave = event.element.findtext("pitch/octave")
                if event.element.findtext("pitch/step") == "C" and octave == "5":
                    self.assertEqual([tie.get("type") for tie in event.element.findall("tie")], [])
                if event.element.findtext("pitch/step") == "C" and octave == "4":
                    self.assertTrue(event.element.findall("tie"))

    def test_inferred_chord_member_tie_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>G</step><alter>1</alter><octave>5</octave></pitch>'
                '<duration>16</duration><tie type="start"/><voice>1</voice>'
                '<notations><tied type="start"/></notations></note>'
                "<backup><duration>16</duration></backup>"
                '<note><pitch><step>B</step><octave>4</octave></pitch>'
                '<duration>16</duration><voice>2</voice></note></measure>'
                '<measure number="2">'
                '<note><pitch><step>G</step><alter>1</alter><octave>5</octave></pitch>'
                '<duration>16</duration><tie type="stop"/><voice>1</voice>'
                '<notations><tied type="stop"/></notations></note>'
                "<backup><duration>16</duration></backup>"
                '<note><pitch><step>B</step><octave>4</octave></pitch>'
                '<duration>16</duration><voice>2</voice></note></measure>'
                "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            ctx = Context(pages=merged)
            report = run_pipeline(
                merged.document, ctx, structural=STRUCTURAL_PASSES, verifiers=[]
            )
            inferred = [
                note
                for entry in report.trace
                if entry.pass_name == "restore_page_ties"
                for note in entry.notes
                if note.startswith("INFERRED-TIE")
            ]
            self.assertEqual(len(inferred), 1)
            self.assertIn("part=P1 staff=1 pitch=B4", inferred[0])
            self.assertIn("start=m1b0 end=m2b0 source=G#5", inferred[0])
            b_notes = [
                note
                for note in merged.document.root.iter("note")
                if note.findtext("pitch/step") == "B"
            ]
            self.assertEqual(
                [[tie.get("type") for tie in note.findall("tie")] for note in b_notes],
                [["start"], ["stop"]],
            )
            again = run_pipeline(
                merged.document, ctx, structural=STRUCTURAL_PASSES, verifiers=[]
            )
            self.assertEqual(again.changes, 0)
            self.assertFalse(
                [
                    note
                    for entry in again.trace
                    if entry.pass_name == "restore_page_ties"
                    for note in entry.notes
                ]
            )

            # Tie retractions are post-structural patches: removing one earlier would only let
            # RestorePageTies infer it again during the same run.
            payload = {
                "patches": [
                    {
                        "op": "tie",
                        "mode": "remove",
                        "part": "P1",
                        "staff": 1,
                        "start": {"measure": 1, "beat": 0, "pitch": "B4"},
                        "end": {"measure": 2, "beat": 0, "pitch": "B4"},
                        "status": "accepted",
                        "accepted_by": "reviewer",
                        "page": 1,
                        "crop": "crops/tie.png",
                        "evidence": "B4 is a separate voice; only G#5 is tied",
                    }
                ]
            }
            patch_trace = []
            self.assertEqual(apply_patches(merged.document, payload, trace=patch_trace), 4)
            self.assertEqual(verify_patches(merged.document, payload), [])
            self.assertEqual(len(patch_trace), 1)
            self.assertEqual(
                [[tie.get("type") for tie in note.findall("tie")] for note in b_notes],
                [[], []],
            )
            g_notes = [
                note
                for note in merged.document.root.iter("note")
                if note.findtext("pitch/step") == "G"
            ]
            self.assertEqual(
                [[tie.get("type") for tie in note.findall("tie")] for note in g_notes],
                [["start"], ["stop"]],
            )

            # Slurs use the same post-structural stage, so page restoration and tie/slur
            # reconciliation cannot rewrite the accepted cross-pitch patch.
            slur_payload = {
                "patches": [
                    {
                        "op": "slur",
                        "mode": "add",
                        "part": "P1",
                        "staff": 1,
                        "start": {"measure": 1, "beat": 0, "pitch": "B4"},
                        "end": {"measure": 2, "beat": 0, "pitch": "G#5"},
                        "status": "accepted",
                        "accepted_by": "reviewer",
                        "page": 1,
                        "crop": "crops/slur.png",
                        "evidence": "a printed phrase arc connects these different pitches",
                    }
                ]
            }
            self.assertEqual(apply_patches(merged.document, slur_payload), 2)
            self.assertEqual(verify_patches(merged.document, slur_payload), [])
            self.assertEqual(
                [slur.get("type") for slur in merged.document.root.iter("slur")],
                ["start", "stop"],
            )

    def test_pedal_directions_come_from_the_pages(self):
        doc, _ctx, _report = run()
        first = doc.measures()[0].findall(".//pedal")
        third = doc.measures()[2].findall(".//pedal")
        self.assertEqual([pedal.get("type") for pedal in first], ["start"])
        self.assertEqual([pedal.get("type") for pedal in third], ["stop"])

    def test_pedal_cursor_advances_over_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
                '<voice>1</voice></note>'
                '<direction placement="below"><direction-type><pedal type="start"/></direction-type>'
                "<staff>2</staff></direction>"
                "</measure>"
                '<measure number="2"><attributes><divisions>4</divisions></attributes>'
                '<note><pitch><step>D</step><octave>4</octave></pitch><duration>16</duration>'
                '<voice>1</voice></note></measure>'
                "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
        measure = merged.document.measures()[0]
        directions = measure.findall("direction")
        pedals = [d for d in directions if d.find("direction-type/pedal") is not None]
        self.assertEqual(len(pedals), 1)
        # The page writes the pedal *after* the whole note, so its musical onset is beat 5 (one
        # whole note in) even though it carries no <offset> at all.  The pass must read it there
        # and leave it alone; reading the offset alone called it a downbeat mark and rewrote it.
        self.assertIsNone(pedals[0].find("offset"))
        self.assertEqual(
            [entry["onset"] for entry in _direction_entries(measure, "direction-type/pedal", 4.0)],
            [4.0],
        )

    def test_restoration_is_idempotent(self):
        doc, ctx, _report = run()
        again = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        self.assertEqual(again.changes, 0)
        self.assertEqual(measure_lengths(doc, Context()), [])

    def test_slur_numbers_are_global_not_per_staff(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0"><part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
<part id="P1">
<measure number="1"><attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
<note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff>
<notations><slur type="start" number="1"/></notations></note>
<backup><duration>16</duration></backup>
<note><pitch><step>E</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice><staff>2</staff>
<notations><slur type="start" number="1"/></notations></note>
</measure>
<measure number="2">
<note><pitch><step>D</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff>
<notations><slur type="stop" number="1"/></notations></note>
<backup><duration>16</duration></backup>
<note><pitch><step>F</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice><staff>2</staff>
<notations><slur type="stop" number="1"/></notations></note>
</measure>
</part></score-partwise>""",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            ctx = Context(pages=merged)
            run_pipeline(merged.document, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        numbers = {}
        for _number, measure in merged.document.iter_measures():
            for note in measure.iter("note"):
                for slur in note.findall("notations/slur"):
                    if slur.get("type") == "start":
                        numbers[note.findtext("staff")] = slur.get("number")
        self.assertEqual(set(numbers), {"1", "2"})
        self.assertNotEqual(numbers["1"], numbers["2"])

    def test_reused_slur_number_does_not_create_a_long_arc(self):
        measure = (
            '<measure number="{number}"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>{body}</measure>"
        )
        note = (
            '<note><pitch><step>{step}</step><octave>5</octave></pitch>'
            '<duration>8</duration><voice>1</voice>{slur}</note>'
        )
        start = '<notations><slur type="start" number="1"/></notations>'
        stop = '<notations><slur type="stop" number="1"/></notations>'
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                "<part-list><score-part id=\"P1\"><part-name>t</part-name></score-part></part-list>"
                '<part id="P1">'
                + measure.format(number=1, body=note.format(step="G", slur=start))
                + measure.format(number=2, body=note.format(step="C", slur=start) + note.format(step="G", slur=stop))
                + measure.format(number=3, body=note.format(step="F", slur=""))
                + measure.format(number=4, body=note.format(step="D", slur=stop) + note.format(step="E", slur=start))
                + measure.format(number=5, body=note.format(step="F", slur=stop))
                + "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            ctx = Context(pages=merged)
            run_pipeline(merged.document, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
        starts = []
        for number, measure_element in merged.document.iter_measures():
            for event in merged.document.events(measure_element):
                for slur in event.element.findall("notations/slur"):
                    if slur.get("type") == "start":
                        starts.append((number, event.element.findtext("pitch/step")))
        self.assertEqual(starts, [(1, "G"), (2, "C"), (4, "E")])

    def test_slur_endpoints_are_ordered_by_music_not_by_xml_block(self):
        endpoints = [
            Endpoint(key=("1", "2"), position=(35, 2.0), kind="stop"),
            Endpoint(key=("1", "2"), position=(35, 1.5), kind="start"),
            Endpoint(key=("1", "2"), position=(36, 2.0), kind="stop"),
        ]
        pairing = pair_endpoints(_musical_order(endpoints))
        self.assertEqual(
            [(start.position, stop.position) for start, stop in pairing.pairs],
            [((35, 1.5), (35, 2.0))],
        )
        self.assertEqual(len(pairing.orphans), 1)

    def test_arpeggio_is_one_mark_on_the_chord_not_on_a_split_note(self):
        measure = (
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>{body}</measure>"
        )
        note = (
            '<note>{chord}<pitch><step>{step}</step><octave>{octave}</octave></pitch>'
            '<duration>{duration}</duration><voice>{voice}</voice>'
            '<notations><arpeggiate/></notations></note>'
        )
        body = (
            note.format(chord="", step="D", octave=4, duration=16, voice=1)
            + note.format(chord="<chord/>", step="F", octave=4, duration=16, voice=1)
            + note.format(chord="<chord/>", step="A", octave=4, duration=16, voice=1)
            + "<backup><duration>16</duration></backup>"
            + note.format(chord="", step="C", octave=6, duration=4, voice=2)
        )
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                "<part-list><score-part id=\"P1\"><part-name>t</part-name></score-part></part-list>"
                '<part id="P1">' + measure.format(body=body) + "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
        marked = []
        for measure_element in merged.document.measures():
            for note_element in measure_element.iter("note"):
                if note_element.find("notations/arpeggiate") is not None:
                    marked.append((note_element.findtext("pitch/step"), note_element.findtext("voice")))
        self.assertEqual(marked, [("D", "1")])

    def test_cross_staff_arpeggio_shares_number(self):
        measure = (
            '<measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<staves>2</staves>"
            '<clef number="1"><sign>G</sign><line>2</line></clef>'
            '<clef number="2"><sign>F</sign><line>4</line></clef>'
            "</attributes>{body}</measure>"
        )
        note = (
            '<note>{chord}<pitch><step>{step}</step><octave>{octave}</octave></pitch>'
            '<duration>16</duration><voice>{voice}</voice><staff>{staff}</staff>'
            "<notations><arpeggiate/></notations></note>"
        )
        body = (
            note.format(chord="", step="C", octave=5, voice=1, staff=1)
            + note.format(chord="<chord/>", step="E", octave=5, voice=1, staff=1)
            + "<backup><duration>16</duration></backup>"
            + note.format(chord="", step="C", octave=3, voice=5, staff=2)
            + note.format(chord="<chord/>", step="G", octave=3, voice=5, staff=2)
        )
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">' + measure.format(body=body) + "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
        numbers = []
        for measure_element in merged.document.measures():
            for arp in measure_element.findall(".//notations/arpeggiate"):
                numbers.append(arp.get("number"))
        self.assertEqual(len(numbers), 2)
        self.assertEqual(len(set(numbers)), 1)
        self.assertIsNotNone(numbers[0])

    def test_slur_signature_uses_musical_position_not_element_identity(self):
        doc, _ctx, _report = run()
        clone = Document(ElementTree.fromstring(ElementTree.tostring(doc.root)))
        self.assertEqual(_slur_signature(doc), _slur_signature(clone))

    def test_tied_span_covers_uses_slur_start_pitch_not_last_page_pitch(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
                '<tie type="start"/><voice>1</voice>'
                '<notations><tied type="start"/><slur type="start" number="1"/></notations></note>'
                "</measure>"
                '<measure number="2"><attributes><divisions>4</divisions></attributes>'
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration>'
                '<tie type="stop"/><voice>1</voice><notations><tied type="stop"/></notations></note>'
                '<note><chord/><pitch><step>E</step><octave>4</octave></pitch><duration>8</duration>'
                '<voice>1</voice><notations><slur type="stop" number="1"/></notations></note>'
                '<note><pitch><step>A</step><octave>5</octave></pitch><duration>8</duration>'
                "<voice>1</voice></note>"
                "</measure></part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
            slurs = list(merged.document.root.iter("slur"))
            self.assertEqual(slurs, [])

    def test_wedge_cursor_advances_over_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
                "<voice>1</voice></note>"
                '<direction placement="below"><direction-type><wedge type="crescendo"/></direction-type>'
                "<staff>2</staff></direction>"
                "</measure>"
                '<measure number="2"><attributes><divisions>4</divisions></attributes>'
                '<note><pitch><step>D</step><octave>4</octave></pitch><duration>16</duration>'
                "<voice>1</voice></note></measure>"
                "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            run_pipeline(merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[])
            measure_ = merged.document.measures()[0]
            directions = measure_.findall("direction")
            wedges = [d for d in directions if d.find("direction-type/wedge") is not None]
            self.assertEqual(len(wedges), 1)
            # Same contract as the pedal: the wedge stands after the whole note, i.e. on beat 5,
            # with no explicit offset; the pass reads the cursor and leaves it untouched.
            self.assertIsNone(wedges[0].find("offset"))
            self.assertEqual(
                [entry["onset"] for entry in _direction_entries(measure_, "direction-type/wedge", 4.0)],
                [4.0],
            )

    def test_inferred_tie_reconciliation_converges_without_oscillation(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page1.musicxml"
            # Two bars where F#2 is explicitly tied across a beat while F#3 is split into
            # mismatched voices after rebuild; RestorePageTies must not infer cross-voice ties
            # or re-add tie endpoints already converted to slurs by ReconcileTieSlurs.
            page.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
                '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
                '<part id="P1">'
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<note><pitch><step>F</step><alter>1</alter><octave>2</octave></pitch>'
                '<duration>4</duration><tie type="start"/><voice>1</voice>'
                '<notations><tied type="start"/></notations></note>'
                '<note><chord/><pitch><step>F</step><alter>1</alter><octave>3</octave></pitch>'
                "<duration>4</duration><voice>1</voice></note>"
                '<note><pitch><step>F</step><alter>1</alter><octave>2</octave></pitch>'
                '<duration>4</duration><tie type="stop"/><voice>1</voice>'
                '<notations><tied type="stop"/></notations></note>'
                '<note><pitch><step>A</step><octave>3</octave></pitch>'
                "<duration>8</duration><voice>1</voice></note>"
                "<backup><duration>16</duration></backup>"
                '<note><rest/><duration>4</duration><voice>2</voice></note>'
                '<note><pitch><step>F</step><alter>1</alter><octave>3</octave></pitch>'
                "<duration>4</duration><voice>2</voice></note>"
                '<note><rest/><duration>8</duration><voice>2</voice></note>'
                "</measure>"
                '<measure number="2"><attributes><divisions>4</divisions></attributes>'
                '<note><pitch><step>F</step><alter>1</alter><octave>2</octave></pitch>'
                '<duration>4</duration><tie type="start"/><voice>1</voice>'
                '<notations><tied type="start"/></notations></note>'
                '<note><pitch><step>F</step><alter>1</alter><octave>2</octave></pitch>'
                '<duration>4</duration><tie type="stop"/><voice>1</voice>'
                '<notations><tied type="stop"/></notations></note>'
                '<note><chord/><pitch><step>F</step><alter>1</alter><octave>3</octave></pitch>'
                "<duration>4</duration><voice>1</voice></note>"
                '<note><rest/><duration>8</duration><voice>1</voice></note>'
                "<backup><duration>16</duration></backup>"
                '<note><pitch><step>F</step><alter>1</alter><octave>3</octave></pitch>'
                "<duration>4</duration><voice>2</voice></note>"
                '<note><rest/><duration>12</duration><voice>2</voice></note>'
                "</measure>"
                "</part></score-partwise>",
                encoding="utf-8",
            )
            merged = merge_pages([page])
            report = run_pipeline(
                merged.document,
                Context(pages=merged),
                structural=STRUCTURAL_PASSES,
                verifiers=[],
            )
            structural_phase = next(p for p in report.phases if p.phase == "structural")
            self.assertTrue(structural_phase.stable)
            self.assertLessEqual(structural_phase.rounds, 5)


class PedalDirectionPlacementTest(unittest.TestCase):
    """Pedal marks must land on the beat the page prints, and in playing order."""

    @staticmethod
    def _page(tmp: str, measure1: str) -> Path:
        page = Path(tmp) / "page1.musicxml"
        page.write_text(
            '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
            '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1">'
            + measure1
            + '<measure number="2"><attributes><divisions>4</divisions></attributes>'
            '<note><pitch><step>D</step><octave>4</octave></pitch><duration>16</duration>'
            "<voice>1</voice></note></measure>"
            "</part></score-partwise>",
            encoding="utf-8",
        )
        return page

    def test_a_pedal_on_a_padded_pickup_bar_stays_on_beat_one(self):
        """``mark_pickup`` pads the short first bar with a ``<forward>``.

        The pass used to insert the page's pedal in front of the first *note*, i.e. after that
        padding, so a bar-head pedal was read back three beats late; every round rewrote it there
        and the structural phase never reached a fixed point (a real score needed 32 rounds and
        still ended ``stable=False``).
        """
        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(
                tmp,
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<direction placement="below"><direction-type><pedal type="start"/></direction-type>'
                "<staff>2</staff></direction>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration>'
                "<voice>1</voice></note></measure>",
            )
            merged = merge_pages([page])
            context = Context(pages=merged)
            report = run_pipeline(
                merged.document, context, structural=STRUCTURAL_PASSES, verifiers=[]
            )
            again = run_pipeline(
                merged.document, Context(), structural=STRUCTURAL_PASSES, verifiers=[]
            )

        self.assertTrue(all(phase.stable for phase in report.phases))
        self.assertEqual(again.changes, 0, "the pedal placement never settles")
        onsets = [
            entry["onset"]
            for entry in _direction_entries(
                merged.document.measures()[0], "direction-type/pedal", 4.0
            )
        ]
        self.assertEqual(onsets, [0.0])

    def test_two_pedal_changes_in_one_bar_are_written_in_playing_order(self):
        """The page lists the marks in engraving order, which can be out of playing order.

        ``start@1, stop@3, stop@2, start@2`` read as printed is "stop with no active pedal" plus
        "overlapping pedal start"; sorted by onset, with the release first at a shared beat, it is
        the ordinary change pedal `start@1 stop@2 start@2 stop@3`.
        """
        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(
                tmp,
                '<measure number="1"><attributes><divisions>4</divisions>'
                "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
                '<direction placement="below"><direction-type><pedal type="start"/></direction-type>'
                "<offset>4</offset><staff>2</staff></direction>"
                '<direction placement="below"><direction-type><pedal type="stop"/></direction-type>'
                "<offset>12</offset><staff>2</staff></direction>"
                '<direction placement="below"><direction-type><pedal type="stop"/></direction-type>'
                "<offset>8</offset><staff>2</staff></direction>"
                '<direction placement="below"><direction-type><pedal type="start"/></direction-type>'
                "<offset>8</offset><staff>2</staff></direction>"
                '<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>'
                "<voice>1</voice></note>"
                "</measure>",
            )
            merged = merge_pages([page])
            run_pipeline(
                merged.document, Context(pages=merged), structural=STRUCTURAL_PASSES, verifiers=[]
            )
            measure = merged.document.measures()[0]
            stream = [
                (entry["type"], entry["onset"])
                for entry in _direction_entries(measure, "direction-type/pedal", 4.0)
            ]
            violations = direction_conflicts(merged.document, Context())

        self.assertEqual(
            stream, [("start", 1.0), ("stop", 2.0), ("start", 2.0), ("stop", 3.0)]
        )
        self.assertEqual([violation.detail for violation in violations], [])


if __name__ == "__main__":
    unittest.main()
