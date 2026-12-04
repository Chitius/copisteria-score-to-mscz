"""Top-level orchestration for the delivery review loop."""

from __future__ import annotations

from pathlib import Path

from ..loader import load_pages, load_part_map
from ..notation_patches import score_map
from ..notation_probe import count_mscz_elements
from ..review_excerpt import check_source_hashes, sha256_file
from .helpers import (
    ReviewHooks,
    _timing_report,
    _truncation_performed,
    _write,
    collect_accepted_verifiers,
    content_loss_summary,
    measure_label,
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

    part_map_arg = getattr(args, "part_map", None)
    part_roster, page_part_map = load_part_map(part_map_arg) if part_map_arg else (None, None)
    merged = load_pages(page_dir, page_part_map=page_part_map, part_roster=part_roster)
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
    numbering = gated.get("numbering") or {}
    # Provenance notes that describe no defect of the score.  ``findings`` is the list a reader
    # scans for things to act on, and a hash that is *expected* to differ (a patch file binds the
    # draft it was written against; the facts then change the tree) read like an open problem on
    # every visit.
    notices: list[str] = []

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
            notices.append(f"patch hash notice (vs mechanical baseline): {hash_err}")

    report = {
        "ready": not blockers,
        "interim": bool(overrides or artifacts_missing),
        "semantic_authority": True,
        "overrides": overrides,
        "findings": findings,
        "notices": notices,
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
        "numbering": numbering,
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
        labels = sorted({f"{measure_label(item['measure'], numbering)}:{item['code']}" for item in accepted_findings})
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
            printed_offset=numbering.get("printed_offset") if isinstance(numbering.get("printed_offset"), int) else 0,
        )

    # The editable copy verifies clean *because* the trim closed the overfull bars.  That is a
    # content change the verifier cannot see, so it is summarised at the top level next to
    # ``ready`` instead of staying buried in ``truncation-report.json``.
    content_loss = content_loss_summary(forced)
    report["content_loss"] = content_loss
    if content_loss["count"]:
        labels = ", ".join(measure_label(measure, numbering) for measure in content_loss["measures"])
        risk = (
            f"; {len(content_loss['spanner_risks'])} touch a note that carries a spanner or tie"
            if content_loss["spanner_risks"]
            else ""
        )
        report["findings"].insert(
            0,
            "content loss: the delivered .mscz removes or shortens "
            f"{content_loss['count']} duration(s) in {labels} to make overfull measures editable"
            f"{risk}; the untruncated music is in root score.musicxml"
            + (" and semantic/" if report.get("semantic_dir") else "")
            + " (see content_loss)",
        )
    delivered_mscz = report["artifacts"].get("mscz")
    if delivered_mscz and Path(delivered_mscz).is_file():
        report["delivered_elements"] = count_mscz_elements(delivered_mscz)
    audit = _notehead_audit(report, args)
    if audit is not None:
        report["notehead_audit"] = audit
        if audit.get("available") and audit.get("total_diff"):
            dropped = audit.get("pages_with_possible_drops") or []
            missing = _missing_notehead_labels(audit)
            still_missing = sum(
                max(0, int(row.get("still_missing") or 0))
                for row in ((audit.get("detail") or {}).get("pages") or [])
            )
            located = (
                f"; {len(missing)} printed notehead(s) were not detected by the OMR "
                f"({', '.join(missing)})"
                + (
                    f" and the page totals say {still_missing} note(s) are still missing from "
                    "the score -- confirm with a crop and add them with accepted corrections"
                    if still_missing
                    else ", and the page totals say every printed notehead is now in the score"
                )
                if missing
                else ""
            )
            report["findings"].append(
                "notehead audit: the PDF has "
                f"{audit['total_pdf_noteheads']} printed notehead(s) against {audit['total_omr_notes']} "
                f"score note(s) (diff {audit['total_diff']:+d})"
                + (f"; page(s) {', '.join(str(page) for page in dropped)} may have lost notes" if dropped and not missing else "")
                + located
                + ("" if missing else " -- advisory only, compare those pages in the review sheets")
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

    triage_info = _build_auto_triage(report, args, outdir=outdir, page_dir=page_dir, facts_dir=facts_dir)
    if triage_info is not None:
        report["triage"] = triage_info
        if triage_info.get("manifest"):
            report["artifacts"]["triage_manifest"] = triage_info["manifest"]

    extra_exports = _run_optional_exports(report, args, outdir=outdir, musescore=musescore)
    if extra_exports:
        report["exports"] = extra_exports
        if extra_exports.get("midi"):
            report["artifacts"]["midi"] = extra_exports["midi"]
        if extra_exports.get("concert_musicxml"):
            report["artifacts"]["concert_musicxml"] = extra_exports["concert_musicxml"]
        if extra_exports.get("parts"):
            report["artifacts"]["parts_dir"] = str(outdir / "parts")
    if triage_info is not None or extra_exports:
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
            "triage": report.get("triage"),
            "mechanical": mechanical,
            "forced_truncation": forced,
            "content_loss": report.get("content_loss") or {},
            "numbering": report.get("numbering") or {},
            "delivered_elements": report.get("delivered_elements"),
            "notehead_audit": report.get("notehead_audit"),
            "inferred_ties": report.get("inferred_ties") or {},
            "accepted_verifier_specs": report.get("accepted_verifier_specs") or [],
            "accepted_findings": report.get("accepted_findings") or [],
            "blockers": report.get("blockers") or [],
            "findings": report.get("findings") or [],
            "notices": report.get("notices") or [],
        },
    )
    if getattr(args, "brief", False):
        _print_brief_summary(report, outdir)
    else:
        print(f"review ready: {report['ready']}")
        loss = report.get("content_loss") or {}
        if loss.get("count"):
            print(
                f"content loss: the delivered .mscz trims {loss['count']} duration(s) in "
                + ", ".join(measure_label(m, report.get("numbering")) for m in loss["measures"])
            )
            for operation in loss.get("operations") or []:
                print(f"  {operation}")
        _print_accepted_findings(accepted_findings)
        for notice in report.get("notices") or []:
            print(f"notice: {notice}")
        if report.get("numbering"):
            print(f"numbering: delivered measure = printed measure + {report['numbering'].get('printed_offset')}")
        note = _exit_note(report)
        if note:
            print(f"exit note: {note}")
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
                ("viewer html", "viewer_html"),
                ("triage", "triage_manifest"),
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


