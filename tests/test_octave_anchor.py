"""Octave-shift anchoring: offset directions move to the cursor position of their onset."""

from __future__ import annotations

from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_ottava_anchor import AnchorOctaveShifts

SCORE = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def shift(kind: str, offset: int, staff: int = 1) -> str:
    return (
        '<direction placement="above"><direction-type>'
        f'<octave-shift type="{kind}" size="8" number="1"/></direction-type>'
        f"<offset>{offset}</offset><staff>{staff}</staff></direction>"
    )


def note(step: str, octave: int, duration: int = 4, staff: int = 1) -> str:
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>1</voice><type>quarter</type>"
        f"<staff>{staff}</staff></note>"
    )


def build(body: str) -> Document:
    return Document(
        ElementTree.fromstring(
            SCORE.format(
                measures=f'<measure number="1"><attributes><divisions>4</divisions>'
                f"<time><beats>4</beats><beat-type>4</beat-type></time></attributes>{body}</measure>"
            )
        )
    )


def measure_body(doc: Document):
    part = doc.root.find("part")
    return list(part.find("measure"))


def test_offset_directions_move_to_the_note_at_their_onset():
    doc = build(
        shift("down", 4)
        + shift("stop", 12)
        + note("C", 5)
        + note("D", 5)
        + note("E", 5)
        + note("F", 5)
    )
    result = AnchorOctaveShifts().run(doc, Context())
    body = measure_body(doc)
    tags = [child.tag for child in body]
    # attributes, note C, direction 8va, note D, note E, direction stop, note F
    assert tags == ["attributes", "note", "direction", "note", "note", "direction", "note"], tags
    assert result.changed == 2
    for direction in (body[2], body[5]):
        assert direction.find("offset") is None, "the offset is dropped once the element is placed"
    assert body[2].find("direction-type/octave-shift").get("type") == "down"
    assert body[5].find("direction-type/octave-shift").get("type") == "stop"


def test_direction_without_an_onset_at_its_target_is_left_alone():
    doc = build(shift("down", 2) + note("C", 5) + note("D", 5) + note("E", 5) + note("F", 5))
    before = ElementTree.tostring(doc.root)
    result = AnchorOctaveShifts().run(doc, Context())
    assert result.changed == 0
    assert ElementTree.tostring(doc.root) == before


def test_anchoring_is_idempotent():
    doc = build(
        shift("down", 4)
        + shift("stop", 12)
        + note("C", 5)
        + note("D", 5)
        + note("E", 5)
        + note("F", 5)
    )
    pass_obj = AnchorOctaveShifts()
    first = pass_obj.run(doc, Context())
    after_first = ElementTree.tostring(doc.root)
    second = pass_obj.run(doc, Context())
    assert first.changed == 2
    assert second.changed == 0
    assert ElementTree.tostring(doc.root) == after_first
