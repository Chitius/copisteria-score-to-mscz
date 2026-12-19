"""Top-level orchestration for the delivery review loop."""

from __future__ import annotations

from pathlib import Path

from .. import __version__
from ..loader import load_pages, load_part_map
from ..notation_patches import score_map
from ..notation_probe import count_mscz_elements
from ..review_excerpt import check_source_hashes, sha256_file
from .known_defects import write_known_defects
from .helpers import (
    ReviewHooks,
    _timing_report,
    _truncation_performed,
    _write,
    collect_accepted_verifiers,
    content_loss_summary,
    forced_truncated_voices,
    measure_label,
)
from .stages import (
    prepare_facts_and_gates,
    run_forced_truncation,
    run_mechanical_baseline,
    run_proof_sheets,
    run_reviewed_pipeline,
)


def _paginate_delivery(
    *,
    report: dict,
    args,
    outdir: Path,
    page_dir: Path,
    musescore: str | None,
    hooks: ReviewHooks,
    root: Path,
) -> None:
    """Turn the delivered ``.mscz`` into one whose page breaks match the scan's pages.

    Opt-in and off by default, and normally it should stay off: page-for-page agreement is a
    review-material concern, the proof sheets and the viewer already paginate their own render copy
    (:func:`scorepipe.proof_sheet.render.prepare_paginated_mscz` strips the breaks again and
    reapplies them), and the hard ``LayoutBreak`` elements it writes into the delivered file fight
    every later re-layout.  Only run it when the user explicitly asked for a delivered
    ``.mscz``/``.pdf`` that turns pages like the printed edition.

    Forcing the print's page lengths only works when this score's staff size and spacing fit the
    same amount of music per page.  When they do not, the forced breaks add pages instead of
    removing them, so the delivery keeps MuseScore's own pagination and the mismatch is reported;
    an operator who wants the print's page turns must re-engrave with a fitted page style first.
    """
    mscz = report["artifacts"].get("mscz")
    if not mscz or not Path(mscz).is_file():
        report["findings"].append("page breaks from the scan were requested but there is no delivered .mscz")
        return
    from ..page_breaks import apply_scan_page_breaks

    mscz_path = Path(mscz)
    backup = mscz_path.with_name("score.unpaginated.mscz")
    backup.write_bytes(mscz_path.read_bytes())
    target = mscz_path.with_name("score.paginated.mscz")
    try:
        info = apply_scan_page_breaks(mscz_path, page_dir, target)
    except (ValueError, RuntimeError) as exc:
        backup.unlink(missing_ok=True)
        report["ready"] = False
        report["blockers"].append(f"page breaks from the scan: {exc}")
        return
    target.replace(mscz_path)
    report["page_breaks"] = {"source": "scan", "path": str(mscz_path), "applied": False, **info}
    if getattr(args, "no_pdf", False):
        report["page_breaks"]["applied"] = True
        backup.unlink(missing_ok=True)
        return
    if not musescore:
        report["page_breaks"]["applied"] = True
        backup.unlink(missing_ok=True)
        report["findings"].append(
            "page breaks from the scan were applied, but no MuseScore is available to redraw score.pdf"
        )
        return
    pdf_out = Path(mscz_path).with_name("score.pdf")
    exit_code = hooks.run([musescore, "-f", "-o", str(pdf_out), str(mscz_path)], root)
    if exit_code != 0 or not pdf_out.is_file() or pdf_out.stat().st_size == 0:
        backup.unlink(missing_ok=True)
        report["ready"] = False
        report["blockers"].append(
            f"page breaks from the scan: renderer exited {exit_code} without a non-empty score.pdf"
        )
        return
    report["render_exit"] = 0
    report["artifacts"]["pdf"] = str(pdf_out)
    rendered_pages = hooks.pdf_pages(pdf_out)
    report["page_breaks"]["rendered_pages"] = rendered_pages
    if (
        rendered_pages is not None
        and rendered_pages != info["pages"]
        and getattr(args, "fit_pages", False)
        and musescore
    ):
        rendered_pages = _fit_page_style(
            report=report,
            args=args,
            mscz=mscz_path,
            pdf_out=pdf_out,
            target_pages=info["pages"],
            rendered_pages=rendered_pages,
            musescore=musescore,
            hooks=hooks,
            root=root,
        )
        report["page_breaks"]["rendered_pages"] = rendered_pages
    if rendered_pages is not None and rendered_pages != info["pages"]:
        # The forced breaks did not reproduce the print; keep the layout MuseScore produced and
        # redraw score.pdf, because the paginated one described a file that is no longer shipped.
        backup.replace(mscz_path)
        exit_code = hooks.run([musescore, "-f", "-o", str(pdf_out), str(mscz_path)], root)
        if exit_code != 0 or not pdf_out.is_file() or pdf_out.stat().st_size == 0:
            report["ready"] = False
            report["blockers"].append(
                "page breaks from the scan: the renderer exited "
                f"{exit_code} without a non-empty score.pdf after the unpaginated layout was restored"
            )
            return
        rendered_pages = hooks.pdf_pages(pdf_out)
        report["page_breaks"]["rendered_pages"] = rendered_pages
        report["findings"].append(
            f"the scan's page lengths need {info['pages']} page(s) but this score's own layout "
            f"takes {rendered_pages}, so the delivered .mscz keeps MuseScore's pagination; the "
            "review sheets still follow the scan"
        )
    else:
        backup.unlink(missing_ok=True)
        report["page_breaks"]["applied"] = True
        if rendered_pages is not None:
            report["findings"].append(
                f"score.pdf turns its {info['pages']} page(s) like the printed edition "
                f"({', '.join(str(count) for count in info['page_counts'])} measures per page)"
            )
    try:
        report["rendered_after"] = hooks.render_pages(pdf_out, outdir / "rendered")
        report["artifacts"]["rendered"] = str(outdir / "rendered")
    except RuntimeError as exc:
        report["ready"] = False
        report["blockers"].append(f"page breaks from the scan: rendered pages failed: {exc}")


