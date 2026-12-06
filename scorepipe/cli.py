"""Command line: run the pipeline on MusicXML or on a MuseScore .mscz."""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from . import __version__
from .cliargs import add_version_argument
from .console import harden_stdout
from .core.document import Document
from .core.invariants import ADVISORY_VERIFIERS, LENGTH_CODES, VERIFIERS, Violation
from .core.mscz import MsczArchive
from .core.mscx_invariants import MSCX_VERIFIERS
from .core.pass_base import Context, Phase
from .core.pipeline import RunReport, run_display, run_pipeline
from .core.registry import validate_all
from .corrections import apply_corrections, check_corrections_in_order, verify_corrections
from .facts import load_facts, validate_fact_targets, validate_facts
from .loader import (
    MergedPages,
    load_pages,
    load_part_map,
    merge_pages,
    merged_divisions,
    tuplet_grid_warnings,
)
from .mscz_export import export_and_display
from .notation_patches import (
    SUPPORTED_PATCH_OPS,
    apply_patches,
    describe_retracted_spans as _describe_retracted_spans,
    load_patches,
    validate_patches,
    verify_patches,
)
from .omr import run_omr
from .passes import DISPLAY_PASSES, INJECT_PASSES, NUMBER_OCTAVE_SHIFTS, STRUCTURAL_PASSES
from .producers import resolve as resolve_producer
from .review_excerpt import check_source_hashes, sha256_file

#: Patch ops written *after* the pipeline fixpoint: they add directions/notations the structural
#: passes must not rewrite.  ``tuplet`` (rewrites durations before the fixpoint) and ``clef`` (must
#: go through the redundant-clef pass) are applied separately, so both are excluded from the one
#: supported-op list rather than hand-copied here.
DIRECTION_PATCH_OPS = tuple(op for op in SUPPORTED_PATCH_OPS if op not in ("tuplet", "clef"))

#: How a wrong-shaped input file fails: XML that does not parse, and a ``.mscz`` that is not a zip.
UNREADABLE_ERRORS = (ElementTree.ParseError, zipfile.BadZipFile)


class UnreadableScore(Exception):
    """A CLI input that is not the XML/MuseScore file its suffix promised.

    Raised only at the CLI boundary: :meth:`Document.load`, :func:`load_pages` and
    :meth:`MsczArchive.open` keep raising the parser's own exception, because a library cannot
    know which path the caller cares about.
    """

    def __init__(self, path: Path, error: Exception) -> None:
        super().__init__(str(error))
        self.path = path
        self.reason = error


def _read_mscz(path: Path) -> MsczArchive:
    try:
        return MsczArchive.open(path)
    except UNREADABLE_ERRORS as error:
        raise UnreadableScore(path, error) from error


def _read_musicxml(path: Path) -> Document:
    try:
        return Document.load(path)
    except UNREADABLE_ERRORS as error:
        raise UnreadableScore(path, error) from error


def _read_pages(
    path: Path,
    minimum_divisions: int | None = None,
    *,
    page_part_map: dict[int, list[str]] | None = None,
    part_roster: list[str] | None = None,
) -> MergedPages:
    try:
        return load_pages(
            path,
            minimum_divisions=minimum_divisions,
            page_part_map=page_part_map,
            part_roster=part_roster,
        )
    except UNREADABLE_ERRORS as error:
        raise UnreadableScore(path, error) from error


def _source_hash_problems(payload: dict, source: Path, label: str) -> list[str]:
    """Check the source digest that this input shape can establish independently."""
    if source.is_dir():
        producer = payload.get("producer") if isinstance(payload.get("producer"), dict) else {}
        declared_xml = payload.get("musicxml_sha256") or producer.get("musicxml_sha256")
        if isinstance(declared_xml, str) and declared_xml.strip():
            print(
                f"warning: {label}: musicxml_sha256 cannot be independently verified "
                "for page-directory input; skipping that check"
            )
        return []
    if source.suffix.lower() == ".pdf":
        return check_source_hashes(payload, pdf_sha256=sha256_file(source))
    if source.suffix.lower() in (".musicxml", ".xml"):
        return check_source_hashes(payload, musicxml_sha256=sha256_file(source))
    return []


