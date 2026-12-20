"""Tests for the zero-dependency interactive HTML proof viewer."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from PIL import Image

from scorepipe.proof_sheet.html_viewer import write_html_viewer


def _extract_embedded_json(html_text: str) -> dict:
    match = re.search(
        r'<script id="scorepipe-viewer-data" type="application/json">(.*?)</script>',
        html_text,
        re.DOTALL,
    )
    assert match is not None, "embedded viewer JSON script tag not found"
    raw = match.group(1).replace("<\\/", "</")
    return json.loads(raw)


def _sample_report(out_dir: Path, *, stem: str = "score_p01", title_xss: bool = False) -> dict:
    panels = out_dir / "_panels"
    panels.mkdir(parents=True, exist_ok=True)
    render_img = panels / f"{stem}.render.png"
    scan_img = panels / f"{stem}.scan.png"
    Image.new("RGB", (400, 300), "white").save(render_img)
    Image.new("RGB", (400, 300), (245, 245, 240)).save(scan_img)
    compare_img = out_dir / f"{stem}.compare.png"
    Image.new("RGB", (820, 340), "white").save(compare_img)
    return {
        "page": stem,
        "offset": 0,
        "measures": 3,
        "aligned": True,
        "partial": False,
        "render_available": True,
        "red": [2],
        "yellow": [3],
        "length_issues": [1],
        "measure_scores": [
            {"measure": 1, "score": 0.5, "content_score": 0.5, "symbols": 1},
            {"measure": 2, "score": 4.2, "content_score": 4.2, "symbols": 3},
            {"measure": 3, "score": 2.0, "content_score": 2.0, "symbols": 1},
        ],
        "warnings": ["</script><img onerror=alert(1)>"] if title_xss else [],
        "outputs": {"image": str(compare_img), "json": str(out_dir / f"{stem}.compare.json")},
        "viewer": {
            "render_image": f"_panels/{stem}.render.png",
            "scan_image": f"_panels/{stem}.scan.png",
            "render_size": [400, 300],
            "scan_size": [400, 300],
            "tinted": 3,
            "cells": [
                {
                    "measure": 1,
                    "printed": 1,
                    "label": "1",
                    "tier": "none",
                    "length_issue": True,
                    "score": 0.5,
                    "content_score": 0.5,
                    "symbols": 1,
                    "render_box": [10, 20, 130, 120],
                    "scan_box": [12, 22, 132, 122],
                },
                {
                    "measure": 2,
                    "printed": 2,
                    "label": "2",
                    "tier": "red",
                    "length_issue": False,
                    "score": 4.2,
                    "content_score": 4.2,
                    "symbols": 3,
                    "render_box": [130, 20, 260, 120],
                    "scan_box": [132, 22, 262, 122],
                },
                {
                    "measure": 3,
                    "printed": 3,
                    "label": "3",
                    "tier": "yellow",
                    "length_issue": False,
                    "score": 2.0,
                    "content_score": 2.0,
                    "symbols": 1,
                    "render_box": [260, 20, 390, 120],
                    "scan_box": [262, 22, 392, 122],
                },
            ],
        },
    }


def test_write_html_viewer_relative_and_root_prefix():
    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp) / "review" / "sheets"
        out_dir.mkdir(parents=True)
        report = _sample_report(out_dir)

        local_html = write_html_viewer(
            [report],
            out_dir,
            title="Test Sonata",
            source_name="sonata.pdf",
            render_mode="score-mscz",
        )
        assert local_html is not None and local_html.is_file()
        payload = _extract_embedded_json(local_html.read_text(encoding="utf-8"))
        assert payload["schema"] == "scorepipe-review-viewer/v1"
        assert payload["issue_count"] == 3
        assert payload["red_count"] == 1
        assert payload["yellow_count"] == 1
        assert payload["length_count"] == 1
        # Length issues sort before red, red before yellow.
        assert [item["measure"] for item in payload["issues"]] == [1, 2, 3]
        assert payload["pages"][0]["render_src"] == "_panels/score_p01.render.png"
        assert payload["pages"][0]["scan_src"] == "_panels/score_p01.scan.png"

        root_html = write_html_viewer(
            [report],
            out_dir,
            output_path=Path(tmp) / "review-viewer.html",
            title="Test Sonata",
            source_name="sonata.pdf",
            asset_prefix="review/sheets",
        )
        assert root_html is not None and root_html.is_file()
        root_payload = _extract_embedded_json(root_html.read_text(encoding="utf-8"))
        assert root_payload["pages"][0]["render_src"] == "review/sheets/_panels/score_p01.render.png"
        assert root_payload["pages"][0]["scan_src"] == "review/sheets/_panels/score_p01.scan.png"


def test_write_html_viewer_embed_images_and_script_escape():
    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp)
        report = _sample_report(out_dir, title_xss=True)
        html_path = write_html_viewer(
            [report],
            out_dir,
            title="</script><b>Title</b>",
            embed_images=True,
        )
        assert html_path is not None
        text = html_path.read_text(encoding="utf-8")
        assert "&lt;/script&gt;&lt;b&gt;Title&lt;/b&gt;" in text
        # No raw closing script tag inside the embedded JSON block.
        assert text.count("</script>") == 2
        payload = _extract_embedded_json(text)
        assert payload["pages"][0]["render_src"].startswith("data:image/png;base64,")
        assert payload["pages"][0]["scan_src"].startswith("data:image/png;base64,")


def test_write_html_viewer_handles_empty_reports():
    with tempfile.TemporaryDirectory() as tmp:
        assert write_html_viewer([], Path(tmp)) is None


def test_write_html_viewer_embeds_playback_notes_and_diagnostics():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        out_dir = root / "review" / "sheets"
        out_dir.mkdir(parents=True)
        report = _sample_report(out_dir)

        xml_path = root / "score.musicxml"
        xml_path.write_text(
            """<score-partwise version="4.0">
              <part-list><score-part id="P1"><part-name>P1</part-name></score-part></part-list>
              <part id="P1">
                <measure number="1">
                  <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef number="1"><sign>G</sign><line>2</line></clef></attributes>
                  <sound tempo="120"/>
                  <note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
                  <note><pitch><step>E</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
                </measure>
              </part>
            </score-partwise>""",
            encoding="utf-8",
        )
        rep_path = root / "review-report.json"
        rep_path.write_text(
            json.dumps(
                {
                    "verifier": [{"code": "tuplet-structure", "measure": 1, "detail": "sample detail"}],
                    "advisories": [],
                    "inferred_ties": [],
                }
            ),
            encoding="utf-8",
        )
        html_path = write_html_viewer(
            [report],
            out_dir,
            musicxml_path=xml_path,
            report_path=rep_path,
        )
        assert html_path is not None
        text = html_path.read_text(encoding="utf-8")
        assert "playPianoNote" in text
        assert "btn-play" in text
        assert "zoom-slider" in text
        assert 'value="blink"' in text
        assert "baseCanvas.offsetWidth" in text
        assert "baseCanvas.getBoundingClientRect().width" not in text
        assert "btn-lang" in text
        assert "scorepipe_viewer_lang" in text
        for label in ("并排对照", "整页擦除", "单小节擦除", "播放小节", "重点查", "建议查", "拍数异常", "Priority (", "Beats ("):
            assert label in text
        for raw_label in ("标红", "标黄"):
            assert raw_label not in text
        payload = _extract_embedded_json(text)
        assert payload["tempo_by_measure"]["1"] == 120.0
        assert payload["notes_by_measure"]["1"] == [[0.0, 2.0, 60, 1], [2.0, 2.0, 64, 1]]
        assert payload["diagnostics_by_measure"]["1"][0]["code"] == "tuplet-structure"


def test_extract_viewer_score_data_multipart():
    from scorepipe.proof_sheet.html_viewer import extract_viewer_score_data

    with tempfile.TemporaryDirectory() as tmp:
        xml_path = Path(tmp) / "score.musicxml"
        xml_path.write_text(
            """<score-partwise version="4.0">
              <part-list>
                <score-part id="P1"><part-name>Voice</part-name></score-part>
                <score-part id="P2"><part-name>Piano</part-name></score-part>
              </part-list>
              <part id="P1">
                <measure number="1">
                  <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef number="1"><sign>G</sign><line>2</line></clef></attributes>
                  <sound tempo="96"/>
                  <note><pitch><step>G</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff></note>
                </measure>
              </part>
              <part id="P2">
                <measure number="1">
                  <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef number="1"><sign>F</sign><line>4</line></clef></attributes>
                  <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><voice>1</voice><staff>1</staff></note>
                </measure>
              </part>
            </score-partwise>""",
            encoding="utf-8",
        )
        data = extract_viewer_score_data(xml_path)
        notes = data["notes_by_measure"]["1"]
        assert len(notes) == 2
        assert [0.0, 4.0, 67, 1] in notes
        assert [0.0, 4.0, 48, 2] in notes
        assert data["tempo_by_measure"]["1"] == 96.0
        assert data["meta_by_measure"]["1"]["note_count"] == 2


def test_run_proof_sheets_root_viewer_embeds_playback_and_diagnostics():
    from scorepipe.review.stages import ReviewHooks, run_proof_sheets

    with tempfile.TemporaryDirectory() as tmp:
        outdir = Path(tmp) / "delivery"
        outdir.mkdir(parents=True)
        page_dir = outdir / "work" / "copisteria"
        page_dir.mkdir(parents=True)
        sheets_dir = outdir / "review" / "sheets"
        pdf_path = Path(tmp) / "score.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n")

        (outdir / "score.musicxml").write_text(
            """<score-partwise version="4.0">
              <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
              <part id="P1">
                <measure number="1">
                  <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time><clef number="1"><sign>G</sign><line>2</line></clef></attributes>
                  <sound tempo="112"/>
                  <note><pitch><step>C</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
                  <note><pitch><step>G</step><octave>4</octave></pitch><duration>8</duration><voice>1</voice><staff>1</staff></note>
                </measure>
              </part>
            </score-partwise>""",
            encoding="utf-8",
        )
        (outdir / "report.json").write_text(
            json.dumps(
                {
                    "verifier": [{"code": "measure-length", "measure": 1, "detail": "test alert"}],
                    "advisories": [],
                    "inferred_ties": [],
                }
            ),
            encoding="utf-8",
        )

        def _fake_run(_cmd, _cwd):
            page_report = _sample_report(sheets_dir)
            page_json = sheets_dir / "score_p01.compare.json"
            page_json.write_text(json.dumps(page_report), encoding="utf-8")
            (sheets_dir / "review-viewer.html").write_text("<html></html>", encoding="utf-8")
            (sheets_dir / "review_sheet_summary.json").write_text(
                json.dumps(
                    {
                        "render_mode": "score-mscz",
                        "status": "complete",
                        "pdf_cover": {"title": "Regression Piece"},
                        "outputs": {"pages": [{"json": str(page_json)}]},
                    }
                ),
                encoding="utf-8",
            )
            return 0

        report = {"artifacts": {}, "findings": []}
        hooks = ReviewHooks(run=_fake_run)
        run_proof_sheets(
            outdir=outdir,
            page_dir=page_dir,
            pdf=pdf_path,
            python="python",
            musescore=None,
            report=report,
            root=Path(tmp),
            scripts_dir=Path(tmp),
            hooks=hooks,
        )

        root_html = outdir / "review-viewer.html"
        assert root_html.is_file()
        payload = _extract_embedded_json(root_html.read_text(encoding="utf-8"))
        assert payload["notes_by_measure"]["1"] == [[0.0, 2.0, 60, 1], [2.0, 2.0, 67, 1]]
        assert payload["tempo_by_measure"]["1"] == 112.0
        assert payload["meta_by_measure"]["1"]["note_count"] == 2
        assert payload["diagnostics_by_measure"]["1"][0]["code"] == "measure-length"
