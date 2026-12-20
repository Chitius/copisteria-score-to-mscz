"""Individual stages of the delivery review loop."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path

from ..agent_facts import (
    load_agent_facts,
    merge_agent_facts,
    normalize_agent_facts,
    validate_agent_facts,
    validate_agent_facts_bboxes,
)
from ..bbox_probe import discover_detection_image_sizes, discover_detections, discover_page_images
from ..core.invariants import LENGTH_CODES
from ..corrections import check_corrections_in_order, load_corrections
from ..facts import validate_fact_targets
from ..notation_patches import load_patches, validate_patch_bboxes, validate_patches
from ..review_excerpt import check_source_hashes, sha256_file
from ..loader import page_coverage_errors
from .helpers import (
    ReviewHooks,
    _codes_trimming_cannot_fix,
    _format_accepted_finding,
    _inferred_tie_summary,
    _parts,
    _partition_violations,
    _pipeline_verification_failures,
    _report_violations,
    _source_verifier,
    _timing,
    _timing_report,
    _truncation_trace,
    _truncation_performed,
    _unstable_phases,
    _verifier_codes,
    _verifier_count,
    _write,
    pages_fingerprint,
    parse_accepted_unresolved_specs,
    resolve_accepted_unresolved,
)


def prepare_facts_and_gates(
    args,
    *,
    outdir: Path,
    facts_dir: Path,
    page_count: int,
    image_count: int,
    pdf_sha256: str,
    merged,
) -> dict | None:
    """Validate/merge agent facts, check coverage & patch gates, and write ``facts.json``."""
    parts = _parts(facts_dir)
    if args.skip_facts and parts:
        problems = [
            f"--skip-facts conflicts with {len(parts)} agent-page JSON file(s) in the facts "
            "directory; omit --skip-facts or use an empty facts directory"
        ]
        _write(
            outdir / "review-report.json",
            {"ready": False, "blockers": problems, "errors": problems},
        )
        print(problems[0])
        return None
    facts = {
        "credits": [],
        "marks": [],
        "parts": [],
        "corrections": [],
        "unresolved": [],
        "producer": {"pages": []},
    }
    if parts:
        normalized = [normalize_agent_facts(load_agent_facts(path)) for path in parts]
        problems = []
        for path, payload in zip(parts, normalized):
            problems.extend(
                f"{path.name}: {problem}"
                for problem in validate_agent_facts(payload, page_count=page_count)
            )
        if problems:
            _write(
                outdir / "review-report.json",
                {"ready": False, "blockers": problems, "errors": problems},
            )
            for problem in problems:
                print(problem)
            return None
        try:
            facts = merge_agent_facts(normalized)
        except ValueError as exc:
            # Pages that disagree about which source PDF/MusicXML they read are not mergeable:
            # keeping one page's hash silently would disable the stale-facts gate.
            problems = [str(exc)]
            _write(
                outdir / "review-report.json",
                {"ready": False, "blockers": problems, "errors": problems},
            )
            for problem in problems:
                print(problem)
            return None

    if args.title:
        facts.setdefault("credits", []).append({"type": "title", "text": args.title})
    if getattr(args, "subtitle", None):
        facts.setdefault("credits", []).append({"type": "subtitle", "text": args.subtitle})
    if args.composer:
        facts.setdefault("credits", []).append({"type": "composer", "text": args.composer})
    # Same channel as convert.py --arranger: one facts payload, so the title frame reads in
    # printed order (title, composer, arranger) instead of being interleaved by a second file.
    if getattr(args, "arranger", None):
        facts.setdefault("credits", []).append({"type": "arranger", "text": args.arranger})
    declared_pdf_hash = (facts.get("producer") or {}).get("pdf_sha256")
    if declared_pdf_hash and declared_pdf_hash != pdf_sha256:
        facts.setdefault("producer", {})["pdf_sha256_mismatch"] = True
    else:
        facts.setdefault("producer", {})["pdf_sha256"] = pdf_sha256

    corrections_file = getattr(args, "corrections", None)
    corrections_envelope = None
    if corrections_file:
        loaded_corrections, corrections_envelope = load_corrections(corrections_file)
        facts["corrections"] = loaded_corrections

    facts_path = outdir / "facts.json"
    _write(facts_path, facts)
    _write(outdir / "facts-corrections.json", facts.get("corrections") or [])

    covered = sorted(facts.get("producer", {}).get("pages") or [])
    missing_pages = [page for page in range(1, page_count + 1) if page not in covered] if page_count else []
    unresolved = facts.get("unresolved") or []
    corrections = facts.get("corrections") or []
    blockers = []
    overrides = []
    findings = []
    artifacts_missing = []

    if (facts.get("producer") or {}).get("pdf_sha256_mismatch"):
        blockers.append("facts were produced for a different source PDF (sha256 mismatch)")
    blockers.extend(page_coverage_errors(merged.pages, page_count))
    blockers.extend(
        f"fact target: {problem}" for problem in validate_fact_targets(facts, merged.document)
    )
    if args.skip_facts:
        findings.append(
            "per-page agent facts were skipped (--skip-facts); "
            "only explicit CLI credits are injected"
        )
    else:
        if page_count and len(parts) < page_count and not args.allow_combined_pages:
            blockers.append(
                f"facts coverage uses {len(parts)} file(s) for {page_count} pages; "
                "use one agent-page file per page or pass --allow-combined-pages"
            )
        if missing_pages:
            blockers.append(f"missing pages: {missing_pages}")
    if unresolved:
        accepted_unresolved, remaining_unresolved, unmatched_unresolved = resolve_accepted_unresolved(
            parse_accepted_unresolved_specs(getattr(args, "accept_unresolved", None)),
            unresolved,
            reason=getattr(args, "accept_reason", None),
        )
        if unmatched_unresolved:
            blockers.append(
                "--accept-unresolved matched no open claim: " + ", ".join(unmatched_unresolved)
            )
        if accepted_unresolved:
            findings.append(
                f"{len(accepted_unresolved)} unresolved claim(s) accepted by a reviewer "
                "(still listed in known-defects.md)"
            )
        if remaining_unresolved:
            if args.allow_unresolved:
                overrides.append(f"{len(remaining_unresolved)} unresolved claim(s)")
            else:
                blockers.append(f"{len(remaining_unresolved)} unresolved claim(s)")
    else:
        accepted_unresolved, remaining_unresolved = [], []
    proposed_corrections = [
        item for item in corrections if item.get("status") in (None, "proposed")
    ]
    accepted_corrections = [item for item in corrections if item.get("status") == "accepted"]
    rejected_corrections = [item for item in corrections if item.get("status") == "rejected"]
    if proposed_corrections:
        if args.allow_corrections:
            overrides.append(f"{len(proposed_corrections)} proposed correction(s)")
        else:
            blockers.append(f"{len(proposed_corrections)} proposed correction(s)")
    if accepted_corrections:
        correction_problems = check_corrections_in_order(accepted_corrections, merged.document)
        if correction_problems:
            blockers.extend(f"correction: {problem}" for problem in correction_problems)
        else:
            findings.append(
                f"{len(accepted_corrections)} accepted correction(s) validated for controlled apply"
            )
    if rejected_corrections:
        findings.append(f"{len(rejected_corrections)} rejected correction(s) skipped")
    if corrections_file:
        # The same gate ``--patches`` gets: a corrections file carries the source PDF hash it was
        # produced against (``facts.json``/``preflight.py`` write ``producer.pdf_sha256``), and
        # applying it to a different PDF would move notes on paper that never changed.
        for hash_err in check_source_hashes(corrections_envelope or {}, pdf_sha256=pdf_sha256):
            blockers.append(f"correction: {hash_err}")
    if args.no_mechanical:
        artifacts_missing.append("mechanical baseline")
        if not args.allow_incomplete_delivery:
            blockers.append("mechanical baseline skipped by --no-mechanical")
    if args.no_forced_truncation:
        artifacts_missing.append("forced-truncation tree")
        if not args.allow_incomplete_delivery:
            blockers.append("forced-truncation tree skipped by --no-forced-truncation")
    if args.no_mscz:
        artifacts_missing.append("mscz/forced-truncation")
    if args.no_pdf:
        artifacts_missing.append("pdf")
    if artifacts_missing and not args.allow_incomplete_delivery:
        blockers.append("required artifacts missing: " + ", ".join(artifacts_missing))
    if image_count != page_count:
        blockers.append(f"rendered {image_count} images for {page_count} pages")

    patch_payload = None
    if args.patches:
        patch_payload = load_patches(args.patches)
        patch_problems = validate_patches(patch_payload, merged.document, require_acceptance=True)
        if patch_problems:
            blockers.extend(f"patch: {problem}" for problem in patch_problems)
        for hash_err in check_source_hashes(patch_payload, pdf_sha256=pdf_sha256):
            blockers.append(f"patch: {hash_err}")

    page_images = discover_page_images(outdir / "pages")
    if page_images:
        dets_dir = getattr(merged, "pages", None)
        det_candidates: list[Path] = []
        if dets_dir:
            first_parent = Path(dets_dir[0]).parent
            det_candidates.append(first_parent)
            det_candidates.append(first_parent.parent / "pages")
        detections: dict[int, list[dict]] = {}
        det_sizes: dict[int, tuple[int, int]] = {}
        for cand in det_candidates:
            if not cand.is_dir():
                continue
            for pg, items in discover_detections(cand).items():
                detections.setdefault(pg, items)
            for pg, sz in discover_detection_image_sizes(cand).items():
                det_sizes.setdefault(pg, sz)
        for warning in validate_agent_facts_bboxes(
            facts,
            page_images=page_images,
            detections=detections or None,
            detection_image_sizes=det_sizes or None,
        ):
            findings.append(f"bbox warning (facts): {warning}")
        if patch_payload is not None:
            for warning in validate_patch_bboxes(
                patch_payload,
                page_images=page_images,
                detections=detections or None,
                detection_image_sizes=det_sizes or None,
            ):
                findings.append(f"bbox warning (patches): {warning}")

    return {
        "facts": facts,
        "facts_path": facts_path,
        "numbering": facts.get("numbering") if isinstance(facts.get("numbering"), dict) else {},
        "covered": covered,
        "missing_pages": missing_pages,
        "unresolved": unresolved,
        "accepted_unresolved": accepted_unresolved,
        "unresolved_remaining": remaining_unresolved,
        "corrections": corrections,
        "corrections_summary": {
            "proposed": len(proposed_corrections),
            "accepted": len(accepted_corrections),
            "rejected": len(rejected_corrections),
        },
        "blockers": blockers,
        "overrides": overrides,
        "findings": findings,
        "artifacts_missing": artifacts_missing,
        "patch_payload": patch_payload,
    }


def _divisions_args(args) -> list[str]:
    """Pass merged-grid overrides (``--divisions`` / ``--part-map``) to every pipeline run."""
    flags: list[str] = []
    value = getattr(args, "divisions", None)
    if value:
        flags.extend(["--divisions", str(value)])
    part_map = getattr(args, "part_map", None)
    if part_map:
        flags.extend(["--part-map", str(part_map)])
    return flags


def _try_reuse_mechanical(
    mechanical_dir: Path,
    stamp_path: Path,
    fingerprint: list[dict[str, str]],
    args,
    musescore: str | None,
) -> tuple[dict | None, str]:
    """Validate cached mechanical baseline against page hashes and CLI flags."""
    if not stamp_path.is_file():
        return None, "no baseline-stamp.json"
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "unreadable baseline-stamp.json"
    if not isinstance(stamp, dict):
        return None, "invalid baseline-stamp.json"
    if stamp.get("pages") != fingerprint:
        return None, "input pages changed"
    if bool(stamp.get("no_mscz")) != bool(args.no_mscz):
        return None, "--no-mscz flag changed"
    if bool(stamp.get("no_pdf")) != bool(args.no_pdf):
        return None, "--no-pdf flag changed"
    if (stamp.get("divisions") or None) != (getattr(args, "divisions", None) or None):
        return None, "--divisions flag changed"

    mech_musicxml = mechanical_dir / "score.musicxml"
    mech_report = mechanical_dir / "report.json"
    mech_mscz = None if args.no_mscz else mechanical_dir / "score.mscz"
    if not mech_musicxml.is_file() or not mech_report.is_file():
        return None, "missing score.musicxml or report.json"
    if mech_mscz is not None and not mech_mscz.is_file():
        return None, "missing score.mscz"

    mech_pdf = mechanical_dir / "score.pdf"
    need_pdf = (
        mech_mscz is not None
        and not args.no_pdf
        and musescore is not None
        and stamp.get("render_exit") == 0
    )
    if need_pdf and not mech_pdf.is_file():
        return None, "missing score.pdf"

    mechanical = {
        "dir": str(mechanical_dir),
        "musicxml": str(mech_musicxml),
        "report": str(mech_report),
        "pipeline_exit": stamp.get("pipeline_exit"),
        "timing": _timing(mech_report),
        "mscz": str(mech_mscz) if mech_mscz and mech_mscz.is_file() else None,
        "pdf": str(mech_pdf) if mech_pdf.is_file() else None,
        "render_exit": stamp.get("render_exit"),
        "ready": bool(stamp.get("ready")),
        "reused": True,
    }
    if stamp.get("rendered_pages") is not None:
        mechanical["rendered_pages"] = stamp.get("rendered_pages")
    return mechanical, ""


def run_mechanical_baseline(
    args,
    *,
    outdir: Path,
    page_dir: Path,
    python: str,
    musescore: str | None,
    root: Path,
    hooks: ReviewHooks,
    findings: list[str],
) -> dict | None:
    """Build the no-facts/no-patches baseline tree for comparison."""
    if args.no_mechanical:
        return None
    mechanical_dir = Path(args.mechanical_dir).resolve() if args.mechanical_dir else outdir / "mechanical"
    mech_musicxml = mechanical_dir / "score.musicxml"
    mech_report = mechanical_dir / "report.json"
    mech_mscz = None if args.no_mscz else mechanical_dir / "score.mscz"
    stamp_path = mechanical_dir / "baseline-stamp.json"
    fingerprint = pages_fingerprint(page_dir)

    # Reuse is the default: a baseline with a matching stamp is the same tree this run would
    # rebuild, and rebuilding it costs a full pipeline run (45 s on a 388-measure score) for a
    # directory whose whole job is comparison.  The stamp pins the input page hashes and the flags
    # that change the output, so a stale tree is never reused silently -- it is rebuilt with the
    # reason printed.  ``--no-reuse-mechanical`` forces a rebuild for a diagnostic run.
    if not getattr(args, "no_reuse_mechanical", False):
        reused, miss_reason = _try_reuse_mechanical(
            mechanical_dir, stamp_path, fingerprint, args, musescore
        )
        if reused is not None:
            print(f"+ mechanical baseline (reused from {mechanical_dir})")
            findings.append("mechanical baseline reused (input pages hash matched)")
            if not reused.get("ready"):
                findings.append(
                    "mechanical baseline (no facts/patches) is not verifier-clean "
                    f"(pipeline exit {reused.get('pipeline_exit')}, "
                    f"{len((reused.get('timing') or {}).get('violations') or [])} measure-length finding(s)); "
                    "expected for the comparison tree -- the reviewed run's verifier is the acceptance gate"
                )
            return reused
        print(f"+ mechanical baseline (cache miss: {miss_reason}; rebuilding)")

    mechanical_command = [
        python,
        "-m",
        "scorepipe.cli",
        str(page_dir),
        "-o",
        str(mech_musicxml),
        "--report",
        str(mech_report),
    ]
    mechanical_command.extend(_divisions_args(args))
    if mech_mscz:
        mechanical_command.extend(["--mscz-out", str(mech_mscz)])
        if musescore:
            mechanical_command.extend(["--musescore", str(musescore)])
    for stale in (mech_musicxml, mech_report, mech_mscz, mechanical_dir / "score.pdf", stamp_path):
        if stale:
            stale.unlink(missing_ok=True)
    print("+ mechanical baseline (no agent facts or patches)")
    mech_exit = hooks.run(mechanical_command, root)
    mechanical = {
        "dir": str(mechanical_dir),
        "musicxml": str(mech_musicxml),
        "report": str(mech_report),
        "pipeline_exit": mech_exit,
        "timing": _timing(mech_report),
        "mscz": str(mech_mscz) if mech_mscz and mech_mscz.is_file() else None,
        "pdf": None,
        "render_exit": None,
        "ready": mech_exit == 0,
    }
    if mech_mscz and mech_mscz.is_file() and not args.no_pdf and musescore:
        mech_pdf = mechanical_dir / "score.pdf"
        render_exit = hooks.run([musescore, "-f", "-o", str(mech_pdf), str(mech_mscz)], root)
        mechanical["pdf"] = str(mech_pdf) if mech_pdf.is_file() else None
        mechanical["render_exit"] = render_exit
        if render_exit == 0 and mech_pdf.is_file():
            try:
                mechanical["rendered_pages"] = hooks.render_pages(mech_pdf, mechanical_dir / "rendered")
            except RuntimeError as exc:
                mechanical["render_error"] = str(exc)

    _write(
        stamp_path,
        {
            "pages": fingerprint,
            "no_mscz": bool(args.no_mscz),
            "no_pdf": bool(args.no_pdf),
            "divisions": getattr(args, "divisions", None),
            "pipeline_exit": mechanical["pipeline_exit"],
            "render_exit": mechanical["render_exit"],
            "rendered_pages": mechanical.get("rendered_pages"),
            "ready": mechanical["ready"],
        },
    )

    if not mechanical.get("ready"):
        # The baseline is the *comparison* tree, not a delivery candidate.  A display defect in
        # it (typically an overfull voice the forced copy exists to repair) must not stop the
        # reviewed run: the reviewed verifier below is the real acceptance gate.
        findings.append(
            "mechanical baseline (no facts/patches) is not verifier-clean "
            f"(pipeline exit {mechanical.get('pipeline_exit')}, "
            f"{len((mechanical.get('timing') or {}).get('violations') or [])} measure-length finding(s)); "
            "expected for the comparison tree -- the reviewed run's verifier is the acceptance gate"
        )
    return mechanical


def run_reviewed_pipeline(
    args,
    *,
    outdir: Path,
    page_dir: Path,
    facts_path: Path,
    python: str,
    musescore: str | None,
    mechanical: dict | None,
    report: dict,
    root: Path,
    hooks: ReviewHooks,
    accepted_specs: set[tuple[int, str]] | None = None,
    accept_reason: str | None = None,
    accepted_reasons: dict[tuple[int, str], str] | None = None,
) -> tuple[int, bool, bool]:
    """Run the reviewed scorepipe pipeline and render the reviewed score to PDF/PNG."""
    musicxml = outdir / "score.musicxml"
    report_json = outdir / "report.json"
    for stale in (musicxml, report_json, outdir / "score.mscz", outdir / "score.pdf"):
        stale.unlink(missing_ok=True)
    command = [
        python,
        "-m",
        "scorepipe.cli",
        str(page_dir),
        "-o",
        str(musicxml),
        "--report",
        str(report_json),
        "--facts",
        str(facts_path),
    ]
    command.extend(_divisions_args(args))
    if getattr(args, "pad_last_measure", False):
        command.append("--pad-last-measure")
    if args.patches:
        command.extend(["--patches", str(Path(args.patches).resolve())])
    if args.compare_golden:
        command.extend(["--compare-golden", str(Path(args.compare_golden).resolve())])
    mscz = None if args.no_mscz else outdir / "score.mscz"
    if mscz:
        command.extend(["--mscz-out", str(mscz)])
        if musescore:
            command.extend(["--musescore", str(musescore)])
    reviewed_exit = hooks.run(command, root)
    reviewed_violations = _report_violations(report_json)
    reviewed_accepted, reviewed_remaining = _partition_violations(
        reviewed_violations, accepted_specs or set()
    )
    # A failed patch/correction verification also exits 1 but writes only to ``analysis``; it is
    # not a finding the human can accept away, so it must never count as "all accepted".
    reviewed_failures = _pipeline_verification_failures(report_json)
    reviewed_all_accepted = (
        reviewed_exit == 1
        and bool(reviewed_violations)
        and not reviewed_remaining
        and not reviewed_failures
    )
    if reviewed_failures:
        report["reviewed_pipeline_failures"] = reviewed_failures
        report["blockers"].append(
            "reviewed pipeline failed patch/correction verification: "
            + "; ".join(reviewed_failures)
        )
    reviewed_unstable = _unstable_phases(report_json)
    if reviewed_unstable:
        report["reviewed_unstable_phases"] = reviewed_unstable
        report["blockers"].append(
            "reviewed pipeline did not reach a fixed point: " + ", ".join(reviewed_unstable)
        )
    reviewed_only_overfull = bool(reviewed_remaining) and all(
        violation.get("code") in LENGTH_CODES for violation in reviewed_remaining
    )
    if reviewed_accepted:
        reasons_map = accepted_reasons or {}
        report["reviewed_accepted_findings"] = [
            _format_accepted_finding(
                violation,
                stage="reviewed",
                reason=reasons_map.get((violation.get("measure"), violation.get("code")))
                or accept_reason,
            )
            for violation in reviewed_accepted
        ]
    # ``pipeline_exit`` describes the run that produced the root artifacts.  When the editable
    # copy ships, promote_forced_truncation overwrites it with the forced exit, so the reviewed
    # (semantic) exit is kept separately instead of being lost.
    report["pipeline_exit"] = reviewed_exit
    report["reviewed_pipeline_exit"] = reviewed_exit
    report["reviewed_verifier_codes"] = _verifier_codes(report_json)
    inferred_ties = _inferred_tie_summary(report_json)
    report["inferred_ties"] = inferred_ties
    if inferred_ties["count"]:
        report["findings"].append(
            f"{inferred_ties['count']} chord-member tie(s) were inferred from another pitched tie; "
            "check the source and any accepted retractions: "
            + ", ".join(f"m{measure}" for measure in inferred_ties["measures"])
        )
    report["artifacts"].update({"musicxml": str(musicxml), "report": str(report_json)})
    if mscz:
        report["artifacts"]["mscz"] = str(mscz)
    timing = _timing_report((mechanical or {}).get("timing"), _timing(report_json))
    report["timing"] = timing
    _write(outdir / "timing-report.json", timing)
    # A reviewed failure is decided after the forced copy: an overfull voice that the editable
    # copy trims is exactly why that copy exists, but any other violation still blocks.
    if reviewed_exit != 0:
        report["ready"] = False

    if mscz and mscz.is_file() and not args.no_pdf and musescore:
        pdf_out = outdir / "score.pdf"
        render_exit = hooks.run([musescore, "-f", "-o", str(pdf_out), str(mscz)], root)
        render_valid = pdf_out.is_file() and pdf_out.stat().st_size > 0
        if render_exit == 0 and not render_valid:
            render_exit = 1
            report["render_error"] = "renderer exited 0 without a non-empty score.pdf"
        report["render_exit"] = render_exit
        if render_valid:
            report["artifacts"]["pdf"] = str(pdf_out)
        if render_exit != 0:
            report["ready"] = False
            report["blockers"].append(
                report.get("render_error") or f"renderer exited {render_exit}"
            )
        if render_exit == 0 and not args.no_pdf:
            out_pages = outdir / "rendered"
            try:
                count = hooks.render_pages(pdf_out, out_pages)
                report["rendered_after"] = count
                report["artifacts"]["rendered"] = str(out_pages)
            except RuntimeError as exc:
                report["render_error"] = str(exc)
                report["ready"] = False
                # ``ready`` is recomputed from ``blockers`` after the forced copy; a raster
                # failure must be a blocker or it would be overwritten back to True.
                report["blockers"].append(f"rendered pages failed: {exc}")
    return reviewed_exit, reviewed_only_overfull, reviewed_all_accepted


def _reusable_render(
    forced_dir: Path, forced_pdf: Path | None, forced_render_exit: int | None, delivered_pdf: Path
) -> Path | None:
    """The forced copy's already-rasterised pages, or ``None`` when they must be redrawn.

    Reuse is only sound while the two PDFs are the *same bytes*: the promoted ``score.pdf`` is
    copied from ``forced_dir``, so the files are compared with a digest (a cheap 1-2 MB read)
    instead of trusting the copy.  Any doubt -- a failed forced render, a missing page, a
    different PDF -- falls back to a real rasterisation.
    """
    rendered = forced_dir / "rendered"
    if forced_render_exit != 0 or forced_pdf is None:
        return None
    if not rendered.is_dir() or next(rendered.glob("source-*.png"), None) is None:
        return None
    if not forced_pdf.is_file() or not delivered_pdf.is_file():
        return None
    if sha256_file(forced_pdf) != sha256_file(delivered_pdf):
        return None
    return rendered


def _copy_rendered_pages(source: Path, target: Path) -> int:
    """Copy a rendered page directory; return how many page images it holds."""
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    return len(list(target.glob("source-*.png")))


def _file_hash(path: Path) -> str | None:
    """``sha256`` of a file, or ``None`` when it is absent (a hash is evidence, never a guess)."""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _set_aside_stale_tree(directory: Path) -> Path:
    """Rename an earlier run's ``forced-truncation/`` tree out of the delivery path.

    It is evidence of a different run, so it is never deleted -- but leaving it under the delivery
    name is worse than moving it: ``review-report.json`` then lists a tree that is not this run's
    snapshot, and the next reader has to work out which files belong to which attempt.  A finding
    that only asks the operator to delete it leaves that ambiguity in place until someone acts.
    Suffixed siblings accumulate instead of overwriting, so no attempt is lost.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = directory.with_name(f"{directory.name}.stale-{stamp}")
    suffix = 1
    while target.exists():
        suffix += 1
        target = directory.with_name(f"{directory.name}.stale-{stamp}-{suffix}")
    directory.rename(target)
    return target