def _reject_mscz_incompatible_args(parser: argparse.ArgumentParser, args) -> None:
    """The .mscz branch only runs display passes; reject MusicXML/OMR-only options."""
    unsupported = (
        ("--facts", args.facts),
        ("--layout", args.layout),
        ("--patches", args.patches),
        ("--title", args.title),
        ("--composer", args.composer),
        ("--omr", args.omr),
        ("--omr-dir", args.omr_dir),
        ("--compare-golden", args.compare_golden),
        ("--truncate-overfull", args.truncate_overfull),
        ("--mscz-out", args.mscz_out),
        ("--musescore", args.musescore),
        ("--repair-measure-length", args.repair_measure_length),
        ("--pad-last-measure", args.pad_last_measure),
    )
    for option, value in unsupported:
        if value:
            parser.error(f"{option} is not supported for .mscz input")


def main(argv: list[str] | None = None) -> int:
    harden_stdout()
    try:
        return _run(argv)
    except UnreadableScore as error:
        # A truncated MusicXML or a .mscz that is not a zip is an operator mistake, not a crash:
        # one line on stderr and exit 1 instead of the parser's traceback.
        print(
            f"error: cannot read {error.path}: not a valid XML/MuseScore file ({error.reason})",
            file=sys.stderr,
        )
        return 1
    except ValueError as error:
        # A correction or fact that cannot be applied is an operator mistake, not a crash: one line
        # instead of a traceback.  These checks used to be ``assert``s, which ``python -O`` strips.
        print(f"error: {error}", file=sys.stderr)
        return 1


