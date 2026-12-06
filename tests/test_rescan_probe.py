from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from scorepipe.rescan_probe import (
    diff_mark_detections,
    estimate_staff_space,
    format_rescan_report,
    plan_measure_perturbation_jobs,
    plan_system_strip_jobs,
    probe_pages,
    propose_rescan_patches,
)
from scorepipe.triage import build_triage_packets
from support import isolated_environment

REPO_ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = REPO_ROOT / "scripts" / "page_probe.py"
PATCHES_SCHEMA = REPO_ROOT / "schemas" / "notation-patches.schema.json"


def _make_synthetic_page(path: Path, *, width: int = 1200, height: int = 1600) -> None:
    """Draw 2 systems x 2 staves x 2 measures so page_layout detects clean cells."""
    im = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(im)
    for sys_top in (200, 900):
        # left barline & 2 inner/right barlines spanning both staves
        for bx in (100, 550, 1050):
            draw.rectangle([bx - 2, sys_top, bx + 2, sys_top + 260], fill=0)
        for staff_offset in (0, 180):
            y0 = sys_top + staff_offset
            for line_idx in range(5):
                ly = y0 + line_idx * 20
                draw.rectangle([100, ly, 1050, ly + 2], fill=0)
    im.save(path, dpi=(150, 150))


def _make_score_musicxml(path: Path, *, with_ottava_m1: bool = True) -> None:
    ottava_start = (
        '<direction placement="above"><direction-type>'
        '<octave-shift type="down" size="8" number="1"/>'
        "</direction-type><staff>1</staff></direction>"
        if with_ottava_m1
        else ""
    )
    ottava_stop = (
        '<direction placement="above"><direction-type>'
        '<octave-shift type="stop" size="8" number="1"/>'
        "</direction-type><staff>1</staff></direction>"
        if with_ottava_m1
        else ""
    )
    measures = []
    for m in range(1, 5):
        extra_start = ottava_start if m == 1 else ""
        extra_stop = ottava_stop if m == 1 else ""
        attrs = (
            "<attributes><divisions>1</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<staves>2</staves></attributes>"
            if m == 1
            else ""
        )
        measures.append(
            f'<measure number="{m}">{attrs}{extra_start}'
            "<note><pitch><step>C</step><octave>5</octave></pitch>"
            "<duration>4</duration><voice>1</voice><type>whole</type><staff>1</staff></note>"
            f"{extra_stop}"
            "<backup><duration>4</duration></backup>"
            "<note><pitch><step>C</step><octave>3</octave></pitch>"
            "<duration>4</duration><voice>5</voice><type>whole</type><staff>2</staff></note>"
            "</measure>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<score-partwise version="3.1"><part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
        f'<part id="P1">{"".join(measures)}</part></score-partwise>'
    )
    path.write_text(xml, encoding="utf-8")


