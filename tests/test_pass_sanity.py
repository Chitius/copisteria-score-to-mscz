from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest

from scorepipe.core.document import Document
from scorepipe.core.pass_base import Context
from scorepipe.loader import load_pages
from scorepipe.passes import INJECT_PASSES, STRUCTURAL_PASSES
from scorepipe.sanity import PassContract, run_contract

PART = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def note(
    step="C",
    octave=4,
    duration=16,
    *,
    voice="1",
    staff=None,
    chord=False,
    tie=None,
    rest=False,
    hidden=False,
    note_type=None,
    extra="",
):
    chord_tag = "<chord/>" if chord else ""
    if rest:
        body = f"<rest/>{extra}"
    else:
        body = f"<pitch><step>{step}</step><octave>{octave}</octave></pitch>{extra}"
    staff_tag = f"<staff>{staff}</staff>" if staff else ""
    tie_tag = f'<tie type="{tie}"/>' if tie else ""
    hidden_attr = ' print-object="no"' if hidden else ""
    type_tag = f"<type>{note_type}</type>" if note_type else ""
    return (
        f"<note{hidden_attr}>{chord_tag}{body}<duration>{duration}</duration>{tie_tag}"
        f"<voice>{voice}</voice>{type_tag}{staff_tag}</note>"
    )


def measure(number, body, *, time=True, clef=False, key=False):
    head = ""
    if time:
        head += "<time><beats>4</beats><beat-type>4</beat-type></time>"
    if clef:
        head += "<clef><sign>G</sign><line>2</line></clef>"
    if key:
        head += "<key><fifths>0</fifths></key>"
    attrs = f"<attributes><divisions>4</divisions>{head}</attributes>" if head else ""
    return f'<measure number="{number}">{attrs}{body}</measure>'


def build(measures):
    return Document(ElementTree.fromstring(PART.format(measures=measures)))


FIXTURES = Path(__file__).parent / "fixtures"


def simple():
    return build(measure(1, note("C")) + measure(2, note("D")))


def duplicate_ties():
    return build(measure(1, note("C", tie="start", extra='<tie type="start"/>')) + measure(2, note("D")))


def tie_slur_pair():
    return build(
        measure(
            1,
            note("C", duration=8, tie="start", extra='<notations><slur type="start" number="1"/></notations>')
            + note("C", duration=8, tie="stop", extra='<notations><slur type="stop" number="1"/></notations>'),
        )
        + measure(2, note("D"))
    )


def beam_run():
    notes = "".join(
        note(step, duration=2, note_type="eighth")
        for step in ("C", "D", "E", "F", "G", "A", "B", "C")
    )
    return build(measure(1, notes))


def adjacent_slurs():
    return build(
        measure(1, note("G", extra='<notations><slur type="start" number="1"/></notations>'))
        + measure(
            2,
            note(
                "A",
                extra='<notations><slur type="stop" number="1"/><slur type="start" number="2"/></notations>',
            ),
        )
        + measure(3, note("E", extra='<notations><slur type="stop" number="2"/></notations>'))
    )


def redundant_time():
    return build(measure(1, note("C")) + measure(2, note("D")))


def unprinted_meter():
    """3/4 printed, an unprinted 6/8 of the same length, then an unprinted 4/4 that changes it."""

    def bar(number, beats, beat_type, *, quarters, printed):
        mark = "" if printed else ' print-object="no"'
        return (
            f'<measure number="{number}"><attributes><divisions>4</divisions>'
            f"<time{mark}><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time>"
            f"</attributes>{note('C', duration=4) * quarters}</measure>"
        )

    return build(
        bar(1, 3, 4, quarters=3, printed=True)
        + bar(2, 6, 8, quarters=3, printed=False)
        + bar(3, 4, 4, quarters=4, printed=False)
    )


def initial_hidden_meter():
    """The OMR marked the printed opening 4/4 as hidden; it must become visible, not stay grey."""
    return build(
        '<measure number="1"><attributes><divisions>4</divisions>'
        '<time print-object="no"><beats>4</beats><beat-type>4</beat-type></time>'
        f"</attributes>{note('C', duration=16)}</measure>"
    )


