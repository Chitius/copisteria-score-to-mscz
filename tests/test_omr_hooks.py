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
from scorepipe.omr_hooks import assign, fast_runs, geometry, runner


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
        self.assertEqual(
            fast_runs.pick_run_duration(11, bars=3, avail_beats=1.0), ("note_64th", 0.0625)
        )
        self.assertEqual(
            fast_runs.pick_run_duration(8, bars=4, avail_beats=1.0), ("note_64th", 0.0625)
        )
        self.assertIsNone(fast_runs.pick_run_duration(20, bars=3, avail_beats=1.0))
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

    def test_normalize_fast_beamed_runs_fixes_cross_staff_run(self):
        bar0 = _make_sym(0, "measure", "measure", [0, 60, 500, 124], staff=0, bar=0)
        bar1 = _make_sym(1, "measure", "measure", [0, 220, 500, 284], staff=1, bar=0)
        beam_box = (120, 150, 360, 176)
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

        gray = _draw_beam_and_stems(520, 320, beam_box, n_bars=3, note_boxes=note_boxes)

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

    def test_install_hooks_is_idempotent_and_patches_modules(self):
        fake_front = types.ModuleType("copisteria.front")
        calls = []

        def orig_assign(syms, staves, only=None):
            calls.append("orig_assign")

        fake_front._assign = orig_assign
        fake_front._band = geometry.staff_band

        fake_revise = types.ModuleType("copisteria.revise")

        def orig_read_revised(*args, **kwargs):
            calls.append("orig_read")
            return SimpleNamespace(layout=None, tok=None)

        fake_revise.read_revised = orig_read_revised

        fake_pipeline = types.ModuleType("copisteria.pipeline")
        fake_pipeline.read_revised = orig_read_revised

        fake_pkg = types.ModuleType("copisteria")
        fake_pkg.front = fake_front
        fake_pkg.revise = fake_revise
        fake_pkg.pipeline = fake_pipeline

        fake_modules = {
            "copisteria": fake_pkg,
            "copisteria.front": fake_front,
            "copisteria.revise": fake_revise,
            "copisteria.pipeline": fake_pipeline,
        }
        with (
            patch.dict(sys.modules, fake_modules),
            patch.object(omr_hooks, "_HOOKS_INSTALLED", False),
        ):
            status = omr_hooks.install_hooks()
            self.assertEqual(status, {"assign": True, "fast_runs": True})
            self.assertIsNot(fake_front._assign, orig_assign)
            self.assertIs(fake_revise.read_revised, fake_pipeline.read_revised)

            wrapped_assign = fake_front._assign
            self.assertEqual(omr_hooks.install_hooks(), {"assign": True, "fast_runs": True})
            self.assertIs(fake_front._assign, wrapped_assign)

            fake_front._assign([], [])
            fake_pipeline.read_revised()
            self.assertEqual(calls, ["orig_assign", "orig_read"])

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