def run_forced_truncation(
    args,
    *,
    outdir: Path,
    page_dir: Path,
    facts_path: Path,
    python: str,
    musescore: str | None,
    mechanical: dict | None,
    report: dict,
    root: Path,
    hooks: ReviewHooks,
    accepted_specs: set[tuple[int, str]] | None = None,
    accept_reason: str | None = None,
    accepted_reasons: dict[tuple[int, str], str] | None = None,
) -> dict | None:
    """Build the forced-truncation editable tree and promote it to root when it trims notes."""
    if args.no_forced_truncation:
        return None
    forced_dir = Path(args.forced_dir).resolve() if args.forced_dir else outdir / "forced-truncation"

    # The forced copy exists for exactly one job: trimming an overfull voice so the measure can be
    # edited.  When the reviewed run verifies clean there is nothing to trim, and running the whole
    # pipeline (plus a MuseScore render) again only normalises explicit durations and compacts
    # padding rests -- work that changes neither the delivered music nor the root artifacts.  Say so
    # instead of pretending a second tree was necessary; ``--always-forced-truncation`` restores the
    # unconditional build for a diagnostic run.
    reviewed_codes = report.get("reviewed_verifier_codes")
    # ``reviewed_pipeline_exit`` is the run that produced the reviewed tree; ``pipeline_exit`` is
    # the same value here (the forced copy has not shipped yet) and a caller that only records the
    # latter still means "the reviewed run exited 0".
    reviewed_exit = report.get("reviewed_pipeline_exit", report.get("pipeline_exit"))
    reviewed_clean = (
        not getattr(args, "always_forced_truncation", False)
        and reviewed_exit == 0
        and isinstance(reviewed_codes, list)
        and not any(code in LENGTH_CODES for code in reviewed_codes)
    )
    if reviewed_clean:
        forced = {
            "semantic_authority": False,
            "status": "not-needed",
            "reason": (
                "the reviewed run has no measure-length finding; "
                "there is no overfull voice to trim"
            ),
            "dir": str(forced_dir),
            "operations": [],
            "unresolved": [],
            "irregular_durations": [],
            "spanner_risks": [],
            "verifier_count": 0,
            "source_verifier_count": 0,
            "ready": True,
        }
        report["forced_truncation"] = forced
        if forced_dir.exists():
            # An earlier run may have left a tree here; it was built from another (or the same)
            # reviewed tree and is not part of *this* delivery.  Deleting reviewer evidence is not
            # this stage's job, but leaving it under the delivery name is worse: the report then
            # names a snapshot that is not this run's.  Rename it aside once, and say where it went.
            stale = _set_aside_stale_tree(forced_dir)
            forced["stale_dir"] = str(stale)
            report["findings"].append(
                "a forced-truncation/ tree from an earlier run was moved to "
                f"{stale}; it is not part of this delivery (re-run with "
                "--always-forced-truncation to rebuild it here)"
            )
        print("forced truncation: not needed (the reviewed run has no measure-length finding)")
        return forced

    # A forced copy can only trim and shorten durations.  It cannot repair the other verifier
    # codes -- a broken tuplet bracket, overlapping pedals, a chord whose members disagree about
    # their written type -- so when the reviewed run already carries one of those, the second
    # pipeline run and its render are spent to fail the same checks.  Worse, its failure blocks a
    # delivery whose root artifacts are the *untruncated* reviewed tree anyway, and it reports a
    # "content loss" that never shipped (measured on a 20-page scan: 80 s, 170 trims, then exactly
    # that misleading line).  Say why the tree was not built instead.
    unfixable = _codes_trimming_cannot_fix(report)
    if unfixable and not getattr(args, "always_forced_truncation", False):
        forced = {
            "semantic_authority": False,
            "status": "not-needed",
            "reason": (
                "the reviewed run has findings a trim cannot repair ("
                + ", ".join(unfixable)
                + "); no forced copy was built, so the delivery stays the untruncated reviewed tree"
            ),
            "dir": str(forced_dir),
            "operations": [],
            "unresolved": [],
            "irregular_durations": [],
            "spanner_risks": [],
            "verifier_count": 0,
            "source_verifier_count": 0,
            "ready": True,
        }
        report["forced_truncation"] = forced
        if forced_dir.exists():
            stale = _set_aside_stale_tree(forced_dir)
            forced["stale_dir"] = str(stale)
            report["findings"].append(
                "a forced-truncation/ tree from an earlier run was moved to "
                f"{stale}; it is not part of this delivery (re-run with "
                "--always-forced-truncation to rebuild it here)"
            )
        report["findings"].append(
            "forced truncation skipped: the reviewed run already fails "
            + ", ".join(unfixable)
            + ", which trimming cannot fix; the delivered score is the untruncated reviewed tree"
        )
        print("forced truncation: skipped (findings a trim cannot repair: " + ", ".join(unfixable) + ")")
        return forced

    if args.no_mscz:
        forced = {
            "semantic_authority": False,
            "status": "skipped",
            "reason": "--no-mscz prevents mscx truncation; forced repair requires a .mscz",
            "dir": str(forced_dir),
            "operations": [],
            "unresolved": [],
            "irregular_durations": [],
            "spanner_risks": [],
            "ready": False,
        }
        report["forced_truncation"] = forced
        _write(forced_dir / "truncation-report.json", forced)
        print("forced truncation: skipped because --no-mscz was used")
        if not args.allow_incomplete_delivery:
            report["ready"] = False
            report["blockers"].append("forced truncation skipped by --no-mscz")
        return forced

    forced_musicxml = forced_dir / "score.musicxml"
    forced_report = forced_dir / "report.json"
    forced_mscz = forced_dir / "score.mscz"
    for stale in (forced_musicxml, forced_report, forced_mscz, forced_dir / "score.pdf"):
        stale.unlink(missing_ok=True)
    forced_command = [
        python,
        "-m",
        "scorepipe.cli",
        str(page_dir),
        "-o",
        str(forced_musicxml),
        "--report",
        str(forced_report),
        "--facts",
        str(facts_path),
        "--truncate-overfull",
    ]
    forced_command.extend(_divisions_args(args))
    if getattr(args, "pad_last_measure", False):
        forced_command.append("--pad-last-measure")
    if args.patches:
        forced_command.extend(["--patches", str(Path(args.patches).resolve())])
    forced_command.extend(["--mscz-out", str(forced_mscz)])
    if musescore:
        forced_command.extend(["--musescore", str(musescore)])
    print("+ forced-truncation copy (editable only; semantic_authority=false)")
    forced_exit = hooks.run(forced_command, root)
    truncation = _truncation_trace(forced_report)
    operations = truncation["notes"]
    truncated_voices = truncation["counters"].get("truncated_voices")
    unresolved = [note for note in operations if note.startswith("UNRESOLVED")]
    irregular = [note for note in operations if "[explicit-duration]" in note]
    spanner_risks = [note for note in operations if "[spanner-risk:" in note]
    forced_pdf = None
    forced_render_exit = None
    forced_render_error = None
    if forced_mscz.is_file() and not args.no_pdf and musescore:
        forced_pdf = forced_dir / "score.pdf"
        forced_render_exit = hooks.run([musescore, "-f", "-o", str(forced_pdf), str(forced_mscz)], root)
        render_valid = forced_pdf.is_file() and forced_pdf.stat().st_size > 0
        if forced_render_exit == 0 and not render_valid:
            forced_render_exit = 1
            forced_render_error = "renderer exited 0 without a non-empty score.pdf"
        if forced_render_exit == 0:
            try:
                hooks.render_pages(forced_pdf, forced_dir / "rendered")
            except RuntimeError as exc:
                forced_render_error = str(exc)
    forced_violations = _report_violations(forced_report)
    forced_accepted, forced_remaining = _partition_violations(
        forced_violations, accepted_specs or set()
    )
    # The root MusicXML is the untruncated semantic master, so its length findings survive any
    # mscx trim.  They are the reason this copy exists and must not block promotion; any other
    # source finding, or anything still wrong in the delivered (truncated) tree, does.
    forced_source_violations = _source_verifier(forced_report)
    _, forced_source_remaining = _partition_violations(
        forced_source_violations, accepted_specs or set()
    )
    forced_non_length = [
        violation
        for violation in (*forced_remaining, *forced_source_remaining)
        if violation.get("code") not in LENGTH_CODES
    ]
    forced_failures = _pipeline_verification_failures(forced_report)
    forced_unstable = _unstable_phases(forced_report)
    forced_verifier_count = _verifier_count(forced_report)
    accepted_only_failure = (
        forced_exit == 1
        and bool(forced_violations or forced_source_violations)
        and not forced_remaining
        and not forced_source_remaining
    )
    forced_clean = (
        forced_report.is_file()
        and forced_violations is not None
        and not forced_failures
        and not forced_unstable
        and not forced_remaining
        and not forced_non_length
        and (forced_exit == 0 or accepted_only_failure)
    )
    forced = {
        "semantic_authority": False,
        "unstable_phases": forced_unstable,
        "status": (
            "failed"
            if not forced_clean
            else "unresolved"
            if unresolved
            else "applied"
            if _truncation_performed(operations, truncated_voices)
            else "noop"
        ),
        "purpose": "make overfull measures editable; may remove or shorten notes/rests",
        "dir": str(forced_dir),
        "musicxml": str(forced_musicxml) if forced_musicxml.is_file() else None,
        "mscz": str(forced_mscz) if forced_mscz.is_file() else None,
        "pdf": str(forced_pdf) if forced_pdf and forced_pdf.is_file() else None,
        "report": str(forced_report) if forced_report.is_file() else None,
        "pipeline_exit": forced_exit,
        "render_exit": forced_render_exit,
        "render_error": forced_render_error,
        "operations": operations,
        #: The pass's own totals; ``content_loss`` counts from these, never from the note wording.
        "counters": truncation["counters"],
        "unresolved": unresolved,
        "irregular_durations": irregular,
        "spanner_risks": spanner_risks,
        "verifier_count": forced_verifier_count,
        "source_verifier_count": len(forced_source_violations),
        "pipeline_failures": forced_failures,
        "inferred_ties": _inferred_tie_summary(forced_report),
        "accepted_findings": [
            _format_accepted_finding(
                violation,
                stage="forced",
                reason=(accepted_reasons or {}).get((violation.get("measure"), violation.get("code")))
                or accept_reason,
            )
            for violation in forced_accepted
        ],
    }
    forced["ready"] = (
        forced_clean
        and not unresolved
        and forced_mscz.is_file()
        and (forced_render_exit is None or forced_render_exit == 0)
        and forced_render_error is None
    )
    report["forced_truncation"] = forced
    _write(forced_dir / "truncation-report.json", forced)
    if operations:
        print(f"forced truncation: {len(operations)} operation(s); see {forced_dir / 'truncation-report.json'}")
        for operation in operations:
            print(f"  {operation}")
    else:
        print("forced truncation: no operation needed")

    if not forced["ready"]:
        report["ready"] = False
        report["blockers"].append("forced-truncation copy is not clean/complete")
    elif _truncation_performed(operations, truncated_voices):
        # The editable copy is what the user opens, so it becomes the delivery root and the
        # page comparison is rasterized from it.  The untruncated reviewed tree moves to
        # semantic/ because the trim is not a semantic repair (semantic_authority=false).
        semantic_dir = outdir / "semantic"
        semantic_dir.mkdir(parents=True, exist_ok=True)
        for name in ("score.musicxml", "score.mscz", "score.pdf", "report.json"):
            current = outdir / name
            if current.is_file():
                shutil.move(str(current), str(semantic_dir / name))
        # Truncation is a display-layer repair, so the forced run must hand back the same semantic
        # master.  When it does not, the two trees disagree about the music and the delivery note
        # below ("root score.musicxml is the untruncated semantic master") states something the
        # report cannot support.  Ship the forced pair together -- the score you see is then the
        # score you open -- and block until a human looks at why they differ.
        reviewed_master = _file_hash(semantic_dir / "score.musicxml")
        forced_master = _file_hash(forced_dir / "score.musicxml")
        if reviewed_master and forced_master and reviewed_master != forced_master:
            report["ready"] = False
            report["blockers"].append(
                "the forced run produced a different score.musicxml than the reviewed run "
                f"({reviewed_master[:12]} vs {forced_master[:12]}); truncation may not change the "
                "semantic master"
            )
        for name in ("score.musicxml", "score.mscz", "score.pdf", "report.json"):
            produced = forced_dir / name
            if produced.is_file():
                shutil.copy2(produced, outdir / name)
        shutil.copy2(forced_dir / "truncation-report.json", outdir / "truncation-report.json")
        report["semantic_authority"] = False
        report["semantic_dir"] = str(semantic_dir)
        report["delivery_note"] = (
            "root score.mscz/score.pdf are the truncated editable copy; root "
            "score.musicxml is the untruncated semantic master (truncation is an mscx "
            "display repair and is not reflected in MusicXML)"
        )
        report["pipeline_exit"] = forced_exit
        report["render_exit"] = forced_render_exit
        if not args.no_pdf and (outdir / "score.pdf").is_file():
            rendered_dir = outdir / "rendered"
            reusable = _reusable_render(
                forced_dir, forced_pdf, forced_render_exit, outdir / "score.pdf"
            )
            try:
                if reusable is not None:
                    # The delivered ``score.pdf`` is the forced PDF copied byte for byte, and its
                    # pages were rasterised a moment ago into ``forced-truncation/rendered``: copy
                    # them instead of running pdftoppm over the same bytes again.
                    report["rendered_after"] = _copy_rendered_pages(reusable, rendered_dir)
                else:
                    report["rendered_after"] = hooks.render_pages(
                        outdir / "score.pdf", rendered_dir
                    )
            except (OSError, RuntimeError) as exc:
                report["render_error"] = str(exc)
                report["ready"] = False
                report["blockers"].append(f"rendered pages failed: {exc}")
        report["timing"] = _timing_report(
            (mechanical or {}).get("timing"), _timing(outdir / "report.json")
        )
        _write(outdir / "timing-report.json", report["timing"])
        report["artifacts"].update(
            {
                "musicxml": str(outdir / "score.musicxml"),
                "mscz": str(outdir / "score.mscz"),
                "pdf": str(outdir / "score.pdf"),
                "report": str(outdir / "report.json"),
                "truncation_report": str(outdir / "truncation-report.json"),
                "semantic": str(semantic_dir),
            }
        )
        print("delivery: forced-editable copy is the root artifact (semantic_authority=false)")
        print(f"semantic: untruncated reviewed tree kept in {semantic_dir}")
    return forced


