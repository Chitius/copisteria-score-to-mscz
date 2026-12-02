"""Pairing numbers for octave shifts: start/stop matching, idempotence, no renumbering."""

from __future__ import annotations

from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_ottava import NumberOctaveShifts

SCORE = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""

SHIFT = (
    '<direction placement="{placement}"><direction-type>'
    '<octave-shift type="{kind}" size="8"/></direction-type>'
    "<offset>{offset}</offset><staff>{staff}</staff></direction>"
)


def shift(kind: str, staff: int, offset: int = 0, placement: str = "above") -> str:
    return SHIFT.format(kind=kind, staff=staff, offset=offset, placement=placement)


def note(staff: int, duration: int = 4) -> str:
    return (
        f"<note><pitch><step>C</step><octave>4</octave></pitch><duration>{duration}</duration>"
        f"<voice>1</voice><type>quarter</type><staff>{staff}</staff></note>"
    )


def build(body: str) -> Document:
    return Document(
        ElementTree.fromstring(
            SCORE.format(
                measures=f'<measure number="1"><attributes><divisions>4</divisions>'
                f"<staves>2</staves></attributes>{body}</measure>"
            )
        )
    )


def numbers(doc: Document) -> list[str]:
    return [
        shift.get("number")
        for shift in doc.root.iter("octave-shift")
    ]


def test_two_open_spans_get_distinct_numbers_and_pair_by_staff():
    doc = build(
        shift("down", 1)
        + shift("up", 2)
        + note(1)
        + note(2)
        + shift("stop", 1)
        + shift("stop", 2)
    )
    NumberOctaveShifts().run(doc, Context())
    got = numbers(doc)
    assert len(got) == 4 and len(set(got)) == 2
    assert got[0] == got[2], "staff 1 start/stop keep one number"
    assert got[1] == got[3], "staff 2 start/stop keep one number"
    assert got[0] != got[1], "the two spans never share a number"


def test_numbering_is_idempotent():
    doc = build(shift("down", 1) + note(1) + shift("stop", 1))
    pass_obj = NumberOctaveShifts()
    first = pass_obj.run(doc, Context())
    before = numbers(doc)
    second = pass_obj.run(doc, Context())
    assert first.changed == 2
    assert second.changed == 0
    assert numbers(doc) == before


def test_existing_numbers_are_kept_and_avoided():
    doc = build(
        '<direction><direction-type><octave-shift type="down" size="8" number="1"/>'
        "</direction-type><staff>1</staff></direction>"
        + note(1)
        + '<direction><direction-type><octave-shift type="stop" size="8" number="1"/>'
        "</direction-type><staff>1</staff></direction>"
        + shift("up", 2)
        + note(2)
        + shift("stop", 2)
    )
    NumberOctaveShifts().run(doc, Context())
    got = numbers(doc)
    assert got[:2] == ["1", "1"], "a numbered pair is not renumbered"
    assert got[2] == got[3] and got[2] != "1"


def test_nested_spans_on_one_staff_pair_in_order():
    """An 8va can wrap a 15ma; stops arrive inner first, starts outer first."""
    inner = (
        '<direction><direction-type><octave-shift type="down" size="15"/></direction-type>'
        "<staff>1</staff></direction>"
    )
    stop = (
        '<direction><direction-type><octave-shift type="stop" size="15"/></direction-type>'
        "<staff>1</staff></direction>"
    )
    doc = build(shift("down", 1) + inner + note(1) + stop + shift("stop", 1))
    NumberOctaveShifts().run(doc, Context())
    got = numbers(doc)
    assert got[0] == got[-1], "the outer 8va keeps one number"
    assert got[1] == got[2], "the inner 15ma keeps one number"
    assert got[0] != got[1]


def test_stray_stop_does_not_steal_an_open_span():
    """A stop with no start on its staff gets its own number, not the open 8va's."""
    doc = build(shift("down", 1) + shift("stop", 2) + note(1) + note(2) + shift("stop", 1))
    NumberOctaveShifts().run(doc, Context())
    got = numbers(doc)
    assert len(got) == 3, "one start plus two stops"
    assert got[0] == got[2], "the real staff-1 pair stays paired"
    assert got[1] not in (got[0], got[2]), "the stray stop keeps a number of its own"


def test_stop_written_before_its_start_pairs_by_musical_position():
    """A measure rewrite may leave the stop at the bar head with an offset."""
    doc = build(
        '<direction placement="above"><direction-type><octave-shift type="stop" size="8"/>'
        "</direction-type><offset>12</offset><staff>1</staff></direction>"
        + shift("down", 1, offset=4)
        + "".join(note(1) for _ in range(4))
    )
    NumberOctaveShifts().run(doc, Context())
    got = numbers(doc)
    assert len(got) == 2 and got[0] == got[1], "stop and start pair up by onset, not document order"


def test_pipeline_pairs_every_span_end_to_end():
    from scorepipe.core.pipeline import run_pipeline
    from scorepipe.passes import STRUCTURAL_PASSES

    body1 = (
        shift("down", 1)
        + shift("up", 2)
        + "".join(note(1) for _ in range(4))
        + "<backup><duration>16</duration></backup>"
        + "".join(note(2) for _ in range(4))
    )
    body2 = (
        shift("stop", 1)
        + shift("stop", 2)
        + "".join(note(1) for _ in range(4))
        + "<backup><duration>16</duration></backup>"
        + "".join(note(2) for _ in range(4))
    )
    doc = Document(
        ElementTree.fromstring(
            SCORE.format(
                measures=f'<measure number="1"><attributes><divisions>4</divisions><staves>2</staves>'
                f"<time><beats>4</beats><beat-type>4</beat-type></time></attributes>{body1}</measure>"
                f'<measure number="2">{body2}</measure>'
            )
        )
    )
    ctx = Context()
    report = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
    pairs: dict[str, list[tuple[str, str]]] = {}
    for direction in doc.root.iter("direction"):
        shift_element = direction.find("direction-type/octave-shift")
        if shift_element is None:
            continue
        pairs.setdefault(shift_element.get("number") or "<none>", []).append(
            (shift_element.get("type"), direction.findtext("staff") or "1")
        )
    assert "<none>" not in pairs, "the pipeline left an unnumbered octave shift"
    assert len(pairs) == 2
    for number, spans in pairs.items():
        starts = [staff for kind, staff in spans if kind != "stop"]
        stops = [staff for kind, staff in spans if kind == "stop"]
        assert len(starts) == 1 and len(stops) == 1, f"pair {number} is malformed: {spans}"
        assert starts == stops, f"pair {number} crosses staves: {spans}"

    second = run_pipeline(doc, ctx, structural=STRUCTURAL_PASSES, verifiers=[])
    assert second.phases[0].changes == 0, "the numbered pipeline is not a fixed point"
    assert report.phases[0].stable
