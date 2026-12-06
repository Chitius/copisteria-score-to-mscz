"""Low-level process, PDF, config, timing, and confidence-map helpers for delivery review."""

from __future__ import annotations

import json
import re
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..core.env import default_env_file, load_env
from ..core.invariants import LENGTH_CODES
from ..core.process import (
    ENV_PROBE_TIMEOUT,
    POPPLER_TIMEOUT,
    ascii_safe_path,
    budget_for,
    command_label,
    run_tool,
)
from ..copisteria import pdf_page_count
from ..loader import page_sort_key
from ..mscz_export import find_musescore
from ..review_excerpt import sha256_file


def _run(command: list[str], cwd: Path) -> int:
    """Run one child of the review loop; its exit code is the result, never an exception.

    Three kinds of process pass through here -- ``scorepipe.cli``, MuseScore and
    ``review_sheet.py`` -- and each gets the budget :func:`scorepipe.core.process.budget_for`
    documents for it.  A timeout or an unstartable binary is still a failed run of this
    *stage*, not of the review, so it is raised as the ``RuntimeError`` the callers already
    turn into a blocker.
    """
    print("+ " + " ".join(str(part) for part in command))
    completed = run_tool(
        [str(part) for part in command],
        timeout=budget_for(command, default=ENV_PROBE_TIMEOUT),
        what=command_label(command),
        cwd=cwd,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    if output.strip():
        print(output.rstrip())
    return completed.returncode


def _pdf_pages(pdf: Path) -> int | None:
    """PDF page count, or ``None`` when poppler cannot tell us (advisory, never a gate).

    The pdfinfo parsing lives in :func:`scorepipe.copisteria.pdf_page_count`; this wrapper only
    turns its "install poppler" ``RuntimeError`` into the missing answer the review loops expect,
    so a workstation without poppler degrades to "page coverage unknown" instead of aborting.
    """
    try:
        return pdf_page_count(pdf)
    except RuntimeError:
        return None


def _parts(facts_dir: Path) -> list[Path]:
    return sorted(facts_dir.glob("agent-page*.json"))


def _render_pages(pdf: Path, outdir: Path) -> int:
    binary = shutil.which("pdftoppm")
    if not binary:
        raise RuntimeError("pdftoppm not found")
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("source-*.png"):
        old.unlink()
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool(
            [binary, "-png", "-r", "150", str(safe_pdf), str(outdir / "source")],
            timeout=POPPLER_TIMEOUT,
            what="pdftoppm",
        )
    if completed.returncode != 0:
        raise RuntimeError(f"pdftoppm failed: {(completed.stderr or '').strip()[:400]}")
    return len(list(outdir.glob("source-*.png")))


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _default_env_file(root: Path) -> Path | None:
    """``env.local.json`` beside the caller, else beside the repository (``scorepipe.core.env``)."""
    return default_env_file(root)


def _load_config(path: str | Path | None) -> dict:
    """Read an env file through the shared contract (missing/unreadable means "no defaults")."""
    return load_env(path)


def _timing(report_path: Path) -> dict:
    """Extract measure-length findings from a scorepipe report.

    A forced-truncation report lists the *delivered* (truncated) tree in ``verifier`` and the
    untruncated MusicXML in ``source_verifier``; both layers are real findable length defects, so
    the timing comparison reads both (otherwise the semantic master's overfull bar would look
    "resolved" only because the mscx copy was trimmed).
    """
    if not report_path.is_file():
        return {"count": 0, "violations": []}
    data = json.loads(report_path.read_text(encoding="utf-8"))
    violations = [
        {"measure": violation.get("measure"), "detail": violation.get("detail")}
        for violation in [
            *(data.get("verifier") or []),
            *(data.get("source_verifier") or []),
        ]
        if violation.get("code") in LENGTH_CODES
    ]
    return {"count": len(violations), "violations": violations}


def _timing_report(baseline: dict | None, reviewed: dict | None) -> dict:
    """Compare measure-length findings; report non-comparability instead of faking deltas."""
    if baseline is None or reviewed is None:
        return {
            "available": False,
            "reason": (
                "timing deltas need both a mechanical baseline report and a reviewed report; "
                "a skipped or failed run is not an empty finding list"
            ),
            "baseline": baseline,
            "reviewed": reviewed,
            "introduced": [],
            "resolved": [],
        }
    before = baseline
    after = reviewed
    before_counts = Counter((item["measure"], item["detail"]) for item in before["violations"])
    after_counts = Counter((item["measure"], item["detail"]) for item in after["violations"])
    introduced = sorted((after_counts - before_counts).elements(), key=lambda item: (item[0], item[1]))
    resolved = sorted((before_counts - after_counts).elements(), key=lambda item: (item[0], item[1]))
    return {
        "available": True,
        "baseline": before,
        "reviewed": after,
        "introduced": [{"measure": measure, "detail": detail} for measure, detail in introduced],
        "resolved": [{"measure": measure, "detail": detail} for measure, detail in resolved],
    }


#: The display pass whose edits decide whether the trimmed copy is the delivery.
TRUNCATION_PASS = "truncate_overfull_mscx"


def _truncation_trace(report_path: Path) -> dict:
    """The truncation pass's notes and its own counters from one pipeline run report.

    ``notes`` are the human log, deferred/refused lines included.  ``counters`` carries how many
    voices were really trimmed: ``review`` decides whether the trimmed copy ships, and it used to
    decide that by matching the wording of those notes, so improving a message changed the decision.
    Old run reports have no counters; the caller falls back to the text for those.
    """
    if not report_path.is_file():
        return {"notes": [], "counters": {}}
    data = json.loads(report_path.read_text(encoding="utf-8"))
    notes: list[str] = []
    counters: dict[str, int] = {}
    for entry in data.get("trace") or []:
        if entry.get("pass") != TRUNCATION_PASS:
            continue
        notes.extend(entry.get("notes") or [])
        for name, value in (entry.get("counters") or {}).items():
            if isinstance(value, int) and not isinstance(value, bool):
                counters[name] = counters.get(name, 0) + value
    return {"notes": notes, "counters": counters}


def _tie_audit_key(text: str) -> tuple | None:
    patterns = (
        r"^INFERRED-TIE part=(\S+) staff=(\S+) pitch=(\S+) "
        r"start=m(\d+)b(\S+) end=m(\d+)b(\S+)",
        r"^retracted tie part=(\S+) staff=(\S+) pitch=(\S+) "
        r"m(\d+)b(\S+)-m(\d+)b(\S+)$",
    )
    for pattern in patterns:
        match = re.match(pattern, text)
        if match:
            part, staff, pitch, start_measure, start_beat, end_measure, end_beat = match.groups()
            try:
                return (
                    part,
                    staff,
                    pitch,
                    int(start_measure),
                    float(start_beat),
                    int(end_measure),
                    float(end_beat),
                )
            except ValueError:
                return None
    return None


def _same_tie_audit_key(left: tuple | None, right: tuple | None) -> bool:
    if left is None or right is None:
        return False
    return (
        left[:4] == right[:4]
        and left[5] == right[5]
        and abs(left[4] - right[4]) <= 1e-3
        and abs(left[6] - right[6]) <= 1e-3
    )


def _inferred_tie_summary(report_path: Path) -> dict:
    """Audit chord-member ties guessed by page restoration and any accepted retractions."""
    if not report_path.is_file():
        return {"count": 0, "measures": [], "operations": [], "retractions": []}
    data = json.loads(report_path.read_text(encoding="utf-8"))
    operations = [
        note
        for entry in data.get("trace") or []
        if entry.get("pass") == "restore_page_ties"
        for note in entry.get("notes") or []
        if note.startswith("INFERRED-TIE")
    ]
    retractions = [
        note
        for entry in data.get("analysis") or []
        if entry.get("pass") == "notation_patches"
        for note in entry.get("notes") or []
        if note.startswith("retracted tie ")
    ]
    inferred_keys = [
        key for operation in operations if (key := _tie_audit_key(operation)) is not None
    ]
    retractions = [
        note
        for note in retractions
        if any(
            _same_tie_audit_key(key, _tie_audit_key(note)) for key in inferred_keys
        )
    ]
    measures = sorted(
        {
            int(match.group(1))
            for operation in operations
            for match in re.finditer(r"\bm(\d+)b", operation)
        }
    )
    return {
        "count": len(operations),
        "measures": measures,
        "operations": operations,
        "retractions": retractions,
    }


def _truncation_performed(operations: list[str], truncated: int | None = None) -> bool:
    """True when a voice was really trimmed, not only normalized.

    ``truncated`` is the pass's own counter (``counters["truncated_voices"]``), which wins: the
    notes are a message, and matching their wording made the delivery decision depend on it.  The
    text fallback keeps run reports written before the counters existed working.
    """
    if truncated is not None:
        return truncated > 0
    return bool(content_loss_summary({"operations": operations})["count"])


def forced_truncated_voices(forced: dict | None) -> int | None:
    """The ``truncated_voices`` counter of a forced tree, or ``None`` when the report predates it."""
    if not isinstance(forced, dict):
        return None
    value = (forced.get("counters") or {}).get("truncated_voices")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


_TRIM_OPERATION_RE = re.compile(r"^m(\d+) staff (\d+): ")


def content_loss_summary(forced: dict | None) -> dict:
    """What the editable copy removed or shortened so MuseScore can open the overfull bars.

    ``ready`` stays true when the forced-truncation tree verifies clean, but a clean verifier
    says nothing about what the trim took away: shortening a whole note to three beats deletes a
    beat of music.  Every operation of the same form ``_truncation_performed`` accepts as a real
    edit is listed here, grouped by measure, so the report, the delivery note and the brief
    summary can say it plainly instead of leaving it inside ``truncation-report.json``.

    The count comes from the pass's counter when the report carries one; the listed operations
    always come from the text, because they are what the reader needs to see.
    """
    operations = list((forced or {}).get("operations") or [])
    trims = [operation for operation in operations if _TRIM_OPERATION_RE.match(operation)]
    counted = ((forced or {}).get("counters") or {}).get("truncated_voices")
    count = counted if isinstance(counted, int) and not isinstance(counted, bool) else len(trims)
    measures = sorted({int(_TRIM_OPERATION_RE.match(operation).group(1)) for operation in trims})
    return {
        "count": count,
        "measures": measures,
        "operations": trims,
        "spanner_risks": [operation for operation in trims if "[spanner-risk:" in operation],
        "delivered_mscz_is_truncated": count > 0,
    }


def printed_measure_offset(numbering: dict | None) -> int:
    """``facts.numbering.printed_offset``: delivered measure = printed measure + offset."""
    if not isinstance(numbering, dict):
        return 0
    offset = numbering.get("printed_offset")
    if isinstance(offset, bool) or not isinstance(offset, int):
        return 0
    return offset


def measure_label(measure, numbering: dict | None = None) -> str:
    """``m133``; with a declared numbering offset also the number the print shows.

    A pickup bar the print does not number shifts every later bar by one, so a reader comparing
    the report with the printed page needs both numbers.  A bar whose printed number would be
    zero or negative (the pickup itself) keeps the delivered number alone.
    """
    if measure is None:
        return "m?"
    offset = printed_measure_offset(numbering)
    printed = measure - offset if isinstance(measure, int) else None
    if not offset or printed is None or printed < 1:
        return f"m{measure}"
    return f"m{measure} (print {printed})"


_WILDCARD_CHARS = ("*", "?", "[", "]")


def _reject_wildcards(value: str, context: str) -> None:
    if any(ch in value for ch in _WILDCARD_CHARS):
        raise ValueError(f"wildcard selectors are not allowed in {context}: {value!r}")


def parse_accepted_verifier_specs(raw_specs: list[str] | tuple[str, ...] | None) -> list[tuple[int, str]]:
    """Parse ``<measure>:<code>[,<measure>:<code>…]`` entries into ``(measure, code)`` pairs."""
    if not raw_specs:
        return []
    parsed: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    for raw in raw_specs:
        if raw is None:
            continue
        for token in str(raw).split(","):
            entry = token.strip()
            if not entry or ":" not in entry:
                raise ValueError(
                    f"invalid --accept-verifier entry {token!r}; expected <measure>:<code>"
                )
            _reject_wildcards(entry, "--accept-verifier")
            measure_part, code_part = entry.split(":", 1)
            measure_text = measure_part.strip()
            if measure_text[:1].lower() == "m":
                measure_text = measure_text[1:]
            try:
                measure = int(measure_text)
            except ValueError as exc:
                raise ValueError(
                    f"invalid measure in --accept-verifier entry {token!r}"
                ) from exc
            if measure < 1:
                raise ValueError(
                    f"measure must be >= 1 in --accept-verifier entry {token!r}"
                )
            code = code_part.strip()
            if not code:
                raise ValueError(
                    f"missing verifier code in --accept-verifier entry {token!r}"
                )
            key = (measure, code)
            if key not in seen:
                seen.add(key)
                parsed.append(key)
    return parsed


def load_accepted_verifier_file(
    path: str | Path,
) -> tuple[list[tuple[int, str]], dict[tuple[int, str], str]]:
    """Load explicit ``(measure, code)`` specs and optional per-entry reasons from JSON or text."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f"--accept-verifier-file not found: {file_path}")
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read --accept-verifier-file {file_path}: {exc}") from exc

    stripped = raw_text.lstrip()
    specs: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    reasons: dict[tuple[int, str], str] = {}

    def _add(key: tuple[int, str], reason: str | None) -> None:
        if key not in seen:
            seen.add(key)
            specs.append(key)
        if reason and key not in reasons:
            reasons[key] = reason

    if file_path.suffix.lower() == ".json" or stripped.startswith(("[", "{")):
        try:
            payload = json.loads(raw_text)
        except ValueError as exc:
            raise ValueError(f"invalid JSON in --accept-verifier-file {file_path}: {exc}") from exc
        default_reason: str | None = None
        if isinstance(payload, dict):
            if isinstance(payload.get("reason"), str) and payload["reason"].strip():
                default_reason = payload["reason"].strip()
            entries = payload.get("accepted")
            if entries is None:
                entries = payload.get("specs")
            if not isinstance(entries, list):
                raise ValueError(
                    f"--accept-verifier-file {file_path}: JSON object must have an 'accepted' or 'specs' array"
                )
        elif isinstance(payload, list):
            entries = payload
        else:
            raise ValueError(
                f"--accept-verifier-file {file_path}: JSON root must be an array or object"
            )
        for idx, item in enumerate(entries):
            if isinstance(item, str):
                for key in parse_accepted_verifier_specs([item]):
                    _add(key, default_reason)
                continue
            if not isinstance(item, dict):
                raise ValueError(
                    f"--accept-verifier-file {file_path}: entry {idx} must be a string or object"
                )
            measure_val = item.get("measure")
            if isinstance(measure_val, str):
                _reject_wildcards(measure_val, "--accept-verifier-file")
                m_text = measure_val.strip()
                if m_text[:1].lower() == "m":
                    m_text = m_text[1:]
                try:
                    measure = int(m_text)
                except ValueError as exc:
                    raise ValueError(
                        f"--accept-verifier-file {file_path}: invalid measure {measure_val!r} at entry {idx}"
                    ) from exc
            elif isinstance(measure_val, int) and not isinstance(measure_val, bool):
                measure = measure_val
            else:
                raise ValueError(
                    f"--accept-verifier-file {file_path}: missing integer measure at entry {idx}"
                )
            if measure < 1:
                raise ValueError(
                    f"--accept-verifier-file {file_path}: measure must be >= 1 at entry {idx}"
                )
            code_val = item.get("code")
            if not isinstance(code_val, str) or not code_val.strip():
                raise ValueError(
                    f"--accept-verifier-file {file_path}: missing code at entry {idx}"
                )
            code = code_val.strip()
            _reject_wildcards(code, "--accept-verifier-file")
            item_reason = item.get("reason")
            reason = (
                item_reason.strip()
                if isinstance(item_reason, str) and item_reason.strip()
                else default_reason
            )
            _add((measure, code), reason)
        return specs, reasons

    for line_no, line in enumerate(raw_text.splitlines(), start=1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        reason = None
        if "#" in text:
            left, right = text.split("#", 1)
            text = left.strip()
            if right.strip():
                reason = right.strip()
        if not text:
            continue
        try:
            line_specs = parse_accepted_verifier_specs([text])
        except ValueError as exc:
            raise ValueError(f"--accept-verifier-file {file_path}:{line_no}: {exc}") from exc
        for key in line_specs:
            _add(key, reason)
    return specs, reasons


def parse_accepted_unresolved_specs(
    raw_specs: list[str] | tuple[str, ...] | None,
) -> list[tuple[int, int | None]]:
    """Parse ``<measure>[:<page>]`` entries (``53``, ``m53``, ``53:2``) into ``(measure, page)``.

    A page is optional because most scores have one unresolved claim per measure; it is accepted
    because an unreadable bar that runs across a spread can be unresolved on two pages, and a
    reviewer who looked at one of them must not clear the other.
    """
    if not raw_specs:
        return []
    parsed: list[tuple[int, int | None]] = []
    seen: set[tuple[int, int | None]] = set()
    for raw in raw_specs:
        if raw is None:
            continue
        for token in str(raw).split(","):
            entry = token.strip()
            if not entry:
                continue
            _reject_wildcards(entry, "--accept-unresolved")
            measure_text, _, page_text = entry.partition(":")
            measure_text = measure_text.strip()
            if measure_text[:1].lower() == "m":
                measure_text = measure_text[1:]
            try:
                measure = int(measure_text)
            except ValueError as exc:
                raise ValueError(
                    f"invalid --accept-unresolved entry {token!r}; expected <measure>[:<page>]"
                ) from exc
            if measure < 1:
                raise ValueError(f"measure must be >= 1 in --accept-unresolved entry {token!r}")
            page: int | None = None
            if page_text.strip():
                try:
                    page = int(page_text.strip())
                except ValueError as exc:
                    raise ValueError(
                        f"invalid page in --accept-unresolved entry {token!r}"
                    ) from exc
                if page < 1:
                    raise ValueError(f"page must be >= 1 in --accept-unresolved entry {token!r}")
            key = (measure, page)
            if key not in seen:
                seen.add(key)
                parsed.append(key)
    return parsed


def _unresolved_key(claim: dict) -> tuple:
    """How one unresolved claim is told apart from another (same bar on two pages differs)."""
    return (
        claim.get("page"),
        claim.get("measure"),
        str(claim.get("reason") or claim.get("note") or ""),
    )


def resolve_accepted_unresolved(
    specs: list[tuple[int, int | None]] | None,
    claims: list[dict] | None,
    *,
    reason: str | None = None,
) -> tuple[list[dict], list[dict], list[str]]:
    """Split ``claims`` into ``(accepted, remaining, unmatched_specs)``.

    A spec names a measure (optionally a page).  An accepted claim keeps its evidence and gains
    ``accepted_reason``: what a reviewer looked at is part of the delivery's audit trail, not a
    deletion of the finding.  A spec that matches nothing is returned instead of being ignored --
    accepting ``m63`` on a score whose open claim is ``m53`` is a typo, and a silent no-op would
    read as "accepted".
    """
    claims = [claim for claim in (claims or []) if isinstance(claim, dict)]
    accepted_keys: set[tuple] = set()
    accepted: list[dict] = []
    unmatched: list[str] = []
    for measure, page in specs or []:
        matched = [
            claim
            for claim in claims
            if claim.get("measure") == measure and (page is None or claim.get("page") == page)
        ]
        if not matched:
            unmatched.append(f"{measure}:{page}" if page else str(measure))
            continue
        for claim in matched:
            key = _unresolved_key(claim)
            if key in accepted_keys:
                continue
            accepted_keys.add(key)
            entry = dict(claim)
            if reason:
                entry["accepted_reason"] = reason
            accepted.append(entry)
    remaining = [claim for claim in claims if _unresolved_key(claim) not in accepted_keys]
    return accepted, remaining, unmatched


def collect_accepted_verifiers(
    raw_specs: list[str] | tuple[str, ...] | None,
    file_paths: list[str | Path] | tuple[str | Path, ...] | None,
) -> tuple[list[tuple[int, str]], dict[tuple[int, str], str]]:
    """Combine CLI ``--accept-verifier`` specs and ``--accept-verifier-file`` entries."""
    combined: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    reasons: dict[tuple[int, str], str] = {}
    for key in parse_accepted_verifier_specs(raw_specs):
        if key not in seen:
            seen.add(key)
            combined.append(key)
    if isinstance(file_paths, (list, tuple, set)):
        for file_path in file_paths:
            if not file_path:
                continue
            file_specs, file_reasons = load_accepted_verifier_file(file_path)
            for key in file_specs:
                if key not in seen:
                    seen.add(key)
                    combined.append(key)
            for key, reason in file_reasons.items():
                reasons.setdefault(key, reason)
    return combined, reasons


def pages_fingerprint(page_dir: Path) -> list[dict[str, str]]:
    """Ordered ``[{name, sha256}, ...]`` fingerprint for per-page OMR MusicXML files."""
    paths = sorted(page_dir.glob("*.musicxml"), key=page_sort_key)
    return [{"name": path.name, "sha256": sha256_file(path)} for path in paths]


def _unstable_phases(report_path: Path) -> list[str]:
    """Phase names explicitly reported as not reaching a fixed point."""
    if not report_path.is_file():
        return []
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [
        str(phase.get("phase") or "unknown")
        for phase in data.get("phases") or []
        if isinstance(phase, dict) and phase.get("stable") is False
    ]


def _report_violations(report_path: Path) -> list[dict] | None:
    """Return the ``verifier`` list of a scorepipe report, or ``None`` if unreadable."""
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    violations = data.get("verifier")
    if violations is None:
        return []
    return list(violations) if isinstance(violations, list) else None


def _partition_violations(
    violations: list[dict] | None, accepted_specs: set[tuple[int, str]]
) -> tuple[list[dict], list[dict]]:
    """Split verifier findings into ``(accepted, remaining)`` using ``(measure, code)`` pairs."""
    if not violations:
        return [], []
    if not accepted_specs:
        return [], list(violations)
    accepted: list[dict] = []
    remaining: list[dict] = []
    for violation in violations:
        key = (violation.get("measure"), violation.get("code"))
        if key in accepted_specs:
            accepted.append(violation)
        else:
            remaining.append(violation)
    return accepted, remaining


def _format_accepted_finding(
    violation: dict, *, stage: str, reason: str | None = None
) -> dict:
    entry = {
        "stage": stage,
        "measure": violation.get("measure"),
        "code": violation.get("code"),
        "spec": f"{violation.get('measure')}:{violation.get('code')}",
        "detail": violation.get("detail"),
    }
    if reason:
        entry["reason"] = reason
    return entry


def _only_overfull_violations(report_path: Path) -> bool:
    """True when every verifier finding is a length complaint (overfull bar or its tuplet).

    The reviewed (untruncated) tree is allowed to report an overfull voice: that is exactly the
    condition the editable copy repairs.  A tuplet that does not add up inside that same voice is
    part of the same defect, so it is tolerated with the measure-length codes -- but only while
    the forced-truncation copy verifies clean, which the caller checks separately.  Any other
    verifier finding still blocks.
    """
    if not report_path.is_file():
        return False
    data = json.loads(report_path.read_text(encoding="utf-8"))
    violations = data.get("verifier") or []
    return bool(violations) and all(
        violation.get("code") in LENGTH_CODES for violation in violations
    )


def _verifier_codes(report_path: Path) -> list[str]:
    """Sorted, de-duplicated verifier codes of a scorepipe report (empty when unreadable)."""
    if not report_path.is_file():
        return []
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return sorted({str(violation.get("code")) for violation in data.get("verifier") or []})


def _codes_trimming_cannot_fix(report: dict) -> list[str]:
    """Reviewed verifier codes a forced trim cannot repair, minus the ones a reviewer accepted.

    Truncation only removes or shortens durations.  A broken tuplet bracket, an overlapping pedal
    span, a chord whose members disagree about their written type or an unfolded octave shift
    survives it untouched, so a second pipeline run would fail exactly the same checks -- and its
    failure would block a delivery whose root artifacts are the untruncated reviewed tree anyway.
    """
    codes = report.get("reviewed_verifier_codes")
    if not isinstance(codes, list):
        return []
    accepted = {
        str(item.get("code"))
        for item in (report.get("reviewed_accepted_findings") or [])
        if isinstance(item, dict) and item.get("code")
    }
    return sorted(
        {
            str(code)
            for code in codes
            if code and str(code) not in LENGTH_CODES and str(code) not in accepted
        }
    )


def _verifier_count(report_path: Path) -> int:
    if not report_path.is_file():
        return 0
    data = json.loads(report_path.read_text(encoding="utf-8"))
    return len(data.get("verifier") or [])


def _source_verifier(report_path: Path) -> list[dict]:
    """The untruncated MusicXML findings a forced-truncation report keeps beside ``verifier``.

    ``verifier`` of a ``--truncate-overfull`` report describes the delivered (truncated) tree;
    the source master is never trimmed, so its own findings live in ``source_verifier``.  A plain
    run or an older report has no such key: that is an empty list, not an unreadable report.
    """
    if not report_path.is_file():
        return []
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    violations = data.get("source_verifier") if isinstance(data, dict) else None
    return list(violations) if isinstance(violations, list) else []


#: ``analysis`` entries ``scorepipe.cli`` writes only when its post-run verification fails.
_VERIFICATION_FAILURE_PASSES = frozenset({"verify_patches", "verify_corrections"})


def _pipeline_verification_failures(report_path: Path) -> list[str]:
    """Patch/correction verification problems that made the pipeline exit non-zero.

    ``cli.py`` records these in ``analysis`` (not in ``verifier``), so a review gate that only
    looks at the verifier list would mistake "all findings accepted" for a clean run.
    """
    if not report_path.is_file():
        return []
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    problems: list[str] = []
    for entry in data.get("analysis") or []:
        if isinstance(entry, dict) and entry.get("pass") in _VERIFICATION_FAILURE_PASSES:
            problems.extend(str(note) for note in entry.get("notes") or [])
    return problems


def _page_layouts(page_dir: Path, jobs) -> dict[str, dict]:
    """Per-page measure cells for the confidence list, keyed by page stem.

    The heat map reports an OMR position as ``staff N bar M`` and ``bar`` is *system-local*, so a
    reader had to translate it into a measure by hand.  The same layout ``page_probe.py measures``
    uses answers that before the page is painted.  Best effort: any missing piece (page image,
    detection cache, page MusicXML) only means the list keeps its system-local positions.
    """
    from ..bbox_probe import discover_detection_paths
    from ..page_layout import build_layout, page_measure_ranges

    try:
        ranges = page_measure_ranges(page_dir)
        by_stem = {Path(entry["path"]).stem: entry["page"] for entry in ranges}
        dets_dir = next(
            (
                candidate
                for candidate in (page_dir.parent / "pages", page_dir)
                if candidate.is_dir() and discover_detection_paths(candidate)
            ),
            None,
        )
        layouts: dict[str, dict] = {}
        for job in jobs:
            number = by_stem.get(job.stem)
            if number is None or job.page is None:
                continue
            layouts[job.stem] = build_layout(
                job.page,
                page=number,
                dets_dir=dets_dir,
                musicxml_dir=page_dir,
                ranges=ranges,
            )
        return layouts
    except (OSError, RuntimeError, ValueError, KeyError):  # noqa: BLE001 - an aid, not a gate
        return {}


def _confidence_map(page_dir: Path, outdir: Path) -> dict:
    """Paint where the OMR reader was unsure.

    This is a reading aid for the human, never a delivery gate: a failure here is recorded in the
    report and does not change ``ready``.  ``page_dir`` is the directory the OMR wrote (``--pages``),
    which is where copisteria puts ``<page>.reading.json``; the page images are looked up next to
    it and in the usual ``<work>/pages`` layout.
    """
    try:
        from .. import confidence
    except Exception as exc:  # noqa: BLE001 - report, never raise, a missing aid is not a failure
        return {"status": "failed", "reason": str(exc)}
    jobs = confidence.plan(
        readings_dir=page_dir,
        page_dirs=[page_dir, page_dir.parent / "pages"],
        work_dir=page_dir.parent,
    )
    if not jobs:
        return {
            "status": "skipped",
            "reason": f"no <page>.reading.json in {page_dir}",
        }
    target = outdir / "review" / "confidence"
    layouts = _page_layouts(page_dir, jobs)
    try:
        summary = confidence.review(jobs, target, layouts=layouts or None)
    except Exception as exc:  # noqa: BLE001 - same rule as above
        return {"status": "failed", "reason": str(exc)}
    print(
        f"confidence map: {summary['status']}, "
        f"{summary['issues']['total']} symbol(s) worth checking first"
    )
    return {**summary, "dir": str(target)}


@dataclass(frozen=True)
class ReviewHooks:
    """Injectable external tool hooks used by the delivery review runner."""

    run: Callable[[list[str], Path], int] = _run
    pdf_pages: Callable[[Path], int | None] = _pdf_pages
    render_pages: Callable[[Path, Path], int] = _render_pages
    find_musescore: Callable[[str | None], str | None] = find_musescore
    confidence_map: Callable[[Path, Path], dict] = _confidence_map
