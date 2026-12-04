"""Turn a vector PDF's text layer into a checklist of printed marks and what the OMR did with each.

Reading a page for rehearsal marks, tempo words, gradual tempo changes, line words and dynamics by
eye is slow and not exhaustive.  A vector export already carries those words as text with exact
positions, so they can be listed instead: each word is classified, placed in the bar it is printed
in (:mod:`scorepipe.page_layout`) and compared with what the OMR wrote in that bar.  Every entry
ends in one of three states --

* ``present``: the score already carries the mark; confirm it visually, add nothing;
* ``present-as-text``: the OMR wrote the words as plain staff text, so a mark that needs a
  spanner or a tempo (``rit.``, a rehearsal letter, a ``cresc.`` line) still needs a fact;
* ``missing``: the print has it and the score does not; propose a fact or a patch.

The output is a *draft*: every suggestion carries ``status: proposed`` and its evidence, and
nothing is injected.  The agent confirms or rejects the entries, which turns "find every mark"
into "check a list".
"""

from __future__ import annotations

import re
from collections import Counter

from .core.line_words import has_line_word
from .core.tempo_words import leading_tempo_word
from .notation_patches.common import _pitch_name
from .page_layout import build_layout, locate
from .vector_spans import page_svg

#: Printed dynamic marks, matched as whole words (lower case: ``F`` is a note name, not ``f``).
_DYNAMIC = re.compile(
    r"^(?:pppp|ppp|pp|p|mp|mf|f|ff|fff|ffff|fp|sf|sfz|sfzp|sffz|sffzp|sfp|rf|rfz|fz)$"
)
_METRONOME = re.compile(r"[\U0001D15D\u2669q]\s*=\s*(\d{2,3})", re.IGNORECASE)
_REHEARSAL = re.compile(r"^(?:[A-Z]|INTRO\.?|CODA\.?)$")
_TEMPO_RESET = re.compile(r"^(?:a tempo|tempo i|tempo primo|in tempo|l'istesso tempo)$", re.IGNORECASE)
#: A gradual word may be qualified ("poco rit.", "molto rall."); the fact keeps the printed text.
_GRADUAL_PREFIX = re.compile(
    r"^(?:(?:poco a poco|poco|molto|più|piu|meno|moltissimo)\s+)?(?P<gradual>rit\.?|ritard\.?|riten\.?|rall\.?|accel\.?|string\.?|allarg\.?|cal\.?|lent\.?|morendo|precip\.?|smorz\.?|sost\.?)(?![A-Za-z])",
    re.IGNORECASE,
)
#: Tokens the music font leaks into the text layer (noteheads, rests, clefs): never part of a word.
#: ``p`` and ``f`` are dynamics, so they are kept; a glyph that lands on a staff is dropped later
#: by position.
_GLYPH_JUNK = re.compile(r"^[^A-Za-z0-9=]+$|^[a-z]$")
_GRADUAL_TYPES = {
    "rit": "ritardando",
    "rall": "rallentando",
    "accel": "accelerando",
    "string": "stringendo",
    "allarg": "allargando",
    "cal": "calando",
    "lent": "lentando",
    "precip": "precipitando",
    "smorz": "smorzando",
    "sost": "sostenuto",
}

#: Kinds whose printed form is a lone word and whose suggestion is therefore a ``marks`` fact.
_TEXT_KINDS = ("rehearsal", "metronome", "tempo-word", "gradual", "line-word", "tempo-reset")

#: Printed credit lines, recognised by the role they name.  The printed wording is kept verbatim;
#: a title block carries no role, so it is never guessed from position or size.
CREDIT_ROLES = (
    (re.compile(r"^(?:composed|music)\s+by\b", re.IGNORECASE), "composer"),
    (re.compile(r"^composer\s*(?::|：)?\s*$", re.IGNORECASE), "composer"),
    (re.compile(r"^composer\s*[:：]", re.IGNORECASE), "composer"),
    (re.compile(r"^(?:arranged|transcribed\s+and\s+arranged)\s+by\b", re.IGNORECASE), "arranger"),
    (re.compile(r"^arranger\s*(?::|：)?\s*$", re.IGNORECASE), "arranger"),
    (re.compile(r"^arranger\s*[:：]", re.IGNORECASE), "arranger"),
    (re.compile(r"^transcribed\s+by\b", re.IGNORECASE), "transcriber"),
    (re.compile(r"^(?:lyrics|words)\s+by\b", re.IGNORECASE), "lyricist"),
    (re.compile(r"^(?:lyricist|lyrics|words)\s*[:：]", re.IGNORECASE), "lyricist"),
    (re.compile(r"^translated\s+by\b", re.IGNORECASE), "translator"),
    (re.compile(r"^(?:copyright|©|\(c\))", re.IGNORECASE), "copyright"),
    (re.compile(r"^作\s*曲\b|^作曲者\s*[:：]"), "composer"),
    (re.compile(r"^作\s*詞\b|^作詞者\s*[:：]"), "lyricist"),
    (re.compile(r"^編\s*曲\b|^编\s*曲\b|^編曲者\s*[:：]"), "arranger"),
)

