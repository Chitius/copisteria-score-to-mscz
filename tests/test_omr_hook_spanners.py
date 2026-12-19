from __future__ import annotations

import unittest
from types import SimpleNamespace

from PIL import Image, ImageDraw

from scorepipe.omr_hooks import geometry, octaves, spanners, staves, triplets


class _FakeEvent:
    def __init__(self, kind="note", chord=False, x=100.0, pre=None, post=None, slurs=None, dur=None):
        self.kind = kind
        self.chord = chord
        self.x = x
        self.pre = list(pre or [])
        self.post = list(post or [])
        self.slurs = list(slurs or [])
        if dur is not None:
            self.dur = dur


class _FakeStaff:
    def __init__(self, y0: float, y1: float, x0: float = 50.0, x1: float = 950.0, sp: float = 10.0, bars=None):
        self.y0 = y0
        self.y1 = y1
        self.x0 = x0
        self.x1 = x1
        self.sp = sp
        self.mid = 0.5 * (y0 + y1)
        self.bars = list(bars or [0])


class Phase2OmrHooksTest(unittest.TestCase):
    def test_a_synthetic_token_records_its_own_detector_value(self):
        record = geometry.synthetic_token("octave_8a")
        self.assertEqual(record["real"]["det"], record["real"]["v"])
        self.assertEqual(record["cls"]["det"], record["cls"]["v"])
        self.assertEqual(record["cls"]["v"], "octave_8a")

    def test_synthesize_printed_ottavas_adds_missed_decoded_bracket(self):
        st0 = _FakeStaff(200.0, 240.0, 50.0, 950.0, 10.0)
        rd = SimpleNamespace(
            layout=SimpleNamespace(staves=[st0], syms=[]),
            tok={},
        )
        anchors = [
            {"line": [100.0, 300.0, 36.0], "side": "above", "label": "8"},
            {"line": [100.0, 300.0, 80.0], "side": "below", "label": None},
        ]
        added = octaves.synthesize_printed_ottavas(rd, anchors, dpi=300.0)
        self.assertEqual(added, 1)
        self.assertEqual(len(rd.layout.syms), 1)
        sym = rd.layout.syms[0]
        self.assertEqual(sym.cls, "octave_8a")
        self.assertEqual(sym.staff, 0)
        self.assertEqual(rd.tok[sym.i]["cls"]["v"], "octave_8a")
        self.assertEqual(rd.tok[sym.i]["cls"]["det"], rd.tok[sym.i]["cls"]["v"])
        self.assertEqual(rd.tok[sym.i]["real"]["det"], rd.tok[sym.i]["real"]["v"])

    def test_dedupe_octave_and_pedal_spanners(self):
        st0 = _FakeStaff(100.0, 140.0, sp=10.0)
        s_oct1 = SimpleNamespace(i=1, staff=0, box=(100.0, 60.0, 220.0, 75.0), cx=160.0, cy=67.5)
        s_oct2 = SimpleNamespace(i=2, staff=0, box=(180.0, 62.0, 260.0, 77.0), cx=220.0, cy=69.5)
        s_ped1 = SimpleNamespace(i=3, staff=0, box=(100.0, 160.0, 250.0, 175.0), cx=175.0, cy=167.5)
        s_ped2 = SimpleNamespace(i=4, staff=0, box=(200.0, 160.0, 310.0, 175.0), cx=255.0, cy=167.5)
        rd = SimpleNamespace(
            layout=SimpleNamespace(staves=[st0], syms=[s_oct1, s_oct2, s_ped1, s_ped2]),
            tok={
                1: {"real": {"v": 1, "p": 0.9}, "cls": {"v": "octave_8a"}},
                2: {"real": {"v": 1, "p": 0.9}, "cls": {"v": "octave_8"}},
                3: {"real": {"v": 1, "p": 0.9}, "cls": {"v": "pedal"}},
                4: {"real": {"v": 1, "p": 0.9}, "cls": {"v": "pedal"}},
            },
        )
        self.assertEqual(spanners.dedupe_octave_spanners(rd), 1)
        self.assertEqual(rd.tok[2]["cls"]["v"], octaves.TEXT_LINE_CLASS)
        self.assertEqual(s_oct1.box[2], 260.0)

        self.assertEqual(spanners.dedupe_pedal_spanners(rd), 1)
        self.assertEqual(rd.tok[4]["cls"]["v"], octaves.TEXT_LINE_CLASS)
        self.assertEqual(s_ped1.box[2], 310.0)

    def test_wrap_chop_preserve_spanners_moves_stop_onto_last_kept_note(self):
        e1 = _FakeEvent()
        e2 = _FakeEvent(
            post=[("octave", ("stop", 8), False), ("pedal", "stop", True)],
            slurs=[("start", 1), ("start", 2), ("stop", 2)],
        )
        e3 = _FakeEvent(slurs=[])
        wrapped = spanners.wrap_chop_preserve_spanners(lambda evs, _cut: [evs[0]])
        kept = wrapped([e1, e2, e3], 4)
        self.assertEqual(len(kept), 1)
        self.assertIn(("octave", ("stop", 8), False), e1.post)
        self.assertIn(("pedal", "stop", True), e1.post)
        self.assertIn(("start", 1), e1.slurs)
        self.assertNotIn(("start", 2), e1.slurs)

    def test_wrap_chop_preserves_reused_slur_start_after_earlier_dropped_stop(self):
        e1 = _FakeEvent()
        d1 = _FakeEvent(slurs=[("stop", 1)])
        d2 = _FakeEvent(slurs=[("start", 1)])
        wrapped = spanners.wrap_chop_preserve_spanners(lambda evs, _cut: [evs[0]])
        kept = wrapped([e1, d1, d2], 4)
        self.assertEqual(len(kept), 1)
        self.assertIn(("start", 1), e1.slurs)

    def test_anchor_staff_spanners_moves_secondary_voice_directions_to_voice1(self):
        v1_early = _FakeEvent(x=100.0)
        v1_late = _FakeEvent(x=300.0)
        v2_note = _FakeEvent(
            x=280.0,
            pre=[("pedal", "start", True), ("octave", ("down", 8), False)],
            post=[("dashes_stop", None, True), ("keep_me", 1, False)],
        )
        built = [[{"staves": [{"voices": {1: [v1_early, v1_late], 2: [v2_note]}}]}]]
        moved = spanners.anchor_staff_spanners_to_primary_voice(built)
        self.assertEqual(moved, 3)
        self.assertEqual(v2_note.pre, [])
        self.assertEqual(v2_note.post, [("keep_me", 1, False)])
        self.assertEqual(v1_late.pre, [("pedal", "start", True), ("octave", ("down", 8), False)])
        self.assertEqual(v1_late.post, [("dashes_stop", None, True)])

    def test_anchor_staff_spanners_never_widens_octave_over_unshifted_voice1_notes(self):
        v1_b0 = _FakeEvent(x=100.0, dur=2.0)
        v1_b2 = _FakeEvent(x=300.0, dur=2.0)
        v2_rest = _FakeEvent(kind="rest", x=100.0, dur=1.0)
        v2_start = _FakeEvent(x=175.0, dur=0.5, pre=[("octave", ("down", 8), False)])
        v2_stop = _FakeEvent(x=220.0, dur=0.5, post=[("octave", ("stop", 8), False)])
        built = [[{"staves": [{"voices": {1: [v1_b0, v1_b2], 2: [v2_rest, v2_start, v2_stop]}}]}]]
        moved = spanners.anchor_staff_spanners_to_primary_voice(built)
        self.assertEqual(moved, 0)
        self.assertEqual(v1_b0.pre, [])
        self.assertEqual(v1_b2.post, [])
        self.assertEqual(v2_start.pre, [("octave", ("down", 8), False)])
        self.assertEqual(v2_stop.post, [("octave", ("stop", 8), False)])

    def test_event_beats_anchors_chord_member_to_root_onset(self):
        v1_b0 = _FakeEvent(x=100.0, dur=1.0)
        v1_b1 = _FakeEvent(x=200.0, dur=1.0)
        v2_root = _FakeEvent(x=100.0, dur=1.0)
        v2_member = _FakeEvent(chord=True, x=100.0, dur=1.0, pre=[("octave", ("down", 8), False)])
        built = [[{"staves": [{"voices": {1: [v1_b0, v1_b1], 2: [v2_root, v2_member]}}]}]]
        beats = spanners._event_beats([v2_root, v2_member])
        self.assertEqual(beats[id(v2_root)], 0.0)
        self.assertEqual(beats[id(v2_member)], 0.0)
        moved = spanners.anchor_staff_spanners_to_primary_voice(built)
        self.assertEqual(moved, 1)
        self.assertEqual(v1_b0.pre, [("octave", ("down", 8), False)])
        self.assertEqual(v1_b1.pre, [])

    def test_recover_missing_grand_staff_braces(self):
        im = Image.new("L", (400, 300), 255)
        d = ImageDraw.Draw(im)
        # Draw two staves and 2 continuous vertical barlines bridging the gap
        for y in (60, 70, 80, 90, 100, 160, 170, 180, 190, 200):
            d.line((40, y, 360, y), fill=0, width=1)
        d.line((180, 60, 180, 200), fill=0, width=2)
        d.line((360, 60, 360, 200), fill=0, width=2)

        st0 = _FakeStaff(60.0, 100.0, 40.0, 360.0, 10.0, bars=[0])
        st1 = _FakeStaff(160.0, 200.0, 40.0, 360.0, 10.0, bars=[1])
        syms = [
            SimpleNamespace(i=2, fam="barLine", cls="barLine", staff=0, box=(179.0, 60.0, 181.0, 100.0), cx=180.0, cy=80.0),
            SimpleNamespace(i=3, fam="barLine", cls="barLine", staff=0, box=(359.0, 60.0, 361.0, 100.0), cx=360.0, cy=80.0),
        ]
        rd = SimpleNamespace(
            layout=SimpleNamespace(
                systems=[SimpleNamespace(staves=[0, 1])],
                staves=[st0, st1],
                syms=syms,
            ),
            tok={
                0: {"clef": {"v": "G2"}},
                1: {"clef": {"v": "F4"}},
            },
        )
        added = staves.recover_missing_grand_staff_braces(rd, image=im)
        self.assertEqual(added, 1)
        brace = rd.layout.syms[-1]
        self.assertEqual(brace.cls, "grpSym_brace")
        self.assertEqual(rd.tok[brace.i]["cls"]["det"], rd.tok[brace.i]["cls"]["v"])
        self.assertEqual(rd.tok[brace.i]["real"]["det"], rd.tok[brace.i]["real"]["v"])

    def test_normalize_beamed_triplets_supports_two_bar_16th_triplets(self):
        im = Image.new("L", (300, 160), 255)
        d = ImageDraw.Draw(im)
        # Double beam across x=40..160 at y=30 and y=38
        d.line((40, 30, 160, 30), fill=0, width=3)
        d.line((40, 38, 160, 38), fill=0, width=3)
        # Three stems down from beam to noteheads at y=80
        for x in (50, 100, 150):
            d.line((x, 30, x, 80), fill=0, width=2)

        st0 = _FakeStaff(60.0, 100.0, 20.0, 280.0, 10.0, bars=[0])
        st0.bars = [0]
        beam = SimpleNamespace(i=10, fam="beam", cls="beam", staff=0, bar=0, box=(40.0, 28.0, 160.0, 40.0), cx=100.0, cy=34.0)
        tup_num = SimpleNamespace(i=11, fam="tuplet", cls="tupletNum", staff=0, bar=0, box=(95.0, 15.0, 105.0, 25.0), cx=100.0, cy=20.0)
        notes = [
            SimpleNamespace(i=idx + 1, fam="note", cls="note_eighth", staff=0, bar=0, box=(x - 5.0, 75.0, x + 5.0, 85.0), cx=float(x), cy=80.0)
            for idx, x in enumerate((50, 100, 150))
        ]
        rd = SimpleNamespace(
            layout=SimpleNamespace(
                systems=[SimpleNamespace(staves=[0])],
                staves=[st0],
                syms=[beam, tup_num, *notes],
            ),
            tok={
                0: {"time": {"v": "4/4"}, "clef": {"v": "G2"}},
                1: {"cls": {"v": "note_eighth", "p": 0.9}, "tup": {"v": "3/2", "p": 0.9}, "onset": 0.0, "voice": {"v": 1}},
                2: {"cls": {"v": "note_eighth", "p": 0.9}, "tup": {"v": "none", "p": 0.6}, "onset": 0.17, "voice": {"v": 1}},
                3: {"cls": {"v": "note_eighth", "p": 0.9}, "tup": {"v": "none", "p": 0.6}, "onset": 0.34, "voice": {"v": 1}},
            },
        )
        specs = triplets.normalize_beamed_triplets(rd, im)
        self.assertEqual(specs, [])
        for nid, expected_on in ((1, 0.0), (2, 0.1667), (3, 0.3333)):
            self.assertEqual(rd.tok[nid]["cls"]["v"], "note_16th")
            self.assertEqual(rd.tok[nid]["tup"]["v"], "3/2")
            self.assertAlmostEqual(rd.tok[nid]["onset"], expected_on, places=3)

    def test_number_octave_shifts_sorts_by_musical_order(self):
        from xml.etree import ElementTree
        from scorepipe.core.document import Document
        from scorepipe.core.pass_base import Context
        from scorepipe.passes.xml_ottava import NUMBER_OCTAVE_SHIFTS

        xml = """<score-partwise version="4.0">
          <part-list><score-part id="P1"><part-name>P1</part-name></score-part></part-list>
          <part id="P1">
            <measure number="1">
              <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
              <direction><direction-type><octave-shift type="stop" size="8"/></direction-type><offset>8</offset><staff>1</staff></direction>
              <note><pitch><step>C</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
              <note><pitch><step>D</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
              <backup><duration>16</duration></backup>
              <direction><direction-type><octave-shift type="down" size="8"/></direction-type><staff>1</staff></direction>
              <note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>2</voice><staff>1</staff></note>
            </measure>
          </part>
        </score-partwise>"""
        doc = Document(ElementTree.fromstring(xml))
        res = NUMBER_OCTAVE_SHIFTS.run(doc, Context())
        self.assertEqual(res.counters["unpaired_stops"], 0)
        shifts = [d.find("direction-type/octave-shift").get("number") for d in doc.root.findall(".//direction")]
        self.assertEqual(shifts, ["1", "1"])

    def test_restore_page_pedals_and_dedupe_pedals_converge_without_oscillation(self):
        import tempfile
        from pathlib import Path
        from xml.etree import ElementTree
        from scorepipe.core.document import Document
        from scorepipe.core.pass_base import Context, Phase
        from scorepipe.core.pipeline import run_phase
        from scorepipe.loader import MergedPages
        from scorepipe.passes import STRUCTURAL_PASSES

        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "p1.musicxml"
            page.write_text(
                """<score-partwise version="4.0">
                  <part-list><score-part id="P1"><part-name>P1</part-name></score-part></part-list>
                  <part id="P1">
                    <measure number="1">
                      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                      <direction placement="below"><direction-type><pedal type="start" line="yes"/></direction-type><staff>2</staff></direction>
                      <note><pitch><step>C</step><octave>3</octave></pitch><duration>8</duration><voice>1</voice><staff>2</staff></note>
                      <direction placement="below"><direction-type><pedal type="start" line="yes"/></direction-type><staff>2</staff></direction>
                      <note><pitch><step>D</step><octave>3</octave></pitch><duration>8</duration><voice>1</voice><staff>2</staff></note>
                      <direction placement="below"><direction-type><pedal type="stop" line="yes"/></direction-type><staff>2</staff></direction>
                      <direction placement="below"><direction-type><pedal type="stop" line="yes"/></direction-type><staff>2</staff></direction>
                    </measure>
                  </part>
                </score-partwise>""",
                encoding="utf-8",
            )
            doc = Document(ElementTree.fromstring(page.read_text(encoding="utf-8")))
            ctx = Context(pages=MergedPages(document=doc, pages=[str(page)], measure_counts=[1], part_ids=["P1"]))
            pedal_passes = [p for p in STRUCTURAL_PASSES if p.spec.name in ("restore_page_pedals", "dedupe_pedal_directions")]
            report = run_phase(doc, pedal_passes, ctx, Phase.STRUCTURAL, max_rounds=6)
            self.assertTrue(report.stable)
            pedals = [el.get("type") for el in doc.root.findall(".//direction-type/pedal")]
            self.assertEqual(pedals, ["start", "stop"])


if __name__ == "__main__":
    unittest.main()
