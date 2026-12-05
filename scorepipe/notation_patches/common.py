"""Shared constants, score-anchor map, patch loader, and XML helpers."""

from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree

from ..core.document import Document
from ..core.document import measure_slots
from ..core.note_values import NOTE_TYPE_BEATS as NOTE_TYPE_BEATS

# MusicXML 4.0 spec (and MuseScore 4): octave-shift type indicates how written pitches are
# shifted from sounding pitch -- 8va/15ma shift notated pitches down ("down"), 8vb/15mb shift
# up ("up").  The size is the interval in the octave-shift's ``size`` attribute; MuseScore maps
# 8/15 onto its Ottava 8va..15mb types.  22ma/22mb (size 22) are deliberately absent: MuseScore
# 4.6 logs "unknown octave-shift size" and drops the whole spanner on import (measured on 4.6.5;
# 4.7 adds it), so a delivered score would print the notes two octaves off with no bracket.
OTTAVA_SUBTYPES = {
    "8va": "down",
    "8vb": "up",
    "15ma": "down",
    "15mb": "up",
}
#: Deprecated misspelling (double ``A``) kept for one release: ``tests/test_schema.py`` and any
#: external patch tooling still import it.  Use :data:`OTTAVA_SUBTYPES`.
OTTAAVA_SUBTYPES = OTTAVA_SUBTYPES
OTTAVA_SIZES = {"8va": 8, "8vb": 8, "15ma": 15, "15mb": 15}
#: Subtypes that exist in MusicXML but not in this pipeline, with the reason.
UNSUPPORTED_OTTAVA_SUBTYPES = {
    "22ma": "MuseScore 4.6 drops octave-shift size 22 on import; leave it unresolved or notate it as 8va",
    "22mb": "MuseScore 4.6 drops octave-shift size 22 on import; leave it unresolved or notate it as 8vb",
}
CLEF_SIGNS = {"G", "F", "C"}
#: MusicXML ``<key><mode>`` values a key patch may write.  Optional: without it MuseScore keeps
#: the key's default (major) and only the accidentals are shown, which is what most prints do.
KEY_MODES = {"major", "minor"}
WEDGE_SUBTYPES = ("crescendo", "diminuendo")
REPEAT_DIRECTIONS = ("forward", "backward")
VOLTA_STOP_TYPES = ("stop", "discontinue")
FERMATA_TYPES = ("upright", "inverted")
FERMATA_SHAPES = ("normal", "angled", "square")
NAVIGATION_MARKS = ("segno", "coda")
ORNAMENT_KINDS = (
    "trill",
    "mordent",
    "inverted-mordent",
    "turn",
    "inverted-turn",
    "delayed-turn",
    "tremolo",
)
GLISSANDO_LINE_TYPES = ("wavy", "solid", "dashed", "dotted")
ARPEGGIO_KINDS = ("arpeggiate", "non-arpeggiate")
ARPEGGIO_DIRECTIONS = ("none", "up", "down")
PARENTHESES_TARGETS = ("notehead", "accidental", "both")
LYRIC_SYLLABICS = ("single", "begin", "middle", "end")
HARMONY_KINDS = (
    "major",
    "minor",
    "augmented",
    "diminished",
    "dominant",
    "major-seventh",
    "minor-seventh",
    "diminished-seventh",
    "augmented-seventh",
    "half-diminished",
    "major-minor",
    "major-sixth",
    "minor-sixth",
    "dominant-ninth",
    "major-ninth",
    "minor-ninth",
    "dominant-11th",
    "major-11th",
    "minor-11th",
    "dominant-13th",
    "major-13th",
    "minor-13th",
    "suspended-second",
    "suspended-fourth",
    "power",
    "none",
)
SUPPORTED_PATCH_OPS = (
    "tuplet",
    "chord-normalize",
    "ottava",
    "clef",
    "key",
    "pedal",
    "wedge",
    "dynamic",
    "repeat",
    "volta",
    "fermata",
    "navigation",
    "ornament",
    "glissando",
    "arpeggio",
    "parentheses",
    "tie",
    "slur",
    "lyric",
    "harmony",
)
DYNAMIC_MARKS = (
    "p",
    "pp",
    "ppp",
    "pppp",
    "ppppp",
    "pppppp",
    "f",
    "ff",
    "fff",
    "ffff",
    "fffff",
    "ffffff",
    "mp",
    "mf",
    "sf",
    "sfp",
    "sfpp",
    "fp",
    "rf",
    "rfz",
    "sfz",
    "sffz",
    "fz",
    "n",
    "pf",
    "sfzp",
)