def _fit_page_style(
    *,
    report: dict,
    args,
    mscz: Path,
    pdf_out: Path,
    target_pages: int,
    rendered_pages: int,
    musescore: str,
    hooks,
    root: Path,
) -> int:
    """Shrink the page style until the scan's page lengths fit; return the page count reached.

    ``--page-breaks-from-scan`` alone can ask one page to hold more music than the score's staff
    size allows, and the only way to know is to render: the loop re-renders with a smaller style
    until the count matches or the style reaches its floor.  What it did is recorded, because a
    fitted delivery is denser than the printed edition even when it turns pages the same way.
    """
    from ..page_breaks import fit_to_pages

    candidate = mscz.with_name("score.fit.mscz")

    def render(path: Path) -> int:
        exit_code = hooks.run([musescore, "-f", "-o", str(pdf_out), str(path)], root)
        if exit_code != 0 or not Path(pdf_out).is_file():
            raise RuntimeError(f"the renderer exited {exit_code} while fitting the page style")
        return hooks.pdf_pages(pdf_out) or 0

    try:
        result = fit_to_pages(mscz, target_pages, render, out_path=candidate)
    except (OSError, RuntimeError, ValueError) as exc:
        report["findings"].append(f"page style fit stopped: {exc}")
        return rendered_pages
    report["page_breaks"]["fit"] = result
    if not result["fitted"]:
        report["findings"].append(f"page style fit: {result.get('reason')}")
        return rendered_pages
    candidate.replace(mscz)
    first = result["attempts"][0]["spatium"]
    report["findings"].append(
        f"page style scaled to {result['spatium']:.3f} mm (from {first:.3f}) so the scan's page "
        "lengths fit; the engraving is denser than the printed edition"
    )
    return result["pages"]


