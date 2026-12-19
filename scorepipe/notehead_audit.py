"""Optional read-only vector-PDF notehead count audit using poppler ``pdftotext -bbox``."""

from __future__ import annotations

import re
import shutil
from collections import Counter
from pathlib import Path

from .core import pdftext
from .core.document import Document
from .core.process import ascii_safe_path, run_tool
from .review_excerpt import page_measure_ranges

SMUFL_NOTEHEADS = {
    "\ue0a0": "other",
    "\ue0a1": "other",
    "\ue0a2": "whole",
    "\ue0a3": "half",
    "\ue0a4": "black",
    "\ue0a9": "other",
    "\ue0aa": "other",
    "\ue0ab": "other",
}

MSCORE2_NOTEHEADS = {
    "\ue12b": "whole",
    "\ue12c": "half",
    "\ue12d": "black",
}

#: Noteheads of the pre-SMuFL music fonts that place the glyph at an ordinary Latin code point
#: instead of a private-use one (Sibelius ``Opus``/``OpusStd``, MuseScore 1/2 ``MScore`` and the
#: ``Chaconne`` font of many piano-sheet exports): ``pdftotext`` decodes them as ``œ`` U+0153
#: noteheadBlack, ``˙`` U+02D9 noteheadHalf and the ASCII letter ``w`` U+0077 noteheadWhole.
#: Verified against ``pdftocairo -svg`` glyph instances on three PDFs / 29 pages.
LEGACY_NOTEHEADS = {"\u0153": "black", "\u02d9": "half", "\u0077": "whole"}

#: A music-font word box is the font's whole ascent+descent (~1.56x the music point size: 37.5 pt
#: for a 24 pt font), while a text word box is ~1.2x its size.  Requiring this keeps an ``œ`` in a
#: title or a lyric from being counted as a notehead.  Music smaller than ~13 pt is therefore not
#: audited and falls back to the "unsupported encoding" message -- an undercount, never a guess.
LEGACY_MUSIC_BOX = 20.0

#: The ASCII ``w`` is an ordinary letter too: only a word made of whole noteheads alone counts.
LEGACY_WHOLE_WORD = re.compile(r"^w+$")

#: Every recognised notehead code point -> the notehead shape it draws.
_NOTEHEAD_KIND = {**SMUFL_NOTEHEADS, **MSCORE2_NOTEHEADS, **LEGACY_NOTEHEADS}

#: Every recognised notehead code point -> the encoding family reported for it.
_ENCODING_OF = {
    **{ch: "smufl" for ch in SMUFL_NOTEHEADS},
    **{ch: "mscore2" for ch in MSCORE2_NOTEHEADS},
    **{ch: "legacy" for ch in LEGACY_NOTEHEADS},
}

#: OMR detection classes that are one printed notehead (``note_eighth``, ``note_quarter``, ...).
NOTE_DETECTION_PREFIX = "note"

#: A printed notehead counts as paired with a detection when their boxes overlap this far in x.
NOTEHEAD_X_TOLERANCE = 1.5

#: ... and the detection's centre lies this far inside or beside the word's own font box.
NOTEHEAD_Y_TOLERANCE = 6.0