def synthesized_start_clef():
    """A mid-bar G is also written at beat 0; only the beat-1 G and final F are real."""
    body = (
        '<measure number="1"><attributes><divisions>4</divisions>'
        '<time><beats>4</beats><beat-type>4</beat-type></time>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        + note("C", duration=16, staff=2, voice="5")
        + "</measure>"
    )
    body += (
        '<measure number="2"><attributes><divisions>4</divisions>'
        '<clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
        + note("D", duration=4, staff=2, voice="5")
        + '<attributes><clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
        + note("E", duration=4, staff=2, voice="5")
        + '<attributes><clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
        + note("F", duration=8, staff=2, voice="5")
        + "</measure>"
    )
    return build(body)


def meters_facts():
    """The transcription reads 4/4 and invents a 5/8; the facts say the page prints 3/4 once."""

    def bar(number, beats, beat_type, *, quarters, printed):
        mark = "" if printed else ' print-object="no"'
        return (
            f'<measure number="{number}"><attributes><divisions>4</divisions>'
            f"<time{mark}><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time>"
            f"</attributes>{note('C', duration=4) * quarters}</measure>"
        )

    doc = build(
        bar(1, 4, 4, quarters=3, printed=True) + bar(2, 5, 8, quarters=3, printed=False)
    )
    return Context(facts={"meters": [{"measure": 1, "beats": 3, "beat_type": 4}]}), doc


def hidden_rest():
    return build(
        measure(
            1,
            note("C", duration=8)
            + note(duration=8, rest=True, hidden=True, extra="<display-step>C</display-step>"),
        )
    )


def mixed_chord_members():
    """A half-note chord whose second member was read as an eighth; both carry duration 8."""
    return build(
        measure(
            1,
            note("C", 5, duration=8, note_type="half")
            + note("E", 5, duration=8, chord=True, note_type="eighth")
            + note(duration=8, rest=True),
        )
    )


def redundant_clef_key():
    return build(measure(1, note("C"), clef=True, key=True) + measure(2, note("D"), clef=True, key=True))


def duplicate_notes():
    return build(measure(1, note("C") + note("C", chord=True) + note("E", chord=True)))


def trailing_duplicate():
    return build(measure(1, note("C", duration=16)) + measure(2, note("C", duration=8)))


def overflow_duplicate():
    return build(
        measure(1, note("C", duration=16) + note("E", duration=4))
        + measure(2, note("E", duration=8))
    )


def pickup():
    return build(measure(1, note("C", duration=8)) + measure(2, note("D")))


def empty_staff():
    return build(measure(1, note("C")) + measure(2, note("C", staff=2)))


def fragmented():
    return build(
        measure(1, note("C") + note("E", chord=True) + "<backup><duration>16</duration></backup>" + note("G", duration=8) + note("A", duration=8))
    )


def fragmented_with_grace_and_staff2_clef():
    grace = (
        '<note><grace/><pitch><step>B</step><octave>5</octave></pitch>'
        "<voice>1</voice><type>16th</type><staff>1</staff></note>"
    )
    body = (
        note("C", duration=8, staff=1, voice="1")
        + "<forward><duration>4</duration></forward>"
        + note("E", duration=2, staff=1, voice="1")
        + "<backup><duration>2</duration></backup>"
        + note("F", duration=2, staff=1, voice="1")
        + grace
        + note("G", duration=2, staff=1, voice="1")
        + "<backup><duration>16</duration></backup>"
        + note("F", octave=2, duration=8, staff=2, voice="5")
        + '<attributes><clef number="2"><sign>G</sign><line>2</line></clef></attributes>'
        + "<forward><duration>4</duration></forward>"
        + note("C", octave=4, duration=4, staff=2, voice="5")
    )
    return build(measure(1, body))


def two_voices():
    return build(
        measure(1, note("C") + "<backup><duration>16</duration></backup>" + note("E", duration=16, voice="2"))
        + measure(2, note("D"))
    )