#: The ``type`` of a credit line that names no role: reported so the reviewer can type it.
UNASSIGNED_CREDIT = "unassigned"


def credit_type(text: str) -> str | None:
    """The credit role a printed line names (``"Composed by X"`` -> ``composer``), else ``None``."""
    stripped = (text or "").strip()
    for pattern, kind in CREDIT_ROLES:
        if pattern.match(stripped):
            return kind
    return None


def draft_credits(
    phrases: list[dict], layout: dict, *, page: int, mark_texts: set[str] | None = None
) -> list[dict]:
    """Credit lines printed above the page's first system, as proposed ``credits`` facts.

    A line whose own wording names a role is proposed with that role.  A line that names none
    (a title, a subtitle) is listed too, with :data:`UNASSIGNED_CREDIT` as its type and low
    confidence: the reviewer sees the line and its box and types it, since guessing a slot from
    height or alignment is how the wrong credit ends up in a delivery.  Only the first system's
    own page is considered, so a line is never proposed twice.
    """
    systems = layout.get("systems") or []
    if not systems or page != 1:
        return []
    top = min(system["bbox_pt"][1] for system in systems)
    credits: list[dict] = []
    for phrase in phrases:
        text = (phrase.get("text") or "").strip()
        if not text or _is_glyph(text):
            continue
        kind = credit_type(text)
        if (float(phrase["y0"]) + float(phrase["y1"])) / 2 >= top:
            continue
        if kind is None and any(0xE000 <= ord(ch) <= 0xF8FF for ch in text):
            continue
        if kind is None and (text in (mark_texts or set()) or text.startswith("=")):
            continue  # a mark printed above the first system (a tempo, a rehearsal letter)
        credits.append(
            {
                "type": kind or UNASSIGNED_CREDIT,
                "text": text,
                "page": page,
                "bbox": [
                    round(float(phrase["x0"]), 1),
                    round(float(phrase["y0"]), 1),
                    round(float(phrase["x1"]), 1),
                    round(float(phrase["y1"]), 1),
                ],
                "justify": _alignment(phrase, layout),
                "evidence": (
                    f"text-layer line '{text}' printed above the first system"
                    if kind
                    else f"text-layer line '{text}' printed above the first system names no role; "
                    "set its credit type yourself (title, subtitle, composer, ...)"
                ),
                "confidence": "high" if kind else "low",
                "status": "proposed",
            }
        )
    return credits


def _alignment(phrase: dict, layout: dict) -> str:
    """``left`` / ``center`` / ``right`` from where a line sits across the page's music width."""
    systems = layout.get("systems") or []
    if not systems:
        return "left"
    left = min(system["bbox_pt"][0] for system in systems)
    right = max(system["bbox_pt"][2] for system in systems)
    width = right - left or 1.0
    start = (float(phrase["x0"]) - left) / width
    end = (float(phrase["x1"]) - left) / width
    if abs((start + end) / 2 - 0.5) <= 0.12:
        return "center"
    return "right" if end > 0.9 and start > 0.4 else "left"


#: Scripts the music font never maps its glyphs onto; a token written in one of them is a word
#: (a Japanese title, a Cyrillic composer).  Latin-1 letters such as ``œ`` are not: the music
#: font leaks glyphs under those.
_WORD_SCRIPTS = (
    (0x0370, 0x04FF),  # Greek, Cyrillic
    (0x0590, 0x08FF),  # Hebrew, Arabic
    (0x3000, 0x9FFF),  # CJK, kana
    (0xAC00, 0xD7AF),  # Hangul
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
    (0xFF00, 0xFFEF),  # fullwidth forms
)


def _in_word_script(token: str) -> bool:
    return any(low <= ord(ch) <= high for ch in token for low, high in _WORD_SCRIPTS)


def _is_glyph(token: str) -> bool:
    """Whether a token is a music glyph the font mapped onto a letter (a notehead, a rest).

    A word written in another script (a Japanese title, a Cyrillic composer) has no ASCII letter
    either; it is a word, and is kept.
    """
    if _in_word_script(token):
        return False
    return bool(_GLYPH_JUNK.match(token)) and token not in ("p", "f")


