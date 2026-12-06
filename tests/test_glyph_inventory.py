"""Music glyph inventory: what a vector PDF prints, and where the rare glyphs sit."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scorepipe.glyph_inventory import (
    attach_baselines,
    glyph_report,
    inventory,
    is_text_word,
    parse_words,
)

#: These two tests read a real PDF through the system pdftotext, like the MuseScore-dependent
#: tests they skip when their tool is absent: a runner without poppler must not read as a bug.
POPPLER = shutil.which("pdftotext") is not None

BBOX = (
    "<html><body><page width=\"595\" height=\"842\">"
    '<word xMin="100" yMin="150" xMax="106.5" yMax="231.7">&#xE0A4;</word>'
    '<word xMin="110" yMin="150" xMax="116.5" yMax="231.7">&#xE0A4;&#xE0A4;</word>'
    '<word xMin="200" yMin="300" xMax="206.5" yMax="381.7">&#xE0F5;</word>'
    '<word xMin="210" yMin="300" xMax="216.5" yMax="381.7">&#xE0F6;</word>'
    '<word xMin="300" yMin="100" xMax="306" yMax="181.7">&#xE510;</word>'
    '<word xMin="50" yMin="120" xMax="60" yMax="200">Allegro</word>'
    "</page></body></html>"
)
SVG = (
    "<svg>"
    '<use xlink:href="#glyph-0" x="100.2" y="190.5"/>'
    '<use xlink:href="#glyph-1" x="110.1" y="180.25"/>'
    '<use xlink:href="#glyph-2" x="110.1" y="195.75"/>'
    '<use xlink:href="#glyph-3" x="200.3" y="340"/>'
    '<use xlink:href="#glyph-4" x="210.1" y="340"/>'
    '<use xlink:href="#glyph-5" x="300.0" y="140"/>'
    '<use xlink:href="#glyph-6" x="300.0" y="900"/>'
    "</svg>"
)


def _fake_tool(command, **_kwargs):
    stdout = SVG if "-svg" in command else BBOX
    return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")


class TextWordPredicateTest(unittest.TestCase):
    """``words --text-only`` keeps language and drops the glyphs a music font leaks."""

    def test_language_is_kept(self):
        for token in ("leggiero", "sub.", "cresc.", "Allegro", "r.h.", "q\u00bb", "68", "poco a poco"):
            self.assertTrue(is_text_word(token), token)

    def test_dynamics_are_kept_even_though_they_are_letter_runs(self):
        for token in ("p", "f", "pp", "ff", "fff", "mf", "sfz"):
            self.assertTrue(is_text_word(token), token)

    def test_leaked_glyphs_are_dropped(self):
        for token in ("\u0153", "\u0153\u0153", "j", "ggg", "www", "nn", "\u203b", "----", " "):
            self.assertFalse(is_text_word(token), token)

    def test_a_single_letter_is_left_to_the_position_aware_audits(self):
        """A lone ``A`` is a rehearsal mark or a stem; only its position can decide, so it is not text."""
        for token in ("A", "J", "G"):
            self.assertFalse(is_text_word(token), token)

    def test_private_use_glyphs_are_never_text(self):
        self.assertFalse(is_text_word("\ue0a4"))
        self.assertFalse(is_text_word("Allegro\ue0a4"))


class GlyphInventoryTest(unittest.TestCase):
    def test_words_keep_their_codepoints_and_boxes(self):
        words = parse_words(BBOX)
        self.assertEqual(len(words), 5)
        self.assertEqual(words[1]["codepoints"], ["\ue0a4", "\ue0a4"])
        self.assertEqual((words[2]["x0"], words[2]["y1"]), (200.0, 381.7))
        self.assertTrue(all(word["page"] == 1 for word in words))

    def test_inventory_counts_every_codepoint_and_names_the_known_ones(self):
        rows = inventory(parse_words(BBOX))
        counted = {row["codepoint"]: row["count"] for row in rows}
        self.assertEqual(counted, {"U+E0A4": 3, "U+E0F5": 1, "U+E0F6": 1, "U+E510": 1})
        self.assertEqual(rows[0]["codepoint"], "U+E0A4")
        names = {row["codepoint"]: row["name"] for row in rows}
        self.assertEqual(names["U+E0F5"], "noteheadParenthesisLeft")
        self.assertEqual(names["U+E510"], "ottava")

    def test_baselines_come_from_the_svg_and_stay_inside_the_words_own_extent(self):
        words = attach_baselines(parse_words(BBOX), SVG)
        self.assertEqual(words[0]["baselines"], [190.5])
        # a chord: both noteheads share the box and both baselines are reported
        self.assertEqual(words[1]["baselines"], [180.25, 195.75])
        # the numeral's second <use> at the same x lies far below its box and is not its glyph
        self.assertEqual(words[4]["baselines"], [140.0])

    @unittest.skipUnless(POPPLER, "pdftotext (poppler) is not installed")
    def test_report_positions_the_rare_glyphs_and_only_counts_the_common_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            with (
                patch("scorepipe.glyph_inventory.run_tool", side_effect=_fake_tool),
                patch("scorepipe.glyph_inventory.page_svg", return_value=SVG),
            ):
                report = glyph_report(pdf)
                explicit = glyph_report(pdf, codepoints=["E0A4"])
                counted_only = glyph_report(pdf, with_baselines=False)

        self.assertEqual(report["glyphs"], 6)
        self.assertEqual(report["glyph_words"], 5)
        positioned = {tuple(row["codepoints"]) for row in report["positions"]}
        self.assertEqual(positioned, {("U+E0F5",), ("U+E0F6",), ("U+E510",)})
        numeral = next(row for row in report["positions"] if row["codepoints"] == ["U+E510"])
        self.assertEqual(numeral["baselines"], [140.0])
        self.assertEqual(numeral["names"], ["ottava"])
        self.assertEqual(numeral["bbox"], [300.0, 100.0, 306.0, 181.7])
        # the noteheads are common: positioned only when asked for by codepoint
        self.assertEqual(len(explicit["positions"]), 2)
        self.assertNotIn("baselines", counted_only["positions"][0])

    @unittest.skipUnless(POPPLER, "pdftotext (poppler) is not installed")
    def test_cli_writes_text_or_json(self):
        import contextlib
        import io
        import json

        from scripts import page_probe as probe_script

        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            out = io.StringIO()
            with (
                patch("scorepipe.glyph_inventory.run_tool", side_effect=_fake_tool),
                patch("scorepipe.glyph_inventory.page_svg", return_value=SVG),
                contextlib.redirect_stdout(out),
            ):
                code = probe_script.main(["glyphs", "--pdf", str(pdf), "--page", "1", "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["page"], 1)
            self.assertEqual(len(payload["positions"]), 3)

            out = io.StringIO()
            with (
                patch("scorepipe.glyph_inventory.run_tool", side_effect=_fake_tool),
                patch("scorepipe.glyph_inventory.page_svg", return_value=SVG),
                contextlib.redirect_stdout(out),
            ):
                code = probe_script.main(["glyphs", "--pdf", str(pdf), "--page", "1"])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("U+E0F5  noteheadParenthesisLeft", text)
            self.assertIn("ottava", text)


if __name__ == "__main__":
    unittest.main()