def _part_score_map(doc: Document, part: ElementTree.Element) -> list[dict]:
    measures = []
    for number, measure in enumerate(doc.part_measures(part), start=1):
        staves: dict[str, list[dict]] = {}
        for event in doc.events(measure, doc.effective_divisions(measure, part)):
            if event.rest:
                continue
            note = event.element
            pitch = _pitch_name(note)
            if pitch is None:
                continue
            modification = note.find("time-modification")
            staves.setdefault(event.staff, []).append(
                {
                    "voice": event.voice,
                    "onset": round(event.onset, 4),
                    "duration": round(event.duration, 4),
                    "pitch": pitch,
                    "alter": _alter(note),
                    "chord": event.chord,
                    "type": note.findtext("type"),
                    "dots": len(note.findall("dot")),
                    "actual": _integer_text(modification, "actual-notes"),
                    "normal": _integer_text(modification, "normal-notes"),
                }
            )
        measures.append({"number": number, "staves": staves})
    return measures


def score_map(doc: Document) -> dict:
    """Stable note anchors for an agent choosing patch start/end positions."""
    parts = list(doc.iter_parts())
    if len(parts) <= 1:
        return {"measures": _part_score_map(doc, parts[0][1]) if parts else []}
    by_part = {part_id: {"measures": _part_score_map(doc, part)} for part_id, part in parts}
    return {"measures": by_part[parts[0][0]]["measures"], "parts": by_part}


def _resolve_patch_part(
    patch: dict, doc: Document | None, prefix: str
) -> tuple[str | None, ElementTree.Element | None, list[str]]:
    part_id = patch.get("part")
    if part_id is not None and (not isinstance(part_id, str) or not part_id.strip()):
        return None, None, [f"{prefix}: part must be a non-empty string"]
    if doc is None:
        return part_id, None, []
    try:
        part = doc.part_by_id(part_id)
    except ValueError:
        return part_id, None, [f"{prefix}: unknown part {part_id!r}"]
    resolved_id = part.get("id") or "P1"
    return resolved_id, part, []


def resolve_patch_target(
    patch: dict, doc: Document, prefix: str
) -> tuple[str, ElementTree.Element]:
    """``(part_id, part)`` for applying a patch, raising instead of asserting on a dead target.

    The validators report an unresolvable part as a problem, and by the time a patch is applied the
    document must still hold that part.  An ``assert`` here vanished under ``python -O`` and turned
    "cannot resolve the part" into an ``AttributeError`` two lines further down.
    """
    part_id, part, problems = _resolve_patch_part(patch, doc, prefix)
    if part is None or part_id is None:
        raise ValueError("; ".join(problems) or f"{prefix}: cannot resolve the target part")
    return part_id, part


def load_patches(path: str | Path | None) -> dict:
    if not path:
        return {"patches": []}
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _patch_point(anchor: dict) -> str:
    return f"m{anchor.get('measure')}b{float(anchor.get('beat') or 0):g}"


