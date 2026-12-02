"""Two-note fingered tremolo normalization and MusicXML 4.0 upgrade hook."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

import numpy as np

from .fast_runs import _token_quarter_beats
from .geometry import (
    active_bar_beats,
    count_beam_bars,
    has_adjacent_dot,
    is_hollow_notehead,
    measure_number_for,
)


@dataclass(frozen=True)
class TremoloSpec:
    """One normalized two-note tremolo pair to upgrade in emitted MusicXML."""

    measure_number: int
    staff_in_part: int
    onset_start: float
    onset_stop: float
    half_beats: float
    printed_type: str
    printed_dots: int
    bars: int


def _cluster_notes(notes: list[Any], sp: float) -> list[list[Any]]:
    ordered = sorted(notes, key=lambda s: s.cx)
    clusters: list[list[Any]] = []
    for s in ordered:
        if clusters and abs(s.cx - clusters[-1][-1].cx) < 0.55 * sp:
            clusters[-1].append(s)
        else:
            clusters.append([s])
    return clusters


def normalize_two_note_tremolos(rd: Any, image: Any) -> list[TremoloSpec]:
    """Normalize 2-note >=3-bar fingered tremolos on ``rd`` and return specs for XML upgrade."""
    if image is None or getattr(rd, "layout", None) is None or getattr(rd, "tok", None) is None:
        return []
    gray = np.asarray(image.convert("L") if hasattr(image, "convert") else image)
    if gray.ndim != 2:
        return []
    lay = rd.layout
    specs: list[TremoloSpec] = []

    for b in lay.syms:
        if b.cls != "beam" or b.staff < 0 or b.bar < 0:
            continue
        sp = float(lay.staves[b.staff].sp)
        bars = count_beam_bars(gray, b.box, sp)
        if bars < 3:
            continue
        bx0, _, bx1, _ = b.box
        near_notes = [
            s
            for s in lay.syms
            if s.fam == "note"
            and s.staff == b.staff
            and s.bar == b.bar
            and s.i in rd.tok
            and bx0 - 0.7 * sp <= s.cx <= bx1 + 1.5 * sp
        ]
        clusters = _cluster_notes(near_notes, sp)
        if len(clusters) != 2:
            continue
        left_cl, right_cl = clusters
        left_hollow = all(
            s.cls == "note_half" or is_hollow_notehead(gray, s.box) for s in left_cl
        )
        right_hollow = all(
            s.cls == "note_half" or is_hollow_notehead(gray, s.box) for s in right_cl
        )
        left_dot = any(
            has_adjacent_dot(lay.syms, s, sp)
            or int((rd.tok[s.i].get("dots") or {}).get("v") or 0) == 1
            for s in left_cl
        )
        right_dot = any(
            has_adjacent_dot(lay.syms, s, sp)
            or int((rd.tok[s.i].get("dots") or {}).get("v") or 0) == 1
            for s in right_cl
        )

        if left_hollow and right_hollow:
            if left_dot and right_dot:
                total_beats = 3.0
                half_cls, half_dots = "note_quarter", 1
                printed_type, printed_dots = "half", 1
            else:
                total_beats = 2.0
                half_cls, half_dots = "note_quarter", 0
                printed_type, printed_dots = "half", 0
        elif (
            not left_hollow
            and not right_hollow
            and left_dot
            and right_dot
            and (bx1 - bx0) >= 1.8 * sp
        ):
            total_beats = 1.5
            half_cls, half_dots = "note_eighth", 1
            printed_type, printed_dots = "quarter", 1
        else:
            continue

        bar_beats = active_bar_beats(rd, b.staff, b.bar)
        if total_beats > bar_beats + 1e-6:
            continue

        trem_ids = {s.i for cl in clusters for s in cl}
        x_left = left_cl[0].cx
        other_notes = [
            s
            for s in lay.syms
            if s.fam == "note"
            and s.staff == b.staff
            and s.bar == b.bar
            and s.i not in trem_ids
            and s.i in rd.tok
            and ((rd.tok[s.i].get("grace") or {}).get("v") or "none") == "none"
        ]
        raw_left_onset = rd.tok[left_cl[0].i].get("onset")
        before = [
            s
            for s in other_notes
            if s.cx < x_left - 0.5 * sp
            and (
                raw_left_onset is None
                or rd.tok[s.i].get("onset") is None
                or float(rd.tok[s.i]["onset"]) + _token_quarter_beats(rd.tok[s.i])
                <= bar_beats - total_beats + 1e-6
            )
        ]
        if before:
            ends = [
                float(rd.tok[s.i]["onset"]) + _token_quarter_beats(rd.tok[s.i])
                for s in before
                if rd.tok[s.i].get("onset") is not None
            ]
            max_end = max(ends) if ends else 0.0
            ceil_beat = float(math.ceil(max_end - 1e-6))
            if ceil_beat + total_beats <= bar_beats + 1e-6:
                t_start = ceil_beat
            else:
                t_start = round(max_end * 4.0) / 4.0
        else:
            t_start = 0.0

        if t_start + total_beats > bar_beats + 1e-6:
            continue

        half_beats = total_beats / 2.0
        onset_start = round(t_start, 4)
        onset_stop = round(t_start + half_beats, 4)

        busy_v1 = False
        for s in other_notes:
            on = rd.tok[s.i].get("onset")
            if on is None:
                continue
            dur = _token_quarter_beats(rd.tok[s.i])
            try:
                v_num = int((rd.tok[s.i].get("voice") or {}).get("v") or 1)
            except (TypeError, ValueError):
                v_num = 1
            if v_num == 1 and float(on) < onset_start + total_beats - 1e-6 and float(on) + dur > onset_start + 1e-6:
                busy_v1 = True
                break
        voice_num = 2 if busy_v1 else 1

        for cl, onset_val in ((left_cl, onset_start), (right_cl, onset_stop)):
            cl.sort(key=lambda s: s.cy)
            for j, s in enumerate(cl):
                tok = rd.tok[s.i]
                tok["cls"] = {**(tok.get("cls") or {}), "v": half_cls, "p": 0.99}
                tok["grace"] = {**(tok.get("grace") or {}), "v": "none", "p": 0.99}
                tok["tup"] = {**(tok.get("tup") or {}), "v": "none", "p": 0.99}
                if isinstance(tok.get("dots"), dict):
                    tok["dots"] = {**tok["dots"], "v": half_dots, "p": 0.99}
                if isinstance(tok.get("voice"), dict):
                    tok["voice"] = {**tok["voice"], "v": voice_num, "p": 0.99}
                tok["onset"] = onset_val
                tok["onset_p"] = 0.99
                tok["chord"] = 0.0 if j == 0 else 1.0
                tok.pop("onset_beat_p", None)
                tok.pop("onset_frac_p", None)
                tok.pop("tup_p", None)

        loc = measure_number_for(lay, b.staff, b.bar)
        if loc is not None:
            specs.append(
                TremoloSpec(
                    measure_number=loc[0],
                    staff_in_part=loc[1],
                    onset_start=onset_start,
                    onset_stop=onset_stop,
                    half_beats=half_beats,
                    printed_type=printed_type,
                    printed_dots=printed_dots,
                    bars=bars,
                )
            )
    return specs


_REST_TABLE: tuple[tuple[float, str, int], ...] = (
    (4.0, "whole", 0),
    (3.0, "half", 1),
    (2.0, "half", 0),
    (1.5, "quarter", 1),
    (1.0, "quarter", 0),
    (0.75, "eighth", 1),
    (0.5, "eighth", 0),
    (0.375, "16th", 1),
    (0.25, "16th", 0),
    (0.1875, "32nd", 1),
    (0.125, "32nd", 0),
    (0.0625, "64th", 0),
)


def split_duration_to_rests(
    dur_ticks: int, divisions: float, *, voice: str, staff: str
) -> list[ElementTree.Element] | None:
    """Decompose ``dur_ticks`` into exact legal MusicXML ``<rest>`` elements, or ``None``."""
    remaining = dur_ticks
    out: list[ElementTree.Element] = []
    for beats, type_name, dots in _REST_TABLE:
        part_ticks_f = beats * divisions
        part_ticks = int(round(part_ticks_f))
        if part_ticks <= 0 or abs(part_ticks_f - part_ticks) > 1e-6:
            continue
        while remaining >= part_ticks:
            el = ElementTree.Element("note")
            ElementTree.SubElement(el, "rest")
            ElementTree.SubElement(el, "duration").text = str(part_ticks)
            ElementTree.SubElement(el, "voice").text = voice
            ElementTree.SubElement(el, "type").text = type_name
            for _ in range(dots):
                ElementTree.SubElement(el, "dot")
            ElementTree.SubElement(el, "staff").text = staff
            out.append(el)
            remaining -= part_ticks
    if remaining != 0 or not out:
        return None
    return out


def _replace_leading_forward(
    measure: ElementTree.Element, target_note: ElementTree.Element, divisions: float
) -> None:
    children = list(measure)
    try:
        idx = children.index(target_note)
    except ValueError:
        return
    if idx <= 0 or children[idx - 1].tag != "forward":
        return
    fwd = children[idx - 1]
    dur_text = fwd.findtext("duration")
    if not dur_text or not dur_text.strip().isdigit():
        return
    voice = target_note.findtext("voice") or "1"
    staff = target_note.findtext("staff") or "1"
    rests = split_duration_to_rests(int(dur_text), divisions, voice=voice, staff=staff)
    if not rests:
        return
    measure.remove(fwd)
    insert_idx = idx - 1
    for rest in rests:
        measure.insert(insert_idx, rest)
        insert_idx += 1


def _upgrade_note_to_tremolo(
    note: ElementTree.Element,
    *,
    printed_type: str,
    printed_dots: int,
    kind: str,
    bars: int,
    is_chord_member: bool,
) -> None:
    type_el = note.find("type")
    if type_el is None:
        type_el = ElementTree.SubElement(note, "type")
    type_el.text = printed_type

    for dot in list(note.findall("dot")):
        note.remove(dot)
    insert_at = list(note).index(type_el) + 1
    for _ in range(printed_dots):
        note.insert(insert_at, ElementTree.Element("dot"))
        insert_at += 1

    for beam in list(note.findall("beam")):
        note.remove(beam)

    if note.find("time-modification") is None:
        tm = ElementTree.Element("time-modification")
        ElementTree.SubElement(tm, "actual-notes").text = "2"
        ElementTree.SubElement(tm, "normal-notes").text = "1"
        acc = note.find("accidental")
        pos = list(note).index(acc) + 1 if acc is not None else insert_at
        note.insert(pos, tm)

    if not is_chord_member:
        notations = note.find("notations")
        if notations is None:
            notations = ElementTree.SubElement(note, "notations")
        ornaments = notations.find("ornaments")
        if ornaments is None:
            ornaments = ElementTree.SubElement(notations, "ornaments")
        for existing in list(ornaments.findall("tremolo")):
            ornaments.remove(existing)
        trem = ElementTree.SubElement(ornaments, "tremolo", {"type": kind})
        trem.text = str(bars)


def _measure_note_onsets(
    measure: ElementTree.Element, divisions: float
) -> list[tuple[ElementTree.Element, str, float, float, bool]]:
    cursor = 0
    prev_onset = 0
    out: list[tuple[ElementTree.Element, str, float, float, bool]] = []
    for child in measure:
        if child.tag in ("backup", "forward"):
            txt = child.findtext("duration")
            if txt and txt.strip().isdigit():
                val = int(txt)
                cursor += -val if child.tag == "backup" else val
            continue
        if child.tag != "note":
            continue
        txt = child.findtext("duration")
        if not txt or not txt.strip().isdigit():
            continue
        dur = int(txt)
        is_chord = child.find("chord") is not None
        onset = prev_onset if is_chord else cursor
        if not is_chord:
            prev_onset = onset
            cursor += dur
        if child.find("rest") is not None:
            continue
        staff = child.findtext("staff") or "1"
        out.append((child, staff, onset / divisions, dur / divisions, is_chord))
    return out


def apply_tremolo_xml(xml_text: str, tremolos: list[TremoloSpec]) -> str:
    """Upgrade recorded two-note tremolo pairs in emitted MusicXML text."""
    if not tremolos:
        return xml_text
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return xml_text

    by_measure: dict[int, list[TremoloSpec]] = {}
    for spec in tremolos:
        by_measure.setdefault(spec.measure_number, []).append(spec)

    changed = False
    for part in root.findall("part"):
        divisions = 1.0
        for idx, measure in enumerate(part.findall("measure"), start=1):
            div_text = measure.findtext("attributes/divisions")
            if div_text:
                try:
                    val = float(div_text)
                    if val > 0:
                        divisions = val
                except ValueError:
                    pass
            specs = by_measure.get(idx)
            if not specs:
                continue
            notes = _measure_note_onsets(measure, divisions)
            for spec in specs:
                staff_s = str(spec.staff_in_part)
                starts = [
                    (el, is_ch)
                    for el, st, on, dur, is_ch in notes
                    if st == staff_s
                    and abs(on - spec.onset_start) < 0.02
                    and abs(dur - spec.half_beats) < 0.02
                ]
                stops = [
                    (el, is_ch)
                    for el, st, on, dur, is_ch in notes
                    if st == staff_s
                    and abs(on - spec.onset_stop) < 0.02
                    and abs(dur - spec.half_beats) < 0.02
                ]
                if not starts or not stops:
                    continue
                for el, is_ch in starts:
                    if not is_ch:
                        _replace_leading_forward(measure, el, divisions)
                    _upgrade_note_to_tremolo(
                        el,
                        printed_type=spec.printed_type,
                        printed_dots=spec.printed_dots,
                        kind="start",
                        bars=spec.bars,
                        is_chord_member=is_ch,
                    )
                for el, is_ch in stops:
                    _upgrade_note_to_tremolo(
                        el,
                        printed_type=spec.printed_type,
                        printed_dots=spec.printed_dots,
                        kind="stop",
                        bars=spec.bars,
                        is_chord_member=is_ch,
                    )
                changed = True

    if not changed:
        return xml_text
    header = ""
    if xml_text.lstrip().startswith("<?xml"):
        end_decl = xml_text.find("?>")
        if end_decl != -1:
            header = xml_text[: end_decl + 2] + "\n"
    return header + ElementTree.tostring(root, encoding="unicode")