def resolve_page_sources(page_dir: Path, facts_dir: Path | None = None) -> dict:
    """The page images, per-page MusicXML and detection cache this review run can see.

    ``review.py`` is given the per-page OMR MusicXML directory; the rasters and the detection
    caches sit beside it (``<work>/pages``) and every audit that reads pixels needs them.  The two
    lookups were written twice, inline, and the answer was never recorded, so a later
    ``page_probe.py --run <delivery>`` had to guess -- and without the detections its barline cells
    fall back to ink and over-split a dense page.  Resolving them in one place lets the run both
    use and record them.
    """
    from ..bbox_probe import discover_detection_paths, discover_page_images

    page_xml_dir = page_dir if page_dir.is_dir() and any(page_dir.glob("*.musicxml")) else None
    images_dir = next(
        (
            candidate
            for candidate in (facts_dir, page_dir.parent / "pages", page_dir)
            if candidate is not None and candidate.is_dir() and discover_page_images(candidate)
        ),
        None,
    )
    dets_dir = next(
        (
            candidate
            for candidate in (page_dir.parent / "pages", page_dir)
            if candidate.is_dir() and discover_detection_paths(candidate)
        ),
        None,
    )
    return {
        "page_xml_dir": page_xml_dir,
        "images_dir": images_dir,
        "dets_dir": dets_dir,
    }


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
            notices.append(
                "patch hash notice: the declared MusicXML hash differs from the mechanical "
                "baseline (the comparison tree with no facts or patches). This is informational "
                "when the patch was accepted against a facts- or credit-injected draft; the "
                f"reviewed run still applies it by note anchors. {hash_err}"
            )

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
        "accepted_unresolved": gated.get("accepted_unresolved") or [],
        "unresolved_remaining": gated.get("unresolved_remaining") or [],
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
    preset = getattr(args, "preset", None)
    if preset:
        # A fast iteration run must never be mistaken for a final delivery: name the preset next to
        # ``ready``/``interim`` (``--dev`` also leaves the forced tree in ``artifacts_missing``).
        report["preset"] = preset
        if preset == "dev":
            report["findings"].append(
                "dev preset: iteration run only (mechanical baseline reused when possible; "
                "forced-truncation tree, proof sheets and confidence map skipped)"
            )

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
    if getattr(args, "page_breaks_from_scan", False):
        _paginate_delivery(
            report=report,
            args=args,
            outdir=outdir,
            page_dir=page_dir,
            musescore=musescore,
            hooks=hooks,
            root=root,
        )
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
            and _truncation_performed(
                forced.get("operations") or [], forced_truncated_voices(forced)
            )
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
        report["musescore_version"] = _musescore_version(delivered_mscz)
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
    key_audit = _key_audit(report, args)
    if key_audit is not None:
        report["key_audit"] = key_audit
        if key_audit.get("available") and key_audit.get("count"):
            advisories.extend(key_audit["notes"])
            report["findings"].append(
                f"key audit: {key_audit['count']} printed key-signature glyph(s) do not fit the key "
                "of the measure they sit in -- a key signature is printed at a system start and "
                "where the key changes, so these are probably a chord's accidentals read as a key "
                "signature (advisory; confirm with page_probe.py crop, the audit never changes a pitch)"
            )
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

    known_defects = write_known_defects(report, outdir / "known-defects.md")
    report["artifacts"]["known_defects"] = str(known_defects)
    _write(outdir / "review-report.json", report)

    _write(
        outdir / "delivery.json",
        {
            "reviewed": True,
            "tool_version": __version__,
            "ready": report["ready"],
            "interim": report.get("interim"),
            "preset": report.get("preset"),
            "source_pdf": report.get("source_pdf"),
            "page_sources": {
                key: str(value)
                for key, value in resolve_page_sources(page_dir, facts_dir).items()
                if value is not None
            },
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
            "musescore_version": report.get("musescore_version"),
            "key_audit": report.get("key_audit"),
            "notehead_audit": report.get("notehead_audit"),
            "inferred_ties": report.get("inferred_ties") or {},
            "accepted_verifier_specs": report.get("accepted_verifier_specs") or [],
            "accepted_findings": report.get("accepted_findings") or [],
            "accepted_unresolved": report.get("accepted_unresolved") or [],
            "unresolved_remaining": report.get("unresolved_remaining") or [],
            "blockers": report.get("blockers") or [],
            "findings": report.get("findings") or [],
            "notices": report.get("notices") or [],
        },
    )
    if getattr(args, "brief", False):
        _print_brief_summary(report, outdir)
    else:
        _print_ready_state(report)
        _print_findings(report)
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
        operations = inferred_ties.get("operations") or []
        if operations:
            # One line, not one per operation: on a dense score this list is 19 entries and the
            # full anchors are in review-report.json where a reviewer can act on them.
            measures = ", ".join(f"m{measure}" for measure in inferred_ties.get("measures") or [])
            print(
                f"inferred ties: {len(operations)} chord-member tie(s) guessed from another pitched "
                f"tie ({measures}); verify the stop notes -- details in review-report.json"
            )
        for retraction in inferred_ties.get("retractions") or []:
            print(f"inferred tie retraction: {retraction}")
        if report["ready"]:
            print(_gate_line(report))
            print("delivery (open these):")
            for label, key in (
                ("musicxml", "musicxml"),
                ("mscz", "mscz"),
                ("score pdf", "pdf"),
                ("sheet pdf", "sheets_pdf"),
                ("viewer html", "viewer_html"),
                ("triage", "triage_manifest"),
                ("known defects", "known_defects"),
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
        from ..triage import build_triage_packets, collect_flagged_measures

        flagged, _ = collect_flagged_measures(
            report_path=report_path if report_path.is_file() else None,
            sheets_dir=sheets_dir if sheets_dir.is_dir() else None,
            include_yellow=False,
        )
        if not flagged:
            return {"flagged_count": 0, "manifest": None}

        sources = resolve_page_sources(page_dir, facts_dir)
        pages_dir = sources["images_dir"]
        dets_dir = sources["dets_dir"]
        render_dir = sheets_dir / "_render" / "_score"
        triage_dir = outdir / "review" / "triage"
        triage_rescan = bool(getattr(args, "triage_rescan", False))
        manifest = build_triage_packets(
            musicxml,
            triage_dir,
            pages_dir=pages_dir,
            musicxml_dir=sources["page_xml_dir"],
            dets_dir=dets_dir,
            sheets_dir=sheets_dir if sheets_dir.is_dir() else None,
            render_dir=render_dir if render_dir.is_dir() else None,
            report_path=report_path if report_path.is_file() else None,
            include_yellow=False,
            printed_offset=int((report.get("numbering") or {}).get("printed_offset") or 0),
            rescan=triage_rescan,
            omr_python=getattr(args, "omr_python", None),
            repo=getattr(args, "repo", None),
            detector=getattr(args, "detector", "28m"),
            device=getattr(args, "device", None),
        )
        manifest_path = triage_dir / "manifest.json"
        print(
            f"triage:        {manifest['flagged_count']}/{manifest['total_measures']} "
            f"flagged ({manifest['flagged_ratio'] * 100:.1f}%) -> {manifest_path}"
        )
        rescan_summary = manifest.get("rescan")
        if isinstance(rescan_summary, dict):
            disagreements = rescan_summary.get("disagreement_measures") or []
            if disagreements:
                bars = ", ".join(f"m{m}" for m in disagreements)
                print(
                    f"triage rescan: {len(disagreements)} measure(s) with OMR view disagreement ({bars})"
                )
        summary = {
            "dir": str(triage_dir),
            "manifest": str(manifest_path),
            "flagged_count": manifest["flagged_count"],
            "total_measures": manifest["total_measures"],
            "flagged_ratio": manifest["flagged_ratio"],
        }
        if rescan_summary is not None:
            summary["rescan"] = rescan_summary
        return summary
    except Exception as error:  # noqa: BLE001 - optional reading aid must never block delivery
        return {"available": False, "reason": str(error)}


def _notehead_audit(report: dict, args) -> dict | None:
    """Count the printed noteheads of a vector PDF and compare them with the score's notes.

    Read-only and advisory: it answers "does the transcription have the right number of notes",
    which no verifier can see, and it is cheap.  A scan, or a font whose noteheads are drawn as
    curves rather than codepoints, reports ``available: false`` with
    the reason instead of a false alarm.
    """
    source = (report.get("source_pdf") or {}).get("path")
    musicxml = (report.get("artifacts") or {}).get("musicxml")
    if getattr(args, "no_notehead_audit", False) or not source or not musicxml:
        return None
    try:
        from ..notehead_audit import audit_pdf_noteheads

        page_dir = Path(getattr(args, "pages", ""))
        dets_dir = resolve_page_sources(page_dir)["dets_dir"]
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


def _musescore_version(mscz) -> str | None:
    """The MuseScore build that wrote a delivered ``.mscz``, from its ``<programVersion>``.

    The layout, the text styles and several import quirks in this project are pinned to specific
    MuseScore releases, so a delivery has to say which one rendered it.  The value is already in
    the archive (no subprocess): MuseScore writes it when it imports the MusicXML.
    """
    if not mscz or not Path(mscz).is_file():
        return None
    try:
        from ..core.mscz import MsczArchive

        root = MsczArchive.open(mscz).document.root
    except Exception:  # noqa: BLE001 - provenance only: a stub or damaged archive must not fail a run
        return None
    version = (root.findtext("programVersion") or "").strip()
    return version or None


def _key_audit(report: dict, args) -> dict | None:
    """Printed key-signature glyphs versus the key each measure is in (read-only, advisory).

    A key signature is printed at a system start and where the key changes; a ``keySig_*``
    detection anywhere else is a chord's accidentals read as a key, which drops those accidentals
    and leaves the bar sounding one key off while every verifier stays clean.  The audit names the
    bars so a reviewer can check them on the page; it never proposes a pitch change.
    """
    if getattr(args, "no_key_audit", False):
        return None
    musicxml = (report.get("artifacts") or {}).get("musicxml")
    page_dir = Path(getattr(args, "pages", ""))
    if not musicxml or not Path(musicxml).is_file() or not page_dir.is_dir():
        return None
    sources = resolve_page_sources(page_dir)
    images_dir = sources.get("images_dir")
    dets_dir = sources.get("dets_dir")
    page_xml_dir = sources.get("page_xml_dir")
    if not (images_dir and dets_dir and page_xml_dir):
        return {
            "available": False,
            "reason": "page images, detection caches or per-page MusicXML are not next to --pages",
        }
    try:
        from ..bbox_probe import (
            discover_detection_image_sizes,
            discover_detection_paths,
            discover_page_images,
        )
        from ..key_audit import audit_layout, detections_in_page_space, score_key_changes
        from ..page_layout import build_layout, page_measure_ranges

        changes = score_key_changes(musicxml)
        pages = discover_page_images(images_dir)
        detections = discover_detection_paths(dets_dir)
        sizes = discover_detection_image_sizes(dets_dir)
        ranges = page_measure_ranges(page_xml_dir)
        page_reports = []
        for page, image in sorted(pages.items()):
            if page not in detections or page not in sizes:
                continue
            layout = build_layout(
                image,
                page=page,
                dets_dir=dets_dir,
                musicxml_dir=page_xml_dir,
                ranges=ranges,
            )
            page_reports.append(
                audit_layout(
                    layout,
                    detections_in_page_space(detections[page], layout["width_px"], sizes[page][0]),
                    changes,
                    page=page,
                )
            )
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        return {"available": False, "reason": str(error)}
    notes: list[str] = []
    for page_report in page_reports:
        for finding in page_report["findings"]:
            where = f"m{finding['measure']}" if finding["measure"] else "outside the measure cells"
            notes.append(
                f"key-audit p{page_report['page']} {where} {finding['kind']}: {finding['detail']}"
            )
    return {
        "available": True,
        "pages": page_reports,
        "notes": notes,
        "count": len(notes),
        "key_changes": changes,
    }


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


def _gate_line(report: dict) -> str:
    """Name the tree the acceptance verdict applies to, in one line.

    ``review ready: True`` next to a ``forced truncation: 3 operations`` line leaves the reader to
    work out which files the verdict is about: the root ``.mscz`` is either the reviewed copy or
    the trimmed display copy promoted over it, and that changes what "the delivered score" means.
    """
    forced = report.get("forced_truncation") or {}
    status = str(forced.get("status") or "").strip()
    if status == "applied":
        return (
            "gate: delivered .mscz is the forced-truncation copy; the untruncated music is the "
            "root score.musicxml"
        )
    if not forced:
        return "gate: delivered .mscz is the reviewed tree (no forced-truncation tree was built)"
    return (
        f"gate: delivered .mscz is the reviewed tree "
        f"(forced truncation: {status or 'unknown'})"
    )


def _print_ready_state(report: dict) -> None:
    """Print the readiness line plus the interim override that qualifies it.

    ``interim`` is what tells a reader that an override (an unresolved claim, an accepted
    correction) was needed; ``review ready: True`` alone reads as a complete edition.
    """
    print(f"review ready: {report['ready']}")
    overrides = report.get("overrides") or []
    accepted = report.get("accepted_unresolved") or []
    if report.get("interim") or overrides or accepted:
        suffix = ""
        if overrides:
            suffix = "  overrides: " + "; ".join(str(item) for item in overrides)
        if accepted:
            suffix += f"  accepted: {len(accepted)} unresolved claim(s)"
        print(f"state: interim={bool(report.get('interim'))}{suffix}")


def _print_findings(report: dict, *, limit: int = 6) -> None:
    """Print the report's ``findings``, because they only in the JSON file are easy to miss.

    ``findings`` carries the prompts a reviewer must act on (a pagination mismatch, a printed
    notehead count gap, a truncated source); the console used to print every other summary line
    and leave these in ``review-report.json``.
    """
    findings = [str(item) for item in (report.get("findings") or [])]
    if not findings:
        return
    print(f"findings ({len(findings)}):")
    for item in findings[:limit]:
        print(f"  - {item}")
    if len(findings) > limit:
        print(f"  ... {len(findings) - limit} more in review-report.json")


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
    preset = report.get("preset")
    if preset:
        print(
            f"preset: {preset}"
            + (" (iteration run, not a final delivery)" if preset == "dev" else "")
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
    page_breaks = report.get("page_breaks")
    if isinstance(page_breaks, dict):
        rendered = page_breaks.get("rendered_pages")
        print(
            f"page_breaks: {page_breaks.get('pages')} page(s) from the scan "
            f"({page_breaks.get('measures')} measure(s))"
            + (f", rendered {rendered}" if rendered is not None else "")
        )
    print(f"content_loss: {loss_str}")
    print(f"delivered: {_format_elements(report.get('delivered_elements'))}")
    print(
        f"inferred_ties: {ties.get('count', 0)} (retractions={len(ties.get('retractions') or [])})  "
        f"advisories: {len(advisories)}"
    )
    note = _exit_note(report)
    if note:
        print(f"exit note: {note}")
    _print_findings(report, limit=3)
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
            ("known defects", "known_defects"),
        ):
            value = artifacts.get(key)
            if value:
                print(f"  {label:10s} {value}")
    print(f"report: {outdir / 'review-report.json'}")