def _keeps_phrase(token: str, tokens: list[str], position: int) -> bool:
    """Whether a one-letter token starts ``q = 120`` or ``a tempo`` and must survive the junk filter.

    The look-ahead skips glyph tokens instead of naming the next two: a Sibelius export puts the
    time-modification ``˙˙`` between ``=`` and ``120``, and requiring ``tokens[i+1:i+3]`` to be
    ``=`` plus a number then dropped the whole metronome mark (only the bare ``Moderato``
    remained, which reads as a tempo word with the wrong BPM).

    Only a beat-unit letter immediately followed by ``=`` (after skipping glyphs) counts: a
    notehead glyph read as ``w`` can otherwise sit a few tokens before an unrelated ``q = 120``
    on the same line and claim it.
    """
    if token == "a":
        following = next((item for item in tokens[position + 1 : position + 4] if not _is_glyph(item)), None)
        return following == "tempo"
    if token not in ("q", "e", "h", "w"):
        return False
    window = [item for item in tokens[position + 1 : position + 6] if not _is_glyph(item)]
    return window[:1] == ["="] and any(item.isdigit() for item in window)


def _reading_order(tokens: list[dict]) -> list[dict]:
    """Sort kept tokens line by line, then left to right inside each line.

    Sorting by (baseline, x) alone reorders a line whose words sit a point apart vertically -- the
    ``q`` of ``Moderato q = 120`` is 0.8 pt lower than ``Moderato``, so a plain sort put ``=`` and
    ``120`` (which share a baseline with each other) before the letter and no phrase could form.
    Grouping the tokens into lines first keeps the horizontal order the page prints.
    """
    ordered = sorted(tokens, key=lambda word: ((float(word["y0"]) + float(word["y1"])) / 2, float(word["x0"])))
    lines: list[list[dict]] = []
    for word in ordered:
        centre = (float(word["y0"]) + float(word["y1"])) / 2
        height = float(word["y1"]) - float(word["y0"])
        if lines:
            line = lines[-1]
            line_centre = sum((float(item["y0"]) + float(item["y1"])) / 2 for item in line) / len(line)
            line_height = float(line[-1]["y1"]) - float(line[-1]["y0"])
            if abs(centre - line_centre) <= max(2.0, 0.5 * min(height, line_height)):
                line.append(word)
                continue
        lines.append([word])
    ordered_tokens: list[dict] = []
    for line in lines:
        ordered_tokens.extend(sorted(line, key=lambda word: float(word["x0"])))
    return ordered_tokens


def join_phrases(words, *, gap_pt: float = 4.0) -> list[dict]:
    """Join the text-layer tokens of one line into phrases.

    ``pdftotext`` splits on spaces, so ``poco rit.`` arrives as two words.  Tokens that share a
    baseline and are separated by no more than a space are joined; a music glyph (a notehead or
    rest that the font maps onto a letter) is dropped and never joins anything.
    """
    tokens = [str(word.get("text", "")).strip() for word in words]
    kept = []
    for position, word in enumerate(words):
        token = tokens[position]
        if not token:
            continue
        if _is_glyph(token) and not _keeps_phrase(token, tokens, position):
            continue
        kept.append(word)
    kept = _reading_order(kept)
    phrases: list[dict] = []
    for word in kept:
        height = float(word["y1"]) - float(word["y0"])
        centre = (float(word["y0"]) + float(word["y1"])) / 2
        previous = phrases[-1] if phrases else None
        if previous is not None:
            previous_height = previous["y1"] - previous["y0"]
            previous_centre = (previous["y0"] + previous["y1"]) / 2
            same_line = abs(centre - previous_centre) <= max(2.0, 0.4 * min(height, previous_height))
            close = 0 <= float(word["x0"]) - previous["x1"] <= gap_pt
            if same_line and close:
                previous["text"] += " " + str(word["text"]).strip()
                previous["x1"] = float(word["x1"])
                previous["y0"] = min(previous["y0"], float(word["y0"]))
                previous["y1"] = max(previous["y1"], float(word["y1"]))
                continue
        phrases.append(
            {
                "text": str(word["text"]).strip(),
                "x0": float(word["x0"]),
                "y0": float(word["y0"]),
                "x1": float(word["x1"]),
                "y1": float(word["y1"]),
            }
        )
    return phrases


