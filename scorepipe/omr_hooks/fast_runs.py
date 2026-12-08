"""Multi-bar (3+) rapid beamed run normalization hook (post ``read_revised``)."""

from __future__ import annotations

from typing import Any

import numpy as np

from ..core.note_values import dot_multiplier
from .geometry import (
    active_bar_beats,
    count_beam_bars,
    has_stem_to_beam,
    measure_number_for,
    staff_band,
)

BEAMED_NOTE_CLASSES = frozenset({"note_eighth", "note_16th", "note_32nd", "note_64th"})

NOTE_QUARTER_BEATS: dict[str, float] = {
    "note_whole": 4.0,
    "note_half": 2.0,
    "note_quarter": 1.0,
    "note_eighth": 0.5,
    "note_16th": 0.25,
    "note_32nd": 0.125,
    "note_64th": 0.0625,
}

RUN_DURATION_CANDIDATES: tuple[tuple[str, float], ...] = (
    ("note_32nd", 0.125),
    ("note_64th", 0.0625),
)


def _token_quarter_beats(tok: dict[str, Any]) -> float:
    cls_val = (tok.get("cls") or {}).get("v") or ""
    base = NOTE_QUARTER_BEATS.get(cls_val, 0.5)
    try:
        dots = int((tok.get("dots") or {}).get("v") or 0)
    except (TypeError, ValueError):
        dots = 0
    return base * float(dot_multiplier(dots))


def pick_run_duration(
    cluster_count: int, bars: int, avail_beats: float
) -> tuple[str, float] | None:
    """Choose the largest standard fast-note duration that fits ``cluster_count`` in ``avail_beats``."""
    if cluster_count <= 0 or bars < 3 or avail_beats <= 0:
        return None
    nominal = 0.5 / (2 ** (bars - 1))
    for cls_name, step in RUN_DURATION_CANDIDATES:
        if step <= nominal + 1e-9 and cluster_count * step <= avail_beats + 1e-9:
            return cls_name, step
    return None