def two_voices_with_mid_bar_clef():
    """Two voices that merge, with a clef change halfway through the bar."""
    body = (
        note("C", duration=8, voice="1")
        + "<attributes><clef><sign>F</sign><line>4</line></clef></attributes>"
        + note("D", duration=8, voice="1")
        + "<backup><duration>16</duration></backup>"
        + note("E", octave=3, duration=16, voice="2")
    )
    return build(measure(1, body) + measure(2, note("G")))


def two_voices_disjoint_protected():
    """Three voices with disjoint protected quarters that pack into two voices."""
    v1 = "".join(note("D", octave=3, duration=2, voice="1", note_type="eighth") for _ in range(8))
    v2 = (
        note("C", octave=4, duration=4, voice="2", note_type="quarter")
        + "<forward><duration>6</duration></forward>"
        + note("E", octave=3, duration=2, voice="2", note_type="eighth")
    )
    v3 = "<forward><duration>10</duration></forward>" + note(
        "A", octave=3, duration=4, voice="3", note_type="quarter"
    )
    body = (
        v1
        + "<backup><duration>16</duration></backup>"
        + v2
        + "<backup><duration>12</duration></backup>"
        + v3
    )
    return build(measure(1, body) + measure(2, note("G")))


def redundant_voices():
    return build(
        measure(1, note("C") + "<backup><duration>16</duration></backup>" + note("C", duration=16, voice="2"))
        + measure(2, note("D"))
    )


def orphan_tuplet_modifier():
    body = (
        '<forward><duration>6</duration><voice>5</voice><staff>2</staff></forward>'
        + note("C", octave=3, duration=6, voice="5", staff=2, note_type="eighth")
        + note("E", octave=3, duration=12, voice="5", staff=2, note_type="quarter")
        + note("G", octave=3, duration=24, voice="5", staff=2, note_type="half")
        + "<backup><duration>48</duration></backup>"
        + note(
            "F",
            octave=2,
            duration=4,
            voice="6",
            staff=2,
            note_type="eighth",
            extra="<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>",
        )
        + note(duration=44, voice="6", staff=2, rest=True)
    )
    return build(
        '<measure number="1"><attributes><divisions>12</divisions>'
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure>"
    )


def junk_voices():
    body = (
        note("C", octave=3, duration=16, voice="1", staff=2, note_type="whole")
        + "<backup><duration>16</duration></backup>"
        + '<note><rest measure="yes"/><duration>16</duration><voice>2</voice><staff>2</staff></note>'
        + note("C", octave=3, duration=2, voice="2", staff=2, note_type="eighth")
        + note(duration=14, voice="2", staff=2, rest=True)
    )
    return build(measure(1, body) + measure(2, note("D", staff=2)))


def overflow():
    return build(
        measure(1, note("C", duration=20))
        + measure(2, note("D") + "<backup><duration>16</duration></backup>" + note("E", duration=16, voice="2"))
    )


def overflow_rest():
    return build(measure(1, note("C", duration=16) + note(duration=8, rest=True)) + measure(2, note("D")))


def forward_crash():
    body = (
        note("C", duration=14280)
        + '<forward><duration>26040</duration><voice>2</voice><staff>1</staff></forward>'
        + "<backup><duration>40320</duration></backup>"
        + note("D", duration=10080)
    )
    return build(
        '<measure number="1"><attributes><divisions>10080</divisions>'
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{body}</measure>"
    )


def tuplet_rest():
    return build(
        '<measure number="1"><attributes><divisions>10080</divisions>'
        "<time><beats>1</beats><beat-type>4</beat-type></time></attributes>"
        '<note><pitch><step>C</step><octave>4</octave></pitch><duration>7560</duration><voice>1</voice><type>eighth</type><dot/></note>'
        '<note><rest/><duration>1680</duration><voice>1</voice><type>16th</type>'
        "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes>"
        "<normal-type>16th</normal-type></time-modification></note>"
        "</measure>"
    )


def aligned():
    return build(
        measure(1, note("C") + note("E", chord=True) + "<backup><duration>16</duration></backup>" + note("G", duration=16, voice="2"))
    )


def odd_voices():
    return build(measure(1, note("C", voice="5") + note("D", chord=True, voice="5")))


