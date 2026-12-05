"""``tuplet_audit``: a printed tuplet numeral the score does not hold is a rhythm defect.

The audit is advisory evidence (a ``3`` can be a fingering), so these tests pin only what can be
decided mechanically: which text-layer words are tuplet numerals, which measures the score
itself marks as tuplets, and which numerals are page furniture rather than music.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.tuplet_audit import (
    SYSTEM_MARGIN_PT,
    inside_music_area,
    is_tuplet_numeral,
    score_tuplet_measures,
    system_bands,
)

HEADER = (
    '<?xml version="1.0"?><score-partwise version="4.0">'
    '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
)


def note(*, tuplet: tuple[int, int] | None = None, bracket: str | None = None) -> str:
    modifications = ""
    if tuplet:
        actual, normal = tuplet
        modifications = (
            "<time-modification>"
            f"<actual-notes>{actual}</actual-notes>"
            f"<normal-notes>{normal}</normal-notes>"
            "</time-modification>"
        )
    notations = f'<notations><tuplet type="{bracket}"/></notations>' if bracket else ""
    return (
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration>"
        f"<voice>1</voice><type>eighth</type>{modifications}{notations}<staff>1</staff></note>"
    )


def measure(number: int, body: str, *, first: bool = False) -> str:
    attrs = (
        "<attributes><divisions>48</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        if first
        else ""
    )
    return f'<measure number="{number}">{attrs}{body}</measure>'


class TupletAuditTest(unittest.TestCase):
    def test_numeral_recognition(self):
        for text in ("3", " 5 ", "11", "13"):
            self.assertTrue(is_tuplet_numeral(text), text)
        for text in ("4", "1", "Allegro", "", "3."):
            self.assertFalse(is_tuplet_numeral(text), text)

    def test_only_measures_with_a_tuplet_are_counted(self):
        body = (
            measure(1, note(tuplet=(3, 2), bracket="start") + note(tuplet=(3, 2), bracket="stop") + note(), first=True)
            + measure(2, note())
        )
        tmp = tempfile.NamedTemporaryFile("w", suffix=".musicxml", delete=False, encoding="utf-8")
        tmp.write(f"{HEADER}<part id=\"P1\">{body}</part></score-partwise>")
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
        counts = score_tuplet_measures(Path(tmp.name))
        self.assertEqual(counts, {1: 2}, "a bracket stop does not count, and m2 has no tuplet")

    def test_a_time_modification_alone_is_enough(self):
        body = measure(1, note(tuplet=(11, 8)) + note(), first=True)
        tmp = tempfile.NamedTemporaryFile("w", suffix=".musicxml", delete=False, encoding="utf-8")
        tmp.write(f"{HEADER}<part id=\"P1\">{body}</part></score-partwise>")
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
        self.assertEqual(score_tuplet_measures(Path(tmp.name)), {1: 1})


class TupletNumeralPageFurnitureTest(unittest.TestCase):
    """A footer page number is the same character as a tuplet numeral, and is not music."""

    LAYOUT = {
        "systems": [
            {"bbox_pt": [16.0, 72.0, 595.0, 131.0]},
            {"bbox_pt": [16.0, 200.0, 595.0, 267.0]},
            {"bbox_pt": [16.0, 706.0, 595.0, 770.0]},
        ]
    }

    def test_bands_are_widened_by_the_margin(self):
        first, _middle, last = system_bands(self.LAYOUT)
        self.assertAlmostEqual(first[0], 72.0 - SYSTEM_MARGIN_PT)
        self.assertAlmostEqual(first[1], 131.0 + SYSTEM_MARGIN_PT)
        self.assertAlmostEqual(last[1], 770.0 + SYSTEM_MARGIN_PT)

    def test_numeral_inside_a_system_is_music(self):
        bands = system_bands(self.LAYOUT)
        self.assertTrue(inside_music_area(96.0, bands), "a numeral above a staff belongs to its system")
        self.assertTrue(inside_music_area(230.0, bands))

    def test_footer_page_number_is_not_music(self):
        bands = system_bands(self.LAYOUT)
        self.assertFalse(
            inside_music_area(812.0, bands), "a footer page number is further out than any numeral"
        )
        self.assertFalse(inside_music_area(850.0, bands))

    def test_numerals_above_the_band_are_still_accepted_inside_the_margin(self):
        bands = system_bands(self.LAYOUT)
        self.assertTrue(inside_music_area(72.0 - SYSTEM_MARGIN_PT + 0.5, bands))

    def test_a_layout_without_system_boxes_never_hides_evidence(self):
        """No usable layout means "unknown", so every candidate is kept instead of filtered."""
        self.assertTrue(inside_music_area(812.0, system_bands({"systems": []})))
        self.assertTrue(inside_music_area(812.0, system_bands({"systems": [{"bbox_pt": [1, 2]}]})))
        self.assertEqual(system_bands(None), [])

    def test_a_broken_system_box_is_skipped(self):
        layout = {"systems": [{"bbox_pt": None}, {"bbox_pt": ["a", "b", "c", "d"]}, {"bbox_pt": [0, 10, 5, 20]}]}
        self.assertEqual(system_bands(layout), [(10.0 - SYSTEM_MARGIN_PT, 20.0 + SYSTEM_MARGIN_PT)])


if __name__ == "__main__":
    unittest.main()