def classify(text: str) -> dict | None:
    """The kind of printed mark a phrase is, with the fact fields that express it.

    ``None`` for text that is not a mark (titles, lyrics, fingering, instrument names).
    """
    stripped = (text or "").strip()
    if not stripped:
        return None
    if _DYNAMIC.match(stripped):
        return {"kind": "dynamic", "patch": "dynamic"}
    metronome = _METRONOME.search(stripped)
    tempo_word = leading_tempo_word(stripped)
    if metronome:
        fact = {"text": stripped, "tempo": int(metronome.group(1))}
        if tempo_word:
            fact["tempo_word"] = tempo_word
        return {"kind": "metronome", "fact": fact}
    if tempo_word:
        return {"kind": "tempo-word", "fact": {"text": stripped, "tempo_word": tempo_word}}
    gradual = _GRADUAL_PREFIX.match(stripped)
    if gradual:
        head = re.split(r"[.\s]", gradual.group("gradual"), maxsplit=1)[0].lower()
        return {
            "kind": "gradual",
            "fact": {"text": stripped, "gradual": _GRADUAL_TYPES.get(head, "ritardando")},
        }
    if _REHEARSAL.match(stripped):
        return {"kind": "rehearsal", "fact": {"rehearsal": stripped.rstrip(".").upper()}}
    if has_line_word(stripped):
        return {"kind": "line-word", "fact": {"text": stripped, "dashes": True}}
    if _TEMPO_RESET.match(stripped):
        return {"kind": "tempo-reset", "fact": {"text": stripped}}
    return None


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def omr_index(doc) -> dict[int, list[dict]]:
    """The score's directions grouped by measure number.

    Read from the XML directly rather than through the ``directions`` listing: a dynamic is an
    empty element named after the mark (``<dynamics><ff/></dynamics>``), a rehearsal mark and a
    word are text, and a direction can carry several direction-types at once.
    """
    from .core.directions import direction_onsets

    index: dict[int, list[dict]] = {}
    for _part_id, _part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, _part) or 1
        onsets = direction_onsets(measure)
        for direction in measure.findall("direction"):
            staff = direction.findtext("staff") or "1"
            onset = onsets.get(id(direction), 0) / divisions
            for holder in direction.findall("direction-type"):
                for element in holder:
                    text = (element.text or "").strip()
                    if element.tag == "dynamics" and not text:
                        text = next((child.tag for child in element), "")
                    index.setdefault(int(number), []).append(
                        {
                            "kind": element.tag,
                            "text": text or None,
                            "staff": staff,
                            "placement": direction.get("placement"),
                            "onset": onset,
                        }
                    )
    return index


def _omr_match(kind: str, text: str, rows: list[dict]) -> dict:
    """What the OMR wrote for one printed mark in one bar."""
    wanted = _norm(text)
    for row in rows:
        row_text = _norm(row.get("text"))
        if not row_text:
            continue
        if kind == "dynamic" and row["kind"] == "dynamics" and row_text == wanted:
            return {"present": True, "form": "dynamics", "staff": row["staff"], "onset": row["onset"]}
        if kind == "rehearsal" and row["kind"] == "rehearsal" and row_text == wanted.rstrip("."):
            return {"present": True, "form": "rehearsal", "staff": row["staff"], "onset": row["onset"]}
        if kind == "metronome" and row["kind"] == "words" and _norm(text) in row_text:
            return {"present": True, "form": "words", "staff": row["staff"], "onset": row["onset"]}
        if kind in ("words", "metronome") and row["kind"] == "metronome":
            return {"present": True, "form": "metronome", "staff": row["staff"], "onset": row["onset"]}
        if row["kind"] == "words" and row_text and (
            row_text == wanted or wanted.startswith(row_text) or row_text.startswith(wanted)
        ):
            return {"present": True, "form": "words", "staff": row["staff"], "onset": row["onset"]}
    return {"present": False, "form": None, "staff": None, "onset": None}


def _anchor(position: str, staff) -> tuple[int, str] | None:
    """The ``(staff, placement)`` a mark printed at ``position`` belongs to.

    ``None`` for a mark that sits *on* a staff: no printed mark does, so that position is a music
    glyph the font mapped onto a letter (a notehead read as ``J`` or ``U``), not a word.
    """
    if position.startswith("above"):
        return 1, "above"
    if position.startswith("between staff"):
        return int(staff or 1) + 1, "above"
    if position.startswith("below"):
        return int(staff or 1), "below"
    return None


#: Kinds for which plain ``<words>`` is not enough and a fact is still needed.
_NEEDS_SPANNER = {"gradual", "line-word", "rehearsal"}

#: ``F a tempo``: a boxed letter printed a few points before the words of the same bar.
_LETTER_THEN_WORDS = re.compile(r"^([A-Z])\s+(\S.*)$")


