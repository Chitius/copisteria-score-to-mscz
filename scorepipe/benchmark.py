"""Reusable ground-truth MusicXML/MSCZ benchmark evaluator for OMR & repair pipelines."""

from __future__ import annotations

import json
import math
import tempfile
from collections import Counter
from pathlib import Path
from typing import Sequence
from xml.etree import ElementTree

from .core.document import Document
from .core.invariants import VERIFIERS
from .core.pass_base import Context
from .core.process import MUSESCORE_TIMEOUT, ascii_safe_path, run_tool
from .discovery import find_musescore

_SPANNER_TAGS = ("octave-shift", "dynamics", "pedal", "wedge")


def _ensure_musicxml(path: str | Path, tmp_dir: Path, musescore: str | None = None) -> Path:
    src = Path(path)
    if src.suffix.lower() in (".musicxml", ".xml"):
        return src
    if src.suffix.lower() in (".mscz", ".mscx"):
        exe = find_musescore(musescore)
        if not exe:
            raise RuntimeError(f"MuseScore 4 is required to convert {src.name} to MusicXML for benchmarking")
        out_xml = tmp_dir / f"{src.stem}_golden.musicxml"
        with ascii_safe_path(src) as safe_src:
            completed = run_tool(
                [str(exe), "-f", "-o", str(out_xml), str(safe_src)],
                timeout=MUSESCORE_TIMEOUT,
                what="MuseScore MusicXML export",
            )
        if completed.returncode != 0 or not out_xml.is_file():
            raise RuntimeError(f"failed to export {src} to MusicXML ({completed.returncode})")
        return out_xml
    raise ValueError(f"unsupported score format for benchmark: {src}")


def _part_staff_count(part: ElementTree.Element) -> int:
    """Return the 1-based staff span of ``part`` so grand-staff & split-part scores align."""
    staves_nums = [
        int(el.text.strip())
        for el in part.findall(".//attributes/staves")
        if el.text and el.text.strip().isdigit()
    ]
    note_staves = [
        int(el.text.strip())
        for el in part.findall(".//note/staff")
        if el.text and el.text.strip().isdigit()
    ]
    return max([1, *staves_nums, *note_staves])


def _extract_note_streams(musicxml_path: Path) -> tuple[Counter, Counter, Counter, dict[str, int], int]:
    """Return ``(pitch_onset, pitch_onset_dur, pitch_only, mark_counts, measure_count)``."""
    root = ElementTree.parse(str(musicxml_path)).getroot()
    fallback_div = float(root.findtext(".//divisions") or 10080)
    pitch_onset: Counter = Counter()
    pitch_onset_dur: Counter = Counter()
    pitch_only: Counter = Counter()
    marks: Counter = Counter()
    measure_count = 0
    staff_offset = 0

    for p_idx, part in enumerate(root.findall("part"), start=1):
        part_staves = _part_staff_count(part)
        divisions = float(part.findtext(".//divisions") or fallback_div)
        for m_idx, measure in enumerate(part.findall("measure"), start=1):
            if p_idx == 1:
                measure_count += 1
            decl = measure.findtext("attributes/divisions")
            if decl:
                try:
                    v = float(decl)
                    if v > 0:
                        divisions = v
                except ValueError:
                    pass
            cursor = 0
            prev_start = 0
            for item in measure:
                if item.tag in ("backup", "forward"):
                    dur = int(item.findtext("duration") or 0)
                    cursor += -dur if item.tag == "backup" else dur
                    continue
                if item.tag == "direction":
                    for dt in item.findall("direction-type"):
                        for ch in dt:
                            if ch.tag in _SPANNER_TAGS:
                                if ch.tag in ("octave-shift", "pedal", "wedge") and ch.get("type") == "stop":
                                    continue
                                marks[ch.tag] += 1
                    continue
                if item.tag != "note":
                    continue
                dur = int(item.findtext("duration") or 0)
                is_chord = item.find("chord") is not None
                onset = prev_start if is_chord else cursor
                if not is_chord:
                    prev_start = onset
                    cursor += dur
                if item.find("rest") is not None:
                    continue
                step = item.findtext("pitch/step")
                octv = item.findtext("pitch/octave") or ""
                if not step:
                    continue
                alter = item.findtext("pitch/alter") or "0"
                try:
                    alt_val = int(float(alter))
                except ValueError:
                    alt_val = 0
                pitch = f"{step}{alt_val:+d}{octv}" if alt_val else f"{step}{octv}"
                staff_txt = (item.findtext("staff") or "1").strip()
                local_staff = int(staff_txt) if staff_txt.isdigit() else 1
                global_staff = staff_offset + local_staff
                on_q = round(onset / divisions * 32.0) / 32.0
                dur_q = round(dur / divisions * 32.0) / 32.0
                pitch_onset[(m_idx, global_staff, on_q, pitch)] += 1
                pitch_onset_dur[(m_idx, global_staff, on_q, dur_q, pitch)] += 1
                pitch_only[(m_idx, global_staff, pitch)] += 1
                if item.find("notations/slur[@type='start']") is not None:
                    marks["slur"] += 1
                if item.find("tie[@type='start']") is not None:
                    marks["tie"] += 1
        staff_offset += part_staves
    return pitch_onset, pitch_onset_dur, pitch_only, dict(marks), measure_count


