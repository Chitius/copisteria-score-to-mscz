"""``page_probe.py vector-spans``: anchor + dashed line pairing on vector PDFs."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from scorepipe.vector_spans import (
    Anchor,
    Geometry,
    Line,
    Stroke,
    match_pedal,
    match_spans,
    parse_anchors,
    parse_dashed_lines,
    parse_geometry,
    probe_pdf,
)


def _bbox_xml(*words: tuple[float, float, str]) -> str:
    """``(x0, y, text)`` -> pdftotext -bbox output; the word is 6 pt wide unless it is a word."""
    rows = []
    for x0, y, text in words:
        width = 25.0 if text.isascii() else 6.0
        rows.append(
            f'<word xMin="{x0}" yMin="{y}" xMax="{x0 + width}" yMax="{y + 80}">{text}</word>'
        )
    return "<html><body><doc><page>" + "".join(rows) + "</page></doc></body></html>"


def _dashed_path(x0: float, x1: float, y: float, tx: float, ty: float) -> str:
    return (
        f'<path style="fill:none;stroke-dasharray:16,15;" '
        f'd="M {x0} {y} L {x1} {y} " transform="matrix(0.2,0,0,0.2,{tx},{ty})"/>'
    )


class ParseAnchorsTest(unittest.TestCase):
    def test_ottava_numerals_line_words_and_pedal_are_anchors(self):
        xml = _bbox_xml((63.0, 410.0, "\ue510"), (227.0, 74.0, "\ue514"), (107.0, 111.0, "cresc."),
                        (344.5, 129.0, "\ue650"), (120.0, 300.0, "rit."), (200.0, 300.0, "dolce"),
                        (300.0, 300.0, "poco"), (71.0, 110.0, "\ue050"))
        kinds = [(a.kind, a.label) for a in parse_anchors(xml)]
        self.assertEqual(kinds, [("ottava", "8"), ("ottava", "15"), ("line-word", "cresc."),
                                 ("pedal", "Ped."), ("gradual", "rit.")])

    def test_glyph_codepoint_is_recorded(self):
        anchor = parse_anchors(_bbox_xml((63.0, 410.0, "\ue514")))[0]
        self.assertEqual(anchor.codepoint, "U+E514")

    def test_musescore_4_prints_22ma_as_u_e517(self):
        # Measured on 4.6.5: 8 -> E510, 15 -> E514, 22 -> E517 (va/vb do not change the glyph).
        labels = {a.codepoint: a.label for a in parse_anchors(
            _bbox_xml((10.0, 10.0, "\ue510"), (20.0, 10.0, "\ue514"), (30.0, 10.0, "\ue517")))}
        self.assertEqual(labels, {"U+E510": "8", "U+E514": "15", "U+E517": "22"})


class ParseDashedLinesTest(unittest.TestCase):
    def test_only_dashed_horizontal_strokes_become_lines_in_page_points(self):
        svg = (
            "<svg>" + _dashed_path(43.4, 347.3, 1.36, 107.1, 102.2)
            + '<path style="fill:none;" d="M 0 0 L 100 0 " transform="matrix(1,0,0,1,0,0)"/>'
            + _dashed_path(0, 0, 0, 0, 0)  # too short to be a line
            + '<path style="stroke-dasharray:1,1;" d="M 0 0 L 0 100 " transform="matrix(1,0,0,1,0,0)"/>'
            + "</svg>"
        )
        lines = parse_dashed_lines(svg)
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(lines[0].x0, 107.1 + 43.4 * 0.2, places=2)
        self.assertAlmostEqual(lines[0].x1, 107.1 + 347.3 * 0.2, places=2)
        self.assertAlmostEqual(lines[0].y, 102.2 + 1.36 * 0.2, places=2)


class MatchSpansTest(unittest.TestCase):
    def test_one_ottava_glyph_one_line(self):
        anchors = [Anchor("ottava", "8", 63.0, 69.0, 410.0, "U+E510")]
        spans, unresolved = match_spans(anchors, [Line(71.3, 565.4, 418.4)])
        self.assertEqual(unresolved, [])
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].line, [71.3, 565.4, 418.4])
        self.assertEqual(spans[0].bbox, [63.0, 408.4, 565.4, 428.4])
        self.assertIn("8va and 8vb", spans[0].note)

    def test_left_margin_systems_pair_top_to_bottom(self):
        # One scan, p5: five systems start 8va within 3 pt of each other.
        anchors = [Anchor("ottava", "8", 74.3, 80.2, 155.0), Anchor("ottava", "8", 74.1, 80.0, 279.0),
                   Anchor("ottava", "8", 73.4, 79.3, 396.0), Anchor("ottava", "8", 63.0, 69.0, 521.0),
                   Anchor("ottava", "8", 75.8, 81.7, 655.0)]
        lines = [Line(82.5, 567.1, 163.6), Line(82.3, 567.1, 287.8), Line(81.6, 567.1, 404.7),
                 Line(71.3, 398.8, 529.0), Line(84.0, 567.1, 663.5)]
        spans, unresolved = match_spans(anchors, lines)
        self.assertEqual(unresolved, [])
        self.assertEqual([(s.anchor[0], s.line[2]) for s in spans],
                         [(74.3, 163.6), (74.1, 287.8), (73.4, 404.7), (63.0, 529.0), (75.8, 663.5)])

    def test_stacked_15ma_and_8vb_at_one_x_pair_by_order(self):
        anchors = [Anchor("ottava", "15", 227.0, 238.4, 74.0), Anchor("ottava", "8", 227.0, 233.1, 126.0)]
        lines = [Line(235.7, 294.9, 166.4), Line(240.9, 294.9, 106.4)]
        spans, unresolved = match_spans(anchors, lines)
        self.assertEqual(unresolved, [])
        self.assertEqual([(s.label, s.line[2]) for s in spans], [("15", 106.4), ("8", 166.4)])

    def test_counts_that_disagree_stay_unresolved(self):
        anchors = [Anchor("ottava", "8", 63.0, 69.0, 410.0)]
        spans, unresolved = match_spans(anchors, [Line(71.3, 200.0, 418.0), Line(71.5, 300.0, 500.0)])
        self.assertEqual(spans, [])
        self.assertEqual(unresolved[0]["reason"], "1 anchor(s) vs 2 dashed line start(s) in this column")

    def test_a_line_too_far_from_the_glyph_is_not_a_span(self):
        anchors = [Anchor("ottava", "8", 63.0, 69.0, 410.0)]
        spans, unresolved = match_spans(anchors, [Line(85.0, 300.0, 418.0)])
        self.assertEqual(spans, [])
        self.assertEqual(len(unresolved), 1)

    def test_crescendo_words_match_their_line_and_pedals_are_left_to_match_pedal(self):
        anchors = [Anchor("line-word", "cresc.", 106.9, 132.5, 111.0), Anchor("pedal", "Ped.", 344.5, 363.9, 129.0)]
        spans, unresolved = match_spans(anchors, [Line(134.2, 215.0, 116.2)])
        self.assertEqual([(s.kind, s.label) for s in spans], [("line-word", "cresc.")])
        self.assertEqual(spans[0].note, "")
        self.assertEqual(unresolved, [])

    def test_dashed_lines_without_an_anchor_are_not_spans(self):
        spans, unresolved = match_spans([], [Line(107.3, 385.1, 272.1)])
        self.assertEqual((spans, unresolved), ([], []))


def _stroke(d: str, width: float = 2.73, dashed: bool = False) -> str:
    dash = "stroke-dasharray:16,15;" if dashed else ""
    return f'<path style="fill:none;stroke-width:{width};{dash}" d="{d}" transform="matrix(0.2,0,0,0.2,0,0)"/>'


def _staff(top: float, width: float = 2.73) -> str:
    # five staff lines in page points; the transform scales x by 0.2, so pass x in units of 5
    return "".join(
        f'<path style="fill:none;stroke-width:{width};" d="M 0 {y} L 2500 {y} " transform="matrix(0.2,0,0,1,0,0)"/>'
        for y in (top, top + 5, top + 10, top + 15, top + 20)
    )


class ParseGeometryTest(unittest.TestCase):
    def test_staves_uses_strokes_and_dashed_lines_are_recognised(self):
        svg = (
            "<svg>" + _staff(126.8)
            + '<path style="fill:none;stroke-width:2.728;" d="M 110.4 -1.37 L 773 -1.37 L 785 -31.1 " '
              'transform="matrix(0.2,0,0,0.2,104.6,168.6)"/>'  # pedal: horizontal + angled hook
            + '<path style="fill:none;stroke-width:2.728;" d="M 0 0 L 78 0 " transform="matrix(0.2,0,0,0.2,108.1,360.4)"/>'  # ledger fragment 15.6pt
            + '<path style="fill:none;stroke-width:3.97;" d="M -41 -64 L 41 -64 L 41 14 L 20 30 " transform="matrix(0.2,0,0,0.2,74.2,352.5)"/>'  # rest glyph: diagonal bend
            + '<path style="fill:rgb(0%,0%,0%);stroke:none;" d="M 0 0 L 100 0 L 50 20 Z " transform="matrix(1,0,0,1,0,0)"/>'  # hairpin: filled
            + _stroke("M 0 0 L 800 0 ", dashed=True)
            + '<use xlink:href="#glyph3-1" x="104.6" y="168.6"/><use xlink:href="#glyph2-1" x="104.6" y="168.6"/>'
            + "</svg>"
        )
        geometry = parse_geometry(svg)
        self.assertEqual(geometry.staves, ((126.8, 146.8),))
        self.assertEqual(len(geometry.uses), 2)
        self.assertEqual(len(geometry.dashed), 1)
        # The pedal line is horizontal-led with an angled hook; the rest glyph and the ledger
        # fragment are not (a diagonal bend; a plain line under 20 pt).
        self.assertEqual([(round(s.x0, 2), round(s.x1, 2), round(s.y, 1), s.points, s.plain) for s in geometry.strokes],
                         [(round(104.6 + 110.4 * 0.2, 2), round(104.6 + 773 * 0.2, 2), 168.3, 3, False)])
        self.assertEqual(geometry.side_of(168.3), "below")
        self.assertEqual(geometry.side_of(100.0), "above")
        self.assertEqual(geometry.side_of(130.0), "on")
        self.assertEqual(Geometry((), (), (), ()).side_of(10.0), None)


class MatchPedalTest(unittest.TestCase):
    STAFF = ((126.8, 146.8),)

    def _geometry(self, strokes, uses=((104.6, 168.6),), staves=STAFF):
        return Geometry((), tuple(strokes), uses, staves)

    def test_hooked_line_tied_to_the_glyph_below_the_staff_is_a_span(self):
        line = Stroke(126.7, 397.5, 168.3, 3, False)
        spans, unresolved = match_pedal([Anchor("pedal", "Ped.", 104.6, 124.0, 129.6)], self._geometry([line]))
        self.assertEqual(unresolved, [])
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0].kind, "pedal")
        self.assertEqual(spans[0].line, [126.7, 397.5, 168.3])
        self.assertEqual(spans[0].extra["side"], "below")
        self.assertEqual(spans[0].bbox, [104.6, 158.3, 397.5, 178.3])

    def test_continuation_after_a_change_with_an_angled_start_hook(self):
        # Second segment of a pedal change: 4 points, the hook tip leftmost.
        line = Stroke(277.5, 397.5, 168.3, 4, False)
        spans, _ = match_pedal([Anchor("pedal", "Ped.", 255.5, 274.9, 129.6)], self._geometry([line], uses=((255.5, 168.6),)))
        self.assertEqual([(s.line[0], s.extra["shape"]) for s in spans], [(277.5, "4pt")])

    def test_a_stroke_on_a_staff_line_is_not_a_pedal_line(self):
        # MuseScore cuts staff lines into segments that start right after glyphs.
        staff_segment = Stroke(126.7, 397.5, 136.8, 2, True)
        spans, unresolved = match_pedal([Anchor("pedal", "Ped.", 104.6, 124.0, 129.6)], self._geometry([staff_segment]))
        self.assertEqual(spans, [])
        self.assertIn("staff line", unresolved[0]["reason"])

    def test_a_stroke_not_tied_to_the_glyph_is_rejected(self):
        line = Stroke(126.7, 397.5, 168.3, 3, False)
        spans, unresolved = match_pedal([Anchor("pedal", "Ped.", 104.6, 124.0, 129.6)],
                                        self._geometry([line], uses=((104.6, 300.0),)))
        self.assertEqual(spans, [])
        self.assertIn("not tied", unresolved[0]["reason"])

    def test_pedal_without_a_line_is_the_asterisk_style(self):
        spans, unresolved = match_pedal([Anchor("pedal", "Ped.", 104.6, 124.0, 129.6)], self._geometry([]))
        self.assertEqual(spans, [])
        self.assertIn("asterisk style", unresolved[0]["reason"])

    def test_two_candidates_stay_unresolved(self):
        strokes = [Stroke(126.7, 246.6, 168.3, 3, False), Stroke(126.9, 300.0, 163.0, 2, True)]
        spans, unresolved = match_pedal([Anchor("pedal", "Ped.", 104.6, 124.0, 129.6)], self._geometry(strokes))
        self.assertEqual(spans, [])
        self.assertIn("ambiguous", unresolved[0]["reason"])

    def test_asterisk_glyphs_are_ignored(self):
        spans, unresolved = match_pedal([Anchor("pedal", "*", 300.0, 305.0, 129.6)], self._geometry([]))
        self.assertEqual((spans, unresolved), ([], []))


class ProbePdfTest(unittest.TestCase):
    def test_report_marks_scans_and_unanchored_lines(self):
        xml = _bbox_xml((107.0, 111.0, "cresc."))
        svg = "<svg>" + _dashed_path(135.4, 539.4, 0, 107.1, 116.2) + _dashed_path(0, 1000, 0, 408.4, 118.5) + "</svg>"
        with patch("scorepipe.vector_spans.page_bbox", return_value=xml), \
                patch("scorepipe.vector_spans.page_svg", return_value=svg):
            report = probe_pdf("x.pdf", 4)
        self.assertTrue(report["vector_layer"])
        self.assertEqual(len(report["spans"]), 1)
        self.assertEqual(report["spans"][0]["status"], "proposed")
        self.assertEqual(report["spans"][0]["bbox_space"], "pdf-points")
        self.assertEqual(len(report["notes"]), 1)
        self.assertIn("no anchor", report["notes"][0])

    def test_a_scan_says_so(self):
        with patch("scorepipe.vector_spans.page_bbox", return_value="<page></page>"), \
                patch("scorepipe.vector_spans.page_svg", return_value="<svg></svg>"):
            report = probe_pdf("scan.pdf", 1)
        self.assertFalse(report["vector_layer"])
        self.assertEqual(report["spans"], [])
        self.assertTrue(any("no text layer" in n for n in report["notes"]))


if __name__ == "__main__":
    unittest.main()