def orphan_slur():
    return build(measure(1, note("C", extra='<notations><slur type="start" number="1"/></notations>')))


def short_voice():
    return build(
        measure(1, note("C", duration=8))
        + measure(2, note("D", duration=8))
        + measure(3, note("E"))
    )


def grace_notes():
    body = (
        note("C", duration=16)
        + "<note><grace/><pitch><step>D</step><octave>4</octave></pitch><voice>1</voice>"
        "<type>eighth</type><dot/></note>"
        + note("E", duration=16)
        + note("F", duration=16)
        + note("G", duration=16)
    )
    return build(measure(1, body))


def page_context(name):
    model = load_pages(FIXTURES / name)
    return model.document, Context(pages=model)


def _strip_notation(doc, *, directions: bool, tags: tuple[str, ...]) -> None:
    for measure in doc.measures():
        if directions:
            for direction in list(measure.findall("direction")):
                measure.remove(direction)
        for note in measure.iter("note"):
            for tie in list(note.findall("tie")):
                note.remove(tie)
            notations = note.find("notations")
            if notations is None:
                continue
            for tag in tags:
                for child in list(notations.findall(tag)):
                    notations.remove(child)


def pages_restore():
    doc, ctx = page_context("pages_restore")
    _strip_notation(doc, directions=True, tags=("tied", "slur"))
    return ctx, doc


def pages_notation():
    doc, ctx = page_context("pages_notation")
    _strip_notation(doc, directions=True, tags=("arpeggiate", "articulations"))
    return ctx, doc


def facts_marks():
    return Context(facts={"marks": [{"measure": 1, "text": "Allegro", "tempo": 110}]}), simple()


def facts_credits():
    return Context(facts={"credits": [{"type": "title", "text": "Song Title"}]}), simple()


def facts_parts():
    return (
        Context(
            facts={
                "parts": [
                    {
                        "part": "P1",
                        "name": "Acoustic Guitar",
                        "abbreviation": "Guit.",
                        "instrument": "acoustic-guitar",
                    }
                ]
            }
        ),
        simple(),
    )


def percussion_drums():
    body = (
        "<note><unpitched><display-step>F</display-step><display-octave>4</display-octave></unpitched>"
        "<duration>8</duration><voice>1</voice><type>half</type></note>"
        "<note><unpitched><display-step>C</display-step><display-octave>5</display-octave></unpitched>"
        "<duration>4</duration><voice>1</voice><type>quarter</type></note>"
        "<note><unpitched><display-step>G</display-step><display-octave>5</display-octave></unpitched>"
        "<duration>4</duration><voice>1</voice><type>quarter</type></note>"
    )
    return build(
        '<measure number="1"><attributes><divisions>4</divisions>'
        "<time><beats>4</beats><beat-type>4</beat-type></time>"
        "<clef><sign>percussion</sign></clef></attributes>"
        f"{body}</measure>"
    )


def number_octave_shifts():
    """Two unnumbered spans open at once: an 8va on staff 1, an 8vb on staff 2."""
    body = (
        '<direction placement="above"><direction-type><octave-shift type="down" size="8"/></direction-type>'
        "<offset>0</offset><staff>1</staff></direction>"
        '<direction placement="below"><direction-type><octave-shift type="up" size="8"/></direction-type>'
        "<offset>0</offset><staff>2</staff></direction>"
        + note("C", voice="1", staff=1)
        + note("C", 3, voice="5", staff=2)
    )
    body2 = (
        '<direction placement="above"><direction-type><octave-shift type="stop" size="8"/></direction-type>'
        "<offset>0</offset><staff>1</staff></direction>"
        '<direction placement="below"><direction-type><octave-shift type="stop" size="8"/></direction-type>'
        "<offset>0</offset><staff>2</staff></direction>"
        + note("D", voice="1", staff=1)
        + note("D", 3, voice="5", staff=2)
    )
    return build(measure(1, body) + measure(2, body2))