def parse_bbox_noteheads(bbox_html: str) -> dict:
    """Count music-font noteheads per page from ``pdftotext -bbox`` output.

    Recognises the SMuFL private-use range, MuseScore 2's, and the legacy Latin code points of
    :data:`LEGACY_NOTEHEADS` (see there for how a text word is told from a music-font one).  The
    pages and words come from :func:`scorepipe.core.pdftext.parse_bbox_pages`.
    """
    pages = pdftext.parse_bbox_pages(bbox_html)
    pages_out: list[dict] = []
    encodings_seen: set[str] = set()
    total_noteheads = 0

    for page in pages:
        counts: Counter[str] = Counter()
        for entry in page.words:
            for ch in _notehead_codepoints(_word_dict(entry)):
                counts[_NOTEHEAD_KIND[ch]] += 1
                encodings_seen.add(_ENCODING_OF[ch])
        page_total = sum(counts.values())
        total_noteheads += page_total
        pages_out.append(
            {
                "page": page.page,
                "whole": counts["whole"],
                "half": counts["half"],
                "black": counts["black"],
                "other": counts["other"],
                "pdf_noteheads": page_total,
            }
        )

    if total_noteheads == 0:
        return {
            "vector_layer": False,
            "encoding": None,
            "page_count": len(pages),
            "total_pdf_noteheads": 0,
            "pages": [],
            "note": "no vector music-font noteheads detected (scan or unsupported font encoding)",
        }

    encoding = (
        next(iter(encodings_seen))
        if len(encodings_seen) == 1
        else ("mixed" if encodings_seen else None)
    )
    return {
        "vector_layer": True,
        "encoding": encoding,
        "page_count": len(pages),
        "total_pdf_noteheads": total_noteheads,
        "pages": pages_out,
    }


def _word_dict(word: pdftext.BboxWord) -> dict:
    """One text-layer word in the dict shape this module's reports carry."""
    return {
        "page": word.page,
        "text": word.text,
        "x0": word.x0, "y0": word.y0, "x1": word.x1, "y1": word.y1,
    }


def parse_bbox_words(bbox_html: str) -> list[dict]:
    """Every text-layer word of ``pdftotext -bbox`` output with its PDF-point box.

    The words are read by :func:`scorepipe.core.pdftext.parse_bbox_words`; the y of a box is the
    font box, not a baseline (see that module).
    """
    return [_word_dict(word) for word in pdftext.parse_bbox_words(bbox_html)]


def _notehead_codepoints(word: dict) -> list[str]:
    """The notehead characters one text-layer word carries.

    SMuFL and MuseScore 2 code points are unambiguous.  A legacy Latin code point is only read as
    a notehead when the word's font box is tall enough to be a music font (a title or lyric ``œ``
    is a text glyph), and ``w`` only in a word of whole noteheads alone.
    """
    text = word["text"]
    out = [ch for ch in text if ch in SMUFL_NOTEHEADS or ch in MSCORE2_NOTEHEADS]
    if float(word["y1"]) - float(word["y0"]) < LEGACY_MUSIC_BOX:
        return out
    for ch in LEGACY_NOTEHEADS:
        if ch not in text:
            continue
        if ch == "w" and not LEGACY_WHOLE_WORD.match(text):
            continue
        out.extend([ch] * text.count(ch))
    return out


def parse_bbox_notehead_words(bbox_html: str) -> list[dict]:
    """Every text-layer word that carries a notehead codepoint, with its PDF-point box.

    A word may carry several codepoints (the noteheads of a chord share one box), so
    ``codepoints`` is a list.  What the box's y means is documented on
    :func:`match_printed_noteheads`.
    """
    out: list[dict] = []
    for word in parse_bbox_words(bbox_html):
        codepoints = _notehead_codepoints(word)
        if codepoints:
            out.append({**word, "codepoints": codepoints})
    return out


