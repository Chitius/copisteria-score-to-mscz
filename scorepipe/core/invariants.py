"""Read-only invariant checks. A verifier never mutates the document."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from xml.etree import ElementTree

from .directions import direction_onsets
from .document import Document
from .measure_edit import duration_ticks, positive_duration_ticks
from .line_words import has_line_word
from .musescore_ticks import duration_parts
from .note_values import NOTE_TYPE_BEATS
from .pass_base import Context
from .tempo_words import leading_tempo_word


@dataclass(frozen=True)
class Violation:
    code: str
    measure: int | None
    detail: str


#: Verifier codes whose finding is "this bar's written time does not match the metre".
#:
#: ``tuplet-length`` belongs here even though it is reported one level lower: an overfull voice
#: whose tuplet does not add up is the same defect (measured on one scan, m42/m76, where the
#: one-voice overfull bar and the short tuplet inside it came from a single OMR misreading).
#: Every consumer that groups length findings -- the tolerated-deviation gate, the timing
#: report, and the ``≠`` mark on the proof sheet -- must use this one set.
LENGTH_CODES = frozenset(
    {"measure-length", "mscx-measure-length", "tuplet-length", "mscx-tuplet-length"}
)

#: Octave-shift sizes MuseScore 4.6 imports.  Any other size is logged as "unknown octave-shift
#: size" and the whole spanner is dropped, so the delivered score prints the notes at the written
#: octave with no bracket (measured on 4.6.5 with size 22; 4.7 adds it).  Ottava patches and the
#: verifier below share this set.
SUPPORTED_OCTAVE_SHIFT_SIZES = frozenset({8, 15})

#: How many octave-shift ``number`` slots MuseScore's MusicXML importer keeps.
#:
#: Measured on 4.6.5 with an isolated one-bar 8va: ``number`` 1..16 fold ``<Note><pitch>`` by the
#: octave on import, ``number`` 17 and above silently skip the fold.  The ``<Ottava>`` spanner is
#: still built, so the delivery looks right -- bracket printed, nothing in the log -- but every
#: note under it keeps the sounding octave it was written with: the staff shows it one octave too
#: high and playback adds the octave again (two octaves above the printed pitch).  ``number`` is
#: only a pairing key, so ``passes/xml_ottava`` recycles numbers inside this range; the verifier
#: below reports any file that still arrives with a larger one.  ``mscz_export`` also re-reads the
#: imported ``.mscx`` and fails the run when a span did not fold, whatever the reason.
OCTAVE_SHIFT_NUMBER_LIMIT = 16


def _prefix(doc: Document, part_id: str, detail: str) -> str:
    return f"{part_id} {detail}" if len(doc.parts()) > 1 else detail


def duplicate_ties(doc: Document, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        for note in measure.iter("note"):
            kinds = [tie.get("type") for tie in note.findall("tie")]
            for kind in ("start", "stop"):
                if kinds.count(kind) > 1:
                    out.append(
                        Violation(
                            "duplicate-tie",
                            number,
                            _prefix(doc, part_id, f"{kinds.count(kind)}x tie {kind}"),
                        )
                    )
        for note in measure.iter("note"):
            kinds = [tied.get("type") for tied in note.findall("notations/tied")]
            for kind in ("start", "stop"):
                if kinds.count(kind) > 1:
                    out.append(
                        Violation(
                            "duplicate-tied",
                            number,
                            _prefix(doc, part_id, f"{kinds.count(kind)}x tied {kind}"),
                        )
                    )
    return out


def redundant_time_signatures(doc: Document, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for part_id, part in doc.iter_parts():
        current = None
        for number, measure in enumerate(doc.part_measures(part), start=1):
            signature = doc.time_signature(measure)
            if signature is None:
                continue
            if signature == current:
                out.append(
                    Violation(
                        "redundant-time",
                        number,
                        _prefix(doc, part_id, f"repeats {signature[0]}/{signature[1]}"),
                    )
                )
            current = signature
    return out


def hidden_rests(doc: Document, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        for note in measure.iter("note"):
            if note.find("rest") is not None and note.get("print-object") == "no":
                out.append(
                    Violation(
                        "hidden-rest",
                        number,
                        _prefix(doc, part_id, note.findtext("duration") or ""),
                    )
                )
    return out


def tie_tied_mismatch(doc: Document, ctx: Context) -> list[Violation]:
    """Advisory: one end of a tie written in only one of the two places MusicXML needs it.

    ``<tie type=…>`` is what a player reads — the sound continues into the next note of the same
    pitch.  ``<notations><tied type=…>`` is what the engraver reads — draw the line.  A note that
    carries one without the other therefore either sustains without printing or prints without
    sustaining, and nothing else in the verifier set looks at the pair: ``duplicate-tie`` and
    ``duplicate-tied`` only count repeats inside one family.

    Advisory on purpose.  A missing ``<tied>`` is a rendering doubt, not a wrong note, so it must not
    gate a delivery; the passes that write ties repair the asymmetry themselves.
    """
    out: list[Violation] = []
    kinds = ("start", "stop")
    for part_id, _part, number, measure in doc.iter_part_measures():
        for note in measure.iter("note"):
            sounded = {tie.get("type") for tie in note.findall("tie")}
            engraved = {tied.get("type") for tied in note.findall("notations/tied")}
            for kind in kinds:
                if (kind in sounded) == (kind in engraved):
                    continue
                written = "tie" if kind in sounded else "notations/tied"
                missing = "notations/tied" if kind in sounded else "tie"
                out.append(
                    Violation(
                        "tie-tied-mismatch",
                        number,
                        _prefix(
                            doc,
                            part_id,
                            f"{written} {kind} has no counterpart {missing}; "
                            "the sound and the printed line disagree",
                        ),
                    )
                )
    return out


# The verifiers below each walk a measure themselves instead of sharing ``measure_slots``: they ask
# different questions of the same stream (cursor sign and chord context; per-(staff, voice) chord
# grouping; tick-level direction offsets; clef and active octave shifts), and one walker wide enough
# for all four would hide which of those each verifier depends on.  What they do share is
# ``duration_ticks``, so a dirty ``<duration>`` reads the same in all of them.
def chord_semantics(doc: Document, ctx: Context) -> list[Violation]:
    """The cursor/chord rules an importer needs but an XSD will not catch."""
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        cursor = 0
        previous = None
        for item in measure:
            if item.tag in ("backup", "forward"):
                text = item.findtext("duration")
                value = duration_ticks(item)
                cursor += -value if item.tag == "backup" else value
                previous = None
                if cursor < 0:
                    out.append(
                        Violation("negative-cursor", number, _prefix(doc, part_id, f"cursor {cursor}"))
                    )
                continue
            if item.tag != "note":
                previous = None
                continue
            text = item.findtext("duration")
            if text is None:
                previous = None
                continue
            duration = duration_ticks(item)
            if item.find("chord") is None:
                cursor += duration
            elif previous is None:
                out.append(
                    Violation("orphan-chord", number, _prefix(doc, part_id, "chord without a base note"))
                )
            elif (
                (item.findtext("voice") or "1") != (previous.findtext("voice") or "1")
                or (item.findtext("staff") or "1") != (previous.findtext("staff") or "1")
                or previous.find("rest") is not None
            ):
                out.append(
                    Violation(
                        "chord-context",
                        number,
                        _prefix(doc, part_id, "chord after a different voice/staff/rest"),
                    )
                )
            previous = item
    return out


def measure_lengths(doc: Document, ctx: Context) -> list[Violation]:
    out: list[Violation] = []
    for part_id, part in doc.iter_parts():
        meter = (4.0, 4.0)
        for number, measure in enumerate(doc.part_measures(part), start=1):
            declared = doc.time_signature(measure)
            if declared is not None:
                meter = declared
            bar = meter[0] * 4.0 / meter[1]
            implicit = measure.get("implicit") == "yes"
            ends: dict[tuple[str, str], float] = {}
            for event in doc.events(measure):
                key = (event.staff, event.voice)
                ends[key] = max(ends.get(key, 0.0), event.end)
            if not ends:
                out.append(
                    Violation("measure-length", number, _prefix(doc, part_id, "empty measure"))
                )
                continue
            for (staff, voice), end in ends.items():
                # An anacrusis is allowed to be short, but never overfull.
                if implicit and end <= bar + 1e-6:
                    continue
                if abs(end - bar) > 1e-6:
                    out.append(
                        Violation(
                            "measure-length",
                            number,
                            _prefix(
                                doc,
                                part_id,
                                f"staff {staff} voice {voice}: {end:g} beats, metre {bar:g}",
                            ),
                        )
                    )
    return out


def part_measure_alignment(doc: Document, ctx: Context) -> list[Violation]:
    parts = list(doc.iter_parts())
    if len(parts) <= 1:
        return []
    counts = {part_id: len(doc.part_measures(part)) for part_id, part in parts}
    if len(set(counts.values())) <= 1:
        return []
    summary = ", ".join(f"{part_id}={count}" for part_id, count in counts.items())
    return [Violation("part-measure-mismatch", None, f"parts disagree on measure count: {summary}")]


def _tuplet_ratio(note) -> tuple[int, int] | None:
    mod = note.find("time-modification")
    if mod is None:
        return None
    try:
        actual = int(mod.findtext("actual-notes") or 0)
        normal = int(mod.findtext("normal-notes") or 0)
    except ValueError:
        return None
    if actual <= 0 or normal <= 0:
        return None
    return actual, normal


def _nominal_note_beats(note) -> Fraction | None:
    note_type = (note.findtext("type") or "").strip()
    base = NOTE_TYPE_BEATS.get(note_type)
    if base is None:
        return None
    dots = len(note.findall("dot"))
    return base * (Fraction(2) - Fraction(1, 2**dots))


def _is_dyadic_fraction(value: Fraction) -> bool:
    den = value.denominator
    return den > 0 and (den & (den - 1)) == 0


def _measure_streams(measure) -> dict[tuple[str, str], list[tuple[str, object]]]:
    """Group non-grace notes into simultaneous chord groups and forwards per ``(staff, voice)``."""
    streams: dict[tuple[str, str], list[tuple[str, object]]] = {}
    last_key: dict[tuple[str, str], list] = {}
    for item in measure:
        if item.tag == "forward":
            key = (item.findtext("staff") or "1", item.findtext("voice") or "1")
            dur = duration_ticks(item)
            streams.setdefault(key, []).append(("forward", dur))
            last_key.pop(key, None)
            continue
        if item.tag == "backup":
            last_key.clear()
            continue
        if item.tag != "note":
            continue
        if item.find("grace") is not None:
            continue
        key = (item.findtext("staff") or "1", item.findtext("voice") or "1")
        if item.find("chord") is not None and key in last_key:
            last_key[key].append(item)
        else:
            group = [item]
            streams.setdefault(key, []).append(("group", group))
            last_key[key] = group
    return streams


def chord_member_mismatches(doc: Document, ctx: Context) -> list[Violation]:
    """Flag simultaneous chord groups whose members disagree on type/dots/time-modification."""
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        streams = _measure_streams(measure)
        for (staff, voice), entries in sorted(streams.items()):
            for kind, payload in entries:
                if kind != "group":
                    continue
                group = payload
                if len(group) <= 1:
                    continue
                sigs = set()
                for note in group:
                    t = note.findtext("type")
                    d = len(note.findall("dot"))
                    r = _tuplet_ratio(note)
                    if t is not None or r is not None:
                        sigs.add((t, d, r))
                if len(sigs) > 1:
                    out.append(
                        Violation(
                            "chord-member-mismatch",
                            number,
                            _prefix(
                                doc,
                                part_id,
                                f"staff {staff} voice {voice}: chord members disagree on type/dots/time-modification",
                            ),
                        )
                    )
    return out


def tuplet_structure(doc: Document, ctx: Context) -> list[Violation]:
    """Symbol-level tuplet/rest checks that duration sums alone do not catch."""
    out: list[Violation] = []
    for part_id, part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, part)
        div_frac = Fraction(str(divisions))
        streams = _measure_streams(measure)

        for (staff, voice), entries in sorted(streams.items()):
            # 1. Forward immediately adjacent to a tuplet/time-modification note.
            for idx, (kind, payload) in enumerate(entries):
                if kind != "forward":
                    continue
                neighbors = []
                if idx > 0 and entries[idx - 1][0] == "group":
                    neighbors.append(entries[idx - 1][1][0])
                if idx + 1 < len(entries) and entries[idx + 1][0] == "group":
                    neighbors.append(entries[idx + 1][1][0])
                if any(
                    n.find("time-modification") is not None or n.find("notations/tuplet") is not None
                    for n in neighbors
                ):
                    out.append(
                        Violation(
                            "tuplet-structure",
                            number,
                            _prefix(doc, part_id, f"staff {staff} voice {voice}: forward adjacent to tuplet"),
                        )
                    )

            # 3. Tuplet brackets and orphan time-modification runs.
            open_brackets: list[dict] = []
            outside_tm_run: list = []

            def _flush_outside_run() -> None:
                if not outside_tm_run:
                    return
                nominals = [_nominal_note_beats(g[0]) for g in outside_tm_run]
                ratios = [_tuplet_ratio(g[0]) for g in outside_tm_run]
                incomplete = len(outside_tm_run) == 1
                if all(n is not None and r is not None for n, r in zip(nominals, ratios)):
                    sounding = sum(n * r[1] / r[0] for n, r in zip(nominals, ratios))
                    if not _is_dyadic_fraction(sounding):
                        incomplete = True
                else:
                    incomplete = True
                if incomplete:
                    out.append(
                        Violation(
                            "tuplet-structure",
                            number,
                            _prefix(
                                doc,
                                part_id,
                                f"staff {staff} voice {voice}: orphan time-modification outside tuplet bracket",
                            ),
                        )
                    )
                outside_tm_run.clear()

            for kind, payload in entries:
                if kind == "forward":
                    _flush_outside_run()
                    for br in open_brackets:
                        br["has_forward"] = True
                    continue
                group = payload
                base = group[0]
                tuplets = base.findall("notations/tuplet")
                starts = [t for t in tuplets if t.get("type") == "start"]
                stops = [t for t in tuplets if t.get("type") == "stop"]
                if starts:
                    _flush_outside_run()
                for t in starts:
                    open_brackets.append(
                        {
                            "number": t.get("number") or "1",
                            "groups": [],
                            "has_forward": False,
                        }
                    )
                if open_brackets:
                    for br in open_brackets:
                        br["groups"].append(group)
                elif _tuplet_ratio(base) is not None:
                    outside_tm_run.append(group)
                else:
                    _flush_outside_run()
                    rest_el = base.find("rest")
                    dur_text = base.findtext("duration")
                    if (
                        rest_el is not None
                        and rest_el.get("measure") != "yes"
                        and dur_text is not None
                        and positive_duration_ticks(base) > 0
                        and div_frac > 0
                    ):
                        whole = Fraction(positive_duration_ticks(base), 1) / div_frac / 4
                        if whole > 0 and duration_parts(whole) is None:
                            out.append(
                                Violation(
                                    "tuplet-structure",
                                    number,
                                    _prefix(
                                        doc,
                                        part_id,
                                        f"staff {staff} voice {voice}: unrepresentable rest duration {dur_text}/{divisions:g}",
                                    ),
                                )
                            )

                for t in stops:
                    target_num = t.get("number") or "1"
                    match_idx = next(
                        (
                            idx
                            for idx in range(len(open_brackets) - 1, -1, -1)
                            if open_brackets[idx]["number"] == target_num
                        ),
                        None,
                    )
                    if match_idx is None:
                        out.append(
                            Violation(
                                "tuplet-structure",
                                number,
                                _prefix(
                                    doc,
                                    part_id,
                                    f"staff {staff} voice {voice}: unmatched tuplet stop bracket",
                                ),
                            )
                        )
                        continue
                    bracket = open_brackets.pop(match_idx)
                    if bracket["has_forward"]:
                        out.append(
                            Violation(
                                "tuplet-structure",
                                number,
                                _prefix(
                                    doc,
                                    part_id,
                                    f"staff {staff} voice {voice}: forward inside tuplet bracket",
                                ),
                            )
                        )
                    b_groups = bracket["groups"]
                    b_ratios = [_tuplet_ratio(g[0]) for g in b_groups]
                    if any(r is None for r in b_ratios):
                        out.append(
                            Violation(
                                "tuplet-structure",
                                number,
                                _prefix(
                                    doc,
                                    part_id,
                                    f"staff {staff} voice {voice}: note inside tuplet bracket missing time-modification",
                                ),
                            )
                        )
                        continue
                    b_nominals = [_nominal_note_beats(g[0]) for g in b_groups]
                    if all(n is not None for n in b_nominals):
                        sounding = sum(n * r[1] / r[0] for n, r in zip(b_nominals, b_ratios))
                        if not _is_dyadic_fraction(sounding):
                            out.append(
                                Violation(
                                    "tuplet-structure",
                                    number,
                                    _prefix(
                                        doc,
                                        part_id,
                                        f"staff {staff} voice {voice}: tuplet bracket sums to {sounding} sounding beats",
                                    ),
                                )
                            )
                        else:
                            written_ticks = sum(
                                positive_duration_ticks(g[0])
                                for g in b_groups
                                if positive_duration_ticks(g[0])
                            )
                            if abs(float(sounding) - written_ticks / float(divisions)) > 1e-4:
                                out.append(
                                    Violation(
                                        "tuplet-structure",
                                        number,
                                        _prefix(
                                            doc,
                                            part_id,
                                            f"staff {staff} voice {voice}: tuplet bracket duration disagrees with note types",
                                        ),
                                    )
                                )

            _flush_outside_run()
            if open_brackets:
                out.append(
                    Violation(
                        "tuplet-structure",
                        number,
                        _prefix(doc, part_id, f"staff {staff} voice {voice}: unclosed tuplet start bracket"),
                    )
                )
    return out


def direction_conflicts(doc: Document, ctx: Context) -> list[Violation]:
    """Detect conflicting or unpaired octave-shift/pedal spanners.

    Directions are read in musical order within a measure, not document order: a measure
    rewrite may leave a stop at the bar head with an ``<offset>`` while its start still sits
    at its note, and reading the stop first would report a span that is in fact paired.
    """
    out: list[Violation] = []
    for part_id, part in doc.iter_parts():
        active: dict[tuple[str, str, str], tuple[int, str, str]] = {}
        for number, measure in enumerate(doc.part_measures(part), start=1):
            divisions = doc.effective_divisions(measure, part)
            onsets = direction_onsets(measure)
            starts_at: dict[tuple[str, float], set[str]] = {}
            octave_stops_at: set[tuple[str, str, float]] = set()
            for item in measure.findall("direction"):
                el = item.find("direction-type/octave-shift")
                if el is not None and (el.get("type") or "") == "stop":
                    st = item.findtext("staff") or "1"
                    nm = el.get("number") or "1"
                    on = onsets.get(id(item), 0) / divisions if divisions else 0.0
                    octave_stops_at.add((st, nm, round(on, 4)))
            for item in sorted(
                measure.findall("direction"), key=lambda direction: onsets.get(id(direction), 0)
            ):
                onset = onsets.get(id(item), 0) / divisions if divisions else 0.0
                onset_key = round(onset, 4)
                staff = item.findtext("staff") or "1"
                for kind_tag, start_types in (
                    ("octave-shift", ("up", "down")),
                    ("pedal", ("start",)),
                ):
                    el = item.find(f"direction-type/{kind_tag}")
                    if el is None:
                        continue
                    t = el.get("type") or ""
                    num = el.get("number") or "1"
                    size = str(el.get("size") or "8") if kind_tag == "octave-shift" else ""
                    key = (staff, kind_tag, num)
                    if t in start_types:
                        if key in active:
                            out.append(
                                Violation(
                                    "direction-conflict",
                                    number,
                                    _prefix(doc, part_id, f"staff {staff}: overlapping {kind_tag} start"),
                                )
                            )
                        if kind_tag == "octave-shift":
                            for (a_staff, a_kind, a_num), (_start_m, a_type, a_size) in active.items():
                                if (
                                    a_staff == staff
                                    and a_kind == "octave-shift"
                                    and a_num != num
                                    and (a_type, a_size) == (t, size)
                                    and (staff, a_num, onset_key) not in octave_stops_at
                                ):
                                    out.append(
                                        Violation(
                                            "direction-conflict",
                                            number,
                                            _prefix(
                                                doc,
                                                part_id,
                                                f"staff {staff}: overlapping octave-shift ({t} size={size}) with number {a_num}",
                                            ),
                                        )
                                    )
                        active[key] = (number, t, size)
                        # Check same-beat octave-shift vs pedal co-occurrence on the same staff
                        bucket_key = (staff, round(onset, 3))
                        seen = starts_at.setdefault(bucket_key, set())
                        seen.add(kind_tag)
                        if seen == {"octave-shift", "pedal"}:
                            out.append(
                                Violation(
                                    "direction-conflict",
                                    number,
                                    _prefix(
                                        doc,
                                        part_id,
                                        f"staff {staff} at beat {onset:g}: octave-shift and pedal start at the same onset",
                                    ),
                                )
                            )
                    elif t == "stop":
                        if key not in active:
                            out.append(
                                Violation(
                                    "direction-conflict",
                                    number,
                                    _prefix(doc, part_id, f"staff {staff}: {kind_tag} stop without active start"),
                                )
                            )
                        else:
                            del active[key]
        for (staff, kind_tag, _num), (start_measure, _t, _size) in sorted(active.items()):
            if kind_tag == "octave-shift":
                out.append(
                    Violation(
                        "direction-conflict",
                        start_measure,
                        _prefix(doc, part_id, f"staff {staff}: unclosed {kind_tag} start"),
                    )
                )
    return out


def duplicate_dynamics(doc: Document, ctx: Context) -> list[Violation]:
    """Flag duplicate identical dynamics at the same (part, staff, measure, onset)."""
    out: list[Violation] = []
    for part_id, part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, part) or 1
        onsets = direction_onsets(measure)
        counts: dict[tuple[str, float, str, str], int] = {}
        for item in measure.findall("direction"):
            dyn = item.find("direction-type/dynamics")
            if dyn is None or len(dyn) == 0:
                continue
            staff = item.findtext("staff") or "1"
            onset = round(onsets.get(id(item), 0) / divisions, 4)
            for tag_el in dyn:
                text = (tag_el.text or "").strip()
                key = (staff, onset, tag_el.tag, text)
                counts[key] = counts.get(key, 0) + 1
        for (staff, onset, mark, text), count in sorted(counts.items()):
            if count > 1:
                label = f"{mark}:{text}" if text else mark
                out.append(
                    Violation(
                        "duplicate-dynamic",
                        number,
                        _prefix(
                            doc,
                            part_id,
                            f"staff {staff} beat {onset:g}: duplicate dynamic '{label}' ({count}x)",
                        ),
                    )
                )
    return out


def degenerate_octave_shifts(doc: Document, ctx: Context) -> list[Violation]:
    """An octave-shift whose stop sits on the onset of its own start spans no music.

    MusicXML pairs a bracket by ``(staff, number)`` and never says the stop has to come later
    than the start, so a span collapses silently whenever the notes between them are lost: a
    reader that attaches a bracket printed in the gap between two systems to the staff above
    finds one note under it (or none) and writes start and stop on that single onset.  The
    importer then draws a bare numeral with no bracket, which reaches a delivery looking like
    an ordinary ottava.

    Where the bracket is printed cannot be checked here: a MusicXML direction carries only
    ``placement``, not the vertical geometry that would show it is on the wrong staff.  This
    check reports the span that disappeared, which is the trace such a misassignment leaves.

    Stray and overlapping starts belong to :func:`direction_conflicts` and are not repeated.
    """
    out: list[Violation] = []
    for part_id, part in doc.iter_parts():
        open_spans: dict[tuple[str, str], tuple[int, float]] = {}
        for number, measure in enumerate(doc.part_measures(part), start=1):
            divisions = doc.effective_divisions(measure, part) or 1
            cursor = 0
            for item in measure:
                if item.tag in ("backup", "forward"):
                    step = duration_ticks(item)
                    cursor += -step if item.tag == "backup" else step
                    continue
                if item.tag == "note":
                    if item.find("chord") is None:
                        cursor += duration_ticks(item)
                    continue
                if item.tag != "direction":
                    continue
                shift = item.find("direction-type/octave-shift")
                if shift is None:
                    continue
                offset_text = item.findtext("offset")
                offset = (
                    int(offset_text)
                    if offset_text is not None and offset_text.strip().lstrip("-").isdigit()
                    else 0
                )
                onset = (cursor + offset) / divisions
                staff = item.findtext("staff") or "1"
                key = (staff, shift.get("number") or "1")
                if shift.get("type") in ("up", "down"):
                    open_spans.setdefault(key, (number, onset))
                elif shift.get("type") == "stop":
                    started = open_spans.pop(key, None)
                    if started is None:
                        continue
                    start_number, start_onset = started
                    if start_number == number and abs(start_onset - onset) < 1e-9:
                        out.append(
                            Violation(
                                "degenerate-octave-shift",
                                number,
                                _prefix(
                                    doc,
                                    part_id,
                                    f"staff {staff}: octave-shift start and stop at beat {onset:g}",
                                ),
                            )
                        )
        # An unclosed span is reported by ``direction_conflicts`` when the part ends.
    return out


def tempo_words_as_text(doc: Document, ctx: Context) -> list[Violation]:
    """A printed tempo word stored as plain ``<words>`` has no tempo in MuseScore.

    MusicXML only makes words a tempo through ``<sound tempo>``; without it MuseScore imports
    "Vivace" as staff text (an earlier delivery shipped exactly that).  Any tempo in the same
    measure satisfies the check: the inject pass writes a metronome fact as a separate
    ``<metronome>`` direction next to the word, and the display pass fuses the two into one Tempo
    afterwards.
    """
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        if measure.find(".//sound[@tempo]") is not None or measure.find(".//metronome") is not None:
            continue
        for direction in measure.findall("direction"):
            words = direction.find("direction-type/words")
            if words is None:
                continue
            text = (words.text or "").strip()
            if leading_tempo_word(text) is None:
                continue
            out.append(
                Violation(
                    "tempo-word-as-text",
                    number,
                    _prefix(doc, part_id, f"'{text}' is a tempo word stored as plain text"),
                )
            )
    return out


def line_words_without_span(doc: Document, ctx: Context) -> list[Violation]:
    """Advisory: a ``cresc.`` / ``dim.`` word stored without a ``<dashes>`` may have lost its span.

    MuseScore turns ``<words>`` + ``<dashes>`` into one dashed TextLine, but plain "cresc." text
    is also a legitimate engraving choice (the lieder ground truth carries it), so this cannot be
    a defect.  It is reported so a reviewer can check the page: if the source prints
    ``cresc. ----``, the fact needs ``"dashes": true``.  A word that labels a hairpin in the same
    measure (``<wedge>``) is not reported.
    """
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        if measure.find(".//wedge") is not None:
            continue
        for direction in measure.findall("direction"):
            words = direction.find("direction-type/words")
            if words is None or not has_line_word(words.text or ""):
                continue
            if direction.find("direction-type/dashes[@type='start']") is not None:
                continue
            out.append(
                Violation(
                    "line-word-without-span",
                    number,
                    _prefix(doc, part_id, f"'{(words.text or '').strip()}' has no dashed line"),
                )
            )
    return out


def unsupported_octave_shifts(doc: Document, ctx: Context) -> list[Violation]:
    """An ``<octave-shift>`` whose size MuseScore does not import would vanish from the delivery.

    MuseScore 4.6 keeps sizes 8 and 15 only; a size-22 start is dropped on import and nothing
    in the display layer would notice.  Reporting it here keeps the MusicXML honest before the
    converter runs.
    """
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        for shift in measure.iter("octave-shift"):
            # A start carries type up/down and the size; a stop carries only type="stop".
            if shift.get("type") == "stop":
                continue
            try:
                size = int(shift.get("size") or 8)
            except ValueError:
                size = 0
            if size not in SUPPORTED_OCTAVE_SHIFT_SIZES:
                out.append(
                    Violation(
                        "octave-shift-size-unsupported",
                        number,
                        _prefix(doc, part_id, f"octave-shift size {size}: MuseScore 4.6 imports 8 and 15 only"),
                    )
                )
    return out


def octave_shift_numbers_out_of_range(doc: Document, ctx: Context) -> list[Violation]:
    """An ``<octave-shift>`` numbered above MuseScore's 16 slots loses its pitch fold.

    The ``number`` attribute is only a pairing key: MusicXML gives it no meaning, and a score can
    carry as many octave lines as it likes.  MuseScore 4.6.5, though, tracks the open shifts in a
    fixed table of 16 entries and silently ignores a start numbered above it -- the bracket still
    prints, so nothing looks wrong, while every note under it stays at its sounding octave.  The
    numbering pass recycles numbers into the table; this check catches a file that reached the
    converter some other way (a hand-edited score, a future OMR producer).
    """
    out: list[Violation] = []
    for part_id, _part, number, measure in doc.iter_part_measures():
        for shift in measure.iter("octave-shift"):
            text = (shift.get("number") or "").strip()
            if not text.lstrip("-").isdigit():
                continue
            value = int(text)
            if value > OCTAVE_SHIFT_NUMBER_LIMIT:
                out.append(
                    Violation(
                        "octave-shift-number-out-of-range",
                        number,
                        _prefix(
                            doc,
                            part_id,
                            f"octave-shift number {value} is above MuseScore's "
                            f"{OCTAVE_SHIFT_NUMBER_LIMIT} slots: the bracket imports but the "
                            "notes keep their sounding octave",
                        ),
                    )
                )
    return out


EXTREME_CHORD_SPAN_SEMITONES = 24
EXTREME_LEDGER_LINES = 6
_STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_STEP_DIATONIC = {"C": 0, "D": 1, "E": 2, "F": 3, "G": 4, "A": 5, "B": 6}
_CLEF_ANCHOR_DIATONIC = {"G": 4 * 7 + 4, "F": 3 * 7 + 3, "C": 4 * 7 + 0}
_DEFAULT_CLEF_LINES = {"G": 2, "F": 4, "C": 3}


def _note_pitch_parts(note: ElementTree.Element) -> tuple[str, int, int] | None:
    if note.find("rest") is not None:
        return None
    pitch = note.find("pitch")
    if pitch is None:
        return None
    step = (pitch.findtext("step") or "").strip().upper()
    if step not in _STEP_SEMITONES:
        return None
    try:
        octave = int((pitch.findtext("octave") or "").strip())
    except ValueError:
        return None
    alter_text = (pitch.findtext("alter") or "").strip()
    try:
        alter = int(round(float(alter_text))) if alter_text else 0
    except ValueError:
        alter = 0
    return step, alter, octave


def _format_pitch_name(step: str, alter: int, octave: int) -> str:
    acc = "#" * alter if alter > 0 else ("b" * -alter if alter < 0 else "")
    return f"{step}{acc}{octave}"


def extreme_chord_spans(doc: Document, ctx: Context) -> list[Violation]:
    """Advisory: flag same-staff, same-voice simultaneous chords spanning > 2 octaves."""
    out: list[Violation] = []
    for part_id, part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, part)
        groups: dict[tuple[str, str, float], list[tuple[int, str]]] = {}
        for event in doc.events(measure, divisions):
            if event.rest:
                continue
            parts = _note_pitch_parts(event.element)
            if parts is None:
                continue
            step, alter, octave = parts
            midi = (octave + 1) * 12 + _STEP_SEMITONES[step] + alter
            key = (event.staff, event.voice, round(event.onset, 4))
            groups.setdefault(key, []).append((midi, _format_pitch_name(step, alter, octave)))
        for (staff, voice, onset), items in sorted(groups.items()):
            if len(items) < 2:
                continue
            low_midi, low_name = min(items, key=lambda x: x[0])
            high_midi, high_name = max(items, key=lambda x: x[0])
            span = high_midi - low_midi
            if span > EXTREME_CHORD_SPAN_SEMITONES:
                out.append(
                    Violation(
                        "extreme-chord-span",
                        number,
                        _prefix(
                            doc,
                            part_id,
                            f"staff {staff} voice {voice} beat {onset:g}: chord spans {span} "
                            f"semitones ({low_name}..{high_name})",
                        ),
                    )
                )
    return out


def extreme_ledger_lines(doc: Document, ctx: Context) -> list[Violation]:
    """Advisory: flag pitched notes sitting > 6 ledger lines outside their active clef."""
    out: list[Violation] = []
    for part_id, part in doc.iter_parts():
        clefs: dict[str, tuple[str, int, int] | None] = {}
        active_shifts: dict[str, dict[str, int]] = {}
        divisions = doc.divisions(part)
        for number, measure in enumerate(doc.part_measures(part), start=1):
            cursor = 0.0
            last_onset = 0.0
            for child in measure:
                if child.tag == "direction":
                    s_staff = (child.findtext("staff") or "1").strip() or "1"
                    for shift in child.findall("direction-type/octave-shift"):
                        s_num = (shift.get("number") or "1").strip() or "1"
                        s_type = (shift.get("type") or "").strip().lower()
                        if s_type == "stop":
                            active_shifts.get(s_staff, {}).pop(s_num, None)
                        elif s_type in ("up", "down"):
                            try:
                                size = int(shift.get("size") or 8)
                            except ValueError:
                                size = 8
                            octaves = max(1, (size - 1) // 7)
                            delta = -7 * octaves if s_type == "down" else 7 * octaves
                            active_shifts.setdefault(s_staff, {})[s_num] = delta
                    continue
                if child.tag == "attributes":
                    div_text = child.findtext("divisions")
                    if div_text:
                        try:
                            parsed = float(div_text.strip())
                            if parsed > 0:
                                divisions = parsed
                        except ValueError:
                            pass
                    for clef_el in child.findall("clef"):
                        staff_key = (clef_el.get("number") or "1").strip() or "1"
                        sign = (clef_el.findtext("sign") or "").strip().upper()
                        if sign not in _CLEF_ANCHOR_DIATONIC:
                            clefs[staff_key] = None
                            continue
                        line_text = (clef_el.findtext("line") or "").strip()
                        try:
                            line = int(line_text) if line_text else _DEFAULT_CLEF_LINES[sign]
                        except ValueError:
                            line = _DEFAULT_CLEF_LINES[sign]
                        oct_text = (clef_el.findtext("clef-octave-change") or "").strip()
                        try:
                            oct_change = int(oct_text) if oct_text else 0
                        except ValueError:
                            oct_change = 0
                        clefs[staff_key] = (sign, line, oct_change)
                elif child.tag == "backup":
                    try:
                        dur = float(child.findtext("duration") or 0) / (divisions or 1.0)
                    except ValueError:
                        dur = 0.0
                    cursor = max(0.0, cursor - dur)
                elif child.tag == "forward":
                    try:
                        dur = float(child.findtext("duration") or 0) / (divisions or 1.0)
                    except ValueError:
                        dur = 0.0
                    cursor += dur
                elif child.tag == "note":
                    is_chord = child.find("chord") is not None
                    onset = last_onset if is_chord else cursor
                    if not is_chord:
                        last_onset = cursor
                        if child.find("grace") is None:
                            try:
                                dur = float(child.findtext("duration") or 0) / (divisions or 1.0)
                            except ValueError:
                                dur = 0.0
                            cursor += dur
                    parts = _note_pitch_parts(child)
                    if parts is None:
                        continue
                    staff_key = (child.findtext("staff") or "1").strip() or "1"
                    clef_info = clefs.get(staff_key)
                    if clef_info is None:
                        continue
                    sign, line, oct_change = clef_info
                    step, alter, octave = parts
                    anchor = _CLEF_ANCHOR_DIATONIC[sign] + 7 * oct_change
                    bottom_line = anchor - 2 * (line - 1)
                    top_line = bottom_line + 8
                    diatonic = octave * 7 + _STEP_DIATONIC[step] + sum(
                        active_shifts.get(staff_key, {}).values()
                    )
                    if diatonic > top_line:
                        ledgers = (diatonic - top_line) // 2
                        side = "above"
                    elif diatonic < bottom_line:
                        ledgers = (bottom_line - diatonic) // 2
                        side = "below"
                    else:
                        ledgers = 0
                        side = ""
                    if ledgers > EXTREME_LEDGER_LINES:
                        out.append(
                            Violation(
                                "extreme-ledger-lines",
                                number,
                                _prefix(
                                    doc,
                                    part_id,
                                    f"staff {staff_key} beat {onset:g}: "
                                    f"{_format_pitch_name(step, alter, octave)} is {ledgers} "
                                    f"ledger lines {side} the staff ({sign}{line})",
                                ),
                            )
                        )
    return out


VERIFIERS = (
    duplicate_ties,
    redundant_time_signatures,
    hidden_rests,
    chord_semantics,
    measure_lengths,
    part_measure_alignment,
    chord_member_mismatches,
    tuplet_structure,
    direction_conflicts,
    duplicate_dynamics,
    degenerate_octave_shifts,
    tempo_words_as_text,
    unsupported_octave_shifts,
    octave_shift_numbers_out_of_range,
)


def ottava_with_transposing_clef(doc: Document, ctx: Context) -> list[Violation]:
    """Advisory: an octave bracket starts under a clef that already carries the same 8.

    A ``G8va`` clef (``clef-octave-change=1``) and an ``8va`` bracket both mean "sound one
    octave higher"; the same is true for ``F8vb`` and ``8vb``.  Seeing both at once is
    unusual enough to be a reading error -- the printed 8 may belong to the clef, not to a
    bracket.  This check is deliberately non-blocking: a score can legitimately combine
    them, and only the reviewer can decide from the page.
    """
    out: list[Violation] = []
    for part_id, part in doc.iter_parts():
        clefs: dict[str, tuple[str, int]] = {}
        for number, measure in enumerate(doc.part_measures(part), start=1):
            for child in measure:
                if child.tag == "attributes":
                    for clef in child.findall("clef"):
                        staff = (clef.get("number") or "1").strip() or "1"
                        sign = (clef.findtext("sign") or "").strip().upper()
                        try:
                            change = int((clef.findtext("clef-octave-change") or "0").strip())
                        except ValueError:
                            change = 0
                        clefs[staff] = (sign, change)
                    continue
                if child.tag != "direction":
                    continue
                staff = (child.findtext("staff") or "1").strip() or "1"
                sign, change = clefs.get(staff, ("", 0))
                for shift in child.findall("direction-type/octave-shift"):
                    kind = (shift.get("type") or "").strip().lower()
                    if kind not in ("up", "down"):
                        continue
                    same_direction = (change > 0 and kind == "down") or (change < 0 and kind == "up")
                    if not same_direction:
                        continue
                    size = (shift.get("size") or "8").strip() or "8"
                    bracket = f"{size}va" if kind == "down" else f"{size}vb"
                    out.append(
                        Violation(
                            "ottava-with-transposing-clef",
                            number,
                            _prefix(
                                doc,
                                part_id,
                                f"staff {staff}: {bracket} starts while {sign} clef has "
                                f"clef-octave-change {change:+d}; the printed 8 may belong to the clef",
                            ),
                        )
                    )
    return out


#: Read-only checks that cannot decide on their own and therefore never fail a run; the CLI
#: writes their findings into the report's ``analysis`` section for the reviewer.
ADVISORY_VERIFIERS = (
    line_words_without_span,
    extreme_chord_spans,
    extreme_ledger_lines,
    tie_tied_mismatch,
    ottava_with_transposing_clef,
)