def number_octave_shifts_nested():
    """An 8va with a 15ma inside it on staff 1, an 8vb on staff 2; stops come inner first."""
    shift = (
        '<direction placement="{placement}"><direction-type>'
        '<octave-shift type="{kind}" size="{size}"/></direction-type>'
        "<staff>{staff}</staff></direction>"
    )

    def span(kind, staff, size=8, placement="above"):
        return shift.format(kind=kind, staff=staff, size=size, placement=placement)

    first = (
        span("down", 1, 8)
        + span("down", 1, 15)
        + span("up", 2, 8, "below")
        + note("C", 5, voice="1", staff=1)
        + note("C", 3, voice="5", staff=2)
    )
    second = (
        span("stop", 1, 15)
        + span("stop", 1, 8)
        + span("stop", 2, 8, "below")
        + note("D", 5, voice="1", staff=1)
        + note("D", 3, voice="5", staff=2)
    )
    return build(measure(1, first) + measure(2, second))


def number_octave_shifts_out_of_range():
    """Two spans already numbered past MuseScore's 16-slot pairing table (a patch counter grew)."""
    shift = (
        '<direction placement="above"><direction-type>'
        '<octave-shift type="{kind}" size="8" number="{number}"/></direction-type>'
        "<staff>1</staff></direction>"
    )
    first = shift.format(kind="down", number=17) + note("C", 5, voice="1", staff=1)
    second = shift.format(kind="stop", number=17) + note("D", 5, voice="1", staff=1)
    third = shift.format(kind="down", number=18) + note("E", 5, voice="1", staff=1)
    fourth = shift.format(kind="stop", number=18) + note("F", 5, voice="1", staff=1)
    return build(
        measure(1, first) + measure(2, second) + measure(3, third) + measure(4, fourth)
    )


def anchor_octave_shifts():
    """An 8va whose start and stop are both placed with <offset> before the first note."""
    shift = (
        '<direction placement="above"><direction-type>'
        '<octave-shift type="{kind}" size="8" number="1"/></direction-type>'
        "<offset>{offset}</offset><staff>1</staff></direction>"
    )
    body = (
        shift.format(kind="down", offset=4)
        + shift.format(kind="stop", offset=12)
        + note("C", 5, duration=4, voice="1", staff=1)
        + note("D", 5, duration=4, voice="1", staff=1)
        + note("E", 5, duration=4, voice="1", staff=1)
        + note("F", 5, duration=4, voice="1", staff=1)
    )
    return build(measure(1, body))


STRUCTURAL = {pass_obj.spec.name: pass_obj for pass_obj in STRUCTURAL_PASSES}
INJECT = {pass_obj.spec.name: pass_obj for pass_obj in INJECT_PASSES}

def tuplet_forwards():
    # Shape 1: triplet eighth + forward(1/3 beat) + triplet eighth inside tuplet bracket
    # divisions = 6 -> quarter = 6 ticks, triplet eighth = 2 ticks
    body = (
        '<note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration>'
        '<voice>1</voice><type>eighth</type>'
        '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
        '<notations><tuplet type="start"/></notations></note>'
        '<forward><duration>2</duration><voice>1</voice></forward>'
        '<note><pitch><step>E</step><octave>4</octave></pitch><duration>2</duration>'
        '<voice>1</voice><type>eighth</type>'
        '<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>'
        '<notations><tuplet type="stop"/></notations></note>'
        '<note><rest/><duration>18</duration><voice>1</voice><type>half</type><dot/></note>'
    )
    return Document(
        ElementTree.fromstring(
            PART.format(
                measures=f'<measure number="1"><attributes><divisions>6</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>{body}</measure>'
            )
        )
    )


def pedal_conflicts():
    # Overlapping pedal starts + unpaired trailing stop on staff 2
    m1 = (
        '<direction placement="below"><direction-type><pedal type="start" line="yes"/></direction-type><staff>2</staff></direction>'
        + note("C", duration=8, staff="2")
        + '<direction placement="below"><direction-type><pedal type="start" line="yes"/></direction-type><staff>2</staff></direction>'
        + note("D", duration=8, staff="2")
        + '<direction placement="below"><direction-type><pedal type="stop" line="yes"/></direction-type><staff>2</staff></direction>'
        + '<direction placement="below"><direction-type><pedal type="stop" line="yes"/></direction-type><staff>2</staff></direction>'
    )
    m2 = (
        note("E", duration=16, staff="2")
        + '<direction placement="below"><direction-type><pedal type="stop" line="yes"/></direction-type><staff>2</staff></direction>'
    )
    return build(measure(1, m1) + measure(2, m2, time=False))