def _split_letter_prefix(phrase: dict) -> list[dict]:
    """Split ``F a tempo`` into the boxed letter and the words that follow it.

    Sibelius sets the rehearsal letter a few points before the bar's tempo text, so the two arrive
    as one phrase; the combined text classifies as nothing and the letter was lost.  The split
    only happens when the phrase as a whole is not a mark and the remainder is one, so a genuine
    capital ``A tempo`` stays a single tempo reset.
    """
    text = phrase["text"]
    match = _LETTER_THEN_WORDS.match(text)
    if not match or classify(text) is not None:
        return [phrase]
    tail = match.group(2)
    if classify(tail) is None:
        return [phrase]
    return [{**phrase, "text": match.group(1)}, {**phrase, "text": tail}]


#: A rehearsal letter is set in a box roughly one and a half staff spaces tall; a clef, fermata or
#: other music glyph the font maps onto a capital letter is 30-40 pt tall at this size.
_REHEARSAL_MAX_HEIGHT_PT = 24.0
#: How far above a system's music a boxed letter may sit before it is something else (a page
#: number, a title line) rather than a rehearsal mark.
_REHEARSAL_MAX_GAP_PT = 45.0
#: A boxed letter is set near its bar's start, but the bar may begin with a wide key/time block
#: (Sibelius reserves that space), so a letter can sit a third of the way in.  A letter in the
#: middle or at the end of a bar is a glyph.
_REHEARSAL_MAX_X_FRACTION = 0.45


def _looks_like_boxed_letter(phrase: dict, place: dict, layout: dict, staff, placement: str) -> bool:
    """Whether a lone capital letter is a boxed rehearsal mark rather than a misread glyph.

    Position alone is not enough: on a page whose first bar is wide, a real ``B`` sits a fifth of
    the way into its bar, while a clef glyph read as ``U`` sits exactly at the bar line.  The
    glyphs that leak into the text layer as capital letters are all 30-40 pt tall (a clef, a
    fermata) against 10-16 pt for a boxed letter, so the box height separates them, and the second
    test refuses anything far above the staff (a page number, a header).
    """
    if staff != 1 or placement != "above":
        return False
    if phrase["y1"] - phrase["y0"] > _REHEARSAL_MAX_HEIGHT_PT:
        return False
    system = next(
        (item for item in layout.get("systems") or [] if item.get("system") == place.get("system")), None
    )
    if system is not None and system["bbox_pt"][1] - phrase["y1"] > _REHEARSAL_MAX_GAP_PT:
        return False
    if place.get("anchor"):
        return True
    return (place.get("x_fraction") or 0.0) < _REHEARSAL_MAX_X_FRACTION


def draft_page(
    words: list[dict],
    layout: dict,
    index: dict[int, list[dict]],
    *,
    page: int,
    printed_offset: int = 0,
) -> list[dict]:
    """One draft entry per printed mark on a page, each reconciled with the OMR's directions."""
    entries: list[dict] = []
    phrases = [split for phrase in join_phrases(words) for split in _split_letter_prefix(phrase)]
    for phrase in phrases:
        kind = classify(phrase["text"])
        if kind is None:
            continue
        x = (phrase["x0"] + phrase["x1"]) / 2
        y = (phrase["y0"] + phrase["y1"]) / 2
        # Above the first system there is no lower neighbour to confuse the mark with.
        placement = "above" if y < layout["systems"][0]["bbox_pt"][1] else None
        place = locate(x, y, layout, placement=placement, box_right=phrase["x1"])
        measure = place.get("measure")
        position = place.get("staff_position") or ""
        anchor = _anchor(position, place.get("staff"))
        if anchor is None:
            continue
        staff, placement_hint = anchor
        if kind["kind"] == "rehearsal" and len(phrase["text"]) == 1:
            if not _looks_like_boxed_letter(phrase, place, layout, staff, placement_hint):
                continue
        printed = measure - printed_offset if measure is not None and printed_offset else measure
        entry = {
            "kind": kind["kind"],
            "text": phrase["text"],
            "page": page,
            "bbox": [round(phrase[key], 2) for key in ("x0", "y0", "x1", "y1")],
            "bbox_space": "pdf-points",
            "source": "text-layer",
            "status": "proposed",
            "measure": measure,
            "printed_measure": printed if printed is None or printed >= 1 else None,
            "beat_hint": 0.0 if place.get("anchor") else place.get("beat_estimate"),
            "system": place.get("system"),
            "staff": staff,
            "staff_position": position,
            "placement": placement_hint,
        }
        uncertain = bool(place.get("between_systems") or place.get("cell_inferred") or measure is None)
        # A boxed letter is one character of evidence: it always asks for a crop before it is
        # written into a facts file, so a letter that turns out to be a misread glyph costs a look
        # instead of a wrong rehearsal mark in the delivery.
        if kind["kind"] == "rehearsal":
            uncertain = True
        rows = index.get(int(measure), []) if measure is not None else []
        omr = _omr_match(kind["kind"], phrase["text"], rows)
        if not omr["present"] and measure is not None:
            # A word printed at a system's left edge is sometimes read into the bar before it.
            for neighbour in (measure - 1, measure + 1):
                nearby = _omr_match(kind["kind"], phrase["text"], index.get(neighbour, []))
                if nearby["present"]:
                    omr = {**nearby, "present": False, "form": "nearby", "measure": neighbour}
                    break
        entry["omr"] = omr
        if not omr["present"]:
            state = "nearby" if omr["form"] == "nearby" else "missing"
        elif kind["kind"] in _NEEDS_SPANNER and omr["form"] == "words":
            state = "present-as-text"
        else:
            state = "present"
        entry["state"] = state
        # A mark the score has only in a neighbouring bar may be that mark read one bar off, or a
        # different one: it always asks for a look before anything is added.
        uncertain = uncertain or state == "nearby"
        entry["confidence"] = "low" if uncertain else "high" if state == "present" else "medium"
        entry["action"] = _action(state, kind["kind"], uncertain)
        if entry["action"] != "verify":
            entry["suggested"] = _suggestion(kind, entry)
        entries.append(entry)
    entries.sort(key=lambda entry: (entry["page"], entry["measure"] or 0, entry["bbox"][1]))
    return entries