def normalize_fast_beamed_runs(
    rd: Any, image: Any, *, touched_measures: set[int] | None = None
) -> int:
    """Normalize multi-bar (3+) beamed runs on ``rd`` in place; return count of normalized runs."""
    if image is None or getattr(rd, "layout", None) is None or getattr(rd, "tok", None) is None:
        return 0
    gray = np.asarray(image.convert("L") if hasattr(image, "convert") else image)
    if gray.ndim != 2:
        return 0
    lay = rd.layout
    sys_of_staff = {
        st_i: sy_i
        for sy_i, sy in enumerate(lay.systems)
        for st_i in getattr(sy, "staves", ())
    }
    normalized = 0
    for b in lay.syms:
        if b.cls != "beam" or b.staff < 0 or b.bar < 0:
            continue
        sp = float(lay.staves[b.staff].sp)
        bars = count_beam_bars(gray, b.box, sp)
        if bars < 3:
            continue
        bsys = sys_of_staff.get(b.staff, -1)
        if bsys < 0:
            continue
        sys_staves = set(lay.systems[bsys].staves)
        bx0, _, bx1, _ = b.box
        other_staff_beams: dict[int, list[tuple[float, float]]] = {}
        for ob in lay.syms:
            if (
                ob.cls == "beam"
                and ob.i != b.i
                and ob.staff in sys_staves
                and ob.staff != b.staff
                and ob.bar == b.bar
            ):
                other_staff_beams.setdefault(ob.staff, []).append((ob.box[0], ob.box[2]))
        attached = [
            s
            for s in lay.syms
            if s.fam == "note"
            and s.cls in BEAMED_NOTE_CLASSES
            and s.staff in sys_staves
            and s.bar == b.bar
            and s.i in rd.tok
            and bx0 - 0.8 * sp <= s.cx <= bx1 + 0.8 * sp
            and not (
                s.staff != b.staff
                and any(
                    obx0 - 0.5 * sp <= s.cx <= obx1 + 0.5 * sp
                    for obx0, obx1 in other_staff_beams.get(s.staff, ())
                )
            )
            and has_stem_to_beam(gray, s.box, b.box, sp)
        ]
        if len(attached) < 5:
            continue
        # Reject parallel two-hand passages where another staff plays simultaneously at the same x-columns.
        own_xs = [s.cx for s in attached if s.staff == b.staff]
        other_xs = [s.cx for s in attached if s.staff != b.staff]
        if own_xs and other_xs:
            simul_pairs = sum(
                1 for ox in other_xs if any(abs(ox - x) < 0.85 * sp for x in own_xs)
            )
            if simul_pairs >= 2:
                continue
        attached.sort(key=lambda s: s.cx)
        clusters: list[list[Any]] = []
        for s in attached:
            if clusters:
                prev = clusters[-1][-1]
                dx = abs(s.cx - prev.cx)
                same_chord = False
                if dx < 0.55 * sp:
                    same_chord = True
                elif dx < 1.35 * sp and s.staff == prev.staff:
                    on_a = rd.tok[prev.i].get("onset")
                    on_b = rd.tok[s.i].get("onset")
                    if (
                        on_a is not None
                        and on_b is not None
                        and abs(float(on_a) - float(on_b)) < 1e-4
                        and (
                            float(rd.tok[prev.i].get("chord") or 0.0) >= 0.5
                            or float(rd.tok[s.i].get("chord") or 0.0) >= 0.5
                        )
                    ):
                        same_chord = True
                if same_chord:
                    clusters[-1].append(s)
                    continue
            clusters.append([s])
        if len(clusters) < 5:
            continue

        # Do not collapse tuplet passages (e.g. 6/7/13-note fioriture) into binary 32nd/64th runs.
        tup_notes = sum(
            1
            for s in attached
            if ((rd.tok[s.i].get("tup") or {}).get("v") or "none") != "none"
        )
        if tup_notes >= 2 and tup_notes * 3 >= len(attached):
            continue
        beam_cy = 0.5 * (b.box[1] + b.box[3])
        if any(
            s.cls.startswith("tuplet_")
            and s.staff in sys_staves
            and s.bar == b.bar
            and bx0 - 0.5 * sp <= s.cx <= bx1 + 0.5 * sp
            and abs(s.cy - beam_cy) <= 3.5 * sp
            for s in lay.syms
        ):
            continue

        staves_hit = sorted({s.staff for s in attached})
        has_grace = any(
            ((rd.tok[s.i].get("grace") or {}).get("v") or "none") != "none"
            for s in attached
        )
        onsets = [rd.tok[cl[0].i].get("onset") for cl in clusters]
        has_bad_onsets = any(
            a is None or b_on is None or b_on <= a + 1e-6
            for a, b_on in zip(onsets, onsets[1:])
        )
        if len(staves_hit) < 2 and not has_grace and not has_bad_onsets:
            continue
        if len(staves_hit) < 2 and not has_grace:
            # Do not flatten mixed-rhythm beams (e.g. tied eighth + 32nd turn) where a slower
            # note is already read with confident rhythm before faster notes.
            has_confident_slower = False
            for idx, cl in enumerate(clusters):
                rec0 = rd.tok[cl[0].i]
                cls_d = rec0.get("cls") or {}
                c_val = cls_d.get("v")
                c_p = float(cls_d.get("p") or 0.0)
                if c_val in ("note_eighth", "note_16th") and c_p >= 0.75:
                    on_cur = rec0.get("onset")
                    on_nxt = rd.tok[clusters[idx + 1][0].i].get("onset") if idx + 1 < len(clusters) else None
                    min_gap = 0.24 if c_val == "note_eighth" else 0.12
                    if on_cur is not None and (on_nxt is None or float(on_nxt) - float(on_cur) >= min_gap):
                        has_confident_slower = True
                        break
            if has_confident_slower:
                continue

        attached_ids = {s.i for s in attached}
        x_first = clusters[0][0].cx
        x_last = clusters[-1][-1].cx
        first_staff = clusters[0][0].staff
        last_staff = clusters[-1][-1].staff
        bar_beats = active_bar_beats(rd, b.staff, b.bar)

        other_notes = [
            s
            for s in lay.syms
            if s.fam == "note"
            and s.staff in sys_staves
            and s.bar == b.bar
            and s.i not in attached_ids
            and s.i in rd.tok
            and ((rd.tok[s.i].get("grace") or {}).get("v") or "none") == "none"
        ]

        before = [s for s in other_notes if s.staff == first_staff and s.cx < x_first - 0.5 * sp]
        if before:
            ends = [
                float(rd.tok[s.i]["onset"]) + _token_quarter_beats(rd.tok[s.i])
                for s in before
                if rd.tok[s.i].get("onset") is not None
            ]
            t_start = round(max(ends) * 16) / 16 if ends else 0.0
        else:
            t_start = 0.0

        after = sorted(
            (s for s in other_notes if s.staff == last_staff and s.cx > x_last + 0.5 * sp),
            key=lambda s: s.cx,
        )
        t_end: float | None = None
        for s in after:
            on = rd.tok[s.i].get("onset")
            if on is None:
                continue
            latest_valid = bar_beats - _token_quarter_beats(rd.tok[s.i])
            candidate = min(float(on), latest_valid) if latest_valid > t_start else float(on)
            if candidate > t_start + 1e-6:
                t_end = round(candidate * 16) / 16
                break
        if t_end is None:
            t_end = bar_beats

        chosen = pick_run_duration(len(clusters), bars, t_end - t_start)
        if chosen is None:
            continue
        cls_name, step = chosen
        if len(staves_hit) < 2 and not has_grace and bars == 3 and len(clusters) <= 8 and cls_name == "note_64th":
            continue
        total_dur = len(clusters) * step
        origin = t_start if t_start <= 1e-6 else round((t_end - total_dur) * 16) / 16

        staff_voice: dict[int, int] = {}
        for st_i in staves_hit:
            st_indices = [
                idx for idx, cl in enumerate(clusters) if any(s.staff == st_i for s in cl)
            ]
            span0 = origin + st_indices[0] * step
            span1 = origin + (st_indices[-1] + 1) * step
            busy_v1 = False
            for s in other_notes:
                if s.staff != st_i:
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
            staff_voice[st_i] = 2 if busy_v1 else 1

        for idx, cl in enumerate(clusters):
            t = round((origin + idx * step) * 64) / 64
            cl.sort(key=lambda s: s.cy)
            for j, s in enumerate(cl):
                tok = rd.tok[s.i]
                tok["cls"] = {**(tok.get("cls") or {}), "v": cls_name, "p": 0.99}
                tok["grace"] = {**(tok.get("grace") or {}), "v": "none", "p": 0.99}
                tok["tup"] = {**(tok.get("tup") or {}), "v": "none", "p": 0.99}
                if isinstance(tok.get("dots"), dict):
                    tok["dots"] = {**tok["dots"], "v": 0, "p": 0.99}
                if isinstance(tok.get("voice"), dict):
                    tok["voice"] = {**tok["voice"], "v": staff_voice[s.staff], "p": 0.99}
                pos_rec = tok.get("pos")
                if isinstance(pos_rec, dict) and pos_rec.get("v") is not None:
                    try:
                        pos_val = int(pos_rec["v"])
                    except (TypeError, ValueError):
                        pos_val = None
                    if pos_val is not None and 0 <= s.staff < len(lay.staves):
                        _, y0, y1, st_sp = staff_band(lay.syms, lay.staves[s.staff], s.cx)
                        implied = int(round(((y0 + y1) / 2.0 - s.cy) / (st_sp / 2.0)))
                        if abs(pos_val - implied) >= 4:
                            tok["pos"] = {**pos_rec, "v": implied, "p": 0.95}
                tok["onset"] = t
                tok["onset_p"] = 0.99
                tok["chord"] = 0.0 if j == 0 else 1.0
                tok.pop("onset_beat_p", None)
                tok.pop("onset_frac_p", None)
                tok.pop("tup_p", None)
        if touched_measures is not None:
            loc = measure_number_for(lay, b.staff, b.bar)
            if loc is not None:
                touched_measures.add(loc[0])
        normalized += 1
    return normalized


