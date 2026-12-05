"""Printed tuplet numerals versus the tuplets the score actually holds.

A printed ``11`` over a fast run is a rhythm, not a label: MusicXML expresses it with
``<time-modification>`` (and usually a ``<tuplet>`` bracket).  When the OMR reads the run as plain
equal notes, the page still looks plausible, no verifier complains, and only playback is wrong --
this audit is the read-only way to see it.  It lists every standalone tuplet numeral the PDF's text
layer carries, places it in its measure, and says whether that measure holds any tuplet at all.

The numeral is *evidence*, not a decision: a ``3`` can also be a fingering, so a candidate whose
measure has no tuplet is reported as ``missing`` for a human to confirm on the page, never patched
automatically.

Only a numeral that sits in a system's own vertical band counts.  A page number in the footer (or a
year in a credit block) is the same character as a tuplet numeral, and reporting it as a missing
tuplet hides the real ones behind noise; such words are collected under ``ignored`` with the reason
instead of being dropped silently.
"""

from __future__ import annotations

from pathlib import Path

from .core.document import Document
from .page_layout import SYSTEM_MARK_MARGIN_PT, inside_music_area, system_bands

#: Numerals a printed tuplet bracket can carry (a fingering ``3``/``5`` collides with the first two,
#: which is why the result is advisory).
TUPLET_NUMERALS = frozenset({"3", "5", "6", "7", "9", "11", "13"})

#: The ``normal-notes`` MuseScore's tuplet palette pairs with each printed numeral (``3:2``,
#: ``5:4``, ...).  It is the panel's convention, not a reading of the page: the printed numeral
#: says how many notes, never what they are counted against.
TUPLET_NORMAL_NOTES = {3: 2, 5: 4, 6: 4, 7: 4, 9: 8, 11: 8, 13: 8}

#: How far the centre of a candidate run may sit from the printed numeral before the run is not
#: that numeral's group.  A numeral is centred over its bracket, so the centre is the only anchor;
#: one beat covers the engraving of a group that starts a little left of the numeral.
TUPLET_CENTRE_TOLERANCE_BEATS = 1.0


#: A printed numeral sits just outside its staff (above the upper staff of its system, or below the
#: lower one), so a candidate is accepted within that system's band widened by this margin.  Page
#: furniture such as a footer page number lies further out than any real numeral.  The band helper
#: is shared with every other printed-mark audit.
SYSTEM_MARGIN_PT = SYSTEM_MARK_MARGIN_PT


def is_tuplet_numeral(text: str) -> bool:
    """True for a text-layer word that is exactly a tuplet numeral."""
    return (text or "").strip() in TUPLET_NUMERALS


def score_tuplet_measures(musicxml) -> dict[int, int]:
    """How many notes each measure of the score marks as tuplet members.

    A note counts once whether it carries ``<time-modification>``, a ``<tuplet>`` start, or both:
    a hand-written MusicXML may carry one without the other, and either means the measure is not
    plain equal division.
    """
    doc = Document.load(musicxml)
    counts: dict[int, int] = {}
    for _part_id, _part, number, measure in doc.iter_part_measures():
        count = 0
        for note in measure.iter("note"):
            timed = note.find("time-modification") is not None
            bracketed = any(
                (tuplet.get("type") or "start") != "stop" for tuplet in note.iter("tuplet")
            )
            if timed or bracketed:
                count += 1
        if count:
            counts[number] = counts.get(number, 0) + count
    return counts


