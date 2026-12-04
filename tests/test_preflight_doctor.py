"""Tests for scripts/preflight.py --doctor read-only diagnostic hints."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_preflight():
    spec = importlib.util.spec_from_file_location("preflight_mod", ROOT / "scripts" / "preflight.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_doctor_hints_cover_missing_tools_per_platform():
    mod = _load_preflight()
    Check = mod.Check
    checks = [
        Check("pipeline python", True, True, "3.12.0"),
        Check("scorepipe import", False, True, "missing"),
        Check("OMR python", True, True, "3.12.0"),
        Check("copisteria import", False, True, "missing"),
        Check("copisteria source", False, True, "not found"),
        Check("copisteria weights", False, True, "0 .pt"),
        Check("MuseScore 4", False, True, "not found"),
        Check("pdfinfo", False, True, "not found"),
        Check("pdftoppm", False, True, "not found"),
    ]

    win_hints = "\n".join(mod.doctor_hints(checks, platform="win32"))
    assert "pip install -e ." in win_hints
    assert "winget install Musescore.Musescore" in win_hints
    assert "winget install oschwartz10612.Poppler" in win_hints
    assert "Smoke test" not in win_hints

    mac_hints = "\n".join(mod.doctor_hints(checks, platform="darwin"))
    assert "brew install --cask musescore" in mac_hints
    assert "brew install poppler" in mac_hints

    linux_hints = "\n".join(mod.doctor_hints(checks, platform="linux"))
    assert "sudo apt install poppler-utils" in linux_hints


def test_doctor_hints_prints_smoke_test_when_ready():
    mod = _load_preflight()
    Check = mod.Check
    checks = [
        Check("pipeline python", True, True, "3.12.0"),
        Check("scorepipe import", True, True, "ok"),
        Check("OMR python", True, True, "3.12.0"),
        Check("copisteria import", True, True, "ok"),
        Check("copisteria source", True, True, "ok"),
        Check("copisteria weights", True, True, "2 .pt"),
        Check("MuseScore 4", True, True, "ok"),
        Check("pdfinfo", True, True, "ok"),
        Check("pdftoppm", True, True, "ok"),
    ]
    hints = mod.doctor_hints(checks, platform="win32")
    assert len(hints) == 1
    assert "convert.py" in hints[0] and "review.py" in hints[0]
