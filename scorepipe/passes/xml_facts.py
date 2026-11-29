"""Inject pass: turn already-recognised facts into MusicXML directions.

Mechanical and idempotent: a fact whose words already exist in that measure is skipped, so the
fixed-point loop can run it repeatedly. It never looks at the PDF itself.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.document import Document
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from .tempo_text import (
    TEMPO_WORDS,
    canonical_tempo_word,
    looks_like_tempo_text,
    normalize_tempo_text,
)


class ApplyMarksFacts:
    spec = PassSpec(
        name="apply_marks_facts",
        phase=Phase.INJECT,
        kind=Kind.MECHANICAL,
        owns=("text-directions",),
        description=(
            "insert words/rehearsal/metronome directions from a facts file; a tempo word gets "
            "MuseScore's palette BPM"
        ),
        measure="facts not yet present in the score",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        marks = (ctx.facts or {}).get("marks") or []
        changed = 0
        for mark in marks:
            number = int(mark.get("measure") or 0)
            part_id = mark.get("part") or None
            try:
                part = doc.part_by_id(part_id)
            except ValueError:
                continue
            measures = doc.part_measures(part)
            if not 0 < number <= len(measures):
                continue
            measure = measures[number - 1]
            divisions = doc.effective_divisions(measure, part)
            text = normalize_tempo_text((mark.get("text") or "").strip())
            tempo_word = canonical_tempo_word(mark.get("tempo_word") or "")
            if tempo_word and not text:
                text = tempo_word
            beat_ticks = float(mark.get("beat") or 0) * divisions
            placement = mark.get("placement") or "above"
            rehearsal = (mark.get("rehearsal") or "").strip()
            metronome = mark.get("tempo") or mark.get("metronome")
            tempo_text = bool(metronome and text and looks_like_tempo_text(text))
            # A tempo word carries MuseScore's palette BPM unless the fact gives a number.
            if tempo_word:
                word_tempo = metronome if metronome is not None else TEMPO_WORDS[tempo_word]
            else:
                word_tempo = None
            if rehearsal and not _has_rehearsal(measure, rehearsal):
                direction = _direction(placement)
                direction_type = ElementTree.SubElement(direction, "direction-type")
                ElementTree.SubElement(direction_type, "rehearsal").text = rehearsal
                _stamp(direction, beat_ticks)
                _insert(measure, direction)
                changed += 1
            if text and _has_words(measure, text):
                # The words are already there (an earlier run, or the OMR wrote the word as plain
                # text); a tempo word still needs its <sound tempo> to be a tempo at all.
                if word_tempo is not None and _attach_tempo(measure, text, word_tempo):
                    changed += 1
            elif text:
                direction = _direction(placement)
                direction_type = ElementTree.SubElement(direction, "direction-type")
                words = ElementTree.SubElement(direction_type, "words", _style_attributes(mark))
                words.text = text
                _stamp(direction, beat_ticks)
                if tempo_text:
                    ElementTree.SubElement(direction, "sound", {"tempo": str(metronome)})
                elif word_tempo is not None:
                    ElementTree.SubElement(direction, "sound", {"tempo": _number(word_tempo)})
                _insert(measure, direction)
                changed += 1
            if metronome and not tempo_text and word_tempo is None and not _has_metronome(measure, metronome):
                direction = _direction(placement)
                direction_type = ElementTree.SubElement(direction, "direction-type")
                metronome_element = ElementTree.SubElement(direction_type, "metronome")
                ElementTree.SubElement(metronome_element, "beat-unit").text = (
                    mark.get("beat_unit") or "quarter"
                )
                ElementTree.SubElement(metronome_element, "per-minute").text = str(metronome)
                _stamp(direction, beat_ticks)
                ElementTree.SubElement(direction, "sound", {"tempo": str(metronome)})
                _insert(measure, direction)
                changed += 1
        return PassResult(changed=changed)


def _style_attributes(mark: dict) -> dict:
    attrs = {}
    if mark.get("font_family"):
        attrs["font-family"] = str(mark["font_family"])
    if mark.get("font_size"):
        attrs["font-size"] = str(mark["font_size"])
    if mark.get("font_weight"):
        attrs["font-weight"] = str(mark["font_weight"])
    if mark.get("italic"):
        attrs["font-style"] = "italic"
    if mark.get("justify"):
        attrs["justify"] = str(mark["justify"])
    return attrs


def _has_words(measure: ElementTree.Element, text: str) -> bool:
    return any((words.text or "").strip() == text for words in measure.iter("words"))


def _has_rehearsal(measure: ElementTree.Element, text: str) -> bool:
    return any((rehearsal.text or "").strip() == text for rehearsal in measure.iter("rehearsal"))


def _has_metronome(measure: ElementTree.Element, per_minute) -> bool:
    for metronome in measure.iter("metronome"):
        if (metronome.findtext("per-minute") or "").strip() == str(per_minute):
            return True
    for sound in measure.iter("sound"):
        if (sound.get("tempo") or "").strip() == str(per_minute):
            return True
    return False


def _attach_tempo(measure: ElementTree.Element, text: str, bpm: float) -> bool:
    """Give existing plain ``<words>`` carrying ``text`` the ``<sound tempo>`` that makes them a
    tempo; True when at least one direction was upgraded.  Idempotent: a direction that already
    has a tempo, or a printed ``<metronome>``, is left alone."""
    changed = False
    for direction in measure.findall("direction"):
        words = direction.find("direction-type/words")
        if words is None or (words.text or "").strip() != text:
            continue
        if direction.find("sound[@tempo]") is not None:
            continue
        if direction.find(".//metronome") is not None:
            continue
        ElementTree.SubElement(direction, "sound", {"tempo": _number(bpm)})
        changed = True
    return changed


def _number(value) -> str:
    """``172.0`` -> ``172``, ``52.5`` -> ``52.5``; user-given strings pass through unchanged."""
    try:
        return format(float(value), "g")
    except (TypeError, ValueError):
        return str(value)


def _direction(placement: str) -> ElementTree.Element:
    return ElementTree.Element("direction", {"placement": placement})


def _stamp(direction: ElementTree.Element, offset_ticks: float) -> None:
    """Offset goes after the direction-type(s) and before <sound>."""
    if offset_ticks:
        ElementTree.SubElement(direction, "offset").text = str(int(round(offset_ticks)))


def _insert(measure: ElementTree.Element, direction: ElementTree.Element) -> None:
    index = next(
        (position for position, child in enumerate(measure) if child.tag in ("note", "forward")),
        len(measure),
    )
    measure.insert(index, direction)


INJECT_PASSES = [ApplyMarksFacts()]
