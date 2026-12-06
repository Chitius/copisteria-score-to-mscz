"""A merged grid that cannot hold a printed tuplet -- or a reading that does not add up.

``merge_pages`` rescales every page onto the LCM of the declared resolutions, which is exact but
cannot invent a grid the page never had: a 5:4 group of 32nds has no integer tick on a 1/48 grid
(``6 * 4 / 5 = 4.8``).  It merges without an error and surfaces later as ``tuplet-structure`` /
``tuplet-length`` on a bar nobody edited.

The same symptom has a second cause that ``--divisions`` cannot fix: the reader's own
``<duration>`` for a tuplet note not being an integer number of sounding ticks while its ``<type>``
says it should be.  The bar is then over- or under-full on every grid, and the warning is the only
signal that the reader, not the resolution, is wrong.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.core.document import Document
from scorepipe.loader import merged_divisions, tuplet_grid_warnings

HEADER = (
    '<?xml version="1.0"?><score-partwise version="4.0">'
    '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
    '<part id="P1">'
)


def page(*measures: str, divisions: int = 48) -> str:
    body = "".join(measures)
    return (
        HEADER
        + f'<measure number="1"><attributes><divisions>{divisions}</divisions>'
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure></part></score-partwise>"
    )


def tuplet_note(step: str, duration: int, actual: int, normal: int, note_type: str = "32nd") -> str:
    return (
        "<note><pitch><step>" + step + "</step><octave>5</octave></pitch>"
        f"<duration>{duration}</duration><type>{note_type}</type>"
        f"<time-modification><actual-notes>{actual}</actual-notes>"
        f"<normal-notes>{normal}</normal-notes></time-modification>"
        "<staff>1</staff></note>"
    )


class GridTooCoarseTest(unittest.TestCase):
    """A ratio the merged grid cannot divide: ``--divisions`` is the fix."""

    def _write(self, directory: Path, name: str, text: str) -> Path:
        path = directory / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_quintuplet_on_a_48_grid_names_the_grid_that_holds_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), "p01.musicxml", page(tuplet_note("C", 5, 5, 4)))
            messages = tuplet_grid_warnings([path], 48)
        self.assertEqual(len(messages), 1, messages)
        self.assertIn("5:4", messages[0])
        self.assertIn("--divisions 240", messages[0])
        self.assertIn("page 1", messages[0])

    def test_the_same_page_is_quiet_on_a_grid_that_divides_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), "p01.musicxml", page(tuplet_note("C", 30, 5, 4)))
            self.assertEqual(tuplet_grid_warnings([path], 240), [])

    def test_an_ordinary_triplet_fits_the_default_grid(self):
        with tempfile.TemporaryDirectory() as tmp:
            # a 16th of a 1/48 grid is 12 ticks; 12 * 2/3 = 8, an integer.
            path = self._write(Path(tmp), "p01.musicxml", page(tuplet_note("C", 12, 3, 2, "16th")))
            self.assertEqual(tuplet_grid_warnings([path], 48), [])

    def test_one_message_per_page_even_with_five_notes(self):
        notes = "".join(tuplet_note(step, 5, 5, 4) for step in ("C", "D", "E", "F", "G"))
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), "p05.musicxml", page(notes))
            messages = tuplet_grid_warnings([path], 48)
        self.assertEqual(len(messages), 1, "one page and one ratio is one finding")

    def test_the_delivered_measure_is_named_when_page_lengths_are_known(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = "<measure number=\"1\"></measure>"
            paths = [
                self._write(Path(tmp), f"p{index:02d}.musicxml", page(empty))
                for index in range(1, 5)
            ]
            paths.append(self._write(Path(tmp), "p05.musicxml", page(tuplet_note("C", 5, 5, 4))))
            messages = tuplet_grid_warnings(paths, 48, [20, 14, 12, 14, 14])
        self.assertIn("measure 61", messages[0], "20+14+12+14 = 60 measures before page 5")


class ReadingInconsistentTest(unittest.TestCase):
    """The reader's own durations do not add up: no grid fixes it, the bar needs a correction."""

    def _write(self, directory: Path, name: str, text: str) -> Path:
        path = directory / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_three_to_two_note_of_two_ticks_is_reported_as_a_reading_defect(self):
        # nominal 32nd at 48 = 6 ticks (6 * 2/3 = 4, an integer), but the reader wrote 2:
        # 2 * 2/3 = 1.33 sounding ticks, which no note value can express.
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), "p01.musicxml", page(tuplet_note("C", 2, 3, 2)))
            messages = tuplet_grid_warnings([path], 48)
        self.assertEqual(len(messages), 1, messages)
        self.assertIn("do not add up", messages[0])
        self.assertIn("no --divisions value", messages[0])

    def test_the_same_defect_is_still_reported_on_a_raised_grid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), "p01.musicxml", page(tuplet_note("C", 2, 3, 2)))
            messages = tuplet_grid_warnings([path], 240)
        self.assertTrue(messages and "do not add up" in messages[0], messages)


class SkipAndEdgeCasesTest(unittest.TestCase):
    def test_a_missing_or_broken_page_is_skipped_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "p02.musicxml"
            broken.write_text("<score-partwise", encoding="utf-8")
            self.assertEqual(
                tuplet_grid_warnings([Path(tmp) / "nope.musicxml", broken], 48), []
            )

    def test_a_zero_grid_is_not_a_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p01.musicxml"
            path.write_text(page(tuplet_note("C", 5, 5, 4)), encoding="utf-8")
            self.assertEqual(tuplet_grid_warnings([path], 0), [])


class MergedDivisionsTest(unittest.TestCase):
    def test_the_declared_grid_is_read(self):
        from xml.etree import ElementTree

        doc = Document(ElementTree.fromstring(page(tuplet_note("C", 5, 5, 4), divisions=240)))
        self.assertEqual(merged_divisions(doc), 240)

    def test_a_document_without_divisions_reports_zero(self):
        from xml.etree import ElementTree

        doc = Document(ElementTree.fromstring('<?xml version="1.0"?><score-partwise version="4.0"/>'))
        self.assertEqual(merged_divisions(doc), 0)


if __name__ == "__main__":
    unittest.main()
