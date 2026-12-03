"""Top-level orchestration for the delivery review loop."""

from __future__ import annotations

from pathlib import Path

from ..loader import load_pages
from ..notation_patches import score_map
from ..review_excerpt import check_source_hashes, sha256_file
from .helpers import (
    ReviewHooks,
    _timing_report,
    _truncation_performed,
    _write,
    collect_accepted_verifiers,
)
from .stages import (
    prepare_facts_and_gates,
    run_forced_truncation,
    run_mechanical_baseline,
    run_proof_sheets,
    run_reviewed_pipeline,
)


def run_review(
    args,
    *,
    python: str,
    musescore: str | None,
    root: Path,
    scripts_dir: Path,
    hooks: ReviewHooks | None = None,
) -> int:
    """Execute the full delivery review loop and write ``review-report.json`` + ``delivery.json``."""
    hooks = hooks or ReviewHooks()
    accepted_specs, accepted_reasons = collect_accepted_verifiers(
        getattr(args, "accept_verifier", None),
        getattr(args, "accept_verifier_file", None),
    )
    accepted_spec_set = set(accepted_specs)
    accept_reason = getattr(args, "accept_reason", None)
    pdf = Path(args.pdf).resolve()
    page_dir = Path(args.pages).resolve()
    outdir = Path(args.outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    pdf_sha256 = sha256_file(pdf)
    facts_dir = Path(args.facts_dir).resolve() if args.facts_dir else outdir / "facts"

    page_count = hooks.pdf_pages(pdf)
    if page_count is None:
        raise RuntimeError(
            "pdfinfo is required to verify page coverage; install poppler or pass a supported PDF"
        )

    merged = load_pages(page_dir)
    _write(outdir / "score-map.json", score_map(merged.document))
    image_count = hooks.render_pages(pdf, outdir / "pages")

    gated = prepare_facts_and_gates(
        args,
        outdir=outdir,
        facts_dir=facts_dir,
        page_count=page_count,
        image_count=image_count,
        pdf_sha256=pdf_sha256,
        merged=merged,
    )
    if gated is None:
        return 1

    blockers = gated["blockers"]
    overrides = gated["overrides"]
    findings = gated["findings"]
    artifacts_missing = gated["artifacts_missing"]
    facts = gated["facts"]

    mechanical = run_mechanical_baseline(
        args,
        outdir=outdir,
        page_dir=page_dir,
        python=python,
        musescore=musescore,
        root=root,
        hooks=hooks,
        findings=findings,
    )
    if (
        gated.get("patch_payload") is not None
        and mechanical
        and mechanical.get("musicxml")
        and Path(mechanical["musicxml"]).is_file()
    ):
        for hash_err in check_source_hashes(
            gated["patch_payload"],
            musicxml_sha256=sha256_file(mechanical["musicxml"]),
        ):
            findings.append(f"patch hash notice (vs mechanical baseline): {hash_err}")

    report = {
        "ready": not blockers,
        "interim": bool(overrides or artifacts_missing),
        "semantic_authority": True,
        "overrides": overrides,
        "findings": findings,
        "accepted_verifier_specs": [f"{measure}:{code}" for measure, code in accepted_specs],
        "accepted_findings": [],
        "artifacts_missing": artifacts_missing,
        "source_pdf": {"path": str(pdf), "sha256": pdf_sha256},
        "page_count": page_count,
        "rendered_pages": image_count,
        "covered_pages": gated["covered"],
        "missing_pages": gated["missing_pages"],
        "facts": {
            "credits": len(facts.get("credits") or []),
            "marks": len(facts.get("marks") or []),
            "parts": len(facts.get("parts") or []),
        },
        "facts_skipped": bool(args.skip_facts),
        "unresolved": gated["unresolved"],
        "corrections": gated["corrections"],
        "corrections_summary": gated["corrections_summary"],
        "patch_count": len((gated["patch_payload"] or {}).get("patches") or []),
        "mechanical": mechanical,
        "blockers": blockers,
        "artifacts": {
            "score_map": str(outdir / "score-map.json"),
            "facts": str(gated["facts_path"]),
            "pages": str(outdir / "pages"),
        },
    }
    if blockers:
        timing = _timing_report((mechanical or {}).get("timing"), None)
        report["timing"] = timing
        _write(outdir / "timing-report.json", timing)
        _write(outdir / "review-report.json", report)
        if getattr(args, "brief", False):
            _print_brief_summary(report, outdir)
        else:
            for blocker in blockers:
                print(f"blocked: {blocker}")
            for finding in findings:
                print(f"finding: {finding}")
        return 2

    reviewed_exit, reviewed_only_overfull, reviewed_all_accepted = run_reviewed_pipeline(
        args,
        outdir=outdir,
        page_dir=page_dir,
        facts_path=gated["facts_path"],
        python=python,
        musescore=musescore,
        mechanical=mechanical,
        report=report,
        root=root,
        hooks=hooks,
        accepted_specs=accepted_spec_set,
        accept_reason=accept_reason,
        accepted_reasons=accepted_reasons,
    )

    if not args.no_confidence:
        report["confidence"] = hooks.confidence_map(page_dir, outdir)
        report["artifacts"]["confidence"] = report["confidence"].get("dir")

    forced = run_forced_truncation(
        args,
        outdir=outdir,
        page_dir=page_dir,
        facts_path=gated["facts_path"],
        python=python,
        musescore=musescore,
        mechanical=mechanical,
        report=report,
        root=root,
        hooks=hooks,
        accepted_specs=accepted_spec_set,
        accept_reason=accept_reason,
        accepted_reasons=accepted_reasons,
    )

    accepted_findings = list(report.pop("reviewed_accepted_findings", None) or [])
    if forced and forced.get("accepted_findings"):
        accepted_findings.extend(forced["accepted_findings"])
    report["accepted_findings"] = accepted_findings
    if accepted_findings:
        labels = sorted({f"m{item['measure']}:{item['code']}" for item in accepted_findings})
        report["findings"].append(
            f"accepted {len(accepted_findings)} known verifier finding(s): {', '.join(labels)}"
        )
    if accepted_specs:
        matched_specs = {(item.get("measure"), item.get("code")) for item in accepted_findings}
        unmatched = [
            f"{measure}:{code}"
            for measure, code in accepted_specs
            if (measure, code) not in matched_specs
        ]
        if unmatched:
            report["findings"].append(
                "accepted verifier selector(s) matched no findings: " + ", ".join(unmatched)
            )

    if reviewed_exit != 0:
        tolerated = (
            forced is not None
            and forced.get("ready")
            and _truncation_performed(forced.get("operations") or [])
            and reviewed_only_overfull
        )
        if reviewed_all_accepted:
            report["ready"] = not report["blockers"]
        elif tolerated:
            codes = ", ".join(report.get("reviewed_verifier_codes") or []) or "length findings"
            report["findings"].append(
                "reviewed (untruncated) tree reported length complaints only "
                f"({codes}); the editable delivery trims/retimes them"
            )
            report["ready"] = not report["blockers"]
        else:
            report["ready"] = False
            # ``pipeline_exit`` may already be the delivered (forced) run's exit once that copy
            # shipped, so name the failing tree explicitly instead of just "pipeline exited N".
            report["blockers"].append(f"reviewed pipeline exited {reviewed_exit}")

    if not args.no_sheets:
        run_proof_sheets(
            outdir=outdir,
            page_dir=page_dir,
            pdf=pdf,
            python=python,
            musescore=musescore,
            report=report,
            root=root,
            scripts_dir=scripts_dir,
            hooks=hooks,
        )

    root_musicxml = report["artifacts"].get("musicxml")
    if root_musicxml and Path(root_musicxml).is_file():
        report["musicxml_sha256"] = sha256_file(root_musicxml)

    advisories: list[str] = []
    root_report_path = report["artifacts"].get("report")
    if root_report_path and Path(root_report_path).is_file():
        try:
            import json as _json

            root_rep = _json.loads(Path(root_report_path).read_text(encoding="utf-8"))
            for entry in root_rep.get("analysis") or []:
                if entry.get("phase") == "advisories":
                    advisories.extend(str(note) for note in (entry.get("notes") or []))
        except Exception:  # noqa: BLE001 - best-effort summary only
            pass
    report["advisories"] = advisories

    _write(outdir / "review-report.json", report)
    _write(
        outdir / "delivery.json",
        {
            "reviewed": True,
            "ready": report["ready"],
            "interim": report.get("interim"),
            "source_pdf": report.get("source_pdf"),
            "artifacts_missing": report.get("artifacts_missing"),
            "pipeline_exit": report.get("pipeline_exit"),
            "reviewed_pipeline_exit": report.get("reviewed_pipeline_exit"),
            "render_exit": report.get("render_exit"),
            "artifacts": report.get("artifacts"),
            "semantic_authority": report.get("semantic_authority", True),
            "semantic_dir": report.get("semantic_dir"),
            "sheets": report.get("sheets"),
            "mechanical": mechanical,
            "forced_truncation": forced,
            "inferred_ties": report.get("inferred_ties") or {},
            "accepted_verifier_specs": report.get("accepted_verifier_specs") or [],
            "accepted_findings": report.get("accepted_findings") or [],
            "blockers": report.get("blockers") or [],
            "findings": report.get("findings") or [],
        },
    )
    if getattr(args, "brief", False):
        _print_brief_summary(report, outdir)
    else:
        print(f"review ready: {report['ready']}")
        for item in accepted_findings:
            suffix = f" ({item['reason']})" if item.get("reason") else ""
            print(f"accepted finding [{item['stage']}]: m{item['measure']} {item['code']}{suffix}")
        inferred_ties = report.get("inferred_ties") or {}
        for operation in inferred_ties.get("operations") or []:
            print(f"inferred tie: {operation}")
        for retraction in inferred_ties.get("retractions") or []:
            print(f"inferred tie retraction: {retraction}")
        if report["ready"]:
            print("delivery (open these):")
            for label, key in (
                ("musicxml", "musicxml"),
                ("mscz", "mscz"),
                ("score pdf", "pdf"),
                ("sheet pdf", "sheets_pdf"),
            ):
                value = report["artifacts"].get(key)
                if value:
                    print(f"  {label:10s} {value}")
        else:
            for blocker in report.get("blockers") or []:
                print(f"blocked: {blocker}")
        print(f"report: {outdir / 'review-report.json'}")
    if report["ready"]:
        return 0
    return report.get("pipeline_exit") or report.get("render_exit") or 2


def _print_brief_summary(report: dict, outdir: Path) -> None:
    """Print a compact ~15-line delivery review summary."""
    covered = len(report.get("covered_pages") or [])
    page_count = report.get("page_count")
    rendered = report.get("rendered_pages")
    sheets = report.get("sheets") or {}
    sheets_str = f" sheets_exit={sheets.get('exit')}" if sheets else ""
    facts = report.get("facts") or {}
    accepted = report.get("accepted_findings") or []
    code_counts: dict[str, int] = {}
    for item in accepted:
        code = str(item.get("code") or "?")
        code_counts[code] = code_counts.get(code, 0) + 1
    accepted_str = ", ".join(f"{k}={v}" for k, v in sorted(code_counts.items())) or "none"
    reviewed_codes = ", ".join(report.get("reviewed_verifier_codes") or []) or "none"
    forced = report.get("forced_truncation")
    if isinstance(forced, dict):
        forced_str = (
            f"status={forced.get('status')} ready={forced.get('ready')} "
            f"ops={len(forced.get('operations') or [])} unresolved={len(forced.get('unresolved') or [])}"
        )
    else:
        forced_str = "skipped"
    ties = report.get("inferred_ties") or {}
    advisories = report.get("advisories") or []
    blockers = report.get("blockers") or []

    print(
        f"review ready: {report.get('ready')}  interim={report.get('interim')}  "
        f"pipeline_exit={report.get('pipeline_exit')} (reviewed={report.get('reviewed_pipeline_exit')})"
    )
    print(f"pages: covered={covered}/{page_count} rendered={rendered}{sheets_str}")
    print(
        f"facts: credits={facts.get('credits', 0)} marks={facts.get('marks', 0)} "
        f"parts={facts.get('parts', 0)} patches={report.get('patch_count', 0)} "
        f"unresolved={len(report.get('unresolved') or [])}"
    )
    print(f"verifier: reviewed_codes=[{reviewed_codes}] accepted={len(accepted)} ({accepted_str})")
    print(f"forced: {forced_str}")
    print(
        f"inferred_ties: {ties.get('count', 0)} (retractions={len(ties.get('retractions') or [])})  "
        f"advisories: {len(advisories)}"
    )
    if blockers:
        print("blockers: " + "; ".join(str(b) for b in blockers))
    else:
        print("blockers: none")
    artifacts = report.get("artifacts") or {}
    if report.get("ready"):
        for label, key in (
            ("musicxml", "musicxml"),
            ("mscz", "mscz"),
            ("score pdf", "pdf"),
            ("sheet pdf", "sheets_pdf"),
        ):
            value = artifacts.get(key)
            if value:
                print(f"  {label:10s} {value}")
    print(f"report: {outdir / 'review-report.json'}")
