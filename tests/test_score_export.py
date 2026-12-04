"""Tests for MIDI, individual part splitting, and concert-pitch C-score export."""

from __future__ import annotations

import tempfile
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.score_export import concert_pitch_document, export_concert_score, split_parts

_TRANSPOSING_MULTI_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <work><work-title>Duet</work-title></work>
  <part-list>
    <score-part id="P1"><part-name>Clarinet in Bb</part-name></score-part>
    <score-part id="P2"><part-name>Piano</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <key><fifths>2</fifths></key>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
        <transpose><diatonic>-1</diatonic><chromatic>-2</chromatic></transpose>
      </attributes>
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><type>half</type></note>
      <note><pitch><step>F</step><alter>1</alter><octave>4</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><accidental>sharp</accidental></note>
    </measure>
  </part>
  <part id="P2">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <key><fifths>0</fifths></key>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
      </attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type></note>
    </measure>
  </part>
</score-partwise>
"""


def test_concert_pitch_document_transposes_clarinet_and_keeps_piano():
    doc = Document(ElementTree.fromstring(_TRANSPOSING_MULTI_XML))
    concert, summary = concert_pitch_document(doc)

    assert summary["transposed_parts"] == ["P1"]
    assert summary["notes_transposed"] == 2
    assert summary["keys_transposed"] == 1

    # Original doc is untouched.
    orig_p1 = doc.parts()[0]
    assert orig_p1.find("measure/attributes/transpose") is not None
    assert orig_p1.findtext("measure/attributes/key/fifths") == "2"

    # Concert doc: Clarinet in Bb written D4/F#4 in D major (2 sharps) -> C4/E4 in C major (0 sharps).
    p1 = concert.parts()[0]
    assert p1.find("measure/attributes/transpose") is None
    assert p1.findtext("measure/attributes/key/fifths") == "0"
    pitches = [
        (n.findtext("pitch/step"), n.findtext("pitch/alter"), n.findtext("pitch/octave"))
        for n in p1.findall("measure/note")
    ]
    assert pitches == [("C", None, "4"), ("E", None, "4")]
    assert p1.findall("measure/note/accidental") == []

    # Piano stays C4 in C major.
    p2 = concert.parts()[1]
    assert p2.findtext("measure/note/pitch/step") == "C"


def test_split_parts_and_export_concert_score():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "full.musicxml"
        src.write_text(_TRANSPOSING_MULTI_XML, encoding="utf-8")

        parts_out = split_parts(src, root / "parts", export_mscz=False)
        assert len(parts_out) == 2
        assert [p["part"] for p in parts_out] == ["P1", "P2"]
        for entry in parts_out:
            p_doc = Document.load(entry["musicxml"])
            assert len(p_doc.parts()) == 1
            assert p_doc.parts()[0].get("id") == entry["part"]
            assert p_doc.root.findtext("work/work-title") == "Duet"

        concert_res = export_concert_score(src, root / "score-concert.musicxml")
        assert Path(concert_res["path"]).is_file()
        assert concert_res["notes_transposed"] == 2
