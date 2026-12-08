"""Beamed triplet normalization hook (including cross-staff 2+1 triplets)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

import numpy as np

from .fast_runs import _token_quarter_beats
from .geometry import (
    active_bar_beats,
    active_clef,
    clef_step_offset,
    count_beam_bars,
    has_stem_to_beam,
    measure_number_for,
)


@dataclass(frozen=True)
class IncompleteTripletSpec:
    """A 2-note triplet whose missing third slot needs an explicit triplet rest + brackets."""

    measure_number: int
    staff_in_part: int
    beat_start: float


def _pick_free_voice(
    rd: Any,
    other_notes: list[Any],
    staff: int,
    span0: float,
    span1: float,
) -> int:
    busy_v1 = False
    for s in other_notes:
        if s.staff != staff:
            continue
        on = rd.tok[s.i].get("onset")
        if on is None:
            continue
        dur = _token_quarter_beats(rd.tok[s.i])
        try:
            voice_num = int((rd.tok[s.i].get("voice") or {}).get("v") or 1)
        except (TypeError, ValueError):
            voice_num = 1
        if voice_num == 1 and float(on) < span1 - 1e-6 and float(on) + dur > span0 + 1e-6:
            busy_v1 = True
            break
    return 2 if busy_v1 else 1


_BEAM_TRIPLET_PARAMS: dict[int, tuple[str, float, float]] = {
    1: ("note_eighth", 1.0, 1.0 / 3.0),
    2: ("note_16th", 0.5, 1.0 / 6.0),
    3: ("note_32nd", 0.25, 1.0 / 12.0),
}


def _already_clean_triplet(rd: Any, clusters: list[list[Any]], note_cls: str, step: float) -> bool:
    if len(clusters) not in (3, 6):
        return False
    staves = {s.staff for cl in clusters for s in cl}
    if len(staves) != 1:
        return False
    voices = {
        int((rd.tok[s.i].get("voice") or {}).get("v") or 1)
        for cl in clusters
        for s in cl
    }
    if len(voices) != 1:
        return False
    onsets = [rd.tok[cl[0].i].get("onset") for cl in clusters]
    if any(o is None for o in onsets):
        return False
    for cl in clusters:
        for s in cl:
            rec = rd.tok[s.i]
            if (rec.get("cls") or {}).get("v") != note_cls:
                return False
            if (rec.get("tup") or {}).get("v") != "3/2":
                return False
    return all(
        abs((float(onsets[idx + 1]) - float(onsets[idx])) - step) < 0.02
        for idx in range(len(onsets) - 1)
    )


def normalize_beamed_triplets(rd: Any, image: Any) -> list[IncompleteTripletSpec]:
    """Repair broken 1-, 2-, or 3-bar beamed triplets paired with a ``tupletNum``."""
    if image is None or getattr(rd, "layout", None) is None or getattr(rd, "tok", None) is None:
        return []
    gray = np.asarray(image.convert("L") if hasattr(image, "convert") else image)
    if gray.ndim != 2:
        return []
    lay = rd.layout
    sys_of_staff = {
        st_i: sy_i
        for sy_i, sy in enumerate(lay.systems)
        for st_i in getattr(sy, "staves", ())
    }
    tuplet_nums = [s for s in lay.syms if s.cls == "tupletNum"]
    if not tuplet_nums:
        return []

    incomplete_specs: list[IncompleteTripletSpec] = []
    for b in lay.syms:
        if b.cls != "beam" or b.staff < 0 or b.bar < 0:
            continue
        sp = float(lay.staves[b.staff].sp)
        beam_bars = count_beam_bars(gray, b.box, sp)
        if beam_bars not in _BEAM_TRIPLET_PARAMS:
            continue
        note_cls, base_span, step = _BEAM_TRIPLET_PARAMS[beam_bars]
        bsys = sys_of_staff.get(b.staff, -1)
        if bsys < 0:
            continue
        bx0, by0, bx1, by1 = b.box
        beam_cy = 0.5 * (by0 + by1)
        has_num = any(
            sys_of_staff.get(t.staff, -2) == bsys
            and t.bar == b.bar
            and bx0 - sp <= t.cx <= bx1 + sp
            and abs(t.cy - beam_cy) <= 3.5 * sp
            for t in tuplet_nums
        )
        if not has_num:
            continue

        sys_staves = set(lay.systems[bsys].staves)
        attached = [
            s
            for s in lay.syms
            if s.fam == "note"
            and s.cls not in ("note_whole", "note_half")
            and s.staff in sys_staves
            and s.bar == b.bar
            and s.i in rd.tok
            and bx0 - 0.8 * sp <= s.cx <= bx1 + 0.8 * sp
            and has_stem_to_beam(gray, s.box, b.box, sp)
        ]
        if len(attached) < 2:
            continue
        attached.sort(key=lambda s: s.cx)
        clusters: list[list[Any]] = []
        for s in attached:
            if clusters and abs(s.cx - clusters[-1][-1].cx) < 0.55 * sp:
                clusters[-1].append(s)
            else:
                clusters.append([s])
        allowed_counts = (2, 3) if beam_bars == 1 else (3, 6)
        if len(clusters) not in allowed_counts:
            continue

        if not any(((rd.tok[s.i].get("tup") or {}).get("v") or "") == "3/2" for s in attached):
            continue

        if len(clusters) in (3, 6) and _already_clean_triplet(rd, clusters, note_cls, step):
            continue

        bar_beats = active_bar_beats(rd, b.staff, b.bar)
        raw_onsets = [
            float(rd.tok[cl[0].i]["onset"])
            for cl in clusters
            if rd.tok[cl[0].i].get("onset") is not None
        ]
        if not raw_onsets:
            continue
        raw_min = min(raw_onsets)
        group_span = base_span * (2.0 if len(clusters) == 6 else 1.0)
        if beam_bars == 1:
            floor_int = float(int(raw_min))
            if 0.25 <= raw_min - floor_int <= 0.42 and max(raw_onsets) < floor_int + 1.05:
                t_beat = floor_int
            else:
                nearest_int = float(int(round(raw_min)))
                if abs(raw_min - nearest_int) <= 0.2:
                    t_beat = nearest_int
                else:
                    t_beat = round(raw_min * 2.0) / 2.0
        else:
            t_beat = round(raw_min / group_span) * group_span
        t_beat = max(0.0, min(t_beat, max(0.0, bar_beats - group_span)))

        if len(clusters) in (3, 6):
            slot_indices = list(range(len(clusters)))
        else:
            s0_on = rd.tok[clusters[0][0].i].get("onset")
            s1_on = rd.tok[clusters[1][0].i].get("onset")
            if s0_on is None or s1_on is None:
                continue
            i0 = max(0, min(2, int(round((float(s0_on) - t_beat) * 3.0))))
            i1 = max(0, min(2, int(round((float(s1_on) - t_beat) * 3.0))))
            if i1 <= i0:
                continue
            slot_indices = [i0, i1]

        staff_counts = Counter(cl[0].staff for cl in clusters)
        target_staff = staff_counts.most_common(1)[0][0]

        if len(staff_counts) > 1:
            if len(clusters) != 3 or staff_counts[target_staff] < 2:
                continue
            to_clef = active_clef(rd, target_staff, b.bar, clusters[0][0].cx)
            migrations: list[tuple[Any, int]] = []
            can_migrate = True
            for cl in clusters:
                for s in cl:
                    if s.staff == target_staff:
                        continue
                    from_clef = active_clef(rd, s.staff, b.bar, s.cx)
                    delta = clef_step_offset(from_clef, to_clef)
                    pos_rec = rd.tok[s.i].get("pos")
                    if delta is None or not isinstance(pos_rec, dict) or pos_rec.get("v") is None:
                        can_migrate = False
                        break
                    try:
                        new_pos = int(pos_rec["v"]) + delta
                    except (TypeError, ValueError):
                        can_migrate = False
                        break
                    if abs(new_pos) > 10:
                        can_migrate = False
                        break
                    migrations.append((s, new_pos))
                if not can_migrate:
                    break
            if not can_migrate:
                continue
            for s, new_pos in migrations:
                s.staff = target_staff
                rd.tok[s.i]["pos"] = {**rd.tok[s.i]["pos"], "v": new_pos}

        attached_ids = {s.i for s in attached}
        other_notes = [
            s
            for s in lay.syms
            if s.fam == "note"
            and s.staff == target_staff
            and s.bar == b.bar
            and s.i not in attached_ids
            and s.i in rd.tok
            and ((rd.tok[s.i].get("grace") or {}).get("v") or "none") == "none"
        ]
        if len(clusters) == 2:
            # A complete 3-note triplet whose outer stem missed the beam bbox already has a 3/2
            # note (or another note under/adjacent to the beam) on the same beat; leave it intact.
            already_complete = False
            for s in other_notes:
                on = rd.tok[s.i].get("onset")
                if on is None:
                    continue
                on_f = float(on)
                if t_beat - 0.05 <= on_f < t_beat + group_span - 0.05:
                    tup_v = (rd.tok[s.i].get("tup") or {}).get("v") or "none"
                    if tup_v == "3/2" or (bx0 - 2.5 * sp <= s.cx <= bx1 + 2.5 * sp):
                        already_complete = True
                        break
            if already_complete:
                continue
        voice_num = _pick_free_voice(rd, other_notes, target_staff, t_beat, t_beat + group_span)

        for cl, slot in zip(clusters, slot_indices):
            onset_val = round(t_beat + slot * step, 4)
            cl.sort(key=lambda s: s.cy)
            for j, s in enumerate(cl):
                tok = rd.tok[s.i]
                tok["cls"] = {**(tok.get("cls") or {}), "v": note_cls, "p": 0.99}
                tok["grace"] = {**(tok.get("grace") or {}), "v": "none", "p": 0.99}
                tok["tup"] = {**(tok.get("tup") or {}), "v": "3/2", "p": 0.99}
                if isinstance(tok.get("dots"), dict):
                    tok["dots"] = {**tok["dots"], "v": 0, "p": 0.99}
                if isinstance(tok.get("voice"), dict):
                    tok["voice"] = {**tok["voice"], "v": voice_num, "p": 0.99}
                tok["onset"] = onset_val
                tok["onset_p"] = 0.99
                tok["chord"] = 0.0 if j == 0 else 1.0
                tok.pop("onset_beat_p", None)
                tok.pop("onset_frac_p", None)
                tok.pop("tup_p", None)

        if len(clusters) == 2 and beam_bars == 1:
            loc = measure_number_for(lay, target_staff, b.bar)
            if loc is not None:
                incomplete_specs.append(
                    IncompleteTripletSpec(
                        measure_number=loc[0],
                        staff_in_part=loc[1],
                        beat_start=t_beat,
                    )
                )
    return incomplete_specs


def _ensure_tuplet_mark(note: ElementTree.Element, kind: str) -> None:
    notations = note.find("notations")
    if notations is None:
        notations = ElementTree.SubElement(note, "notations")
    if not any(t.get("type") == kind for t in notations.findall("tuplet")):
        ElementTree.SubElement(notations, "tuplet", {"type": kind})


def apply_incomplete_triplet_xml(
    xml_text: str, specs: list[IncompleteTripletSpec]
) -> str:
    """Replace 1/3-beat ``<forward>`` gaps inside incomplete 2-note triplets with triplet rests."""
    if not specs:
        return xml_text
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return xml_text

    by_measure: dict[int, list[IncompleteTripletSpec]] = {}
    for spec in specs:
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
            m_specs = by_measure.get(idx)
            if not m_specs:
                continue
            third_ticks_f = divisions / 3.0
            third_ticks = int(round(third_ticks_f))
            if third_ticks <= 0 or abs(third_ticks_f - third_ticks) > 1e-6:
                continue
            for spec in m_specs:
                staff_s = str(spec.staff_in_part)
                # Walk measure children tracking beat cursor to locate [beat_start, beat_start + 1).
                cursor = 0
                prev_onset = 0
                children = list(measure)
                window_items: list[tuple[int, ElementTree.Element, float, int]] = []
                for ci, ch in enumerate(children):
                    if ch.tag in ("backup", "forward"):
                        txt = ch.findtext("duration")
                        if txt and txt.strip().isdigit():
                            val = int(txt)
                            if ch.tag == "forward":
                                on_beats = cursor / divisions
                                if spec.beat_start - 0.02 <= on_beats < spec.beat_start + 1.0 - 0.02:
                                    window_items.append((ci, ch, on_beats, val))
                                cursor += val
                            else:
                                cursor -= val
                        continue
                    if ch.tag != "note":
                        continue
                    txt = ch.findtext("duration")
                    if not txt or not txt.strip().isdigit():
                        continue
                    dur = int(txt)
                    is_ch = ch.find("chord") is not None
                    onset = prev_onset if is_ch else cursor
                    if not is_ch:
                        prev_onset = onset
                        cursor += dur
                    if (ch.findtext("staff") or "1") != staff_s:
                        continue
                    on_beats = onset / divisions
                    if spec.beat_start - 0.02 <= on_beats < spec.beat_start + 1.0 - 0.02:
                        if not is_ch:
                            window_items.append((ci, ch, on_beats, dur))

                # Expect: note (1/3), forward (1/3), note (1/3) consecutively in the same voice.
                for wi in range(len(window_items) - 2):
                    _, first_el, _, d0 = window_items[wi]
                    _, mid_el, _, d1 = window_items[wi + 1]
                    _, last_el, _, d2 = window_items[wi + 2]
                    if (
                        first_el.tag == "note"
                        and mid_el.tag == "forward"
                        and last_el.tag == "note"
                        and d0 == third_ticks
                        and d1 == third_ticks
                        and d2 == third_ticks
                        and first_el.findtext("voice") == last_el.findtext("voice")
                    ):
                        voice = first_el.findtext("voice") or "1"
                        rest_el = ElementTree.Element("note")
                        ElementTree.SubElement(rest_el, "rest")
                        ElementTree.SubElement(rest_el, "duration").text = str(third_ticks)
                        ElementTree.SubElement(rest_el, "voice").text = voice
                        ElementTree.SubElement(rest_el, "type").text = "eighth"
                        tm = ElementTree.SubElement(rest_el, "time-modification")
                        ElementTree.SubElement(tm, "actual-notes").text = "3"
                        ElementTree.SubElement(tm, "normal-notes").text = "2"
                        ElementTree.SubElement(rest_el, "staff").text = staff_s
                        pos_idx = list(measure).index(mid_el)
                        measure.remove(mid_el)
                        measure.insert(pos_idx, rest_el)
                        _ensure_tuplet_mark(first_el, "start")
                        _ensure_tuplet_mark(last_el, "stop")
                        changed = True
                        break

    if not changed:
        return xml_text
    header = ""
    if xml_text.lstrip().startswith("<?xml"):
        end_decl = xml_text.find("?>")
        if end_decl != -1:
            header = xml_text[: end_decl + 2] + "\n"
    return header + ElementTree.tostring(root, encoding="unicode")
