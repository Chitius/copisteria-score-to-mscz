"""Unit tests for the scorepipe.omr_hooks subpackage."""

from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scorepipe import omr_hooks
from scorepipe.omr_hooks import assign, fast_runs, geometry, runner, tremolos, triplets


def _make_sym(
    idx: int,
    cls: str,
    fam: str,
    box: list[float],
    *,
    staff: int = 0,
    bar: int = 0,
    attrs: dict | None = None,
    attr_p: dict | None = None,
    synthetic: bool = False,
):
    cx = 0.5 * (box[0] + box[2])
    cy = 0.5 * (box[1] + box[3])
    return SimpleNamespace(
        i=idx,
        cls=cls,
        fam=fam,
        box=list(box),
        cx=cx,
        cy=cy,
        staff=staff,
        bar=bar,
        attrs=dict(attrs or {}),
        attr_p=dict(attr_p or {}),
        synthetic=synthetic,
    )


def _draw_beam_and_stems(
    width: int,
    height: int,
    beam_box: tuple[int, int, int, int],
    n_bars: int,
    note_boxes: list[tuple[int, int, int, int]],
    *,
    bar_thick: int = 4,
    bar_gap: int = 4,
) -> np.ndarray:
    gray = np.full((height, width), 255, dtype=np.uint8)
    bx0, by0, bx1, by1 = beam_box
    for b_idx in range(n_bars):
        y = by0 + b_idx * (bar_thick + bar_gap)
        gray[y : min(by1, y + bar_thick), bx0:bx1] = 0
    beam_top = by0
    beam_bot = min(by1, by0 + n_bars * (bar_thick + bar_gap) - bar_gap)
    for nx0, ny0, nx1, ny1 in note_boxes:
        gray[ny0:ny1, nx0:nx1] = 0
        ncx = (nx0 + nx1) // 2
        ncy = (ny0 + ny1) // 2
        if ncy > beam_bot:
            gray[beam_bot:ny0, ncx : ncx + 2] = 0
        elif ncy < beam_top:
            gray[ny1:beam_top, ncx : ncx + 2] = 0
    return gray