def match_printed_noteheads(
    words: list[dict], detections: list[dict], scale: float
) -> tuple[list[dict], int, float | None]:
    """Pair printed noteheads with note detections; returns ``(unmatched, spare, y_offset)``.

    ``detections`` are ``xyxy`` boxes in raster pixels and ``scale`` the raster's pixels per
    point.  Each word needs as many detections as it carries noteheads.  A detection pairs when
    its box overlaps the word's in x *and* its centre lies inside the word's own vertical extent
    (the font box, taller than a staff but far shorter than the distance between systems): every
    system repeats its noteheads at the same x, and without that limit a system with a missing
    detection took its neighbour's and the loss was reported one system away from the paper.
    Among the candidates still free, the one nearest in y pairs, so the members of a chord pair
    one to one.  ``unmatched`` lists the words short of detections with ``missing`` set to how
    many; ``spare`` counts detections no word claimed; ``y_offset`` is the median
    ``detection centre y - word box centre y`` over the pairs (``None`` without pairs).
    """
    boxes = [
        (
            float(item["xyxy"][0]) / scale, float(item["xyxy"][2]) / scale,
            (float(item["xyxy"][1]) + float(item["xyxy"][3])) / 2 / scale,
        )
        for item in detections
        if str(item.get("cls") or "").lower().startswith(NOTE_DETECTION_PREFIX)
        and len(item.get("xyxy") or ()) == 4
    ]
    used = [False] * len(boxes)
    offsets: list[float] = []
    unmatched: list[dict] = []
    for word in sorted(words, key=lambda row: (row["page"], row["y0"], row["x0"])):
        x0, x1 = float(word["x0"]) - NOTEHEAD_X_TOLERANCE, float(word["x1"]) + NOTEHEAD_X_TOLERANCE
        low, high = float(word["y0"]) - NOTEHEAD_Y_TOLERANCE, float(word["y1"]) + NOTEHEAD_Y_TOLERANCE
        centre_y = (float(word["y0"]) + float(word["y1"])) / 2
        paired = 0
        for _ in word["codepoints"]:
            best, best_distance = None, None
            for index, (bx0, bx1, by) in enumerate(boxes):
                if used[index] or bx0 >= x1 or bx1 <= x0 or not low <= by <= high:
                    continue
                distance = abs(by - centre_y)
                if best_distance is None or distance < best_distance:
                    best, best_distance = index, distance
            if best is None:
                continue
            used[best] = True
            paired += 1
            offsets.append(boxes[best][2] - centre_y)
        if paired < len(word["codepoints"]):
            entry = dict(word)
            entry["missing"] = len(word["codepoints"]) - paired
            unmatched.append(entry)
    offsets.sort()
    y_offset = offsets[len(offsets) // 2] if offsets else None
    return unmatched, used.count(False), y_offset


def _count_score_notes(musicxml_path) -> dict[tuple[int, int], int]:
    """Pitched notes of a score per ``(measure number, staff)``, from the merged document."""
    counts: dict[tuple[int, int], int] = {}
    doc = Document.load(musicxml_path)
    for _part_id, _part, number, measure in doc.iter_part_measures():
        for note in measure.findall("note"):
            if note.find("rest") is not None or note.find("pitch") is None:
                continue
            staff = note.findtext("staff") or "1"
            key = (int(number), int(staff) if str(staff).isdigit() else 1)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _detections_per_cell(detections: list[dict], layout: dict) -> dict[tuple[int, int], int]:
    """Note detections per ``(measure, staff)`` of a page layout, each box assigned to the
    measure cell and the nearest staff band it falls in.

    The layout is built on the raster the detections were made from, so both are in that
    raster's pixels and no scaling is needed.
    """
    counts: dict[tuple[int, int], int] = {}
    if layout.get("count_ok") is False:
        return counts
    for system in layout["systems"]:
        bands = system.get("staff_bands_px") or []
        for cell in system["cells"]:
            x0, y0, x1, y1 = cell["bbox_px"]
            for item in detections:
                if not str(item.get("cls") or "").lower().startswith(NOTE_DETECTION_PREFIX):
                    continue
                bx0, by0, bx1, by1 = (float(value) for value in item["xyxy"])
                cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
                if not (x0 <= cx <= x1 and y0 - 4 <= cy <= y1 + 4):
                    continue
                staff = min(
                    range(1, len(bands) + 1),
                    key=lambda index: min(
                        abs(cy - bands[index - 1][0]), abs(cy - bands[index - 1][1])
                    ) if bands else 0,
                    default=1,
                )
                key = (int(cell["measure"]), staff)
                counts[key] = counts.get(key, 0) + 1
    return counts


def _staff_context(doc) -> tuple[dict[tuple[int, int], str], dict[int, int]]:
    """The clef sign per ``(measure, staff)`` and the key signature per measure, in force.

    MusicXML writes ``<clef>`` and ``<key>`` only where they change, so the value in force at a
    measure is the last declaration at or before it -- the same rule ``Document.effective_divisions``
    uses for the grid.  Without them a printed notehead's y cannot become a pitch: the bottom line of
    a bass staff is ``G2`` and of a treble staff ``E4``.
    """
    clefs: dict[tuple[int, int], str] = {}
    fifths: dict[int, int] = {}
    current_clefs: dict[int, str] = {}
    current_fifths = 0
    for _part_id, _part, number, measure in doc.iter_part_measures():
        for attributes in measure.findall("attributes"):
            key = attributes.find("key")
            if key is not None and key.findtext("fifths") is not None:
                current_fifths = int(key.findtext("fifths"))
            for clef in attributes.findall("clef"):
                staff = clef.get("number") or "1"
                sign = (clef.findtext("sign") or "").strip()
                if sign:
                    current_clefs[int(staff) if staff.isdigit() else 1] = sign
        for staff, sign in current_clefs.items():
            clefs[(int(number), staff)] = sign
        fifths[int(number)] = current_fifths
    return clefs, fifths


def _pitch_of(entry: dict, placed: dict, layout: dict, clefs: dict, fifths: dict) -> str | None:
    """The note a printed notehead draws, or ``None`` when the page cannot be read that precisely.

    The y of an entry is the notehead's centre (calibrated against the note detections), which is
    also the glyph's own baseline; the staff's line positions come from the layout, and the clef and
    key signature in force at that measure come from the score.  Anything missing means the pitch is
    unknown, never guessed.
    """
    from .glyph_inventory import pitch_on_staff

    measure = entry.get("measure")
    staff = entry.get("staff") or placed.get("staff")
    system = entry.get("system")
    if measure is None or not staff or system is None:
        return None
    sign = clefs.get((int(measure), int(staff)))
    if not sign:
        return None
    band = _staff_band_pt(layout, system, int(staff))
    if band is None:
        return None
    return pitch_on_staff(float(entry["y"]), band, sign, int(fifths.get(int(measure), 0)))


def _staff_band_pt(layout: dict, system, staff: int) -> tuple[float, float] | None:
    """The ``(top line, bottom line)`` of one staff of a system, in PDF points."""
    for entry in (layout or {}).get("systems") or []:
        if entry.get("system") != system:
            continue
        bands = entry.get("staff_bands_px") or []
        if not 1 <= staff <= len(bands):
            return None
        top, bottom = bands[staff - 1]
        dpi = float(layout.get("dpi") or 150.0)
        scale = 72.0 / dpi
        return float(top) * scale, float(bottom) * scale
    return None


def notehead_hrefs(
    words: list[dict], uses: list[dict], *, minimum: int = 3, dominance: float = 0.8
) -> dict[str, str]:
    """Which SVG glyph references are printed noteheads, and which codepoint each one draws.

    Learned from the page itself: a word that carries exactly one notehead codepoint and has
    exactly one ``<use>`` at its left edge pairs the two.  A reference is claimed only when it
    paired at least ``minimum`` times and one codepoint owns ``dominance`` of those votes, so a
    glyph that happens to sit beside one word is not classified from a single look.
    """
    from .glyph_inventory import BASELINE_X_TOLERANCE, BASELINE_Y_TOLERANCE

    votes: dict[str, dict[str, int]] = {}
    for word in words:
        codepoints = _notehead_codepoints(word)
        if len(codepoints) != 1:
            continue
        low = float(word["y0"]) - BASELINE_Y_TOLERANCE
        high = float(word["y1"]) + BASELINE_Y_TOLERANCE
        near = [
            use
            for use in uses
            if abs(float(use["x"]) - float(word["x0"])) <= BASELINE_X_TOLERANCE
            and low <= float(use["y"]) <= high
        ]
        if len(near) != 1:
            continue
        bucket = votes.setdefault(str(near[0]["href"]), {})
        bucket[codepoints[0]] = bucket.get(codepoints[0], 0) + 1
    claimed: dict[str, str] = {}
    for href, counts in votes.items():
        total = sum(counts.values())
        if total < minimum:
            continue
        codepoint, votes_for = max(counts.items(), key=lambda item: item[1])
        if votes_for / total >= dominance:
            claimed[href] = codepoint
    return claimed


def printed_noteheads(words: list[dict], svg: str, *, minimum: int = 3) -> list[dict]:
    """Every printed notehead of a page, read from the SVG instead of from word boxes.

    ``pdftotext`` reports one box per word, so a beamed group can arrive as two boxes carrying
    five heads, and a chord's members share a single box with one y for all of them.  The SVG draws
    each head as its own ``<use>`` with its own baseline, which is the resolution a per-note pitch
    or rhythm needs.  The heads are the glyph references :func:`notehead_hrefs` learned from this
    page's own words.
    """
    from .glyph_inventory import svg_uses

    uses = svg_uses(svg)
    hrefs = notehead_hrefs(words, uses, minimum=minimum)
    return [{**use, "codepoint": hrefs[use["href"]]} for use in uses if use["href"] in hrefs]


def locate_unmatched_noteheads(
    bbox_html: str,
    dets_dir,
    *,
    musicxml_dir=None,
    score_counts: dict | None = None,
    musicxml_path=None,
) -> dict:
    """Where the printed noteheads the OMR has no detection for sit in the score.

    A page count that disagrees with the score only says that *some* note is missing; pairing
    each printed notehead with a detection says which.  For every page with detections the
    noteheads without one are placed on the page layout (system, staff, measure, estimated beat),
    using the raster the detections were made from so the cells and the boxes share one image.
    ``measure`` is ``None`` without ``musicxml_dir`` or when the page's cell count does not match
    its MusicXML.  A notehead listed here was not *detected*; whether the score still lacks it is
    a separate question answered by the page totals (corrections may have restored it).

    With ``score_counts`` (pitched notes per ``(measure, staff)``, see
    :func:`_count_score_notes`) the note detections are also counted per measure and staff, and
    ``measures_short`` lists the cells where the OMR detected more notes than the score holds:
    a note that was detected but did not survive into the MusicXML.
    """
    from .bbox_probe import (
        detection_image,
        detection_dpi,
        discover_detection_paths,
        load_detections,
        px_per_pt,
    )
    from .page_layout import build_layout, locate

    words = parse_bbox_words(bbox_html)
    noteheads = [
        {**word, "codepoints": codepoints}
        for word in words
        for codepoints in [_notehead_codepoints(word)]
        if codepoints
    ]
    clefs: dict[tuple[int, int], str] = {}
    fifths: dict[int, int] = {}
    if musicxml_path is not None:
        from .core.document import Document

        clefs, fifths = _staff_context(Document.load(musicxml_path))
    pages: list[dict] = []
    unmatched_all: list[dict] = []
    detected: dict[tuple[int, int], int] = {}
    for page, dets_path in sorted(discover_detection_paths(dets_dir).items()):
        page_words = [word for word in noteheads if word["page"] == page]
        if not page_words:
            continue
        detections = load_detections(dets_path)
        scale = px_per_pt(detection_dpi(dets_path))
        unmatched, spare, y_offset = match_printed_noteheads(page_words, detections, scale)
        layout = None
        raster = detection_image(dets_path)
        if musicxml_dir and raster is not None:
            try:
                layout = build_layout(
                    raster,
                    page=page,
                    dets_dir=dets_dir,
                    musicxml_dir=musicxml_dir,
                    words=[word for word in words if word["page"] == page],
                )
            except (OSError, RuntimeError, ValueError) as error:
                pages.append({"page": page, "layout_error": str(error)})
        calibrated = y_offset if y_offset is not None else 0.0
        for word in unmatched:
            entry = {
                "page": page,
                "bbox": [round(value, 1) for value in (word["x0"], word["y0"], word["x1"], word["y1"])],
                "x": round((word["x0"] + word["x1"]) / 2, 1),
                "y": round((word["y0"] + word["y1"]) / 2 + calibrated, 1),
                "codepoints": [f"U+{ord(ch):04X}" for ch in word["codepoints"]],
                "missing": word["missing"],
            }
            if layout is not None and layout.get("count_ok") is not False:
                placed = locate(entry["x"], entry["y"], layout, prefer_nearest_staff=True)
                entry.update(
                    {
                        key: placed.get(key)
                        for key in (
                            "system",
                            "staff",
                            "staff_position",
                            "staff_ambiguous",
                            "measure",
                            "beat_estimate",
                        )
                    }
                )
                entry["pitch"] = _pitch_of(
                    entry, placed, layout, clefs, fifths
                )
            unmatched_all.append(entry)
        if layout is not None and score_counts is not None:
            for key, count in _detections_per_cell(detections, layout).items():
                detected[key] = detected.get(key, 0) + count
        pages.append(
            {
                "page": page,
                "printed_noteheads": sum(len(word["codepoints"]) for word in page_words),
                "note_detections": sum(
                    1
                    for item in detections
                    if str(item.get("cls") or "").lower().startswith(NOTE_DETECTION_PREFIX)
                ),
                "noteheads_without_detection": sum(word["missing"] for word in unmatched),
                "detections_without_notehead": spare,
                "y_offset": round(y_offset, 2) if y_offset is not None else None,
            }
        )
    measures_short = [
        {"measure": measure, "staff": staff, "detections": count, "score_notes": score_counts.get((measure, staff), 0)}
        for (measure, staff), count in sorted(detected.items())
        if count > score_counts.get((measure, staff), 0)
    ] if score_counts is not None else []
    return {"pages": pages, "unmatched": unmatched_all, "measures_short": measures_short}


def _attach_score_counts(detail: dict, notes_by_page: dict[int, int]) -> None:
    """Add each page's score note count, so the page says whether a note is still missing.

    The detections are the OMR's raw output; corrections may since have added printed notes, so
    "missing" is judged between what the page prints and what the score holds.
    """
    for row in detail["pages"]:
        score = notes_by_page.get(row["page"])
        row["score_notes"] = score
        if score is not None:
            row["still_missing"] = row["printed_noteheads"] - score


def _count_musicxml_notes(
    musicxml_path: str | Path, *, pages_dir: str | Path | None = None
) -> tuple[dict[int, int], dict[int, int], int]:
    """Return ``(pitched_notes_by_page, tie_stops_by_page, total_pitched_notes)``."""
    doc = Document.load(musicxml_path)
    measure_to_page: dict[int, int] = {}
    if pages_dir is not None:
        for entry in page_measure_ranges(pages_dir):
            for num in range(entry["start_measure"], entry["end_measure"] + 1):
                measure_to_page[num] = entry["page"]

    notes_by_page: Counter[int] = Counter()
    tie_stops_by_page: Counter[int] = Counter()
    total = 0
    for _part_id, _part, number, measure in doc.iter_part_measures():
        page_num = measure_to_page.get(number, 1)
        for note in measure.findall("note"):
            if note.find("rest") is not None or note.find("pitch") is None:
                continue
            total += 1
            notes_by_page[page_num] += 1
            if any(t.get("type") == "stop" for t in note.findall("tie")):
                tie_stops_by_page[page_num] += 1
    return dict(notes_by_page), dict(tie_stops_by_page), total


#: How far from a printed notehead a score onset may sit and still be "the chord it belongs to".
#: The beat of an entry is an x-derived estimate, so a quarter beat either way is normal.
ONSET_TOLERANCE_BEATS = 0.5


def _note_pitch(note) -> str | None:
    """``C#5``-style name of a MusicXML ``<note>``, or ``None`` for a rest."""
    pitch = note.find("pitch")
    if pitch is None:
        return None
    step = (pitch.findtext("step") or "").strip()
    if not step:
        return None
    try:
        alter = int(float(pitch.findtext("alter") or 0))
    except ValueError:
        alter = 0
    accidental = "#" * alter if alter > 0 else "b" * (-alter)
    return f"{step}{accidental}{pitch.findtext('octave') or '4'}"


def score_onsets(musicxml_path) -> dict[tuple[int, int], dict[float, set[str]]]:
    """Pitches of the score per ``(measure, staff)`` and onset in quarter beats.

    A printed notehead without a detection is only restorable as a chord member when the score
    already holds the chord it belongs to, so the onsets are what the proposer matches against.
    """
    from .core.document import Document, measure_slots

    doc = Document.load(musicxml_path)
    onsets: dict[tuple[int, int], dict[float, set[str]]] = {}
    for _part_id, part, number, measure in doc.iter_part_measures():
        divisions = doc.effective_divisions(measure, part)
        if not divisions:
            continue
        for index, onset, tag, staff, _chord in measure_slots(measure):
            if tag != "note":
                continue
            name = _note_pitch(measure[index])
            if name is None:
                continue
            staff_id = int(staff) if str(staff).isdigit() else 1
            beat = round(onset / divisions * 4.0) / 4.0
            # A chord member shares its head's onset, so the set collects the whole chord and the
            # dict key stays the one onset: the proposer needs both the onset and its pitches.
            onsets.setdefault((int(number), staff_id), {}).setdefault(beat, set()).add(name)
    return onsets


def propose_notehead_corrections(report: dict, musicxml_path) -> dict:
    """Turn the printed noteheads the OMR never detected into proposed ``add`` corrections.

    Only the case that can be decided without guessing a duration is emitted: the notehead sits at
    the onset of a chord the score already holds and adds a pitch that chord lacks, so the
    correction is ``kind: add`` with ``chord: true`` and the member takes the chord's own duration.
    Everything else -- an ambiguous onset, a pitch the score already has, a page whose clef or staff
    could not be read -- goes to ``needs_crop`` with the reason, never into the score.

    The proposals are a review queue: each keeps its page, bbox and evidence, and a reviewer accepts
    them with ``notation_patches.py accept --corrections`` before they are applied.
    """
    onsets = score_onsets(musicxml_path)
    detail = report.get("detail") or {}
    corrections: list[dict] = []
    needs_crop: list[dict] = []
    for entry in detail.get("unmatched") or []:
        pitch = entry.get("pitch")
        measure = entry.get("measure")
        staff = entry.get("staff")
        beat = entry.get("beat_estimate")
        base = {
            "page": entry.get("page"),
            "measure": measure,
            "staff": staff,
            "bbox": entry.get("bbox"),
        }
        if pitch is None or measure is None or staff is None or beat is None:
            needs_crop.append(
                {
                    **base,
                    "pitch": pitch,
                    "reason": "the page layout, staff or clef/key of this notehead could not be read",
                }
            )
            continue
        if entry.get("staff_ambiguous"):
            needs_crop.append(
                {
                    **base,
                    "pitch": pitch,
                    "reason": "the notehead lies between staves and its staff attribution is ambiguous",
                }
            )
            continue
        groups = onsets.get((int(measure), int(staff)), {})
        near = sorted(onset for onset in groups if abs(onset - float(beat)) <= ONSET_TOLERANCE_BEATS)
        if len(near) != 1:
            needs_crop.append(
                {
                    **base,
                    "pitch": pitch,
                    # The onsets in range and what each holds: the crop tells the reviewer which
                    # chord the head belongs to, and this saves re-running the whole audit to see
                    # what the alternatives were.
                    "candidates": [
                        {"beat": onset, "pitches": sorted(groups[onset])} for onset in near
                    ],
                    "reason": (
                        "no unambiguous score onset near the printed notehead "
                        f"({len(near)} candidate onset(s) within {ONSET_TOLERANCE_BEATS:g} beat)"
                    ),
                }
            )
            continue
        onset = near[0]
        chord = groups[onset]
        if pitch in chord:
            needs_crop.append(
                {
                    **base,
                    "pitch": pitch,
                    "reason": "the score already holds that pitch at this onset",
                }
            )
            continue
        corrections.append(
            {
                "kind": "add",
                "pitch": pitch,
                "chord": True,
                "measure": int(measure),
                "beat": onset,
                "staff": int(staff),
                "page": entry.get("page"),
                "bbox": entry.get("bbox"),
                "status": "proposed",
                "confidence": 0.6,
                "evidence": (
                    f"printed {entry['codepoints'][0]} notehead at beat ~{float(beat):g} on staff "
                    f"{staff} with no OMR detection; the score holds {sorted(chord)} at {onset:g}, so "
                    "the page prints one more chord member there"
                ),
                "source": "notehead-audit",
            }
        )
    return {
        "schema": "scorepipe-notehead-corrections/v1",
        "source_pdf": report.get("pdf"),
        "musicxml": str(musicxml_path),
        "corrections": corrections,
        "needs_crop": needs_crop,
    }


def audit_pdf_noteheads(
    pdf_path: str | Path,
    *,
    musicxml_path: str | Path | None = None,
    pages_dir: str | Path | None = None,
    pdftotext: str | None = None,
    dets_dir: str | Path | None = None,
) -> dict:
    """Run ``pdftotext -bbox`` on ``pdf_path`` and optionally compare against MusicXML counts.

    With ``dets_dir`` (the OMR detection JSON files) the audit also pairs every printed notehead
    with a detection and reports, under ``detail``, the ones the OMR has no detection for and
    where they sit in the score (see :func:`locate_unmatched_noteheads`).
    """
    exe = pdftotext or shutil.which("pdftotext")
    if not exe:
        raise RuntimeError("pdftotext not found; install poppler or pass --pdftotext")
    pdf = Path(pdf_path)
    if not pdf.is_file():
        raise RuntimeError(f"PDF not found: {pdf}")
    with ascii_safe_path(pdf) as safe_pdf:
        result = run_tool([exe, "-bbox", str(safe_pdf), "-"], what="pdftotext -bbox", timeout=120.0)
    if result.returncode != 0:
        raise RuntimeError(f"pdftotext failed ({result.returncode}): {result.stderr.strip()}")

    report = parse_bbox_noteheads(result.stdout)
    report["pdf"] = str(pdf)
    if dets_dir:
        report["detail"] = locate_unmatched_noteheads(
            result.stdout,
            dets_dir,
            musicxml_dir=pages_dir,
            score_counts=_count_score_notes(musicxml_path) if musicxml_path else None,
            musicxml_path=musicxml_path,
        )

    if musicxml_path is not None:
        notes_by_page, tie_stops_by_page, total_omr = _count_musicxml_notes(
            musicxml_path, pages_dir=pages_dir
        )
        report["musicxml"] = str(musicxml_path)
        report["total_omr_notes"] = total_omr
        report["total_omr_tie_stops"] = sum(tie_stops_by_page.values())
        if report["vector_layer"]:
            report["total_diff"] = total_omr - report["total_pdf_noteheads"]
            possible_drop_pages: list[int] = []
            for row in report["pages"]:
                p = row["page"]
                omr_n = notes_by_page.get(p, 0) if pages_dir is not None else (
                    total_omr if len(report["pages"]) == 1 else None
                )
                tie_n = tie_stops_by_page.get(p, 0) if pages_dir is not None else (
                    sum(tie_stops_by_page.values()) if len(report["pages"]) == 1 else None
                )
                row["omr_notes"] = omr_n
                row["omr_tie_stops"] = tie_n
                if omr_n is not None:
                    row["diff"] = omr_n - row["pdf_noteheads"]
                    row["possible_dropped_notes"] = omr_n < row["pdf_noteheads"]
                    if row["possible_dropped_notes"]:
                        possible_drop_pages.append(p)
            report["pages_with_possible_drops"] = possible_drop_pages
        if "detail" in report:
            _attach_score_counts(report["detail"], notes_by_page)
    return report