def test_estimate_staff_space_and_job_planning():
    layout = {
        "width_px": 1200,
        "height_px": 1600,
        "dpi": 150.0,
        "systems": [
            {
                "system": 1,
                "staves": 2,
                "bbox_px": [100.0, 200.0, 1050.0, 460.0],
                "cells": [
                    {"measure": 1, "bbox_px": [100.0, 200.0, 550.0, 460.0]},
                    {"measure": 2, "bbox_px": [550.0, 200.0, 1050.0, 460.0]},
                ],
            },
            {
                "system": 2,
                "staves": 2,
                "bbox_px": [100.0, 900.0, 1050.0, 1160.0],
                "cells": [
                    {"measure": 3, "bbox_px": [100.0, 900.0, 550.0, 1160.0]},
                    {"measure": 4, "bbox_px": [550.0, 900.0, 1050.0, 1160.0]},
                ],
            },
        ],
    }
    dets = [
        {"cls": "measure", "conf": 0.9, "xyxy": [100, 200, 550, 280]},
        {"cls": "measure", "conf": 0.9, "xyxy": [550, 200, 1050, 280]},
    ]
    assert estimate_staff_space(dets, layout) == 20.0
    assert 8.0 <= estimate_staff_space([], layout) <= 60.0

    strip_jobs = plan_system_strip_jobs("page.png", 1, layout, 20.0)
    assert len(strip_jobs) == 2
    assert strip_jobs[0]["own_y0"] == 0.0
    assert strip_jobs[0]["own_y1"] == strip_jobs[1]["own_y0"] == 680.0
    assert strip_jobs[1]["own_y1"] == 1600.0
    assert strip_jobs[0]["crop_box"][3] <= 680
    assert strip_jobs[1]["crop_box"][1] >= 680

    mv_jobs = plan_system_strip_jobs("page.png", 1, layout, 20.0, multi_view=True)
    assert len(mv_jobs) == 4
    assert [j["variant"] for j in mv_jobs] == [
        "system_strip",
        "system_tight",
        "system_strip",
        "system_tight",
    ]
    assert mv_jobs[1]["crop_box"][3] <= 900 - 20
    assert mv_jobs[3]["crop_box"][1] >= 460 + 20

    pert_jobs = plan_measure_perturbation_jobs("page.png", 1, layout, 3, 20.0)
    assert [j["variant"] for j in pert_jobs] == [
        "system_strip",
        "system_tight",
        "measure_window",
    ]
    assert pert_jobs[2]["crop_box"][0] < 100
    assert pert_jobs[2]["crop_box"][2] < pert_jobs[1]["crop_box"][2]


def test_diff_mark_detections_missed_reclassified_and_dedup():
    full_dets = [
        {"cls": "note_quarter", "conf": 0.95, "xyxy": [150, 220, 170, 240]},
        {"cls": "dynam_ppp", "conf": 0.31, "xyxy": [200, 480, 250, 510]},
    ]
    strip_dets = [
        {"cls": "note_quarter", "conf": 0.98, "xyxy": [150, 220, 170, 240]},
        {"cls": "pedal", "conf": 0.45, "xyxy": [202, 482, 248, 508]},
        {"cls": "octave_8a", "conf": 0.62, "xyxy": [300, 140, 800, 165]},
        {"cls": "octave_8a", "conf": 0.40, "xyxy": [305, 141, 795, 164]},  # duplicate
        {"cls": "dynam_sf", "conf": 0.18, "xyxy": [900, 480, 930, 505]},  # below min_conf
    ]
    diff = diff_mark_detections(full_dets, strip_dets, min_conf=0.25)
    assert len(diff["missed"]) == 1
    assert diff["missed"][0]["cls"] == "octave_8a"
    assert diff["missed"][0]["conf"] == 0.62
    assert len(diff["reclassified"]) == 1
    assert diff["reclassified"][0]["full_cls"] == "dynam_ppp"
    assert diff["reclassified"][0]["strip_cls"] == "pedal"

    # Per-family default (min_conf=None): ottava >= 0.08 accepted, dynamic < 0.25 still rejected
    low_ottava_strip = [
        {"cls": "octave_8a", "conf": 0.09, "xyxy": [300, 140, 800, 165]},
        {"cls": "dynam_sf", "conf": 0.18, "xyxy": [900, 480, 930, 505]},
    ]
    diff_default = diff_mark_detections(full_dets, low_ottava_strip, min_conf=None)
    assert [item["cls"] for item in diff_default["missed"]] == ["octave_8a"]


