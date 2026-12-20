"""Zero-dependency interactive HTML proof viewer with side-by-side and optical-wipe modes.

Consumes the page reports and unannotated panel images produced by
:func:`scorepipe.proof_sheet.pipeline.review_sheets` and emits a standalone HTML file that
opens offline in any modern browser (``file://`` or ``http://``) with no external CDN, no
backend server, and no extra Python dependencies.

Modes:
- ``side``: delivered render and original scan side-by-side with synced measure boxes.
- ``wipe``: full-page optical curtain / opacity overlay between render and scan.
- ``measure``: per-measure auto-aligned optical wipe (crops and aligns one bar on both sides
  even when system breaks differ between the scan and the re-engraved score).

Reviewers can also flag bars in the browser and download ``triage-selection.json`` for
targeted follow-up inspection.
"""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
from typing import Sequence

from .compose import badge_label


def _encode_image_data_uri(path: Path) -> str | None:
    if not path.is_file():
        return None
    suffix = path.suffix.lower()
    mime = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(suffix, "image/png")
    raw = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{raw}"


def _image_ref(path: Path | None, base_dir: Path, *, embed: bool, asset_prefix: str = "") -> str | None:
    if path is None or not path.is_file():
        return None
    if embed:
        return _encode_image_data_uri(path)
    try:
        rel = path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        rel = path.name
    prefix = asset_prefix.strip("/")
    return f"{prefix}/{rel}" if prefix else rel


_STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def extract_viewer_score_data(
    musicxml_path: str | Path | None,
    report_path: str | Path | None = None,
) -> dict:
    """Extract compact per-measure notes/meta for WebAudio playback and report diagnostics."""
    notes_by_measure: dict[str, list[list[float | int]]] = {}
    tempo_by_measure: dict[str, float] = {}
    meta_by_measure: dict[str, dict] = {}
    diagnostics_by_measure: dict[str, list[dict]] = {}

    if musicxml_path is not None and Path(musicxml_path).is_file():
        try:
            from ..core.document import Document

            doc = Document.load(musicxml_path)
            parts = list(doc.iter_parts())
            for part_idx, (_pid, part) in enumerate(parts):
                cur_meter = "4/4"
                cur_key = 0
                cur_clefs: dict[str, str] = {}
                cur_tempo = 100.0
                for number, measure in enumerate(doc.part_measures(part), start=1):
                    ts = doc.time_signature(measure)
                    if ts is not None:
                        cur_meter = f"{int(round(ts[0]))}/{int(round(ts[1]))}"
                    fifths_txt = measure.findtext("attributes/key/fifths")
                    if fifths_txt is not None:
                        try:
                            cur_key = int(fifths_txt)
                        except ValueError:
                            pass
                    for clef_el in measure.findall("attributes/clef"):
                        st_no = clef_el.get("number") or "1"
                        sign = clef_el.findtext("sign") or "G"
                        line = clef_el.findtext("line") or ""
                        cur_clefs[st_no] = f"{sign}{line}"
                    for sound_el in measure.findall(".//sound"):
                        t_attr = sound_el.get("tempo")
                        if t_attr:
                            try:
                                val = float(t_attr)
                                if 20.0 <= val <= 360.0:
                                    cur_tempo = val
                            except ValueError:
                                pass
                    divisions = doc.effective_divisions(measure, part) or 1.0
                    events = doc.events(measure, divisions)
                    m_notes: list[list[float | int]] = []
                    for ev in events:
                        if ev.rest:
                            continue
                        step = ev.element.findtext("pitch/step")
                        oct_txt = ev.element.findtext("pitch/octave")
                        if not step or not oct_txt or step not in _STEP_SEMITONES:
                            continue
                        try:
                            octave = int(oct_txt)
                            alter = int(float(ev.element.findtext("pitch/alter") or 0))
                        except ValueError:
                            continue
                        midi = (octave + 1) * 12 + _STEP_SEMITONES[step] + alter
                        if not (21 <= midi <= 108):
                            continue
                        raw_staff = int(ev.staff) if str(ev.staff).isdigit() else 1
                        if part_idx == 0:
                            staff_num = raw_staff
                        else:
                            clef = cur_clefs.get(str(raw_staff), cur_clefs.get("1", "G2"))
                            staff_num = 2 if (raw_staff == 2 or clef == "F4") else 1
                        dur_q = max(0.0625, round(float(ev.duration), 3))
                        m_notes.append([round(float(ev.onset), 3), dur_q, midi, staff_num])
                    m_key = str(number)
                    if m_notes:
                        notes_by_measure.setdefault(m_key, []).extend(m_notes)
                    if part_idx == 0:
                        tempo_by_measure[m_key] = round(cur_tempo, 1)
                        meta_by_measure[m_key] = {
                            "meter": cur_meter,
                            "key": cur_key,
                            "clefs": dict(sorted(cur_clefs.items())),
                            "note_count": len(notes_by_measure.get(m_key, [])),
                        }
                    else:
                        if m_key not in tempo_by_measure and cur_tempo != 100.0:
                            tempo_by_measure[m_key] = round(cur_tempo, 1)
                        if m_key in meta_by_measure:
                            meta_by_measure[m_key]["note_count"] = len(notes_by_measure.get(m_key, []))
                        else:
                            meta_by_measure[m_key] = {
                                "meter": cur_meter,
                                "key": cur_key,
                                "clefs": dict(sorted(cur_clefs.items())),
                                "note_count": len(notes_by_measure.get(m_key, [])),
                            }
        except Exception:
            pass

    if report_path is not None and Path(report_path).is_file():
        try:
            rep = json.loads(Path(report_path).read_text(encoding="utf-8"))
            for kind, key in (("verifier", "verifier"), ("advisory", "advisories")):
                for item in rep.get(key) or []:
                    if not isinstance(item, dict) or item.get("measure") is None:
                        continue
                    m_key = str(int(item["measure"]))
                    diagnostics_by_measure.setdefault(m_key, []).append(
                        {
                            "kind": kind,
                            "code": str(item.get("code") or kind),
                            "detail": str(item.get("detail") or ""),
                        }
                    )
            for item in rep.get("inferred_ties") or []:
                if isinstance(item, dict) and item.get("measure") is not None:
                    m_key = str(int(item["measure"]))
                    diagnostics_by_measure.setdefault(m_key, []).append(
                        {
                            "kind": "inferred-tie",
                            "code": "inferred-tie",
                            "detail": str(item.get("detail") or item.get("note") or ""),
                        }
                    )
        except Exception:
            pass

    return {
        "notes_by_measure": notes_by_measure,
        "tempo_by_measure": tempo_by_measure,
        "meta_by_measure": meta_by_measure,
        "diagnostics_by_measure": diagnostics_by_measure,
    }


