"""Tests for explicit cross-page roster alignment with omitted resting staves."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from scorepipe.core.invariants import measure_lengths, part_measure_alignment
from scorepipe.core.pass_base import Context
from scorepipe.loader import load_pages, load_part_map, merge_pages

_PAGE1_TWO_PARTS = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Voice</part-name></score-part>
    <score-part id="P2"><part-name>Piano</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type></note>
    </measure>
    <measure number="2">
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type></note>
    </measure>
  </part>
  <part id="P2">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef><clef number="2"><sign>F</sign><line>4</line></clef></attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <backup><duration>16</duration></backup>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
    </measure>
    <measure number="2">
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <backup><duration>16</duration></backup>
      <note><pitch><step>G</step><octave>2</octave></pitch><duration>16</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
    </measure>
  </part>
</score-partwise>
"""

_PAGE2_PIANO_ONLY = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Piano</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>3</beats><beat-type>4</beat-type></time><staves>2</staves></attributes>
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>12</duration><voice>1</voice><type>half</type><dot/><staff>1</staff></note>
      <backup><duration>12</duration></backup>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>12</duration><voice>5</voice><type>half</type><dot/><staff>2</staff></note>
    </measure>
  </part>
</score-partwise>
"""


def test_default_merge_still_rejects_omitted_part_without_explicit_map():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        p1 = d / "song_p01.musicxml"
        p2 = d / "song_p02.musicxml"
        p1.write_text(_PAGE1_TWO_PARTS, encoding="utf-8")
        p2.write_text(_PAGE2_PIANO_ONLY, encoding="utf-8")

        with pytest.raises(ValueError, match="do not match first page parts"):
            merge_pages([p1, p2])


def test_explicit_part_map_aligns_omitted_resting_staff_cleanly():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "song_p01.musicxml").write_text(_PAGE1_TWO_PARTS, encoding="utf-8")
        (d / "song_p02.musicxml").write_text(_PAGE2_PIANO_ONLY, encoding="utf-8")
        pm_file = d / "part-map.json"
        pm_file.write_text(
            json.dumps({"roster": ["P1", "P2"], "pages": {"1": ["P1", "P2"], "2": ["P2"]}}),
            encoding="utf-8",
        )

        roster, mapping = load_part_map(pm_file)
        merged = load_pages(d, page_part_map=mapping, part_roster=roster)

        assert merged.part_ids == ["P1", "P2"]
        assert merged.measure_counts == [2, 1]
        assert merged.omitted_parts == [
            {"page": 2, "part": "P1", "start_measure": 3, "end_measure": 3, "measures": 1}
        ]

        doc = merged.document
        assert len(doc.part_measures(doc.parts()[0])) == 3
        assert len(doc.part_measures(doc.parts()[1])) == 3

        # Synthesized resting measure 3 for Voice (P1) inherits 3/4 meter (12 ticks) and passes verifiers.
        m3_voice = doc.part_measures(doc.parts()[0])[2]
        assert m3_voice.find("note/rest[@measure='yes']") is not None
        assert m3_voice.findtext("note/duration") == "12"

        ctx = Context()
        assert part_measure_alignment(doc, ctx) == []
        assert measure_lengths(doc, ctx) == []
