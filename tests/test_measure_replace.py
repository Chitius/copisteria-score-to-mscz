"""Tests for the constrained single-measure replacement correction primitive."""

from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scorepipe.agent_facts import validate_agent_facts
from scorepipe.core.document import Document
from scorepipe.core.invariants import measure_lengths, tuplet_structure
from scorepipe.core.pass_base import Context
from scorepipe.corrections import (
    apply_corrections,
    check_corrections_in_order,
    validate_corrections,
    verify_corrections,
)

ROOT = Path(__file__).resolve().parents[1]

_GRAND_STAFF_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Piano</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>12</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <staves>2</staves>
        <clef number="1"><sign>G</sign><line>2</line></clef>
        <clef number="2"><sign>F</sign><line>4</line></clef>
      </attributes>
      <direction placement="above">
        <direction-type><dynamics><f/></dynamics></direction-type>
        <staff>1</staff>
      </direction>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>48</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <backup><duration>48</duration></backup>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>48</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
    </measure>
    <measure number="2">
      <!-- Mangled RH bar: split quintuplet across voices -->
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>36</duration><voice>1</voice><type>half</type><dot/><staff>1</staff></note>
      <note><pitch><step>G</step><octave>5</octave></pitch><duration>18</duration><voice>1</voice><type>quarter</type><dot/><staff>1</staff></note>
      <backup><duration>54</duration></backup>
      <note><pitch><step>D</step><octave>6</octave></pitch><duration>12</duration><voice>2</voice><type>quarter</type><staff>1</staff></note>
      <backup><duration>12</duration></backup>
      <note><pitch><step>G</step><octave>2</octave></pitch><duration>24</duration><voice>5</voice><type>half</type><staff>2</staff></note>
      <note><pitch><step>G</step><octave>2</octave></pitch><duration>24</duration><voice>5</voice><type>half</type><staff>2</staff></note>
    </measure>
    <measure number="3">
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>48</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
      <backup><duration>48</duration></backup>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>48</duration><voice>5</voice><type>whole</type><staff>2</staff></note>
    </measure>
  </part>
</score-partwise>
"""


def _quintuplet_correction(*, status: str = "accepted") -> dict:
    return {
        "kind": "measure-replace",
        "status": status,
        "measure": 2,
        "beat": 0,
        "staff": 1,
        "page": 1,
        "bbox": [100.0, 120.0, 260.0, 200.0],
        "evidence": "m2 RH beat 4 is a 5:4 16th quintuplet; beats 1-3 are dotted half chord C5+E5",
        "voices": [
            {
                "voice": "1",
                "events": [
                    {"pitches": ["C5", "E5"], "duration": "half."},
                    {"pitch": "A5", "duration": "16th", "tuplet": "5:4"},
                    {"pitch": "B5", "duration": "16th", "tuplet": "5:4"},
                    {"pitch": "C#6", "duration": "16th", "tuplet": "5:4", "accidental": "sharp"},
                    {"pitch": "D6", "duration": "16th", "tuplet": "5:4"},
                    {"pitch": "E6", "duration": "16th", "tuplet": "5:4"},
                ],
            }
        ],
    }


def test_measure_replace_repairs_quintuplet_and_preserves_other_staff():
    doc = Document(ElementTree.fromstring(_GRAND_STAFF_XML))
    corr = _quintuplet_correction(status="accepted")

    assert validate_corrections([corr], doc, require_acceptance=True) == []
    assert check_corrections_in_order([corr], doc) == []

    changed = apply_corrections(doc, [corr])
    assert changed == 1
    assert verify_corrections(doc, [corr]) == []

    # Verifiers must now pass cleanly on every measure (including divisions scaling on m2 and restore on m3).
    ctx = Context()
    assert measure_lengths(doc, ctx) == []
    assert tuplet_structure(doc, ctx) == []

    part = doc.parts()[0]
    m2 = doc.part_measures(part)[1]
    m3 = doc.part_measures(part)[2]
    # Divisions locally scaled from 12 to 60 on m2, then restored to 12 on m3.
    assert doc.effective_divisions(m2, part) == 60.0
    assert doc.effective_divisions(m3, part) == 12.0

    # Untouched staff 2 (LH half G2 + half G2) must remain intact!
    lh_events = [ev for ev in doc.events(m2, 60.0) if ev.staff == "2" and not ev.rest]
    assert len(lh_events) == 2
    assert all(ev.duration == 2.0 for ev in lh_events)

    # New RH staff 1 has chord C5+E5 plus 5 quintuplet 16ths with start/stop notations.
    rh_notes = [n for n in m2.findall("note") if n.findtext("staff") == "1"]
    assert len(rh_notes) == 7
    assert rh_notes[1].find("chord") is not None
    assert rh_notes[2].find("notations/tuplet[@type='start']") is not None
    assert rh_notes[6].find("notations/tuplet[@type='stop']") is not None


def test_measure_replace_rejects_beat_mismatch_and_unaccepted():
    doc = Document(ElementTree.fromstring(_GRAND_STAFF_XML))
    bad = _quintuplet_correction(status="accepted")
    # Drop one quintuplet note -> voice totals 3 + 4/5 = 19/5 != 4 quarters.
    bad["voices"][0]["events"].pop()
    problems = validate_corrections([bad], doc, require_acceptance=True)
    assert any("totals 19/5" in p and "expected 4" in p for p in problems)
    with pytest.raises(ValueError):
        apply_corrections(doc, [bad])

    # Unaccepted proposed entry is ignored by apply_corrections and rejected by require_acceptance.
    proposed = _quintuplet_correction(status="proposed")
    assert apply_corrections(doc, [proposed]) == 0
    assert any("accepted" in p for p in validate_corrections([proposed], doc, require_acceptance=True))


def test_measure_replace_validates_against_agent_facts_and_json_schema():
    payload = {
        "producer": {"pages": [1]},
        "corrections": [_quintuplet_correction(status="proposed")],
    }
    assert validate_agent_facts(payload, page_count=1) == []

    schema_path = ROOT / "schemas" / "facts.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return
    errors = list(Draft202012Validator(schema).iter_errors(payload))
    assert errors == [], [e.message for e in errors]


def test_measure_replace_survives_full_structural_inject_pipeline_cleanly():
    from scorepipe.core.invariants import VERIFIERS
    from scorepipe.core.pipeline import run_pipeline
    from scorepipe.passes import INJECT_PASSES, STRUCTURAL_PASSES

    doc = Document(ElementTree.fromstring(_GRAND_STAFF_XML))
    corr = _quintuplet_correction(status="accepted")
    assert apply_corrections(doc, [corr]) == 1

    ctx = Context()
    report = run_pipeline(
        doc,
        ctx,
        structural=list(STRUCTURAL_PASSES),
        inject=list(INJECT_PASSES),
        verifiers=list(VERIFIERS),
    )
    assert all(phase.stable for phase in report.phases)
    assert report.verifier == [], [f"{v.code} m{v.measure}: {v.detail}" for v in report.verifier]
    assert verify_corrections(doc, [corr]) == []

