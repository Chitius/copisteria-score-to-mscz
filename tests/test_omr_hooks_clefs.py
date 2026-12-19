"""Unit tests for the barline-copy clef hook."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from scorepipe.omr_hooks import clefs


def _sym(idx: int, cls: str, fam: str, cx: float, *, staff: int = 0, bar: int = 0):
    return SimpleNamespace(i=idx, cls=cls, fam=fam, cx=cx, cy=0.0, staff=staff, bar=bar)


def _reading(systems: list[dict]) -> SimpleNamespace:
    """A minimal reading.

    ``systems`` is one dict per system with ``bars`` (the bar-head records of the staff row)
    and ``syms`` (the symbols printed in that system).
    """
    tok: dict[int, dict] = {}
    staves = []
    system_objects = []
    next_id = 100
    for system_index, spec in enumerate(systems):
        head_ids = []
        for record in spec["bars"]:
            head_ids.append(next_id)
            tok[next_id] = record
            next_id += 1
        staves.append(SimpleNamespace(bars=head_ids))
        system_objects.append(SimpleNamespace(staves=[system_index]))
    syms = [s for spec in systems for s in spec.get("syms", [])]
    layout = SimpleNamespace(systems=system_objects, staves=staves, syms=syms)
    return SimpleNamespace(layout=layout, tok=tok)


class FixBarlineClefCopiesTest(unittest.TestCase):
    def test_change_printed_inside_the_bar_does_not_become_the_bar_clef(self):
        # Bar 0 opens in F4.  Bar 1's head record says G2, but the printed G2 sits after the
        # bar's first note at x=120: the bar really opens in F4.
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "F4"}}, {"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "note_quarter", "note", 120.0, bar=0),
                        _sym(2, "note_eighth", "note", 120.0, bar=1),
                        _sym(3, "clef_G2", "clef", 108.0, bar=1),
                        _sym(4, "clef_G2", "clef", 200.0, bar=1),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 1)
        self.assertEqual(reading.tok[101]["clef"]["v"], "F4")

    def test_a_real_barline_change_is_left_alone(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "F4"}}, {"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "note_quarter", "note", 120.0, bar=0),
                        _sym(2, "clef_G2", "clef", 108.0, bar=1),
                        _sym(3, "note_eighth", "note", 120.0, bar=1),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 0)
        self.assertEqual(reading.tok[101]["clef"]["v"], "G2")

    def test_the_clef_carries_across_the_system_break(self):
        # Each staff object only knows the bars of its own system; the bar that opens the
        # second system has no previous bar to ask, so the F4 of the first system must carry.
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "G2"}}, {"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "note_quarter", "note", 120.0, bar=0),
                        _sym(2, "clef_G2", "clef", 210.0, bar=0),
                        _sym(3, "clef_F4", "clef", 380.0, bar=1),
                        _sym(4, "note_quarter", "note", 120.0, bar=1),
                    ],
                },
                {
                    "bars": [{"clef": {"v": "G2"}}, {"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(5, "note_eighth", "note", 120.0, staff=1, bar=0),
                        _sym(6, "clef_G2", "clef", 108.0, staff=1, bar=0),
                        _sym(7, "clef_G2", "clef", 210.0, staff=1, bar=0),
                    ],
                },
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 1)
        self.assertEqual(reading.tok[102]["clef"]["v"], "F4")

    def test_the_opening_bar_has_no_inherited_clef_to_restore(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "note_quarter", "note", 120.0),
                        _sym(2, "clef_G2", "clef", 200.0),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 0)
        self.assertEqual(reading.tok[100]["clef"]["v"], "G2")

    def test_a_bar_that_repeats_the_clef_in_force_is_not_touched(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "G2"}}, {"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "note_quarter", "note", 120.0, bar=0),
                        _sym(2, "note_eighth", "note", 120.0, bar=1),
                        _sym(3, "clef_G2", "clef", 210.0, bar=1),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 0)

    def test_an_empty_bar_is_skipped(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "F4"}}, {"clef": {"v": "G2"}}],
                    "syms": [_sym(1, "clef_G2", "clef", 200.0, bar=1)],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 0)

    def test_opening_bar_with_pre_clef_and_mid_clef_uses_pre_clef(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "clef_F4", "clef", 90.0, bar=0),
                        _sym(2, "note_quarter", "note", 120.0, bar=0),
                        _sym(3, "clef_G2", "clef", 200.0, bar=0),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 1)
        self.assertEqual(reading.tok[100]["clef"]["v"], "F4")

    def test_round_trip_clef_change_starting_in_pre_clef_is_kept(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "F4"}}, {"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "note_quarter", "note", 120.0, bar=0),
                        _sym(2, "clef_G2", "clef", 100.0, bar=1),
                        _sym(3, "note_quarter", "note", 120.0, bar=1),
                        _sym(4, "clef_F4", "clef", 180.0, bar=1),
                        _sym(5, "clef_G2", "clef", 240.0, bar=1),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 0)
        self.assertEqual(reading.tok[101]["clef"]["v"], "G2")

    def test_multiple_pre_clefs_uses_last_opening_clef(self):
        reading = _reading(
            [
                {
                    "bars": [{"clef": {"v": "G2"}}],
                    "syms": [
                        _sym(1, "clef_G2", "clef", 70.0, bar=0),
                        _sym(2, "clef_F4", "clef", 95.0, bar=0),
                        _sym(3, "note_quarter", "note", 120.0, bar=0),
                        _sym(4, "clef_G2", "clef", 200.0, bar=0),
                    ],
                }
            ]
        )
        self.assertEqual(clefs.fix_barline_clef_copies(reading), 1)
        self.assertEqual(reading.tok[100]["clef"]["v"], "F4")


if __name__ == "__main__":
    unittest.main()