class OmrHooksTest(unittest.TestCase):
    def test_parse_meter_beats(self):
        self.assertEqual(geometry.parse_meter_beats("4/4"), 4.0)
        self.assertEqual(geometry.parse_meter_beats("3/4"), 3.0)
        self.assertEqual(geometry.parse_meter_beats("6/8"), 3.0)
        self.assertEqual(geometry.parse_meter_beats("C"), 4.0)
        self.assertEqual(geometry.parse_meter_beats("invalid", default=2.0), 2.0)

    def test_pick_run_duration(self):
        self.assertEqual(
            fast_runs.pick_run_duration(8, bars=3, avail_beats=1.0), ("note_32nd", 0.125)
        )
        # Never downgrade 3-beam notes to 64th when the window cannot hold them as 32nds.
        self.assertIsNone(fast_runs.pick_run_duration(9, bars=3, avail_beats=1.0))
        self.assertIsNone(fast_runs.pick_run_duration(11, bars=3, avail_beats=1.0))
        self.assertEqual(
            fast_runs.pick_run_duration(8, bars=4, avail_beats=1.0), ("note_64th", 0.0625)
        )
        self.assertEqual(
            fast_runs.pick_run_duration(11, bars=4, avail_beats=1.0), ("note_64th", 0.0625)
        )
        self.assertIsNone(fast_runs.pick_run_duration(20, bars=4, avail_beats=1.0))
        self.assertIsNone(fast_runs.pick_run_duration(6, bars=2, avail_beats=2.0))

    def test_count_beam_bars_ignores_thin_staff_lines(self):
        gray = _draw_beam_and_stems(200, 120, (20, 30, 180, 62), n_bars=3, note_boxes=[])
        for y in (10, 20, 75, 85, 95):
            gray[y, :] = 0
        self.assertEqual(geometry.count_beam_bars(gray, [20, 30, 180, 62], sp=16.0), 3)

        gray_two = _draw_beam_and_stems(200, 120, (20, 30, 180, 50), n_bars=2, note_boxes=[])
        self.assertEqual(geometry.count_beam_bars(gray_two, [20, 30, 180, 50], sp=16.0), 2)

    def test_has_stem_to_beam_distinguishes_connected_and_disconnected_notes(self):
        note_connected = (50, 90, 64, 102)
        note_above_connected = (110, 10, 124, 22)
        note_disconnected = (150, 90, 164, 102)
        gray = _draw_beam_and_stems(
            220,
            120,
            (20, 40, 180, 66),
            n_bars=3,
            note_boxes=[note_connected, note_above_connected],
        )
        nx0, ny0, nx1, ny1 = note_disconnected
        gray[ny0:ny1, nx0:nx1] = 0

        self.assertTrue(
            geometry.has_stem_to_beam(gray, note_connected, (20, 40, 180, 66), sp=16.0)
        )
        self.assertTrue(
            geometry.has_stem_to_beam(gray, note_above_connected, (20, 40, 180, 66), sp=16.0)
        )
        self.assertFalse(
            geometry.has_stem_to_beam(gray, note_disconnected, (20, 40, 180, 66), sp=16.0)
        )

    def test_fix_inside_staff_assignments_rescues_hijacked_note_and_clears_stale_pos(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 100, 400, 164], staff=0, bar=0)
        bar1 = _make_sym(1, "measure", "measure", [0, 260, 400, 324], staff=1, bar=0)
        hijacked = _make_sym(
            2,
            "note_16th",
            "note",
            [120, 118, 134, 132],
            staff=1,
            bar=0,
            attrs={"staff_position": "19"},
            attr_p={"staff_position": 0.51},
        )
        normal = _make_sym(
            3,
            "note_16th",
            "note",
            [160, 280, 174, 294],
            staff=1,
            bar=0,
            attrs={"staff_position": "0"},
            attr_p={"staff_position": 0.99},
        )
        staves = [
            SimpleNamespace(bars=[0], y0=100.0, y1=164.0, sp=16.0),
            SimpleNamespace(bars=[1], y0=260.0, y1=324.0, sp=16.0),
        ]
        syms = [bar0, bar1, hijacked, normal]
        fixed = assign.fix_inside_staff_assignments(syms, staves, geometry.staff_band)
        self.assertEqual(fixed, 1)
        self.assertEqual(hijacked.staff, 0)
        self.assertEqual(hijacked.bar, 0)
        self.assertEqual(hijacked.attrs["staff_position"], "<na>")
        self.assertNotIn("staff_position", hijacked.attr_p)
        self.assertEqual(normal.staff, 1)

    def test_fix_ottava_staff_assignments_follows_the_printed_side(self):
        upper = _make_sym(0, "measure", "measure", [0, 100, 400, 164], staff=0, bar=0)
        lower = _make_sym(1, "measure", "measure", [0, 260, 400, 324], staff=1, bar=0)
        staves = [
            SimpleNamespace(bars=[0], y0=100.0, y1=164.0, sp=16.0),
            SimpleNamespace(bars=[1], y0=260.0, y1=324.0, sp=16.0),
        ]
        # 8va printed in the gap between the systems: below the upper staff, above the lower one.
        misplaced_8va = _make_sym(2, "octave_8a", "octave", [120, 200, 300, 215], staff=0, bar=0)
        # 8vb printed in the same gap, belonging to the staff above it.
        misplaced_8vb = _make_sym(3, "octave_8b", "octave", [320, 200, 380, 215], staff=1, bar=0)
        # Already above its own staff, and the generic class the writer resolves itself.
        placed = _make_sym(4, "octave_8a", "octave", [40, 70, 120, 82], staff=0, bar=0)
        generic = _make_sym(5, "octave_8", "octave", [160, 200, 240, 215], staff=0, bar=0)
        syms = [upper, lower, misplaced_8va, misplaced_8vb, placed, generic]

        fixed = assign.fix_ottava_staff_assignments(syms, staves, geometry.staff_band)

        self.assertEqual(fixed, 2)
        self.assertEqual((misplaced_8va.staff, misplaced_8va.bar), (1, 0))
        self.assertEqual((misplaced_8vb.staff, misplaced_8vb.bar), (0, 0))
        self.assertEqual((placed.staff, placed.bar), (0, 0))
        self.assertEqual((generic.staff, generic.bar), (0, 0))

    def test_fix_ottava_staff_assignments_needs_a_staff_beyond_the_bracket(self):
        only = _make_sym(0, "measure", "measure", [0, 100, 400, 164], staff=0, bar=0)
        staves = [SimpleNamespace(bars=[0], y0=100.0, y1=164.0, sp=16.0)]
        bottom = _make_sym(1, "octave_8a", "octave", [120, 200, 300, 215], staff=0, bar=0)

        fixed = assign.fix_ottava_staff_assignments([only, bottom], staves, geometry.staff_band)

        self.assertEqual(fixed, 0)
        self.assertEqual((bottom.staff, bottom.bar), (0, 0))

    def test_normalize_fast_beamed_runs_fixes_cross_staff_run(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 500, 124], staff=0, bar=0)
        bar1 = _make_sym(1, "measure", "measure", [0, 220, 500, 284], staff=1, bar=0)
        beam_box = (120, 150, 360, 180)
        beam = _make_sym(2, "beam", "beam", list(beam_box), staff=0, bar=0)

        note_boxes = []
        notes = []
        for idx in range(11):
            x0 = 128 + idx * 21
            if idx < 5:
                y0 = 266 - idx * 8
                staff = 1
            else:
                y0 = 116 - (idx - 5) * 8
                staff = 0
            box = (x0, y0, x0 + 12, y0 + 12)
            note_boxes.append(box)
            notes.append(_make_sym(10 + idx, "note_32nd", "note", list(box), staff=staff, bar=0))

        prev_note = _make_sym(30, "note_eighth", "note", [60, 250, 74, 264], staff=1, bar=0)
        next_note = _make_sym(31, "note_eighth", "note", [410, 70, 424, 84], staff=0, bar=0)

        gray_3 = _draw_beam_and_stems(520, 320, (120, 150, 360, 174), n_bars=3, note_boxes=note_boxes)
        gray = _draw_beam_and_stems(520, 320, beam_box, n_bars=4, note_boxes=note_boxes)

        syms = [bar0, bar1, beam, *notes, prev_note, next_note]
        tok = {
            0: {"time": {"v": "4/4", "p": 0.99}},
            1: {"time": {"v": "4/4", "p": 0.99}},
            30: {
                "cls": {"v": "note_eighth", "p": 0.99},
                "grace": {"v": "none", "p": 1.0},
                "dots": {"v": 0, "p": 1.0},
                "voice": {"v": 1, "p": 0.99},
                "onset": 2.0,
            },
            31: {
                "cls": {"v": "note_eighth", "p": 0.99},
                "grace": {"v": "none", "p": 1.0},
                "dots": {"v": 0, "p": 1.0},
                "voice": {"v": 1, "p": 0.99},
                "onset": 3.75,
            },
        }
        for idx, n in enumerate(notes):
            tok[n.i] = {
                "cls": {"v": "note_16th" if idx % 2 else "note_32nd", "p": 0.7},
                "grace": {"v": "acc" if idx >= 8 else "none", "p": 0.8},
                "tup": {"v": "none", "p": 0.9},
                "dots": {"v": 0, "p": 1.0},
                "voice": {"v": 2 if idx == 6 else 1, "p": 0.8},
                "pos": {"v": 19 if idx == 5 else 0, "p": 0.6},
                "onset": 3.0,
                "onset_beat_p": [0.1] * 4,
                "onset_frac_p": [0.1] * 12,
                "tup_p": [0.9, 0.1],
            }

        layout = SimpleNamespace(
            syms=syms,
            staves=[
                SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0),
                SimpleNamespace(bars=[1], y0=220.0, y1=284.0, sp=16.0),
            ],
            systems=[SimpleNamespace(staves=[0, 1])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)

        # A 3-beam 11-note group cannot fit in 1.0 beat as 32nds and must stay untouched.
        self.assertEqual(fast_runs.normalize_fast_beamed_runs(rd, gray_3), 0)

        changed = fast_runs.normalize_fast_beamed_runs(rd, gray)
        self.assertEqual(changed, 1)

        expected_onsets = [round((2.8125 + idx * 0.0625) * 64) / 64 for idx in range(11)]
        for idx, n in enumerate(notes):
            rec = tok[n.i]
            self.assertEqual(rec["cls"]["v"], "note_64th")
            self.assertEqual(rec["grace"]["v"], "none")
            self.assertEqual(rec["onset"], expected_onsets[idx])
            self.assertEqual(rec["voice"]["v"], 1)
            self.assertNotIn("onset_beat_p", rec)
            self.assertNotIn("onset_frac_p", rec)
            self.assertNotIn("tup_p", rec)

        self.assertEqual(tok[notes[5].i]["pos"]["v"], -4)

    def test_active_bar_beats_infers_continuation_page_meter(self):
        bars = [
            _make_sym(i, "measure", "measure", [i * 120, 60, (i + 1) * 120, 124], staff=0, bar=i)
            for i in range(4)
        ]
        notes = [
            _make_sym(10 + i, "note_eighth", "note", [i * 120 + 80, 80, i * 120 + 92, 92], staff=0, bar=i)
            for i in range(4)
        ]
        tok = {i: {"time": {"v": None, "p": 1.0}} for i in range(4)}
        for i in range(4):
            tok[10 + i] = {
                "cls": {"v": "note_eighth", "p": 0.99},
                "grace": {"v": "none", "p": 1.0},
                "tup": {"v": "none", "p": 1.0},
                "dots": {"v": 0, "p": 1.0},
                "onset": 1.0,
            }
        layout = SimpleNamespace(
            syms=[*bars, *notes],
            staves=[SimpleNamespace(bars=[0, 1, 2, 3], y0=60.0, y1=124.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertAlmostEqual(geometry.active_bar_beats(rd, 0, 2), 1.5)

    def test_fast_runs_skips_tuplet_passages(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 500, 124], staff=0, bar=0)
        beam_box = (100, 150, 320, 174)
        beam = _make_sym(1, "beam", "beam", list(beam_box), staff=0, bar=0)
        note_boxes = [(110 + idx * 32, 96, 122 + idx * 32, 108) for idx in range(7)]
        notes = [
            _make_sym(10 + idx, "note_32nd", "note", list(box), staff=0, bar=0)
            for idx, box in enumerate(note_boxes)
        ]
        gray = _draw_beam_and_stems(520, 240, beam_box, n_bars=3, note_boxes=note_boxes)
        tok = {0: {"time": {"v": "3/4", "p": 0.99}}}
        for idx, n in enumerate(notes):
            tok[n.i] = {
                "cls": {"v": "note_32nd", "p": 0.9},
                "grace": {"v": "none", "p": 1.0},
                "tup": {"v": "other", "p": 0.95},
                "dots": {"v": 0, "p": 1.0},
                "voice": {"v": 1, "p": 0.99},
                "onset": 1.0 + idx * 0.04,
            }
        layout = SimpleNamespace(
            syms=[bar0, beam, *notes],
            staves=[SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertEqual(fast_runs.normalize_fast_beamed_runs(rd, gray), 0)
        self.assertEqual(tok[10]["tup"]["v"], "other")
        self.assertEqual(tok[10]["cls"]["v"], "note_32nd")

    def test_fast_runs_preserves_second_chords_and_parallel_two_hand_beams(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 500, 124], staff=0, bar=0)
        bar1 = _make_sym(1, "measure", "measure", [0, 220, 500, 284], staff=1, bar=0)
        beam_box = (100, 160, 320, 184)
        beam = _make_sym(2, "beam", "beam", list(beam_box), staff=0, bar=0)
        # Four 32nd-note beats with simultaneous bass notes at matching x-columns + a staggered 2nd chord.
        note_boxes = []
        notes = []
        tok = {
            0: {"time": {"v": "3/8", "p": 0.99}},
            1: {"time": {"v": "3/8", "p": 0.99}},
        }
        sym_id = 10
        for idx in range(4):
            x = 120 + idx * 50
            # Treble dyad staggered by 0.9 * sp (second interval) at same onset.
            b_a = (x, 96, x + 12, 108)
            b_b = (x + 14, 88, x + 26, 100)
            b_lh = (x + 2, 244, x + 14, 256)
            for box, st, ch in ((b_a, 0, 0.0), (b_b, 0, 0.98), (b_lh, 1, 0.0)):
                note_boxes.append(box)
                notes.append(_make_sym(sym_id, "note_32nd", "note", list(box), staff=st, bar=0))
                tok[sym_id] = {
                    "cls": {"v": "note_32nd", "p": 0.95},
                    "grace": {"v": "none", "p": 1.0},
                    "tup": {"v": "none", "p": 1.0},
                    "dots": {"v": 0, "p": 1.0},
                    "voice": {"v": 1, "p": 0.99},
                    "onset": 1.0 + idx * 0.125,
                    "chord": ch,
                }
                sym_id += 1
        gray = _draw_beam_and_stems(520, 320, beam_box, n_bars=3, note_boxes=note_boxes)
        layout = SimpleNamespace(
            syms=[bar0, bar1, beam, *notes],
            staves=[
                SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0),
                SimpleNamespace(bars=[1], y0=220.0, y1=284.0, sp=16.0),
            ],
            systems=[SimpleNamespace(staves=[0, 1])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertEqual(fast_runs.normalize_fast_beamed_runs(rd, gray), 0)
        self.assertEqual(tok[11]["chord"], 0.98)
        self.assertEqual(tok[10]["cls"]["v"], "note_32nd")

    def test_fix_inside_staff_positions_snaps_outliers(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 100, 400, 164], staff=0, bar=0)
        # Middle line y=132, sp=16 (half-space=8). cy=124 -> implied = +1.
        outlier = _make_sym(1, "note_eighth", "note", [100, 118, 114, 130], staff=0, bar=0)
        normal = _make_sym(2, "note_eighth", "note", [140, 126, 154, 138], staff=0, bar=0)
        layout = SimpleNamespace(
            syms=[bar0, outlier, normal],
            staves=[SimpleNamespace(bars=[0], y0=100.0, y1=164.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        tok = {
            1: {"pos": {"v": -24, "p": 0.65}},
            2: {"pos": {"v": 0, "p": 0.99}},
        }
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertEqual(assign.fix_inside_staff_positions(rd), 1)
        self.assertEqual(tok[1]["pos"]["v"], 1)
        self.assertEqual(tok[2]["pos"]["v"], 0)

    def test_active_clef_tracks_mid_bar_changes_and_offsets(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 100, 200, 164], staff=0, bar=0)
        bar1 = _make_sym(1, "measure", "measure", [200, 100, 400, 164], staff=0, bar=1)
        mid_clef = _make_sym(2, "clef_G2", "clef", [120, 100, 140, 164], staff=0, bar=0)
        layout = SimpleNamespace(
            syms=[bar0, bar1, mid_clef],
            staves=[SimpleNamespace(bars=[0, 1], y0=100.0, y1=164.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        tok = {0: {"clef": {"v": "F4"}}, 1: {"clef": {"v": None}}}
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertEqual(geometry.active_clef(rd, 0, 0, 80.0), "F4")
        self.assertEqual(geometry.active_clef(rd, 0, 0, 160.0), "G2")
        self.assertEqual(geometry.active_clef(rd, 0, 1, 250.0), "G2")
        self.assertEqual(geometry.clef_step_offset("G2", "G2"), 0)
        self.assertEqual(geometry.clef_step_offset("F4", "G2"), -12)

    def test_normalize_beamed_triplets_fixes_cross_staff_and_incomplete_triplet(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 500, 124], staff=0, bar=0)
        bar1 = _make_sym(1, "measure", "measure", [0, 220, 500, 284], staff=1, bar=0)
        # Cross-staff 2+1 triplet on beat 3 (x=300..400), both staves in G2.
        beam_box = (300, 150, 400, 158)
        beam = _make_sym(2, "beam", "beam", list(beam_box), staff=0, bar=0)
        tnum = _make_sym(3, "tupletNum", "tupletNum", [345, 162, 355, 178], staff=0, bar=0)
        n0 = _make_sym(10, "note_eighth", "note", [304, 224, 318, 238], staff=1, bar=0)
        n1 = _make_sym(11, "note_eighth", "note", [344, 96, 358, 110], staff=0, bar=0)
        n2 = _make_sym(12, "note_eighth", "note", [384, 88, 398, 102], staff=0, bar=0)

        # Incomplete 2-note triplet on staff 1 beat 0 (x=40..130).
        beam2_box = (40, 200, 130, 208)
        beam2 = _make_sym(4, "beam", "beam", list(beam2_box), staff=1, bar=0)
        tnum2 = _make_sym(5, "tupletNum", "tupletNum", [80, 180, 90, 196], staff=1, bar=0)
        m0 = _make_sym(20, "note_eighth", "note", [44, 240, 58, 254], staff=1, bar=0)
        m2 = _make_sym(21, "note_eighth", "note", [114, 232, 128, 246], staff=1, bar=0)

        gray = np.full((320, 520), 255, dtype=np.uint8)
        g1 = _draw_beam_and_stems(
            520, 320, beam_box, n_bars=1, note_boxes=[tuple(int(v) for v in n.box) for n in (n0, n1, n2)]
        )
        g2 = _draw_beam_and_stems(
            520, 320, beam2_box, n_bars=1, note_boxes=[tuple(int(v) for v in n.box) for n in (m0, m2)]
        )
        gray = np.minimum(gray, np.minimum(g1, g2))

        tok = {
            0: {"time": {"v": "4/4"}, "clef": {"v": "G2"}},
            1: {"time": {"v": "4/4"}, "clef": {"v": "G2"}},
            10: {"cls": {"v": "note_eighth"}, "tup": {"v": "none"}, "voice": {"v": 1}, "pos": {"v": 4}, "onset": 3.0},
            11: {"cls": {"v": "note_eighth"}, "tup": {"v": "3/2"}, "voice": {"v": 1}, "pos": {"v": 7}, "onset": 3.3333},
            12: {"cls": {"v": "note_eighth"}, "tup": {"v": "3/2"}, "voice": {"v": 2}, "pos": {"v": 8}, "onset": 3.6667},
            20: {"cls": {"v": "note_eighth"}, "tup": {"v": "none"}, "voice": {"v": 1}, "pos": {"v": -6}, "onset": 0.0},
            21: {"cls": {"v": "note_eighth"}, "tup": {"v": "3/2"}, "voice": {"v": 1}, "pos": {"v": -3}, "onset": 0.6667},
        }
        layout = SimpleNamespace(
            syms=[bar0, bar1, beam, tnum, beam2, tnum2, n0, n1, n2, m0, m2],
            staves=[
                SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0),
                SimpleNamespace(bars=[1], y0=220.0, y1=284.0, sp=16.0),
            ],
            systems=[SimpleNamespace(staves=[0, 1])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)

        incomplete = triplets.normalize_beamed_triplets(rd, gray)
        self.assertEqual(len(incomplete), 1)
        self.assertEqual(incomplete[0], triplets.IncompleteTripletSpec(1, 2, 0.0))

        # Cross-staff triplet migrated n0 onto staff 0 with identical pitch pos=4 and unified voice.
        self.assertEqual(n0.staff, 0)
        for s_el, expected_on in ((n0, 3.0), (n1, 3.3333), (n2, 3.6667)):
            self.assertEqual(tok[s_el.i]["tup"]["v"], "3/2")
            self.assertEqual(tok[s_el.i]["voice"]["v"], 1)
            self.assertAlmostEqual(tok[s_el.i]["onset"], expected_on, places=3)

        # Incomplete triplet XML repair replaces the 1/3-beat forward with a triplet eighth rest.
        sample_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
            '<part id="P1"><measure number="1"><attributes><divisions>24</divisions></attributes>'
            "<note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration>"
            "<voice>5</voice><type>eighth</type>"
            "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>"
            "<staff>2</staff></note>"
            "<forward><duration>8</duration></forward>"
            "<note><pitch><step>G</step><octave>4</octave></pitch><duration>8</duration>"
            "<voice>5</voice><type>eighth</type>"
            "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>"
            "<staff>2</staff></note>"
            "</measure></part></score-partwise>"
        )
        upgraded = triplets.apply_incomplete_triplet_xml(sample_xml, incomplete)
        self.assertNotIn("<forward>", upgraded)
        self.assertIn("<rest />", upgraded)
        self.assertIn('type="start"', upgraded)
        self.assertIn('type="stop"', upgraded)

    def test_normalize_two_note_tremolos_and_xml_upgrade(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 400, 124], staff=0, bar=0)
        beam_box = (120, 100, 260, 126)
        beam = _make_sym(1, "beam", "beam", list(beam_box), staff=0, bar=0)
        n1 = _make_sym(10, "note_32nd", "note", [116, 62, 134, 78], staff=0, bar=0)
        d1 = _make_sym(11, "dots_1", "dots", [140, 66, 148, 74], staff=0, bar=0)
        n2 = _make_sym(12, "note_half", "note", [254, 42, 272, 58], staff=0, bar=0)
        d2 = _make_sym(13, "dots_1", "dots", [278, 46, 286, 54], staff=0, bar=0)
        prev = _make_sym(20, "note_quarter", "note", [40, 62, 56, 78], staff=0, bar=0)

        gray = _draw_beam_and_stems(420, 180, beam_box, n_bars=3, note_boxes=[])
        # Draw hollow outlines for n1 and n2 (bright white centers).
        for n in (n1, n2):
            x0, y0, x1, y1 = (int(v) for v in n.box)
            gray[y0:y1, x0:x1] = 0
            gray[y0 + 3 : y1 - 3, x0 + 3 : x1 - 3] = 255

        tok = {
            0: {"time": {"v": "4/4"}},
            10: {"cls": {"v": "note_32nd"}, "dots": {"v": 0}, "voice": {"v": 1}, "onset": 1.0},
            12: {"cls": {"v": "note_half"}, "dots": {"v": 1}, "voice": {"v": 1}, "onset": 1.5},
            20: {"cls": {"v": "note_quarter"}, "dots": {"v": 0}, "voice": {"v": 1}, "onset": 0.0},
        }
        layout = SimpleNamespace(
            syms=[bar0, beam, n1, d1, n2, d2, prev],
            staves=[SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)

        specs = tremolos.normalize_two_note_tremolos(rd, gray)
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(
            spec,
            tremolos.TremoloSpec(
                measure_number=1,
                staff_in_part=1,
                onset_start=1.0,
                onset_stop=2.5,
                half_beats=1.5,
                printed_type="half",
                printed_dots=1,
                bars=3,
            ),
        )
        self.assertEqual(tok[10]["cls"]["v"], "note_quarter")
        self.assertEqual(tok[10]["dots"]["v"], 1)
        self.assertEqual(tok[10]["onset"], 1.0)
        self.assertEqual(tok[12]["onset"], 2.5)

        sample_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
            '<part id="P1"><measure number="1"><attributes><divisions>24</divisions></attributes>'
            "<forward><duration>24</duration></forward>"
            "<note><pitch><step>C</step><octave>6</octave></pitch><duration>36</duration>"
            "<voice>1</voice><type>quarter</type><dot/><staff>1</staff></note>"
            "<note><pitch><step>C</step><octave>7</octave></pitch><duration>36</duration>"
            "<voice>1</voice><type>quarter</type><dot/><staff>1</staff></note>"
            "</measure></part></score-partwise>"
        )
        upgraded = tremolos.apply_tremolo_xml(sample_xml, specs)
        self.assertNotIn("<forward>", upgraded)
        self.assertIn("<rest />", upgraded)
        self.assertIn("<type>half</type>", upgraded)
        self.assertIn("<actual-notes>2</actual-notes>", upgraded)
        self.assertIn('<tremolo type="start">3</tremolo>', upgraded)
        self.assertIn('<tremolo type="stop">3</tremolo>', upgraded)

    def test_split_untyped_rests_xml_splits_combined_trailing_rest(self):
        sample_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
            '<part id="P1"><measure number="1"><attributes><divisions>48</divisions></attributes>'
            "<note><rest/><duration>132</duration><voice>5</voice><staff>2</staff></note>"
            "</measure></part></score-partwise>"
        )
        split = fast_runs.split_untyped_rests_xml(sample_xml, {1})
        self.assertNotIn("<duration>132</duration>", split)
        self.assertIn("<duration>96</duration>", split)
        self.assertIn("<type>half</type>", split)
        self.assertIn("<duration>36</duration>", split)
        self.assertIn("<type>eighth</type>", split)
        self.assertIn("<dot />", split)

    def test_split_untyped_rests_xml_preserves_print_object_no(self):
        sample_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0">'
            '<part id="P1"><measure number="1"><attributes><divisions>48</divisions></attributes>'
            '<note print-object="no"><rest/><duration>120</duration><voice>1</voice><staff>1</staff></note>'
            "</measure></part></score-partwise>"
        )
        split = fast_runs.split_untyped_rests_xml(sample_xml, {1})
        self.assertIn('print-object="no"', split)
        self.assertEqual(split.count('print-object="no"'), 2)

    def test_fast_runs_preserves_single_staff_32nd_and_mixed_eighth_turn(self):
        # Single-staff 6-note 32nd arpeggio in 9/16 where raw neighbor onset leaves 0.625 avail beats
        # must stay note_32nd (not downgrade to note_64th).
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 500, 124], staff=0, bar=0)
        beam_box = (40, 150, 200, 174)
        beam = _make_sym(1, "beam", "beam", list(beam_box), staff=0, bar=0)
        note_boxes = [(45 + idx * 24, 96, 57 + idx * 24, 108) for idx in range(6)]
        notes = [
            _make_sym(10 + idx, "note_32nd", "note", list(box), staff=0, bar=0)
            for idx, box in enumerate(note_boxes)
        ]
        anchor = _make_sym(20, "note_32nd", "note", [230, 96, 242, 108], staff=0, bar=0)
        gray = _draw_beam_and_stems(520, 240, beam_box, n_bars=3, note_boxes=note_boxes)
        tok = {
            0: {"time": {"v": "9/16", "p": 0.99}},
            20: {"cls": {"v": "note_32nd", "p": 0.95}, "grace": {"v": "none", "p": 1.0}, "onset": 0.625},
        }
        for idx, n in enumerate(notes):
            tok[n.i] = {
                "cls": {"v": "note_32nd", "p": 0.95},
                "grace": {"v": "none", "p": 1.0},
                "tup": {"v": "none", "p": 1.0},
                "dots": {"v": 0, "p": 1.0},
                "voice": {"v": 1, "p": 0.99},
                "onset": 0.0 if idx < 2 else idx * 0.125,
            }
        layout = SimpleNamespace(
            syms=[bar0, beam, *notes, anchor],
            staves=[SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertEqual(fast_runs.normalize_fast_beamed_runs(rd, gray), 0)
        self.assertEqual(tok[10]["cls"]["v"], "note_32nd")

        # Single-staff mixed eighth + four 32nd notes sharing a top beam must not flatten the eighth.
        tok[10]["cls"] = {"v": "note_eighth", "p": 0.96}
        tok[10]["onset"] = 0.0
        for idx in range(1, 5):
            tok[10 + idx]["onset"] = 0.5 + (idx - 1) * 0.125
        tok[15]["onset"] = 0.5  # noisy onset forces has_bad_onsets=True
        self.assertEqual(fast_runs.normalize_fast_beamed_runs(rd, gray), 0)
        self.assertEqual(tok[10]["cls"]["v"], "note_eighth")

    def test_triplets_skips_complete_triplet_with_detached_third_note(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 400, 124], staff=0, bar=0)
        beam_box = (80, 140, 180, 150)
        beam = _make_sym(1, "beam", "beam", list(beam_box), staff=0, bar=0)
        tnum = _make_sym(2, "tupletNum", "tuplet", [120, 155, 134, 170], staff=0, bar=0)
        # First note missed stem-to-beam check (no stem drawn), remaining 2 attached.
        n0 = _make_sym(10, "note_eighth", "note", [50, 96, 62, 108], staff=0, bar=0)
        n1 = _make_sym(11, "note_eighth", "note", [100, 96, 112, 108], staff=0, bar=0)
        n2 = _make_sym(12, "note_eighth", "note", [150, 96, 162, 108], staff=0, bar=0)
        gray = _draw_beam_and_stems(420, 200, beam_box, n_bars=1, note_boxes=[(100, 96, 112, 108), (150, 96, 162, 108)])
        tok = {
            0: {"time": {"v": "3/4", "p": 0.99}},
            10: {"cls": {"v": "note_eighth", "p": 0.99}, "grace": {"v": "none"}, "tup": {"v": "3/2"}, "voice": {"v": 1}, "onset": 0.0},
            11: {"cls": {"v": "note_eighth", "p": 0.99}, "grace": {"v": "none"}, "tup": {"v": "3/2"}, "voice": {"v": 1}, "onset": 0.3333},
            12: {"cls": {"v": "note_eighth", "p": 0.99}, "grace": {"v": "none"}, "tup": {"v": "3/2"}, "voice": {"v": 1}, "onset": 0.6667},
        }
        layout = SimpleNamespace(
            syms=[bar0, beam, tnum, n0, n1, n2],
            staves=[SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)
        self.assertEqual(triplets.normalize_beamed_triplets(rd, gray), [])
        self.assertEqual(tok[11]["voice"]["v"], 1)

    def test_adaptive_thresholds_work_on_tinted_scan(self):
        # Simulated yellowed scan: paper background=195, ink=60.
        gray = np.full((140, 200), 195, dtype=np.uint8)
        for b_idx in range(3):
            y = 30 + b_idx * 8
            gray[y : y + 4, 20:180] = 60
        self.assertEqual(geometry.count_beam_bars(gray, [20, 30, 180, 62], sp=16.0), 3)

        # Hollow notehead on tinted paper (outline=60, interior=190).
        gray[80:96, 50:68] = 60
        gray[83:93, 53:65] = 190
        self.assertTrue(geometry.is_hollow_notehead(gray, [50, 80, 68, 96]))
        # Solid notehead on tinted paper (all 60).
        gray[80:96, 100:118] = 60
        self.assertFalse(geometry.is_hollow_notehead(gray, [100, 80, 118, 96]))

    def test_tremolo_picks_free_voice_when_voice_one_is_busy(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 400, 124], staff=0, bar=0)
        beam_box = (80, 100, 220, 126)
        beam = _make_sym(1, "beam", "beam", list(beam_box), staff=0, bar=0)
        n1 = _make_sym(10, "note_half", "note", [76, 80, 94, 96], staff=0, bar=0)
        n2 = _make_sym(11, "note_half", "note", [214, 88, 232, 104], staff=0, bar=0)
        # Voice 1 holds a whole note across the entire bar.
        melody = _make_sym(20, "note_whole", "note", [40, 50, 56, 66], staff=0, bar=0)

        gray = _draw_beam_and_stems(420, 180, beam_box, n_bars=3, note_boxes=[])
        for n in (n1, n2):
            x0, y0, x1, y1 = (int(v) for v in n.box)
            gray[y0:y1, x0:x1] = 0
            gray[y0 + 3 : y1 - 3, x0 + 3 : x1 - 3] = 255

        tok = {
            0: {"time": {"v": "4/4"}},
            10: {"cls": {"v": "note_half"}, "dots": {"v": 0}, "voice": {"v": 2}, "onset": 0.0},
            11: {"cls": {"v": "note_half"}, "dots": {"v": 0}, "voice": {"v": 2}, "onset": 1.0},
            20: {"cls": {"v": "note_whole"}, "dots": {"v": 0}, "voice": {"v": 1}, "onset": 0.0},
        }
        layout = SimpleNamespace(
            syms=[bar0, beam, n1, n2, melody],
            staves=[SimpleNamespace(bars=[0], y0=60.0, y1=124.0, sp=16.0)],
            systems=[SimpleNamespace(staves=[0])],
        )
        rd = SimpleNamespace(layout=layout, tok=tok)
        specs = tremolos.normalize_two_note_tremolos(rd, gray)
        self.assertEqual(len(specs), 1)
        self.assertEqual(tok[10]["voice"]["v"], 2)
        self.assertEqual(tok[11]["voice"]["v"], 2)

    def test_install_hooks_is_idempotent_and_patches_modules(self):
        fake_front = types.ModuleType("copisteria.front")
        calls = []

        def orig_assign(syms, staves, only=None):
            calls.append("orig_assign")

        fake_front._assign = orig_assign
        fake_front._band = geometry.staff_band

        def orig_ink(page, gray, syms):
            return []

        fake_front._ink_staves_from = orig_ink

        fake_revise = types.ModuleType("copisteria.revise")

        def orig_read_revised(*args, **kwargs):
            calls.append("orig_read")
            return SimpleNamespace(layout=None, tok=None)

        fake_revise.read_revised = orig_read_revised

        fake_write = types.ModuleType("copisteria.write")

        def orig_write(rd, *args, **kwargs):
            calls.append("orig_write")
            return "<score-partwise/>"

        fake_write.write = orig_write

        fake_pipeline = types.ModuleType("copisteria.pipeline")
        fake_pipeline.read_revised = orig_read_revised
        fake_pipeline.write = fake_write

        fake_pkg = types.ModuleType("copisteria")
        fake_pkg.front = fake_front
        fake_pkg.revise = fake_revise
        fake_pkg.write = fake_write
        fake_pkg.pipeline = fake_pipeline

        fake_modules = {
            "copisteria": fake_pkg,
            "copisteria.front": fake_front,
            "copisteria.revise": fake_revise,
            "copisteria.write": fake_write,
            "copisteria.pipeline": fake_pipeline,
        }
        expected = {
            "assign": True,
            "fast_runs": True,
            "tremolos": True,
            "triplets": True,
            "staves": True,
            "octaves": True,
        }
        with (
            patch.dict(sys.modules, fake_modules),
            patch.object(omr_hooks, "_HOOKS_INSTALLED", False),
        ):
            status = omr_hooks.install_hooks()
            self.assertEqual(status, expected)
            self.assertIsNot(fake_front._assign, orig_assign)
            self.assertIsNot(fake_front._ink_staves_from, orig_ink)
            self.assertIs(fake_revise.read_revised, fake_pipeline.read_revised)
            self.assertIsNot(fake_write.write, orig_write)

            wrapped_assign = fake_front._assign
            wrapped_ink = fake_front._ink_staves_from
            self.assertEqual(omr_hooks.install_hooks(), expected)
            self.assertIs(fake_front._assign, wrapped_assign)
            self.assertIs(fake_front._ink_staves_from, wrapped_ink)

            fake_front._assign([], [])
            rd = fake_pipeline.read_revised()
            self.assertEqual(fake_write.write(rd), "<score-partwise/>")
            self.assertEqual(calls, ["orig_assign", "orig_read", "orig_write"])

    def test_install_hooks_skips_native_fork_features_but_keeps_vector_octaves(self):
        fake_front = types.ModuleType("copisteria.front")

        def orig_assign(syms, staves, only=None):
            return None

        def orig_ink(page, gray, syms):
            return []

        fake_front._assign = orig_assign
        fake_front._band = geometry.staff_band
        fake_front._ink_staves_from = orig_ink

        fake_stave_mod = types.ModuleType("copisteria.vision.page.staves")

        def orig_group_staves(*args, **kwargs):
            return []

        fake_stave_mod.group_staves = orig_group_staves

        fake_revise = types.ModuleType("copisteria.revise")

        def orig_read_revised(*args, **kwargs):
            return SimpleNamespace(layout=None, tok=None)

        fake_revise.read_revised = orig_read_revised

        fake_write = types.ModuleType("copisteria.write")

        def orig_write(rd, *args, **kwargs):
            return "<score-partwise/>"

        def orig_attach(*args, **kwargs):
            return None

        def orig_chop(evs, cut):
            return evs

        fake_write.write = orig_write
        fake_write._attach = orig_attach
        fake_write._chop = orig_chop

        fake_pipeline = types.ModuleType("copisteria.pipeline")
        fake_pipeline.read_revised = orig_read_revised
        fake_pipeline.write = fake_write

        fake_fixes = types.ModuleType("copisteria.scorepipe_fixes")
        fake_fixes.FIX_FLAGS = {
            "assign_inside_staff": True,
            "assign_ottava_staff": True,
            "inside_staff_positions": False,
            "restore_dropped_staves": True,
            "grand_staff_brace_recovery": True,
            "fast_runs": False,
            "tremolos": True,
            "triplets": False,
            "outlier_pitch_guard": True,
        }

        fake_pkg = types.ModuleType("copisteria")
        fake_pkg.front = fake_front
        fake_pkg.revise = fake_revise
        fake_pkg.write = fake_write
        fake_pkg.pipeline = fake_pipeline
        fake_pkg.scorepipe_fixes = fake_fixes
        fake_pkg.FORK_FEATURES = frozenset({
            "non_overlapping_staves",
            "ink_staves_coverage_guard",
            "restore_dropped_staves",
            "grand_staff_brace_recovery",
            "mid_bar_clef_state",
            "cross_voice_spanners",
            "assign_inside_staff",
            "assign_ottava_staff",
            "outlier_pitch_guard",
            "tremolos",
            "chop_preserve_spanners",
            "expression_dash_octave_guard",
            "dedupe_spanners",
        })

        fake_modules = {
            "copisteria": fake_pkg,
            "copisteria.front": fake_front,
            "copisteria.revise": fake_revise,
            "copisteria.write": fake_write,
            "copisteria.pipeline": fake_pipeline,
            "copisteria.scorepipe_fixes": fake_fixes,
            "copisteria.vision.page.staves": fake_stave_mod,
        }
        with (
            patch.dict(sys.modules, fake_modules),
            patch.object(omr_hooks, "_HOOKS_INSTALLED", False),
        ):
            status = omr_hooks.install_hooks()
            self.assertEqual(
                status,
                {
                    "assign": True,
                    "fast_runs": True,
                    "tremolos": True,
                    "triplets": True,
                    "staves": True,
                    "octaves": True,
                },
            )
            # Zero monkey-patching on all 6 engine-owned entrypoints (including default-off opt-ins).
            self.assertIs(fake_front._assign, orig_assign)
            self.assertIs(fake_front._ink_staves_from, orig_ink)
            self.assertIs(fake_stave_mod.group_staves, orig_group_staves)
            self.assertIs(fake_revise.read_revised, orig_read_revised)
            self.assertIs(fake_write._attach, orig_attach)
            self.assertIs(fake_write._chop, orig_chop)
            # PDF-vector octave reconciliation remains wrapped on write.write
            self.assertIsNot(fake_write.write, orig_write)

    def test_runner_appends_repo_root_and_honors_disable_env(self):
        fake_pipeline = types.ModuleType("copisteria.pipeline")
        seen_argv = []
        fake_pipeline.main = lambda argv=None: (seen_argv.append(argv), 0)[1]
        fake_pkg = types.ModuleType("copisteria")
        fake_pkg.pipeline = fake_pipeline

        repo_root = str(Path(runner.__file__).resolve().parents[2])
        with (
            patch.dict(sys.modules, {"copisteria": fake_pkg, "copisteria.pipeline": fake_pipeline}),
            patch.dict(os.environ, {"SCOREPIPE_NO_OMR_HOOKS": "1"}),
            patch.object(omr_hooks, "install_hooks") as install_mock,
        ):
            code = runner.main(["p01.png", "--out", "out"])

        self.assertEqual(code, 0)
        self.assertEqual(seen_argv, [["p01.png", "--out", "out"]])
        install_mock.assert_not_called()
        self.assertTrue(
            any(
                os.path.normcase(os.path.abspath(entry or "."))
                == os.path.normcase(os.path.abspath(repo_root))
                for entry in sys.path
            )
        )


if __name__ == "__main__":
    unittest.main()
