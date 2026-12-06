"""Unit tests for the octave hook (``scorepipe.omr_hooks.octaves``).

Every fixture below is synthetic: the numbers are round PDF points, not measurements of any real
page, so a failing case reads as a statement about the contract rather than about one score.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scorepipe.omr_hooks import octaves


def _reading(syms: list[tuple[int, str, list[float]]]) -> SimpleNamespace:
    tok = {i: {"cls": {"v": cls, "p": 0.9}} for i, cls, _ in syms}
    layout = SimpleNamespace(
        syms=[SimpleNamespace(i=i, box=box, staff=0) for i, _, box in syms],
    )
    return SimpleNamespace(layout=layout, tok=tok)


def _word(text: str, box: list[float]) -> dict:
    return {"text": text, "xyxy": box, "role": "expression"}


class FixTextLineOctavesTest(unittest.TestCase):
    def test_a_dashed_line_opening_cresc_is_not_an_octave_bracket(self):
        reading = _reading([(7, "octave_8a", [130.0, 700.0, 400.0, 706.0])])
        words = [_word("cresc.", [80.0, 690.0, 126.0, 712.0])]
        self.assertEqual(octaves.fix_text_line_octaves(reading, words), 1)
        self.assertEqual(reading.tok[7]["cls"]["v"], octaves.TEXT_LINE_CLASS)

    def test_a_multiple_word_line_is_matched_on_its_last_word(self):
        reading = _reading([(3, "octave_8b", [210.0, 500.0, 480.0, 506.0])])
        words = [_word("poco a poco dim.", [150.0, 490.0, 206.0, 512.0])]
        self.assertEqual(octaves.fix_text_line_octaves(reading, words), 1)

    def test_a_real_bracket_away_from_any_word_is_left_alone(self):
        reading = _reading([(4, "octave_8a", [90.0, 300.0, 560.0, 306.0])])
        words = [_word("dim.", [600.0, 520.0, 646.0, 542.0])]
        self.assertEqual(octaves.fix_text_line_octaves(reading, words), 0)
        self.assertEqual(reading.tok[4]["cls"]["v"], "octave_8a")

    def test_a_word_on_the_other_side_of_the_staff_does_not_match(self):
        reading = _reading([(5, "octave_8a", [130.0, 700.0, 400.0, 706.0])])
        words = [_word("cresc.", [80.0, 900.0, 126.0, 922.0])]
        self.assertEqual(octaves.fix_text_line_octaves(reading, words), 0)

    def test_a_non_octave_symbol_is_never_touched(self):
        reading = _reading([(6, "pedal", [130.0, 700.0, 400.0, 706.0])])
        words = [_word("cresc.", [80.0, 690.0, 126.0, 712.0])]
        self.assertEqual(octaves.fix_text_line_octaves(reading, words), 0)
        self.assertEqual(reading.tok[6]["cls"]["v"], "pedal")

    def test_a_reading_without_texts_is_left_alone(self):
        reading = _reading([(8, "octave_8a", [130.0, 700.0, 400.0, 706.0])])
        self.assertEqual(octaves.fix_text_line_octaves(reading, None), 0)
        self.assertEqual(reading.tok[8]["cls"]["v"], "octave_8a")


class PrintedOttavasTest(unittest.TestCase):
    def test_decodable_spans_and_undecodable_candidates_both_count(self):
        report = {
            "spans": [
                {"kind": "ottava", "line": [100.0, 400.0, 200.0], "extra": {"side": "above"}},
                {"kind": "line-word", "label": "cresc.", "line": [100.0, 400.0, 300.0]},
                {"kind": "pedal", "line": [100.0, 200.0, 500.0]},
            ],
            "ottava_candidates": [{"line": [100.0, 400.0, 600.0], "side": "above"}],
        }
        anchors = octaves.printed_ottavas(report)
        self.assertEqual([a["line"] for a in anchors], [[100.0, 400.0, 200.0], [100.0, 400.0, 600.0]])
        self.assertEqual(anchors[0]["side"], "above")

    def test_a_line_word_is_never_an_anchor(self):
        report = {"spans": [{"kind": "line-word", "line": [1.0, 2.0, 3.0]}], "ottava_candidates": []}
        self.assertEqual(octaves.printed_ottavas(report), [])


class ReconcileOctavesWithPrintTest(unittest.TestCase):
    DPI = 300.0

    def _box(self, x0_pt: float, x1_pt: float, y_pt: float, *, half_height_pt: float = 1.0) -> list[float]:
        """A detection box as the reader reports it: numeral plus dashes, thin in y."""
        scale = self.DPI / 72.0
        return [
            x0_pt * scale,
            (y_pt - half_height_pt) * scale,
            x1_pt * scale,
            (y_pt + half_height_pt) * scale,
        ]

    def test_a_spanner_the_print_corroborates_is_kept(self):
        # The box starts at the printed numeral, left of the stroke, and ends where the stroke does.
        reading = _reading([(1, "octave_8a", self._box(88.0, 400.0, 200.0))])
        anchors = [{"line": [100.0, 400.0, 200.0], "side": "above"}]
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, anchors, self.DPI), (0, 0))
        self.assertEqual(reading.tok[1]["cls"]["v"], "octave_8a")

    def test_a_spanner_no_bracket_explains_is_re_typed(self):
        # A stroke the print only has on another staff system: same x, far away in y.
        reading = _reading([(2, "octave_8b", self._box(88.0, 400.0, 600.0))])
        anchors = [{"line": [100.0, 400.0, 200.0], "side": "above"}]
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, anchors, self.DPI)[0], 1)
        self.assertEqual(reading.tok[2]["cls"]["v"], octaves.TEXT_LINE_CLASS)

    def test_a_page_with_no_printed_bracket_drops_everything(self):
        reading = _reading(
            [
                (3, "octave_8a", self._box(88.0, 400.0, 200.0)),
                (4, "octave_8a", self._box(88.0, 400.0, 600.0)),
            ]
        )
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, [], self.DPI)[0], 2)

    def test_without_a_vector_report_nothing_is_touched(self):
        # No sidecar (a scan, a host without poppler): upstream behaviour, no guessing.
        reading = _reading([(5, "octave_8a", self._box(88.0, 400.0, 200.0))])
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, None, self.DPI)[0], 0)
        self.assertEqual(reading.tok[5]["cls"]["v"], "octave_8a")

    def test_without_a_dpi_nothing_is_touched(self):
        reading = _reading([(6, "octave_8a", self._box(88.0, 400.0, 200.0))])
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, [], 0.0)[0], 0)

    def test_a_spanner_one_system_away_is_not_corroborated(self):
        reading = _reading([(7, "octave_8a", self._box(88.0, 400.0, 260.0))])
        anchors = [{"line": [100.0, 400.0, 200.0], "side": "above"}]
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, anchors, self.DPI)[0], 1)

    def test_a_corroborated_stroke_takes_the_printed_end(self):
        # The reader stopped the dashes at 300; the printed stroke runs on to 400, and the span has
        # to reach the notes under that tail or the octave is only half applied.
        reading = _reading([(8, "octave_8a", self._box(88.0, 300.0, 200.0))])
        anchors = [{"line": [100.0, 400.0, 200.0], "side": "above"}]
        dropped, extended = octaves.reconcile_octaves_with_print(reading, anchors, self.DPI)
        self.assertEqual((dropped, extended), (0, 1))
        self.assertAlmostEqual(reading.layout.syms[0].box[2], 400.0 * self.DPI / 72.0)
        self.assertEqual(reading.tok[8]["cls"]["v"], "octave_8a")

    def test_a_stroke_already_reaching_the_printed_end_is_left_as_it_is(self):
        reading = _reading([(9, "octave_8a", self._box(88.0, 420.0, 200.0))])
        anchors = [{"line": [100.0, 400.0, 200.0], "side": "above"}]
        self.assertEqual(octaves.reconcile_octaves_with_print(reading, anchors, self.DPI), (0, 0))


class LoadPrintedOttavasTest(unittest.TestCase):
    def test_the_sidecar_next_to_a_page_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "score_p01.png"
            page.write_bytes(b"")
            anchors = [{"line": [100.0, 400.0, 200.0], "side": "above"}]
            octaves.sidecar_path(page).write_text(
                json.dumps({"dpi": 300.0, "anchors": anchors}), encoding="utf-8"
            )
            loaded, dpi = octaves.load_printed_ottavas(page)
        self.assertEqual(loaded, anchors)
        self.assertEqual(dpi, 300.0)

    def test_the_sidecar_sits_beside_the_image_not_after_its_extension(self):
        self.assertEqual(
            octaves.sidecar_path(Path("/tmp/score_p01.png")).name, "score_p01.octava.json"
        )

    def test_a_missing_sidecar_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded, dpi = octaves.load_printed_ottavas(Path(tmp) / "score_p01.png")
        self.assertIsNone(loaded)
        self.assertEqual(dpi, 0.0)

    def test_a_broken_sidecar_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "score_p01.png"
            page.write_bytes(b"")
            octaves.sidecar_path(page).write_text("{not json", encoding="utf-8")
            loaded, dpi = octaves.load_printed_ottavas(page)
        self.assertIsNone(loaded)
        self.assertEqual(dpi, 0.0)


if __name__ == "__main__":
    unittest.main()
