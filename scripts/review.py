"""One review loop: page images -> agent facts/patches -> pipeline -> forced repair -> report.

This is the operator entry point for the delivery stage.  It deliberately stops when page coverage
is incomplete or when unresolved/corrections need a human decision; `--allow-unresolved` and
`--allow-corrections` are explicit overrides for an interim review.

The run order is mechanical baseline -> reviewed pipeline -> forced-truncation pipeline, and the
forced copy is what ships when it had to trim an overfull voice: the root `score.mscz`/`score.pdf`
become the truncated editable copy, `rendered/` is rasterised from it, and the untruncated reviewed
tree is kept in `semantic/`.  Root `score.musicxml` stays the untruncated semantic master.  The
measure-level proof sheets run last, on the delivered tree, and are also bound into
`review-sheets.pdf`.  When the reviewed run verifies clean there is no overfull voice to trim, so
the forced copy is recorded as `status: "not-needed"` and not built;
`--always-forced-truncation` restores the unconditional build.  `--dev` is the fast iteration
preset (see `_apply_presets`), and its report is labelled `preset: "dev"`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scorepipe.cliargs import add_version_argument  # noqa: E402
from scorepipe.console import harden_stdout, tee_stdout  # noqa: E402
from scorepipe.core.env import default_env_file as _default_env_file_for_root  # noqa: E402
from scorepipe.core.env import load_env as _load_config  # noqa: E402
from scorepipe.core.env import pick as _pick  # noqa: E402

harden_stdout()

from scorepipe.mscz_export import find_musescore  # noqa: E402
from scorepipe.review import (  # noqa: E402
    ReviewHooks,
    _confidence_map as _confidence_map,
    _pdf_pages as _pdf_pages,
    _render_pages as _render_pages,
    _run as _run,
    _timing as _timing,
    _timing_report as _timing_report,
    collect_accepted_verifiers,
    parse_accepted_unresolved_specs,
    run_review,
)


def _default_env_file() -> Path | None:
    """``env.local.json`` beside the caller, else beside the repository (``scorepipe.core.env``)."""
    return _default_env_file_for_root(ROOT)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the page-wise delivery review loop")
    add_version_argument(parser)
    parser.add_argument("pdf")
    parser.add_argument("--pages", required=True, help="OMR page directory")
    parser.add_argument("--facts-dir", help="directory containing agent-page*.json")
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--patches", help="notation patches JSON")
    parser.add_argument("--corrections", help="accepted corrections JSON or facts.json")
    parser.add_argument(
        "--env",
        help="env.local.json written by preflight.py (default: ./env.local.json or <repo>/env.local.json)",
    )
    parser.add_argument("--musescore", help="MuseScore executable")
    parser.add_argument("--python", help="interpreter for scorepipe")
    parser.add_argument("--title", help="title credit to inject into the reviewed score")
    parser.add_argument(
        "--subtitle", help="subtitle credit to inject into the reviewed score (printed under the title)"
    )
    parser.add_argument("--composer", help="composer credit to inject into the reviewed score")
    parser.add_argument("--arranger", help="arranger credit to inject into the reviewed score")
    parser.add_argument("--compare-golden", help="compare the reviewed MusicXML with a golden file")
    parser.add_argument("--allow-unresolved", action="store_true")
    parser.add_argument("--allow-corrections", action="store_true")
    parser.add_argument(
        "--accept-verifier",
        action="append",
        default=[],
        metavar="MEASURE:CODE[,...]",
        help=(
            "accept known human-verified verifier finding(s) (for example 130:measure-length); "
            "explicitly recorded in review-report.json accepted_findings"
        ),
    )
    parser.add_argument(
        "--accept-reason",
        help=(
            "human rationale recorded alongside --accept-verifier and --accept-unresolved "
            "entries"
        ),
    )
    parser.add_argument(
        "--accept-unresolved",
        action="append",
        default=[],
        metavar="MEASURE[:PAGE][,...]",
        help=(
            "accept a visually checked but truly unresolvable facts claim (for example 53 or "
            "53:2 for the claim on page 2).  The claim keeps its evidence and is recorded in "
            "accepted_unresolved; the delivery stays complete_with_issues instead of becoming "
            "interim for it"
        ),
    )
    parser.add_argument(
        "--accept-verifier-file",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "JSON or text file of explicit measure:code entries (with optional per-entry reasons); "
            "wildcards are rejected"
        ),
    )
    parser.add_argument(
        "--pad-last-measure",
        action="store_true",
        help="also pad a short final measure when all voices end early",
    )
    parser.add_argument(
        "--divisions",
        type=int,
        help=(
            "minimum <divisions> for the merged page grid; durations are rescaled by one factor, "
            "so nothing sounds differently. Raise it when a printed rhythm needs a resolution the "
            "pages were not written on (a quintuplet needs a multiple of 5, an 11-tuplet of 11)"
        ),
    )
    parser.add_argument(
        "--part-map",
        help="explicit JSON page-to-roster part map for multi-part scores with omitted resting staves",
    )
    parser.add_argument("--no-mscz", action="store_true")
    parser.add_argument("--no-pdf", action="store_true")
    parser.add_argument(
        "--fit-pages",
        action="store_true",
        help=(
            "with --page-breaks-from-scan (implied), shrink the page style when the scan's page "
            "lengths overflow the score, and record the staff size it settled on; the engraving "
            "gets denser than the print, which the report states. Same opt-in caveat as "
            "--page-breaks-from-scan: it only exists for a delivery the user asked to match the "
            "printed edition"
        ),
    )
    parser.add_argument(
        "--page-breaks-from-scan",
        action="store_true",
        help=(
            "write hard page breaks (LayoutBreak) into the delivered .mscz so score.pdf turns pages "
            "like the printed edition. OFF by default and normally NOT wanted: page-for-page "
            "agreement is a review-material concern, and review-sheets.pdf / review-viewer.html "
            "already paginate their own render copy, so the delivered .mscz/score.pdf are better "
            "left on MuseScore's pagination (easier to re-layout later, no break markers on the "
            "staves). Enable it only when the user explicitly asks for a delivered score that "
            "turns pages like the print"
        ),
    )
    parser.add_argument("--export-midi", action="store_true", help="also export score.mid from the delivered score")
    parser.add_argument("--export-parts", action="store_true", help="split delivered multi-part MusicXML into parts/")
    parser.add_argument("--concert-score", action="store_true", help="also export a concert-pitch C-score MusicXML copy")
    parser.add_argument("--no-mechanical", action="store_true", help="skip the no-agent-proposal baseline")
    parser.add_argument(
        "--no-confidence",
        action="store_true",
        help="skip the OMR confidence heat map (it is only an aid, never a delivery gate)",
    )
    parser.add_argument(
        "--no-sheets",
        action="store_true",
        help="skip the measure-level page proof sheets (review/sheets)",
    )
    parser.add_argument(
        "--no-triage",
        action="store_true",
        help="skip automatic flagged-measure triage packets (review/triage)",
    )
    parser.add_argument(
        "--triage-rescan",
        action="store_true",
        help="run 3-view OMR re-detection on auto-triaged flagged measures (requires OMR env)",
    )
    parser.add_argument("--omr-python", help="OMR Python interpreter path (for --triage-rescan)")
    parser.add_argument("--repo", help="upstream copisteria repository path (for --triage-rescan)")
    parser.add_argument(
        "--detector",
        default="28m",
        help="copisteria detector checkpoint (for --triage-rescan, default 28m)",
    )
    parser.add_argument("--device", help="OMR device (for --triage-rescan, e.g. cpu, cuda)")
    parser.add_argument(
        "--no-notehead-audit",
        action="store_true",
        help="skip the read-only printed-notehead count comparison (advisory; only applies to a "
        "vector PDF whose noteheads are music-font codepoints)",
    )
    parser.add_argument(
        "--no-key-audit",
        action="store_true",
        help="skip the read-only printed key-signature comparison (advisory; names bars where a "
        "chord's accidentals may have been read as a key signature)",
    )
    parser.add_argument("--mechanical-dir", help="baseline directory (default: <outdir>/mechanical)")
    parser.add_argument(
        "--reuse-mechanical",
        action="store_true",
        help="deprecated alias: reusing a matching baseline is the default now",
    )
    parser.add_argument(
        "--no-reuse-mechanical",
        action="store_true",
        help="rebuild the mechanical baseline even when baseline-stamp.json matches (diagnostic runs)",
    )
    parser.add_argument("--no-forced-truncation", action="store_true", help="skip the forced editable copy")
    parser.add_argument(
        "--always-forced-truncation",
        action="store_true",
        help="build the forced editable copy even when the reviewed run has no measure-length "
        "finding (the default records it as status=not-needed and keeps ready true)",
    )
    parser.add_argument("--forced-dir", help="forced editable directory (default: <outdir>/forced-truncation)")
    parser.add_argument(
        "--allow-combined-pages",
        action="store_true",
        help="allow one facts file to claim multiple pages instead of one file per page",
    )
    parser.add_argument(
        "--skip-facts",
        action="store_true",
        help="skip per-page agent facts and their coverage gate; explicit CLI credits are still "
        "injected, and existing agent-page JSON files are an error",
    )
    parser.add_argument(
        "--allow-incomplete-delivery",
        action="store_true",
        help="explicitly allow skipped mechanical/forced artifacts (still recorded as interim)",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="fast interim check: skip mechanical baseline, forced-truncation, confidence map, "
        "and proof sheets (implies --allow-incomplete-delivery; not a final delivery)",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="fast iteration: reuse the baseline, skip forced tree and proof sheets; never a final delivery",
    )
    parser.add_argument(
        "--log-file",
        help="also write everything this run prints to this UTF-8 file (the console may replace "
        "characters its code page cannot show)",
    )
    parser.add_argument(
        "--brief",
        action="store_true",
        help="print a compact status/delivery summary instead of verbose per-finding lines",
    )
    return parser


def _apply_presets(args) -> None:
    """Expand ``--dev`` / ``--fast`` into the per-stage flags they imply.

    A preset is never a final delivery, so the expanded flags stay on the namespace and the
    report records ``preset`` (``--dev`` is labelled in ``review-report.json``/``delivery.json``).
    ``--dev`` also skips the confidence heat map, the flagged-measure triage packets and the
    printed-notehead audit: painting or cropping every page is not cheap and none of them change
    during one patch/render iteration.
    """
    if args.dev:
        args.reuse_mechanical = True
        args.no_forced_truncation = True
        args.no_sheets = True
        args.no_confidence = True
        args.no_triage = True
        args.no_notehead_audit = True
        args.no_key_audit = True
        args.brief = True
        args.allow_incomplete_delivery = True
    if args.fast:
        args.no_mechanical = True
        args.no_forced_truncation = True
        args.no_confidence = True
        args.no_sheets = True
        args.no_triage = True
        args.no_notehead_audit = True
        args.no_key_audit = True
        args.allow_incomplete_delivery = True
    # ``--fast`` omits more than ``--dev``; if both are passed the stronger omission set labels
    # the run, so a report never claims the baseline was reused when it was skipped.
    args.preset = "dev" if args.dev and not args.fast else None


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.fit_pages:
        # Fitting the page style only has a target when the scan's page lengths are applied.
        args.page_breaks_from_scan = True
    _apply_presets(args)
    try:
        collect_accepted_verifiers(args.accept_verifier, args.accept_verifier_file)
        parse_accepted_unresolved_specs(args.accept_unresolved)
    except ValueError as exc:
        parser.error(str(exc))

    if args.env and not Path(args.env).is_file():
        parser.error(f"env file not found: {args.env}")
    env_path = Path(args.env) if args.env else _default_env_file()
    config = _load_config(env_path)
    python = _pick(args.python, "SCOREPIPE_PYTHON", config, "python") or sys.executable
    musescore = find_musescore(_pick(args.musescore, "MUSESCORE_EXE", config, "musescore"))
    args.omr_python = _pick(args.omr_python, "COPISTERIA_PYTHON", config, "omr_python") or python
    args.repo = _pick(args.repo, "COPISTERIA_REPO", config, "copisteria_repo")
    if args.triage_rescan and not args.no_triage and not args.fast and not args.repo:
        parser.error(
            "--triage-rescan requires --repo, COPISTERIA_REPO, or copisteria_repo in env.local.json"
        )
    hooks = ReviewHooks(
        run=_run,
        pdf_pages=_pdf_pages,
        render_pages=_render_pages,
        find_musescore=find_musescore,
        confidence_map=_confidence_map,
    )
    log_path = getattr(args, "log_file", None)

    def run() -> int:
        return run_review(
            args,
            python=python,
            musescore=musescore,
            root=ROOT,
            scripts_dir=SCRIPTS,
            hooks=hooks,
        )

    if not log_path:
        return run()
    with tee_stdout(log_path):
        return run()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
