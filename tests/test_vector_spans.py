"""``page_probe.py vector-spans``: anchor + dashed line pairing on vector PDFs."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scorepipe.vector_spans import (
    Anchor,
    Geometry,
    Line,
    Stroke,
    match_pedal,
    match_spans,
    page_svg,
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


class ColumnPairingTest(unittest.TestCase):
    def test_three_anchors_with_increasing_right_edges_pair_once_each(self):
        # 100 / 105 / 110 with a 6 pt tolerance: 105 used to join both the column of 100 and the
        # column of 110, so its line was emitted twice.
        anchors = [
            Anchor("ottava", "8", 94.0, 100.0, 100.0),
            Anchor("ottava", "8", 99.0, 105.0, 200.0),
            Anchor("ottava", "8", 104.0, 110.0, 300.0),
        ]
        lines = [Line(102.3, 300.0, 110.0), Line(107.3, 300.0, 210.0), Line(112.3, 300.0, 310.0)]
        spans, unresolved = match_spans(anchors, lines)
        self.assertEqual(unresolved, [])
        self.assertEqual([(s.anchor[1], s.line[2]) for s in spans],
                         [(100.0, 110.0), (105.0, 210.0), (110.0, 310.0)])
        self.assertEqual(len({(s.line[0], s.line[2]) for s in spans}), 3)

    def test_an_anchor_order_that_is_not_left_to_right_still_pairs_each_anchor_once(self):
        anchors = [Anchor("ottava", "8", 104.0, 110.0, 300.0),
                   Anchor("ottava", "8", 94.0, 100.0, 100.0),
                   Anchor("ottava", "8", 99.0, 105.0, 200.0)]
        lines = [Line(102.3, 300.0, 110.0), Line(107.3, 300.0, 210.0), Line(112.3, 300.0, 310.0)]
        spans, unresolved = match_spans(anchors, lines)
        self.assertEqual(unresolved, [])
        self.assertEqual([(s.anchor[1], s.line[2]) for s in spans],
                         [(100.0, 110.0), (105.0, 210.0), (110.0, 310.0)])

    def test_a_line_is_never_paired_with_two_columns(self):
        # Right edges 7 pt apart -> two columns; the line at 106 sits inside both windows but can
        # only belong to the left column, so the right one stays honestly unresolved.
        anchors = [Anchor("ottava", "8", 94.0, 100.0, 100.0), Anchor("ottava", "8", 101.0, 107.0, 200.0)]
        spans, unresolved = match_spans(anchors, [Line(106.0, 300.0, 120.0)])
        self.assertEqual([(s.anchor[1], s.line[0]) for s in spans], [(100.0, 106.0)])
        self.assertEqual(len(unresolved), 1)
        self.assertIn("1 anchor(s) vs 0 dashed line start(s)", unresolved[0]["reason"])

    def test_a_numeral_without_a_line_is_offered_as_a_single_chord_ottava(self):
        # A one-chord 8va prints the numeral and an end hook only, so no dashed line starts after
        # it; that shape is named instead of being left as a bare count mismatch.
        anchors = [Anchor("ottava", "8", 402.0, 410.0, 300.0)]
        spans, unresolved = match_spans(anchors, [])
        self.assertEqual(spans, [])
        self.assertEqual(unresolved[0]["candidate"], "ottava-single-chord")
        self.assertIn("start == end", unresolved[0]["hint"])
        # A line-word or a gradual tempo word without its line is not an ottava candidate.
        _, unresolved = match_spans([Anchor("line-word", "cresc.", 94.0, 100.0, 100.0)], [])
        self.assertNotIn("candidate", unresolved[0])


class NumericAndUnitParsingTest(unittest.TestCase):
    def test_negative_and_leading_dot_word_coordinates_stay_floats(self):
        xml = (
            '<page><word xMin="-12.5" yMin=".5" xMax="-2" yMax="10.25">cresc.</word>'
            '<word xMin="-40" yMin="-3" xMax="-30" yMax="1">rit.</word></page>'
        )
        anchors = parse_anchors(xml)
        self.assertEqual([(a.kind, a.x0, a.x1, a.y_order) for a in anchors],
                         [("line-word", -12.5, -2.0, 0.5), ("gradual", -40.0, -30.0, -3.0)])
        self.assertIsInstance(anchors[0].y_order, float)

    def test_negative_and_leading_dot_path_coordinates_yield_a_line(self):
        svg = '<svg><path style="fill:none;stroke-dasharray:16,15;" d="M .5 -3.25 L 10.5 -3.25 "/></svg>'
        lines = parse_dashed_lines(svg)
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0].x0, lines[0].x1, lines[0].y), (0.5, 10.5, -3.25))

    def test_negative_use_coordinates_are_parsed(self):
        geometry = parse_geometry('<svg><use xlink:href="#g" x="-5.5" y=".25"/></svg>')
        self.assertEqual(geometry.uses, ((-5.5, 0.25),))

    def test_a_stroke_width_with_a_unit_still_finds_the_staff(self):
        # Newer pdftocairo writes stroke-width="1.5pt"; float("1.5pt") used to raise ValueError.
        self.assertEqual(parse_geometry("<svg>" + _staff(126.8, "1.5pt") + "</svg>").staves,
                         ((126.8, 146.8),))

    def test_a_unitless_leading_dot_stroke_width_is_accepted(self):
        self.assertEqual(parse_geometry("<svg>" + _staff(10.0, ".5") + "</svg>").staves,
                         ((10.0, 30.0),))

    def test_millimetre_and_point_widths_group_into_one_staff_width(self):
        # 0.529166 mm is 1.5 pt: both systems are the same weight once normalised, so both staves
        # are found (an unnormalised width would split them into two single-staff halves).
        svg = "<svg>" + _staff(126.8, "1.5pt") + _staff(200.0, "0.529166mm") + "</svg>"
        self.assertEqual(parse_geometry(svg).staves, ((126.8, 146.8), (200.0, 220.0)))


class ParseAnchorsEntityTest(unittest.TestCase):
    def test_character_references_are_unescaped_before_matching(self):
        xml = (
            '<page><word xMin="10" yMin="20" xMax="50" yMax="30">rit&#46;</word>'
            '<word xMin="60" yMin="20" xMax="70" yMax="30">&#xE514;</word></page>'
        )
        self.assertEqual([(a.kind, a.label) for a in parse_anchors(xml)],
                         [("gradual", "rit."), ("ottava", "15")])

    def test_an_ampersand_in_a_label_is_unescaped(self):
        anchor = parse_anchors(_bbox_xml((10.0, 20.0, "dim. &amp; cresc.")))[0]
        self.assertEqual(anchor.label, "dim. & cresc.")

    def test_the_codepoint_is_the_matched_glyph_not_the_first_character(self):
        # A word that starts with something other than the music glyph must not record its
        # first character as the codepoint.
        anchor = parse_anchors(_bbox_xml((10.0, 20.0, "8\u200b\ue514")))[0]
        self.assertEqual(anchor.codepoint, "U+E514")


class PageSvgTest(unittest.TestCase):
    @staticmethod
    def _fake_pdftocairo(*, returncode: int = 0, stderr: str = "", svg: str | None = "<svg>real</svg>"):
        calls: list[tuple[list[str], dict]] = []

        def run(args, **kwargs):
            calls.append((list(args), kwargs))
            if svg is not None:
                Path(args[-1] + ".svg").write_text(svg, encoding="utf-8")
            return Mock(returncode=returncode, stdout="pdftocairo: ignoring junk\n", stderr=stderr)

        return run, calls

    def test_the_svg_is_clean_when_the_binary_writes_to_stdout_and_stderr(self):
        fake_run, calls = self._fake_pdftocairo()
        with patch("subprocess.run", side_effect=fake_run):
            svg = page_svg("score.pdf", 3, pdftocairo="pdftocairo")
        self.assertEqual(svg, "<svg>real</svg>")
        args, kwargs = calls[0]
        self.assertEqual(args[:2], ["pdftocairo", "-svg"])
        self.assertIs(kwargs["capture_output"], True)
        self.assertGreater(kwargs["timeout"], 0)

    def test_a_failed_run_raises_a_runtime_error_like_page_bbox(self):
        fake_run, _ = self._fake_pdftocairo(returncode=1, stderr="Syntax Error: broken pdf", svg=None)
        with patch("subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(RuntimeError, "pdftocairo failed: Syntax Error"):
                page_svg("score.pdf", 1, pdftocairo="pdftocairo")


if __name__ == "__main__":
    unittest.main()