def split_untyped_rests_xml(xml_text: str, measure_numbers: set[int]) -> str:
    """Split untyped combined ``<rest>`` elements in ``measure_numbers`` into legal rest values."""
    if not measure_numbers:
        return xml_text
    from xml.etree import ElementTree

    from .tremolos import split_duration_to_rests

    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return xml_text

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
            if idx not in measure_numbers:
                continue
            for child in list(measure):
                if child.tag != "note":
                    continue
                rest_el = child.find("rest")
                if rest_el is None or rest_el.get("measure") == "yes":
                    continue
                if child.find("type") is not None or child.find("time-modification") is not None:
                    continue
                dur_text = child.findtext("duration")
                if not dur_text or not dur_text.strip().isdigit():
                    continue
                voice = child.findtext("voice") or "1"
                staff = child.findtext("staff") or "1"
                rests = split_duration_to_rests(
                    int(dur_text), divisions, voice=voice, staff=staff
                )
                if not rests or len(rests) <= 1:
                    continue
                print_obj = child.get("print-object")
                pos_idx = list(measure).index(child)
                measure.remove(child)
                for offset, piece in enumerate(rests):
                    if print_obj is not None:
                        piece.set("print-object", print_obj)
                    measure.insert(pos_idx + offset, piece)
                changed = True

    if not changed:
        return xml_text
    header = ""
    if xml_text.lstrip().startswith("<?xml"):
        end_decl = xml_text.find("?>")
        if end_decl != -1:
            header = xml_text[: end_decl + 2] + "\n"
    return header + ElementTree.tostring(root, encoding="unicode")
