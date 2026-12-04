"""Tests for 5-line staff guide detection and visual overlay."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from scorepipe.bbox_probe import (
    STAFF_GUIDE_COLORS,
    crop_page,
    detect_crop_staff_lines,
    overlay_staff_guides,
)
from scorepipe.proof_sheet.geometry import staff_line_positions

ROOT = Path(__file__).resolve().parents[1]


def _make_grand_staff_image(width: int = 500, height: int = 320) -> tuple[Image.Image, list[list[int]]]:
    im = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(im)
    staves = [
        [60, 72, 84, 96, 108],
        [180, 192, 204, 216, 228],
    ]
    for lines in staves:
        for y in lines:
            draw.line([(20, y), (width - 20, y)], fill=(15, 15, 15), width=2)
    # Add a few vertical barlines and noteheads so the image is non-trivial.
    draw.line([(20, 60), (20, 228)], fill=(15, 15, 15), width=2)
    draw.line([(width - 20, 60), (width - 20, 228)], fill=(15, 15, 15), width=2)
    draw.ellipse([(140, 78), (154, 90)], fill=(15, 15, 15))
    draw.ellipse([(260, 198), (274, 210)], fill=(15, 15, 15))
    return im, staves


def test_staff_line_positions_detects_grand_staff():
    im, expected = _make_grand_staff_image()
    ink = np.asarray(im.convert("L")) < 175
    detected = staff_line_positions(ink, im.width)
    assert len(detected) == 2
    for got, exp in zip(detected, expected):
        assert len(got) == 5
        for g, e in zip(got, exp):
            assert abs(g - e) <= 1.0


def test_staff_line_positions_recovers_single_missing_inner_line():
    im = Image.new("RGB", (400, 160), "white")
    draw = ImageDraw.Draw(im)
    # Missing middle line (y=80)
    for y in (56, 68, 92, 104):
        draw.line([(20, y), (380, y)], fill=(10, 10, 10), width=2)
    ink = np.asarray(im.convert("L")) < 175
    detected = staff_line_positions(ink, im.width)
    assert len(detected) == 1
    assert len(detected[0]) == 5
    assert abs(detected[0][2] - 80.0) <= 1.0


def test_staff_line_positions_drops_extra_ledger_line():
    im = Image.new("RGB", (400, 180), "white")
    draw = ImageDraw.Draw(im)
    # 5 real lines + 1 long accidental extra line below with slight irregularity
    for y in (50, 62, 74, 86, 98, 114):
        draw.line([(20, y), (380, y)], fill=(10, 10, 10), width=2)
    ink = np.asarray(im.convert("L")) < 175
    detected = staff_line_positions(ink, im.width)
    assert len(detected) == 1
    assert len(detected[0]) == 5
    for g, e in zip(detected[0], (50, 62, 74, 86, 98)):
        assert abs(g - e) <= 1.0


def test_overlay_staff_guides_tints_each_line_distinctly():
    im, expected = _make_grand_staff_image()
    guided = overlay_staff_guides(im, alpha=120)
    assert guided.size == im.size
    # Sample on a clean horizontal span of staff 1: each line's RGB should shift toward its guide color.
    px = guided.load()
    for idx, y in enumerate(expected[0]):
        r, g, b = px[320, y]
        target = STAFF_GUIDE_COLORS[idx]
        # The dominant channel of the guide color must exceed the non-dominant channel(s).
        if target[0] > max(target[1], target[2]) + 50:
            assert r > b
        elif target[1] > max(target[0], target[2]) + 50:
            assert g > r and g > b
        elif target[2] > max(target[0], target[1]) + 50:
            assert b > r


def test_overlay_staff_guides_graceful_on_blank_image():
    blank = Image.new("RGB", (200, 120), "white")
    assert detect_crop_staff_lines(blank) == []
    out = overlay_staff_guides(blank)
    assert out.size == blank.size


def test_crop_page_and_cli_staff_guides():
    im, _ = _make_grand_staff_image()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        src = tmp_path / "page-01.png"
        out = tmp_path / "crop-guided.png"
        im.save(src)

        plain = crop_page(src, [0, 0, 500, 320], bbox_space="image-px", zoom=2.0, staff_guides=False)
        guided = crop_page(src, [0, 0, 500, 320], bbox_space="image-px", zoom=2.0, staff_guides=True)
        assert guided.size == plain.size == (1000, 640)
        assert np.abs(np.asarray(guided, dtype=int) - np.asarray(plain, dtype=int)).max() > 20

        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "page_probe.py"),
                "crop",
                "--image",
                str(src),
                "--bbox",
                "0,0,500,320",
                "--bbox-space",
                "image-px",
                "--zoom",
                "2",
                "--staff-guides",
                "-o",
                str(out),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert out.is_file()
