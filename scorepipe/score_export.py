"""Deterministic downstream score exports: MIDI, individual parts, and concert-pitch C-score.

All XML transformations are non-mutating: the semantic master ``score.musicxml`` is never
overwritten.  MIDI and per-part ``.mscz`` exports delegate to the existing MuseScore 4 CLI
wrapper (:func:`scorepipe.mscz_export.convert`) with zero additional external dependencies.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from xml.etree import ElementTree

from .core.document import Document
from .mscz_export import convert as _musescore_convert

_STEP_TO_SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_STEP_ORDER = ("C", "D", "E", "F", "G", "A", "B")
_ENHARMONIC = (
    ("C", 0),
    ("C", 1),
    ("D", 0),
    ("E", -1),
    ("E", 0),
    ("F", 0),
    ("F", 1),
    ("G", 0),
    ("A", -1),
    ("A", 0),
    ("B", -1),
    ("B", 0),
)
_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_HEADER_TAGS = ("work", "movement-number", "movement-title", "identification", "defaults", "credit")


def _safe_slug(name: str, fallback: str) -> str:
    slug = _SLUG_RE.sub("_", name.strip()).strip("_")
    return slug[:48] or fallback


def _transpose_pitch(
    step: str, alter: int, octave: int, *, diatonic: int, chromatic: int, octave_change: int = 0
) -> tuple[str, int, int]:
    """Shift a written pitch by ``<transpose>`` to its sounding concert pitch."""
    total_chrom = chromatic + 12 * octave_change
    total_diat = diatonic + 7 * octave_change
    if total_chrom == 0 and total_diat == 0:
        return step, alter, octave

    src_midi = (octave + 1) * 12 + _STEP_TO_SEMITONE[step] + alter
    dst_midi = src_midi + total_chrom

    if total_diat != 0:
        src_idx = _STEP_ORDER.index(step)
        dst_diat_abs = octave * 7 + src_idx + total_diat
        dst_oct, dst_step_idx = divmod(dst_diat_abs, 7)
        dst_step = _STEP_ORDER[dst_step_idx]
        natural_midi = (dst_oct + 1) * 12 + _STEP_TO_SEMITONE[dst_step]
        dst_alt = dst_midi - natural_midi
    else:
        dst_step, dst_alt = _ENHARMONIC[dst_midi % 12]
        dst_oct = (dst_midi - _STEP_TO_SEMITONE[dst_step] - dst_alt) // 12 - 1

    # Normalize triple+ accidentals to clean enharmonic spelling.
    if dst_alt > 2 or dst_alt < -2:
        dst_step, dst_alt = _ENHARMONIC[dst_midi % 12]
        dst_oct = (dst_midi - _STEP_TO_SEMITONE[dst_step] - dst_alt) // 12 - 1

    return dst_step, dst_alt, dst_oct


def _transpose_fifths(written_fifths: int, chromatic: int) -> int:
    delta = (chromatic * 7) % 12
    if delta > 6:
        delta -= 12
    raw = written_fifths + delta
    while raw > 7:
        raw -= 12
    while raw < -7:
        raw += 12
    return raw


def _parse_transpose(transpose_el: ElementTree.Element) -> tuple[int, int, int]:
    def _int_text(tag: str) -> int:
        raw = transpose_el.findtext(tag)
        try:
            return int(raw.strip()) if raw else 0
        except ValueError:
            return 0

    return (
        _int_text("diatonic"),
        _int_text("chromatic"),
        _int_text("octave-change"),
    )


def concert_pitch_document(doc: Document) -> tuple[Document, dict]:
    """Return a non-mutating concert-pitch (C-score) copy of ``doc`` and a summary dict."""
    root = copy.deepcopy(doc.root)
    concert = Document(root)
    notes_transposed = 0
    keys_transposed = 0
    transposed_parts: list[str] = []

    for part in concert.parts():
        part_id = part.get("id") or "P1"
        active = (0, 0, 0)  # (diatonic, chromatic, octave_change)
        part_changed = False

        for measure in concert.part_measures(part):
            for attrs in measure.findall("attributes"):
                tr = attrs.find("transpose")
                if tr is not None:
                    active = _parse_transpose(tr)
                    attrs.remove(tr)
                diat, chrom, oct_chg = active
                if chrom != 0:
                    for key_el in attrs.findall("key"):
                        fifths_el = key_el.find("fifths")
                        if fifths_el is not None and fifths_el.text:
                            try:
                                old_f = int(fifths_el.text.strip())
                            except ValueError:
                                continue
                            new_f = _transpose_fifths(old_f, chrom)
                            if new_f != old_f:
                                fifths_el.text = str(new_f)
                                keys_transposed += 1
                                part_changed = True

            diat, chrom, oct_chg = active
            if diat == 0 and chrom == 0 and oct_chg == 0:
                continue

            for note in measure.findall("note"):
                if note.find("unpitched") is not None or note.find("rest") is not None:
                    continue
                pitch = note.find("pitch")
                if pitch is None:
                    continue
                step = (pitch.findtext("step") or "").strip().upper()
                oct_text = pitch.findtext("octave")
                if step not in _STEP_TO_SEMITONE or not oct_text:
                    continue
                try:
                    octave = int(oct_text.strip())
                    alter = int(float((pitch.findtext("alter") or "0").strip()))
                except ValueError:
                    continue
                new_step, new_alter, new_oct = _transpose_pitch(
                    step, alter, octave, diatonic=diat, chromatic=chrom, octave_change=oct_chg
                )
                step_el = pitch.find("step")
                oct_el = pitch.find("octave")
                if step_el is not None:
                    step_el.text = new_step
                if oct_el is not None:
                    oct_el.text = str(new_oct)
                alter_el = pitch.find("alter")
                if new_alter:
                    if alter_el is None:
                        alter_el = ElementTree.Element("alter")
                        pitch.insert(1, alter_el)
                    alter_el.text = str(new_alter)
                elif alter_el is not None:
                    pitch.remove(alter_el)
                # Drop stale written accidental markers so notation software computes concert accidentals cleanly.
                for acc in note.findall("accidental"):
                    note.remove(acc)
                notes_transposed += 1
                part_changed = True

        if part_changed:
            transposed_parts.append(part_id)

    concert.invalidate()
    return concert, {
        "transposed_parts": transposed_parts,
        "notes_transposed": notes_transposed,
        "keys_transposed": keys_transposed,
    }


def export_concert_score(
    musicxml_path: str | Path,
    out_path: str | Path,
) -> dict:
    """Write a concert-pitch MusicXML copy of ``musicxml_path`` to ``out_path``."""
    doc = Document.load(musicxml_path)
    concert, summary = concert_pitch_document(doc)
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    concert.save(dest)
    return {"path": str(dest), **summary}


def export_midi(
    score_path: str | Path,
    midi_out: str | Path,
    *,
    musescore: str | None = None,
) -> Path:
    """Export a standard MIDI (``.mid``) file via MuseScore 4 CLI."""
    dest = Path(midi_out)
    _musescore_convert(score_path, dest, musescore=musescore)
    return dest


def split_parts(
    musicxml_path: str | Path,
    out_dir: str | Path,
    *,
    musescore: str | None = None,
    export_mscz: bool = False,
) -> list[dict]:
    """Split a MusicXML score into one standalone MusicXML (and optional ``.mscz``) per ``<part>``."""
    doc = Document.load(musicxml_path)
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    score_parts: dict[str, ElementTree.Element] = {}
    part_list = doc.root.find("part-list")
    if part_list is not None:
        for sp in part_list.findall("score-part"):
            pid = sp.get("id")
            if pid:
                score_parts[pid] = sp

    header_nodes = [
        child for child in doc.root if child.tag in _HEADER_TAGS
    ]
    version = doc.root.get("version") or "4.0"

    results: list[dict] = []
    for idx, part in enumerate(doc.parts(), start=1):
        part_id = part.get("id") or f"P{idx}"
        sp = score_parts.get(part_id)
        part_name = (sp.findtext("part-name") if sp is not None else None) or part_id
        slug = _safe_slug(part_name, part_id)

        part_root = ElementTree.Element("score-partwise", {"version": version})
        for node in header_nodes:
            part_root.append(copy.deepcopy(node))
        pl = ElementTree.SubElement(part_root, "part-list")
        if sp is not None:
            pl.append(copy.deepcopy(sp))
        else:
            fallback_sp = ElementTree.SubElement(pl, "score-part", {"id": part_id})
            ElementTree.SubElement(fallback_sp, "part-name").text = part_name
        part_root.append(copy.deepcopy(part))

        xml_out = out_root / f"{part_id}_{slug}.musicxml"
        Document(part_root).save(xml_out)

        mscz_out: Path | None = None
        if export_mscz and musescore:
            mscz_out = out_root / f"{part_id}_{slug}.mscz"
            _musescore_convert(xml_out, mscz_out, musescore=musescore)

        results.append(
            {
                "part": part_id,
                "name": part_name,
                "musicxml": str(xml_out),
                "mscz": str(mscz_out) if mscz_out is not None else None,
            }
        )
    return results
