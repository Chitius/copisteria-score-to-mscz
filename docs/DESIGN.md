# Design

## Shape of the pipeline

We borrow three ideas from an optimising compiler:

1. **An IR with a stable hash.** Two states are equal iff their canonical serialisation is equal.
   When a pass reports `changed > 0`, the runner recomputes the hash; `changed == 0` is treated as
   "unmodified" by the pass contract and carries the previous hash forward.
   `tests/test_pass_sanity.py` checks that every **structural and inject** mechanical pass honours
   this contract; the display passes are held to idempotence separately by `tests/test_display.py`.
2. **Passes with a declared ownership.** One property, one writer. If two passes can write voice
   order, the pipeline is non-confluent and will oscillate.
3. **Fixed-point iteration plus a verifier.** Mechanical passes run until a full round leaves the
   hash unchanged; a read-only verifier then states what is still wrong.

```
           ┌──────────── structural fixpoint ─────────────┐
load ──► IR │ merge · restore · rebase · dedupe · sanitise │
           └──────────────────────┬───────────────────────┘
                                  ▼
                        facts (text layer / agent)  ── produces JSON, not edits
                                  ▼
           ┌──────────────────── inject fixpoint ─────────┐
           │ apply marks · meters · credits · parts       │
           └──────────────────────┬───────────────────────┘
                                  ▼
                        lower to .mscx (MuseScore import)
                                  ▼
           ┌───────────────── display fixpoint ───────────┐
           │ voice order · padding · rests · tempo objects│
           └──────────────────────┬───────────────────────┘
                                  ▼
                            verify (read only)
                                  ▼
                          report / deliver
```

`lower` is not a pass: MuseScore's import is not idempotent with respect to our invariants (it
re-creates hidden measure rests, text voices and irregular bar lengths). Treating it as a boundary
keeps the display invariants honest.

## Ownership table

This table lists the properties that caused collisions in practice; it is not the full set. The
registry has 62 passes and 61 of them declare `owns` tuples — run
`python -m scorepipe.cli --list-passes` (or read `scorepipe/passes/__init__.py`) for the complete,
executable list. What the table adds is the rule
below it: one writer per property per phase, which `core/registry.validate_all` enforces *by name*,
so two passes that write the same XML element under different `owns` strings can still both pass it.

| Property | Owner pass |
|---|---|
| voice order within a measure | `canonical_voice_order` |
| redundant rest-only voices | `drop_padding_voices` |
| rest visibility | `unhide_real_rests` (display) / `unhide_rests` (structural) |
| rests inside text voices | `drop_text_voice_rests` |
| redundant time signatures | `drop_redundant_time_signatures` |
| tempo objects | `upgrade_tempo_texts` |
| gradual tempo spanners | `upgrade_gradual_texts` |
| dashed text-line style | `apply_dashes_style` |
| measure content (overflow beyond the barline) | `rebase_measures` |
| tie elements | `dedupe_ties` |
| slur endpoints | `sanitize_slurs` |

Any pass not listed must not touch these fields. This is why removal and reordering are separate
writers: `drop_padding_voices` removes; `canonical_voice_order` only reorders what is present, so a
reorder can never resurrect a voice that was removed.

## Monotone measures

Each mechanical pass names the counter it must not increase (a sample only —
`python -m scorepipe.cli --list-passes` prints the full set):

| Pass | Measure |
|---|---|
| `dedupe_ties` | duplicate tie elements per note |
| `drop_redundant_time_signatures` | repeated identical time signatures |
| `unhide_real_rests` | hidden non-measure rests |
| `drop_padding_voices` | rest-only voices next to a chord voice |
| `rebase_measures` | overflow beats beyond the barline |
| `sanitize_slurs` | unmatched slur endpoints and >N-bar pairs |

The runner can therefore stop after a round that changed nothing: the hash answers "did the tree
move", and each pass's counter only ever falls, so no single pass can spin. Monotonicity is *per
pass*, not one shared domain — the counters measure different things (duplicate tie elements,
overflow beats, hidden rests) — so a cross-pass cycle is still possible; the loop is bounded by
`max_rounds` for exactly that reason, and a phase that hits the bound reports `stable=false` instead
of pretending it converged.

## External facts

The text layer and the agent are *fact producers*:

```json
{"marks": [{"measure": 9, "beat": 0, "placement": "above", "rehearsal": "A",
            "text": "Allegro", "tempo": 110, "beat_unit": "quarter"}]}
```