def describe_retracted_spans(trace: list[dict]) -> list[str]:
    """Format one readable line per span retracted by a patch."""
    described = []
    for entry in trace:
        start = _patch_point(entry.get("start") or {})
        end = _patch_point(entry["end"]) if entry.get("end") else "?"
        details = []
        if entry.get("op") in ("tie", "slur") and entry.get("part"):
            details.append(f"part={entry['part']}")
        details.append(f"staff={entry.get('staff')}")
        if entry.get("number") is not None:
            details.append(f"number={entry['number']}")
        if entry.get("pitch"):
            details.append(f"pitch={entry['pitch']}")
        described.append(f"retracted {entry.get('op')} {' '.join(details)} {start}-{end}")
    return described


def _positive_integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _alter(note) -> int | float:
    text = note.findtext("pitch/alter")
    try:
        value = float(text or 0)
    except ValueError:
        return 0
    return int(value) if value.is_integer() else value


def _pitch_name(note) -> str | None:
    step = note.findtext("pitch/step")
    octave = note.findtext("pitch/octave")
    if not step or not octave:
        return None
    alter = _alter(note)
    if isinstance(alter, int) and alter > 0:
        accidental = "#" * alter
    elif isinstance(alter, int) and alter < 0:
        accidental = "b" * -alter
    else:
        accidental = ""
    return f"{step}{accidental}{octave}"


def _integer_text(element, path: str) -> int | None:
    if element is None:
        return None
    text = element.findtext(path)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _duration_ticks(element) -> int:
    text = element.findtext("duration")
    try:
        return int(text) if text is not None else 0
    except ValueError:
        return 0


def _measure_slots(measure) -> list[tuple[int, float, str, str, bool]]:
    """Deprecated spelling kept for the patch modules: ``Document.measure_slots`` is the walk.

    The cursor traversal lives in :func:`scorepipe.core.document.measure_slots` so a direction
    patch, ``Document.events`` and ``rebase_measures`` cannot drift apart; this wrapper keeps
    the existing ``from .common import _measure_slots`` imports working.
    """
    return measure_slots(measure)


def _right_barline_index(children) -> int:
    """Index of the measure's final ``<barline location="right">`` (``len`` when absent)."""
    for index, child in enumerate(children):
        if child.tag == "barline" and (child.get("location") or "right") == "right":
            return index
    return len(children)


def _header_end_index(children) -> int:
    """Index right after the measure's leading ``<attributes>``/``<print>`` block."""
    end = 0
    for index, child in enumerate(children):
        if child.tag in ("attributes", "print", "bookmark", "link"):
            end = index + 1
        else:
            break
    return end


def _first_voice_end(children) -> int:
    """Index of the measure's first ``<backup>``: before it lies the leading voice's stream.

    Everything after that point belongs to a later voice whose cursor restarts at 0, so its
    onsets are not comparable with the leading voice's and must not take part in an anchor
    search that has to stay monotonic in time.
    """
    for index, child in enumerate(children):
        if child.tag == "backup":
            return index
    return len(children)


def _chord_base_index(children, index: int) -> int:
    """Walk back from a ``<chord/>`` member to the note the chord hangs off."""
    while index > 0:
        child = children[index]
        if child.tag != "note" or child.find("chord") is None:
            break
        index -= 1
    return index


def _chord_run_end(measure, index: int) -> int:
    """Index right after the chord run that starts at ``index`` (``<chord/>`` stays contiguous)."""
    children = list(measure)
    end = index + 1
    while end < len(children):
        child = children[end]
        if child.tag != "note" or child.find("chord") is None:
            break
        end += 1
    return min(end, _right_barline_index(children))


def _vertical_group_head(children, slots, index: int, onset: float, staff: str) -> int:
    """Move an anchor in front of a vertical sonority that the target staff also plays in.

    A ``<direction>`` may sit between two notes, but it must not land inside one sonority: when
    another staff's notes at the same onset are separated from ours only by ``backup``/``forward``
    (the cross-staff chord a piano is written with), the anchor moves in front of that whole
    group.  Every candidate has the same onset, so the direction keeps the requested tick; placing
    it *after* the group is not equivalent -- a note advances the cursor, so the direction would
    end up one duration late.
    """
    while index > 0:
        if children[index - 1].tag not in ("backup", "forward"):
            break
        before = index - 2
        if before < 0 or slots[before][2] != "note":
            break
        if abs(slots[before][1] - onset) > 1e-6 or slots[before][3] == staff:
            break
        index = _chord_base_index(children, before)
    return index


