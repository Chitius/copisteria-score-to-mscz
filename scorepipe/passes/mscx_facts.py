"""Display-layer fact injection: make a recognised tempo word a real Tempo object."""

from __future__ import annotations

from fractions import Fraction
from xml.etree import ElementTree

from ..core.fractions import fraction_quarters as _fraction_quarters
from ..core.mscx import MsxcDocument
from ..core.mscx_invariants import iter_measures_with_meter
from ..core.musescore_ticks import measure_expected_fraction
from ..core.note_values import DURATION_TYPE_BEATS, dot_multiplier
from ..core.pass_base import Context, Kind, PassResult, PassSpec, Phase
from .tempo_text import (
    TEMPO_WORDS,
    canonical_tempo_word,
    looks_like_tempo_text,
    normalize_tempo_text,
)

METRONOME_SYMBOLS = {
    "whole": "metNoteWhole",
    "half": "metNoteHalfUp",
    "quarter": "metNoteQuarterUp",
    "eighth": "metNote8thUp",
    "16th": "metNote16thUp",
    "32nd": "metNote32ndUp",
}


class ApplyTextFactsStyle:
    spec = PassSpec(
        name="apply_text_facts_style",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("text-display-style",),
        description="apply facts justification to imported StaffText objects",
        measure="fact text objects without their alignment",
    )

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        facts = (ctx.facts or {}).get("marks") or []
        changed = 0
        staves = doc.staves()
        for fact in facts:
            text = (fact.get("text") or "").strip()
            justify = (fact.get("justify") or "").strip().lower()
            if not text or justify not in ("center", "left", "right"):
                continue
            number = int(fact.get("measure") or 0)
            raw_staff = fact.get("staff")
            if (
                isinstance(raw_staff, int)
                and not isinstance(raw_staff, bool)
                and 1 <= raw_staff <= len(staves)
            ):
                target_staves = [staves[raw_staff - 1]]
            else:
                target_staves = staves
            for staff in target_staves:
                measures = staff.findall("Measure")
                if not 0 < number <= len(measures):
                    continue
                for node in measures[number - 1].iter():
                    if node.tag not in ("StaffText", "SystemText"):
                        continue
                    if _node_text(node).strip() != text:
                        continue
                    align = f"{justify},top"
                    if (node.findtext("align") or "") == align:
                        continue
                    existing = node.find("align")
                    if existing is None:
                        ElementTree.SubElement(node, "align").text = align
                    else:
                        existing.text = align
                    changed += 1
        return PassResult(changed=changed)


def _node_text(node) -> str:
    text = node.find("text")
    if text is None:
        return ""
    return "".join(text.itertext())


