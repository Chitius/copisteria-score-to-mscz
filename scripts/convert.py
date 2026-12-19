"""End-to-end skill wrapper: PDF -> OMR pages -> scorepipe -> mscz/pdf.

This is intentionally a thin orchestrator. The OMR engine stays external and the pipeline stays
inside `scorepipe`; this script records the commands and artifacts so a delivery is auditable.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scorepipe.loader import page_coverage_errors  # noqa: E402
from scorepipe import __version__  # noqa: E402
from scorepipe.cliargs import add_version_argument  # noqa: E402
from scorepipe.console import harden_stdout, tee_stdout  # noqa: E402
from scorepipe.core.env import default_env_file as _default_env_file_for_root  # noqa: E402
from scorepipe.core.env import load_env as _load_config  # noqa: E402
from scorepipe.core.env import pick as _pick  # noqa: E402
from scorepipe.core.process import (  # noqa: E402
    ENV_PROBE_TIMEOUT,
    OMR_TIMEOUT,
    PDFINFO_TIMEOUT,
    ascii_safe_path,
    budget_for,
    command_label,
    run_tool,
)
from scorepipe.notation_patches import load_patches  # noqa: E402
from scorepipe.review_excerpt import check_source_hashes, sha256_file  # noqa: E402

harden_stdout()

try:
    from scorepipe.copisteria import parse_page_range as _parse_page_range
    from scorepipe.copisteria import run_copisteria as _run_copisteria
    from scorepipe.discovery import find_musescore as _discover_musescore
except Exception:  # pragma: no cover - the scorepipe import is probed separately
    _discover_musescore = None
    _parse_page_range = None
    _run_copisteria = None


def _run(command: list[str], cwd: Path, tolerate: bool = False) -> tuple[int, str]:
    """Run one delivery child; a timeout or an unstartable binary raises ``RuntimeError``.

    Three kinds of command pass through here -- the OMR converter, ``scorepipe.cli`` and
    MuseScore -- so the budget comes from the command itself
    (:func:`scorepipe.core.process.budget_for`): the converter keeps the OMR hour, a repair run
    gets the probe budget and MuseScore its export budget.
    """
    print("+ " + " ".join(str(part) for part in command))
    completed = run_tool(
        [str(part) for part in command],
        timeout=budget_for(command, default=OMR_TIMEOUT),
        what=command_label(command),
        cwd=cwd,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    if output.strip():
        print(output.rstrip())
    if completed.returncode != 0 and not tolerate:
        raise RuntimeError(f"command failed ({completed.returncode}): {' '.join(map(str, command))}")
    return completed.returncode, output


def _resolve_page_dir(work: Path) -> Path | None:
    expected = work / "copisteria"
    if expected.is_dir() and list(expected.glob("*.musicxml")):
        return expected
    groups: dict[Path, list[Path]] = {}
    for page in work.rglob("*.musicxml"):
        groups.setdefault(page.parent, []).append(page)
    if not groups:
        return None
    return max(groups, key=lambda parent: len(groups[parent]))


def _find_musescore(explicit: str | None) -> Path | None:
    if _discover_musescore is not None:
        located = _discover_musescore(explicit)
        return Path(located) if located else None
    candidates = [explicit, os.environ.get("MUSESCORE_EXE")]
    for name in ("MuseScore4.exe", "MuseScore4", "mscore4", "musescore4"):
        from shutil import which

        found = which(name)
        if found:
            candidates.append(found)
    candidates.extend(
        [
            r"C:\Program Files\MuseScore 4\bin\MuseScore4.exe",
            r"C:\Program Files\MuseScore 4\bin\mscore4.exe",
            "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
        ]
    )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _pdf_pages(pdf: Path) -> int | None:
    from shutil import which

    binary = which("pdfinfo")
    if not binary:
        return None
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool([binary, str(safe_pdf)], timeout=PDFINFO_TIMEOUT, what="pdfinfo")
    if completed.returncode != 0:
        raise RuntimeError(f"pdfinfo failed: {(completed.stderr or completed.stdout or '').strip()[:400]}")
    for line in completed.stdout.splitlines():
        if line.lower().startswith("pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None


def _default_env_file() -> Path | None:
    """``env.local.json`` beside the caller, else beside the repository (``scorepipe.core.env``).

    ``preflight.py --save`` writes it once; reading it back here is what makes the documented
    two-step quick start work without repeating every path on every command.
    """
    return _default_env_file_for_root(ROOT)


#: ``python -c`` probe: which accelerator the OMR interpreter's torch can see.
_TORCH_DEVICE_PROBE = "import torch; print('cuda' if torch.cuda.is_available() else 'cpu')"


def _probe_torch_device(python: str) -> str:
    """``"cuda"``, ``"cpu"`` or ``""`` (unreadable) for one interpreter's torch.

    Read-only: it imports torch and asks.  A missing or broken interpreter returns ``""`` so the
    caller can name the real problem instead of raising from a probe.
    """
    try:
        completed = run_tool(
            [python, "-c", _TORCH_DEVICE_PROBE], timeout=ENV_PROBE_TIMEOUT, what="torch device probe"
        )
    except RuntimeError:
        return ""
    if completed.returncode != 0:
        return ""
    return (completed.stdout or "").strip().splitlines()[-1].strip() if completed.stdout else ""


def _check_cuda_device(parser: argparse.ArgumentParser, omr_python: str, device: str) -> None:
    """Refuse a CUDA device the OMR interpreter cannot use, before any page is rasterised.

    A CUDA-saved checkpoint in a CPU-only torch fails inside ``torch.load`` *after* the pages have
    been extracted, with a message about ``map_location`` that never names the interpreter that
    lacks CUDA.  One probe on the command line turns that into an actionable error.
    """
    if "cuda" not in device.lower():
        return
    available = _probe_torch_device(omr_python)
    if available == "cuda":
        return
    parser.error(
        f"--device {device}: torch in the OMR interpreter ({omr_python}) reports "
        f"{available or 'no readable device'}; drop --device to run on the CPU"
    )


#: Files that carry the *audit trail* of a run, archived before ``--force`` replaces them.
_AUDIT_FILES = ("report.json", "delivery.json")


def _archive_previous(outdir: Path) -> Path | None:
    """Keep the audit trail of the run ``--force`` is about to replace.

    ``--force`` means "replace the delivery", not "erase the evidence".  The previous
    ``report.json`` holds the phase trace and the verifier list of the run being replaced, which is
    the only way to compare two attempts at the same bar after the second one has overwritten the
    first.  A retried run usually explains the defect that the retry fixes.
    """
    present = [outdir / name for name in _AUDIT_FILES if (outdir / name).is_file()]
    if not present:
        return None
    target = outdir / "history" / time.strftime("%Y%m%d-%H%M%S")
    target.mkdir(parents=True, exist_ok=True)
    for path in present:
        shutil.copy2(path, target / path.name)
    return target


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PDF -> OMR -> scorepipe -> MuseScore delivery")
    add_version_argument(parser)
    parser.add_argument("pdf", help="input score PDF")
    parser.add_argument("--outdir", help="delivery directory (default: <pdf>_deliver)")
    parser.add_argument("--work-dir", help="OMR work directory (default: <outdir>/work)")
    parser.add_argument(
        "--env",
        help="env.local.json written by preflight.py (default: ./env.local.json or <repo>/env.local.json)",
    )
    parser.add_argument("--python", help="interpreter that imports scorepipe")
    parser.add_argument("--omr-python", help="interpreter that imports copisteria")
    parser.add_argument("--repo", help="copisteria source checkout")
    parser.add_argument(
        "--detector",
        default="28m",
        choices=("28m", "2m"),
        help="copisteria symbol detector (default: 28m)",
    )
    parser.add_argument("--device", help="copisteria torch device (e.g. cpu, cuda)")
    parser.add_argument("--range", dest="page_range", help="PDF page range to transcribe (e.g. 1-4)")
    parser.add_argument(
        "--no-omr-hooks",
        action="store_true",
        help="run upstream copisteria.pipeline directly without scorepipe runtime hooks",
    )
    parser.add_argument(
        "--no-deskew",
        action="store_true",
        help="disable automatic pre-OMR skew correction on tilted scanned pages",
    )
    parser.add_argument(
        "--jobs",
        default="1",
        help=(
            "parallel OMR worker processes for multi-page PDFs (integer >= 1 or 'auto', "
            "default: 1); 'auto' caps workers by CPU cores and available physical memory"
        ),
    )
    parser.add_argument(
        "--converter",
        help="optional legacy external converter script (deprecated; built-in copisteria adapter is used by default)",
    )
    parser.add_argument("--musescore", help="MuseScore executable")
    parser.add_argument("--pages", help="reuse an existing page directory; skip OMR")
    parser.add_argument("--facts", help="facts JSON for credits/marks")
    parser.add_argument(
        "--patches",
        help="constrained notation patches JSON (all SUPPORTED_PATCH_OPS, see references/notation-patches.md)",
    )
    parser.add_argument("--title")
    parser.add_argument("--subtitle", help="subtitle credit, printed under the title")
    parser.add_argument("--composer")
    parser.add_argument("--arranger")
    parser.add_argument("--no-mscz", action="store_true", help="stop after MusicXML")
    parser.add_argument(
        "--truncate-overfull",
        action="store_true",
        help="apply forced overfull-measure truncation to the .mscz display copy (default in review.py)",
    )
    parser.add_argument("--no-pdf", action="store_true", help="do not render a review PDF")
    parser.add_argument("--export-midi", action="store_true", help="also export score.mid via MuseScore")
    parser.add_argument("--export-parts", action="store_true", help="split multi-part MusicXML into parts/ (with .mscz when MuseScore is available)")
    parser.add_argument("--concert-score", action="store_true", help="also export a concert-pitch C-score MusicXML copy")
    parser.add_argument(
        "--review",
        action="store_true",
        help="run scripts/review.py --skip-facts after conversion and print an executive delivery summary",
    )
    parser.add_argument(
        "--review-outdir",
        help="review output directory when --review is enabled (default: <outdir>/review)",
    )
    parser.add_argument("--max-rounds", type=int, default=32)
    parser.add_argument(
        "--divisions",
        type=int,
        help=(
            "minimum <divisions> for the merged page grid; durations are rescaled by one factor, "
            "so nothing sounds differently (use a multiple of 5 for quintuplets)"
        ),
    )
    parser.add_argument("--force", action="store_true", help="replace existing delivery artifacts")
    parser.add_argument(
        "--log-file",
        help="also write everything this run prints (stdout and stderr) to this UTF-8 file",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.log_file:
        with tee_stdout(args.log_file):
            return _execute(args, parser)
    return _execute(args, parser)


def _execute(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.max_rounds < 1:
        parser.error("--max-rounds must be at least 1")

    if args.env and not Path(args.env).is_file():
        # An explicit --env that does not exist is a typo, not "no defaults": the autodetected
        # env.local.json may be absent, an explicitly named file may not.  Same wording and exit
        # code as ``preflight.py``/``review.py`` so a wrapper can tell the two apart.
        print(f"error: env file not found: {args.env}", file=sys.stderr)
        return 1
    env_path = args.env or _default_env_file()
    config = _load_config(str(env_path) if env_path else None)
    pdf = Path(args.pdf).expanduser().resolve()
    if not pdf.is_file():
        parser.error(f"PDF not found: {pdf}")

    # Load each input envelope once and reject facts/patches written against another source PDF
    # before spending time on OMR or invoking the repair pipeline.
    facts_payload = {}
    if args.facts:
        facts_payload = json.loads(Path(args.facts).read_text(encoding="utf-8-sig"))
    patches_payload = load_patches(args.patches) if args.patches else None
    if args.facts or patches_payload is not None:
        pdf_sha256 = sha256_file(pdf)
        hash_failed = False
        for label, payload in (("facts", facts_payload), ("patches", patches_payload)):
            if payload is None:
                continue
            for problem in check_source_hashes(payload, pdf_sha256=pdf_sha256):
                print(f"error: {label}: {problem}", file=sys.stderr)
                hash_failed = True
        if hash_failed:
            return 1

    outdir = Path(args.outdir or (pdf.with_name(pdf.stem + "_deliver"))).resolve()
    work = Path(args.work_dir or (outdir / "work")).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    pipeline_python = _pick(args.python, "SCOREPIPE_PYTHON", config, "python") or sys.executable
    omr_python = _pick(args.omr_python, "COPISTERIA_PYTHON", config, "omr_python") or pipeline_python
    repo = _pick(args.repo, "COPISTERIA_REPO", config, "copisteria_repo")
    converter = args.converter
    musescore = _find_musescore(_pick(args.musescore, "MUSESCORE_EXE", config, "musescore"))

    page_dir: Path | None
    omr_command: list[str] | None = None
    started = time.time()
    if not args.pages and args.device:
        # Fail before the pages are rasterised: the checkpoint load is where a CPU-only torch
        # used to die, minutes in, with a message that never named this interpreter.
        _check_cuda_device(parser, omr_python, args.device)
    if args.pages:
        page_dir = Path(args.pages).resolve()
        if not page_dir.is_dir():
            parser.error(f"page directory not found: {page_dir}")
        if args.device:
            # No OMR runs on a reused page directory, so the device is moot there.
            print(f"note: --device {args.device} ignored (--pages reuses existing OMR output)")
    elif converter:
        if not repo:
            parser.error("legacy --converter needs --repo (or an env file from preflight.py)")
        omr_command = [
            omr_python,
            converter,
            str(pdf),
            "--repo",
            repo,
            "--python",
            omr_python,
            "--work-dir",
            str(work),
            "--no-mscz",
            "--no-credits",
            "--no-marks",
            "--no-auto-facts",
            "--no-text-check",
        ]
        code, _ = _run(omr_command, cwd=Path(__file__).resolve().parents[1], tolerate=True)
        page_dir = _resolve_page_dir(work)
        if page_dir is None:
            raise RuntimeError(f"OMR produced no page MusicXML under {work} (exit {code})")
        if code != 0:
            print(f"warning: OMR exited {code} after writing {page_dir}; continuing with page files")
    else:
        if not repo:
            parser.error("OMR needs --repo (or an env file from preflight.py)")
        if _run_copisteria is None:
            raise RuntimeError("scorepipe.copisteria could not be imported")
        page_dir, omr_command = _run_copisteria(
            pdf,
            work,
            omr_python=omr_python,
            repo=repo,
            detector=args.detector,
            device=args.device,
            page_range=args.page_range,
            force=args.force,
            hooks=not args.no_omr_hooks,
            deskew=not args.no_deskew,
            jobs=args.jobs,
        )

    expected_pages = _pdf_pages(pdf)
    first_page = 1
    if expected_pages is not None and args.page_range and _parse_page_range is not None:
        first_page, last_page = _parse_page_range(args.page_range, expected_pages)
        expected_pages = last_page - first_page + 1
    page_paths = list(page_dir.glob("*.musicxml"))
    if expected_pages is not None:
        problems = page_coverage_errors(page_paths, expected_pages, first_page=first_page)
        if problems:
            raise RuntimeError("page coverage mismatch: " + "; ".join(problems))

    musicxml = outdir / "score.musicxml"
    report = outdir / "report.json"
    existing = [path for path in (musicxml, report, outdir / "score.mscz", outdir / "score.pdf") if path.exists()]
    if existing and not args.force:
        parser.error("output already exists; pass --force to replace: " + ", ".join(str(path) for path in existing))
    if existing:
        archived = _archive_previous(outdir)
        replaced = ", ".join(path.name for path in existing)
        if archived is not None:
            print(f"note: --force replaces {replaced}; the previous audit trail is kept in {archived}")
        else:
            print(f"note: --force replaces {replaced}")
    for stale in (musicxml, report, outdir / "score.mscz", outdir / "score.pdf"):
        stale.unlink(missing_ok=True)
    score_command = [
        pipeline_python,
        "-m",
        "scorepipe.cli",
        str(page_dir),
        "-o",
        str(musicxml),
        "--report",
        str(report),
        "--max-rounds",
        str(args.max_rounds),
    ]
    if getattr(args, "divisions", None):
        score_command.extend(["--divisions", str(args.divisions)])
    if args.patches:
        score_command.extend(["--patches", str(Path(args.patches).resolve())])
    # Collect every credit into one facts file, in the order the title frame reads top to bottom.
    # Passing --title/--composer on the command line *and* --arranger through a facts file used to
    # interleave the two channels (arranger first), which moved the MuseScore title frame after
    # measure 1.  One file also makes delivery.json's audit trail show all four credits.
    #
    # A credit the facts file already declares wins: appending the flag's wording as well printed
    # the title twice and put a bare composer name under the printed credit line, and only a
    # render showed it.  The facts file is the evidence-backed channel, the flags are shorthand.
    credits = facts_payload.setdefault("credits", [])
    declared: dict[str, str] = {}
    for credit in credits:
        if not isinstance(credit, dict):
            continue
        text = (credit.get("text") or "").strip()
        if text:
            declared.setdefault((credit.get("type") or "title").strip(), text)
    for credit_type, text in (
        ("title", args.title),
        ("subtitle", args.subtitle),
        ("composer", args.composer),
        ("arranger", args.arranger),
    ):
        if not text:
            continue
        if credit_type in declared:
            print(
                f"note: --{credit_type} ignored: the facts file already declares "
                f"{declared[credit_type]!r}",
                file=sys.stderr,
            )
            continue
        credits.append({"type": credit_type, "text": text})
        declared[credit_type] = text
    if credits:
        order = {"title": 0, "subtitle": 1, "composer": 2, "arranger": 3, "transcriber": 3, "lyricist": 4, "translator": 4, "copyright": 5}
        credits.sort(key=lambda credit: order.get((credit.get("type") or "title").strip(), 5))
    if args.facts or credits or facts_payload.get("marks") or facts_payload.get("parts"):
        facts_path = outdir / "facts.json"
        facts_path.write_text(
            json.dumps(facts_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        score_command.extend(["--facts", str(facts_path)])

    mscz = None if args.no_mscz else outdir / "score.mscz"
    if mscz is not None:
        score_command.extend(["--mscz-out", str(mscz)])
        if args.truncate_overfull:
            score_command.append("--truncate-overfull")
        if musescore:
            score_command.extend(["--musescore", str(musescore)])
    pipeline_exit, _ = _run(score_command, cwd=Path(__file__).resolve().parents[1], tolerate=True)

    pdf_out = None
    render_exit = None
    if mscz is not None and mscz.is_file() and not args.no_pdf and musescore:
        pdf_out = outdir / "score.pdf"
        render_exit, _ = _run(
            [musescore, "-f", "-o", str(pdf_out), str(mscz)],
            cwd=Path(__file__).resolve().parents[1],
            tolerate=True,
        )
    pdf_written = bool(pdf_out and pdf_out.is_file() and pdf_out.stat().st_size > 0)
    if render_exit == 0 and not pdf_written:
        # A successful process exit is not a successful render when the requested artifact is absent.
        print(f"error: renderer exited 0 but wrote no non-empty PDF: {pdf_out}", file=sys.stderr)
        render_exit = 1

    extra_artifacts: dict[str, object] = {}
    if musicxml.is_file():
        from scorepipe.score_export import export_concert_score, export_midi, split_parts

        if args.concert_score:
            concert_info = export_concert_score(musicxml, outdir / "score-concert.musicxml")
            extra_artifacts["concert_musicxml"] = concert_info["path"]
            print(f"concert:  {concert_info['path']}")
        if args.export_parts:
            parts_info = split_parts(
                musicxml,
                outdir / "parts",
                musescore=str(musescore) if musescore else None,
                export_mscz=bool(musescore and not args.no_mscz),
            )
            extra_artifacts["parts"] = parts_info
            print(f"parts:    {len(parts_info)} part(s) -> {outdir / 'parts'}")
        if args.export_midi and musescore:
            midi_src = mscz if (mscz is not None and mscz.is_file()) else musicxml
            midi_path = export_midi(midi_src, outdir / "score.mid", musescore=str(musescore))
            extra_artifacts["midi"] = str(midi_path)
            print(f"midi:     {midi_path}")

    manifest = {
        "skill": "copisteria-score-to-mscz",
        "tool_version": __version__,
        "reviewed": False,
        "delivery": "pipeline draft; run scripts/review.py before delivery",
        "ready": pipeline_exit == 0 and (render_exit is None or render_exit == 0),
        "pipeline_exit": pipeline_exit,
        "render_exit": render_exit,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)),
        "pdf": str(pdf),
        "outdir": str(outdir),
        "work_dir": str(work),
        "page_dir": str(page_dir),
        "omr_command": omr_command,
        "pipeline_command": score_command,
        "musescore": str(musescore) if musescore else None,
        "artifacts": {
            "musicxml": str(musicxml) if musicxml.exists() else None,
            "mscz": str(mscz) if mscz and mscz.exists() else None,
            "pdf": str(pdf_out) if pdf_written else None,
            "report": str(report) if report.exists() else None,
            **extra_artifacts,
        },
    }
    review_exit = None
    if getattr(args, "review", False):
        review_out = Path(args.review_outdir or (outdir / "review")).resolve()
        review_script = Path(__file__).resolve().with_name("review.py")
        review_cmd = [
            pipeline_python,
            str(review_script),
            str(pdf),
            "--pages",
            str(page_dir),
            "--skip-facts",
            "--outdir",
            str(review_out),
        ]
        if args.env:
            review_cmd.extend(["--env", str(args.env)])
        if musescore:
            review_cmd.extend(["--musescore", str(musescore)])
        if args.title:
            review_cmd.extend(["--title", str(args.title)])
        if args.subtitle:
            review_cmd.extend(["--subtitle", str(args.subtitle)])
        if args.composer:
            review_cmd.extend(["--composer", str(args.composer)])
        if args.arranger:
            review_cmd.extend(["--arranger", str(args.arranger)])
        if getattr(args, "divisions", None):
            review_cmd.extend(["--divisions", str(args.divisions)])
        if args.no_mscz:
            review_cmd.append("--no-mscz")
        if args.no_pdf:
            review_cmd.append("--no-pdf")
        if args.export_midi:
            review_cmd.append("--export-midi")
        if args.export_parts:
            review_cmd.append("--export-parts")
        if args.concert_score:
            review_cmd.append("--concert-score")
        review_exit, _ = _run(review_cmd, cwd=Path(__file__).resolve().parents[1], tolerate=True)
        manifest["review_outdir"] = str(review_out)
        manifest["review_exit"] = review_exit
        rep_json = review_out / "review-report.json"
        if rep_json.is_file():
            try:
                rev_rep = json.loads(rep_json.read_text(encoding="utf-8"))
                ver_cnt = len(rev_rep.get("verifier") or [])
                print("=== Delivery Summary ===")
                print(f"review_ready: {rev_rep.get('ready')} | verifiers: {ver_cnt} | out: {review_out}")
                for label, fname in (
                    ("score.mscz", "score.mscz"),
                    ("score.musicxml", "score.musicxml"),
                    ("score.pdf", "score.pdf"),
                    ("review-viewer.html", "review-viewer.html"),
                    ("review-sheets.pdf", "review-sheets.pdf"),
                    ("known-defects.md", "known-defects.md"),
                ):
                    fpath = review_out / fname
                    if fpath.exists():
                        print(f"  {label:20s}: {fpath}")
            except Exception:
                pass
    (outdir / "delivery.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"musicxml: {musicxml}")
    if mscz and mscz.exists():
        print(f"mscz:     {mscz}")
    if pdf_written:
        print(f"pdf:      {pdf_out}")
    print(f"report:   {report}")
    print(f"manifest: {outdir / 'delivery.json'}")
    return pipeline_exit or render_exit or review_exit or 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