def _direction_insertion_index(measure, beat: float, staff: str, divisions: float) -> int:
    """Index at which a ``<direction>`` for ``staff`` at ``beat`` can be inserted.

    Rules (each one was an audible defect before):
    * the anchor is a real cursor position, so the direction gets the requested onsets exactly;
    * it never sits inside a ``<chord/>`` run -- a direction between a chord member and its base
      note orphans the member (``orphan-chord``);
    * it never lands after the measure's final right ``<barline>`` (illegal in MusicXML);
    * when the requested staff has nothing left to reach the beat, the nearest onset of *any*
      staff is used instead of falling off the end of the measure;
    * the anchor is **monotonic** in ``beat``: it comes from the leading voice's own stream, so a
      later voice that restarts at a smaller onset after a ``<backup>`` cannot win the search and
      push a late beat in front of an early one.  A pair of directions (a spanner's start and
      stop) keeps its document order that way even in a dense two-voice bar.
    """
    target = beat * divisions
    children = list(measure)
    slots = _measure_slots(measure)
    limit = _right_barline_index(children)
    notes = [slot for slot in slots if slot[2] == "note"]
    first_voice_end = _first_voice_end(children)
    reachable = [
        slot
        for slot in notes
        if slot[0] < first_voice_end and slot[1] >= target - 1e-6
    ]
    if not reachable:
        # Nothing at or after the beat: keep the direction inside the measure.  A zero-beat
        # direction may not precede <attributes>/<print>, everything else goes before the barline.
        return min(limit, _header_end_index(children)) if target <= 1e-6 else limit
    onset = min(slot[1] for slot in reachable)
    at_onset = [slot for slot in reachable if abs(slot[1] - onset) <= 1e-6]
    on_staff = [slot for slot in at_onset if slot[3] == staff]
    index = (on_staff or at_onset)[0][0]
    index = _chord_base_index(children, index)
    index = _vertical_group_head(children, slots, index, onset, staff)
    return min(index, limit)


def set_written_type(note, note_type: str, dots: int) -> None:
    """Rewrite a note's ``<type>``/``<dot>`` in place, keeping MusicXML's element order.

    Kept as a re-export: the implementation moved to :func:`scorepipe.core.note_values.set_written_type`
    so the structural pass that repairs chord member types can share it without importing a patch
    module.
    """
    from ..core.note_values import set_written_type as _set_written_type

    _set_written_type(note, note_type, dots)


def _anchor_point(anchor: dict) -> tuple[int, float]:
    return (int(anchor.get("measure") or 0), float(anchor.get("beat") or 0))


def _point(value) -> tuple[int, float]:
    """Accept either a ``{"measure", "beat"}`` anchor or an already built ``(measure, beat)``."""
    return _anchor_point(value) if isinstance(value, dict) else (int(value[0]), float(value[1]))


def _overlaps_range(span_start, span_end, start, end) -> bool:
    """True when a spanner ``[span_start, span_end]`` overlaps the requested ``[start, end]``.

    Two spanners that merely touch at one point are *not* treated as overlapping: a ``replace``
    that starts where the previous hairpin/ottava ends must not retract it.  A zero-length range
    (a same-beat spanner or a same-beat patch) still matches by point containment.  ``None`` as
    ``span_end`` means the spanner was never stopped and therefore runs to the end of the part.
    """
    first = _point(span_start)
    last = None if span_end is None else _point(span_end)
    patch_start, patch_end = _point(start), _point(end)
    if last is None:
        return first <= patch_end
    if first == last or patch_start == patch_end:
        return patch_start <= first <= patch_end or patch_start <= last <= patch_end
    return first < patch_end and patch_start < last