def _read_json_object(path: Path) -> dict:
    """A JSON object from ``path``, or ``{}`` when it is missing/unreadable/not an object."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def run_proof_sheets(
    *,
    outdir: Path,
    page_dir: Path,
    pdf: Path,
    python: str,
    musescore: str | None,
    report: dict,
    root: Path,
    scripts_dir: Path,
    hooks: ReviewHooks,
    printed_offset: int = 0,
) -> None:
    """Build measure-level page proof sheets and copy ``review-sheets.pdf`` to root."""
    # Measure-level proof sheets of the delivered tree: same pages, same measure numbers, the
    # same bars tinted on the scan and on the render.  A reading aid, so a failure is a finding.
    sheets_dir = outdir / "review" / "sheets"
    delivered_score = (
        outdir / "score.mscz"
        if (outdir / "score.mscz").is_file()
        else (outdir / "score.musicxml" if (outdir / "score.musicxml").is_file() else None)
    )
    sheet_command = [
        python,
        str(scripts_dir / "review_sheet.py"),
        "--pages",
        str(page_dir),
        "--out",
        str(sheets_dir),
        "--report",
        str(outdir / "report.json"),
        "--title-from",
        str(outdir / "score.musicxml"),
        "--source-name",
        pdf.name,
    ]
    if delivered_score is not None:
        sheet_command.extend(["--score", str(delivered_score)])
    if printed_offset:
        sheet_command.extend(["--printed-offset", str(printed_offset)])
    scan_dir = page_dir.parent / "pages"
    if scan_dir.is_dir():
        sheet_command.extend(["--scan-dir", str(scan_dir)])
    if musescore:
        sheet_command.extend(["--musescore", str(musescore)])
    print("+ page proof sheets (measure-level; reading aid)")
    sheet_exit = hooks.run(sheet_command, root)
    report["sheets"] = {"dir": str(sheets_dir), "exit": sheet_exit}
    sheets_pdf = sheets_dir / "review-sheets.pdf"
    if sheets_pdf.is_file():
        # One obvious file at the delivery root as well: a human opening the folder should not
        # have to know that the pages live three levels down.
        delivery_pdf = outdir / "review-sheets.pdf"
        shutil.copy2(sheets_pdf, delivery_pdf)
        report["sheets"]["pdf"] = str(delivery_pdf)
        report["artifacts"]["sheets_pdf"] = str(delivery_pdf)
        print(f"sheets:        {delivery_pdf}")
    sheets_html = sheets_dir / "review-viewer.html"
    summary_json = sheets_dir / "review_sheet_summary.json"
    summary_data = _read_json_object(summary_json)
    if summary_data:
        # The sheets summary is the only place that knows whether the left column was rendered
        # from the delivered .mscz or fell back to the per-page OMR XML; the reviewer should not
        # have to open a second file to find out which comparison they are looking at.
        report["sheets"]["render_mode"] = summary_data.get("render_mode")
        if summary_data.get("status"):
            report["sheets"]["status"] = summary_data["status"]
    if sheets_html.is_file():
        delivery_html = outdir / "review-viewer.html"
        wrote_root = False
        if summary_data:
            try:
                from ..proof_sheet.html_viewer import write_html_viewer

                page_reports = [
                    json.loads(Path(entry["json"]).read_text(encoding="utf-8"))
                    for entry in (summary_data.get("outputs") or {}).get("pages") or []
                    if entry.get("json") and Path(entry["json"]).is_file()
                ]
                if page_reports:
                    root_musicxml = outdir / "score.musicxml"
                    root_report = outdir / "report.json"
                    write_html_viewer(
                        page_reports,
                        sheets_dir,
                        output_path=delivery_html,
                        title=(summary_data.get("pdf_cover") or {}).get("title"),
                        source_name=pdf.name,
                        render_mode=summary_data.get("render_mode") or "score-mscz",
                        printed_offset=int(summary_data.get("printed_offset") or printed_offset or 0),
                        embed_images=False,
                        asset_prefix="review/sheets",
                        musicxml_path=root_musicxml if root_musicxml.is_file() else None,
                        report_path=root_report if root_report.is_file() else None,
                    )
                    wrote_root = True
            except (OSError, ValueError):
                wrote_root = False
        if not wrote_root:
            shutil.copy2(sheets_html, delivery_html)
        report["sheets"]["html"] = str(delivery_html)
        report["artifacts"]["viewer_html"] = str(delivery_html)
        print(f"viewer:        {delivery_html}")
    if sheet_exit != 0:
        report["findings"].append(
            f"page proof sheets failed (exit {sheet_exit}): "
            f"{sheet_failure_reason(sheets_pdf, musescore)}"
        )


def sheet_failure_reason(sheets_pdf: Path, musescore) -> str:
    """Why the proof-sheet stage failed, in terms the reader can act on.

    "Incomplete alignment" used to be the message for every failure, including "there was no
    renderer at all", which sends the reader looking for a geometry bug that is not there.
    """
    if sheets_pdf.is_file():
        return "some pages could not be aligned; see review/sheets"
    if musescore is None:
        return "no MuseScore renderer was available to compare the delivery against"
    return "no sheet was produced; see review/sheets for the tool output"
