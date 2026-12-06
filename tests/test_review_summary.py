"""The review summary must say *how* ready a delivery is, not only that it is ready.

Two audited misses live here:

* ``review ready: True`` was printed without ``interim``/``overrides``, so a run that only passed
  because an unresolved claim was overridden read exactly like a complete edition.
* ``findings`` (a pagination mismatch, a printed-notehead gap, a truncated source) were written to
  ``review-report.json`` and never printed, so an operator reading the console never saw them.

The helpers are tested directly: they are the whole of the console contract for that state.
"""

from __future__ import annotations

import contextlib
import io
import unittest

from scorepipe.review.runner import _gate_line, _print_findings, _print_ready_state


def capture() -> tuple[io.StringIO, contextlib.redirect_stdout]:
    sink = io.StringIO()
    return sink, contextlib.redirect_stdout(sink)


class ReadyStateTest(unittest.TestCase):
    def test_a_complete_run_prints_only_the_ready_line(self):
        sink, redirect = capture()
        with redirect:
            _print_ready_state({"ready": True, "interim": False, "overrides": []})
        self.assertEqual(sink.getvalue(), "review ready: True\n")

    def test_interim_is_visible_without_reading_the_json(self):
        sink, redirect = capture()
        with redirect:
            _print_ready_state(
                {
                    "ready": True,
                    "interim": True,
                    "overrides": ["2 unresolved claim(s)"],
                }
            )
        text = sink.getvalue()
        self.assertIn("interim=True", text)
        self.assertIn("2 unresolved claim(s)", text)

    def test_an_override_without_the_interim_flag_still_prints(self):
        sink, redirect = capture()
        with redirect:
            _print_ready_state({"ready": True, "interim": False, "overrides": ["accepted correction"]})
        self.assertIn("overrides: accepted correction", sink.getvalue())


class GateLineTest(unittest.TestCase):
    """``review ready`` has to say which tree the verdict is about.

    A run can print ``forced truncation: 3 operations`` and ``review ready: False`` in the same
    breath: the first belongs to the tree that lost, the second to the one that shipped, and
    without a gate line neither says which files the verdict is about.
    """

    def test_the_reviewed_tree_is_named_when_nothing_was_truncated(self):
        line = _gate_line({"forced_truncation": {"status": "not-needed"}})
        self.assertIn("reviewed tree", line)
        self.assertIn("not-needed", line)

    def test_the_truncated_copy_is_named_when_it_shipped(self):
        line = _gate_line({"forced_truncation": {"status": "applied"}})
        self.assertIn("forced-truncation copy", line)
        self.assertIn("score.musicxml", line, "the untruncated music must be pointed at")

    def test_a_run_without_the_tree_still_says_something(self):
        self.assertIn("reviewed tree", _gate_line({}))


class FindingsTest(unittest.TestCase):
    def test_a_run_without_findings_prints_nothing(self):
        sink, redirect = capture()
        with redirect:
            _print_findings({"findings": []})
        self.assertEqual(sink.getvalue(), "")

    def test_findings_are_printed_with_their_count(self):
        sink, redirect = capture()
        with redirect:
            _print_findings({"findings": ["page count differs from the scan"]})
        text = sink.getvalue()
        self.assertIn("findings (1):", text)
        self.assertIn("page count differs from the scan", text)

    def test_a_long_list_is_capped_and_points_at_the_report(self):
        sink, redirect = capture()
        with redirect:
            _print_findings({"findings": [f"finding {index}" for index in range(9)]}, limit=3)
        text = sink.getvalue()
        self.assertIn("finding 0", text)
        self.assertIn("finding 2", text)
        self.assertNotIn("finding 3", text)
        self.assertIn("6 more in review-report.json", text)


if __name__ == "__main__":
    unittest.main()
