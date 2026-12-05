"""Octave-shift numbering: pair the directions, and keep every number inside MuseScore's table.

MuseScore 4.6.5 tracks open octave shifts in a fixed table of
:data:`~scorepipe.core.invariants.OCTAVE_SHIFT_NUMBER_LIMIT` entries; a start numbered above it is
ignored for the pitch fold and the delivery silently prints the notes an octave high (measured:
``number`` 1..16 fold, 17+ do not).  ``NumberOctaveShifts`` therefore recycles numbers instead of
continuing a global counter, and the verifier below catches a file that arrives numbered too high
from anywhere else.
"""

from __future__ import annotations

from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import OCTAVE_SHIFT_NUMBER_LIMIT, octave_shift_numbers_out_of_range
from scorepipe.core.pass_base import Context
from scorepipe.passes.xml_ottava import NUMBER_OCTAVE_SHIFTS

PART = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def _note(step="C", octave=5, duration=16, voice="1", staff=1):
    return (
        f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><staff>{staff}</staff></note>"
    )


def _shift(kind, number=None, staff="1", size="8", offset=None):
    number_attr = f' number="{number}"' if number is not None else ""
    offset_tag = f"<offset>{offset}</offset>" if offset is not None else ""
    return (
        f'<direction placement="above"><direction-type>'
        f'<octave-shift type="{kind}" size="{size}"{number_attr}/></direction-type>'
        f"{offset_tag}<staff>{staff}</staff></direction>"
    )


def _measure(number, body):
    attrs = (
        "<attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type>"
        "</time></attributes>"
    )
    return f'<measure number="{number}">{attrs}{body}</measure>'


def _doc(*measures):
    return Document(ElementTree.fromstring(PART.format(measures="".join(measures))))


def _shifts(doc):
    """``[(measure, type, staff, number)]`` in document order."""
    out = []
    for _part_id, _part, number, measure in doc.iter_part_measures():
        for direction in measure.findall("direction"):
            shift = direction.find("direction-type/octave-shift")
            if shift is not None:
                out.append(
                    (number, shift.get("type"), direction.findtext("staff"), shift.get("number"))
                )
    return out


def _run(doc):
    return NUMBER_OCTAVE_SHIFTS.run(doc, Context())


def test_unnumbered_spans_on_two_staves_get_their_own_numbers():
    doc = _doc(
        _measure(1, _shift("down", staff="1") + _shift("up", staff="2") + _note() + _note(staff=2)),
        _measure(2, _shift("stop", staff="1") + _shift("stop", staff="2") + _note() + _note(staff=2)),
    )
    assert _run(doc).changed == 4
    assert _shifts(doc) == [
        (1, "down", "1", "1"),
        (1, "up", "2", "2"),
        (2, "stop", "1", "1"),
        (2, "stop", "2", "2"),
    ]


def test_a_stopped_slot_is_reused_by_the_next_span():
    """Three spans in sequence must not walk the counter to 3 -- they reuse slot 1."""
    doc = _doc(
        _measure(1, _shift("down") + _note()),
        _measure(2, _shift("stop") + _note()),
        _measure(3, _shift("down") + _note()),
        _measure(4, _shift("stop") + _note()),
        _measure(5, _shift("down") + _note()),
        _measure(6, _shift("stop") + _note()),
    )
    _run(doc)
    assert [entry[3] for entry in _shifts(doc)] == ["1", "1", "1", "1", "1", "1"]


def test_a_span_starting_on_a_barline_reuses_the_released_slot():
    """Back-to-back whole-bar brackets share one slot: the table stays small without lying."""
    doc = _doc(
        _measure(1, _shift("down") + _note()),
        _measure(2, _shift("stop") + _shift("down") + _note()),
        _measure(3, _shift("stop") + _note()),
    )
    _run(doc)
    assert [entry[3] for entry in _shifts(doc)] == ["1", "1", "1", "1"]


def test_nested_spans_keep_distinct_slots():
    doc = _doc(
        _measure(1, _shift("down", size="8") + _shift("down", size="15") + _note()),
        _measure(2, _shift("stop", size="15") + _shift("stop", size="8") + _note()),
    )
    _run(doc)
    assert [entry[3] for entry in _shifts(doc)] == ["1", "2", "2", "1"]


def test_a_span_stopping_mid_bar_keeps_its_slot_until_the_bar_is_over():
    """Same-bar neighbours must differ: MuseScore places a mid-bar onset slightly off.

    Measured on a delivered score: an 8vb on staff 2 ending at beat 1/2 and an 8va on staff 1
    starting at beat 1 of the same bar shared slot 1, the importer paired the 8va's start with the
    8vb's stop, and the 8va bracket vanished from the delivery.  A span ending on a barline still
    releases there, so consecutive whole-bar brackets keep reusing a slot.
    """
    doc = _doc(
        _measure(1, _shift("up", staff="2", offset=8) + _note() + _note(staff=2)),
        _measure(
            2,
            _shift("stop", staff="2", offset=2)
            + _shift("down", staff="1", offset=4)
            + _note()
            + _shift("stop", staff="1", offset=12)
            + _note(),
        ),
    )
    _run(doc)
    numbers = {entry[:3]: entry[3] for entry in _shifts(doc)}
    shift_vb = numbers[(1, "up", "2")]
    shift_va = numbers[(2, "down", "1")]
    assert shift_vb != shift_va, "a same-bar neighbour must not borrow the slot of the span it follows"
    assert numbers[(2, "stop", "2")] == shift_vb
    assert numbers[(2, "stop", "1")] == shift_va


def test_numbers_above_the_limit_are_compacted_into_it():
    """The OMR's passes and a patch counter both like to continue past the table."""
    doc = _doc(
        _measure(1, _shift("down", number=17) + _note()),
        _measure(2, _shift("stop", number=17) + _note()),
        _measure(3, _shift("down", number=18) + _note()),
        _measure(4, _shift("stop", number=18) + _note()),
    )
    result = _run(doc)
    assert result.changed == 4
    assert [entry[3] for entry in _shifts(doc)] == ["1", "1", "1", "1"]
    assert all(int(entry[3]) <= OCTAVE_SHIFT_NUMBER_LIMIT for entry in _shifts(doc))


def test_second_run_writes_nothing():
    doc = _doc(
        _measure(1, _shift("down", number=23) + _shift("up", staff="2", number=24) + _note()),
        _measure(2, _shift("stop", number=23) + _shift("stop", staff="2", number=24) + _note()),
    )
    first = _run(doc)
    assert first.changed > 0
    before = doc.state_hash()
    second = _run(doc)
    assert second.changed == 0
    assert doc.state_hash() == before


def test_verifier_reports_a_number_above_the_table():
    doc = _doc(_measure(1, _shift("down", number=17) + _note()))
    codes = [violation.code for violation in octave_shift_numbers_out_of_range(doc, Context())]
    assert codes == ["octave-shift-number-out-of-range"]


def test_verifier_accepts_the_last_slot_and_the_pass_clears_the_finding():
    doc = _doc(_measure(1, _shift("down", number=OCTAVE_SHIFT_NUMBER_LIMIT) + _note()))
    assert octave_shift_numbers_out_of_range(doc, Context()) == []
    _run(doc)
    assert octave_shift_numbers_out_of_range(doc, Context()) == []
