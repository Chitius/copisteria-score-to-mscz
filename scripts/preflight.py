"""Read-only environment probe for the copisteria-score-to-mscz skill.

It reports what is present, records resolved paths, and never installs or downloads anything.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # the probe must still run when the pipeline package itself is missing or broken
    from scorepipe.cliargs import add_version_argument
    from scorepipe.console import harden_stdout
except Exception:  # pragma: no cover - reported by the scorepipe import check
    add_version_argument = None
    harden_stdout = None

if harden_stdout is not None:
    harden_stdout()

try:  # the probe must still run when the pipeline package itself is broken
    from scorepipe.discovery import find_musescore as _discover_musescore
except Exception:  # pragma: no cover - reported by the scorepipe import check
    _discover_musescore = None

# One shared environment contract (CLI > env > env.local.json > autodetect) for every script; see
# ``scorepipe.core.env``.  Imported defensively like ``discovery`` above: when the pipeline package
# itself cannot be imported, the probe still has to print the table that says so, so the shell flags
# are all it can honour in that one case (there is no env file to read either, which is the same as
# an empty config).
try:
    from scorepipe.core.env import default_env_file as _default_env_file_for_root
    from scorepipe.core.env import load_env
    from scorepipe.core.env import pick as _pick_shared
    from scorepipe.core.process import ENV_PROBE_TIMEOUT
    from scorepipe.core.process import run_tool
except Exception:  # pragma: no cover - reported by the scorepipe import check
    _default_env_file_for_root = None
    _pick_shared = None
    ENV_PROBE_TIMEOUT = 300.0

    def load_env(path) -> dict:  # type: ignore[misc]
        return {}

    def run_tool(args, *, timeout, what, cwd=None):  # type: ignore[misc]
        """:func:`scorepipe.core.process.run_tool`'s failure mode without the package.

        Every probe needs an interpreter, so with ``scorepipe`` unimportable there is nothing to
        run *through* it: the check reports this one line instead of crashing the table.
        """
        raise RuntimeError(f"{what} cannot run: scorepipe is not importable")


def _pick(explicit: str | None, variable: str, config: dict, key: str) -> str | None:
    if _pick_shared is not None:
        return _pick_shared(explicit, variable, config, key)
    return explicit or os.environ.get(variable) or None  # pragma: no cover - broken scorepipe


@dataclass
class Check:
    name: str
    ok: bool
    required: bool
    detail: str
    value: str = ""


def _run(python: str, code: str) -> tuple[bool, str]:
    """One interpreter probe: ``(ok, detail)``, never an exception.

    A missing interpreter or a probe that hangs is a *failed check* in the table this script
    prints, not a crash -- so the ``RuntimeError`` :func:`run_tool` raises for both is caught
    here and becomes the detail line.
    """
    try:
        completed = run_tool(
            [python, "-c", code], timeout=ENV_PROBE_TIMEOUT, what="interpreter probe"
        )
    except RuntimeError as exc:
        return False, str(exc)
    text = (completed.stdout or completed.stderr or "").strip().replace("\n", " ")
    return completed.returncode == 0, text[:300]


def _find_repo(explicit: str | None) -> Path | None:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("COPISTERIA_REPO"):
        candidates.append(Path(os.environ["COPISTERIA_REPO"]))
    here = Path.cwd()
    for base in (here, here.parent, here.parent.parent):
        candidates.extend(
            [
                base / "copisteria",
                base / "copisteria-main",
            ]
        )
    for candidate in candidates:
        if candidate and (
            (candidate / "copisteria").is_dir()
            or (candidate / "src").is_dir()
            or (candidate / "pyproject.toml").is_file()
        ):
            return candidate.resolve()
    return None


def _find_musescore(explicit: str | None) -> Path | None:
    if _discover_musescore is not None:
        located = _discover_musescore(explicit)
        if located:
            return Path(located).resolve()
        return None
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    for name in ("MuseScore4.exe", "musescore4", "mscore4", "MuseScore4"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    candidates.extend(
        [
            Path(r"C:\Program Files\MuseScore 4\bin\MuseScore4.exe"),
            Path("/Applications/MuseScore 4.app/Contents/MacOS/mscore"),
        ]
    )
    for candidate in candidates:
        if candidate and candidate.is_file():
            return candidate.resolve()
    return None


def _default_env_file() -> Path | None:
    """``env.local.json`` beside the caller, else beside the repository (``scorepipe.core.env``)."""
    if _default_env_file_for_root is None:  # pragma: no cover - broken scorepipe
        return None
    return _default_env_file_for_root(ROOT)


def probe(args: argparse.Namespace, config: dict | None = None) -> list[Check]:
    checks: list[Check] = []
    config = config or {}
    musicxml_only = getattr(args, "musicxml_only", False)
    py = _pick(args.python, "SCOREPIPE_PYTHON", config, "python") or sys.executable
    ok, detail = _run(py, "import sys; print(sys.version.split()[0])")
    checks.append(Check("pipeline python", ok, True, detail, py))
    ok, detail = _run(py, "import scorepipe; print(scorepipe.__file__)")
    checks.append(Check("scorepipe import", ok, True, detail, py))

    omr_python = _pick(args.omr_python, "COPISTERIA_PYTHON", config, "omr_python") or py
    ok, detail = _run(omr_python, "import sys; print(sys.version.split()[0])")
    checks.append(Check("OMR python", ok, True, detail, omr_python))
    ok, detail = _run(omr_python, "import copisteria; print(copisteria.__file__)")
    checks.append(Check("copisteria import", ok, True, detail, omr_python))
    if ok:
        fork_ok, fork_detail = _run(
            omr_python,
            "import copisteria; feats = getattr(copisteria, 'FORK_FEATURES', None); "
            "print(f'scorepipe fork ({len(feats)} native features)' if feats else 'stock upstream (runtime hooks will compensate)')",
        )
        checks.append(
            Check(
                "copisteria fork",
                fork_ok and "scorepipe fork" in fork_detail,
                False,
                fork_detail or "unknown",
                fork_detail,
            )
        )
    # Informational: which accelerator that interpreter's torch can see.  It is *not* required --
    # the whole OMR pipeline is CPU-capable -- but it is the one fact a `convert.py --device cuda`
    # user needs before spending a run on a checkpoint a CPU-only torch cannot load (that failure
    # happens inside torch.load, after the pages are already rasterised).
    device_ok, device_detail = _run(
        omr_python,
        "import torch; print('cuda' if torch.cuda.is_available() else 'cpu')",
    )
    checks.append(
        Check(
            "OMR torch device",
            device_ok,
            False,
            device_detail or "unreadable",
            device_detail,
        )
    )

    repo = _find_repo(_pick(args.repo, "COPISTERIA_REPO", config, "copisteria_repo"))
    checks.append(
        Check("copisteria source", repo is not None, True, str(repo or "not found"), str(repo or ""))
    )
    if repo is not None:
        models_dir = repo / "models"
        models = sorted(models_dir.rglob("*.pt")) if models_dir.is_dir() else []
        checks.append(
            Check(
                "copisteria weights",
                bool(models),
                True,
                f"{len(models)} .pt file(s) under {models_dir}",
                str(models_dir),
            )
        )
    musescore = _find_musescore(_pick(args.musescore, "MUSESCORE_EXE", config, "musescore"))
    checks.append(
        Check(
            "MuseScore 4",
            musescore is not None,
            not musicxml_only,
            str(musescore or "not found; MusicXML-only delivery"),
            str(musescore or ""),
        )
    )
    # Full delivery additionally requires MuseScore. Both PDF modes need OMR weights and the
    # page-count/raster tools; pdfimages is optional because pdftoppm is the extraction fallback.
    # pdftotext/pdftocairo remain optional producer/vector-forensics tools.
    for tool in ("pdfinfo", "pdftoppm", "pdfimages", "pdftotext", "pdftocairo"):
        found = shutil.which(tool)
        required = tool in ("pdfinfo", "pdftoppm")
        checks.append(Check(tool, bool(found), required, found or "not found", found or ""))
    return checks


def doctor_hints(checks: list[Check], *, platform: str | None = None) -> list[str]:
    """Return read-only, OS-specific remediation commands for failed or optional checks."""
    plat = (platform or sys.platform).lower()
    by_name = {c.name: c for c in checks}
    hints: list[str] = []

    if (c := by_name.get("scorepipe import")) and not c.ok:
        hints.append(
            "Install scorepipe in editable mode:\n"
            "  python -m pip install -e ."
        )

    cop_src = by_name.get("copisteria source")
    cop_imp = by_name.get("copisteria import")
    if (cop_src and not cop_src.ok) or (cop_imp and not cop_imp.ok):
        py_bin = (
            r"path\to\.venv-copisteria\Scripts\python.exe"
            if plat.startswith("win")
            else "path/to/.venv-copisteria/bin/python"
        )
        hints.append(
            "Set up copisteria (Python 3.12+ recommended) and record paths:\n"
            "  # Recommended fork with native scorepipe OMR fixes:\n"
            "  git clone -b scorepipe https://github.com/Chitius/copisteria.git\n"
            "  # (stock upstream https://github.com/kobimusic/copisteria.git is also supported via runtime hooks)\n"
            "  # create copisteria venv and install per README, then run:\n"
            f'  python scripts/preflight.py --omr-python "{py_bin}" --repo "path/to/copisteria" --save env.local.json'
        )

    if (c := by_name.get("copisteria weights")) and not c.ok:
        hints.append(
            "Download upstream copisteria model weights (.pt) into <copisteria>/models/ per upstream docs."
        )

    ms = by_name.get("MuseScore 4")
    if ms and not ms.ok:
        if plat.startswith("win"):
            install_cmd = "  winget install Musescore.Musescore"
        elif plat == "darwin":
            install_cmd = "  brew install --cask musescore"
        else:
            install_cmd = "  # install MuseScore 4 via your distro package manager or AppImage"
        hints.append(
            "Install MuseScore 4 (or pass --musicxml-only for MusicXML-only delivery):\n"
            f"{install_cmd}\n"
            '  # if installed in a custom folder, pass --musescore "path/to/MuseScore4" --save env.local.json'
        )

    missing_poppler = [
        name
        for name in ("pdfinfo", "pdftoppm", "pdfimages", "pdftotext", "pdftocairo")
        if (c := by_name.get(name)) and not c.ok
    ]
    if missing_poppler:
        if plat.startswith("win"):
            poppler_cmd = "  winget install oschwartz10612.Poppler   # or: conda install -c conda-forge poppler"
        elif plat == "darwin":
            poppler_cmd = "  brew install poppler"
        else:
            poppler_cmd = "  sudo apt install poppler-utils"
        hints.append(
            f"Install poppler utilities (missing: {', '.join(missing_poppler)}):\n"
            f"{poppler_cmd}"
        )

    if not any(c.required and not c.ok for c in checks):
        hints.append(
            "Smoke test on page 1 of a sample PDF:\n"
            '  python scripts/convert.py "score.pdf" --range 1-1 --outdir "out/smoke"\n'
            '  python scripts/review.py "score.pdf" --pages "out/smoke/work/copisteria" --skip-facts --outdir "review/smoke"'
        )
    return hints


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe the copisteria-score-to-mscz environment without changing it")
    if add_version_argument is not None:  # the probe also runs when scorepipe itself is broken
        add_version_argument(parser)
    parser.add_argument("--repo", help="copisteria source checkout")
    parser.add_argument(
        "--converter",
        help="deprecated legacy converter path (no longer required; built-in adapter is used)",
    )
    parser.add_argument("--python", help="interpreter that imports scorepipe")
    parser.add_argument("--omr-python", help="interpreter that imports copisteria")
    parser.add_argument("--musescore", help="MuseScore executable")
    parser.add_argument(
        "--env",
        help="env.local.json written by --save; explicit flags and COPISTERIA_*/MUSESCORE_EXE "
        "environment variables still win. Defaults to ./env.local.json or <repo>/env.local.json",
    )
    parser.add_argument("--save", help="write resolved paths to this JSON file")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument(
        "--musicxml-only",
        action="store_true",
        help="allow missing MuseScore; OMR weights, pdfinfo and pdftoppm are still required",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="print OS-specific installation/setup commands for missing tools (still read-only)",
    )
    args = parser.parse_args(argv)

    if args.env and not Path(args.env).is_file():
        # Explicitly naming a missing file is a typo, not "no saved defaults" (an autodetected
        # env.local.json may simply be absent).  Same wording/exit code as convert.py.
        print(f"error: env file not found: {args.env}", file=sys.stderr)
        return 1
    env_path = args.env or _default_env_file()
    config = load_env(env_path)

    checks = probe(args, config)
    # ``--json`` is a machine channel: ``json.loads(stdout)``/``jq`` must see exactly one array, so
    # every human progress line moves to stderr instead of following the JSON on stdout.
    human = sys.stderr if args.json else sys.stdout
    if args.json:
        print(json.dumps([asdict(check) for check in checks], ensure_ascii=False, indent=2))
    else:
        for check in checks:
            mark = "OK " if check.ok else ("MISS" if check.required else "opt ")
            print(f"[{mark}] {check.name:24s} {check.detail}")
    missing = [check.name for check in checks if check.required and not check.ok]
    if args.save:
        payload = {
            "python": next((c.value for c in checks if c.name == "pipeline python"), sys.executable),
            "omr_python": next((c.value for c in checks if c.name == "OMR python"), ""),
            "copisteria_repo": next((c.value for c in checks if c.name == "copisteria source"), ""),
            "musescore": next((c.value for c in checks if c.name == "MuseScore 4"), ""),
            "missing": missing,
        }
        Path(args.save).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"saved: {args.save}", file=human)
    if args.doctor:
        hints = doctor_hints(checks)
        if hints:
            print("\ndoctor recommendations (read-only; nothing was installed):", file=human)
            for idx, hint in enumerate(hints, start=1):
                print(f"{idx}. {hint}", file=human)
    if missing:
        print("missing required: " + ", ".join(missing), file=human)
        return 1
    mode = "MusicXML-only" if args.musicxml_only else "full PDF/MSCZ delivery"
    print(f"environment ready ({mode})", file=human)
    return 0


if __name__ == "__main__":
    sys.exit(main())
