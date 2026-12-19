"""Barline copies of a clef change that is really printed inside the bar.

``copisteria`` gives every bar a "current clef" read from the bar's head token, and
``write._bar_state`` hands that clef to every note of the bar until an inline clef
element appears.  When the model reads a change printed at, say, beat 1.5 as the bar's
clef, three things happen at once:

* the bar opens with the **new** clef instead of the inherited one,
* every note before the printed change is pitched one clef too high (``G2`` over ``F4``
  is twelve diatonic steps, which a reader sees as "an octave and a bit"),
* the writer also prints that clef at the barline, and ``scorepipe`` then deletes the
  duplicate element — leaving the notes wrong with a correct-looking clef.

The repair belongs here, before the writer turns staff positions into pitches: rewrite
the bar's record to the clef that is really in force when the bar opens.  The printed
change still comes from the inline clef element the writer emits at its own beat.

``Reading.layout`` holds one staff object per (system, staff row), and each of them only
knows the bars of **its own** system, so the clef in force has to be carried from one
system to the next by staff row — the bar that opens a system has no previous bar to ask.
"""

from __future__ import annotations

from typing import Any

from .geometry import _normalize_clef_name


def _first_symbol_x(lay: Any, staff_index: int, bar_index: int) -> float | None:
    """Left edge of the bar's music: the first note/rest printed in it."""
    xs = [
        s.cx
        for s in getattr(lay, "syms", ())
        if s.staff == staff_index and s.bar == bar_index and s.fam in ("note", "rest")
    ]
    return min(xs) if xs else None


def _staff_rows(lay: Any) -> list[list[int]]:
    """Staff indices of each system, in page order."""
    rows: list[list[int]] = []
    for system in getattr(lay, "systems", ()):
        staves = [int(i) for i in getattr(system, "staves", ())]
        if staves:
            rows.append(staves)
    return rows


def fix_barline_clef_copies(rd: Any) -> int:
    """Rewrite bar records whose clef is the change printed later in the same bar.

    Returns the number of bar records rewritten.
    """
    lay = getattr(rd, "layout", None)
    tok = getattr(rd, "tok", None)
    if lay is None or tok is None:
        return 0
    staves = getattr(lay, "staves", ())
    syms = getattr(lay, "syms", ())

    fixed = 0
    carried: dict[int, str] = {}
    for row in _staff_rows(lay):
        for slot, staff_index in enumerate(row):
            if not 0 <= staff_index < len(staves):
                continue
            staff = staves[staff_index]
            clef_symbols = sorted(
                (s for s in syms if s.staff == staff_index and s.fam == "clef"),
                key=lambda s: (s.bar, s.cx),
            )
            current = carried.get(slot)
            for bar_index, token_id in enumerate(getattr(staff, "bars", ())):
                record = tok.get(token_id)
                if not isinstance(record, dict):
                    continue
                clef_record = record.get("clef")
                bar_clef = _normalize_clef_name((clef_record or {}).get("v"))
                symbols = [s for s in clef_symbols if s.bar == bar_index]
                first_x = _first_symbol_x(lay, staff_index, bar_index)
                if (
                    bar_clef
                    and first_x is not None
                    and isinstance(clef_record, dict)
                    and clef_record.get("v")
                ):
                    pre = [
                        c
                        for s in symbols
                        if s.cx <= first_x and (c := _normalize_clef_name(s.cls))
                    ]
                    mid = [
                        c
                        for s in symbols
                        if s.cx > first_x and (c := _normalize_clef_name(s.cls))
                    ]
                    if bar_clef in mid:
                        if pre and pre[-1] != bar_clef:
                            clef_record["v"] = pre[-1]
                            bar_clef = pre[-1]
                            fixed += 1
                        elif pre and pre[-1] == bar_clef and mid[0] != bar_clef:
                            pass
                        elif current and bar_clef != current:
                            clef_record["v"] = current
                            bar_clef = current
                            fixed += 1
                if bar_clef:
                    current = bar_clef
                for symbol in symbols:
                    symbol_clef = _normalize_clef_name(symbol.cls)
                    if symbol_clef:
                        current = symbol_clef
            if current:
                carried[slot] = current
    return fixed