def _run_optional_exports(
    report: dict,
    args,
    *,
    outdir: Path,
    musescore: str | None,
) -> dict:
    """Run opt-in MIDI, part-splitting, and concert-pitch C-score exports."""
    want_midi = bool(getattr(args, "export_midi", False))
    want_parts = bool(getattr(args, "export_parts", False))
    want_concert = bool(getattr(args, "concert_score", False))
    if not (want_midi or want_parts or want_concert):
        return {}
    musicxml = (report.get("artifacts") or {}).get("musicxml")
    mscz = (report.get("artifacts") or {}).get("mscz")
    if not musicxml or not Path(musicxml).is_file():
        return {}
    from ..score_export import export_concert_score, export_midi, split_parts

    exported: dict = {}
    if want_concert:
        info = export_concert_score(musicxml, outdir / "score-concert.musicxml")
        exported["concert_musicxml"] = info["path"]
        exported["concert_summary"] = info
        print(f"concert:       {info['path']}")
    if want_parts:
        parts = split_parts(
            musicxml,
            outdir / "parts",
            musescore=musescore,
            export_mscz=bool(musescore and not getattr(args, "no_mscz", False)),
        )
        exported["parts"] = parts
        print(f"parts:         {len(parts)} part(s) -> {outdir / 'parts'}")
    if want_midi and musescore:
        midi_src = mscz if (mscz and Path(mscz).is_file()) else musicxml
        midi_path = export_midi(midi_src, outdir / "score.mid", musescore=musescore)
        exported["midi"] = str(midi_path)
        print(f"midi:          {midi_path}")
    return exported