FACTORIES = {
    "dedupe_ties": duplicate_ties,
    "reconcile_tie_slurs": tie_slur_pair,
    "restore_beams": beam_run,
    "merge_adjacent_slurs": adjacent_slurs,
    "drop_redundant_time_signatures": redundant_time,
    "normalize_unprinted_meters": [unprinted_meter, initial_hidden_meter],
    "apply_meters_facts": meters_facts,
    "unhide_rests": hidden_rest,
    "drop_redundant_clefs": [redundant_clef_key, synthesized_start_clef],
    "drop_redundant_key_signatures": redundant_clef_key,
    "drop_duplicate_notes": duplicate_notes,
    "drop_trailing_duplicate_measure": trailing_duplicate,
    "drop_overflow_duplicates": overflow_duplicate,
    "drop_overflow_rests": overflow_rest,
    "normalize_forward_durations": forward_crash,
    "convert_tuplet_forwards": tuplet_forwards,
    "normalize_tuplet_rests": tuplet_rest,
    "dedupe_pedal_directions": pedal_conflicts,
    "normalize_grace_notes": grace_notes,
    "mark_pickup": pickup,
    "pad_empty_staves": empty_staff,
    "rebuild_voice_layers": [fragmented, fragmented_with_grace_and_staff2_clef],
    "strip_orphan_tuplet_modifiers": orphan_tuplet_modifier,
    "merge_staff_voices": [
        two_voices,
        two_voices_with_mid_bar_clef,
        two_voices_disjoint_protected,
    ],
    "drop_redundant_voices": redundant_voices,
    "drop_junk_voices": junk_voices,
    "rebase_measures": overflow,
    "merge_aligned_voices": aligned,
    "normalize_voice_numbers": odd_voices,
    "normalize_chord_member_types": mixed_chord_members,
    "sanitize_slurs": orphan_slur,
    "fill_short_measures": short_voice,
    "restore_page_ties": pages_restore,
    "restore_page_slurs": pages_restore,
    "restore_page_pedals": pages_restore,
    "restore_page_arpeggios": pages_notation,
    "restore_page_articulations": pages_notation,
    "restore_page_wedges": pages_notation,
    "number_octave_shifts": [
        number_octave_shifts,
        number_octave_shifts_nested,
        number_octave_shifts_out_of_range,
    ],
    "anchor_octave_shifts": anchor_octave_shifts,
    "normalize_percussion": percussion_drums,
    "apply_marks_facts": facts_marks,
    "apply_credits_facts": facts_credits,
    "apply_parts_facts": facts_parts,
    "hide_generic_single_part_name": lambda: Document(
        ElementTree.fromstring(
            "<score-partwise version='4.0'>"
            "<part-list><score-part id='P1'><part-name>Part 1</part-name></score-part></part-list>"
            f"<part id='P1'>{measure(1, note('C'))}</part>"
            "</score-partwise>"
        )
    ),
}

