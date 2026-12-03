"""Inject pass: turn already-recognised facts into MusicXML directions.

Mechanical and idempotent: a fact whose words already exist at that measure onset is skipped, so
the fixed-point loop can run it repeatedly. It never looks at the PDF itself.
"""

from __future__ import annotations

from xml.etree import ElementTree

from ..core.directions import direction_onsets
from ..core.document import Document
from ..core.fractions import fraction_quarters as _fraction_quarters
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
        notes: list[str] = []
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
            onset_ticks = int(round(beat_ticks))
            raw_staff = mark.get("staff")
            staff = (
                raw_staff
                if isinstance(raw_staff, int) and not isinstance(raw_staff, bool) and raw_staff >= 1
                else None
            )
            placement = mark.get("placement") or "above"
            rehearsal = (mark.get("rehearsal") or "").strip()
            dashes = bool(mark.get("dashes"))
            span_measures = int(mark.get("length_measures") or 1)
            span_fractions = str(mark.get("length_fractions") or "").strip()
            if dashes and not 0 <= number - 1 + span_measures < len(measures):
                notes.append(
                    f"m{number}: dashed line would end past the last measure "
                    f"(length_measures={span_measures}); written as plain words"
                )
                dashes = False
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
                _set_staff(direction, staff)
                _insert(measure, direction)
                changed += 1
            if text and _has_words(measure, text, onset_ticks, staff=staff):
                # The words are already there (an earlier run, or the OMR wrote the word as plain
                # text); a tempo word still needs its <sound tempo> to be a tempo at all, and a
                # line word its <dashes> to carry the span.
                if word_tempo is not None and _attach_tempo(measure, text, onset_ticks, word_tempo, staff=staff):
                    changed += 1
                if dashes and _attach_dashes(
                    measure, text, onset_ticks, _next_dashes_number(part), staff=staff
                ):
                    notes.append(f"m{number}: '{text}' gained a dashed line")
                    changed += 1
            elif text:
                direction = _direction(placement)
                direction_type = ElementTree.SubElement(direction, "direction-type")
                words = ElementTree.SubElement(direction_type, "words", _style_attributes(mark))
                words.text = text
                if dashes:
                    ElementTree.SubElement(
                        ElementTree.SubElement(direction, "direction-type"),
                        "dashes",
                        {"type": "start", "number": str(_next_dashes_number(part))},
                    )
                _stamp(direction, beat_ticks)
                _set_staff(direction, staff)
                if tempo_text:
                    ElementTree.SubElement(direction, "sound", {"tempo": str(metronome)})
                elif word_tempo is not None:
                    ElementTree.SubElement(direction, "sound", {"tempo": _number(word_tempo)})
                _insert(measure, direction)
                changed += 1
            if text and dashes:
                start_number = _dashes_number_for(measure, text, onset_ticks, staff=staff)
                if start_number is not None and not _has_dashes_stop(part, start_number):
                    changed += _insert_dashes_stop(
                        doc, part, measures, number, placement, start_number,
                        span_measures, span_fractions, notes, staff=staff,
                    )
            if metronome and not tempo_text and word_tempo is None and not _has_metronome(measure, metronome):
                direction = _direction(placement)
                direction_type = ElementTree.SubElement(direction, "direction-type")
                metronome_element = ElementTree.SubElement(direction_type, "metronome")
                ElementTree.SubElement(metronome_element, "beat-unit").text = (
                    mark.get("beat_unit") or "quarter"
                )
                ElementTree.SubElement(metronome_element, "per-minute").text = str(metronome)
                _stamp(direction, beat_ticks)
                _set_staff(direction, staff)
                ElementTree.SubElement(direction, "sound", {"tempo": str(metronome)})
                _insert(measure, direction)
                changed += 1
        return PassResult(changed=changed, notes=notes)