def _run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scorepipe")
    add_version_argument(parser)
    parser.add_argument("input", nargs="?", help="MusicXML file or MuseScore .mscz")
    parser.add_argument("-o", "--output", help="write the repaired score here")
    parser.add_argument("--facts", help="marks facts JSON produced by the text layer or the agent")
    parser.add_argument("--layout", help="JSON measure boxes for a PDF text-layer facts producer")
    parser.add_argument("--trace", action="store_true", help="print every pass that changed something")
    parser.add_argument("--report", help="write the run report (phases, trace, verifier, analysis) as JSON")
    parser.add_argument("--compare-golden", help="compare the written output with a golden MusicXML")
    parser.add_argument("--check", action="store_true", help="verify only: never write the score")
    parser.add_argument("--list-passes", action="store_true", help="print the registered passes and exit")
    parser.add_argument(
        "--omr",
        help="external OMR command with {pdf} and {outdir} placeholders; its page MusicXML is merged first",
    )
    parser.add_argument("--omr-dir", help="directory for the OMR page output (default: <pdf>_omr)")
    parser.add_argument("--mscz-out", help="also convert to .mscz and run the display phase")
    parser.add_argument(
        "--patches",
        help=(
            f"constrained notation patches JSON ({len(SUPPORTED_PATCH_OPS)} ops, "
            "see references/notation-patches.md)"
        ),
    )
    parser.add_argument("--musescore", help="MuseScore executable (default: MSCORE or common paths)")
    parser.add_argument("--title", help="title credit to inject (agent-recognised for scans)")
    parser.add_argument("--composer", help="composer credit to inject")
    parser.add_argument("--max-rounds", type=int, default=32)
    parser.add_argument(
        "--divisions",
        type=int,
        help=(
            "minimum <divisions> for the merged page grid; every duration is rescaled by the same "
            "factor, so nothing sounds differently. Raise it when a printed rhythm needs a "
            "resolution the pages were not written on (a quintuplet needs a multiple of 5, an "
            "11-tuplet a multiple of 11)"
        ),
    )
    parser.add_argument(
        "--part-map",
        help=(
            "explicit JSON mapping 1-based page numbers to global part IDs for multi-part scores "
            "that omit resting staves on later pages (default without it: every page must match page 1)"
        ),
    )
    parser.add_argument(
        "--repair-measure-length",
        action="store_true",
        help="allow one bounded structural outer round for new measure-length violations",
    )
    parser.add_argument(
        "--pad-last-measure",
        action="store_true",
        help="also pad a short final measure when all voices end early",
    )
    parser.add_argument(
        "--truncate-overfull",
        action="store_true",
        help="trim overfull voices for an editable .mscz; may delete/shorten notes and rests; requires --mscz-out",
    )
    args = parser.parse_args(argv)
    if args.max_rounds < 1:
        parser.error("--max-rounds must be at least 1")

    groups = {
        Phase.STRUCTURAL: STRUCTURAL_PASSES,
        Phase.INJECT: INJECT_PASSES,
        Phase.DISPLAY: DISPLAY_PASSES,
    }
    if args.list_passes:
        for phase, passes in groups.items():
            for one_pass in passes:
                owns = ",".join(one_pass.spec.owns) or "-"
                print(f"{phase.value:10s} {one_pass.spec.kind.value:10s} {one_pass.spec.name:32s} {owns}")
        return 0
    if not args.input:
        parser.error("input is required unless --list-passes is used")
    problems = validate_all(groups)
    if problems:
        for problem in problems:
            print(f"registry: {problem}")
        return 2

    path = Path(args.input)
    if path.suffix.lower() == ".mscz":
        _reject_mscz_incompatible_args(parser, args)
        return _run_mscz(_read_mscz(path), args)
    if args.truncate_overfull and (not args.mscz_out or args.check):
        parser.error("--truncate-overfull requires --mscz-out and cannot be used with --check")

    facts = {}
    accepted_corrections: list[dict] = []
    layout = None
    if args.layout:
        layout = json.loads(Path(args.layout).read_text(encoding="utf-8-sig"))
    if args.facts and Path(args.facts).suffix.lower() not in (".pdf", ".txt", ".tsv"):
        # JSON facts are loaded once: the producer and the provenance gate must see the same payload.
        facts_payload = load_facts(args.facts)
        hash_problems = _source_hash_problems(facts_payload, path, "facts")
        if hash_problems:
            for problem in hash_problems:
                print(f"facts: {problem}")
            return 1
        facts = {
            "marks": facts_payload.get("marks") or [],
            "meters": facts_payload.get("meters") or [],
            "credits": facts_payload.get("credits") or [],
            "parts": facts_payload.get("parts") or [],
        }
        accepted_corrections = [
            item
            for item in (facts_payload.get("corrections") or [])
            if item.get("status") == "accepted"
        ]
    else:
        producer = resolve_producer(args.facts, layout=layout)
        if producer is not None:
            if Path(args.facts).suffix.lower() == ".pdf" and layout is None:
                print("facts: PDF text layer has no --layout, so no marks will be produced")
            produced = producer.produce(path)
            facts = {"marks": produced.marks, "credits": produced.credits, "parts": produced.parts}
            accepted_corrections = [
                item for item in (produced.corrections or []) if item.get("status") == "accepted"
            ]
    credits = facts.setdefault("credits", [])
    if args.title:
        credits.append({"type": "title", "text": args.title})
    if args.composer:
        credits.append({"type": "composer", "text": args.composer})
    fact_problems = validate_facts(facts)
    for problem in fact_problems:
        print(f"facts: {problem}")
    if fact_problems:
        return 1

    patches_payload = load_patches(args.patches) if args.patches else None
    if patches_payload is not None:
        hash_problems = _source_hash_problems(patches_payload, path, "patches")
        if hash_problems:
            for problem in hash_problems:
                print(f"patches: {problem}")
            return 1

    part_roster, page_part_map = load_part_map(args.part_map) if args.part_map else (None, None)
    pages = None
    if args.omr:
        outdir = Path(args.omr_dir) if args.omr_dir else path.with_name(path.stem + "_omr")
        page_paths = run_omr(args.omr, path, outdir)
        merged = merge_pages(
            page_paths,
            minimum_divisions=args.divisions,
            page_part_map=page_part_map,
            part_roster=part_roster,
        )
        print(f"omr: {len(page_paths)} page files, measures per page {merged.measure_counts}")
        doc = merged.document
        pages = merged
    elif path.is_dir():
        merged = _read_pages(
            path,
            args.divisions,
            page_part_map=page_part_map,
            part_roster=part_roster,
        )
        print(f"pages: {len(merged.pages)} files, measures per page {merged.measure_counts}")
        if merged.omitted_parts:
            print(f"part-map: padded {len(merged.omitted_parts)} explicitly omitted page-part span(s)")
        doc = merged.document
        pages = merged
    else:
        doc = _read_musicxml(path)
    if isinstance(pages, MergedPages):
        # A grid too coarse for a printed tuplet merges without an error and shows up much later
        # as a structure violation, so it is reported here where --divisions can still fix it.
        for warning in tuplet_grid_warnings(
            pages.pages, merged_divisions(doc), pages.measure_counts
        ):
            print(f"warning: {warning}", file=sys.stderr)
    target_problems = validate_fact_targets(facts, doc)
    for problem in target_problems:
        print(f"facts: {problem}")
    if target_problems:
        return 1
    if accepted_corrections:
        correction_problems = check_corrections_in_order(accepted_corrections, doc)
        if correction_problems:
            for problem in correction_problems:
                print(f"corrections: {problem}")
            return 1
    tuplets_payload = None
    direction_payload = None
    clefs_payload = None
    if patches_payload is not None:
        problems = validate_patches(patches_payload, doc, require_acceptance=True)
        if problems:
            for problem in problems:
                print(f"patches: {problem}")
            return 1
        tuplets_payload = {
            "patches": [patch for patch in patches_payload.get("patches") or [] if patch.get("op") == "tuplet"]
        }
        direction_payload = {
            "patches": [
                patch
                for patch in patches_payload.get("patches") or []
                if patch.get("op") in DIRECTION_PATCH_OPS
            ]
        }
        clefs_payload = {
            "patches": [patch for patch in patches_payload.get("patches") or [] if patch.get("op") == "clef"]
        }
    if accepted_corrections:
        changed = apply_corrections(doc, accepted_corrections)
        print(f"corrections: {changed} note(s) updated")
    patch_trace: list[dict] = []
    if clefs_payload and clefs_payload["patches"]:
        # before the structural fixpoint: the placed clef must go through the redundant-clef pass
        changed = apply_patches(doc, clefs_payload, trace=patch_trace)
        print(f"patches: {changed} clef change(s)")
    if tuplets_payload and tuplets_payload["patches"]:
        changed = apply_patches(doc, tuplets_payload, trace=patch_trace)
        print(f"patches: {changed} tuplet change(s)")
    ctx = Context(
        facts=facts,
        pages=pages,
        options={
            "truncate_overfull": args.truncate_overfull,
            "pad_last_measure": args.pad_last_measure,
            "repairable": {"measure-length"} if args.repair_measure_length else set(),
        },
    )
    structural_passes = STRUCTURAL_PASSES
    report = run_pipeline(
        doc,
        ctx,
        structural=structural_passes,
        inject=INJECT_PASSES,
        verifiers=VERIFIERS,
        max_rounds=args.max_rounds,
    )
    if direction_payload and direction_payload["patches"]:
        changed = apply_patches(doc, direction_payload, trace=patch_trace)
        print(f"patches: {changed} direction change(s)")
        if changed:
            # Direction patches land after the structural fixpoint, so the octave-shift numbers
            # they picked (`max + 1`) never went through the recycling pass.  Run it once here:
            # MuseScore tracks the open spans in a fixed table of 16 and silently skips the pitch
            # fold for a number above it -- a score with a handful of brackets plus a few patches
            # can walk past that limit.  The pass is idempotent and writes nothing but `<number>`.
            renumbered = NUMBER_OCTAVE_SHIFTS.run(doc, ctx)
            if renumbered.changed:
                report.analysis.append(
                    {
                        "phase": "patches",
                        "pass": NUMBER_OCTAVE_SHIFTS.spec.name,
                        "notes": [
                            f"renumbered {renumbered.changed} octave-shift direction(s) after the "
                            "patches were applied"
                        ],
                    }
                )
            report.verifier = [
                violation for verifier in VERIFIERS for violation in verifier(doc, ctx)
            ]
    retracted = _describe_retracted_spans(patch_trace)
    if retracted:
        # Record every span removed or replaced so the delivery report identifies its anchors.
        report.analysis.append(
            {"phase": "patches", "pass": "notation_patches", "notes": retracted}
        )
    advisory_violations = [
        violation
        for verifier in ADVISORY_VERIFIERS
        for violation in verifier(doc, ctx)
    ]
    text_line_notes = [
        f"{violation.code} m{violation.measure}: {violation.detail}"
        for violation in advisory_violations
        if violation.code == "line-word-without-span"
    ]
    if text_line_notes:
        report.analysis.append({"phase": "advisories", "pass": "text-lines", "notes": text_line_notes})
    structural_notes = [
        f"{violation.code} m{violation.measure}: {violation.detail}"
        for violation in advisory_violations
        if violation.code != "line-word-without-span"
    ]
    if structural_notes:
        report.analysis.append(
            {"phase": "advisories", "pass": "structural-anomalies", "notes": structural_notes}
        )
    _print_report(report, args.trace)
    patch_failed = False
    if args.patches:
        patch_problems = verify_patches(doc, patches_payload)
        for problem in patch_problems:
            print(f"patches: {problem}")
        if patch_problems:
            patch_failed = True
            report.analysis.append(
                {"phase": "patches", "pass": "verify_patches", "notes": patch_problems}
            )
    if accepted_corrections:
        correction_problems = verify_corrections(doc, accepted_corrections)
        for problem in correction_problems:
            print(f"corrections: {problem}")
        if correction_problems:
            patch_failed = True
            report.analysis.append(
                {"phase": "corrections", "pass": "verify_corrections", "notes": correction_problems}
            )
    if not args.mscz_out or args.check:
        _write_report(report, args.report)
    if args.output and not args.check:
        doc.save(args.output)
    if args.compare_golden:
        if not args.output or args.check:
            print("compare: needs a written output (-o, without --check)")
        else:
            from .compare import compare

            result = compare(args.compare_golden, args.output)
            print(
                f"compare: {result['ratio'] * 100:.2f}% mismatch "
                f"(missing {result['missing']}, extra {result['extra']})"
            )
            print(f"compare: worst missing {result['missing_by_measure']}")
            print(f"compare: worst extra   {result['extra_by_measure']}")
    # The MusicXML findings of this run: for a forced-truncation run this list is the *source*
    # layer (the semantic master is never trimmed) and must be kept beside the delivered tree.
    source_verifier = report.verifier
    status = 0 if not source_verifier else 1
    if patch_failed:
        status = 1
    if args.mscz_out and not args.check:
        display_report = export_and_display(
            doc, args.mscz_out, ctx, args.musescore, work_musicxml=args.output
        )
        print(f"mscz: {args.mscz_out}")
        _print_report(display_report, args.trace)
        if args.truncate_overfull:
            # A forced run's report describes the delivered editable tree: ``verifier`` lists what
            # is still wrong *after* the mscx truncation, while the untruncated MusicXML's own
            # findings stay in ``source_verifier`` (dropping them would lose the real overfull
            # bar, which is exactly the operation the report must record honestly).
            report = RunReport(
                phases=report.phases + display_report.phases,
                trace=report.trace + display_report.trace,
                verifier=display_report.verifier,
                analysis=report.analysis + display_report.analysis,
            )
            _write_report(report, args.report, source_verifier=source_verifier)
            # Exit zero means "nothing left except the overfull-bar condition": the length
            # findings of the to-be-truncated source are why this copy exists, but any other
            # violation -- or a failed patch/correction verification -- keeps the run red.
            residual_codes = {
                violation.code
                for violation in (*source_verifier, *display_report.verifier)
            }
            non_length_codes = sorted(residual_codes - LENGTH_CODES)
            status = 1 if (patch_failed or non_length_codes) else 0
        else:
            report = RunReport(
                phases=report.phases + display_report.phases,
                trace=report.trace + display_report.trace,
                verifier=source_verifier + display_report.verifier,
                analysis=report.analysis + display_report.analysis,
            )
            _write_report(report, args.report)
            if display_report.verifier:
                status = 1
    if any(not phase.stable for phase in report.phases):
        status = 1
    return status


