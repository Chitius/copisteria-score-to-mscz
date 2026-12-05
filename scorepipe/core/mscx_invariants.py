"""Read-only invariants for the MuseScore display IR."""

from __future__ import annotations

from fractions import Fraction

from .invariants import Violation
from .line_words import has_line_word, is_gradual_word
from .mscx import MsxcDocument, has_text, note_count
from .pass_base import Context
from .tempo_words import canonical_tempo_word, leading_tempo_word


def hidden_non_measure_rests(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        for voice in doc.voices(measure):
            for rest in voice.findall("Rest"):
                if rest.findtext("durationType") == "measure":
                    continue
                if rest.find("pickupPadding") is not None:
                    continue
                if rest.find("padding") is not None:
                    continue
                visible = rest.find("visible")
                if visible is None:
                    continue
                if (visible.text or "").strip().lower() not in ("0", "false"):
                    continue
                out.append(Violation("hidden-rest", index, rest.findtext("durationType") or ""))
    return out


def text_voice_rests(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        voices = doc.voices(measure)
        for voice in voices:
            if voice.findall("Chord") or not has_text(voice):
                continue
            if not any(other.findall("Chord") for other in voices if other is not voice):
                # the text voice is the staff's only content; its rest is the measure itself
                continue
            rests = [
                rest
                for rest in voice.findall("Rest")
                if not (
                    rest.findtext("durationType") == "measure"
                    and (rest.findtext("visible") or "").strip().lower() in ("0", "false")
                )
            ]
            if rests:
                out.append(Violation("text-voice-rest", index, "text voice carries a rest"))
    return out


def padding_voices(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        voices = doc.voices(measure)
        if not any(voice.findall("Chord") for voice in voices):
            continue
        for voice in voices:
            if voice.findall("Chord") or has_text(voice):
                continue
            if not voice.findall("Rest"):
                continue
            if any(
                child.tag not in ("Rest", "location", "Clef", "KeySig", "TimeSig")
                for child in voice
            ):
                continue
            out.append(Violation("padding-voice", index, "rest-only voice next to chords"))
    return out


def voice_order(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        voices = doc.voices(measure)
        chord_voices = [voice for voice in voices if voice.findall("Chord")]
        counts = [note_count(voice) for voice in chord_voices]
        if counts != sorted(counts, reverse=True):
            out.append(Violation("voice-order", index, f"chord voice note counts {counts}"))
        first_chord = next((i for i, voice in enumerate(voices) if voice.findall("Chord")), None)
        if first_chord is not None and any(
            not voice.findall("Chord") for voice in voices[:first_chord]
        ):
            out.append(Violation("voice-order", index, "a text/rest voice precedes a chord voice"))
    return out


def empty_voices(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        for voice in measure.findall("voice"):
            if any(child.tag not in ("BarLine", "location") for child in voice):
                continue
            out.append(Violation("empty-voice", index, "voice slot without notes, rests or spanners"))
    return out


def signature_timeline(doc: MsxcDocument) -> list[tuple[int, Fraction]]:
    """The first staff that declares time signatures, as `(measure_index, metre)` events.

    MuseScore prints the signature on the top staff of a system; the others inherit it.  This is
    the timeline a staff without its own signature has to follow (the *shared* timeline of
    :func:`iter_measures_with_meter`).
    """
    for staff in doc.staves():
        events: list[tuple[int, Fraction]] = []
        for index, measure in enumerate(staff.findall("Measure"), start=1):
            for time in measure.iter("TimeSig"):
                try:
                    events.append(
                        (index, Fraction(int(time.findtext("sigN") or 4), int(time.findtext("sigD") or 4)))
                    )
                except (ValueError, ZeroDivisionError):
                    continue
        if events:
            return events
    return []


def meter_at(events: list[tuple[int, Fraction]], index: int) -> Fraction:
    """The metre in force at `index`; 4/4 before the first declared signature."""
    meter = Fraction(4, 4)
    for at, value in events:
        if at <= index:
            meter = value
        else:
            break
    return meter


def measure_time_signature(measure) -> Fraction | None:
    """The signature ``measure`` writes itself, as a whole-note fraction, or ``None``.

    The first ``<TimeSig>`` wins: that is the one :func:`measure_expected_fraction` reads, so the
    two helpers cannot disagree about a measure that carries more than one signature node.
    """
    node = next(measure.iter("TimeSig"), None)
    if node is None:
        return None
    try:
        return Fraction(int(node.findtext("sigN") or 4), int(node.findtext("sigD") or 4))
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def iter_measures_with_meter(doc: MsxcDocument):
    """Yield ``(staff, index, measure, meter)`` following MuseScore's signature timeline.

    Rule
    ----
    1. A measure that writes its own ``<TimeSig>`` uses that signature, on every staff; it also
       becomes that staff's *own* signature from this measure on.
    2. A staff that never wrote a signature follows the shared timeline
       (:func:`signature_timeline`, the first staff that declares signatures), so a metre change
       printed on the top staff is seen by every staff.
    3. A staff that wrote a signature earlier keeps using it -- **unless the shared timeline
       changed after that signature was written**.  Then the shared value wins and is adopted by
       the staff.  Without that fallback a lower staff that wrote 4/4 in m1 would stay in 4/4 for
       the whole score while the top staff moves to 3/4 in m5.  A staff whose own signature the
       shared timeline never contradicted keeps it, so a genuinely different (local) signature
       survives instead of being overwritten by the top staff's metre.
    """
    shared = signature_timeline(doc)
    own: dict[object, tuple[int, Fraction]] = {}
    for staff, index, measure in doc.iter_measures():
        declared = measure_time_signature(measure)
        if declared is not None:
            meter = declared
            own[staff] = (index, declared)
        else:
            shared_now = meter_at(shared, index)
            remembered = own.get(staff)
            if remembered is None:
                meter = shared_now
            else:
                written_at, value = remembered
                if value == shared_now or shared_now == meter_at(shared, written_at):
                    meter = value
                else:
                    # The staff's own signature is stale: the shared timeline moved on after it
                    # was written and this staff never re-declared the change.
                    meter = shared_now
                    own[staff] = (index, shared_now)
        yield staff, index, measure, meter


def measure_lengths(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    """MuseScore's tick model, not a local beat approximation.

    A secondary voice may end early (MuseScore fills gap rests itself), but an
    overlong voice is always reported.  Overlapping Chord/Rest events - the old
    negative-location bug - are reported even when the final tick happens to
    match.
    """
    from .musescore_ticks import measure_expected_fraction, voice_timeline

    out: list[Violation] = []
    for _staff, index, measure, meter in iter_measures_with_meter(doc):
        expected = measure_expected_fraction(measure, meter)
        if expected > meter:
            # MuseScore writes ``len`` from the imported content, so a ``len`` longer than the
            # metre is the import of an overfull bar, not an independent expectation.  The
            # truncation pass already treats it as stale (mscx_truncate.py); comparing the
            # content against that len made this check circular -- on one scan, m82 shipped a
            # 3.25-beat bar as ``len=13/16`` and the verifier stayed clean.
            expected = meter
        # MuseScore writes ``len`` when it had to make a measure irregular on import.  The
        # value is derived from the imported content, so the message has to say so: otherwise
        # "expected 4.0625 beats" in a plain 4/4 score reads like a verifier bug.
        import_len = measure.get("len")
        len_note = (
            f"; the importer set irregular length len={import_len} "
            f"(metre {float(meter) * 4:g} beats)"
            if import_len
            else ""
        )
        primary = _primary_voice(measure)
        primary_voice = primary[0] if primary else None
        for voice in measure.findall("voice"):
            timeline = voice_timeline(voice, expected)
            actual = timeline.end
            if actual <= 0:
                if voice is primary_voice and expected > 0 and not voice.findall("Chord"):
                    # A measure with no written time at all is an incomplete bar, not a short
                    # secondary voice: MuseScore shows it as 0/1 (one scan, m1 before the fix).
                    out.append(
                        Violation(
                            "mscx-measure-length",
                            index,
                            "measure has no written time "
                            f"(expected {float(expected) * 4:g} beats)",
                        )
                    )
                continue
            if timeline.overlaps:
                out.append(
                    Violation(
                        "mscx-measure-length",
                        index,
                        "overlapping Chord/Rest "
                        f"at {float(timeline.overlaps[0][0]) * 4:g} beats",
                    )
                )
                continue
            if actual == expected:
                continue
            if voice is primary_voice or actual > expected:
                out.append(
                    Violation(
                        "mscx-measure-length",
                        index,
                        f"voice {float(actual) * 4:g} beats "
                        f"({float(actual) * 1920:g} ticks), "
                        f"expected {float(expected) * 4:g} beats "
                        f"({float(expected) * 1920:g} ticks)" + len_note,
                    )
                )
    return out


def tuplet_lengths(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    """Every tuplet must contain exactly ``baseNote * actualNotes`` written."""
    from .musescore_ticks import measure_expected_fraction, voice_timeline

    out: list[Violation] = []
    for _staff, index, measure, meter in iter_measures_with_meter(doc):
        expected = measure_expected_fraction(measure, meter)
        for voice in measure.findall("voice"):
            for span in voice_timeline(voice, expected).invalid_tuplets:
                out.append(
                    Violation(
                        "mscx-tuplet-length",
                        index,
                        f"tuplet at {float(span.start) * 4:g} beats has "
                        f"{float(span.written) * 4:g} written beats, "
                        f"expected {float(span.target_written) * 4:g}",
                    )
                )
    return out


def _primary_voice(measure):
    """The verifier reports a short measure for the first chord voice only.

    MuseScore itself fills gaps in secondary voices; the canonicalizer still
    tries to make every note-bearing voice exact, but a short secondary voice
    is not a measure-length error.
    """
    voices = measure.findall("voice")
    for voice in voices:
        if voice.findall("Chord"):
            return [voice]
    return voices[:1]


def tempo_words_as_staff_text(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    """A tempo word the importer left as StaffText/SystemText is not a tempo in MuseScore.

    The MusicXML-level twin is ``invariants.tempo_words_as_text``; this one sees the element
    MuseScore really built, so it also catches a hand-edited or older mscx.  A ``<Tempo>`` in the
    same measure starting with the same word means the word was upgraded and nothing is reported.
    """
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        tempo_words = {
            word
            for node in measure.iter("Tempo")
            if (word := _plain_text(node)) is not None
        }
        for node in measure.iter():
            if node.tag not in ("StaffText", "SystemText"):
                continue
            word = _plain_text(node)
            if word is None or word in tempo_words:
                continue
            text_element = node.find("text")
            text = "".join(text_element.itertext()).strip() if text_element is not None else ""
            out.append(
                Violation("mscx-tempo-word-as-text", index, f"'{text}' is a {node.tag}, not a Tempo")
            )
    return out


def _plain_text(node) -> str | None:
    """The tempo word a text-bearing node starts with, or ``None``."""
    text_element = node.find("text")
    if text_element is None:
        return None
    return leading_tempo_word("".join(text_element.itertext()))


def line_words_as_staff_text(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    """Advisory: a cresc./dim. or rit./rall. word left as StaffText may have lost its span.

    The MusicXML-level twin is ``invariants.line_words_without_span``.  Here the test is the
    element MuseScore really built: a ``cresc. ----`` must be a ``TextLine`` and a ``rit. ----``
    a ``GradualTempoChange``, each starting on the printed word.  Plain "cresc." text is also a
    legitimate engraving choice, so this never fails a run; it tells the reviewer where to look.
    A hairpin (``HairPin``) in the measure means the word labels it and nothing is reported.
    """
    out: list[Violation] = []
    for _staff, index, measure in doc.iter_measures():
        text_lines = {
            (spanner.findtext("TextLine/beginText") or "").strip()
            for spanner in measure.iter("Spanner")
            if spanner.get("type") == "TextLine"
        }
        gradual_lines = {
            (spanner.findtext("GradualTempoChange/beginText") or "").strip()
            for spanner in measure.iter("Spanner")
            if spanner.get("type") == "GradualTempoChange"
        }
        hairpin = any(node.tag == "HairPin" for node in measure.iter("HairPin"))
        for node in measure.iter("StaffText"):
            text = _text_of(node)
            if not text or text in text_lines or text in gradual_lines:
                continue
            if has_line_word(text):
                if hairpin:
                    continue
                out.append(
                    Violation("mscx-line-word-without-span", index, f"'{text}' has no dashed line")
                )
            elif is_gradual_word(text):
                out.append(
                    Violation(
                        "mscx-gradual-word-as-text",
                        index,
                        f"'{text}' is staff text, not a GradualTempoChange",
                    )
                )
    return out


def gradual_spans_cross_tempo(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    """Advisory: a gradual tempo span that reaches past a ``Tempo`` changes the tempo after it.

    MuseScore ramps a ritardando/accelerando from the tempo in force where the spanner starts to
    the one in force where it ends.  A span that ends *after* a ``Tempo`` therefore leaves the
    following bars at the older tempo: the score plays at the wrong speed for the rest of the
    section, with no wrong note for the verifier to point at.  The ramp belongs on the side of the
    tempo change it slows into, i.e. it should end on the barline the new tempo starts at.

    Positions come from the same tick model the length checks use, so a span written across a
    metre change is still read the way MuseScore reads it.
    """
    out: list[Violation] = []
    for staff in doc.staves():
        measures = staff.findall("Measure")
        if not measures:
            continue
        meters = {
            index: meter
            for current, index, _measure, meter in iter_measures_with_meter(doc)
            if current is staff
        }
        starts: list[tuple[int, Fraction]] = []
        ticks = Fraction(0)
        for index in range(1, len(measures) + 1):
            starts.append((index, ticks))
            ticks += meters.get(index, Fraction(4, 4)) * 4
        tempos = _tempo_positions(doc, measures, starts, meters)
        if not tempos:
            continue
        for measure_index, measure_start in starts:
            measure = measures[measure_index - 1]
            meter = meters.get(measure_index, Fraction(4, 4))
            for voice in doc.voices(measure):
                for spanner in voice.findall("Spanner"):
                    if spanner.get("type") != "GradualTempoChange":
                        continue
                    cursor = _voice_cursor(voice, spanner, meter)
                    if cursor is None:
                        continue
                    start = measure_start + cursor
                    end = _spanner_end(spanner, start, meter)
                    if end is None:
                        continue
                    text = (spanner.findtext("GradualTempoChange/beginText") or "").strip()
                    for tick, tempo_index, label in tempos:
                        if start < tick < end:
                            out.append(
                                Violation(
                                    "mscx-gradual-crosses-tempo",
                                    measure_index,
                                    f"'{text or 'gradual'}' runs past the tempo change at "
                                    f"m{tempo_index}{label}",
                                )
                            )
                            break
    return out


def _tempo_positions(doc, measures, starts, meters) -> list[tuple[Fraction, int, str]]:
    """``(tick, measure, ' (q = N)')`` for every ``Tempo`` on one staff."""
    out: list[tuple[Fraction, int, str]] = []
    for (index, measure_start), measure in zip(starts, measures):
        meter = meters.get(index, Fraction(4, 4))
        for voice in doc.voices(measure):
            for node in voice.findall("Tempo"):
                cursor = _voice_cursor(voice, node, meter)
                if cursor is None:
                    continue
                label = ""
                try:
                    label = f" (q = {round(float(node.findtext('tempo') or 0) * 60)})"
                except (TypeError, ValueError):
                    pass
                out.append((measure_start + cursor, index, label))
    return out


def _voice_cursor(voice, node, meter: Fraction) -> Fraction | None:
    """The quarter-note position of ``node`` inside ``voice``, or ``None`` when it is not there."""
    from .musescore_ticks import element_written

    position = Fraction(0)
    for child in voice:
        if child is node:
            return position
        if child.tag in ("Chord", "Rest"):
            written = element_written(child, meter)
            if written:
                position += written * 4
        elif child.tag == "location":
            position += _fraction_quarters(child.findtext("fractions") or "")
    return None


def _spanner_end(spanner, start: Fraction, meter: Fraction) -> Fraction | None:
    """The tick a spanner ends at, from its ``<next><location>`` (measures + whole-note offset)."""
    location = spanner.find("next/location")
    if location is None:
        return None
    try:
        delta_measures = int(location.findtext("measures") or 0)
    except ValueError:
        delta_measures = 0
    return start + delta_measures * meter * 4 + _fraction_quarters(
        location.findtext("fractions") or ""
    ) * 4


def _fraction_quarters(text: str) -> Fraction:
    """``"3/4"`` (of a whole note) as quarter notes; an unreadable value counts as zero."""
    try:
        return Fraction(text.strip()) * 4
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def _text_of(node) -> str:
    text_element = node.find("text")
    return "".join(text_element.itertext()).strip() if text_element is not None else ""


def _measures_by_number(doc: MsxcDocument) -> dict[int, list]:
    """Every staff's ``Measure`` nodes per 1-based number (a fact may name a system mark)."""
    index: dict[int, list] = {}
    for staff in doc.staves():
        for number, measure in enumerate(staff.findall("Measure"), start=1):
            index.setdefault(number, []).append(measure)
    return index


def _credit_frame_text(doc: MsxcDocument) -> str:
    chunks: list[str] = []
    for vbox in doc.root.iter("VBox"):
        for text in vbox.iter("Text"):
            body = text.find("text")
            if body is not None:
                chunks.append("".join(body.itertext()))
    return " ".join(" ".join(chunks).split())


def _tempo_matches(node, printed, word: str | None) -> bool:
    """True when this ``<Tempo>`` carries the printed number (or the tempo word) of the fact."""
    text_element = node.find("text")
    text = "".join(text_element.itertext()) if text_element is not None else ""
    if printed is not None:
        try:
            beats_per_second = float((node.findtext("tempo") or "").strip())
        except ValueError:
            beats_per_second = None
        if beats_per_second is not None and abs(beats_per_second * 60.0 - float(printed)) <= 0.6:
            return True
    return bool(word) and leading_tempo_word(text) == word


def fact_marks_missing(doc: MsxcDocument, ctx: Context) -> list[Violation]:
    """A fact the display layer failed to land: no Tempo/RehearsalMark/GradualTempoChange/credit.

    The display passes are the last place a fact can silently disappear -- ``upgrade_tempo_texts``
    once deleted the only Tempo of a pure-metronome fact, and the delivered score then played at
    MuseScore's default 120 while every other check stayed green.  A fact is evidence that the
    page prints the mark, so its absence from the built file is a defect, never a style choice.
    """
    facts = ctx.facts or {}
    marks = facts.get("marks") or []
    credits = facts.get("credits") or []
    if not marks and not credits:
        return []
    measures = _measures_by_number(doc)
    out: list[Violation] = []
    for fact in marks:
        number = int(fact.get("measure") or 0)
        if number <= 0:
            continue
        nodes = measures.get(number)
        if not nodes:
            out.append(
                Violation(
                    "mscx-missing-fact-mark",
                    number,
                    "the fact names a measure the delivered score does not have",
                )
            )
            continue
        rehearsal = str(fact.get("rehearsal") or "").strip()
        if rehearsal:
            found = {
                _text_of(node).strip()
                for measure in nodes
                for node in measure.iter("RehearsalMark")
            }
            if rehearsal not in found:
                out.append(
                    Violation(
                        "mscx-missing-rehearsal",
                        number,
                        f"rehearsal box '{rehearsal}' is missing from the delivered score",
                    )
                )
        printed = fact.get("tempo")
        if printed is None:
            printed = fact.get("metronome")
        word = canonical_tempo_word(fact.get("tempo_word") or "")
        if printed is not None or word:
            tempos = [node for measure in nodes for node in measure.iter("Tempo")]
            if not any(_tempo_matches(node, printed, word) for node in tempos):
                label = f"q = {int(float(printed))}" if printed is not None else str(word)
                out.append(
                    Violation(
                        "mscx-missing-tempo",
                        number,
                        f"tempo fact '{label}' produced no Tempo object (playback keeps the previous tempo)",
                    )
                )
        gradual = str(fact.get("gradual") or "").strip()
        if gradual:
            wanted = " ".join(str(fact.get("text") or "").split()) or gradual
            starts = {
                " ".join((spanner.findtext("GradualTempoChange/beginText") or "").split())
                for measure in nodes
                for spanner in measure.iter("Spanner")
                if spanner.get("type") == "GradualTempoChange"
            }
            if not any(start and (start == wanted or wanted in start) for start in starts):
                out.append(
                    Violation(
                        "mscx-missing-gradual",
                        number,
                        f"gradual word '{wanted}' is not a GradualTempoChange",
                    )
                )
    frame = " ".join(_credit_frame_text(doc).split())
    for credit in credits:
        text = " ".join(str(credit.get("text") or "").split())
        if text and text not in frame:
            out.append(
                Violation("mscx-missing-credit", 1, f"credit '{text}' is missing from the title frame")
            )
    return out


MSCX_VERIFIERS = (
    hidden_non_measure_rests,
    text_voice_rests,
    padding_voices,
    voice_order,
    empty_voices,
    measure_lengths,
    tuplet_lengths,
    tempo_words_as_staff_text,
    fact_marks_missing,
)

#: Read-only checks that cannot decide on their own and therefore never fail a run; the exporter
#: writes their findings into the report's ``analysis`` section for the reviewer.
ADVISORY_MSCX_VERIFIERS = (line_words_as_staff_text, gradual_spans_cross_tempo)