def _build_auto_triage(
    report: dict,
    args,
    *,
    outdir: Path,
    page_dir: Path,
    facts_dir: Path,
) -> dict | None:
    """Auto-package zoomed clean + staff-guide crops for flagged measures (reading aid)."""
    if getattr(args, "no_triage", False) or getattr(args, "fast", False):
        return None
    musicxml = (report.get("artifacts") or {}).get("musicxml")
    if not musicxml or not Path(musicxml).is_file():
        return None
    sheets_dir = outdir / "review" / "sheets"
    report_path = outdir / "review-report.json"
    try:
        from ..bbox_probe import discover_detection_paths, discover_page_images
        from ..triage import build_triage_packets, collect_flagged_measures

        flagged, _ = collect_flagged_measures(
            report_path=report_path if report_path.is_file() else None,
            sheets_dir=sheets_dir if sheets_dir.is_dir() else None,
            include_yellow=False,
        )
        if not flagged:
            return {"flagged_count": 0, "manifest": None}

        pages_dir = next(
            (
                cand
                for cand in (facts_dir, page_dir.parent / "pages", page_dir)
                if cand is not None and cand.is_dir() and discover_page_images(cand)
            ),
            None,
        )
        dets_dir = next(
            (
                cand
                for cand in (page_dir.parent / "pages", page_dir)
                if cand.is_dir() and discover_detection_paths(cand)
            ),
            None,
        )
        render_dir = sheets_dir / "_render" / "_score"
        triage_dir = outdir / "review" / "triage"
        manifest = build_triage_packets(
            musicxml,
            triage_dir,
            pages_dir=pages_dir,
            musicxml_dir=page_dir if page_dir.is_dir() else None,
            dets_dir=dets_dir,
            sheets_dir=sheets_dir if sheets_dir.is_dir() else None,
            render_dir=render_dir if render_dir.is_dir() else None,
            report_path=report_path if report_path.is_file() else None,
            include_yellow=False,
            printed_offset=int((report.get("numbering") or {}).get("printed_offset") or 0),
        )
        manifest_path = triage_dir / "manifest.json"
        print(
            f"triage:        {manifest['flagged_count']}/{manifest['total_measures']} "
            f"flagged ({manifest['flagged_ratio'] * 100:.1f}%) -> {manifest_path}"
        )
        return {
            "dir": str(triage_dir),
            "manifest": str(manifest_path),
            "flagged_count": manifest["flagged_count"],
            "total_measures": manifest["total_measures"],
            "flagged_ratio": manifest["flagged_ratio"],
        }
    except Exception as error:  # noqa: BLE001 - optional reading aid must never block delivery
        return {"available": False, "reason": str(error)}


def _notehead_audit(report: dict, args) -> dict | None:
    """Count the printed noteheads of a vector PDF and compare them with the score's notes.

    Read-only and advisory: it answers "does the transcription have the right number of notes",
    which no verifier can see, and it is cheap.  A scan, or a font whose noteheads are drawn as
    curves rather than codepoints (a Sibelius export does this), reports ``available: false`` with
    the reason instead of a false alarm.
    """
    source = (report.get("source_pdf") or {}).get("path")
    musicxml = (report.get("artifacts") or {}).get("musicxml")
    if getattr(args, "no_notehead_audit", False) or not source or not musicxml:
        return None
    try:
        from ..bbox_probe import discover_detection_paths
        from ..notehead_audit import audit_pdf_noteheads

        # The detections sit beside the per-page MusicXML (``work/copisteria`` + ``work/pages``).
        page_dir = Path(getattr(args, "pages", ""))
        dets_dir = next(
            (
                candidate
                for candidate in (page_dir.parent / "pages", page_dir)
                if candidate.is_dir() and discover_detection_paths(candidate)
            ),
            None,
        )
        audit = audit_pdf_noteheads(
            source,
            musicxml_path=musicxml,
            pages_dir=getattr(args, "pages", None),
            dets_dir=dets_dir,
        )
    except (OSError, RuntimeError, ValueError) as error:
        return {"available": False, "reason": str(error)}
    if not audit.get("vector_layer"):
        return {"available": False, "reason": audit.get("note") or "no vector music-font noteheads"}
    return {"available": True, **audit}


def _missing_notehead_labels(audit: dict) -> list[str]:
    """``m31``-style labels of the printed noteheads the OMR has no detection for."""
    labels: list[str] = []
    for item in ((audit.get("detail") or {}).get("unmatched") or []):
        measure = item.get("measure")
        if measure is None:
            continue
        label = f"m{measure}"
        if item.get("staff") is not None:
            label += f" staff {item['staff']}"
        labels.extend([label] * int(item.get("missing") or 1))
    return labels


def _print_accepted_findings(accepted_findings: list[dict]) -> None:
    """List the accepted findings, then each distinct reason once.

    One ``--accept-reason`` can cover many findings; repeating the whole rationale beside each
    one buries the list it explains, so findings are listed first and reasons after them.
    """
    reasons: list[str] = []
    for item in accepted_findings:
        reason = item.get("reason")
        if reason and reason not in reasons:
            reasons.append(reason)
    several = len(reasons) > 1
    for item in accepted_findings:
        suffix = ""
        reason = item.get("reason")
        if reason and several:
            suffix = f" (reason {reasons.index(reason) + 1})"
        print(f"accepted finding [{item['stage']}]: m{item['measure']} {item['code']}{suffix}")
    for index, reason in enumerate(reasons, start=1):
        label = f"accept reason {index}" if several else "accept reason"
        print(f"{label}: {reason}")


