"""Pass manager: phase-local fixpoints, trace, bounded outer rounds."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .document import Document
from .pass_base import Context, Kind, Pass, PassResult, Phase

#: Element tags whose count a trace entry reports when a pass changes them.
#:
#: ``changed`` only says *how many* edits a pass made; it cannot answer "which pass ate my Tempo?".
#: The tags cover both IRs (MusicXML and MuseScore's ``.mscx``); a tag absent from the current
#: document simply never appears in a delta.  Only passes that report an edit are counted, because
#: a pass that reports ``changed == 0`` is contract-bound to leave the tree alone
#: (``tests/test_pass_sanity.py``).
TRACE_TAGS = frozenset(
    (
        # MusicXML
        "note",
        "rest",
        "chord",
        "forward",
        "backup",
        "direction",
        "sound",
        "words",
        "dynamics",
        "wedge",
        "rehearsal",
        "metronome",
        "octave-shift",
        "harmony",
        "lyric",
        "fermata",
        "tuplet",
        "time-modification",
        "tie",
        "tied",
        "slur",
        "beam",
        # mscx
        "Tempo",
        "RehearsalMark",
        "StaffText",
        "SystemText",
        "Expression",
        "Dynamic",
        "HairPin",
        "Spanner",
        "TextLine",
        "Ottava",
        "Fermata",
        "Articulation",
        "Marker",
        "Jump",
        "Lyrics",
        "Harmony",
        "Measure",
        "Chord",
        "Rest",
        "Note",
    )
)


def trace_counts(doc) -> dict[str, int]:
    """How many elements of each :data:`TRACE_TAGS` tag the document holds."""
    counts: Counter[str] = Counter()
    root = getattr(doc, "root", None)
    if root is None:
        return {}
    for element in root.iter():
        tag = element.tag
        if isinstance(tag, str) and tag in TRACE_TAGS:
            counts[tag] += 1
    return dict(counts)


@dataclass
class TraceEntry:
    phase: str
    round: int
    pass_name: str
    changed: int
    hash_before: str
    hash_after: str
    notes: list[str] = field(default_factory=list)
    #: ``tag -> count change`` for the notation tags this pass added or removed.
    deltas: dict[str, int] = field(default_factory=dict)
    #: The pass's own machine-readable totals (see :attr:`PassResult.counters`).
    counters: dict[str, int] = field(default_factory=dict)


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
    """Run a pass set to a fixed point: a full round with no change reported.

    The state hash is *carried* instead of recomputed: ``run_phase`` used to serialise the whole
    tree before and after every pass (``passes * rounds + 1`` serialisations, ~40 ms each on a
    105-measure score, 83% of what was left of a repair run).  A pass is the only writer inside
    this loop and reports how many edits it made, so a pass that reports ``changed == 0`` did
    not move the tree: its ``hash_after`` *is* ``hash_before`` and no serialisation is needed.
    Only a pass that reports a change is re-hashed, and its ``hash_after`` becomes the next
    pass's ``hash_before`` -- so the round-end comparison stays the same "did the tree move
    during this round" question, answered by the last pass's own hash.

    What that trades away: a pass that mutates the tree but reports ``changed == 0`` can no
    longer be caught here.  The guard moved to ``tests/test_pass_sanity.py``, which asserts for
    every registered mechanical pass that ``changed == 0`` leaves ``state_hash`` alone and
    ``changed > 0`` moves it -- a stronger contract, checked on every run of the suite instead
    of on every run of every pass.

    ``doc.invalidate()`` after every pass drops the per-part divisions/meter/staff caches: a
    pass may add, remove or re-attribute measures, and the caches must not outlive that.
    """
    report = PhaseReport(phase=phase.value)
    if trace is None:
        trace = []
    state_hash = doc.state_hash()
    counts = trace_counts(doc)
    last_changing: list[str] = []
    for round_number in range(1, max_rounds + 1):
        report.rounds = round_number
        before = state_hash
        round_changes = 0
        last_changing = []
        for one_pass in passes:
            if one_pass.spec.phase != phase:
                continue
            if one_pass.spec.kind is not Kind.MECHANICAL:
                continue
            hash_before = state_hash
            result: PassResult = one_pass.run(doc, ctx)
            _invalidate(doc)
            round_changes += result.changed
            if result.changed or result.notes:
                deltas: dict[str, int] = {}
                if result.changed:
                    last_changing.append(one_pass.spec.name)
                    state_hash = doc.state_hash()
                    fresh = trace_counts(doc)
                    deltas = {
                        tag: fresh.get(tag, 0) - counts.get(tag, 0)
                        for tag in set(fresh) | set(counts)
                        if fresh.get(tag, 0) != counts.get(tag, 0)
                    }
                    counts = fresh
                trace.append(
                    TraceEntry(
                        phase=phase.value,
                        round=round_number,
                        pass_name=one_pass.spec.name,
                        changed=result.changed,
                        hash_before=hash_before[:12],
                        hash_after=state_hash[:12],
                        notes=list(result.notes),
                        deltas=deltas,
                        counters=dict(result.counters),
                    )
                )
        report.changes += round_changes
        # A round in which no pass reported an edit cannot have moved the tree, and the carried
        # hash still answers "same as the round started with" -- the round-end comparison, at
        # the price of no extra serialisation.
        if round_changes == 0 and state_hash == before:
            report.stable = True
            break
    if not report.stable and analysis is not None:
        # A phase that never converges used to leave only per-round trace lines behind, so the
        # reader had to diff rounds to learn *which* pass kept editing.  Name it once, in the
        # report, next to the other advisories.
        note = f"no fixed point after {report.rounds} round(s)"
        if last_changing:
            note += "; still changing in the last round: " + ", ".join(last_changing)
        analysis.append({"phase": phase.value, "pass": "unstabilized", "notes": [note]})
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
