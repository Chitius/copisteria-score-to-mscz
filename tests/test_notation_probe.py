"""Tests for the read-only score probes behind ``page_probe.py``'s score subcommands."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.mscx import MsxcDocument
from scorepipe.notation_probe import (
    list_directions,
    list_spanners,
    measure_events,
    parse_measure_spec,
    score_survey,
    tuplet_ratios,
)

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"

SHIFT = (
    '<direction placement="above"><direction-type>'
    '<octave-shift type="{kind}" size="8" number="{number}"/>'
    "</direction-type>{offset}<staff>{staff}</staff></direction>"
)


def shift(kind: str, number: int, offset: int = 0, staff: int = 1) -> str:
    offset_xml = f"<offset>{offset}</offset>" if offset else ""
    return SHIFT.format(kind=kind, number=number, offset=offset_xml, staff=staff)


def note(step: str, octave: int, duration: int = 4, staff: int = 1, voice: int = 1) -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><type>quarter</type>"
        f"<staff>{staff}</staff></note>"
    )


def rest(duration: int = 4, voice: int = 1) -> str:
    return (
        f"<note><rest/><duration>{duration}</duration><voice>{voice}</voice>"
        f"<type>quarter</type><staff>1</staff></note>"
    )


def musicxml(body: str) -> Document:
    return Document(
        ElementTree.fromstring(
            '<score-partwise version="4.0"><part-list>'
            '<score-part id="P1"><part-name>t</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1"><attributes><divisions>4</divisions>'
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            f"{body}</measure></part></score-partwise>"
        )
    )


def mscx(body: str) -> MsxcDocument:
    return MsxcDocument(
        ElementTree.fromstring(
            '<museScore><Score><Staff id="1"><Measure>'
            "<TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
            f"<voice>{body}</voice></Measure></Staff></Score></museScore>"
        )
    )


def spanner(kind: str, subtype: str, measures: int, fractions: str) -> str:
    location = ""
    if measures:
        location += f"<measures>{measures}</measures>"
    location += f"<fractions>{fractions}</fractions>"
    return (
        f'<Spanner type="{kind}"><Ottava><subtype>{subtype}</subtype></Ottava>'
        f"<next><location>{location}</location></next></Spanner>"
    )


class DirectionListTest(unittest.TestCase):
    def test_onset_includes_the_offset_and_rows_come_in_onset_order(self):
        doc = musicxml(
            shift("stop", 2, offset=8)
            + note("C", 5)
            + shift("down", 1)
            + note("D", 5)
        )
        rows = list_directions(doc)
        self.assertEqual([row["type"] for row in rows], ["down", "stop"])
        self.assertEqual([row["onset"] for row in rows], [1.0, 2.0])
        self.assertEqual(rows[1]["offset"], 8)
        self.assertEqual(rows[0]["staff"], "1")
        self.assertEqual(rows[0]["size"], "8")

    def test_kind_and_measure_filters_narrow_the_list(self):
        doc = musicxml(shift("down", 1) + note("C", 5))
        self.assertEqual(list_directions(doc, kind="pedal"), [])
        self.assertEqual(len(list_directions(doc, kind="octave-shift")), 1)
        self.assertEqual(list_directions(doc, measures={2}), [])


class MeasureEventsTest(unittest.TestCase):
    def test_stream_shows_backup_voices_and_chord_members(self):
        body = (
            shift("down", 1)
            + note("C", 5, duration=8)
            + "<backup><duration>8</duration></backup>"
            + rest(duration=4, voice=2)
            + note("C", 4, duration=4, voice=2)
            + "<note><chord/><pitch><step>E</step><octave>4</octave></pitch>"
            "<duration>4</duration><voice>2</voice><staff>1</staff></note>"
        )
        events = measure_events(musicxml(body), 1)
        kinds = [event["kind"] for event in events]
        self.assertEqual(kinds[:2], ["direction", "note"])
        self.assertIn("backup", kinds)
        chord_member = [event for event in events if event.get("chord")]
        self.assertEqual(len(chord_member), 1)
        self.assertEqual(chord_member[0]["at"], 1.0, "a chord member shares its head's position")
        self.assertEqual(chord_member[0]["pitch"], "E4")

    def test_unknown_measure_is_an_error(self):
        with self.assertRaises(ValueError):
            measure_events(musicxml(note("C", 5)), 4)


class SpannerListTest(unittest.TestCase):
    def test_spanner_end_is_reported_in_measures_and_beats(self):
        body = spanner("Ottava", "8va", 1, "-1/8") + "<Chord><durationType>whole</durationType></Chord>"
        doc = MsxcDocument(
            ElementTree.fromstring(
                '<museScore><Score><Staff id="1">'
                "<Measure><TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
                f"<voice>{body}</voice></Measure>"
                '<Measure><voice><Chord><durationType>whole</durationType></Chord></voice></Measure>'
                "</Staff></Score></museScore>"
            )
        )
        rows = list_spanners(doc)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["kind"], "Ottava")
        self.assertEqual(row["subtype"], "8va")
        self.assertEqual((row["start_measure"], row["start"]), (1, 0))
        # One bar of 4/4 minus 1/8 whole note = 3.5 beats after the start.
        self.assertEqual((row["end_measure"], row["end"]), (1, 3.5))
        self.assertFalse(row["backwards"])

    def test_a_negative_measure_count_is_flagged_as_backwards(self):
        body = spanner("Ottava", "8va", 0, "-1/4") + "<Chord><durationType>half</durationType></Chord>"
        doc = MsxcDocument(
            ElementTree.fromstring(
                '<museScore><Score><Staff id="1"><Measure>'
                "<TimeSig><sigN>4</sigN><sigD>4</sigD></TimeSig>"
                f"<voice><Rest><durationType>half</durationType></Rest>{body}"
                "<Chord><durationType>half</durationType></Chord></voice>"
                "</Measure></Staff></Score></museScore>"
            )
        )
        row = list_spanners(doc)[0]
        self.assertEqual((row["start"], row["end"]), (2.0, 1.0))
        self.assertTrue(row["backwards"])


class TupletRatioTest(unittest.TestCase):
    def test_counts_ratios_per_measure(self):
        tuplet = (
            "<Tuplet><normalNotes>2</normalNotes><actualNotes>3</actualNotes>"
            "<baseNote>eighth</baseNote></Tuplet><Chord><durationType>eighth</durationType></Chord>"
        )
        doc = mscx(tuplet + tuplet)
        data = tuplet_ratios(doc)
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["ratios"], {"3:2 (eighth)": 2})
        self.assertEqual(data["measures"], {1: {"3:2 (eighth)": 2}})


class MeasureSpecTest(unittest.TestCase):
    def test_spec_parses_one_measure_or_a_range(self):
        self.assertIsNone(parse_measure_spec(None))
        self.assertEqual(parse_measure_spec("9"), {9})
        self.assertEqual(parse_measure_spec("9-11"), {9, 10, 11})


class ScoreSubcommandTest(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(PAGE_PROBE), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def test_directions_and_events_read_a_musicxml_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "score.musicxml"
            body = shift("down", 1) + note("C", 5) + note("D", 5)
            path.write_text(
                ElementTree.tostring(musicxml(body).root, encoding="unicode"),
                encoding="utf-8",
            )
            result = self._run("directions", "--musicxml", str(path), "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)
            self.assertEqual(rows[0]["type"], "down")

            result = self._run("events", "--musicxml", str(path), "--measure", "1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("direction octave-shift down", result.stdout)
            self.assertIn("note voice 1 staff 1", result.stdout)

    def test_events_reports_an_unknown_measure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "score.musicxml"
            path.write_text(
                ElementTree.tostring(musicxml(note("C", 5)).root, encoding="unicode"),
                encoding="utf-8",
            )
            result = self._run("events", "--musicxml", str(path), "--measure", "7")
            self.assertEqual(result.returncode, 2)
            self.assertIn("measure 7", result.stderr)

    def test_survey_reports_meters_directions_octave_shifts_and_pages(self):
        doc = musicxml(
            shift("down", 1)
            + '<direction><direction-type><dynamics><mf/></dynamics></direction-type><staff>1</staff></direction>'
            + '<direction><direction-type><words>Allegro</words></direction-type><staff>1</staff></direction>'
            + note("C", 5)
            + shift("stop", 1)
        )
        survey = score_survey(doc)
        self.assertEqual(survey["measure_count"], 1)
        self.assertEqual(survey["time_signatures"][0]["beats"], "4")
        self.assertEqual(survey["directions"]["dynamics_count"], 1)
        self.assertEqual(survey["directions"]["octave_shifts"][0]["subtype"], "8va")
        self.assertEqual(survey["directions"]["words"][0]["text"], "Allegro")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pages_dir = work / "pages"
            pages_dir.mkdir()
            xml_text = ElementTree.tostring(doc.root, encoding="unicode")
            (pages_dir / "score_p01.musicxml").write_text(xml_text, encoding="utf-8")
            score_path = work / "score.musicxml"
            score_path.write_text(xml_text, encoding="utf-8")

            res_json = self._run("survey", "--musicxml", str(score_path), "--pages-dir", str(pages_dir), "--json")
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            payload = json.loads(res_json.stdout)
            self.assertEqual(payload["pages"][0]["start_measure"], 1)

            res_txt = self._run("survey", "--musicxml", str(score_path), "--pages-dir", str(pages_dir))
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertIn("survey part=P1 measures=1", res_txt.stdout)
            self.assertIn("8va#1", res_txt.stdout)


if __name__ == "__main__":
    unittest.main()


