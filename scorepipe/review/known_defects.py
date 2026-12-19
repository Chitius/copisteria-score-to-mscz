"""``known-defects.md``: the delivery's own list of what it knows is imperfect.

``review-report.json`` already holds every defect the run found -- unresolved claims, printed
noteheads the OMR never detected, inferred ties, trimmed durations, findings -- but it is a machine
document: a reviewer has to know which key to open and what the numbers mean.  The hand-off note is
written by the operator instead, and the parts a machine knows exactly (measure numbers, staff,
counts) get retyped and drop out.

This module renders that note from the report.  It is deliberately additive: nothing here decides
whether a run is ready; it only says, in one table, what a reviewer must look at.
"""

from __future__ import annotations

from pathlib import Path


def _cell(value) -> str:
    """One markdown table cell: no pipes, no line breaks."""
    text = str(value if value is not None else "").replace("|", "/").replace("\n", " ")
    return text.strip() or "-"


def _claim_key(item: dict) -> tuple:
    """Identity of one unresolved claim (the same bar can be open on two pages)."""
    return (item.get("page"), item.get("measure"), str(item.get("reason") or item.get("note") or ""))


#: A correction's ``evidence`` is a paragraph -- a retyped bar argues from its crops -- so the
#: table keeps the gist plus a pointer, not the whole argument.
_EVIDENCE_LIMIT = 160


def _short(value, limit: int = _EVIDENCE_LIMIT) -> str:
    """One line of evidence, clipped on a word boundary with an ellipsis."""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text or "-"
    clipped = text[:limit].rsplit(" ", 1)[0] or text[:limit]
    return clipped + " …"


def _rows(report: dict) -> list[tuple[str, str, str, str]]:
    """``(measure, kind, detail, where)`` for every defect the report records."""
    rows: list[tuple[str, str, str, str]] = []
    accepted_keys = {
        _claim_key(item)
        for item in report.get("accepted_unresolved") or []
        if isinstance(item, dict)
    }

    for item in report.get("unresolved") or []:
        if not isinstance(item, dict) or _claim_key(item) in accepted_keys:
            continue
        rows.append(
            (
                f"m{item.get('measure')}" if item.get("measure") else f"p{item.get('page', '?')}",
                "unresolved",
                item.get("reason") or item.get("note") or "",
                "review-report.json › unresolved",
            )
        )

    for item in report.get("accepted_unresolved") or []:
        if not isinstance(item, dict):
            continue
        reason = item.get("accepted_reason") or "reviewed and left as printed"
        rows.append(
            (
                f"m{item.get('measure')}" if item.get("measure") else f"p{item.get('page', '?')}",
                "unresolved (accepted)",
                f"{item.get('reason') or item.get('note') or ''} -- reviewer: {reason}",
                "review-report.json › accepted_unresolved",
            )
        )

    loss = report.get("content_loss") or {}
    for measure in loss.get("measures") or []:
        rows.append(
            (
                f"m{measure}",
                "trimmed duration",
                "the delivered .mscz trims an overfull voice; the untruncated music is in semantic/",
                "review-report.json › content_loss",
            )
        )

    # Accepted corrections are not defects of the OMR reading -- they are the places where a human
    # replaced it.  A hand-off note that lists what the *scan* got wrong, but not what the
    # *delivery* rewrote, invites the next reader to trust a bar nobody read: the retyped bar was
    # explained in a paragraph someone had to remember to write, and a regenerated
    # known-defects.md silently dropped it.
    for item in report.get("corrections") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "pitch").strip() or "pitch"
        staff = item.get("staff")
        scope = f"{kind} staff {staff}" if staff else kind
        rows.append(
            (
                f"m{item.get('measure')}" if item.get("measure") else f"p{item.get('page', '?')}",
                "hand-correction",
                f"{scope}: {_short(item.get('evidence'))}",
                "review-report.json › corrections",
            )
        )

    noteheads = report.get("notehead_audit") or {}
    detail = noteheads.get("detail") or {}
    for entry in detail.get("unmatched") or []:
        if not isinstance(entry, dict):
            continue
        pitch = entry.get("pitch")
        staff = entry.get("staff")
        rows.append(
            (
                f"m{entry.get('measure')}" if entry.get("measure") else f"p{entry.get('page', '?')}",
                "printed notehead not detected",
                f"{entry.get('codepoints', ['?'])[0]}"
                + (f" {pitch}" if pitch else "")
                + (f" staff {staff}" if staff else "")
                + (" (staff ambiguous)" if entry.get("staff_ambiguous") else ""),
                "review-report.json › notehead_audit",
            )
        )

    ties = report.get("inferred_ties") or {}
    if ties.get("count"):
        measures = ", ".join(f"m{measure}" for measure in ties.get("measures") or [])
        rows.append(
            (
                measures or "-",
                "inferred tie(s)",
                f"{ties['count']} chord-member tie(s) were guessed from another pitched tie; "
                "check the source",
                "review-report.json › inferred_ties",
            )
        )

    for finding in report.get("findings") or []:
        rows.append(("-", "finding", str(finding), "review-report.json › findings"))

    return rows


def _source_name(report: dict) -> str:
    """The source file's own name.

    ``review-report.json`` keeps the source as a path in some runs and as ``{path, sha256}`` in
    others (a hashed envelope); rendering the dict puts a hash in the title, so both shapes are read.
    """
    source = report.get("source_pdf")
    if isinstance(source, dict):
        source = source.get("path") or source.get("name")
    text = str(source or "score.pdf").replace("\\", "/")
    return text.rsplit("/", 1)[-1] or "score.pdf"


def build_known_defects(report: dict) -> str:
    """Render the defect table of one review report as markdown."""
    source = _source_name(report)
    rows = _rows(report)
    accepted = report.get("accepted_findings") or []
    overrides = report.get("overrides") or []

    lines = [
        f"# Known defects — {source}",
        "",
        f"- ready: {report.get('ready')}",
        f"- interim: {report.get('interim')}",
        f"- reviewed verifier codes: {', '.join(report.get('reviewed_verifier_codes') or []) or 'none'}",
        f"- accepted verifier findings: {len(accepted)}",
        f"- accepted unresolved claims: {len(report.get('accepted_unresolved') or [])}",
        f"- hand corrections applied: {len(report.get('corrections') or [])}",
        f"- overrides: {'; '.join(str(item) for item in overrides) or 'none'}",
        "",
    ]
    if report.get("blockers"):
        lines.append("## Blockers")
        lines.extend(f"- {blocker}" for blocker in report["blockers"])
        lines.append("")

    if not rows:
        lines.append("No defect is recorded: unresolved claims, content loss, undetected printed")
        lines.append("noteheads, inferred ties and findings are all empty.")
        return "\n".join(lines) + "\n"

    lines.append("| # | Measure | Kind | Detail | Where |")
    lines.append("|---|---|---|---|---|")
    for index, (measure, kind, detail, where) in enumerate(rows, start=1):
        lines.append(
            f"| {index} | {_cell(measure)} | {_cell(kind)} | {_cell(detail)} | {_cell(where)} |"
        )
    lines.append("")
    lines.append(
        "These are review prompts, not guesses: nothing above was fixed with an invented pitch, "
        "duration or bracket."
    )
    return "\n".join(lines) + "\n"


def write_known_defects(report: dict, path) -> Path:
    """Write the markdown to ``path`` and return it."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(build_known_defects(report), encoding="utf-8")
    return target
