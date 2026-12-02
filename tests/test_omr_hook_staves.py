"""Unit tests for the staff-restoring OMR hook (``scorepipe.omr_hooks.staves``)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scorepipe.omr_hooks import staves as staff_hook


def grid(
    count: int = 8,
    *,
    top: float = 300.0,
    step: float = 300.0,
    height: float = 80.0,
    x0: float = 100.0,
    x1: float = 2200.0,
    spacing: float = 20.0,
) -> list[staff_hook.StaffLine]:
    """A page of evenly spaced five-line staves, top to bottom."""
    return [
        staff_hook.StaffLine(top + index * step, top + index * step + height, x0, x1, spacing)
        for index in range(count)
    ]


def without(lines: list[staff_hook.StaffLine], *dropped: int) -> list[staff_hook.StaffLine]:
    return [line for index, line in enumerate(lines) if index not in dropped]


def fake_front(lines: list[staff_hook.StaffLine]) -> SimpleNamespace:
    """A stand-in for ``copisteria.front`` with the staff factory the hook builds on."""

    def Staff(**kwargs):  # noqa: N802 - mirrors the upstream constructor name
        kwargs.setdefault("bars", [])
        staff = SimpleNamespace(**kwargs)
        staff.mid = 0.5 * (staff.y0 + staff.y1)
        return staff

    return SimpleNamespace(Staff=Staff)


def as_kept(lines: list[staff_hook.StaffLine]):
    front = fake_front(lines)
    return [front.Staff(bars=[], sp=line.spacing, y0=line.top, y1=line.bottom, x0=line.x0, x1=line.x1)
            for line in lines]


class PlanGridStavesTest(unittest.TestCase):
    def test_restores_staff_dropped_from_the_top_and_from_the_middle(self):
        printed = grid()
        kept = without(printed, 0, 6)
        self.assertEqual(
            [line.mid for line in staff_hook.plan_grid_staves(kept, printed)],
            [printed[0].mid, printed[6].mid],
        )

    def test_restores_staff_dropped_from_the_bottom(self):
        printed = grid()
        kept = without(printed, 7)
        self.assertEqual(
            [line.mid for line in staff_hook.plan_grid_staves(kept, printed)],
            [printed[7].mid],
        )

    def test_restores_nothing_when_every_staff_is_kept(self):
        printed = grid()
        self.assertEqual(staff_hook.plan_grid_staves(printed, printed), [])

    def test_ignores_a_line_whose_ends_do_not_match_the_neighbour(self):
        printed = grid()
        page_border = staff_hook.StaffLine(-260.0, -180.0, 20.0, 2280.0, 20.0)
        self.assertEqual(staff_hook.plan_grid_staves(printed, printed + [page_border]), [])

    def test_ignores_a_line_with_the_wrong_spacing(self):
        printed = grid()
        scratch = staff_hook.StaffLine(-260.0, -180.0, 100.0, 2200.0, 8.0)
        self.assertEqual(staff_hook.plan_grid_staves(printed, printed + [scratch]), [])

    def test_ignores_a_line_too_close_to_belong_to_the_grid(self):
        printed = grid()
        smudge = staff_hook.StaffLine(560.0, 640.0, 100.0, 2200.0, 20.0)
        self.assertEqual(staff_hook.plan_grid_staves(printed, printed + [smudge]), [])

    def test_ignores_a_line_beyond_the_page_staff_block(self):
        printed = grid()
        footer_rule = staff_hook.StaffLine(3200.0, 3280.0, 100.0, 2200.0, 20.0)
        self.assertEqual(
            staff_hook.plan_grid_staves(printed, printed + [footer_rule]),
            [],
        )

    def test_needs_a_grid_to_compare_against(self):
        printed = grid()
        single = [printed[3]]
        self.assertEqual(staff_hook.plan_grid_staves(single, printed), [])
        self.assertEqual(staff_hook.plan_grid_staves([], printed), [])
        self.assertEqual(staff_hook.plan_grid_staves(without(printed, 0), []), [])

    def test_never_restores_the_same_staff_twice(self):
        printed = grid()
        kept = without(printed, 2)
        duplicated = printed + [printed[2], printed[2]]
        self.assertEqual(
            [line.mid for line in staff_hook.plan_grid_staves(kept, duplicated)],
            [printed[2].mid],
        )


class RestoreDroppedStavesTest(unittest.TestCase):
    def test_returns_kept_staves_plus_the_restored_ones_in_page_order(self):
        printed = grid()
        kept_lines = without(printed, 3)
        front = fake_front(printed)
        with patch.object(staff_hook, "_line_staves", lambda page: printed):
            restored = staff_hook.restore_dropped_staves(front, page=None, kept=as_kept(kept_lines))
        self.assertEqual([round(staff.y0, 3) for staff in restored], [line.top for line in printed])
        self.assertTrue(all(staff.bars == [] for staff in restored))
        self.assertIn(printed[3].top, [staff.y0 for staff in restored])

    def test_leaves_the_page_alone_when_nothing_is_missing(self):
        printed = grid()
        front = fake_front(printed)
        kept = as_kept(printed)
        with patch.object(staff_hook, "_line_staves", lambda page: printed):
            self.assertEqual(staff_hook.restore_dropped_staves(front, page=None, kept=kept), kept)

    def test_leaves_an_empty_page_alone(self):
        with patch.object(staff_hook, "_line_staves", lambda page: grid()):
            self.assertEqual(staff_hook.restore_dropped_staves(fake_front([]), None, []), [])

    def test_a_line_finder_failure_keeps_the_front_end_result(self):
        printed = grid()
        front = fake_front(printed)
        kept = as_kept(without(printed, 0))

        def explode(page):
            raise RuntimeError("line finder failed")

        with patch.object(staff_hook, "_line_staves", explode):
            self.assertIs(staff_hook.restore_dropped_staves(front, None, kept), kept)


class InstallHookTest(unittest.TestCase):
    def test_wraps_the_ink_staff_reader_and_restores_dropped_staves(self):
        printed = grid()
        front = fake_front(printed)
        kept = as_kept(without(printed, 1, 5))
        front._ink_staves_from = lambda page, gray, syms: kept

        with patch.object(staff_hook, "_line_staves", lambda page: printed):
            self.assertTrue(staff_hook.install(front))
            hook = front._ink_staves_from
            restored = hook(page=None, gray=None, syms=[])
            self.assertEqual(len(restored), len(printed))

            # installing twice must not stack wrappers
            self.assertTrue(staff_hook.install(front))
            self.assertIs(front._ink_staves_from, hook)
            self.assertEqual(len(front._ink_staves_from(None, None, [])), len(printed))

    def test_a_page_the_hook_cannot_read_keeps_the_front_end_staves(self):
        printed = grid()
        front = fake_front(printed)
        kept = as_kept(without(printed, 0))
        front._ink_staves_from = lambda page, gray, syms: kept

        def explode(page):
            raise RuntimeError("line finder failed")

        with patch.object(staff_hook, "_line_staves", explode):
            staff_hook.install(front)
            self.assertIs(front._ink_staves_from(None, None, []), kept)

    def test_reports_a_missing_upstream_entry_point(self):
        self.assertFalse(staff_hook.install(SimpleNamespace()))


if __name__ == "__main__":
    unittest.main()