def _run_mscz(archive: MsczArchive, args) -> int:
    ctx = Context()
    report = run_display(archive.document, ctx, DISPLAY_PASSES, MSCX_VERIFIERS, args.max_rounds)
    _print_report(report, args.trace)
    _write_report(report, args.report)
    failed = bool(report.verifier) or any(not phase.stable for phase in report.phases)
    if args.check:
        return 1 if failed else 0
    if args.output:
        archive.save(args.output)
    else:
        print("mscz: pass -o to write the repaired container")
    return 1 if failed else 0


def _print_report(report: RunReport, trace: bool) -> None:
    if trace:
        for entry in report.trace:
            delta = ""
            if entry.deltas:
                delta = "  " + " ".join(
                    f"{tag}{value:+d}" for tag, value in sorted(entry.deltas.items())
                )
            print(f"{entry.phase:10s} r{entry.round} {entry.pass_name:32s} {entry.changed:3d}{delta}")
    for phase in report.phases:
        print(f"{phase.phase}: rounds={phase.rounds} changes={phase.changes} stable={phase.stable}")
    for entry in report.analysis:
        for note in entry.get("notes") or []:
            suffix = " (analysis mutated the score!)" if entry.get("mutated") else ""
            print(f"analysis: {entry['pass']}: {note}{suffix}")
    violations: list[Violation] = report.verifier or []
    if violations:
        print(f"verifier: {len(violations)} violation(s)")
        for violation in violations[:40]:
            print(f"  {violation.code} m{violation.measure}: {violation.detail}")
    else:
        print("verifier: clean")



def _write_report(
    report: RunReport,
    path: str | None,
    *,
    source_verifier: list[Violation] | None = None,
) -> None:
    """Write the run report; a forced run also records the untruncated source findings."""
    if not path:
        return
    payload = {
        "tool": "scorepipe",
        "tool_version": __version__,
        "phases": [
            {
                "phase": phase.phase,
                "rounds": phase.rounds,
                "changes": phase.changes,
                "stable": phase.stable,
            }
            for phase in report.phases
        ],
        "trace": [
            {
                "phase": entry.phase,
                "round": entry.round,
                "pass": entry.pass_name,
                "changed": entry.changed,
                "notes": entry.notes,
                **({"deltas": entry.deltas} if entry.deltas else {}),
                **({"counters": entry.counters} if entry.counters else {}),
            }
            for entry in report.trace
        ],
        "analysis": report.analysis,
        "verifier": [
            {"code": violation.code, "measure": violation.measure, "detail": violation.detail}
            for violation in report.verifier
        ],
    }
    if source_verifier is not None:
        payload["source_verifier"] = [
            {"code": violation.code, "measure": violation.measure, "detail": violation.detail}
            for violation in source_verifier
        ]
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