def _action(state: str, kind: str, uncertain: bool) -> str:
    if state == "present":
        return "verify"
    # A dynamic, an octave line or a hairpin is notation, never a word: whatever its state, the
    # suggestion is a patch.  Only a mark whose printed form is text (tempo words, rehearsal
    # letters, ``rit.``, ``cresc.`` lines) becomes a ``marks`` fact.
    verb = "add-patch" if kind == "dynamic" else "add-fact"
    return f"confirm-then-{verb}" if uncertain else verb


def _suggestion(kind: dict, entry: dict) -> dict:
    if kind["kind"] == "dynamic":
        # The ``dynamic`` patch reads ``mark`` (not ``text``) and needs an explicit mode.
        return {
            "op": "dynamic",
            "mode": "add",
            "mark": entry["text"],
            "measure": entry["measure"],
            "beat": entry["beat_hint"],
            "staff": entry["staff"] or 1,
            "placement": entry["placement"],
            "page": entry["page"],
            "bbox": entry["bbox"],
            "evidence": f"text-layer word '{entry['text']}' printed {entry['staff_position']}",
            "status": "proposed",
        }
    fact = {
        "measure": entry["measure"],
        "beat": entry["beat_hint"],
        "placement": entry["placement"],
        "page": entry["page"],
        "bbox": entry["bbox"],
        "evidence": (
            f"text-layer word '{entry['text']}' printed {entry['staff_position']} "
            f"(system {entry['system']})"
        ),
        "status": "proposed",
        **(kind.get("fact") or {}),
    }
    if entry["staff"] > 1:
        fact["staff"] = entry["staff"]
    return fact