class UpgradeTempoTexts:
    spec = PassSpec(
        name="upgrade_tempo_texts",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("tempo-objects",),
        description=(
            "a StaffText matching a tempo fact becomes a <Tempo>; a metronome fact also gets the "
            "metronome glyph, a tempo word is printed as the word alone"
        ),
        measure="tempo words still stored as plain staff text",
    )

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        facts = (ctx.facts or {}).get("marks") or []
        changed = 0
        staves = doc.staves()
        if not staves:
            return PassResult()
        for fact in facts:
            # An explicit tempo or metronome number in the fact is the *printed* number and wins
            # over the palette BPM (`schemas/facts.schema.json`, tempo_word: "An explicit tempo
            # number still wins").  Both keys carry the same value: the inject pass reads
            # `mark["tempo"] or mark["metronome"]` (`passes/xml_facts.py`).
            printed_tempo = fact.get("tempo")
            if printed_tempo is None:
                printed_tempo = fact.get("metronome")
            tempo_word = canonical_tempo_word(fact.get("tempo_word") or "")
            tempo = printed_tempo
            if tempo is None and tempo_word:
                tempo = TEMPO_WORDS[tempo_word]
            raw_text = (fact.get("text") or "").strip() or tempo_word or ""
            text = normalize_tempo_text(raw_text)
            if not tempo or not text:
                continue
            # A tempo word *with no printed metronome mark*: print the word alone.  Appending the
            # palette BPM as a metronome glyph would put a number on the page the source never had
            # (AGENTS.md).  With a printed number the glyph is part of the source, so it is kept.
            word_only = (
                bool(tempo_word) and printed_tempo is None and not looks_like_tempo_text(text)
            )
            # either spelling matches: the shorthand ("q = 72") or the printed glyph ("♩ = 72")
            accepted = {text, raw_text}
            number = int(fact.get("measure") or 0)
            measures = staves[0].findall("Measure")
            if not 0 < number <= len(measures):
                continue
            measure = measures[number - 1]
            if any(
                _tempo_settled(node, accepted, printed_tempo, text) for node in measure.iter("Tempo")
            ):
                continue
            # The importer turns `<sound tempo>` into a Tempo that carries the words but no glyph;
            # when the fact names the *printed* number, that glyph belongs on the page too.
            if _append_printed_metronome(measure, accepted, printed_tempo, text, fact):
                changed += 1
                continue
            # the metronome direction imported from MusicXML becomes its own Tempo with just the
            # glyph and a number; drop it, the real Tempo below carries the words and the glyph.
            # Deleting a node is a change even when no StaffText replacement follows.
            for voice in measure.findall("voice") if not word_only else []:
                for node in list(voice.findall("Tempo")):
                    plain = _plain_text(node).strip()
                    if plain and not any(character.isalpha() for character in plain):
                        voice.remove(node)
                        changed += 1
            for voice in measure.findall("voice"):
                replaced = False
                for node in list(voice):
                    if node.tag != "StaffText":
                        continue
                    # `findtext("text")` returns `Element.text` only, so a formatted `<text>`
                    # (`<text><i>Allegro</i></text>`, `<text><font size="8"/>Allegro</text>`)
                    # reads as an empty string and the fact never matches.  Join the whole element.
                    if _node_text(node).strip() not in accepted:
                        continue
                    element = ElementTree.Element("Tempo")
                    ElementTree.SubElement(element, "tempo").text = (
                        f"{float(tempo) / 60:.6f}".rstrip("0").rstrip(".")
                    )
                    text_element = ElementTree.SubElement(element, "text")
                    if looks_like_tempo_text(text) or word_only:
                        text_element.text = text
                    else:
                        text_element.text = text + " "
                        symbol = ElementTree.SubElement(text_element, "sym")
                        symbol.text = METRONOME_SYMBOLS.get(
                            fact.get("beat_unit") or "quarter", "metNoteQuarterUp"
                        )
                        symbol.tail = f" = {int(float(tempo))}"
                    voice.insert(list(voice).index(node), element)
                    voice.remove(node)
                    replaced = True
                    changed += 1
                    break
                if replaced:
                    break
        return PassResult(changed=changed)