def test_probe_pages_and_propose_ottava_patches_schema_valid():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pages_dir = root / "pages"
        pages_dir.mkdir()
        img_path = pages_dir / "score_p01.png"
        _make_synthetic_page(img_path)

        dets_path = pages_dir / "score_p01.dets_v7_1600.json"
        dets_path.write_text(
            json.dumps(
                [
                    {"cls": "barLine", "conf": 0.95, "xyxy": [98, 200, 102, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [548, 200, 552, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [1048, 200, 1052, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [98, 900, 102, 1160]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [548, 900, 552, 1160]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [1048, 900, 1052, 1160]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 200, 550, 280]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 200, 1050, 280]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 380, 550, 460]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 380, 1050, 460]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 900, 550, 980]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 900, 1050, 980]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 1080, 550, 1160]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 1080, 1050, 1160]},
                    {"cls": "dynam_ppp", "conf": 0.30, "xyxy": [180, 1200, 230, 1230]},
                ]
            ),
            encoding="utf-8",
        )
        xml_path = root / "score.musicxml"
        _make_score_musicxml(xml_path, with_ottava_m1=True)
        xml_dir = root / "copisteria"
        xml_dir.mkdir()
        (xml_dir / "score_p01.musicxml").write_text(xml_path.read_text(encoding="utf-8"), encoding="utf-8")

        def fake_runner(jobs):
            out = {}
            for job in jobs:
                if job["system"] == 1:
                    # Covered by m1 octave-shift in musicxml
                    out[job["id"]] = {
                        "imgsz": 1216,
                        "dets": [{"cls": "octave_8a", "conf": 0.72, "xyxy": [130, 155, 520, 180]}],
                    }
                else:
                    # Uncovered missed 8va on m3-m4 + reclassified pedal
                    out[job["id"]] = {
                        "imgsz": 1216,
                        "dets": [
                            {"cls": "octave_8a", "conf": 0.81, "xyxy": [140, 855, 980, 880]},
                            {"cls": "pedal", "conf": 0.52, "xyxy": [182, 1202, 228, 1228]},
                        ],
                    }
            return out

        report = probe_pages(
            pages_dir=pages_dir,
            dets_dir=pages_dir,
            musicxml=xml_path,
            musicxml_dir=xml_dir,
            runner=fake_runner,
        )
        assert report["summary"]["pages_scanned"] == 1
        assert report["summary"]["systems_scanned"] == 2
        assert report["summary"]["missed_count"] == 2
        assert report["summary"]["reclassified_count"] == 1
        assert report["summary"]["uncovered_ottava_count"] == 1

        text = format_rescan_report(report)
        assert "UNCOVERED" in text
        assert "dynam_ppp(0.300) -> pedal(0.520)" in text

        proposal = propose_rescan_patches(report)
        assert len(proposal["patches"]) == 1
        patch_item = proposal["patches"][0]
        assert patch_item["op"] == "ottava"
        assert patch_item["subtype"] == "8va"
        assert patch_item["start"]["measure"] == 3
        assert patch_item["end"]["measure"] == 4
        assert patch_item["bbox_space"] == "pdf-points"

        schema = json.loads(PATCHES_SCHEMA.read_text(encoding="utf-8"))
        try:
            import jsonschema

            jsonschema.validate(instance={"patches": proposal["patches"]}, schema=schema)
        except ImportError:
            pass

        # When layout count_ok is False, measure numbers are withheld and patch is skipped
        with patch(
            "scorepipe.rescan_probe.build_layout",
            return_value={
                "page": 1,
                "width_px": 1200,
                "height_px": 1600,
                "dpi": 150.0,
                "count_ok": False,
                "systems": [
                    {
                        "system": 2,
                        "staves": 2,
                        "bbox_px": [100.0, 900.0, 1050.0, 1160.0],
                        "bbox_pt": [48.0, 432.0, 504.0, 556.8],
                        "cells": [
                            {
                                "measure": 3,
                                "printed_measure": 3,
                                "bbox_px": [100.0, 900.0, 550.0, 1160.0],
                                "bbox_pt": [48.0, 432.0, 264.0, 556.8],
                            }
                        ],
                    }
                ],
            },
        ):
            untrusted_report = probe_pages(
                pages_dir=pages_dir,
                dets_dir=pages_dir,
                musicxml=xml_path,
                musicxml_dir=xml_dir,
                systems=[2],
                runner=fake_runner,
            )
        untrusted_proposal = propose_rescan_patches(untrusted_report)
        assert untrusted_proposal["patches"] == []
        assert len(untrusted_proposal["skipped"]) == 1