# What each pass may change.  Everything not listed must be preserved; every pass must also be
# idempotent, keep chord/cursor structure valid, not turn healthy measures unhealthy and not add
# verifier violations.
CONTRACTS = {
    "dedupe_ties": PassContract("dedupe_ties"),
    "reconcile_tie_slurs": PassContract("reconcile_tie_slurs"),
    "restore_beams": PassContract("restore_beams"),
    "merge_adjacent_slurs": PassContract("merge_adjacent_slurs"),
    "drop_redundant_time_signatures": PassContract("drop_redundant_time_signatures"),
    "normalize_unprinted_meters": PassContract("normalize_unprinted_meters"),
    "apply_meters_facts": PassContract("apply_meters_facts"),
    "unhide_rests": PassContract("unhide_rests"),
    "drop_redundant_clefs": PassContract("drop_redundant_clefs"),
    "drop_redundant_key_signatures": PassContract("drop_redundant_key_signatures"),
    "drop_duplicate_notes": PassContract("drop_duplicate_notes", allows_remove_notes=True),
    "drop_trailing_duplicate_measure": PassContract("drop_trailing_duplicate_measure", allows_add_or_remove_measures=True),
    "drop_overflow_duplicates": PassContract(
        "drop_overflow_duplicates", allows_remove_notes=True, allows_relocate_notes=True
    ),
    "drop_overflow_rests": PassContract("drop_overflow_rests", allows_remove_notes=True),
    "normalize_forward_durations": PassContract("normalize_forward_durations", allows_retime=True),
    "convert_tuplet_forwards": PassContract("convert_tuplet_forwards", allows_add_notes=True),
    "normalize_tuplet_rests": PassContract("normalize_tuplet_rests", allows_retime=True),
    "dedupe_pedal_directions": PassContract("dedupe_pedal_directions"),
    "normalize_grace_notes": PassContract("normalize_grace_notes"),
    "mark_pickup": PassContract("mark_pickup"),
    "pad_empty_staves": PassContract("pad_empty_staves", allows_add_notes=True, allows_voice_changes=True),
    "rebuild_voice_layers": PassContract(
        "rebuild_voice_layers",
        allows_add_notes=True,
        allows_remove_notes=True,
        allows_move_onsets=True,
        allows_retime=True,
        allows_voice_changes=True,
    ),
    "merge_staff_voices": PassContract(
        "merge_staff_voices",
        allows_add_notes=True,
        allows_remove_notes=True,
        allows_move_onsets=True,
        allows_retime=True,
        allows_voice_changes=True,
    ),
    "drop_redundant_voices": PassContract(
        "drop_redundant_voices", allows_remove_notes=True, allows_voice_changes=True
    ),
    "strip_orphan_tuplet_modifiers": PassContract(
        "strip_orphan_tuplet_modifiers", allows_move_onsets=True, allows_retime=True
    ),
    "drop_junk_voices": PassContract(
        "drop_junk_voices", allows_remove_notes=True, allows_voice_changes=True
    ),
    "rebase_measures": PassContract(
        "rebase_measures",
        allows_add_notes=True,
        allows_remove_notes=True,
        allows_move_onsets=True,
        allows_retime=True,
        allows_voice_changes=True,
        allows_relocate_notes=True,
    ),
    "merge_aligned_voices": PassContract("merge_aligned_voices", allows_remove_notes=True, allows_voice_changes=True),
    "normalize_voice_numbers": PassContract("normalize_voice_numbers", allows_voice_changes=True),
    "normalize_chord_member_types": PassContract("normalize_chord_member_types"),
    "sanitize_slurs": PassContract("sanitize_slurs"),
    "fill_short_measures": PassContract("fill_short_measures", allows_add_notes=True),
    "restore_page_ties": PassContract("restore_page_ties"),
    "restore_page_slurs": PassContract("restore_page_slurs"),
    "restore_page_pedals": PassContract("restore_page_pedals"),
    "restore_page_arpeggios": PassContract("restore_page_arpeggios"),
    "restore_page_articulations": PassContract("restore_page_articulations"),
    "restore_page_wedges": PassContract("restore_page_wedges"),
    "number_octave_shifts": PassContract("number_octave_shifts"),
    "anchor_octave_shifts": PassContract("anchor_octave_shifts"),
    "normalize_percussion": PassContract("normalize_percussion"),
    "apply_marks_facts": PassContract("apply_marks_facts"),
    "apply_credits_facts": PassContract("apply_credits_facts"),
    "apply_parts_facts": PassContract("apply_parts_facts"),
    "hide_generic_single_part_name": PassContract("hide_generic_single_part_name"),
}

ALL_PASSES = {**STRUCTURAL, **INJECT}
MECHANICAL = {
    name: pass_obj
    for name, pass_obj in ALL_PASSES.items()
    if pass_obj.spec.kind == "mechanical"
}