def _patch_bounds(patch: dict) -> tuple[tuple[int, float], tuple[int, float]] | None:
    """``(start, end)`` points of a span patch, or ``None`` when either anchor is not a point.

    Shared by the span operations (ottava, pedal, wedge, glissando): a patch carries its range as
    two ``{"measure", "beat"}`` anchors, and an anchor that is not a complete point must degrade to
    "no range" instead of half-applying.  Callers treat ``None`` as "the whole staff".
    """
    start = patch.get("start")
    end = patch.get("end")
    if not isinstance(start, dict) or not isinstance(end, dict):
        return None
    if not isinstance(start.get("measure"), int) or not isinstance(end.get("measure"), int):
        return None
    return _anchor_point(start), _anchor_point(end)


def _next_direction_number(doc: Document, tag: str, part_id: str | None = None) -> int:
    used = []
    scope = doc.part_by_id(part_id) if part_id is not None else doc.root
    for element in scope.iter(tag):
        value = element.get("number")
        if value and value.isdigit():
            used.append(int(value))
    return max(used, default=0) + 1


def _validate_anchor(anchor, prefix: str, label: str, measure_count: int | None) -> list[str]:
    problems: list[str] = []
    if not isinstance(anchor, dict):
        return [f"{prefix}: {label} must be an object"]
    if not _positive_integer(anchor.get("measure")):
        problems.append(f"{prefix}: {label}.measure must be positive")
    elif measure_count is not None and anchor["measure"] > measure_count:
        problems.append(f"{prefix}: {label}.measure exceeds {measure_count}")
    beat = anchor.get("beat")
    if isinstance(beat, bool) or not isinstance(beat, (int, float)) or beat < 0:
        problems.append(f"{prefix}: {label}.beat must be non-negative")
    return problems


def _validate_acceptance(
    patch: dict,
    prefix: str,
    *,
    op: str,
    require_acceptance: bool = False,
    always: bool = False,
) -> list[str]:
    """Shared ``status``/``accepted_by`` gate for every patch operation.

    ``scripts/notation_patches.py accept`` is the only writer of ``status: "accepted"`` and
    ``accepted_by``: the agent proposes, a human promotes.  ``require_acceptance`` is the
    apply/verify gate, so a payload that omits ``status`` is refused there exactly like one
    marked ``proposed`` (an omitted field is not an acceptance).  ``always=True`` covers ``clef``
    and ``tuplet``, whose schema requires acceptance even for an un-applied proposal.
    """
    problems: list[str] = []
    status = patch.get("status")
    if status not in (None, "proposed", "accepted"):
        problems.append(f"{prefix}: status must be proposed or accepted")
    elif always and status != "accepted":
        problems.append(f"{prefix}: status must be accepted")
    elif require_acceptance and status != "accepted":
        problems.append(f"{prefix}: {op} patch must be accepted before apply")
    accepted_by = patch.get("accepted_by")
    if accepted_by is not None and (
        not isinstance(accepted_by, str) or not accepted_by.strip()
    ):
        problems.append(f"{prefix}: accepted_by must be a non-empty string")
    return problems


def _validate_evidence(patch: dict, prefix: str) -> list[str]:
    """Shared provenance check: ``page`` + ``evidence`` + ``bbox``/``crop`` are all required.

    ``references/notation-patches.md`` is the contract ("All of these ... require
    ``page`` + ``bbox``/``crop`` + ``evidence``", repeated in the ottava section), and
    ``schemas/notation-patches.schema.json``'s ``$defs/evidence`` requires the same three.  The
    coordinates never place a mark -- the musical anchors do -- they only let a human re-check the
    claim against the page, so no operation may be proposed without them.
    """
    problems: list[str] = []
    if not _positive_integer(patch.get("page")):
        problems.append(f"{prefix}: page must be a positive integer")
    if not isinstance(patch.get("evidence"), str) or not patch["evidence"].strip():
        problems.append(f"{prefix}: evidence is required")
    bbox = patch.get("bbox")
    if bbox is not None:
        if (
            not isinstance(bbox, (list, tuple))
            or len(bbox) != 4
            or not all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in bbox
            )
        ):
            problems.append(f"{prefix}: bbox must be [x0, y0, x1, y1]")
            bbox = None
    if bbox is None and not (
        isinstance(patch.get("crop"), str) and patch["crop"].strip()
    ):
        problems.append(f"{prefix}: bbox or crop is required")
    return problems