class ApplyCreditsDisplay:
    spec = PassSpec(
        name="apply_credits_display",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("display-credits",),
        description="put title/subtitle/composer facts into the MuseScore title frame",
        measure="credits missing from the mscx title frame",
    )

    STYLES = {
        "title": "title",
        "subtitle": "subtitle",
        "composer": "composer",
        "arranger": "composer",
        "transcriber": "composer",
        "lyricist": "poet",
        "translator": "translator",
        "copyright": "copyright",
    }

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        credits = (ctx.facts or {}).get("credits") or []
        score = doc.root.find("Score")
        if score is None:
            return PassResult()
        added = 0
        target = next((child for child in score if child.tag == "Staff"), score)
        position = 0
        created: set[int] = set()
        credit_texts = {
            line for credit in credits for line in _text_lines(credit.get("text") or "")
        }
        side_lines: dict[str, list[str]] = {}
        for credit in credits:
            text = (credit.get("text") or "").strip()
            if not text:
                continue
            style_name = self._credit_style(credit)
            if style_name in ("composer", "poet"):
                bucket = side_lines.setdefault(style_name, [])
                for line in _text_lines(text):
                    if line not in bucket:
                        bucket.append(line)
        handled_sides: set[str] = set()
        for credit in credits:
            text = (credit.get("text") or "").strip()
            if not text:
                continue
            style_name = self._credit_style(credit)
            if style_name in ("composer", "poet"):
                if style_name in handled_sides:
                    continue
                handled_sides.add(style_name)
                desired_lines = side_lines[style_name]
                desired_set = set(desired_lines)
                # A side slot is one text block, so the block to reconcile is any Text that
                # already carries this style, or one that holds a printed line we asked for
                # (that is what a MusicXML-imported block looks like).  Matching on the whole
                # body instead used to miss a multiline facts text against its own lines, so a
                # credit written as "A\nB" appended its lines again and spawned a second frame
                # on every round -- the display phase then never reached a fixed point.
                matching = [
                    node
                    for node in doc.root.iter("Text")
                    if node.findtext("style") == style_name
                    or desired_set.intersection(_text_lines(_text_content(node)))
                ]
                if matching:
                    primary = next(
                        (node for node in matching if node.findtext("style") == style_name),
                        matching[0],
                    )
                    added += self._ensure_text_style(primary, style_name)
                    extra_lines: list[str] = []
                    for node in matching:
                        for line in _text_lines(_text_content(node)):
                            if line not in desired_set and line not in extra_lines:
                                extra_lines.append(line)
                    final_text = "\n".join(desired_lines + extra_lines)
                    target_text = primary.find("text")
                    if target_text is None:
                        target_text = ElementTree.SubElement(primary, "text")
                    if _text_lines(_text_content(primary)) != _text_lines(final_text):
                        for child in list(target_text):
                            target_text.remove(child)
                        target_text.text = final_text
                        added += 1
                    for node in matching:
                        if node is primary:
                            continue
                        parent = _parent_of(doc.root, node)
                        if parent is not None:
                            parent.remove(node)
                            added += 1
                            if parent.tag == "VBox" and parent.find("Text") is None:
                                grand = _parent_of(doc.root, parent)
                                if grand is not None:
                                    grand.remove(parent)
                    continue
                vbox = ElementTree.Element("VBox")
                ElementTree.SubElement(vbox, "height").text = "10"
                text_element = ElementTree.SubElement(vbox, "Text")
                ElementTree.SubElement(text_element, "style").text = style_name
                ElementTree.SubElement(text_element, "text").text = "\n".join(desired_lines)
                target.insert(position, vbox)
                created.add(id(vbox))
                position += 1
                added += 1
                continue
            existing = [
                node
                for node in doc.root.iter("Text")
                if (node.findtext("text") or "").strip() == text
            ]
            if existing:
                # MuseScore already imported the MusicXML credit as a Text; give it the style
                for node in existing:
                    added += self._ensure_text_style(node, style_name)
                continue
            vbox = ElementTree.Element("VBox")
            ElementTree.SubElement(vbox, "height").text = "10"
            text_element = ElementTree.SubElement(vbox, "Text")
            ElementTree.SubElement(text_element, "style").text = style_name
            ElementTree.SubElement(text_element, "text").text = text
            target.insert(position, vbox)
            created.add(id(vbox))
            position += 1
            added += 1
        # MuseScore imports MusicXML credits as a VBox at the *end* of the first staff; only a
        # frame before the measures is drawn as a title.  The credit order must not decide where
        # the frame goes: a facts file may list the arranger first (convert.py --arranger) or a
        # user facts file may already carry the title, and the old rank lookup then inserted the
        # frame after measure 1.  Every imported credit frame belongs before the first Measure.
        measure_index = next(
            (index for index, child in enumerate(list(target)) if child.tag == "Measure"),
            len(target),
        )
        for vbox in list(doc.root.iter("VBox")):
            if id(vbox) in created:
                continue
            lines = [
                line
                for node in vbox.iter("Text")
                for line in _text_lines(_text_content(node))
            ]
            if not any(line in credit_texts for line in lines):
                continue
            parent = _parent_of(doc.root, vbox)
            if parent is target and list(target).index(vbox) < measure_index:
                continue
            if parent is not None:
                parent.remove(vbox)
            target.insert(measure_index, vbox)
            measure_index += 1
            added += 1
        return PassResult(changed=added)

    @classmethod
    def _credit_style(cls, credit: dict) -> str:
        credit_type = (credit.get("type") or "title").strip()
        justify = (credit.get("justify") or "").strip().lower()
        style_name = cls.STYLES.get(credit_type, "title")
        if justify == "left" and credit_type in ("composer", "arranger", "transcriber", "lyricist"):
            return "poet"
        if justify == "right" and credit_type == "lyricist":
            return "composer"
        return style_name

    @staticmethod
    def _ensure_text_style(node: ElementTree.Element, style_name: str) -> int:
        style = node.find("style")
        if style is None:
            style = ElementTree.Element("style")
            text_element = node.find("text")
            index = list(node).index(text_element) if text_element is not None else 0
            node.insert(index, style)
        if (style.text or "") != style_name:
            style.text = style_name
            return 1
        return 0