def test_triage_packets_with_rescan_and_backward_compat():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pages_dir = root / "pages"
        pages_dir.mkdir()
        img_path = pages_dir / "score_p01.png"
        _make_synthetic_page(img_path)
        (pages_dir / "score_p01.dets_v7_1600.json").write_text(
            json.dumps(
                [
                    {"cls": "barLine", "conf": 0.95, "xyxy": [98, 200, 102, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [548, 200, 552, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [1048, 200, 1052, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [98, 900, 102, 1160]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [548, 900, 552, 1160]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [1048, 900, 1052, 1160]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 200, 550, 280]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 200, 1050, 280]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 380, 550, 460]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 380, 1050, 460]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 900, 550, 980]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 900, 1050, 980]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [100, 1080, 550, 1160]},
                    {"cls": "measure", "conf": 0.95, "xyxy": [550, 1080, 1050, 1160]},
                    {"cls": "dynam_ppp", "conf": 0.31, "xyxy": [180, 485, 230, 515]},
                ]
            ),
            encoding="utf-8",
        )
        xml_path = root / "score.musicxml"
        _make_score_musicxml(xml_path, with_ottava_m1=False)
        xml_dir = root / "copisteria"
        xml_dir.mkdir()
        (xml_dir / "score_p01.musicxml").write_text(xml_path.read_text(encoding="utf-8"), encoding="utf-8")

        def fake_runner(jobs):
            out = {}
            for job in jobs:
                if job["variant"] in ("system_tight", "measure_window"):
                    out[job["id"]] = {
                        "imgsz": 1216,
                        "dets": [{"cls": "pedal", "conf": 0.45, "xyxy": [180, 485, 230, 515]}],
                    }
                else:
                    out[job["id"]] = {
                        "imgsz": 1216,
                        "dets": [{"cls": "dynam_ppp", "conf": 0.30, "xyxy": [180, 485, 230, 515]}],
                    }
            return out

        out_rescan = root / "triage_yes"
        manifest_yes = build_triage_packets(
            xml_path,
            out_rescan,
            pages_dir=pages_dir,
            musicxml_dir=xml_dir,
            dets_dir=pages_dir,
            explicit_measures=[1],
            rescan=True,
            rescan_runner=fake_runner,
        )
        assert manifest_yes["rescan"]["enabled"] is True
        assert manifest_yes["rescan"]["disagreement_measures"] == [1]
        ctx_yes = json.loads((out_rescan / "m001" / "context.json").read_text(encoding="utf-8"))
        assert "rescan" in ctx_yes
        assert len(ctx_yes["rescan"]["views"]) == 3
        assert ctx_yes["rescan"]["consensus_marks"][0]["cls"] == "pedal"
        assert ctx_yes["rescan"]["consensus_marks"][0]["view_count"] == 2

        out_plain = root / "triage_no"
        manifest_no = build_triage_packets(
            xml_path,
            out_plain,
            pages_dir=pages_dir,
            musicxml_dir=xml_dir,
            dets_dir=pages_dir,
            explicit_measures=[1],
            rescan=False,
        )
        assert "rescan" not in manifest_no
        ctx_no = json.loads((out_plain / "m001" / "context.json").read_text(encoding="utf-8"))
        assert "rescan" not in ctx_no


