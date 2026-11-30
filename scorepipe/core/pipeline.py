"""Pass manager: phase-local fixpoints, trace, bounded outer rounds."""

from __future__ import annotations

from dataclasses import dataclass, field

from .document import Document
from .pass_base import Context, Kind, Pass, PassResult, Phase


@dataclass
class TraceEntry:
    phase: str
    round: int
    pass_name: str
    changed: int
    hash_before: str
    hash_after: str
    notes: list[str] = field(default_factory=list)


@dataclass
class PhaseReport:
    phase: str
    rounds: int = 0
    changes: int = 0
    stable: bool = False


@dataclass
class RunReport:
    phases: list[PhaseReport] = field(default_factory=list)
    trace: list[TraceEntry] = field(default_factory=list)
    verifier: list = field(default_factory=list)
    analysis: list[dict] = field(default_factory=list)

    @property
    def changes(self) -> int:
        return sum(phase.changes for phase in self.phases)


def _invalidate(doc) -> None:
    """Drop a document's derived caches after a pass edited it.

    Both IRs answer ``invalidate()``: :class:`scorepipe.core.document.Document` drops its
    per-part divisions/meter timelines, :class:`scorepipe.core.mscx.MsxcDocument` derives
    nothing and its method is a documented no-op.  The ``getattr`` keeps hand-rolled document
    doubles (tests, one-off scripts) usable; a real document always has the method.
    """
    invalidate = getattr(doc, "invalidate", None)
    if invalidate is not None:
        invalidate()


def run_phase(
    doc: Document,
    passes: list[Pass],
    ctx: Context,
    phase: Phase,
    max_rounds: int = 32,
    trace: list[TraceEntry] | None = None,
    analysis: list[dict] | None = None,
) -> PhaseReport:
    """Run a pass set to a fixed point: a full round with no change and no hash move.

    The round-start hash is carried from one step to the next (the previous ``hash_after`` is
    the next ``hash_before``): a pass is the only writer inside this loop, so re-serialising
    the whole score just to learn what the previous step already computed doubled the cost of
    every pass.  Serialising a 105-measure score takes ~40 ms and the structural fixpoint runs
    36 passes over three rounds, so this was the single largest cost of a repair run.

    ``doc.invalidate()`` after every pass drops the per-part divisions/meter timelines: a pass
    may add, remove or re-attribute measures, and the caches must not outlive that.
    """
    report = PhaseReport(phase=phase.value)
    if trace is None:
        trace = []
    state_hash = doc.state_hash()
    for round_number in range(1, max_rounds + 1):
        report.rounds = round_number
        before = state_hash
        round_changes = 0
        for one_pass in passes:
            if one_pass.spec.phase != phase:
                continue
            if one_pass.spec.kind is not Kind.MECHANICAL:
                continue
            hash_before = state_hash
            result: PassResult = one_pass.run(doc, ctx)
            _invalidate(doc)
            hash_after = doc.state_hash()
            state_hash = hash_after
            round_changes += result.changed
            if result.changed:
                trace.append(
                    TraceEntry(
                        phase=phase.value,
                        round=round_number,
                        pass_name=one_pass.spec.name,
                        changed=result.changed,
                        hash_before=hash_before[:12],
                        hash_after=hash_after[:12],
                        notes=list(result.notes),
                    )
                )
        report.changes += round_changes
        # The last pass already produced this hash; hashing again only proves that nothing
        # changed between two instructions of this loop.
        if round_changes == 0 and state_hash == before:
            report.stable = True
            break
    # analysis passes run once, after the mechanical loop, and are never allowed to mutate
    for one_pass in passes:
        if one_pass.spec.kind is not Kind.ANALYSIS or one_pass.spec.phase != phase:
            continue
        before = state_hash
        result = one_pass.run(doc, ctx)
        _invalidate(doc)
        state_hash = doc.state_hash()
        entry = {
            "phase": phase.value,
            "pass": one_pass.spec.name,
            "notes": result.notes,
        }
        if state_hash != before:
            entry["mutated"] = True
        if analysis is not None:
            analysis.append(entry)
    return report


def run_display(
    doc,
    ctx: Context,
    passes: list[Pass],
    verifiers: list | None = None,
    max_rounds: int = 32,
) -> RunReport:
    """Display IR: one fixed-point loop, then read-only checks."""
    report = RunReport()
    report.phases.append(
        run_phase(doc, passes, ctx, Phase.DISPLAY, max_rounds, report.trace, report.analysis)
    )
    if verifiers:
        report.verifier = [violation for verifier in verifiers for violation in verifier(doc, ctx)]
    return report


def run_pipeline(
    doc: Document,
    ctx: Context,
    structural: list[Pass],
    inject: list[Pass] | None = None,
    display: list[Pass] | None = None,
    verifiers: list | None = None,
    max_rounds: int = 32,
    max_outer_rounds: int = 3,
) -> RunReport:
    """structural fixpoint -> inject fixpoint -> display fixpoint -> verify.

    A verifier violation whose code is listed in ``ctx.options["repairable"]`` triggers one more
    outer round over structural+inject, bounded by ``max_outer_rounds``.
    """
    report = RunReport()
    inject = inject or []
    display = display or []
    repairable = set(ctx.options.get("repairable") or [])
    for outer in range(1, max_outer_rounds + 1):
        report.phases.append(
            run_phase(doc, structural, ctx, Phase.STRUCTURAL, max_rounds, report.trace, report.analysis)
        )
        report.phases.append(
            run_phase(doc, inject, ctx, Phase.INJECT, max_rounds, report.trace, report.analysis)
        )
        if not verifiers:
            report.verifier = []
            break
        violations = [violation for verifier in verifiers for violation in verifier(doc, ctx)]
        report.verifier = violations
        if not violations or not any(violation.code in repairable for violation in violations):
            break
        if outer == max_outer_rounds:
            break
    if display:
        report.phases.append(
            run_phase(doc, display, ctx, Phase.DISPLAY, max_rounds, report.trace, report.analysis)
        )
    return report