def _parent_of(root, target):
    for parent in root.iter():
        if target in list(parent):
            return parent
    return None


def _tempo_text(tempo_element) -> str:
    text = tempo_element.find("text")
    if text is None:
        return ""
    return "".join(text.itertext())


def _text_content(element) -> str:
    """Visible body of a ``<Text>``/``<Tempo>``, keeping child text but dropping ``<sym>`` names.

    MuseScore keeps a multi-line body as one text node with embedded line breaks, so the body is
    not the only thing to look at: a ``<sym>`` child holds a glyph name (the metronome note), not
    a character to compare against.  Callers therefore compare printed lines, never XML shapes.
    """
    text = element.find("text")
    if text is None:
        return ""
    parts = [text.text or ""]
    for child in text:
        if child.tag != "sym":
            parts.append(child.text or "")
        parts.append(child.tail or "")
    return "".join(parts)


def _plain_text(tempo_element) -> str:
    """The words of a Tempo, ignoring <sym> glyph names (which are not visible text)."""
    return _text_content(tempo_element)


def _text_lines(value: str) -> list[str]:
    """Non-empty printed lines of a credit/mark body, in order."""
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


def _tempo_words(tempo_element) -> str:
    """Only the printed *words* of a Tempo: the glyph and its ``= 100`` are cut off."""
    text = tempo_element.find("text")
    if text is None:
        return ""
    parts = [text.text or ""]
    for child in text:
        if child.tag == "sym":
            break  # MuseScore writes the metronome mark last
        parts.append(child.text or "")
        parts.append(child.tail or "")
    return "".join(parts).strip()


def _tempo_settled(tempo_element, accepted: set[str], printed, text: str) -> bool:
    """True when this Tempo already says what the fact says.

    With a printed number the words alone are not enough: the Tempo must carry the glyph *and*
    that number, otherwise a second run would keep appending (or the imported word-only Tempo
    would silently stay word-only, losing the printed ``♩ = 100``).
    """
    if printed is None or looks_like_tempo_text(text):
        if _tempo_text(tempo_element).strip() in accepted:
            return True
        # A fact that prints only the metronome mark ("q = 68") is already satisfied by the Tempo
        # MuseScore imported from that <words> text: the glyph arrives as <sym>noteQuarterUp</sym>
        # plus the printed number and there are no words.  Comparing the raw text cannot match it
        # (itertext yields the symbol *name*), so without this check the pass deletes the only
        # tempo the page has -- a delivered score then plays at MuseScore's default 120.
        if printed is not None and not _tempo_words(tempo_element):
            symbol = tempo_element.find("text/sym")
            return symbol is not None and (symbol.tail or "").strip() == _metronome_tail(printed)
        return False
    if _tempo_words(tempo_element) not in accepted:
        return False
    symbol = tempo_element.find("text/sym")
    return symbol is not None and (symbol.tail or "").strip() == _metronome_tail(printed)


def _metronome_tail(printed) -> str:
    return f"= {int(float(printed))}"