def test_page_probe_rescan_cli_and_missing_env():
    help_res = subprocess.run(
        [sys.executable, str(PAGE_PROBE), "rescan", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_res.returncode == 0
    assert "--emit-patches" in help_res.stdout

    with tempfile.TemporaryDirectory() as tmp:
        img = Path(tmp) / "p01.png"
        _make_synthetic_page(img)
        missing_env = Path(tmp) / "does-not-exist.json"
        err_res = subprocess.run(
            [
                sys.executable,
                str(PAGE_PROBE),
                "rescan",
                "--image",
                str(img),
                "--env",
                str(missing_env),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert err_res.returncode != 0
        assert "env file not found" in err_res.stderr


def test_single_dets_scaling_and_multi_view_dedup():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        img_150 = root / "score_p01.png"
        _make_synthetic_page(img_150, width=1200, height=1600)
        # Simulate a 300-dpi detection raster beside its dets JSON (no --dets-dir passed)
        dets_raster = root / "raster_dir"
        dets_raster.mkdir()
        _make_synthetic_page(dets_raster / "score_p01.png", width=2400, height=3200)
        dets_file = dets_raster / "score_p01.dets_v7_2048.json"
        dets_file.write_text(
            json.dumps([{"cls": "dynam_ppp", "conf": 0.31, "xyxy": [360, 2400, 460, 2460]}]),
            encoding="utf-8",
        )
        xml_path = root / "score.musicxml"
        _make_score_musicxml(xml_path, with_ottava_m1=False)
        xml_dir = root / "copisteria"
        xml_dir.mkdir()
        (xml_dir / "score_p01.musicxml").write_text(xml_path.read_text(encoding="utf-8"), encoding="utf-8")

        def fake_runner(jobs):
            out = {}
            for job in jobs:
                if job["system"] == 2 and job["variant"] == "system_strip":
                    out[job["id"]] = {
                        "imgsz": 1216,
                        "dets": [
                            {"cls": "octave_8a", "conf": 0.41, "xyxy": [140, 855, 980, 880]},
                            {"cls": "pedal", "conf": 0.50, "xyxy": [180, 1200, 230, 1230]},
                        ],
                    }
                elif job["system"] == 2 and job["variant"] == "system_tight":
                    out[job["id"]] = {
                        "imgsz": 1216,
                        "dets": [{"cls": "octave_8a", "conf": 0.77, "xyxy": [142, 856, 978, 879]}],
                    }
                else:
                    out[job["id"]] = {"imgsz": 1216, "dets": []}
            return out

        report = probe_pages(
            image=img_150,
            dets=dets_file,
            musicxml=xml_path,
            musicxml_dir=xml_dir,
            multi_view=True,
            runner=fake_runner,
        )
        assert report["multi_view"] is True
        assert report["musicxml_sha256"]
        # Scaled full_page dynam_ppp (360..460 at 2400 -> 180..230 at 1200) matches pedal
        assert report["summary"]["reclassified_count"] == 1
        # Overlapping octave_8a across both views is deduplicated into 1 finding keeping higher conf 0.77
        assert report["summary"]["missed_count"] == 1
        assert report["findings"][0]["conf"] == 0.77


def test_propose_rescan_patches_accepted_by_notation_patches_cli():
    notation_patches_cli = REPO_ROOT / "scripts" / "notation_patches.py"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pages_dir = root / "pages"
        pages_dir.mkdir()
        img_path = pages_dir / "score_p01.png"
        _make_synthetic_page(img_path)
        (pages_dir / "score_p01.dets_v7_1600.json").write_text(
            json.dumps(
                [
                    {"cls": "barLine", "conf": 0.95, "xyxy": [98, 200, 102, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [548, 200, 552, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [1048, 200, 1052, 460]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [98, 900, 102, 1160]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [548, 900, 552, 1160]},
                    {"cls": "barLine", "conf": 0.95, "xyxy": [1048, 900, 1052, 1160]},
                ]
            ),
            encoding="utf-8",
        )
        xml_path = root / "score.musicxml"
        _make_score_musicxml(xml_path, with_ottava_m1=False)
        xml_dir = root / "copisteria"
        xml_dir.mkdir()
        (xml_dir / "score_p01.musicxml").write_text(xml_path.read_text(encoding="utf-8"), encoding="utf-8")

        def fake_runner(jobs):
            return {
                j["id"]: {
                    "imgsz": 1216,
                    "dets": [{"cls": "octave_8a", "conf": 0.80, "xyxy": [140, 855, 980, 880]}],
                }
                if j["system"] == 2
                else {"imgsz": 1216, "dets": []}
                for j in jobs
            }

        report = probe_pages(
            pages_dir=pages_dir,
            dets_dir=pages_dir,
            musicxml=xml_path,
            musicxml_dir=xml_dir,
            runner=fake_runner,
        )
        proposal = propose_rescan_patches(report)
        assert proposal["musicxml_sha256"]
        prop_path = root / "proposed.json"
        acc_path = root / "accepted.json"
        prop_path.write_text(json.dumps(proposal, ensure_ascii=False, indent=2), encoding="utf-8")

        res = subprocess.run(
            [
                sys.executable,
                str(notation_patches_cli),
                "accept",
                "--patches",
                str(prop_path),
                "--musicxml",
                str(xml_path),
                "--indices",
                "0",
                "--reviewer",
                "smoke-tester",
                "-o",
                str(acc_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        accepted_payload = json.loads(acc_path.read_text(encoding="utf-8"))
        assert accepted_payload["patches"][0]["status"] == "accepted"


def test_review_triage_rescan_cli_and_runner_forwarding():
    from argparse import Namespace
    from scorepipe.review.runner import _build_auto_triage

    review_cli = REPO_ROOT / "scripts" / "review.py"
    help_res = subprocess.run(
        [sys.executable, str(review_cli), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_res.returncode == 0
    assert "--triage-rescan" in help_res.stdout

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        empty_env = root / "empty.json"
        empty_env.write_text("{}", encoding="utf-8")
        # A stub MuseScore: this test is about the flag's own validation, which must not depend on
        # whether the machine running the suite happens to have MuseScore installed.
        stub_musescore = root / "musescore-stub"
        stub_musescore.write_text("", encoding="utf-8")
        # Keep the system environment and clear only the project variables: an empty env drops
        # SYSTEMROOT, and CPython 3.10 on Windows then dies before reaching the CLI at all
        # ("_Py_HashRandomization_Init: failed to get random numbers").
        with isolated_environment(COPISTERIA_REPO=""):
            child_env = dict(os.environ)
        err_res = subprocess.run(
            [
                sys.executable,
                str(review_cli),
                "score.pdf",
                "--pages",
                str(root),
                "--outdir",
                str(root / "out"),
                "--env",
                str(empty_env),
                "--musescore",
                str(stub_musescore),
                "--triage-rescan",
            ],
            env=child_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert err_res.returncode == 2
        assert "--triage-rescan requires --repo" in err_res.stderr

        xml_path = root / "score.musicxml"
        _make_score_musicxml(xml_path, with_ottava_m1=False)
        report = {
            "artifacts": {"musicxml": str(xml_path)},
            "numbering": {"printed_offset": 0},
        }
        args = Namespace(
            no_triage=False,
            fast=False,
            triage_rescan=True,
            omr_python="omr-py",
            repo="cop-repo",
            detector="28m",
            device="cpu",
        )
        captured = {}

        def fake_build(*p_args, **kwargs):
            captured.update(kwargs)
            return {
                "flagged_count": 1,
                "total_measures": 4,
                "flagged_ratio": 0.25,
                "rescan": {"enabled": True, "detector": "28m", "measures_probed": 1, "disagreement_measures": [1]},
            }

        with (
            patch("scorepipe.triage.collect_flagged_measures", return_value=([{"measure": 1}], {})),
            patch("scorepipe.triage.build_triage_packets", side_effect=fake_build),
        ):
            summary = _build_auto_triage(
                report,
                args,
                outdir=root,
                page_dir=root,
                facts_dir=root,
            )
        assert captured["rescan"] is True
        assert captured["omr_python"] == "omr-py"
        assert captured["repo"] == "cop-repo"
        assert summary["rescan"]["disagreement_measures"] == [1]