def audit_printed_tuplets(
    pdf,
    pages_dir,
    musicxml,
    *,
    dets_dir=None,
    musicxml_dir=None,
    printed_offset: int = 0,
) -> dict:
    """Every printed tuplet numeral with its measure and whether the score holds a tuplet there."""
    from .bbox_probe import discover_page_images
    from .page_layout import build_layout, locate
    from .producers.pdf import extract_words

    tuplet_measures = score_tuplet_measures(musicxml)
    images = discover_page_images(pages_dir)
    candidates: list[dict] = []
    ignored: list[dict] = []
    pages: list[dict] = []
    for page in sorted(images):
        page_words = extract_words(pdf, page=page)
        words = [word for word in page_words if is_tuplet_numeral(word.get("text"))]
        layout = None
        try:
            layout = build_layout(
                images[page],
                page=page,
                dets_dir=dets_dir,
                musicxml_dir=musicxml_dir,
                printed_offset=printed_offset,
                words=page_words,
            )
        except Exception:  # a broken page must not hide the others
            layout = None
        bands = system_bands(layout)
        found = 0
        missing = 0
        skipped = 0
        for word in words:
            x = (float(word["x0"]) + float(word["x1"])) / 2.0
            y = (float(word["y0"]) + float(word["y1"])) / 2.0
            if not inside_music_area(y, bands):
                skipped += 1
                ignored.append(
                    {
                        "page": page,
                        "text": word["text"].strip(),
                        "bbox": [word["x0"], word["y0"], word["x1"], word["y1"]],
                        "reason": "outside every system: page furniture (page number, credit), not a tuplet numeral",
                    }
                )
                continue
            placed = locate(x, y, layout) if layout else {}
            measure = placed.get("measure")
            has_tuplet = bool(measure) and measure in tuplet_measures
            if measure and not has_tuplet:
                missing += 1
            if measure:
                found += 1
            candidates.append(
                {
                    "page": page,
                    "text": word["text"].strip(),
                    "bbox": [word["x0"], word["y0"], word["x1"], word["y1"]],
                    "measure": measure,
                    "beat": placed.get("beat_estimate"),
                    "staff": placed.get("staff"),
                    "staff_position": placed.get("staff_position"),
                    "state": "present" if has_tuplet else ("missing" if measure else "unplaced"),
                    "score_tuplet_notes": tuplet_measures.get(measure, 0) if measure else 0,
                }
            )
        pages.append(
            {
                "page": page,
                "numerals": len(words) - skipped,
                "placed": found,
                "missing": missing,
                "ignored": skipped,
                "layout_ok": bool(layout) and layout.get("count_ok") is not False,
            }
        )
    uncovered = [row for row in candidates if row["state"] == "missing"]
    return {
        "schema": "scorepipe-tuplet-audit/v1",
        "candidates": candidates,
        "ignored": ignored,
        "ignored_count": len(ignored),
        "pages": pages,
        "tuplet_measures": sorted(tuplet_measures),
        "missing_count": len(uncovered),
        "missing_measures": sorted({f"m{row['measure']}" for row in uncovered if row["measure"]}),
        "source_pdf": str(Path(pdf)),
    }


def propose_tuplet_patches(
    report: dict,
    musicxml_path,
    *,
    centre_tolerance: float = TUPLET_CENTRE_TOLERANCE_BEATS,
) -> dict:
    """Turn a printed numeral into a ``tuplet`` proposal when the bar's own notes already fit it.

    The rule is deliberately narrow, because a wrong tuplet changes the rhythm of a bar that
    currently sounds right: a proposal is made only when the bar holds exactly ``numeral`` notes in
    a row, of one written length, in one voice, starting at the first onset after the previous note
    ended (no rest between them), and the run's centre sits within ``centre_tolerance`` beats of
    the printed numeral.  Every anchor is then a note the score already has, and the span is the
    run's written length scaled by ``normal/actual``, so nothing is invented.

    A numeral whose run does not exist -- the usual case for a fast run the OMR merged, where the
    bar holds fewer notes than the page prints -- goes to ``skipped`` with the counts, which is the
    evidence a ``span-replace`` correction needs.  The proposals are a review queue: each keeps its
    page and bbox, and a reviewer accepts them with ``notation_patches.py accept``.
    """
    from .notation_probe import measure_events

    doc = Document.load(musicxml_path)
    patches: list[dict] = []
    skipped: list[dict] = []
    for row in report.get("candidates") or []:
        if row.get("state") != "missing":
            continue
        measure = row.get("measure")
        numeral = int(str(row.get("text") or "").strip() or 0)
        normal = TUPLET_NORMAL_NOTES.get(numeral)
        where = {
            "page": row.get("page"),
            "measure": measure,
            "numeral": numeral or None,
            "bbox": row.get("bbox"),
        }
        if measure is None or str(numeral) not in TUPLET_NUMERALS or normal is None:
            skipped.append(
                {**where, "reason": "the numeral or its bar could not be read from the page"}
            )
            continue
        staff = int(row.get("staff") or 1)
        beat = row.get("beat")
        if beat is None:
            skipped.append({**where, "reason": "the numeral has no beat estimate in its bar"})
            continue
        events = [
            event
            for event in measure_events(doc, int(measure))
            if event["kind"] == "note" and int(event["staff"]) == staff and not event.get("chord")
        ]
        group = _best_run(events, numeral, float(beat), centre_tolerance)
        if group is None:
            skipped.append(
                {
                    **where,
                    "reason": (
                        f"no run of {numeral} equal note(s) in one voice near beat "
                        f"{float(beat):g}; the beat the numeral sits in holds "
                        f"{_notes_in_beat(events, float(beat))} note(s), so this needs a "
                        "span-replace (the printed notes are not all in the score)"
                    ),
                    "notes_in_bar": len(events),
                    "notes_in_numeral_beat": _notes_in_beat(events, float(beat)),
                }
            )
            continue
        first, last = group[0], group[-1]
        written = sum(note["beats"] for note in group)
        span = written * normal / numeral
        evidence = (
            f"printed '{numeral}' numeral {row.get('staff_position') or ''}".rstrip()
            + f"; bar {measure} holds exactly {numeral} equal note(s) in voice {first['voice']} "
            f"starting on beat {first['at']:g}, with the numeral over them"
        )
        patches.append(
            {
                "op": "tuplet",
                "measure": int(measure),
                "staff": staff,
                "voice": str(first["voice"]),
                "start": {"measure": int(measure), "beat": first["at"], "pitch": first["pitch"]},
                "end": {"measure": int(measure), "beat": last["at"], "pitch": last["pitch"]},
                "actual_notes": numeral,
                "normal_notes": normal,
                "note_count": numeral,
                "span_beats": round(span, 6),
                "status": "proposed",
                "page": row.get("page"),
                "bbox": row.get("bbox"),
                "evidence": evidence,
                "confidence": 0.7,
            }
        )
    return {
        "schema": "scorepipe-tuplet-patches/v1",
        "source_pdf": report.get("source_pdf"),
        "patches": patches,
        "skipped": skipped,
    }