def _dashes_number_for(
    measure: ElementTree.Element, text: str, onset_ticks: int, *, staff: int | None = None
) -> str | None:
    """The ``number`` of the dashes start attached to ``text`` at ``onset_ticks``, if any."""
    for direction in _word_directions(measure, text, onset_ticks, staff=staff):
        start = next(
            (d for d in direction.iter("dashes") if d.get("type") == "start"), None
        )
        if start is not None:
            return start.get("number") or "1"
    return None


def _attach_dashes(
    measure: ElementTree.Element,
    text: str,
    onset_ticks: int,
    number: int,
    *,
    staff: int | None = None,
) -> bool:
    """Give ``text`` at ``onset_ticks`` a ``<dashes>`` start so the span survives."""
    for direction in _word_directions(measure, text, onset_ticks, staff=staff):
        if direction.find("direction-type/dashes") is not None:
            continue
        direction_type = ElementTree.SubElement(direction, "direction-type")
        ElementTree.SubElement(direction_type, "dashes", {"type": "start", "number": str(number)})
        # <offset>/<voice>/<staff>/<sound> must stay after every direction-type.
        for tag in ("offset", "voice", "staff", "sound"):
            for trailing in direction.findall(tag):
                direction.remove(trailing)
                direction.append(trailing)
        return True
    return False


def _next_dashes_number(part: ElementTree.Element) -> int:
    used = [int(d.get("number")) for d in part.iter("dashes") if (d.get("number") or "").isdigit()]
    return max(used, default=0) + 1


def _has_dashes_stop(part: ElementTree.Element, number: str) -> bool:
    return any(
        d.get("type") == "stop" and (d.get("number") or "1") == number
        for d in part.iter("dashes")
    )


def _insert_dashes_stop(
    doc: Document,
    part: ElementTree.Element,
    measures: list,
    number: int,
    placement: str,
    dashes_number: str,
    span_measures: int,
    span_fractions: str,
    notes: list[str],
    *,
    staff: int | None = None,
) -> int:
    """Close the dashed line ``span_measures`` bars after ``number`` (plus ``span_fractions`` of a
    bar).  MuseScore builds one TextLine from the words, the dashes start and this stop; an
    unclosed start is never written, so a span past the last bar is reported instead."""
    end_index = number - 1 + span_measures
    if not 0 <= end_index < len(measures):
        notes.append(
            f"m{number}: dashed line would end past the last measure (length_measures="
            f"{span_measures}); no stop written"
        )
        return 0
    end_measure = measures[end_index]
    direction = _direction(placement)
    direction_type = ElementTree.SubElement(direction, "direction-type")
    ElementTree.SubElement(direction_type, "dashes", {"type": "stop", "number": dashes_number})
    end_beat = _fraction_quarters(span_fractions)
    if end_beat:
        divisions = doc.effective_divisions(end_measure, part)
        ElementTree.SubElement(direction, "offset").text = str(int(round(end_beat * divisions)))
    _set_staff(direction, staff)
    _insert(end_measure, direction)
    return 1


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


def _word_directions(
    measure: ElementTree.Element,
    text: str,
    onset_ticks: int,
    *,
    staff: int | None = None,
) -> list[ElementTree.Element]:
    """Directions carrying ``text`` at the exact musical onset requested by a fact."""
    onsets = direction_onsets(measure)
    return [
        direction
        for direction in measure.findall("direction")
        if onsets[id(direction)] == onset_ticks
        and (direction.findtext("direction-type/words") or "").strip() == text
        and (staff is None or (direction.findtext("staff") or "1").strip() == str(staff))
    ]


def _has_words(
    measure: ElementTree.Element, text: str, onset_ticks: int, *, staff: int | None = None
) -> bool:
    return bool(_word_directions(measure, text, onset_ticks, staff=staff))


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