def _exit_note(report: dict) -> str | None:
    """Explain a non-zero ``pipeline_exit`` on a ready delivery, or ``None`` when there is none."""
    if not report.get("ready") or not report.get("pipeline_exit"):
        return None
    delivered = report.get("forced_truncation") or {}
    trimmed = (report.get("content_loss") or {}).get("count") or 0
    parts = []
    accepted = report.get("accepted_findings") or []
    # The same finding is recorded once per stage (reviewed and forced); it is one decision.
    distinct = {(item.get("measure"), item.get("code")) for item in accepted}
    if distinct:
        codes = sorted({str(code) for _measure, code in distinct})
        parts.append(f"{len(distinct)} finding(s) accepted by the reviewer ({', '.join(codes)})")
    reviewed_codes = report.get("reviewed_verifier_codes") or []
    accepted_codes = {str(item.get("code")) for item in accepted}
    remaining = [code for code in reviewed_codes if code not in accepted_codes]
    if remaining:
        verb = "trimmed/retimed in the editable copy" if trimmed else "repaired in the editable copy"
        parts.append(f"length findings ({', '.join(remaining)}) {verb}")
    if not parts:
        return None
    verifier_count = delivered.get("verifier_count")
    if verifier_count is None:
        state = "an unknown number of findings"
    else:
        # The forced report's ``verifier`` still lists the findings the reviewer accepted; what
        # matters here is what the delivered file reports beyond those.
        unaccepted = verifier_count - len(delivered.get("accepted_findings") or [])
        state = f"{max(0, unaccepted)} unaccepted finding(s)"
    return (
        f"pipeline_exit={report['pipeline_exit']} is the untruncated reviewed run's; "
        + "; ".join(parts)
        + f"; the delivered .mscz verifier reports {state}"
    )


def _format_elements(elements: dict | None) -> str:
    if not elements:
        return "unavailable"
    order = (
        "notes",
        "RehearsalMark",
        "Tempo",
        "GradualTempoChange",
        "StaffText",
        "Dynamic",
        "HairPin",
        "Ottava",
        "Tie",
        "Slur",
        "TextLine",
        "Fermata",
        "Tuplet",
    )
    listed = [f"{key}={elements[key]}" for key in order if elements.get(key)]
    # Anything else the .mscx carries (arpeggios, ornaments, pedal lines...) must not be dropped
    # just because it is missing from the preferred order: a summary that silently omits 42
    # arpeggios is worse than a longer line.
    listed.extend(
        f"{key}={value}"
        for key, value in sorted(elements.items())
        if key not in order and value
    )
    return ", ".join(listed)


def _print_brief_summary(report: dict, outdir: Path) -> None:
    """Print a compact ~20-line delivery review summary."""
    covered = len(report.get("covered_pages") or [])
    page_count = report.get("page_count")
    rendered = report.get("rendered_pages")
    sheets = report.get("sheets") or {}
    sheets_str = f" sheets_exit={sheets.get('exit')}" if sheets else ""
    facts = report.get("facts") or {}
    numbering = report.get("numbering") or {}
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
    loss = report.get("content_loss") or {}
    if loss.get("count"):
        loss_str = (
            f"count={loss['count']} measures=["
            + ", ".join(measure_label(m, numbering) for m in loss.get("measures") or [])
            + f"] spanner_risks={len(loss.get('spanner_risks') or [])}"
        )
    else:
        loss_str = "none"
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
    if numbering:
        print(
            "numbering: delivered measure = printed measure + "
            f"{numbering.get('printed_offset')} (labels show both numbers)"
        )
    print(f"verifier: reviewed_codes=[{reviewed_codes}] accepted={len(accepted)} ({accepted_str})")
    print(f"forced: {forced_str}")
    print(f"content_loss: {loss_str}")
    print(f"delivered: {_format_elements(report.get('delivered_elements'))}")
    print(
        f"inferred_ties: {ties.get('count', 0)} (retractions={len(ties.get('retractions') or [])})  "
        f"advisories: {len(advisories)}"
    )
    note = _exit_note(report)
    if note:
        print(f"exit note: {note}")
    if blockers:
        print("blockers: " + "; ".join(str(b) for b in blockers))
    else:
        print("blockers: none")
    triage = report.get("triage")
    if isinstance(triage, dict) and triage.get("flagged_count"):
        print(
            f"triage: {triage['flagged_count']}/{triage.get('total_measures', '?')} flagged "
            f"({float(triage.get('flagged_ratio') or 0) * 100:.1f}%) -> {triage.get('manifest')}"
        )
    artifacts = report.get("artifacts") or {}
    if report.get("ready"):
        for label, key in (
            ("musicxml", "musicxml"),
            ("mscz", "mscz"),
            ("score pdf", "pdf"),
            ("sheet pdf", "sheets_pdf"),
            ("viewer html", "viewer_html"),
            ("triage", "triage_manifest"),
        ):
            value = artifacts.get(key)
            if value:
                print(f"  {label:10s} {value}")
    print(f"report: {outdir / 'review-report.json'}")