def _best_run(events: list[dict], numeral: int, beat: float, tolerance: float):
    """The run of ``numeral`` equal notes the numeral most likely brackets.

    A run qualifies when it is the *whole* maximal run of equal notes, or when it is a window
    inside a longer run that starts on a bar beat and sounds for a whole number of beats -- the
    way an engraver writes a tuplet inside a plain run, and the only shape a ``tuplet`` patch can
    express without moving a note.  Taking an arbitrary five notes out of sixteen would invent a
    grouping, so a window that is neither bounded by the run nor aligned to a beat is not offered.
    """
    best = None
    best_distance = None
    for notes in _runs_by_voice(events).values():
        for run in notes:
            for window in _candidate_windows(run, numeral):
                written = sum(note["beats"] for note in window)
                centre = window[0]["at"] + written / 2.0
                distance = abs(centre - beat)
                if distance > tolerance:
                    continue
                if best_distance is None or distance < best_distance:
                    best, best_distance = window, distance
    return best


def _candidate_windows(run: list[dict], numeral: int) -> list[list[dict]]:
    """The window of one run that may be the whole tuplet group: the run itself.

    Only a run of exactly ``numeral`` notes qualifies.  A window inside a longer run was tried and
    rejected against a real page: the printed five-note group sat in a beat where the score held
    four plain notes, and any five-of-sixteen window would have regrouped notes that were already
    right.  A group the OMR merged into a longer run is a ``span-replace`` (the printed notes are
    not all in the score), and the skip record says so with the counts.
    """
    return [run] if len(run) == numeral else []


def _notes_in_beat(events: list[dict], beat: float) -> int:
    """How many notes of the bar start inside the beat that holds ``beat``."""
    start = beat - (beat % 1.0)
    return sum(1 for event in events if start - 1e-6 <= event["at"] < start + 1 - 1e-6)


def _runs_by_voice(events: list[dict]) -> dict[str, list[list[dict]]]:
    """Every maximal run of contiguous equal-length notes, grouped by voice."""
    by_voice: dict[str, list[dict]] = {}
    for event in events:
        by_voice.setdefault(str(event.get("voice") or "1"), []).append(event)
    runs: dict[str, list[list[dict]]] = {}
    for voice, notes in by_voice.items():
        current: list[dict] = []
        for note in sorted(notes, key=lambda item: item["at"]):
            if current and (
                abs(current[-1]["beats"] - note["beats"]) > 1e-6
                or abs(current[-1]["at"] + current[-1]["beats"] - note["at"]) > 1e-6
            ):
                runs.setdefault(voice, []).append(current)
                current = []
            current.append(note)
        if current:
            runs.setdefault(voice, []).append(current)
    return runs
