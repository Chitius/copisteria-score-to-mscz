"""The cross-layer octave-shift check: did MuseScore fold the pitches on import?

The MusicXML can be completely correct -- paired directions, right ``size``, verifier green -- and
the delivered ``.mscx`` can still show every note under the bracket an octave too high, because the
fold happens inside MuseScore's importer.  ``core.ottava_fold`` compares the two trees; these tests
pin the three outcomes it must tell apart: folded, not folded, and cannot tell.
"""

from __future__ import annotations

from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.mscx import MsxcDocument
from scorepipe.core.ottava_fold import fold_violations

PART = """
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
  <part id="P1">{measures}</part>
</score-partwise>
"""


def _note(step, octave, alter=0, duration=4, staff=1):
    alter_tag = f"<alter>{alter}</alter>" if alter else ""
    return (
        f"<note><pitch><step>{step}</step>{alter_tag}<octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>1</voice><staff>{staff}</staff></note>"
    )


def _shift(kind, number="1", size="8", staff="1"):
    return (
        f'<direction placement="above"><direction-type>'
        f'<octave-shift type="{kind}" size="{size}" number="{number}"/></direction-type>'
        f"<staff>{staff}</staff></direction>"
    )


def _measure(number, body, beats=4, beat_type=4):
    attrs = (
        f"<attributes><divisions>4</divisions>"
        f"<time><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time></attributes>"
    )
    return f'<measure number="{number}">{attrs}{body}</measure>'


def _musicxml(*measures):
    return Document(ElementTree.fromstring(PART.format(measures="".join(measures))))


def _mscx(*measure_pitches, staff_id="1", spanners=None):
    """A minimal display tree; ``spanners`` maps a measure index to the subtypes it starts."""
    spanners = spanners or {}
    body = ""
    for index, pitches in enumerate(measure_pitches, start=1):
        chords = "".join(f"<Chord><Note><pitch>{p}</pitch></Note></Chord>" for p in pitches)
        starts = "".join(
            "<Spanner type=\"Ottava\"><Ottava><subtype>%s</subtype></Ottava>"
            "<next><location><measures>1</measures></location></next></Spanner>" % kind
            for kind in spanners.get(index, ())
        )
        body += f"<Measure><voice>{chords}{starts}</voice></Measure>"
    root = ElementTree.fromstring(
        f'<museScore><Score><Staff id="{staff_id}">{body}</Staff></Score></museScore>'
    )
    return MsxcDocument(root)


#: A full 4/4 bar under one 8va: C#6 F#6 A6 C#7 sound, so they are written 73/78/81/85.
WRITTEN = [73, 78, 81, 85]
SOUNDING = [85, 90, 93, 97]


def _eight_va_bar():
    return _musicxml(
        _measure(
            1,
            _shift("down")
            + _note("C", 6, 1)
            + _note("F", 6, 1)
            + _note("A", 6)
            + _note("C", 7, 1)
            + _shift("stop"),
        )
    )


def test_a_folded_bar_passes():
    violations, unchecked = fold_violations(_eight_va_bar(), _mscx(WRITTEN, spanners={1: ['8va']}))
    assert violations == []
    assert unchecked == []


def test_an_unfolded_bar_is_reported():
    """The measured defect: the bracket imports, the pitches keep their sounding octave."""
    violations, unchecked = fold_violations(_eight_va_bar(), _mscx(SOUNDING, spanners={1: ['8va']}))
    assert [violation.code for violation in violations] == ["octave-shift-fold-mismatch"]
    assert violations[0].measure == 1
    assert "+12" in violations[0].detail
    assert unchecked == []


def test_a_bracket_that_did_not_survive_is_reported():
    """A span whose start never became an Ottava is invisible to the note comparison."""
    violations, _unchecked = fold_violations(_eight_va_bar(), _mscx(WRITTEN))
    assert [violation.code for violation in violations] == ["octave-shift-span-missing"]
    assert violations[0].measure == 1


def test_a_bar_only_partly_under_the_bracket_is_not_judged():
    musicxml = _musicxml(
        _measure(
            1,
            _shift("down", number="1")
            + _note("C", 6, 1)
            + _note("F", 6, 1)
            + _shift("stop")
            + _note("A", 6)
            + _note("C", 7, 1),
        )
    )
    violations, unchecked = fold_violations(musicxml, _mscx([73, 78, 93, 97], spanners={1: ['8va']}))
    assert violations == []
    assert any("part of the bar" in note for note in unchecked)


def test_stacked_brackets_must_both_fold():
    """An 8va with a 15ma inside it moves the written pitch by three octaves in total."""
    musicxml = _musicxml(
        _measure(
            1,
            _shift("down", number="1", size="8")
            + _shift("down", number="2", size="15")
            + _note("C", 7, 1)
            + _note("C", 7, 1)
            + _note("C", 7, 1)
            + _note("C", 7, 1)
            + _shift("stop", number="2", size="15")
            + _shift("stop", number="1", size="8"),
        )
    )
    assert fold_violations(musicxml, _mscx([61, 61, 61, 61], spanners={1: ['8va', '15ma']}))[0] == []
    violations, _unchecked = fold_violations(musicxml, _mscx([97, 97, 97, 97], spanners={1: ['8va', '15ma']}))
    assert [violation.code for violation in violations] == ["octave-shift-fold-mismatch"]
