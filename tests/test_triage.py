"""Tests for flagged-measure triage packet generation."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.triage import build_triage_packets, collect_flagged_measures, parse_measure_list

ROOT = Path(__file__).resolve().parents[1]

_SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Piano</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef>
      </attributes>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
    </measure>
    <measure number="2">
      <note><pitch><step>D</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
    </measure>
    <measure number="3">
      <note><pitch><step>E</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
    </measure>
    <measure number="4">
      <note><pitch><step>F</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note>
    </measure>
  </part>
</score-partwise>
"""


def _make_panel(path: Path) -> None:
    im = Image.new("RGB", (600, 220), "white")
    draw = ImageDraw.Draw(im)
    for y in (60, 72, 84, 96, 108):
        draw.line([(20, y), (580, y)], fill=(15, 15, 15), width=2)
    for x in (20, 160, 300, 440, 580):
        draw.line([(x, 60), (x, 108)], fill=(15, 15, 15), width=2)
    im.save(path)


def test_parse_measure_list():
    assert parse_measure_list("4, 1-2, m10, 7-8") == [1, 2, 4, 7, 8, 10]
    assert parse_measure_list(None) == []


def test_one_unverified_page_does_not_wipe_the_render_crops(monkeypatch):
    """``measure: None`` on one page used to raise ``int(None)`` and clear the whole atlas."""
    from scorepipe import triage as triage_module
    from scorepipe.proof_sheet import svg as svg_module

    atlas = {
        "render_dir": "/tmp/render",
        "pages": [{"page": 1, "count_ok": True}, {"page": 2, "count_ok": False}],
        "measures": [
            {"measure": 1, "page": 1, "image": "p1.png", "bbox_px": [0, 0, 10, 10]},
            {"measure": None, "unverified_measure": 2, "page": 1, "image": "p1.png"},
            {"measure": None, "unverified_measure": 5, "page": 2, "image": "p2.png"},
            {"measure": 6, "page": 2, "image": "p2.png", "bbox_px": [0, 0, 10, 10]},
        ],
    }
    monkeypatch.setattr(svg_module, "render_atlas", lambda _render_dir: atlas)

    with tempfile.TemporaryDirectory() as tmp:
        index, notes = triage_module._render_atlas_index(Path(tmp))

    assert sorted(index) == [1, 6], "the trustworthy measures must still be indexed"
    assert len(notes) == 1
    assert "page(s) 1, 2" in notes[0], notes


def test_the_atlas_index_survives_a_render_that_cannot_be_read(monkeypatch):
    from scorepipe import triage as triage_module
    from scorepipe.proof_sheet import svg as svg_module

    def boom(_render_dir):
        raise RuntimeError("no svg beside the render")

    monkeypatch.setattr(svg_module, "render_atlas", boom)
    with tempfile.TemporaryDirectory() as tmp:
        index, notes = triage_module._render_atlas_index(Path(tmp))

    assert index == {}
    assert notes and "unavailable" in notes[0]