def _build_viewer_payload(
    reports: Sequence[dict],
    out_dir: Path,
    *,
    title: str | None = None,
    source_name: str | None = None,
    render_mode: str = "score-mscz",
    printed_offset: int = 0,
    embed_images: bool = False,
    asset_prefix: str = "",
    musicxml_path: str | Path | None = None,
    report_path: str | Path | None = None,
) -> dict:
    pages_payload: list[dict] = []
    issues_payload: list[dict] = []

    for page_index, report in enumerate(reports, start=1):
        viewer = report.get("viewer") or {}
        render_rel = viewer.get("render_image")
        scan_rel = viewer.get("scan_image")
        compare_path = Path(report.get("outputs", {}).get("image") or "") if report.get("outputs") else None

        render_path = (out_dir / render_rel) if render_rel else None
        scan_path = (out_dir / scan_rel) if scan_rel else None

        render_src = _image_ref(render_path, out_dir, embed=embed_images, asset_prefix=asset_prefix)
        scan_src = _image_ref(scan_path, out_dir, embed=embed_images, asset_prefix=asset_prefix)
        compare_src = _image_ref(compare_path, out_dir, embed=embed_images, asset_prefix=asset_prefix)

        cells = list(viewer.get("cells") or [])
        score_by_measure = {
            int(item["measure"]): item for item in (report.get("measure_scores") or []) if item.get("measure") is not None
        }
        red_set = {int(m) for m in (report.get("red") or [])}
        yellow_set = {int(m) for m in (report.get("yellow") or [])}
        length_set = {int(m) for m in (report.get("length_issues") or [])}

        if not cells:
            offset = int(report.get("offset") or 0)
            count = int(report.get("measures") or 0)
            for idx in range(count):
                measure = offset + idx + 1
                sc = score_by_measure.get(measure) or {}
                tier = "red" if measure in red_set else ("yellow" if measure in yellow_set else "none")
                cells.append(
                    {
                        "measure": measure,
                        "printed": measure - printed_offset if printed_offset else measure,
                        "label": badge_label(measure, printed_offset),
                        "tier": tier,
                        "length_issue": measure in length_set,
                        "score": float(sc.get("score") or 0.0),
                        "content_score": float(sc.get("content_score") or 0.0),
                        "symbols": int(sc.get("symbols") or 0),
                        "render_box": None,
                        "scan_box": None,
                    }
                )

        pages_payload.append(
            {
                "page": page_index,
                "stem": report.get("page") or f"page-{page_index}",
                "offset": int(report.get("offset") or 0),
                "measures": int(report.get("measures") or 0),
                "aligned": bool(report.get("aligned")),
                "partial": bool(report.get("partial")),
                "render_available": bool(report.get("render_available") and render_src),
                "render_src": render_src,
                "scan_src": scan_src,
                "compare_src": compare_src,
                "render_size": viewer.get("render_size"),
                "scan_size": viewer.get("scan_size"),
                "warnings": list(report.get("warnings") or []),
                "cells": cells,
            }
        )

        for cell in cells:
            tier = cell.get("tier") or "none"
            length_issue = bool(cell.get("length_issue"))
            if tier in ("red", "yellow") or length_issue:
                reasons = []
                if length_issue:
                    reasons.append("length")
                if tier in ("red", "yellow"):
                    reasons.append(tier)
                issues_payload.append(
                    {
                        "measure": int(cell["measure"]),
                        "label": str(cell.get("label") or cell["measure"]),
                        "page": page_index,
                        "stem": report.get("page") or f"page-{page_index}",
                        "tier": tier,
                        "length_issue": length_issue,
                        "reasons": reasons,
                        "score": float(cell.get("score") or 0.0),
                        "content_score": float(cell.get("content_score") or 0.0),
                        "symbols": int(cell.get("symbols") or 0),
                        "has_boxes": bool(cell.get("render_box") and cell.get("scan_box")),
                    }
                )

    issues_payload.sort(
        key=lambda item: (
            0 if item["length_issue"] else 1,
            0 if item["tier"] == "red" else (1 if item["tier"] == "yellow" else 2),
            -item["content_score"],
            -item["score"],
            item["measure"],
        )
    )

    score_data = extract_viewer_score_data(musicxml_path, report_path)
    return {
        "schema": "scorepipe-review-viewer/v1",
        "title": title or source_name or "Score Proof Viewer",
        "source": source_name or "",
        "render_mode": render_mode,
        "printed_offset": printed_offset,
        "page_count": len(pages_payload),
        "issue_count": len(issues_payload),
        "red_count": sum(1 for item in issues_payload if item["tier"] == "red"),
        "yellow_count": sum(1 for item in issues_payload if item["tier"] == "yellow"),
        "length_count": sum(1 for item in issues_payload if item["length_issue"]),
        "pages": pages_payload,
        "issues": issues_payload,
        **score_data,
    }


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__TITLE__ - Proof Viewer</title>
<style>
  :root {
    --bg: #f4f2ec;
    --panel: #ffffff;
    --ink: #1e2329;
    --muted: #5d6672;
    --border: #ddd8cc;
    --accent: #0f766e;
    --accent-soft: #e6f4f2;
    --red: #d62728;
    --red-soft: #fdeaea;
    --yellow: #c78b00;
    --yellow-soft: #fef6dc;
    --blue: #2563eb;
    --blue-soft: #e8f0fe;
  }
  html.dark {
    --bg: #14171c;
    --panel: #1c2128;
    --ink: #e6edf3;
    --muted: #9aa4b2;
    --border: #30363d;
    --accent: #14b8a6;
    --accent-soft: #123331;
    --red: #f87171;
    --red-soft: #3b1c1c;
    --yellow: #fbbf24;
    --yellow-soft: #3b2f13;
    --blue: #60a5fa;
    --blue-soft: #1a2842;
  }
  html.dark .issue-row, html.dark .pane, html.dark .wipe-card, html.dark .wipe-box { background: var(--panel); }
  html.dark .side-foot, html.dark .subbar, html.dark .wipe-labels { background: #181c23; }
  html.dark .inspector-card { background: #181c23; }
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; background: var(--bg); color: var(--ink); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; font-size: 13px; }
  .shell { display: grid; grid-template-rows: 52px 1fr; height: 100vh; overflow: hidden; }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 0 16px; background: var(--panel); border-bottom: 1px solid var(--border);
  }
  .brand { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
  .brand h1 { margin: 0; font-size: 15px; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .brand .meta { color: var(--muted); font-size: 12px; white-space: nowrap; }
  .toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: nowrap; }
  .seg { display: inline-flex; border: 1px solid var(--border); border-radius: 7px; overflow: hidden; background: var(--bg); }
  .seg button {
    border: 0; background: transparent; padding: 6px 11px; cursor: pointer; color: var(--muted);
    font-size: 12px; font-weight: 500;
  }
  .seg button.active { background: var(--ink); color: #fff; }
  .btn {
    border: 1px solid var(--border); background: var(--panel); color: var(--ink);
    padding: 6px 10px; border-radius: 7px; cursor: pointer; font-size: 12px; font-weight: 500;
    white-space: nowrap;
  }
  .btn:hover { background: var(--bg); }
  .btn.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn.primary:hover { filter: brightness(0.94); }
  .main { display: grid; grid-template-columns: 280px 1fr; min-height: 0; }
  aside {
    background: var(--panel); border-right: 1px solid var(--border);
    display: flex; flex-direction: column; min-height: 0;
  }
  .side-top { padding: 12px; border-bottom: 1px solid var(--border); display: flex; flex-direction: column; gap: 8px; }
  .stats { display: flex; gap: 6px; flex-wrap: wrap; }
  .pill {
    display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 999px;
    font-size: 11px; font-weight: 600; border: 1px solid transparent; cursor: pointer; background: var(--bg); color: var(--muted);
  }
  .pill.active { border-color: var(--ink); color: var(--ink); }
  .pill.red { background: var(--red-soft); color: var(--red); }
  .pill.yellow { background: var(--yellow-soft); color: var(--yellow); }
  .pill.len { background: var(--blue-soft); color: var(--blue); }
  .pill.marked { background: var(--accent-soft); color: var(--accent); }
  .page-nav { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .page-nav select { flex: 1; padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel); color: var(--ink); font-size: 12px; }
  .issue-list { overflow-y: auto; flex: 1; padding: 8px; display: flex; flex-direction: column; gap: 5px; }
  .issue-row {
    display: grid; grid-template-columns: auto 1fr auto; align-items: center; gap: 8px;
    padding: 7px 9px; border: 1px solid var(--border); border-radius: 7px; cursor: pointer; background: #fff;
  }
  .issue-row:hover { border-color: #b7b0a0; background: #faf9f5; }
  .issue-row.active { border-color: var(--accent); background: var(--accent-soft); }
  .badge {
    display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 11px; font-weight: 700;
  }
  .badge.red { background: var(--red); color: #fff; }
  .badge.yellow { background: var(--yellow); color: #fff; }
  .badge.len { background: var(--blue); color: #fff; }
  .badge.plain { background: #e5e7eb; color: var(--ink); }
  .issue-meta { color: var(--muted); font-size: 11px; }
  .side-foot { padding: 10px 12px; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px; background: #faf9f6; }
  .inspector-card { padding: 7px 9px; border: 1px solid var(--border); border-radius: 6px; background: #fff; font-size: 11px; display: flex; flex-direction: column; gap: 4px; max-height: 120px; overflow-y: auto; }
  .diag-item { color: var(--muted); line-height: 1.3; }
  .diag-item strong { color: var(--red); }
  .note-input { width: 100%; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font-size: 12px; background: var(--panel); color: var(--ink); }
  .stage-wrap { display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
  .subbar {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 8px 14px; background: #faf9f6; border-bottom: 1px solid var(--border); flex-wrap: wrap;
  }
  .ctrl-group { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .ctrl-group label { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
  .stage { flex: 1; overflow: auto; padding: 16px; display: flex; justify-content: center; align-items: flex-start; }
  .side-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; width: 100%; max-width: 1700px; }
  .pane { background: #fff; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; box-shadow: 0 2px 10px rgba(0,0,0,0.04); }
  .pane-head { padding: 7px 12px; border-bottom: 1px solid var(--border); font-size: 12px; font-weight: 600; color: var(--muted); display: flex; justify-content: space-between; }
  .pane-body { position: relative; line-height: 0; }
  .pane-body img { width: 100%; height: auto; display: block; user-select: none; }
  .overlay-svg { position: absolute; inset: 0; width: 100%; height: 100%; }
  .cell-rect { cursor: pointer; transition: fill-opacity 0.1s; }
  .cell-rect:hover { stroke-width: 3; }
  .wipe-card {
    position: relative; background: #fff; border: 1px solid var(--border); border-radius: 8px;
    box-shadow: 0 2px 14px rgba(0,0,0,0.06); overflow: hidden; max-width: 1200px; width: 100%;
  }
  .wipe-box { position: relative; width: 100%; user-select: none; cursor: ew-resize; background: #fff; }
  .wipe-box canvas { display: block; width: 100%; height: auto; }
  .wipe-top-wrap { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
  .wipe-handle {
    position: absolute; top: 0; bottom: 0; width: 2px; background: var(--accent);
    pointer-events: none; box-shadow: 0 0 0 1px rgba(255,255,255,0.8);
  }
  .wipe-handle::after {
    content: "\\2194"; position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%);
    width: 26px; height: 26px; border-radius: 999px; background: var(--accent); color: #fff;
    display: flex; align-items: center; justify-content: center; font-size: 13px; font-weight: 700;
    box-shadow: 0 2px 6px rgba(0,0,0,0.22);
  }
  .wipe-labels {
    display: flex; justify-content: space-between; padding: 7px 12px;
    border-bottom: 1px solid var(--border); font-size: 12px; color: var(--muted); background: #faf9f6;
  }
  .empty-msg { padding: 36px; text-align: center; color: var(--muted); }
  .warn-banner { padding: 6px 14px; background: var(--yellow-soft); color: #7a5400; border-bottom: 1px solid #ead89c; font-size: 12px; display: none; }
</style>
</head>
<body>
<div class="shell">
  <header>
    <div class="brand">
      <h1 id="doc-title"></h1>
      <span class="meta" id="doc-meta"></span>
    </div>
    <div class="toolbar">
      <div class="seg" role="tablist" aria-label="View mode">
        <button data-mode="side" class="active" title="Shortcut: 1">Side-by-Side</button>
        <button data-mode="wipe" title="Shortcut: 2">Page Wipe</button>
        <button data-mode="measure" title="Shortcut: 3">Measure Wipe</button>
      </div>
      <button class="btn" id="btn-prev" title="Previous page (Left)">&larr; Prev</button>
      <button class="btn" id="btn-next" title="Next page (Right)">Next &rarr;</button>
      <button class="btn" id="btn-play" title="Play active bar (Space)">&#9654; Play Bar</button>
      <button class="btn" id="btn-play4" title="Play 4 bars (Shift+Space)">&#9654; 4 Bars</button>
      <button class="btn" id="btn-theme" title="Toggle Dark/Light (D)">Theme</button>
      <button class="btn" id="btn-lang" title="Switch language / 切换语言">中文</button>
      <button class="btn" id="btn-copy-cli" title="Copy page_probe triage CLI">Copy CLI</button>
      <button class="btn primary" id="btn-export">Export Triage (0)</button>
    </div>
  </header>

  <div class="main">
    <aside>
      <div class="side-top">
        <div class="page-nav">
          <select id="page-select"></select>
        </div>
        <div class="stats" id="filter-pills"></div>
      </div>
      <div class="issue-list" id="issue-list"></div>
      <div class="side-foot">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <strong id="active-bar-label">No bar selected</strong>
          <label style="display:inline-flex; align-items:center; gap:5px; cursor:pointer;">
            <input type="checkbox" id="mark-active-cb" /> <span id="lbl-mark-active">Mark (M)</span>
          </label>
        </div>
        <div class="inspector-card" id="inspector-card"></div>
        <div style="display:flex; gap:6px;">
          <input type="text" class="note-input" id="active-bar-note" placeholder="Optional note for this measure..." />
          <button class="btn" id="btn-clear-marks" title="Clear saved marks">Clear</button>
        </div>
      </div>
    </aside>

    <section class="stage-wrap">
      <div class="warn-banner" id="warn-banner"></div>
      <div class="subbar">
        <div class="ctrl-group">
          <label><input type="checkbox" id="chk-boxes" checked /> <span id="lbl-boxes">Measure boxes</span></label>
          <label><span id="lbl-zoom">Zoom</span> <input type="range" id="zoom-slider" min="50" max="300" value="100" /><span id="zoom-val">100%</span></label>
          <label><input type="checkbox" id="chk-loop" /> <span id="lbl-loop">Loop</span></label>
          <label><span id="lbl-tempo">Tempo</span> <input type="range" id="tempo-slider" min="50" max="150" value="100" /><span id="tempo-val">100%</span></label>
          <label><input type="checkbox" id="chk-rh" checked /> <span id="lbl-rh">RH</span></label>
          <label><input type="checkbox" id="chk-lh" checked /> <span id="lbl-lh">LH</span></label>
          <label id="wipe-ctrl-wrap" style="display:none;">
            <span id="lbl-wipe">Wipe</span> <input type="range" id="wipe-slider" min="0" max="100" value="50" />
            <span id="wipe-val">50%</span>
          </label>
          <label id="blend-ctrl-wrap" style="display:none;">
            <span id="lbl-style">Style</span>
            <select id="wipe-style">
              <option value="curtain">Curtain Split</option>
              <option value="opacity">Opacity Blend</option>
              <option value="diff">Red / Cyan Overlay</option>
              <option value="blink">Blink (550ms)</option>
            </select>
          </label>
          <label id="pad-ctrl-wrap" style="display:none;">
            <span id="lbl-pad">Padding</span>
            <input type="range" id="pad-slider" min="10" max="120" value="44" />
          </label>
        </div>
        <div class="ctrl-group" id="lbl-keys" style="color:var(--muted); font-size:11px;">
          Keys: 1/2/3 mode &middot; Space play &middot; B blink &middot; +/- zoom &middot; D theme &middot; [/] next issue &middot; M mark
        </div>
      </div>
      <div class="stage" id="stage"></div>
    </section>
  </div>
</div>

<script id="scorepipe-viewer-data" type="application/json">__DATA_JSON__</script>
<script>
(function () {
  const DATA = JSON.parse(document.getElementById("scorepipe-viewer-data").textContent);
  const LANG_STORAGE_KEY = "scorepipe_viewer_lang";
  const I18N = {
    en: {
      htmlLang: "en",
      langBtn: "中文",
      langTitle: "Switch language / 切换语言",
      modeSide: "Side-by-Side",
      modeSideTitle: "Shortcut: 1",
      modeWipe: "Page Wipe",
      modeWipeTitle: "Shortcut: 2",
      modeMeasure: "Measure Wipe",
      modeMeasureTitle: "Shortcut: 3",
      prev: "\u2190 Prev",
      prevTitle: "Previous page (Left)",
      next: "Next \u2192",
      nextTitle: "Next page (Right)",
      playBar: "\u25b6 Play Bar",
      playBarTitle: "Play active bar (Space)",
      play4: "\u25b6 4 Bars",
      play4Title: "Play 4 bars (Shift+Space)",
      stop: "\u25a0 Stop",
      noNotes: "No notes",
      theme: "Theme",
      themeTitle: "Toggle Dark/Light (D)",
      copyCli: "Copy CLI",
      copyCliTitle: "Copy page_probe triage CLI",
      copied: "Copied!",
      exportTriage: (n) => `Export Triage (${n})`,
      clear: "Clear",
      clearTitle: "Clear saved marks",
      boxes: "Measure boxes",
      zoom: "Zoom",
      loop: "Loop",
      tempo: "Tempo",
      rh: "RH",
      lh: "LH",
      wipe: "Wipe",
      style: "Style",
      pad: "Padding",
      styleCurtain: "Curtain Split",
      styleOpacity: "Opacity Blend",
      styleDiff: "Red / Cyan Overlay",
      styleBlink: "Blink (550ms)",
      keysHint: "Keys: 1/2/3 mode \u00b7 Space play \u00b7 B blink \u00b7 +/- zoom \u00b7 D theme \u00b7 [/] next issue \u00b7 M mark",
      meta: (d) => `${d.page_count} page(s) \u00b7 ${d.render_mode} \u00b7 ${d.red_count} priority / ${d.yellow_count} check / ${d.length_count} beats`,
      pageOpt: (p, start, end) => `Page ${p.page} (${p.stem}) \u00b7 m${start}-${end}`,
      filterIssues: (n) => `To Review (${n})`,
      filterRed: (n) => `Priority (${n})`,
      filterYellow: (n) => `Check (${n})`,
      filterLen: (n) => `Beats (${n})`,
      filterMarked: (n) => `Marked (${n})`,
      filterPage: "This Page",
      emptyFilter: "No measures in this filter.",
      scoreLabel: (v) => `score ${v}`,
      tierRed: "priority",
      tierYellow: "check",
      badgeBeats: "beats",
      badgeBeatsTitle: "Measure duration does not match time signature",
      noBar: "No bar selected",
      markActive: "Mark (M)",
      notePlaceholder: "Optional note for this measure...",
      keyPrefix: "key",
      notesCount: (n) => `${n} note(s)`,
      noAlerts: "No verifier/advisory alerts for this measure.",
      deliveredPane: (mode) => `Delivered Score (${mode})`,
      scanPane: (stem) => `Original Scan (${stem})`,
      leftLayer: "Left / Top layer:",
      rightLayer: "Right / Base layer:",
      deliveredShort: (mode) => `Delivered (${mode})`,
      deliveredRender: (label) => `m${label} \u00b7 Delivered Render`,
      scanMeasure: (label) => `m${label} \u00b7 Original Scan`,
      imgUnavailable: "Image unavailable",
      needBothPanels: "Both delivered render and original scan panels are required for optical wipe mode.",
      loadFail: "Could not load page panel images.",
      needMeasureCoords: "Select an aligned measure with both render and scan coordinates to use Measure Wipe mode.",
      noPages: "No pages available.",
      warnPrefix: (p) => `Page ${p} warnings: `,
    },
    zh: {
      htmlLang: "zh-CN",
      langBtn: "EN",
      langTitle: "切换语言 / Switch language",
      modeSide: "并排对照",
      modeSideTitle: "快捷键: 1",
      modeWipe: "整页擦除",
      modeWipeTitle: "快捷键: 2",
      modeMeasure: "单小节擦除",
      modeMeasureTitle: "快捷键: 3",
      prev: "\u2190 上一页",
      prevTitle: "上一页 (左方向键)",
      next: "下一页 \u2192",
      nextTitle: "下一页 (右方向键)",
      playBar: "\u25b6 播放小节",
      playBarTitle: "播放当前小节 (空格)",
      play4: "\u25b6 播 4 小节",
      play4Title: "连续播放 4 小节 (Shift+空格)",
      stop: "\u25a0 停止",
      noNotes: "无音符",
      theme: "主题",
      themeTitle: "切换暗色/亮色 (D)",
      copyCli: "复制命令",
      copyCliTitle: "复制 page_probe 分诊命令",
      copied: "已复制!",
      exportTriage: (n) => `导出待修 (${n})`,
      clear: "清空",
      clearTitle: "清空已保存的标记",
      boxes: "小节框",
      zoom: "缩放",
      loop: "循环",
      tempo: "速度",
      rh: "右手",
      lh: "左手",
      wipe: "擦除",
      style: "模式",
      pad: "边距",
      styleCurtain: "卷帘分割",
      styleOpacity: "透明度叠合",
      styleDiff: "红青差异叠合",
      styleBlink: "闪烁对比 (550ms)",
      keysHint: "快捷键: 1/2/3 视图 \u00b7 空格 播放 \u00b7 B 闪烁 \u00b7 +/- 缩放 \u00b7 D 暗色 \u00b7 [/] 切小节 \u00b7 M 标记",
      meta: (d) => `共 ${d.page_count} 页 \u00b7 ${d.render_mode} \u00b7 ${d.red_count} 重点 / ${d.yellow_count} 复核 / ${d.length_count} 拍数异常`,
      pageOpt: (p, start, end) => `第 ${p.page} 页 (${p.stem}) \u00b7 m${start}-${end}`,
      filterIssues: (n) => `待核对 (${n})`,
      filterRed: (n) => `重点查 (${n})`,
      filterYellow: (n) => `建议查 (${n})`,
      filterLen: (n) => `拍数异常 (${n})`,
      filterMarked: (n) => `已标记 (${n})`,
      filterPage: "当前页",
      emptyFilter: "当前筛选下无小节。",
      scoreLabel: (v) => `置信分 ${v}`,
      tierRed: "重点",
      tierYellow: "复核",
      badgeBeats: "拍数",
      badgeBeatsTitle: "小节拍数与拍号不符",
      noBar: "未选中小节",
      markActive: "标记 (M)",
      notePlaceholder: "为该小节添加备注...",
      keyPrefix: "调号",
      notesCount: (n) => `${n} 音符`,
      noAlerts: "该小节无校验/建议告警。",
      deliveredPane: (mode) => `交付渲染 (${mode})`,
      scanPane: (stem) => `原谱扫描 (${stem})`,
      leftLayer: "左侧 / 上层：",
      rightLayer: "右侧 / 底层：",
      deliveredShort: (mode) => `交付渲染 (${mode})`,
      deliveredRender: (label) => `m${label} \u00b7 交付渲染`,
      scanMeasure: (label) => `m${label} \u00b7 原谱扫描`,
      imgUnavailable: "图片不可用",
      needBothPanels: "光学擦除模式需要同时具备交付渲染图与原谱扫描图。",
      loadFail: "无法加载页面对照图片。",
      needMeasureCoords: "请选择同时具备渲染与扫描坐标的已对齐小节以使用单小节擦除。",
      noPages: "暂无可用页面。",
      warnPrefix: (p) => `第 ${p} 页提示：`,
    },
  };

  function resolveInitialLang() {
    try {
      const q = new URLSearchParams(window.location.search).get("lang");
      if (q === "zh" || q === "en") return q;
    } catch (_e) {}
    try {
      const saved = localStorage.getItem(LANG_STORAGE_KEY);
      if (saved === "zh" || saved === "en") return saved;
    } catch (_e) {}
    return "en";
  }

  function t() {
    return I18N[state.lang] || I18N.en;
  }

  const state = {
    lang: resolveInitialLang(),
    mode: "side",
    pageIndex: 0,
    filter: "issues",
    activeMeasure: DATA.issues.length ? DATA.issues[0].measure : (DATA.pages[0] && DATA.pages[0].cells[0] ? DATA.pages[0].cells[0].measure : null),
    showBoxes: true,
    wipePct: 50,
    wipeStyle: "curtain",
    measurePad: 44,
    zoomPct: 100,
    tempoPct: 100,
    loopBar: false,
    playRH: true,
    playLH: true,
    blinkTimer: null,
    audioCtx: null,
    isPlaying: false,
    playTimers: [],
    activeNodes: [],
    marked: new Map(), // measure -> {measure, page, reasons, note}
    imgCache: new Map(),
  };

  const STORAGE_KEY = `scorepipe_viewer_${DATA.title || ""}_${DATA.page_count || 0}_${DATA.source || ""}`;

  function saveMarksToStorage() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(Array.from(state.marked.values())));
    } catch (_e) {}
  }

  function loadMarksFromStorage() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const arr = JSON.parse(raw);
      if (Array.isArray(arr)) {
        arr.forEach((m) => {
          if (m && typeof m.measure === "number") state.marked.set(m.measure, m);
        });
      }
    } catch (_e) {}
  }
  loadMarksFromStorage();

  const els = {
    title: document.getElementById("doc-title"),
    meta: document.getElementById("doc-meta"),
    pageSelect: document.getElementById("page-select"),
    filterPills: document.getElementById("filter-pills"),
    issueList: document.getElementById("issue-list"),
    stage: document.getElementById("stage"),
    warnBanner: document.getElementById("warn-banner"),
    btnPrev: document.getElementById("btn-prev"),
    btnNext: document.getElementById("btn-next"),
    btnPlay: document.getElementById("btn-play"),
    btnPlay4: document.getElementById("btn-play4"),
    btnTheme: document.getElementById("btn-theme"),
    btnLang: document.getElementById("btn-lang"),
    btnCopyCli: document.getElementById("btn-copy-cli"),
    btnClearMarks: document.getElementById("btn-clear-marks"),
    btnExport: document.getElementById("btn-export"),
    chkBoxes: document.getElementById("chk-boxes"),
    zoomSlider: document.getElementById("zoom-slider"),
    zoomVal: document.getElementById("zoom-val"),
    chkLoop: document.getElementById("chk-loop"),
    tempoSlider: document.getElementById("tempo-slider"),
    tempoVal: document.getElementById("tempo-val"),
    chkRH: document.getElementById("chk-rh"),
    chkLH: document.getElementById("chk-lh"),
    inspectorCard: document.getElementById("inspector-card"),
    wipeCtrl: document.getElementById("wipe-ctrl-wrap"),
    blendCtrl: document.getElementById("blend-ctrl-wrap"),
    padCtrl: document.getElementById("pad-ctrl-wrap"),
    wipeSlider: document.getElementById("wipe-slider"),
    wipeVal: document.getElementById("wipe-val"),
    wipeStyle: document.getElementById("wipe-style"),
    padSlider: document.getElementById("pad-slider"),
    activeBarLabel: document.getElementById("active-bar-label"),
    markActiveCb: document.getElementById("mark-active-cb"),
    activeBarNote: document.getElementById("active-bar-note"),
    lblMarkActive: document.getElementById("lbl-mark-active"),
    lblBoxes: document.getElementById("lbl-boxes"),
    lblZoom: document.getElementById("lbl-zoom"),
    lblLoop: document.getElementById("lbl-loop"),
    lblTempo: document.getElementById("lbl-tempo"),
    lblRH: document.getElementById("lbl-rh"),
    lblLH: document.getElementById("lbl-lh"),
    lblWipe: document.getElementById("lbl-wipe"),
    lblStyle: document.getElementById("lbl-style"),
    lblPad: document.getElementById("lbl-pad"),
    lblKeys: document.getElementById("lbl-keys"),
  };

  els.title.textContent = DATA.title;

  function renderPageOptions() {
    const tr = t();
    els.pageSelect.innerHTML = "";
    DATA.pages.forEach((p, idx) => {
      const opt = document.createElement("option");
      opt.value = String(idx);
      const start = p.offset + 1;
      const end = p.offset + p.measures;
      opt.textContent = tr.pageOpt(p, start, end);
      els.pageSelect.appendChild(opt);
    });
    els.pageSelect.value = String(state.pageIndex);
  }

  function applyLanguage() {
    const tr = t();
    document.documentElement.lang = tr.htmlLang;
    els.meta.textContent = tr.meta(DATA);
    const modeMap = {
      side: [tr.modeSide, tr.modeSideTitle],
      wipe: [tr.modeWipe, tr.modeWipeTitle],
      measure: [tr.modeMeasure, tr.modeMeasureTitle],
    };
    document.querySelectorAll(".seg button").forEach((btn) => {
      const info = modeMap[btn.dataset.mode];
      if (info) { btn.textContent = info[0]; btn.title = info[1]; }
    });
    els.btnPrev.textContent = tr.prev; els.btnPrev.title = tr.prevTitle;
    els.btnNext.textContent = tr.next; els.btnNext.title = tr.nextTitle;
    if (!state.isPlaying) {
      els.btnPlay.textContent = tr.playBar;
      els.btnPlay4.textContent = tr.play4;
    }
    els.btnPlay.title = tr.playBarTitle;
    els.btnPlay4.title = tr.play4Title;
    els.btnTheme.textContent = tr.theme; els.btnTheme.title = tr.themeTitle;
    els.btnLang.textContent = tr.langBtn; els.btnLang.title = tr.langTitle;
    els.btnCopyCli.textContent = tr.copyCli; els.btnCopyCli.title = tr.copyCliTitle;
    els.btnClearMarks.textContent = tr.clear; els.btnClearMarks.title = tr.clearTitle;
    els.lblMarkActive.textContent = tr.markActive;
    els.activeBarNote.placeholder = tr.notePlaceholder;
    els.lblBoxes.textContent = tr.boxes;
    els.lblZoom.textContent = tr.zoom;
    els.lblLoop.textContent = tr.loop;
    els.lblTempo.textContent = tr.tempo;
    els.lblRH.textContent = tr.rh;
    els.lblLH.textContent = tr.lh;
    els.lblWipe.textContent = tr.wipe;
    els.lblStyle.textContent = tr.style;
    els.lblPad.textContent = tr.pad;
    els.lblKeys.textContent = tr.keysHint;
    const styleLabels = {
      curtain: tr.styleCurtain,
      opacity: tr.styleOpacity,
      diff: tr.styleDiff,
      blink: tr.styleBlink,
    };
    Array.from(els.wipeStyle.options).forEach((opt) => {
      if (styleLabels[opt.value]) opt.textContent = styleLabels[opt.value];
    });
    renderPageOptions();
    updateExportButton();
    renderFilters();
    renderIssueList();
    syncActiveInspector();
    renderStage();
  }

  function loadImage(src) {
    if (!src) return Promise.resolve(null);
    if (state.imgCache.has(src)) return state.imgCache.get(src);
    const p = new Promise((resolve) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => resolve(null);
      img.src = src;
    });
    state.imgCache.set(src, p);
    return p;
  }

  function findCell(measure) {
    for (let i = 0; i < DATA.pages.length; i++) {
      const cell = DATA.pages[i].cells.find((c) => c.measure === measure);
      if (cell) return { pageIndex: i, page: DATA.pages[i], cell };
    }
    return null;
  }

  function toggleMark(measure, forceVal) {
    const found = findCell(measure);
    if (!found) return;
    const exists = state.marked.has(measure);
    const next = typeof forceVal === "boolean" ? forceVal : !exists;
    if (next) {
      const reasons = [];
      if (found.cell.length_issue) reasons.push("length");
      if (found.cell.tier === "red" || found.cell.tier === "yellow") reasons.push(found.cell.tier);
      if (!reasons.length) reasons.push("manual");
      state.marked.set(measure, {
        measure,
        page: found.page.page,
        reasons,
        note: exists ? state.marked.get(measure).note : "",
      });
    } else {
      state.marked.delete(measure);
    }
    saveMarksToStorage();
    updateExportButton();
    renderFilters();
    renderIssueList();
    syncActiveInspector();
  }

  function updateExportButton() {
    els.btnExport.textContent = t().exportTriage(state.marked.size);
  }

  function filteredItems() {
    const page = DATA.pages[state.pageIndex];
    if (state.filter === "page") {
      return (page ? page.cells : []).map((c) => ({
        measure: c.measure,
        label: c.label,
        page: page.page,
        tier: c.tier,
        length_issue: c.length_issue,
        content_score: c.content_score,
      }));
    }
    if (state.filter === "marked") {
      return Array.from(state.marked.values())
        .sort((a, b) => a.measure - b.measure)
        .map((m) => {
          const f = findCell(m.measure);
          return {
            measure: m.measure,
            label: f ? f.cell.label : String(m.measure),
            page: m.page,
            tier: f ? f.cell.tier : "none",
            length_issue: f ? f.cell.length_issue : false,
            content_score: f ? f.cell.content_score : 0,
          };
        });
    }
    return DATA.issues.filter((item) => {
      if (state.filter === "red") return item.tier === "red";
      if (state.filter === "yellow") return item.tier === "yellow";
      if (state.filter === "length") return item.length_issue;
      return true;
    });
  }

  function renderFilters() {
    const tr = t();
    const defs = [
      ["issues", tr.filterIssues(DATA.issue_count), ""],
      ["red", tr.filterRed(DATA.red_count), "red"],
      ["yellow", tr.filterYellow(DATA.yellow_count), "yellow"],
      ["length", tr.filterLen(DATA.length_count), "len"],
      ["marked", tr.filterMarked(state.marked.size), "marked"],
      ["page", tr.filterPage, ""],
    ];
    els.filterPills.innerHTML = "";
    defs.forEach(([key, text, cls]) => {
      const b = document.createElement("button");
      b.className = `pill ${cls} ${state.filter === key ? "active" : ""}`;
      b.textContent = text;
      b.onclick = () => { state.filter = key; renderFilters(); renderIssueList(); };
      els.filterPills.appendChild(b);
    });
  }

  function renderIssueList() {
    const items = filteredItems();
    els.issueList.innerHTML = "";
    if (!items.length) {
      const div = document.createElement("div");
      div.className = "empty-msg";
      div.textContent = t().emptyFilter;
      els.issueList.appendChild(div);
      return;
    }
    items.forEach((item) => {
      const row = document.createElement("div");
      row.className = `issue-row ${state.activeMeasure === item.measure ? "active" : ""}`;
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = state.marked.has(item.measure);
      cb.onclick = (ev) => { ev.stopPropagation(); toggleMark(item.measure, cb.checked); };

      const info = document.createElement("div");
      const title = document.createElement("div");
      title.innerHTML = `<strong>m${item.label}</strong> <span class="issue-meta">p.${item.page}</span>`;
      info.appendChild(title);
      if (item.content_score > 0) {
        const sub = document.createElement("div");
        sub.className = "issue-meta";
        sub.textContent = t().scoreLabel(item.content_score.toFixed(2));
        info.appendChild(sub);
      }

      const tags = document.createElement("div");
      tags.style.display = "flex";
      tags.style.gap = "4px";
      if (item.length_issue) {
        const s = document.createElement("span");
        s.className = "badge len";
        s.textContent = t().badgeBeats;
        s.title = t().badgeBeatsTitle;
        tags.appendChild(s);
      }
      if (item.tier === "red" || item.tier === "yellow") {
        const s = document.createElement("span"); s.className = `badge ${item.tier}`; s.textContent = item.tier === "red" ? t().tierRed : t().tierYellow;
        tags.appendChild(s);
      }

      row.appendChild(cb);
      row.appendChild(info);
      row.appendChild(tags);
      row.onclick = () => selectMeasure(item.measure);
      els.issueList.appendChild(row);
    });
  }

  function syncActiveInspector() {
    const tr = t();
    if (state.activeMeasure == null) {
      els.activeBarLabel.textContent = tr.noBar;
      els.markActiveCb.checked = false;
      els.activeBarNote.value = "";
      els.activeBarNote.disabled = true;
      return;
    }
    const found = findCell(state.activeMeasure);
    els.activeBarLabel.textContent = found ? `m${found.cell.label} (p.${found.page.page})` : `m${state.activeMeasure}`;
    const entry = state.marked.get(state.activeMeasure);
    els.markActiveCb.checked = Boolean(entry);
    els.activeBarNote.disabled = false;
    els.activeBarNote.value = entry ? entry.note : "";
    const mKey = String(state.activeMeasure);
    const meta = (DATA.meta_by_measure || {})[mKey];
    const diags = (DATA.diagnostics_by_measure || {})[mKey] || [];
    let htmlParts = [];
    if (meta) {
      const clefs = Object.entries(meta.clefs || {}).map(([s, c]) => `S${s}:${c}`).join(" ");
      htmlParts.push(`<div><strong>${meta.meter || "4/4"}</strong> &middot; ${tr.keyPrefix} ${meta.key} &middot; ${clefs || "G2"} &middot; ${tr.notesCount(meta.note_count)}</div>`);
    }
    if (diags.length) {
      diags.forEach((d) => {
        htmlParts.push(`<div class="diag-item"><strong>[${d.kind}:${d.code}]</strong> ${d.detail}</div>`);
      });
    } else {
      htmlParts.push(`<div class="diag-item">${tr.noAlerts}</div>`);
    }
    els.inspectorCard.innerHTML = htmlParts.join("");
  }

  function selectMeasure(measure) {
    const found = findCell(measure);
    if (!found) return;
    state.activeMeasure = measure;
    state.pageIndex = found.pageIndex;
    els.pageSelect.value = String(state.pageIndex);
    renderIssueList();
    syncActiveInspector();
    renderStage();
  }

  function cellColor(cell) {
    if (cell.measure === state.activeMeasure) return { stroke: "#0f766e", fill: "rgba(15,118,110,0.18)" };
    if (cell.tier === "red") return { stroke: "#d62728", fill: "rgba(214,39,40,0.18)" };
    if (cell.tier === "yellow") return { stroke: "#d99b00", fill: "rgba(235,170,0,0.18)" };
    if (cell.length_issue) return { stroke: "#2563eb", fill: "rgba(37,99,235,0.16)" };
    return { stroke: "rgba(100,116,139,0.28)", fill: "transparent" };
  }

  function buildOverlaySvg(cells, size, key) {
    if (!size || !state.showBoxes) return null;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "overlay-svg");
    svg.setAttribute("viewBox", `0 0 ${size[0]} ${size[1]}`);
    cells.forEach((cell) => {
      const box = cell[key];
      if (!box) return;
      const [x0, y0, x1, y1] = box;
      const col = cellColor(cell);
      const rect = document.createElementNS(ns, "rect");
      rect.setAttribute("class", "cell-rect");
      rect.setAttribute("x", x0);
      rect.setAttribute("y", y0);
      rect.setAttribute("width", Math.max(1, x1 - x0));
      rect.setAttribute("height", Math.max(1, y1 - y0));
      rect.setAttribute("fill", col.fill);
      rect.setAttribute("stroke", col.stroke);
      rect.setAttribute("stroke-width", cell.measure === state.activeMeasure ? "3" : "1.5");
      rect.onclick = () => selectMeasure(cell.measure);
      svg.appendChild(rect);
      if (cell.tier !== "none" || cell.length_issue || cell.measure === state.activeMeasure) {
        const txt = document.createElementNS(ns, "text");
        txt.setAttribute("x", x0 + 4);
        txt.setAttribute("y", Math.max(14, y0 + 14));
        txt.setAttribute("fill", col.stroke);
        txt.setAttribute("font-size", "14");
        txt.setAttribute("font-weight", "700");
        txt.setAttribute("pointer-events", "none");
        txt.textContent = cell.length_issue ? `${cell.label}≠` : cell.label;
        svg.appendChild(txt);
      }
    });
    return svg;
  }

  function attachWipeDrag(container, onPct) {
    let dragging = false;
    function update(clientX) {
      const rect = container.getBoundingClientRect();
      const pct = Math.max(0, Math.min(100, ((clientX - rect.left) / Math.max(1, rect.width)) * 100));
      onPct(Math.round(pct));
    }
    container.addEventListener("pointerdown", (e) => { dragging = true; container.setPointerCapture(e.pointerId); update(e.clientX); });
    container.addEventListener("pointermove", (e) => { if (dragging) update(e.clientX); });
    container.addEventListener("pointerup", () => { dragging = false; });
  }

  function applyWipeVisual(topWrap, handle, pct) {
    els.wipeSlider.value = String(pct);
    els.wipeVal.textContent = `${pct}%`;
    if (state.blinkTimer) {
      clearInterval(state.blinkTimer);
      state.blinkTimer = null;
    }
    if (state.wipeStyle === "curtain") {
      topWrap.style.width = `${pct}%`;
      topWrap.style.opacity = "1";
      topWrap.style.mixBlendMode = "normal";
      topWrap.style.filter = "none";
      handle.style.display = "block";
      handle.style.left = `${pct}%`;
    } else if (state.wipeStyle === "opacity") {
      topWrap.style.width = "100%";
      topWrap.style.opacity = String(pct / 100);
      topWrap.style.mixBlendMode = "normal";
      topWrap.style.filter = "none";
      handle.style.display = "none";
    } else if (state.wipeStyle === "blink") {
      topWrap.style.width = "100%";
      topWrap.style.mixBlendMode = "normal";
      topWrap.style.filter = "none";
      handle.style.display = "none";
      let showTop = true;
      topWrap.style.opacity = "1";
      state.blinkTimer = setInterval(() => {
        showTop = !showTop;
        topWrap.style.opacity = showTop ? "1" : "0";
      }, 550);
    } else {
      topWrap.style.width = "100%";
      topWrap.style.opacity = String(Math.max(0.15, pct / 100));
      topWrap.style.mixBlendMode = "multiply";
      topWrap.style.filter = "sepia(1) saturate(5) hue-rotate(-35deg)";
      handle.style.display = "none";
    }
  }

  function renderSideMode(page) {
    const grid = document.createElement("div");
    grid.className = "side-grid";

    const tr = t();
    const panes = [
      { title: tr.deliveredPane(DATA.render_mode), src: page.render_src || page.compare_src, size: page.render_size, key: "render_box" },
      { title: tr.scanPane(page.stem), src: page.scan_src || page.compare_src, size: page.scan_size, key: "scan_box" },
    ];
    panes.forEach((cfg) => {
      const pane = document.createElement("div");
      pane.className = "pane";
      const head = document.createElement("div");
      head.className = "pane-head";
      head.textContent = cfg.title;
      const body = document.createElement("div");
      body.className = "pane-body";
      if (cfg.src) {
        const img = document.createElement("img");
        img.src = cfg.src;
        body.appendChild(img);
        const svg = buildOverlaySvg(page.cells, cfg.size, cfg.key);
        if (svg) body.appendChild(svg);
      } else {
        body.innerHTML = `<div class="empty-msg">${tr.imgUnavailable}</div>`;
      }
      pane.appendChild(head);
      pane.appendChild(body);
      grid.appendChild(pane);
    });
    els.stage.appendChild(grid);
  }

  async function renderWipeCanvas(leftImg, rightImg, leftRect, rightRect, headerLeft, headerRight) {
    const card = document.createElement("div");
    card.className = "wipe-card";
    const labels = document.createElement("div");
    labels.className = "wipe-labels";
    const tr = t();
    labels.innerHTML = `<span>${tr.leftLayer} <strong>${headerLeft}</strong></span><span>${tr.rightLayer} <strong>${headerRight}</strong></span>`;
    card.appendChild(labels);

    const box = document.createElement("div");
    box.className = "wipe-box";

    const w = Math.max(leftRect[2], rightRect[2], 1);
    const h = Math.max(leftRect[3], rightRect[3], 1);
    const scale = Math.min(2.5, Math.max(1, 1100 / w));
    const cw = Math.round(w * scale);
    const ch = Math.round(h * scale);

    const baseCanvas = document.createElement("canvas");
    baseCanvas.width = cw; baseCanvas.height = ch;
    const bctx = baseCanvas.getContext("2d");
    bctx.fillStyle = "#ffffff";
    bctx.fillRect(0, 0, cw, ch);
    if (state.wipeStyle === "diff") {
      bctx.filter = "sepia(1) saturate(4) hue-rotate(155deg)";
    }
    bctx.drawImage(rightImg, rightRect[0], rightRect[1], rightRect[2], rightRect[3], 0, 0, cw, ch);

    const topWrap = document.createElement("div");
    topWrap.className = "wipe-top-wrap";
    const topCanvas = document.createElement("canvas");
    topCanvas.width = cw; topCanvas.height = ch;
    topCanvas.style.width = `${cw}px`;
    topCanvas.style.maxWidth = "none";
    const tctx = topCanvas.getContext("2d");
    tctx.fillStyle = "#ffffff";
    tctx.fillRect(0, 0, cw, ch);
    tctx.drawImage(leftImg, leftRect[0], leftRect[1], leftRect[2], leftRect[3], 0, 0, cw, ch);
    topWrap.appendChild(topCanvas);

    const handle = document.createElement("div");
    handle.className = "wipe-handle";

    box.appendChild(baseCanvas);
    box.appendChild(topWrap);
    box.appendChild(handle);
    card.appendChild(box);
    els.stage.appendChild(card);

    function syncCanvasSize() {
      const renderedW = baseCanvas.offsetWidth || baseCanvas.clientWidth;
      const renderedH = baseCanvas.offsetHeight || baseCanvas.clientHeight;
      if (renderedW > 0) topCanvas.style.width = `${renderedW}px`;
      if (renderedH > 0) topCanvas.style.height = `${renderedH}px`;
    }
    requestAnimationFrame(syncCanvasSize);
    window.onresize = syncCanvasSize;

    applyWipeVisual(topWrap, handle, state.wipePct);
    attachWipeDrag(box, (pct) => { state.wipePct = pct; applyWipeVisual(topWrap, handle, pct); });
    els.wipeSlider.oninput = () => { state.wipePct = Number(els.wipeSlider.value); applyWipeVisual(topWrap, handle, state.wipePct); };
  }

  async function renderWipeMode(page) {
    const tr = t();
    if (!page.render_src || !page.scan_src) {
      els.stage.innerHTML = `<div class="empty-msg">${tr.needBothPanels}</div>`;
      return;
    }
    const [rImg, sImg] = await Promise.all([loadImage(page.render_src), loadImage(page.scan_src)]);
    if (!rImg || !sImg) {
      els.stage.innerHTML = `<div class="empty-msg">${tr.loadFail}</div>`;
      return;
    }
    await renderWipeCanvas(
      rImg, sImg,
      [0, 0, rImg.naturalWidth, rImg.naturalHeight],
      [0, 0, sImg.naturalWidth, sImg.naturalHeight],
      tr.deliveredShort(DATA.render_mode),
      tr.scanPane(page.stem)
    );
  }

  async function renderMeasureMode(page) {
    const tr = t();
    let cell = page.cells.find((c) => c.measure === state.activeMeasure);
    if (!cell && page.cells.length) {
      cell = page.cells[0];
      state.activeMeasure = cell.measure;
      syncActiveInspector();
    }
    if (!cell || !cell.render_box || !cell.scan_box || !page.render_src || !page.scan_src) {
      els.stage.innerHTML = `<div class="empty-msg">${tr.needMeasureCoords}</div>`;
      return;
    }
    const [rImg, sImg] = await Promise.all([loadImage(page.render_src), loadImage(page.scan_src)]);
    if (!rImg || !sImg) {
      els.stage.innerHTML = `<div class="empty-msg">${tr.loadFail}</div>`;
      return;
    }
    const pad = state.measurePad;
    function cropRect(box, img) {
      const x0 = Math.max(0, Math.floor(box[0] - pad * 0.6));
      const y0 = Math.max(0, Math.floor(box[1] - pad));
      const x1 = Math.min(img.naturalWidth, Math.ceil(box[2] + pad * 0.6));
      const y1 = Math.min(img.naturalHeight, Math.ceil(box[3] + pad));
      return [x0, y0, Math.max(1, x1 - x0), Math.max(1, y1 - y0)];
    }
    await renderWipeCanvas(
      rImg, sImg,
      cropRect(cell.render_box, rImg),
      cropRect(cell.scan_box, sImg),
      tr.deliveredRender(cell.label),
      tr.scanMeasure(cell.label)
    );
  }

  function applyZoom() {
    els.zoomSlider.value = String(state.zoomPct);
    els.zoomVal.textContent = `${state.zoomPct}%`;
    const scale = state.zoomPct / 100.0;
    const child = els.stage.firstElementChild;
    if (child) {
      child.style.transform = scale === 1.0 ? "" : `scale(${scale})`;
      child.style.transformOrigin = "top center";
    }
  }

  function stopPlayback() {
    state.isPlaying = false;
    state.playTimers.forEach((id) => clearTimeout(id));
    state.playTimers = [];
    state.activeNodes.forEach((node) => {
      try { if (typeof node.stop === "function") node.stop(); } catch (_e) {}
      try { if (typeof node.disconnect === "function") node.disconnect(); } catch (_e) {}
    });
    state.activeNodes = [];
    if (els.btnPlay) els.btnPlay.textContent = t().playBar;
    if (els.btnPlay4) els.btnPlay4.textContent = t().play4;
  }

  function playPianoNote(ctx, midi, when, durSec) {
    const freq = 440.0 * Math.pow(2.0, (midi - 69) / 12.0);
    const master = ctx.createGain();
    master.gain.setValueAtTime(0.0001, when);
    master.gain.linearRampToValueAtTime(0.16, when + 0.012);
    master.gain.exponentialRampToValueAtTime(0.03, when + Math.min(durSec, 0.45));
    master.gain.exponentialRampToValueAtTime(0.0001, when + durSec + 0.08);
    master.connect(ctx.destination);
    state.activeNodes.push(master);

    [1, 2, 3].forEach((mult, idx) => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = idx === 0 ? "triangle" : "sine";
      osc.frequency.setValueAtTime(freq * mult, when);
      g.gain.value = idx === 0 ? 0.72 : (idx === 1 ? 0.22 : 0.08);
      osc.connect(g);
      g.connect(master);
      osc.start(when);
      osc.stop(when + durSec + 0.1);
      state.activeNodes.push(osc);
    });
  }

  function playMeasures(count) {
    if (state.isPlaying) {
      stopPlayback();
      return;
    }
    const page = DATA.pages[state.pageIndex];
    const startM = state.activeMeasure != null
      ? state.activeMeasure
      : ((page && page.cells && page.cells[0] && page.cells[0].measure) || 1);
    const notesMap = DATA.notes_by_measure || {};
    const tempoMap = DATA.tempo_by_measure || {};
    const metaMap = DATA.meta_by_measure || {};
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    if (!state.audioCtx) state.audioCtx = new AudioCtx();

    const ctx = state.audioCtx;
    const btn = count === 1 ? els.btnPlay : els.btnPlay4;
    state.isPlaying = true;
    if (btn) btn.textContent = t().stop;

    const startSchedule = () => {
      if (!state.isPlaying) return;
      let t = ctx.currentTime + 0.05;
      let scheduledCount = 0;
      for (let offset = 0; offset < count; offset++) {
        const mKey = String(startM + offset);
        const bpm = (tempoMap[mKey] || 100.0) * (state.tempoPct / 100.0);
        const secPerQ = 60.0 / Math.max(20.0, bpm);
        const meta = metaMap[mKey] || {};
        const parts = String(meta.meter || "4/4").split("/");
        const barQ = parts.length === 2 ? (Number(parts[0]) * 4.0) / (Number(parts[1]) || 4) : 4.0;
        const mNotes = notesMap[mKey] || [];
        mNotes.forEach(([onQ, durQ, midi, staff]) => {
          if (staff === 1 && !state.playRH) return;
          if (staff === 2 && !state.playLH) return;
          playPianoNote(ctx, midi, t + onQ * secPerQ, Math.max(0.08, durQ * secPerQ));
          scheduledCount++;
        });
        t += barQ * secPerQ;
      }
      if (scheduledCount === 0) {
        stopPlayback();
        if (btn) {
          btn.textContent = t().noNotes;
          const resetTid = setTimeout(() => {
            if (!state.isPlaying) {
              if (els.btnPlay) els.btnPlay.textContent = t().playBar;
              if (els.btnPlay4) els.btnPlay4.textContent = t().play4;
            }
          }, 900);
          state.playTimers.push(resetTid);
        }
        return;
      }
      const totalMs = Math.max(150, (t - ctx.currentTime) * 1000);
      const tid = setTimeout(() => {
        const shouldLoop = state.isPlaying && state.loopBar && count === 1;
        stopPlayback();
        if (shouldLoop) playMeasures(1);
      }, totalMs);
      state.playTimers.push(tid);
    };

    if (ctx.state === "suspended") {
      ctx.resume().then(startSchedule).catch(() => stopPlayback());
    } else {
      startSchedule();
    }
  }

  function renderStage() {
    if (state.blinkTimer) {
      clearInterval(state.blinkTimer);
      state.blinkTimer = null;
    }
    const page = DATA.pages[state.pageIndex];
    els.stage.innerHTML = "";
    const isWipe = state.mode === "wipe" || state.mode === "measure";
    els.wipeCtrl.style.display = isWipe ? "inline-flex" : "none";
    els.blendCtrl.style.display = isWipe ? "inline-flex" : "none";
    els.padCtrl.style.display = state.mode === "measure" ? "inline-flex" : "none";

    if (!page) {
      els.stage.innerHTML = `<div class="empty-msg">${t().noPages}</div>`;
      return;
    }
    if (page.warnings && page.warnings.length) {
      els.warnBanner.style.display = "block";
      els.warnBanner.textContent = t().warnPrefix(page.page) + page.warnings.join(" | ");
    } else {
      els.warnBanner.style.display = "none";
    }
    if (state.mode === "side") renderSideMode(page);
    else if (state.mode === "wipe") renderWipeMode(page);
    else renderMeasureMode(page);
    applyZoom();
  }

  function setMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".seg button").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === mode);
    });
    renderStage();
  }

  document.querySelectorAll(".seg button").forEach((btn) => {
    btn.onclick = () => setMode(btn.dataset.mode);
  });
  els.pageSelect.onchange = () => {
    state.pageIndex = Number(els.pageSelect.value);
    renderIssueList();
    renderStage();
  };
  els.btnPrev.onclick = () => {
    if (state.pageIndex > 0) { state.pageIndex--; els.pageSelect.value = String(state.pageIndex); renderIssueList(); renderStage(); }
  };
  els.btnNext.onclick = () => {
    if (state.pageIndex < DATA.pages.length - 1) { state.pageIndex++; els.pageSelect.value = String(state.pageIndex); renderIssueList(); renderStage(); }
  };
  els.chkBoxes.onchange = () => { state.showBoxes = els.chkBoxes.checked; renderStage(); };
  els.zoomSlider.oninput = () => { state.zoomPct = Number(els.zoomSlider.value); applyZoom(); };
  els.chkLoop.onchange = () => { state.loopBar = els.chkLoop.checked; };
  els.tempoSlider.oninput = () => { state.tempoPct = Number(els.tempoSlider.value); els.tempoVal.textContent = `${state.tempoPct}%`; };
  els.chkRH.onchange = () => { state.playRH = els.chkRH.checked; };
  els.chkLH.onchange = () => { state.playLH = els.chkLH.checked; };
  els.btnPlay.onclick = () => playMeasures(1);
  els.btnPlay4.onclick = () => playMeasures(4);
  els.btnTheme.onclick = () => document.documentElement.classList.toggle("dark");
  els.btnLang.onclick = () => {
    state.lang = state.lang === "en" ? "zh" : "en";
    try { localStorage.setItem(LANG_STORAGE_KEY, state.lang); } catch (_e) {}
    applyLanguage();
  };
  els.btnClearMarks.onclick = () => {
    state.marked.clear();
    saveMarksToStorage();
    updateExportButton();
    renderFilters();
    renderIssueList();
    syncActiveInspector();
  };
  els.btnCopyCli.onclick = () => {
    const list = Array.from(state.marked.keys()).sort((a, b) => a - b);
    const arg = list.length ? list.join(",") : (state.activeMeasure != null ? String(state.activeMeasure) : "1");
    const cmd = `python scripts/page_probe.py triage --measures ${arg} -o review/triage`;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(cmd);
      els.btnCopyCli.textContent = t().copied;
      setTimeout(() => { els.btnCopyCli.textContent = t().copyCli; }, 1200);
    }
  };
  els.wipeStyle.onchange = () => { state.wipeStyle = els.wipeStyle.value; renderStage(); };
  els.padSlider.oninput = () => { state.measurePad = Number(els.padSlider.value); if (state.mode === "measure") renderStage(); };
  els.markActiveCb.onchange = () => { if (state.activeMeasure != null) toggleMark(state.activeMeasure, els.markActiveCb.checked); };
  els.activeBarNote.oninput = () => {
    if (state.activeMeasure == null) return;
    if (!state.marked.has(state.activeMeasure)) toggleMark(state.activeMeasure, true);
    state.marked.get(state.activeMeasure).note = els.activeBarNote.value;
    saveMarksToStorage();
  };
  els.btnExport.onclick = () => {
    const payload = {
      schema: "scorepipe-triage-selection/v1",
      title: DATA.title,
      source: DATA.source,
      measures: Array.from(state.marked.values()).sort((a, b) => a.measure - b.measure),
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "triage-selection.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  document.addEventListener("keydown", (e) => {
    if (document.activeElement && ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    if (e.key === "1") setMode("side");
    else if (e.key === "2") setMode("wipe");
    else if (e.key === "3") setMode("measure");
    else if (e.key === " ") { e.preventDefault(); playMeasures(e.shiftKey ? 4 : 1); }
    else if (e.key.toLowerCase() === "b") {
      state.wipeStyle = state.wipeStyle === "blink" ? "curtain" : "blink";
      els.wipeStyle.value = state.wipeStyle;
      if (state.mode === "side") setMode("wipe");
      else renderStage();
    }
    else if (e.key.toLowerCase() === "d") document.documentElement.classList.toggle("dark");
    else if (e.key === "=" || e.key === "+") { state.zoomPct = Math.min(300, state.zoomPct + 25); applyZoom(); }
    else if (e.key === "-") { state.zoomPct = Math.max(50, state.zoomPct - 25); applyZoom(); }
    else if (e.key === "0") { state.zoomPct = 100; applyZoom(); }
    else if (e.key === "ArrowLeft") els.btnPrev.click();
    else if (e.key === "ArrowRight") els.btnNext.click();
    else if (e.key.toLowerCase() === "m" && state.activeMeasure != null) toggleMark(state.activeMeasure);
    else if (e.key === "]" || e.key === "[") {
      const items = filteredItems();
      if (!items.length) return;
      const idx = items.findIndex((x) => x.measure === state.activeMeasure);
      const next = e.key === "]" ? (idx + 1) % items.length : (idx - 1 + items.length) % items.length;
      selectMeasure(items[next].measure);
    }
  });

  applyLanguage();
})();
</script>
</body>
</html>
"""


def write_html_viewer(
    reports: Sequence[dict],
    out_dir: Path,
    *,
    output_path: Path | None = None,
    title: str | None = None,
    source_name: str | None = None,
    render_mode: str = "score-mscz",
    printed_offset: int = 0,
    embed_images: bool = False,
    asset_prefix: str = "",
    musicxml_path: str | Path | None = None,
    report_path: str | Path | None = None,
) -> Path | None:
    """Write an offline interactive HTML proof viewer for ``reports``."""
    if not reports:
        return None
    out_dir = Path(out_dir)
    dest = Path(output_path) if output_path is not None else (out_dir / "review-viewer.html")
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = _build_viewer_payload(
        reports,
        out_dir,
        title=title,
        source_name=source_name,
        render_mode=render_mode,
        printed_offset=printed_offset,
        embed_images=embed_images,
        asset_prefix=asset_prefix,
        musicxml_path=musicxml_path,
        report_path=report_path,
    )
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    safe_title = html.escape(str(payload["title"]))
    rendered = _HTML_TEMPLATE.replace("__TITLE__", safe_title).replace("__DATA_JSON__", safe_json)
    dest.write_text(rendered, encoding="utf-8")
    return dest