def test_every_mechanical_pass_has_a_contract():
    assert set(MECHANICAL) == set(FACTORIES), "a registered mechanical pass has no sanity fixture"
    assert set(MECHANICAL) == set(CONTRACTS), "a registered mechanical pass has no declared contract"


def _fixtures(name):
    """The fixture factories of one pass; a single callable is one fixture."""
    entry = FACTORIES[name]
    if callable(entry):
        return [entry]
    return list(entry)


def _fixture_cases():
    """(pass name, fixture factory) pairs; one case per fixture shape."""
    cases = []
    for name in sorted(MECHANICAL):
        factories = _fixtures(name)
        for index, factory in enumerate(factories):
            case_id = name if len(factories) == 1 else f"{name}-{index}"
            cases.append(pytest.param(name, factory, id=case_id))
    return cases


@pytest.mark.parametrize("name, factory", _fixture_cases())
def test_pass_obeys_contract(name, factory):
    result = factory()
    if isinstance(result, tuple):
        ctx, doc = result

        def factory():
            return _rebuild(doc)
    else:
        doc = result
        ctx = Context()
    contract = CONTRACTS[name]
    report = run_contract(MECHANICAL[name], factory, contract, ctx)
    assert report.idempotent, f"{name} is not idempotent"
    assert report.changed > 0, f"{name} fixture is a no-op; it proves nothing"
    assert not report.contract_violations, f"{name} broke its contract: {report.contract_violations}"
    assert not report.checker_violations, f"{name} failed sanity checks: {report.checker_violations}"


@pytest.mark.parametrize("name, factory", _fixture_cases())
def test_pass_reports_its_own_state_change(name, factory):
    """``run_phase`` trusts ``PassResult.changed`` instead of re-hashing per pass.

    The guard that used to run inside the pipeline (serialise the score before and after every
    pass to prove the tree moved) lives here now, and it is the stronger half of the pair: a
    pass that reports an edit must really have edited the tree, and a pass that reports nothing
    must leave it alone -- exactly the assumption the fixpoint loop is built on.  The second run
    exercises the ``changed == 0`` branch, since every fixture is a no-op by then.
    """
    result = factory()
    if isinstance(result, tuple):
        ctx, doc = result

        def factory():
            return _rebuild(doc)
    else:
        doc = result
        ctx = Context()
    before = doc.state_hash()
    first = MECHANICAL[name].run(doc, ctx)
    after_first = doc.state_hash()
    if first.changed == 0:
        assert before == after_first, f"{name} reported changed=0 but moved the document"
    else:
        assert before != after_first, (
            f"{name} reported changed={first.changed} but the document did not move; "
            "run_phase trusts that counter and would never reach a fixed point"
        )
    second = MECHANICAL[name].run(doc, ctx)
    assert second.changed == 0 and doc.state_hash() == after_first, (
        f"{name} moved the document on its second run while reporting changed={second.changed}"
    )


def _rebuild(doc):
    return Document(ElementTree.fromstring(ElementTree.tostring(doc.root)))


def test_initial_hidden_meter_becomes_visible():
    doc = initial_hidden_meter()
    STRUCTURAL["normalize_unprinted_meters"].run(doc, Context())
    time = doc.part_measures(next(iter(doc.iter_parts()))[1])[0].find("attributes/time")
    assert time is not None
    assert time.get("print-object") is None


def test_synthesized_start_clef_is_dropped_but_mid_measure_clef_stays():
    doc = synthesized_start_clef()
    STRUCTURAL["drop_redundant_clefs"].run(doc, Context())
    measure = doc.part_measures(next(iter(doc.iter_parts()))[1])[1]
    clef_attributes = [attrs for attrs in measure.findall("attributes") if attrs.find("clef") is not None]
    assert [clef.findtext("sign") for attrs in clef_attributes for clef in attrs.findall("clef")] == [
        "G",
        "F",
    ]
    children = list(measure)
    first_clef_index = children.index(clef_attributes[0])
    assert any(child.tag == "note" for child in children[:first_clef_index]), (
        "the surviving G clef must stay at its mid-measure beat, not move to the barline"
    )