def _append_printed_metronome(
    measure, accepted: set[str], printed, text: str, fact: dict
) -> int:
    """Give a word-only Tempo the printed metronome glyph; ``1`` when the document changed."""
    if printed is None or looks_like_tempo_text(text):
        return 0
    wanted = _metronome_tail(printed)
    for node in measure.iter("Tempo"):
        if _tempo_words(node) not in accepted:
            continue
        text_element = node.find("text")
        if text_element is None:
            continue
        symbol = text_element.find("sym")
        if symbol is None:
            children = list(text_element)
            if children:
                children[-1].tail = (children[-1].tail or "") + " "
            elif text_element.text:
                text_element.text = text_element.text.rstrip() + " "
            symbol = ElementTree.SubElement(text_element, "sym")
            symbol.text = METRONOME_SYMBOLS.get(fact.get("beat_unit") or "quarter", "metNoteQuarterUp")
            symbol.tail = f" {wanted}"
        elif (symbol.tail or "").strip() == wanted:
            continue
        else:
            symbol.tail = f" {wanted}"
        tempo_element = node.find("tempo")
        if tempo_element is not None:
            tempo_element.text = f"{float(printed) / 60:.6f}".rstrip("0").rstrip(".")
        return 1
    return 0


def _measure_lengths(doc: MsxcDocument) -> dict[int, float]:
    """Quarter notes a whole-measure rest spans, per measure: the metre in force, not four beats."""
    return {
        id(measure): float(measure_expected_fraction(measure, meter) * 4)
        for _staff, _index, measure, meter in iter_measures_with_meter(doc)
    }


def _duration_quarters(element, measure_quarters: float = 4.0) -> float:
    """A Chord/Rest length in quarter notes; ``measure_quarters`` is the metre in force.

    ``durationType="measure"`` carries no length of its own -- it is the whole bar, so it has to
    be measured against the metre (3/4 is three quarters, not four).
    """
    kind = element.findtext("durationType") or ""
    if kind == "measure":
        return measure_quarters
    length = DURATION_TYPE_BEATS.get(kind, 0.0)
    dots = element.findtext("dots")
    if dots and dots.isdigit():
        length *= float(dot_multiplier(int(dots)))
    return length


def _insert_point(
    voice, target_quarters: float, measure_quarters: float = 4.0
) -> tuple[int, Fraction]:
    """``(index, cursor)`` for the chord/rest that *starts at or covers* the target beat.

    A voice element is read at the tick the reader has reached, so a spanner inserted **before**
    the chord at the target beat starts there; the old ``index + 1`` ("right after the covering
    chord") put it one chord later, which is not where the printed word sits.  The cursor is the
    sum of the preceding Chord/Rest durations (plus ``<location>`` jumps) in quarter notes, i.e.
    the tick MuseScore will place the spanner at.
    """
    ticks = 0.0
    for index, child in enumerate(voice):
        if child.tag in ("Chord", "Rest"):
            length = _duration_quarters(child, measure_quarters)
            if ticks + length > target_quarters + 1e-6:
                return index, _exact(ticks)
            ticks += length
        elif child.tag == "location":
            ticks += _fraction_quarters(child.findtext("fractions") or "")
    return len(voice), _exact(ticks)


def _exact(quarters: float) -> Fraction:
    """A cursor value as an exact fraction of a quarter note (dyadic durations only)."""
    return Fraction(quarters).limit_denominator(384)