def _attach_tempo(
    measure: ElementTree.Element,
    text: str,
    onset_ticks: int,
    bpm: float,
    *,
    staff: int | None = None,
) -> bool:
    """Give existing plain ``<words>`` at ``onset_ticks`` the ``<sound tempo>`` that makes them a
    tempo; True when at least one direction was upgraded.  Idempotent: a direction that already
    has a tempo, or a printed ``<metronome>``, is left alone."""
    changed = False
    for direction in _word_directions(measure, text, onset_ticks, staff=staff):
        if direction.find("sound[@tempo]") is not None:
            continue
        if direction.find(".//metronome") is not None:
            continue
        ElementTree.SubElement(direction, "sound", {"tempo": _number(bpm)})
        changed = True
    return changed


def _set_staff(direction: ElementTree.Element, staff: int | None) -> None:
    """Attach ``<staff>`` after ``<offset>`` and before ``<sound>`` when targeted."""
    if staff is not None:
        ElementTree.SubElement(direction, "staff").text = str(staff)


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


class ApplyMetersFacts:
    """Write the printed meter map from facts and drop the unprinted changes it supersedes.

    The printed meter is evidence: a transcription can misread a signature or infer one on a
    continuation page.  A map from facts replaces every meter in the transcription; signatures the
    page does not print are then removed, because an invisible signature takes layout space and
    leaves the reader counting a bar that is not the length of the meter in force.
    """

    spec = PassSpec(
        name="apply_meters_facts",
        phase=Phase.INJECT,
        kind=Kind.MECHANICAL,
        owns=("printed-meters",),
        description="write the printed meter map and drop every unprinted meter change",
        measure="meter facts not yet reflected in the score",
    )

    def run(self, doc: Document, ctx: Context) -> PassResult:
        entries = (ctx.facts or {}).get("meters") or []
        pinned: dict[int, tuple[int, int]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            number = entry.get("measure")
            beats = entry.get("beats")
            beat_type = entry.get("beat_type")
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                continue
            if not isinstance(beats, int) or not isinstance(beat_type, int):
                continue
            pinned[number] = (beats, beat_type)
        if not pinned:
            return PassResult(changed=0)

        changed = 0
        for _part_id, part in doc.iter_parts():
            measures = doc.part_measures(part)
            for number, (beats, beat_type) in sorted(pinned.items()):
                if 0 < number <= len(measures):
                    changed += _write_meter(measures[number - 1], beats, beat_type)
            for measure in measures:
                changed += _drop_unprinted_meter(measure)
        return PassResult(changed=changed)


def _write_meter(measure: ElementTree.Element, beats: int, beat_type: int) -> int:
    """Set the measure's time signature, keeping ``<attributes>`` in schema order."""
    attributes = measure.find("attributes")
    if attributes is None:
        attributes = ElementTree.Element("attributes")
        measure.insert(0, attributes)
    time = attributes.find("time")
    wanted = (str(beats), str(beat_type))
    if time is not None:
        current = (time.findtext("beats"), time.findtext("beat-type"))
        extra = [child.tag for child in time if child.tag not in ("beats", "beat-type")]
        if current == wanted and not extra and time.get("print-object") is None:
            return 0
        for child in list(time):
            time.remove(child)
        time.attrib.pop("print-object", None)
        time.attrib.pop("symbol", None)
    else:
        time = ElementTree.Element("time")
        index = next(
            (
                position + 1
                for position, child in enumerate(list(attributes))
                if child.tag in ("divisions", "key")
            ),
            0,
        )
        attributes.insert(index, time)
    ElementTree.SubElement(time, "beats").text = wanted[0]
    ElementTree.SubElement(time, "beat-type").text = wanted[1]
    return 1


def _drop_unprinted_meter(measure: ElementTree.Element) -> int:
    attributes = measure.find("attributes")
    time = attributes.find("time") if attributes is not None else None
    if time is None or time.get("print-object") != "no":
        return 0
    attributes.remove(time)
    if len(attributes) == 0:
        measure.remove(attributes)
    return 1


INJECT_PASSES = [ApplyMarksFacts(), ApplyMetersFacts()]
