"""Tests for constrained lyric and harmony notation patches."""

from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.notation_patches import (
    apply_patches,
    list_harmonies,
    list_lyrics,
    validate_patches,
    verify_patches,
)

ROOT = Path(__file__).resolve().parents[1]

_VOCAL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Voice</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
      </attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>
    </measure>
  </part>
</score-partwise>
"""


def _ev() -> dict:
    return {
        "page": 1,
        "bbox": [40.0, 80.0, 120.0, 110.0],
        "evidence": "printed vocal line and chord symbol",
        "status": "accepted",
    }


def test_lyric_and_harmony_add_replace_remove_and_verify():
    doc = Document(ElementTree.fromstring(_VOCAL_XML))
    payload = {
        "patches": [
            {
                "op": "lyric",
                "measure": 1,
                "beat": 0,
                "staff": 1,
                "verse": 1,
                "text": "Di",
                "syllabic": "begin",
                **_ev(),
            },
            {
                "op": "lyric",
                "measure": 1,
                "beat": 1,
                "staff": 1,
                "verse": 1,
                "text": "es",
                "syllabic": "end",
                "extend": True,
                **_ev(),
            },
            {
                "op": "harmony",
                "measure": 1,
                "beat": 0,
                "staff": 1,
                "root": "C",
                "kind": "major-seventh",
                "bass": "G",
                "text": "maj7",
                **_ev(),
            },
            {
                "op": "harmony",
                "measure": 1,
                "beat": 2,
                "staff": 1,
                "root": "F#",
                "kind": "half-diminished",
                **_ev(),
            },
        ]
    }
    assert validate_patches(payload, doc, require_acceptance=True) == []
    assert apply_patches(doc, payload) == 4
    # Idempotent re-apply changes 0.
    assert apply_patches(doc, payload) == 0
    assert verify_patches(doc, payload) == []

    lyrics = list_lyrics(doc)
    assert [(r["beat"], r["syllabic"], r["text"], r["extend"]) for r in lyrics] == [
        (0.0, "begin", "Di", False),
        (1.0, "end", "es", True),
    ]
    harmonies = list_harmonies(doc)
    assert [(r["beat"], r["root"], r["kind"], r["bass"]) for r in harmonies] == [
        (0.0, "C", "major-seventh", "G"),
        (2.0, "F#", "half-diminished", None),
    ]

    # Replace and remove work cleanly.
    replace_payload = {
        "patches": [
            {
                "op": "lyric",
                "mode": "replace",
                "measure": 1,
                "beat": 0,
                "staff": 1,
                "verse": 1,
                "text": "Ky",
                "syllabic": "begin",
                **_ev(),
            },
            {
                "op": "harmony",
                "mode": "remove",
                "measure": 1,
                "beat": 2,
                "staff": 1,
                **_ev(),
            },
        ]
    }
    assert validate_patches(replace_payload, doc, require_acceptance=True) == []
    assert apply_patches(doc, replace_payload) >= 2
    assert verify_patches(doc, replace_payload) == []
    assert [r["text"] for r in list_lyrics(doc)] == ["Ky", "es"]
    assert len(list_harmonies(doc)) == 1

    # Validate against JSON schema.
    schema = json.loads((ROOT / "schemas" / "notation-patches.schema.json").read_text(encoding="utf-8"))
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return
    errors = list(Draft202012Validator(schema).iter_errors(payload))
    assert errors == [], [e.message for e in errors]