def _prf(gold: Counter, cand: Counter) -> dict[str, float]:
    tp = sum((gold & cand).values())
    g_tot = sum(gold.values())
    c_tot = sum(cand.values())
    prec = tp / c_tot if c_tot else (1.0 if g_tot == 0 else 0.0)
    rec = tp / g_tot if g_tot else (1.0 if c_tot == 0 else 0.0)
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "tp": tp,
        "gold": g_tot,
        "cand": c_tot,
    }


def evaluate_pair(
    golden: str | Path,
    candidate: str | Path,
    *,
    name: str | None = None,
    musescore: str | None = None,
) -> dict:
    """Evaluate one ``(golden, candidate)`` score pair and return structured metrics."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        gold_xml = _ensure_musicxml(golden, tmp_dir, musescore=musescore)
        cand_xml = _ensure_musicxml(candidate, tmp_dir, musescore=musescore)
        g_po, g_pod, g_p, g_marks, g_m = _extract_note_streams(gold_xml)
        c_po, c_pod, c_p, c_marks, c_m = _extract_note_streams(cand_xml)

        cand_doc = Document.load(cand_xml)
        ctx = Context()
        violations = [v for checker in VERIFIERS for v in checker(cand_doc, ctx)]
        viol_counts = Counter(v.code for v in violations)
        dirty_measures = {v.measure for v in violations if v.measure is not None}
        clean_pct = ((c_m - len(dirty_measures)) / c_m * 100.0) if c_m else 100.0

    spanner_recall: dict[str, dict[str, float | int]] = {}
    for tag in (*_SPANNER_TAGS, "slur", "tie"):
        gv = int(g_marks.get(tag, 0))
        cv = int(c_marks.get(tag, 0))
        rec = min(cv, gv) / gv if gv > 0 else (1.0 if cv == 0 else 0.0)
        spanner_recall[tag] = {"gold": gv, "cand": cv, "recall_est": round(rec, 4)}

    return {
        "name": name or Path(candidate).stem,
        "golden": str(golden),
        "candidate": str(candidate),
        "golden_measures": g_m,
        "candidate_measures": c_m,
        "pitch_onset": _prf(g_po, c_po),
        "pitch_onset_duration": _prf(g_pod, c_pod),
        "pitch_only": _prf(g_p, c_p),
        "marks": spanner_recall,
        "verifier_total": len(violations),
        "verifier_by_code": dict(viol_counts),
        "clean_measure_pct": round(clean_pct, 2),
    }


def evaluate_suite(pairs: Sequence[dict], *, musescore: str | None = None) -> dict:
    """Evaluate a list of ``{"name": ..., "golden": ..., "candidate": ...}`` dicts."""
    results = [
        evaluate_pair(
            item["golden"],
            item["candidate"],
            name=item.get("name"),
            musescore=musescore,
        )
        for item in pairs
    ]
    n = len(results) or 1
    return {
        "scores": results,
        "macro_avg": {
            "pitch_onset_f1": round(sum(r["pitch_onset"]["f1"] for r in results) / n, 4),
            "pitch_onset_duration_f1": round(sum(r["pitch_onset_duration"]["f1"] for r in results) / n, 4),
            "pitch_only_f1": round(sum(r["pitch_only"]["f1"] for r in results) / n, 4),
            "clean_measure_pct": round(sum(r["clean_measure_pct"] for r in results) / n, 2),
            "total_verifiers": sum(r["verifier_total"] for r in results),
        },
    }


def format_comparison_markdown(baseline: dict, candidate: dict) -> str:
    """Format a Markdown comparison table between two :func:`evaluate_suite` results."""
    lines = [
        "| Score | Pitch+Onset F1 (Base -> New) | Exact Rhythm F1 (Base -> New) | Verifiers (Base -> New) | Clean % (Base -> New) |",
        "|---|---:|---:|---:|---:|",
    ]
    by_name = {item["name"]: item for item in baseline["scores"]}
    for item in candidate["scores"]:
        base = by_name.get(item["name"])
        if base is None:
            continue
        lines.append(
            f"| {item['name']} "
            f"| {base['pitch_onset']['f1']:.4f} -> {item['pitch_onset']['f1']:.4f} "
            f"| {base['pitch_onset_duration']['f1']:.4f} -> {item['pitch_onset_duration']['f1']:.4f} "
            f"| {base['verifier_total']} -> {item['verifier_total']} "
            f"| {base['clean_measure_pct']:.1f}% -> {item['clean_measure_pct']:.1f}% |"
        )
    bm = baseline["macro_avg"]
    cm = candidate["macro_avg"]
    lines.append(
        f"| **Macro Avg** "
        f"| **{bm['pitch_onset_f1']:.4f} -> {cm['pitch_onset_f1']:.4f}** "
        f"| **{bm['pitch_onset_duration_f1']:.4f} -> {cm['pitch_onset_duration_f1']:.4f}** "
        f"| **{bm['total_verifiers']} -> {cm['total_verifiers']}** "
        f"| **{bm['clean_measure_pct']:.1f}% -> {cm['clean_measure_pct']:.1f}%** |"
    )
    return "\n".join(lines)