class UpgradeGradualTexts:
    spec = PassSpec(
        name="upgrade_gradual_texts",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("gradual-spanners",),
        description="a recognised rit./rall./accel. word becomes a paired GradualTempoChange spanner",
        measure="gradual tempo words still stored as plain staff text",
    )

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        facts = (ctx.facts or {}).get("marks") or []
        staves = doc.staves()
        if not staves:
            return PassResult()
        changed = 0
        notes: list[str] = []
        measure_quarters = _measure_lengths(doc)
        for fact in facts:
            gradual = fact.get("gradual")
            text = (fact.get("text") or "").strip()
            if not gradual or not text:
                continue
            number = int(fact.get("measure") or 0)
            # The word may be printed on any staff of the part (a ``rit.`` set between the staves
            # of a piano score is staff 2's text).  The MusicXML layer does not inject a second
            # copy when the OMR already wrote the word, so the spanner is built around the staff
            # text wherever it is; looking only at the first staff left such a word as plain text.
            staff_index, staff_text, voice = _find_staff_text(staves, number, text)
            if staff_text is None:
                staff_index = 0
            measures = staves[staff_index].findall("Measure")
            if not 0 < number <= len(measures):
                continue
            measure = measures[number - 1]
            if any(_spanner_text(spanner) == text for spanner in measure.iter("Spanner")):
                continue
            start_voice = _voice_with_time(measure)
            if start_voice is None:
                continue
            if staff_text is None:
                # Nothing was injected for this fact (its words are missing altogether); say so
                # instead of leaving a gradual mark silently unapplied.
                notes.append(f"m{number}: no staff text '{text}' to turn into a gradual tempo change")
                continue
            beat = float(fact.get("beat") or 0)
            span_measures = int(fact.get("length_measures") or 1)
            span_fractions = str(fact.get("length_fractions") or "").strip()
            end_measure_index = number - 1 + span_measures
            clamp_to_last_barline = False
            if end_measure_index >= len(measures):
                # No following bar exists. Clamp to the final barline instead of leaving the
                # printed word as non-functional staff text; MuseScore keeps a spanner whose
                # start/end locations mirror each other, including one that ends in the same bar.
                end_measure_index = len(measures) - 1
                clamp_to_last_barline = True
                notes.append(
                    f"m{number}: gradual span would end past the last measure; "
                    "clamped to the final barline"
                )
            if not 0 <= end_measure_index < len(measures):
                # MuseScore pairs a spanner only with its mirror image; a start with no end is
                # dropped on the next save, so the word stays staff text and the report says so.
                notes.append(
                    f"m{number}: gradual span would end past the last measure "
                    f"(length_measures={span_measures}); left as staff text"
                )
                continue
            end_measure = measures[end_measure_index]
            end_voice = _voice_with_time(end_measure)
            if end_voice is None:
                continue
            if staff_text in list(voice):
                voice.remove(staff_text)
            start_index, start_cursor = _insert_point(
                start_voice, beat, measure_quarters.get(id(measure), 4.0)
            )
            end_quarters = _fraction_quarters(span_fractions)
            if clamp_to_last_barline:
                end_quarters = measure_quarters.get(id(end_measure), 4.0)
            end_index, end_cursor = _insert_point(
                end_voice,
                end_quarters,
                measure_quarters.get(id(end_measure), 4.0),
            )
            # MuseScore stores a spanner end as a *relative* location: ``measures`` is the measure
            # delta and ``fractions`` the accumulated whole-note offset within that measure
            # (measured on 4.6.5: a tie from beat 2 of a bar to the next barline is written as
            # ``<measures>1</measures><fractions>-1/2</fractions>``).  Encoding anything else
            # leaves the two ends unpaired and MuseScore drops the whole spanner on re-save, so the
            # location is derived from where the two spanners really sit in the voice.
            measures_delta = end_measure_index - (number - 1)
            fractions_delta = (end_cursor - start_cursor) / 4
            if end_voice is start_voice and start_index <= end_index:
                end_index += 1
            start_voice.insert(
                start_index, _gradual_start(text, gradual, measures_delta, fractions_delta)
            )
            end_voice.insert(end_index, _gradual_end(measures_delta, fractions_delta))
            changed += 1
        return PassResult(changed=changed, notes=notes)


def _voice_with_time(measure):
    """A voice that can anchor a spanner, including a rest-only voice.

    A tempo change is not tied to a sounding note: in the final bar of a multi-staff score a
    resting staff may hold only a whole rest while another staff carries the notes. Restricting
    the anchor to ``Chord`` left the printed word as plain staff text there.
    """
    return next(
        (
            item
            for item in measure.findall("voice")
            if item.findall("Chord") or item.findall("Rest")
        ),
        None,
    )


def _find_staff_text(staves, number: int, text: str):
    """The staff text ``text`` in measure ``number``: ``(staff index, node, voice)``.

    The first staff that carries the word wins, so a fresh injection (always staff 1 unless the
    fact names a staff) keeps its place and an OMR word on a lower staff is still found.
    """
    for index, staff in enumerate(staves):
        measures = staff.findall("Measure")
        if not 0 < number <= len(measures):
            continue
        for voice in measures[number - 1].findall("voice"):
            for node in voice:
                if node.tag == "StaffText" and _node_text(node).strip() == text:
                    return index, node, voice
    return 0, None, None


