"""Spanner deduplication and overfull-chop closure hooks for ``copisteria.write``."""

from __future__ import annotations

from typing import Any

from .octaves import TEXT_LINE_CLASS


def _effective_octave_key(symbol: Any, cls_name: str, staves: list[Any]) -> str:
    name = str(cls_name or "").strip().lower()
    if name in ("octave_8a", "octave_8b", "octave_15a", "octave_15b"):
        return name
    if 0 <= getattr(symbol, "staff", -1) < len(staves):
        mid = float(getattr(staves[symbol.staff], "mid", 0.0))
        return "octave_8a" if float(getattr(symbol, "cy", 0.0)) < mid else "octave_8b"
    return name


def dedupe_octave_spanners(rd: Any) -> int:
    """Merge horizontally overlapping same-staff/same-direction octave spanners before ``write``."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or not isinstance(tok, dict):
        return 0
    staves = list(getattr(lay, "staves", ()) or ())
    groups: dict[tuple[int, str], list[tuple[Any, dict]]] = {}
    for sym in getattr(lay, "syms", ()) or ():
        if getattr(sym, "staff", -1) < 0:
            continue
        rec = tok.get(getattr(sym, "i", -1))
        if not isinstance(rec, dict):
            continue
        if float((rec.get("real") or {}).get("p", 0.0)) < 0.5:
            continue
        cls_rec = rec.get("cls")
        if not isinstance(cls_rec, dict):
            continue
        cls_name = str(cls_rec.get("v") or "")
        if not cls_name.startswith("octave"):
            continue
        box = getattr(sym, "box", None)
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        key = (int(sym.staff), _effective_octave_key(sym, cls_name, staves))
        groups.setdefault(key, []).append((sym, cls_rec))

    merged = 0
    for (staff_idx, _kind), items in groups.items():
        if len(items) < 2:
            continue
        sp = float(getattr(staves[staff_idx], "sp", 10.0)) if 0 <= staff_idx < len(staves) else 10.0
        items.sort(key=lambda pair: (float(pair[0].box[0]), -float(pair[0].box[2])))
        kept_sym, _ = items[0]
        for sym, cls_rec in items[1:]:
            kx0, ky0, kx1, ky1 = (float(v) for v in kept_sym.box)
            sx0, sy0, sx1, sy1 = (float(v) for v in sym.box)
            if sx0 <= kx1 + 0.5 * sp:
                kept_sym.box = (min(kx0, sx0), min(ky0, sy0), max(kx1, sx1), max(ky1, sy1))
                kept_sym.cx = 0.5 * (kept_sym.box[0] + kept_sym.box[2])
                kept_sym.cy = 0.5 * (kept_sym.box[1] + kept_sym.box[3])
                cls_rec["v"] = TEXT_LINE_CLASS
                merged += 1
            else:
                kept_sym = sym
    return merged


def dedupe_pedal_spanners(rd: Any) -> int:
    """Merge horizontally overlapping same-staff ``pedal`` detections before ``write``."""
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or not isinstance(tok, dict):
        return 0
    staves = list(getattr(lay, "staves", ()) or ())
    by_staff: dict[int, list[tuple[Any, dict]]] = {}
    for sym in getattr(lay, "syms", ()) or ():
        if getattr(sym, "staff", -1) < 0:
            continue
        rec = tok.get(getattr(sym, "i", -1))
        if not isinstance(rec, dict):
            continue
        if float((rec.get("real") or {}).get("p", 0.0)) < 0.5:
            continue
        if str((rec.get("cls") or {}).get("v") or "") != "pedal":
            continue
        box = getattr(sym, "box", None)
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        by_staff.setdefault(int(sym.staff), []).append((sym, rec))

    merged = 0
    for staff_idx, items in by_staff.items():
        if len(items) < 2:
            continue
        sp = float(getattr(staves[staff_idx], "sp", 10.0)) if 0 <= staff_idx < len(staves) else 10.0
        items.sort(key=lambda pair: (float(pair[0].box[0]), -float(pair[0].box[2])))
        kept_sym, _ = items[0]
        for sym, rec in items[1:]:
            kx0, ky0, kx1, ky1 = (float(v) for v in kept_sym.box)
            sx0, sy0, sx1, sy1 = (float(v) for v in sym.box)
            if sx0 <= kx1 - 0.25 * sp:
                kept_sym.box = (min(kx0, sx0), min(ky0, sy0), max(kx1, sx1), max(ky1, sy1))
                kept_sym.cx = 0.5 * (kept_sym.box[0] + kept_sym.box[2])
                kept_sym.cy = 0.5 * (kept_sym.box[1] + kept_sym.box[3])
                rec["cls"] = {**(rec.get("cls") or {}), "v": TEXT_LINE_CLASS}
                merged += 1
            else:
                kept_sym = sym
    return merged


_CLOSABLE_POST_KINDS = frozenset({"dashes_stop", "octave", "pedal"})
_STAFF_PRE_KINDS = frozenset({"octave", "pedal", "words_dashes"})
_STAFF_POST_KINDS = frozenset({"octave", "pedal", "dashes_stop"})


def _event_beats(evs: list[Any]) -> dict[int, float] | None:
    """Cumulative onset beat per event when every timed event exposes ``dur``."""
    cursor = 0.0
    root_cursor = 0.0
    out: dict[int, float] = {}
    for ev in evs:
        kind = getattr(ev, "kind", None)
        if kind in ("note", "rest", "mrest", "gap"):
            if getattr(ev, "chord", False):
                out[id(ev)] = root_cursor
                continue
            if getattr(ev, "grace", "none") != "none":
                out[id(ev)] = cursor
                continue
            dur = getattr(ev, "dur", None)
            if dur is None:
                return None
            root_cursor = cursor
            out[id(ev)] = cursor
            cursor += float(dur)
        else:
            out[id(ev)] = cursor
    return out


def _pick_octave_anchor(
    v0_notes: list[Any],
    ex: float,
    *,
    is_start: bool,
    v0_beats: dict[int, float] | None,
    ev_beat: float | None,
) -> Any | None:
    """Choose a voice-1 note for an octave-shift endpoint without expanding over unshifted notes."""
    if is_start:
        candidates = [n for n in v0_notes if float(getattr(n, "x", 0.0)) >= ex]
        if not candidates:
            return None
        tgt = min(candidates, key=lambda n: float(getattr(n, "x", 0.0)))
    else:
        candidates = [n for n in v0_notes if float(getattr(n, "x", 0.0)) <= ex]
        if not candidates:
            return None
        tgt = max(candidates, key=lambda n: float(getattr(n, "x", 0.0)))
    if v0_beats is not None and ev_beat is not None:
        tgt_beat = v0_beats.get(id(tgt))
        if tgt_beat is not None and abs(tgt_beat - ev_beat) > 1e-6:
            return None
    return tgt


def anchor_staff_spanners_to_primary_voice(built: list) -> int:
    """Move staff-level direction spanners from secondary voices onto the primary voice.

    ``write._attach`` places staff-level spanners (``octave``, ``pedal``, ``words_dashes``) on
    the first/last note across all voices.  When a spanner's start lands on voice 2 and its stop
    lands on voice 1 in the same measure, MusicXML emits ``stop`` before ``start`` because voice 1
    is serialized before ``<backup>``.  Re-anchoring those directions onto voice 1 keeps document
    order valid, while ``octave`` endpoints are only migrated when the target lies on the safe
    side of the transposed span (never widening over unshifted notes or dropping shifted notes).
    """
    moved = 0
    for measures in built or ():
        for measure in measures:
            for st in measure.get("staves") or ():
                if st is None:
                    continue
                voices = sorted((st.get("voices") or {}).items())
                if len(voices) < 2:
                    continue
                v0_evs = voices[0][1]
                v0_notes = [e for e in v0_evs if getattr(e, "kind", None) == "note"]
                if not v0_notes:
                    continue
                v0_beats = _event_beats(v0_evs)
                for _voice, evs in voices[1:]:
                    ev_beats = _event_beats(evs) if v0_beats is not None else None
                    for ev in evs:
                        ex = float(getattr(ev, "x", 0.0))
                        ev_beat = ev_beats.get(id(ev)) if ev_beats is not None else None
                        pre = getattr(ev, "pre", None)
                        if pre:
                            keep_pre = []
                            for item in pre:
                                if isinstance(item, tuple) and item and item[0] in _STAFF_PRE_KINDS:
                                    if item[0] == "octave":
                                        tgt = _pick_octave_anchor(
                                            v0_notes,
                                            ex,
                                            is_start=True,
                                            v0_beats=v0_beats,
                                            ev_beat=ev_beat,
                                        )
                                    else:
                                        tgt = min(
                                            v0_notes,
                                            key=lambda n: abs(float(getattr(n, "x", 0.0)) - ex),
                                        )
                                    if tgt is not None:
                                        tgt.pre.append(item)
                                        moved += 1
                                    else:
                                        keep_pre.append(item)
                                else:
                                    keep_pre.append(item)
                            ev.pre = keep_pre
                        post = getattr(ev, "post", None)
                        if post:
                            keep_post = []
                            for item in post:
                                if isinstance(item, tuple) and item and item[0] in _STAFF_POST_KINDS:
                                    if item[0] == "octave":
                                        tgt = _pick_octave_anchor(
                                            v0_notes,
                                            ex,
                                            is_start=False,
                                            v0_beats=v0_beats,
                                            ev_beat=ev_beat,
                                        )
                                    else:
                                        tgt = min(
                                            v0_notes,
                                            key=lambda n: abs(float(getattr(n, "x", 0.0)) - ex),
                                        )
                                    if tgt is not None:
                                        tgt.post.append(item)
                                        moved += 1
                                    else:
                                        keep_post.append(item)
                                else:
                                    keep_post.append(item)
                            ev.post = keep_post
    return moved


def wrap_attach_anchor_staff_spanners(orig_attach):
    """Wrap ``copisteria.write._attach`` to anchor staff-level spanners on voice 1."""
    if getattr(orig_attach, "_scorepipe_anchor_attach", False):
        return orig_attach

    def _hooked_attach(rd, built, *args, **kwargs):
        res = orig_attach(rd, built, *args, **kwargs)
        anchor_staff_spanners_to_primary_voice(built)
        return res

    _hooked_attach._scorepipe_anchor_attach = True
    return _hooked_attach


def wrap_chop_preserve_spanners(orig_chop):
    """Wrap ``copisteria.write._chop`` so dropped trailing notes never orphan open spanner stops or starts."""
    if getattr(orig_chop, "_scorepipe_spanner_chop", False):
        return orig_chop

    def _hooked_chop(evs, cut):
        kept = orig_chop(evs, cut)
        if len(kept) == len(evs):
            return kept
        kept_set = {id(e) for e in kept}
        dropped = [e for e in evs if id(e) not in kept_set]
        if not dropped:
            return kept
        kept_notes = [e for e in kept if getattr(e, "kind", None) == "note"]
        if not kept_notes:
            return kept
        last_note = next((e for e in reversed(kept_notes) if not getattr(e, "chord", False)), kept_notes[-1])
        existing_post = list(getattr(last_note, "post", ()) or ())
        for d in dropped:
            for item in getattr(d, "post", ()) or ():
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                kind, payload = item[0], item[1]
                is_stop = (
                    (kind == "octave" and isinstance(payload, tuple) and payload[0] == "stop")
                    or (kind == "pedal" and payload == "stop")
                    or kind == "dashes_stop"
                )
                if is_stop and item not in existing_post and kind in _CLOSABLE_POST_KINDS:
                    existing_post.append(item)
        last_note.post = existing_post

        # Track slur starts opened in ``dropped`` in chronological order so an earlier stop
        # with the same number never masks a later cross-bar start.
        open_dropped_starts: list[int] = []
        for d in dropped:
            for typ, num in getattr(d, "slurs", ()) or ():
                if typ == "start":
                    if num not in open_dropped_starts:
                        open_dropped_starts.append(num)
                elif typ == "stop":
                    if num in open_dropped_starts:
                        open_dropped_starts.remove(num)
        if hasattr(last_note, "slurs"):
            for num in open_dropped_starts:
                if ("stop", num) in last_note.slurs:
                    last_note.slurs.remove(("stop", num))
                elif ("start", num) not in last_note.slurs:
                    last_note.slurs.append(("start", num))

        return kept

    _hooked_chop._scorepipe_spanner_chop = True
    return _hooked_chop


__all__ = [
    "anchor_staff_spanners_to_primary_voice",
    "dedupe_octave_spanners",
    "dedupe_pedal_spanners",
    "wrap_attach_anchor_staff_spanners",
    "wrap_chop_preserve_spanners",
]