def draft_parentheses(
    words: list[dict],
    layout: dict,
    doc,
    *,
    page: int,
    svg: str,
    printed_offset: int = 0,
) -> list[dict]:
    """Parenthesised noteheads the page prints, as proposed ``parentheses`` patches.

    The OMR does not write notehead parentheses, so every pair printed on the page is a
    candidate.  A left parenthesis glyph (``U+E0F5``) pairs with the next right one
    (``U+E0F6``) on its text row; the notehead between them is read from the SVG: its baseline
    against the staff lines gives the pitch, and the page layout gives the measure and staff.
    The beat then comes from the score itself -- the one note of that pitch in that bar and
    staff -- and only an unambiguous match is proposed with medium confidence; everything else
    stays low and asks for a crop.
    """
    from .bbox_probe import px_per_pt
    from .glyph_inventory import attach_baselines, pitch_on_staff
    from .notation_patches.common import _pitch_name
    from .page_layout import locate
    from .vector_spans import parse_geometry

    geometry = parse_geometry(svg)
    if not geometry.staves:
        return []
    points = px_per_pt(layout.get("dpi") or 150.0)
    lefts = [word for word in words if "\ue0f5" in word.get("text", "")]
    heads = [
        {**word, "codepoints": [ch for ch in word["text"] if ch in "\ue0a2\ue0a3\ue0a4\ue0a9\ue0aa\ue0ab"]}
        for word in words
    ]
    heads = attach_baselines([word for word in heads if word["codepoints"]], svg)
    clefs, keys = _clefs_and_keys(doc)
    entries: list[dict] = []
    for left in sorted(lefts, key=lambda word: (word["y0"], word["x0"])):
        row = (float(left["y0"]) + float(left["y1"])) / 2
        right = next(
            (
                word
                for word in words
                if "\ue0f6" in word.get("text", "")
                and float(word["x0"]) > float(left["x1"])
                and abs((float(word["y0"]) + float(word["y1"])) / 2 - row) <= 3.0
            ),
            None,
        )
        if right is None:
            continue
        between = [
            word
            for word in heads
            if float(left["x0"]) - 1.0 <= float(word["x0"]) <= float(right["x1"]) + 1.0
            and abs((float(word["y0"]) + float(word["y1"])) / 2 - row) <= 6.0
            and word["baselines"]
        ]
        # The parenthesis glyph's own baseline is the centre of the notehead it wraps; the
        # text-layer box around it is the 81.7 pt font box and says nothing about the height.
        (paren,) = attach_baselines([dict(left)], svg)
        heights = sorted(
            {round(value, 2) for value in paren["baselines"]}
            | {value for word in between for value in word["baselines"]}
        ) or [row]
        x = (float(left["x1"]) + float(right["x0"])) / 2
        best = None
        for y in heights:
            placed = locate(x, y, layout)
            measure = placed.get("measure")
            staff_index, staff_lines = _nearest_svg_staff(y, placed, layout, geometry)
            pitch = None
            if staff_lines is not None and measure is not None:
                signs = clefs.get(measure) or {}
                pitch = pitch_on_staff(
                    y, staff_lines, signs.get(str(staff_index), signs.get("1", "G")), keys.get(measure, 0)
                )
            matches = _notes_of_pitch(doc, measure, staff_index, pitch) if measure and pitch else []
            option = (placed, staff_index, pitch, matches)
            if len(matches) == 1:
                best = option
                break
            if best is None:
                best = option
        if best is None:
            continue
        placed, staff_index, pitch, matches = best
        measure = placed.get("measure")
        certain = len(matches) == 1
        printed = measure - printed_offset if measure is not None and printed_offset else measure
        entry = {
            "kind": "parentheses",
            "text": "( )",
            "page": page,
            "bbox": [
                round(float(left["x0"]), 1), round(float(left["y0"]), 1),
                round(float(right["x1"]), 1), round(float(right["y1"]), 1),
            ],
            "bbox_space": "pdf-points",
            "source": "text-layer",
            "status": "proposed",
            "measure": measure,
            "printed_measure": printed if printed is None or printed >= 1 else None,
            "pitch": pitch,
            "beat_hint": matches[0] if certain else placed.get("beat_estimate"),
            "system": placed.get("system"),
            "staff": staff_index,
            "state": "missing",
            "confidence": "medium" if certain else "low",
            "action": "add-patch" if certain else "confirm-then-add-patch",
        }
        if measure is not None and pitch is not None and certain:
            entry["suggested"] = {
                "op": "parentheses",
                "mode": "add",
                "target": "notehead",
                "measure": measure,
                "beat": matches[0],
                "staff": staff_index or 1,
                "pitch": pitch,
                "page": page,
                "bbox": entry["bbox"],
                "evidence": (
                    f"notehead parentheses printed around {pitch} on staff {staff_index} "
                    f"(system {placed.get('system')})"
                ),
                "status": "proposed",
            }
        entries.append(entry)
    entries.sort(key=lambda entry: (entry["measure"] or 0, entry["bbox"][1]))
    return entries


def _nearest_svg_staff(
    y: float, placed: dict, layout: dict, geometry
) -> tuple[int | None, tuple[float, float] | None]:
    """The staff of the system a glyph at ``y`` belongs to, with its SVG line positions.

    A ledger note above the bass staff is closer to that staff than to the treble staff above
    it, although the page layout files the gap between two staves under the upper one; and the
    SVG staff lines are exact, where the ink bands are a point off.  The staff's index counts
    the SVG staves inside the system from the top.
    """
    system = (
        next((item for item in layout["systems"] if item["system"] == placed.get("system")), None)
        if placed.get("system") is not None
        else None
    )
    if system is None or not geometry.staves:
        return None, None
    top, bottom = system["bbox_pt"][1] - 4.0, system["bbox_pt"][3] + 4.0
    inside = [staff for staff in geometry.staves if top <= staff[0] and staff[1] <= bottom]
    if not inside:
        return None, None
    nearest = min(
        inside,
        key=lambda staff: 0.0 if staff[0] <= y <= staff[1] else min(abs(y - staff[0]), abs(y - staff[1])),
    )
    return inside.index(nearest) + 1, nearest


