"""``ottava_audit``: printed octave brackets versus the score's own octave shifts.

The audit exists because a missed ``8va`` is invisible to every verifier: the page still looks
correct (the notes sit where the print puts them) while playback is an octave off.  These tests pin
the two halves that can be checked without a PDF: reading the score's ``<octave-shift>`` pairs, and
deciding whether a printed bracket candidate is covered by one of them.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scorepipe.ottava_audit import annotate_candidates, score_octave_spans

HEADER = (
    '<?xml version="1.0"?><score-partwise version="4.0">'
    '<part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>'
)


def shift(kind: str, number: str, size: int = 8) -> str:
    return (
        f'<direction placement="above"><direction-type>'
        f'<octave-shift type="{kind}" size="{size}" number="{number}"/>'
        "</direction-type><staff>1</staff></direction>"
    )


def note(step: str) -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>4</octave></pitch>"
        "<duration>48</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>"
    )


def measure(number: int, body: str, *, first: bool = False) -> str:
    attrs = (
        "<attributes><divisions>48</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        if first
        else ""
    )
    return f'<measure number="{number}">{attrs}{body}</measure>'


class OctaveSpansTest(unittest.TestCase):
    def _score(self, body: str) -> Path:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".musicxml", delete=False, encoding="utf-8")
        tmp.write(f"{HEADER}<part id=\"P1\">{body}</part></score-partwise>")
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink, missing_ok=True)
        return Path(tmp.name)

    def test_a_pair_becomes_one_span_with_measure_and_beat(self):
        path = self._score(
            measure(1, note("C") + shift("down", "1") + note("D"), first=True)
            + measure(2, shift("stop", "1") + note("E"))
        )
        spans = score_octave_spans(path)
        self.assertEqual(len(spans), 1)
        span = spans[0]
        self.assertEqual(span["subtype"], "8va", "type='down' is the printed 8va")
        self.assertEqual((span["start_measure"], span["start_beat"]), (1, 1.0))
        self.assertEqual((span["end_measure"], span["end_beat"]), (2, 0.0))
        self.assertEqual(span["staff"], 1)

    def test_8vb_and_15ma_follow_musicxml_spelling(self):
        path = self._score(
            measure(1, shift("up", "1") + shift("down", "2", size=15) + note("C"), first=True)
            + measure(2, shift("stop", "1") + shift("stop", "2", size=15) + note("D"))
        )
        subtypes = sorted(span["subtype"] for span in score_octave_spans(path))
        self.assertEqual(subtypes, ["15ma", "8vb"])

    def test_an_unclosed_shift_still_produces_a_span(self):
        path = self._score(measure(1, shift("down", "1") + note("C"), first=True))
        spans = score_octave_spans(path)
        self.assertEqual(len(spans), 1)
        self.assertIsNone(spans[0]["end_beat"])
        self.assertEqual(spans[0]["end_measure"], 1)

    def test_candidates_are_matched_by_measure_overlap(self):
        spans = [
            {"subtype": "8va", "staff": 1, "start_measure": 1, "start_beat": 0.0,
             "end_measure": 2, "end_beat": 4.0},
        ]
        rows = annotate_candidates(
            [
                {"page": 1, "start_measure": 1, "end_measure": 2},
                {"page": 1, "start_measure": 5, "end_measure": 8},
                {"page": 1, "start_measure": 2, "end_measure": 4},
                {"page": 1, "start_measure": None, "end_measure": None},
            ],
            spans,
        )
        self.assertEqual([row["covered"] for row in rows], [True, False, True, False])
        self.assertEqual(rows[0]["score_spans"][0]["subtype"], "8va")
        self.assertEqual(rows[1]["score_spans"], [])


if __name__ == "__main__":
    unittest.main()