The inject passes are mechanical and idempotent: a fact already present is skipped. Injection runs as
its own fixpoint **after** the structural one (`run_pipeline` calls `run_phase` for `STRUCTURAL`,
then again for `INJECT`), and structural passes only re-run in a bounded outer round, so the inject
passes must preserve what the structural passes produced or be re-run after them.

## Verifier

Read-only. Reports violations with a stable code, measure and detail. The runner treats a
violation as:

- its code is listed as repairable in `ctx.options["repairable"]` → schedule another outer round
  over structural+inject (bounded by `max_outer_rounds`). The CLI fills that set with
  `measure-length` only, and only under `--repair-measure-length`;
- otherwise → hand to the agent with the trace.

## Pass lifecycle and failure policy

Before a run the registry is validated: duplicate names, a pass registered under the wrong phase,
a mechanical pass without a declared monotone measure, or two passes **in the same phase** claiming
one property abort the run with exit code 2. The same property may be owned once per phase — that is
how `unhide_rests` (structural) and `unhide_real_rests` (display) both write rest visibility. A
broken registry is a programming error, not a score problem.

During a run:

| event | behaviour |
|---|---|
| mechanical pass throws | the run aborts; `run_phase` does not catch a pass exception, so nothing is printed but the traceback (`ValueError` surfaces as `error: …` on stderr) and no report or trace is written |
| analysis pass mutates | the report marks it `mutated`; this is a bug |
| fixpoint not reached in `max_rounds` | the phase is reported `stable=false`; the verifier still runs |
| verifier violation with a repairable code | one more outer round, bounded by `max_outer_rounds` |
| verifier violation without a repair | reported; the CLI exits 1 |
| display pass cannot parse the mscx | the input archive is never rewritten; `scorepipe.cli` wraps only the *loading* of its input, so an unreadable file (truncated XML, a `.mscz` that is not a zip) is `error: cannot read <path>: not a valid XML/MuseScore file (...)` on stderr with exit 1, while a parse failure raised inside a pass still propagates and aborts the run |

Facts producers are outside this lifecycle: they read the outside world and return data. A
producing step may be an OCR pass, a PDF text layer, or the agent; none of them can mutate the
score, so none of them can cause an oscillation.

## Global invariants

`scorepipe.sanity.run_contract` holds every structural and inject mechanical pass to invariants that
no per-pass contract can switch off, so the pass sanity suite applies them uniformly:

- **No sounding note may disappear.** Per measure, the set of `(staff, pitch)` of pitched notes is
  compared before and after. Removing one of two occurrences that sound at the same time and pitch
  (a duplicate) is not a loss; retiming, re-voicing, re-beaming or re-spelling a surviving note is
  allowed. A pass that legitimately moves a note into another measure (`rebase_measures`,
  `drop_overflow_duplicates`) declares `allows_relocate_notes` and is held to the weaker
  whole-piece check instead; a pass that deletes a measure skips that measure only, because the
  measure removal is its declared contract dimension.
- No new measure-length violation, no new verifier violation, valid chord/cursor structure, and
  idempotence (a second run changes neither the counter nor the state hash).

`truncate_overfull_mscx` (the forced-truncation stage) is deliberately outside this gate: there the
measure's tick length is the primary invariant, and an untrimmable tail can legitimately require
dropping notes. Its obligation is honesty instead — every removed or shortened element is reported
with its pitches and spanner risk in the `notes` of its `PassResult`, a protected tail is deferred
to canonicalization (`DEFERRED`) rather than cut, and anything it cannot repair is `UNRESOLVED`.

`RestorePageTies` has a different, non-destructive risk: after pairing an explicitly written tie, it
infers ties for other same-duration chord members. That repairs common OMR omissions but can also
join notes that were separate voices in the source. Every such inference is therefore written as an
`INFERRED-TIE` note in its `PassResult`; review promotes these notes to the non-blocking
`inferred_ties` report. A reviewer can retract one exact pair with an accepted, evidence-backed
`tie`/`remove` patch after the structural fixpoint. The original inference and its retraction both
remain in the audit trail.

## Producers

`scorepipe.producers` defines the `Producer` protocol and four implementations: `JsonProducer`
(agent or text layer wrote JSON), `TextLayerProducer` (tab-separated sidecar a text-layer step can
emit), `PdfTextProducer` (reads a PDF text layer; marks need a layout, words do not) and
`CompositeProducer` (merges several producers). `resolve()` picks `JsonProducer`,
`TextLayerProducer` or `PdfTextProducer` by path suffix (`.pdf`, `.txt`/`.tsv`, otherwise JSON), so
the CLI never needs to know which shape the facts came in; `CompositeProducer` is composed explicitly.