def test_collect_and_build_triage_packets():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        xml_path = root / "score.musicxml"
        xml_path.write_text(_SAMPLE_XML, encoding="utf-8")

        sheets_dir = root / "sheets"
        panels = sheets_dir / "_panels"
        panels.mkdir(parents=True)
        _make_panel(panels / "p01.scan.png")
        _make_panel(panels / "p01.render.png")

        compare_json = sheets_dir / "p01.compare.json"
        compare_json.write_text(
            json.dumps(
                {
                    "page": "p01",
                    "offset": 0,
                    "measures": 4,
                    "red": [2],
                    "yellow": [4],
                    "length_issues": [3],
                    "viewer": {
                        "scan_image": "_panels/p01.scan.png",
                        "render_image": "_panels/p01.render.png",
                        "cells": [
                            {"measure": 1, "tier": "none", "length_issue": False, "scan_box": [20, 55, 160, 115], "render_box": [20, 55, 160, 115]},
                            {"measure": 2, "tier": "red", "length_issue": False, "scan_box": [160, 55, 300, 115], "render_box": [160, 55, 300, 115]},
                            {"measure": 3, "tier": "none", "length_issue": True, "scan_box": [300, 55, 440, 115], "render_box": [300, 55, 440, 115]},
                            {"measure": 4, "tier": "yellow", "length_issue": False, "scan_box": [440, 55, 580, 115], "render_box": [440, 55, 580, 115]},
                        ],
                    },
                }
            ),
            encoding="utf-8",
        )
        (sheets_dir / "review_sheet_summary.json").write_text(
            json.dumps({"outputs": {"pages": [{"page": "p01", "json": str(compare_json)}]}}),
            encoding="utf-8",
        )

        report_json = root / "review-report.json"
        report_json.write_text(
            json.dumps(
                {
                    "verifier": [{"code": "measure-length", "measure": 3, "detail": "overfull"}],
                    "forced_truncation": {"unresolved": ["UNRESOLVED m3 staff 1 voice 2"]},
                    "advisories": [],
                }
            ),
            encoding="utf-8",
        )

        selection_json = root / "triage-selection.json"
        selection_json.write_text(
            json.dumps(
                {
                    "schema": "scorepipe-triage-selection/v1",
                    "measures": [{"measure": 1, "page": 1, "reasons": ["manual"], "note": "check accidental"}],
                }
            ),
            encoding="utf-8",
        )

        flagged, _ = collect_flagged_measures(
            report_path=report_json,
            sheets_dir=sheets_dir,
            selection_path=selection_json,
            include_yellow=False,
        )
        # m3 is P0 (length + verifier + unresolved), m1 & m2 are P1; yellow m4 excluded by default.
        assert [item["measure"] for item in flagged] == [3, 1, 2]
        assert flagged[0]["priority"] == "P0"

        outdir = root / "triage"
        manifest = build_triage_packets(
            xml_path,
            outdir,
            sheets_dir=sheets_dir,
            report_path=report_json,
            selection_path=selection_json,
            zoom=2.0,
        )
        assert manifest["total_measures"] == 4
        assert manifest["flagged_count"] == 3
        assert (outdir / "manifest.json").is_file()
        for pkt in manifest["packets"]:
            assert Path(pkt["files"]["source_clean"]).is_file()
            assert Path(pkt["files"]["source_guides"]).is_file()
            assert Path(pkt["files"]["current_render"]).is_file()
            # Palette PNG, not 24-bit RGB: these crops are line art with a guide overlay, and a
            # packet of three of them cost ~0.8 MB per measure before that.
            with Image.open(pkt["files"]["source_clean"]) as crop:
                assert crop.mode == "P", crop.mode
            ctx = json.loads(Path(pkt["files"]["context"]).read_text(encoding="utf-8"))
            assert ctx["meter"] == "4/4"
            assert ctx["events"]

        # Verify CLI invocation as well.
        cli_out = root / "triage-cli"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "page_probe.py"),
                "triage",
                "--musicxml",
                str(xml_path),
                "--sheets-dir",
                str(sheets_dir),
                "--measures",
                "4",
                "-o",
                str(cli_out),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        cli_manifest = json.loads((cli_out / "manifest.json").read_text(encoding="utf-8"))
        assert {p["measure"] for p in cli_manifest["packets"]} == {2, 3, 4}


def test_review_auto_triage_helper_generates_packets_by_default():
    import types
    from scorepipe.review.runner import _build_auto_triage

    with tempfile.TemporaryDirectory() as tmp:
        outdir = Path(tmp)
        xml_path = outdir / "score.musicxml"
        xml_path.write_text(_SAMPLE_XML, encoding="utf-8")
        sheets_dir = outdir / "review" / "sheets"
        panels = sheets_dir / "_panels"
        panels.mkdir(parents=True)
        _make_panel(panels / "p01.scan.png")
        compare_json = sheets_dir / "p01.compare.json"
        compare_json.write_text(
            json.dumps(
                {
                    "page": "p01",
                    "offset": 0,
                    "measures": 4,
                    "red": [2],
                    "yellow": [],
                    "length_issues": [],
                    "viewer": {
                        "scan_image": "_panels/p01.scan.png",
                        "render_image": None,
                        "cells": [
                            {"measure": 2, "tier": "red", "length_issue": False, "scan_box": [160, 55, 300, 115], "render_box": None}
                        ],
                    },
                }
            ),
            encoding="utf-8",
        )
        (sheets_dir / "review_sheet_summary.json").write_text(
            json.dumps({"outputs": {"pages": [{"page": "p01", "json": str(compare_json)}]}}),
            encoding="utf-8",
        )
        report = {"artifacts": {"musicxml": str(xml_path)}, "numbering": {}}
        (outdir / "review-report.json").write_text(json.dumps(report), encoding="utf-8")

        args = types.SimpleNamespace(no_triage=False, fast=False)
        info = _build_auto_triage(report, args, outdir=outdir, page_dir=outdir, facts_dir=outdir)
        assert info is not None
        assert info["flagged_count"] == 1
        assert Path(info["manifest"]).is_file()
        assert (outdir / "review" / "triage" / "m002" / "source-guides.png").is_file()

        # Respects --no-triage and --fast opt-outs.
        assert _build_auto_triage(report, types.SimpleNamespace(no_triage=True, fast=False), outdir=outdir, page_dir=outdir, facts_dir=outdir) is None
        assert _build_auto_triage(report, types.SimpleNamespace(no_triage=False, fast=True), outdir=outdir, page_dir=outdir, facts_dir=outdir) is None