_BARLINE_ORDER = {
    "bar-style": 0,
    "footnote": 1,
    "level": 2,
    "wavy-line": 3,
    "segno": 4,
    "coda": 5,
    "fermata": 6,
    "ending": 7,
    "repeat": 8,
}

_NOTATIONS_ORDER = {
    "footnote": 0,
    "level": 1,
    "tied": 2,
    "slur": 3,
    "tuplet": 4,
    "glissando": 5,
    "slide": 6,
    "ornaments": 7,
    "technical": 8,
    "articulations": 9,
    "dynamics": 10,
    "fermata": 11,
    "arpeggiate": 12,
    "non-arpeggiate": 13,
    "accidental-mark": 14,
    "other-notation": 15,
}


def _find_barline(measure: ElementTree.Element, location: str) -> ElementTree.Element | None:
    for child in measure.findall("barline"):
        loc = child.get("location") or "right"
        if loc == location:
            return child
    return None


def _get_or_create_barline(measure: ElementTree.Element, location: str) -> ElementTree.Element:
    existing = _find_barline(measure, location)
    if existing is not None:
        return existing
    barline = ElementTree.Element("barline", {"location": location})
    if location == "left":
        insert_at = 0
        for index, child in enumerate(list(measure)):
            if child.tag in ("print", "bookmark", "link"):
                insert_at = index + 1
            else:
                break
        measure.insert(insert_at, barline)
    else:
        measure.append(barline)
    return barline


def _sort_barline_children(barline: ElementTree.Element) -> None:
    children = list(barline)
    children.sort(key=lambda el: _BARLINE_ORDER.get(el.tag, 99))
    for child in list(barline):
        barline.remove(child)
    for child in children:
        barline.append(child)


def _prune_empty_barline(measure: ElementTree.Element, barline: ElementTree.Element | None) -> None:
    if barline is not None and len(barline) == 0:
        measure.remove(barline)


def _ensure_notations(note: ElementTree.Element) -> ElementTree.Element:
    notations = note.find("notations")
    if notations is not None:
        return notations
    notations = ElementTree.Element("notations")
    insert_at = len(note)
    for index, child in enumerate(list(note)):
        if child.tag in ("lyric", "play", "listen"):
            insert_at = index
            break
    note.insert(insert_at, notations)
    return notations


def _insert_notation_child(note: ElementTree.Element, child: ElementTree.Element) -> ElementTree.Element:
    notations = _ensure_notations(note)
    order = _NOTATIONS_ORDER.get(child.tag, 99)
    insert_at = len(notations)
    for index, existing in enumerate(list(notations)):
        if _NOTATIONS_ORDER.get(existing.tag, 99) > order:
            insert_at = index
            break
    notations.insert(insert_at, child)
    return notations


def _find_base_events_at(
    doc: Document,
    measure: ElementTree.Element,
    part: ElementTree.Element,
    *,
    staff: str,
    beat: float,
    voice: str | None = None,
    include_rests: bool = False,
) -> list:
    divisions = doc.effective_divisions(measure, part)
    matches = []
    for event in doc.events(measure, divisions):
        if event.chord:
            continue
        if not include_rests and event.rest:
            continue
        if event.staff != staff:
            continue
        if voice is not None and event.voice != str(voice):
            continue
        if abs(event.onset - beat) <= 1e-3:
            matches.append(event)
    return matches