def _gradual_start(
    text: str, gradual: str, span_measures: int, span_fractions: Fraction
) -> ElementTree.Element:
    spanner = ElementTree.Element("Spanner", {"type": "GradualTempoChange"})
    change = ElementTree.SubElement(spanner, "GradualTempoChange")
    ElementTree.SubElement(change, "tempoChangeType").text = gradual
    ElementTree.SubElement(change, "beginHookHeight").text = "1.9"
    ElementTree.SubElement(change, "endHookType").text = "0"
    ElementTree.SubElement(change, "endHookHeight").text = "1.9"
    ElementTree.SubElement(change, "beginText").text = text
    ElementTree.SubElement(change, "beginTextOffset", {"x": "0", "y": "0"})
    ElementTree.SubElement(change, "continueText").text = f"({text})"
    next_element = ElementTree.SubElement(spanner, "next")
    _append_location(next_element, span_measures, span_fractions)
    return spanner


def _gradual_end(span_measures: int, span_fractions: Fraction) -> ElementTree.Element:
    spanner = ElementTree.Element("Spanner", {"type": "GradualTempoChange"})
    previous = ElementTree.SubElement(spanner, "prev")
    # The end spanner points back at the start, so *both* fields are the negation of the start's
    # location.  Writing a positive fraction here (the old ``span_fractions.lstrip("-")``) made
    # the two ends resolve to different ticks; MuseScore then left the pair unpaired and dropped
    # the gradual spanner altogether when it re-saved the score (measured on 4.6.5).
    _append_location(previous, -span_measures, -span_fractions)
    return spanner


def _append_location(parent, measures: int, fractions: Fraction) -> None:
    """Write MuseScore's spanner ``<location>`` (``<measures>`` first, then ``<fractions>``)."""
    location = ElementTree.SubElement(parent, "location")
    if measures:
        ElementTree.SubElement(location, "measures").text = str(measures)
    if fractions:
        ElementTree.SubElement(location, "fractions").text = (
            f"{fractions.numerator}/{fractions.denominator}"
        )


def _spanner_text(spanner) -> str:
    return (spanner.findtext("GradualTempoChange/beginText") or "").strip()


class ApplyDashesStyle:
    spec = PassSpec(
        name="apply_dashes_style",
        phase=Phase.DISPLAY,
        kind=Kind.MECHANICAL,
        owns=("text-line-style",),
        description="a dashed-line fact gives its TextLine the dashed line style",
        measure="dashed text lines still stored without a dashed line style",
    )

    def run(self, doc: MsxcDocument, ctx: Context) -> PassResult:
        """MuseScore imports MusicXML ``<dashes>`` as a dashed TextLine but writes the mscx
        without ``<lineStyle>``, so the delivered ``.mscz`` re-opens with a solid line (measured
        on 4.6).  Every TextLine a ``"dashes": true`` fact created gets the style written out."""
        staves = doc.staves()
        if not staves:
            return PassResult()
        changed = 0
        for fact in (ctx.facts or {}).get("marks") or []:
            if not fact.get("dashes"):
                continue
            text = (fact.get("text") or "").strip()
            number = int(fact.get("measure") or 0)
            if not text:
                continue
            # A dashed line above the lower staff of a grand staff is as common as one above the
            # top staff ("Ped." / "cresc." under the left hand), so every staff is scanned: the
            # old ``staves[0]`` scan silently left those lines solid on re-open.
            for staff in staves:
                measures = staff.findall("Measure")
                if not 0 < number <= len(measures):
                    continue
                for spanner in measures[number - 1].iter("Spanner"):
                    if spanner.get("type") != "TextLine":
                        continue
                    line = spanner.find("TextLine")
                    if line is None or (line.findtext("beginText") or "").strip() != text:
                        continue
                    if line.find("lineStyle") is None:
                        style = ElementTree.Element("lineStyle")
                        style.text = "dashed"
                        begin = line.find("beginText")
                        line.insert(list(line).index(begin) + 1 if begin is not None else 0, style)
                        changed += 1
                    break
        return PassResult(changed=changed)


DISPLAY_FACT_PASSES = [
    UpgradeTempoTexts(),
    UpgradeGradualTexts(),
    ApplyDashesStyle(),
    ApplyTextFactsStyle(),
    ApplyCreditsDisplay(),
]