def _clefs_and_keys(doc) -> tuple[dict[int, dict[str, str]], dict[int, int]]:
    """The clef signs (per staff number) and key signature in force at each measure (first part)."""
    clefs: dict[int, dict[str, str]] = {}
    keys: dict[int, int] = {}
    signs: dict[str, str] = {"1": "G"}
    fifths = 0
    for _part_id, part, number, measure in doc.iter_part_measures():
        for clef in measure.findall("attributes/clef"):
            if clef.findtext("sign"):
                signs[clef.get("number") or "1"] = clef.findtext("sign")
        key = measure.find("attributes/key")
        if key is not None and key.findtext("fifths") is not None:
            try:
                fifths = int(key.findtext("fifths"))
            except ValueError:
                pass
        clefs[int(number)] = dict(signs)
        keys[int(number)] = fifths
    return clefs, keys


def _notes_of_pitch(doc, measure, staff, pitch) -> list[float]:
    """The onsets (in beats) of the notes of ``pitch`` in one measure and staff."""
    if not (isinstance(measure, int) and pitch):
        return []
    for _part_id, part, number, element in doc.iter_part_measures():
        if int(number) != measure:
            continue
        divisions = doc.effective_divisions(element, part) or 1
        onsets = []
        for event in doc.events(element, divisions):
            if event.rest or str(event.staff) != str(staff):
                continue
            note = event.element
            if _pitch_name(note) == pitch:
                onsets.append(float(event.onset))
        return sorted(set(onsets))
    return []


def summarize(entries: list[dict]) -> dict:
    """Counts by state and kind, and the measures that need work."""
    states = Counter(entry["state"] for entry in entries)
    kinds = Counter(entry["kind"] for entry in entries)
    todo = [
        {
            "kind": entry["kind"],
            "text": entry["text"],
            "page": entry["page"],
            "measure": entry["measure"],
            "printed_measure": entry["printed_measure"],
            "state": entry["state"],
            "action": entry["action"],
        }
        for entry in entries
        if entry["action"] != "verify"
    ]
    return {
        "total": len(entries),
        "by_state": dict(sorted(states.items())),
        "by_kind": dict(sorted(kinds.items())),
        "todo": todo,
    }


def draft_pages(
    *,
    pdf,
    pages_dir,
    dets_dir,
    musicxml_dir,
    musicxml,
    printed_offset: int = 0,
    pages=None,
    pdftotext=None,
    pdftocairo=None,
) -> dict:
    """Draft the marks of every requested page of a vector PDF against one merged score."""
    from .bbox_probe import discover_page_images
    from .core.document import Document
    from .producers.pdf import extract_words

    images = discover_page_images(pages_dir)
    doc = Document.load(musicxml)
    index = omr_index(doc)
    entries: list[dict] = []
    credits: list[dict] = []
    warnings: list[str] = []
    covered: list[int] = []
    for page_number in sorted(images):
        if pages and page_number not in pages:
            continue
        covered.append(page_number)
        words = extract_words(pdf, pdftotext=pdftotext, page=page_number)
        layout = build_layout(
            images[page_number],
            page=page_number,
            dets_dir=dets_dir,
            musicxml_dir=musicxml_dir,
            printed_offset=printed_offset,
            words=words,
        )
        warnings.extend(f"page {page_number}: {warning}" for warning in layout["warnings"])
        phrases = join_phrases(words)
        entries.extend(
            draft_page(words, layout, index, page=page_number, printed_offset=printed_offset)
        )
        credits.extend(
            draft_credits(
                phrases, layout, page=page_number,
                mark_texts={entry["text"] for entry in entries if entry["page"] == page_number},
            )
        )
        try:
            entries.extend(
                draft_parentheses(
                    words, layout, doc, page=page_number, svg=page_svg(pdf, page_number, pdftocairo),
                    printed_offset=printed_offset,
                )
            )
        except RuntimeError as error:
            warnings.append(f"page {page_number}: notehead parentheses not drafted ({error})")
    return {
        "entries": entries,
        "credits": credits,
        "summary": summarize(entries),
        "warnings": warnings,
        "pages": covered,
    }
