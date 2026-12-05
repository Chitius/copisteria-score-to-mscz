"""Move chord notes with a conflicting duration into their own voice in the mscx.

MusicXML allows a chord member to carry a different duration than the chord base, but MuseScore
coerces it to the base duration (a quarter becomes a whole note). The conflicting members are
recorded on the MusicXML side and split into a separate voice here.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.mscx import MsxcDocument
from ..core.mscx_invariants import iter_measures_with_meter
from ..core.note_values import DURATION_TYPE_BEATS, dot_multiplier
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase


def _type_for_beats() -> list[tuple[float, str, int]]:
    """``(beats, durationType, dots)`` for every fragment value, largest first.

    Capped at a whole note with one dot, as the literal table was: a fragment never needs more.
    """
    limit = DURATION_TYPE_BEATS["whole"]
    values = []
    for name in ("whole", "half", "quarter", "eighth", "16th"):
        for dots in (0, 1):
            beats = DURATION_TYPE_BEATS[name] * float(dot_multiplier(dots))
            if beats <= limit:
                values.append((beats, name, dots))
    return sorted(values, reverse=True)


#: The note value a split chord fragment can be written as.
TYPE_FOR_BEATS = _type_for_beats()


class SplitChordFragments:
    spec = PassSpec(
        name="split_chord_fragments",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("mscx-chord-fragments",),
        description="give a chord member with a conflicting duration its own voice",
        measure="chord members whose duration the importer coerced",
    )

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        fragments = (ctx.options or {}).get("chord_fragments") or []
        if not fragments:
            return PassResult()
        added = 0
        notes: list[str] = []
        for fragment in fragments:
            staff_id = str(fragment["staff"])
            staff = _staff(doc, staff_id)
            if staff is None:
                continue
            measures = staff.findall("Measure")
            number = int(fragment["measure"])
            if not 0 < number <= len(measures):
                continue
            measure = measures[number - 1]
            pitch = int(fragment["pitch"])
            chord, note = _find_note(measure, pitch, float(fragment["onset"]))
            if chord is None or note is None:
                continue
            onset = float(fragment["onset"])
            duration = float(fragment["duration"])
            if abs(_beats(chord) - duration) < 1e-6:
                continue  # already in its own voice
            remaining = _measure_beats(doc, measure) - onset - duration
            leading = _rest_values(onset) if onset > 1e-6 else []
            trailing = _rest_values(remaining) if remaining > 1e-6 else []
            if not _is_representable(duration) or leading is None or trailing is None:
                notes.append(
                    f"UNRESOLVED m{number} staff {staff_id} pitch {pitch}: "
                    f"fragment timing onset={onset:g}, duration={duration:g}, "
                    f"remaining={remaining:g} has no exact plain note values"
                )
                continue
            chord.remove(note)
            if not chord.findall("Note"):
                for voice in measure.findall("voice"):
                    if chord in list(voice):
                        voice.remove(chord)
            _new_voice(measure, fragment, note, leading, trailing)
            added += 1
        return PassResult(changed=added, notes=notes)


def _is_representable(beats: float) -> bool:
    return any(abs(value - beats) < 1e-6 for value, _name, _dots in TYPE_FOR_BEATS)


def _rest_values(beats: float) -> list[float] | None:
    """Split a rest span into exact plain values; unlike a note, a rest need not be one symbol."""
    values = []
    remaining = beats
    while remaining > 1e-6:
        value = next(
            (value for value, _name, _dots in TYPE_FOR_BEATS if value <= remaining + 1e-6),
            None,
        )
        if value is None:
            return None
        values.append(value)
        remaining = max(0.0, remaining - value)
    return values


def _staff(doc: MsxcDocument, staff_id: str):
    """The score staff with ``staff_id``, skipping the ``<Part><Staff>`` metadata nodes.

    ``MsxcDocument.staves()`` keeps only nodes with ``<Measure>`` children.  Iterating
    ``doc.root.iter("Staff")`` hits the ``<Part><Staff>`` instrument node MuseScore writes
    first (no measures) and, in the MuseScore 3 dialect, that node even carries
    ``id="1"`` -- which made this pass return the metadata node and silently do nothing.
    """
    for staff in doc.staves():
        if staff.get("id") == staff_id:
            return staff
    return None


def _find_note(measure, pitch: int, onset: float):
    cursor = 0.0
    for voice in measure.findall("voice"):
        cursor = 0.0
        for child in voice:
            if child.tag == "Chord":
                duration = _beats(child)
                if abs(cursor - onset) < 1e-4:
                    for note in child.findall("Note"):
                        if int(note.findtext("pitch") or 0) == pitch:
                            return child, note
                cursor += duration
            elif child.tag == "Rest":
                cursor += _beats(child)
    return None, None


def _new_voice(measure, fragment, note, leading, trailing) -> None:
    voice = ElementTree.SubElement(measure, "voice")
    duration = float(fragment["duration"])
    for value in leading:
        rest = ElementTree.SubElement(voice, "Rest")
        _set_type(rest, value)
    chord = ElementTree.SubElement(voice, "Chord")
    _set_type(chord, duration)
    copy = ElementTree.SubElement(chord, "Note")
    for child in note:
        if child.tag in ("pitch", "tpc"):
            copy.append(ElementTree.fromstring(ElementTree.tostring(child)))
    for child in note:
        if child.tag in ("pitch", "tpc", "eid"):
            continue
        copy.append(ElementTree.fromstring(ElementTree.tostring(child)))
    for value in trailing:
        rest = ElementTree.SubElement(voice, "Rest")
        _set_type(rest, value)


def _measure_beats(doc, target) -> float:
    """Follow TimeSig changes (including top-staff inheritance) up to `target`."""
    for _staff, _index, measure, meter in iter_measures_with_meter(doc):
        if measure is target:
            return float(meter * 4)
    return 4.0


def _set_type(element, beats: float) -> None:
    # MuseScore's reader fixes a chord's ticks from ``<durationType>`` using the dots it has read
    # *so far* (``core/musescore_ticks.element_written``), so the writer emits ``<dots>`` first.
    # Measured on 4.6.5: writing the type first makes MuseScore read a dotted quarter as a plain
    # quarter and re-export it with an explicit ``<duration>``.
    for value, name, dots in TYPE_FOR_BEATS:
        if abs(value - beats) < 1e-6:
            if dots:
                ElementTree.SubElement(element, "dots").text = str(dots)
            ElementTree.SubElement(element, "durationType").text = name
            return
    raise ValueError(f"unsupported fragment duration: {beats:g} quarter notes")


def _beats(element) -> float:
    name = element.findtext("durationType") or "quarter"
    base = DURATION_TYPE_BEATS.get(name, 1.0)
    dots = int(element.findtext("dots") or 0)
    return base * float(dot_multiplier(dots))


FRAGMENTS = SplitChordFragments()
