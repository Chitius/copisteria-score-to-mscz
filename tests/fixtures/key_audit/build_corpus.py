"""Build a synthetic score whose accidentals and modulation can be checked against the OMR.

Bars 1-4  A major (3 sharps), plain half notes.
Bar 5     one chord of naturals (F, C, G) plus a flat B: the stacked accidental shape a key
          signature would have if it were printed mid-system.
Bar 6     the key really changes to B flat major (2 flats).
Bars 7-12 simple notes in the new key; bar 9 carries one control sharp.
"""

from __future__ import annotations

import sys
from pathlib import Path

DIVISIONS = 4
HALF = DIVISIONS * 2


def note_xml(step, octave, *, alter=0, staff=1, chord=False, kind="half", duration=HALF, accidental=""):
    alter_xml = f"<alter>{alter}</alter>" if alter else ""
    accidental_xml = f"<accidental>{accidental}</accidental>" if accidental else ""
    chord_xml = "<chord/>" if chord else ""
    voice = 1 if staff == 1 else 5
    return (
        f"<note>{chord_xml}<pitch><step>{step}</step>{alter_xml}<octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><type>{kind}</type>"
        f"{accidental_xml}<staff>{staff}</staff></note>"
    )


def rest_xml(staff, *, duration=HALF, kind="half"):
    voice = 1 if staff == 1 else 5
    return (
        f"<note><rest/><duration>{duration}</duration><voice>{voice}</voice>"
        f"<type>{kind}</type><staff>{staff}</staff></note>"
    )


def chord_xml(notes, *, staff, kind="half", duration=HALF):
    """``notes`` = [(step, octave, alter, accidental)] stacked on one stem."""
    return "".join(
        note_xml(
            step,
            octave,
            alter=alter,
            staff=staff,
            chord=index > 0,
            kind=kind,
            duration=duration,
            accidental=accidental,
        )
        for index, (step, octave, alter, accidental) in enumerate(notes)
    )


def bar(number, staff1, staff2, *, attributes=""):
    body = staff1 + f'<backup><duration>{DIVISIONS * 4}</duration></backup>' + staff2
    return f'<measure number="{number}">{attributes}{body}</measure>'


def build() -> str:
    measures = []
    opening = (
        f"<attributes><divisions>{DIVISIONS}</divisions><key><fifths>3</fifths></key>"
        "<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>"
        '<clef number="1"><sign>G</sign><line>2</line></clef>'
        '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
    )
    for number in range(1, 5):
        measures.append(
            bar(
                number,
                note_xml("A", 4) + note_xml("E", 5),
                note_xml("A", 2, staff=2) + note_xml("E", 3, staff=2),
                attributes=opening if number == 1 else "",
            )
        )
    # Bar 5: the accidental cluster, then a half rest.
    cluster = chord_xml(
        [
            ("F", 5, 0, "natural"),
            ("C", 5, 0, "natural"),
            ("G", 5, 0, "natural"),
            ("B", 4, -1, "flat"),
        ],
        staff=1,
    )
    measures.append(
        bar(
            5,
            cluster + rest_xml(1),
            note_xml("A", 2, staff=2) + note_xml("E", 3, staff=2),
        )
    )
    # Bar 6: the real modulation to B flat major.
    measures.append(
        bar(
            6,
            note_xml("B", 4, alter=-1) + note_xml("F", 4),
            note_xml("B", 2, alter=-1, staff=2) + note_xml("F", 3, staff=2),
            attributes="<attributes><key><fifths>-2</fifths></key></attributes>",
        )
    )
    for number in range(7, 13):
        first_step, first_alter = ("F", 1) if number == 9 else ("D", 0)
        measures.append(
            bar(
                number,
                note_xml(first_step, 5, alter=first_alter) + note_xml("B", 4, alter=-1),
                note_xml("B", 2, alter=-1, staff=2) + note_xml("D", 3, staff=2),
            )
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">'
        '<score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
        '<part id="P1">' + "".join(measures) + "</part></score-partwise>"
    )


if __name__ == "__main__":
    destination = Path(sys.argv[1])
    destination.write_text(build(), encoding="utf-8")
    print(destination)
