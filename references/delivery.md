# Delivery checklist

## Required artifacts

`convert.py` writes a **draft** tree. Its `delivery.json` has `reviewed: false`, and its OMR work
directory is the input to the later review:

```text
out/score/
  score.musicxml          merged, repaired semantic master
  score.mscz              draft editable copy
  score.pdf               draft render
  report.json             phases + trace + verifier
  delivery.json           draft manifest; reviewed=false
  work/
    pages/                extracted page images
    copisteria/           page OMR output, reading JSON, HTML
```

`review.py` reads that per-page OMR directory and writes a separate **reviewed** tree. It does not
turn the draft and review outputs into one mixed directory:

```text
review/score/
  score.musicxml          semantic master (untruncated)
  score.mscz              delivered editable copy (truncated when needed)
  score.pdf               render of score.mscz
  truncation-report.json  when the editable copy trimmed an overfull voice
  review-sheets.pdf       all page comparisons in one A4-landscape PDF at 300 dpi (cover/TOC, footer)
  review-viewer.html      offline interactive proof viewer (side-by-side / wipe / triage export)
  review/sheets/          per-page measure-level proof sheets
  review/confidence/      per-page symbol heat map
  review/triage/          deep-read packet for the P0/P1 flagged bars + manifest.json
  score.mid / parts/ / score-concert.musicxml   optional exports
                          (--export-midi / --export-parts / --concert-score)
  report.json             phases + trace + verifier
  review-report.json      page coverage + blockers + artifact paths
  known-defects.md        the same defects as one table (unresolved, undetected noteheads,
                          inferred ties, trimmed durations, findings) for the hand-off note
  timing-report.json      baseline vs delivered length findings (LENGTH_CODES)
  delivery.json           final review manifest
  semantic/               only when truncated: untruncated reviewed tree
    score.musicxml
    score.mscz
    score.pdf
    report.json
  mechanical/             pipeline output without agent facts/patches
    score.musicxml
    score.mscz
    score.pdf
    report.json
  forced-truncation/      only when the reviewed run has a LENGTH_CODES finding;
                          the editable copy, semantic_authority=false (a clean run
                          records forced_truncation.status="not-needed" and writes
                          neither the directory nor truncation-report.json)
    score.musicxml
    score.mscz
    score.pdf
    truncation-report.json
```

The reviewed artifacts are the root files under `review/score/`; `mechanical/` is the
no-agent-proposal baseline kept for comparison and audit. `forced-truncation/` is the default
overfull-voice repair: when it had to trim something it *is* the delivery (root
`score.mscz`/`score.pdf`), the untruncated reviewed tree is kept in `semantic/`, and root
`score.musicxml` stays the untruncated semantic master because the trim is an mscx display repair.
Do not deliver only one of these trees. Keep `out/score/work/copisteria/` with the review evidence.

If MuseScore is unavailable, use this explicit MusicXML-only fallback:

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" --no-mscz --no-pdf

python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --facts-dir "review/facts" --outdir "review/score" \
  --no-mscz --no-pdf --allow-incomplete-delivery
```

This is an **interim** MusicXML + report delivery: state that `.mscz`, score PDF, and rendered visual
review were not produced. `--allow-incomplete-delivery` records the missing artifacts rather than
making them complete. Do not fabricate a render. The command assumes `review/facts` holds one
`agent-page*.json` per page; with no per-page facts yet, add `--skip-facts`, because the
facts-coverage gate otherwise stops the run before any tree is written.

A run with `--skip-facts` is a **mechanical-only** delivery: no per-page agent facts or tempo
marks are injected, but explicit CLI `--title` / `--composer` / `--arranger` credits still apply.
Existing `agent-page*.json` files in the facts directory are an error rather than being silently
reused. `review-report.json` has `facts_skipped: true` and a matching finding; explicit CLI credits
can make the reviewed tree differ from the baseline. It is a legitimate first pass for someone
exploring the pipeline, but it must be described as "mechanical, facts not applied", never as a
reviewed edition.

## Acceptance

Before saying "done":

- [ ] every phase reports `stable=true`;
- [ ] `report.json` has no verifier violations;
- [ ] both `mechanical/` and the reviewed tree exist, and the mechanical tree contains no agent
      facts/patches;
- [ ] `review-sheets.pdf` exists and has been opened once; every page in it is `aligned: true`
      (or the mismatch is explained in `review-report.json`);
- [ ] `review-viewer.html` opens offline and lists the same pages as `score.pdf`;
- [ ] when the forced copy trimmed something, `semantic/` is present and `truncation-report.json`
      lists every operation;
- [ ] `review-report.json.content_loss.count` is stated in the delivery note when it is not zero
      (which measures lost duration), together with where the untruncated music is kept;
- [ ] the first measure / pickup and the final bar have been inspected;
- [ ] at least one dense page and one page seam have been inspected;
- [ ] the output has been compared with a ground truth when one exists;
- [ ] known OMR defects are listed explicitly (with measure numbers), not implied away.

## Interpreting the report

```json
{"tool":"scorepipe","tool_version":"0.4.0",
 "phases":[{"phase":"structural","rounds":4,"stable":true}],
 "verifier":[],
 "trace":[...]}
```

When the run writes a `.mscz` (the default for a delivery; `--mscz-out` is the internal `scorepipe.cli`
switch that requests it), `report.json` combines structural, inject and display phases, traces,
analysis and verifier violations. A failed run may still leave draft MSCZ/PDF artifacts for review;
`delivery.json` records `ready`, `pipeline_exit`, `reviewed_pipeline_exit` and `render_exit`. Draft
artifacts do not make a failed run deliverable.

`tool` / `tool_version` name the build that wrote the files: every `delivery.json` (draft and
reviewed) carries the same `tool_version`, and `scripts/*.py --version` prints it, so a delivered
score can be traced back to the release that produced it.

`pipeline_exit` is the exit code of the run that produced the root artifacts: the reviewed run, or
the forced-truncation run once that copy ships. `reviewed_pipeline_exit` is always the untruncated
reviewed run's code, so a report whose delivery is the trimmed copy cannot hide a reviewed failure.
The same split appears in `review-report.json`, together with `reviewed_verifier_codes`.

A `--truncate-overfull` report keeps two verifier layers: `verifier` describes the delivered,
truncated `.mscx`, while `source_verifier` holds the untruncated MusicXML's findings (always written,
may be `[]`). That run exits 0 only when every code in `source_verifier` ∪ `verifier` belongs to
`LENGTH_CODES` and no `verify_patches` / `verify_corrections` check failed.

- `stable=false`: a pass did not reach a fixed point. Do not deliver until understood.
- `verifier` non-empty: structural or display problem. Treat as a blocker unless the user accepts
  the specific defect.
- `analysis` notes are diagnostics and never fail the run; that is where the advisory verifiers
  land (`tie-tied-mismatch`, `extreme-ledger-lines`, `extreme-chord-span`, `line-word-without-span`,
  `ottava-with-transposing-clef`). `measure-length` is **not** one of them: it is a `LENGTH_CODES`
  verifier finding, so a run that still carries one exits 1 unless the shipped copy was trimmed or
  the user accepted that specific defect.
- `trace` is the audit trail for a regression; keep it with the delivery.
- `inferred_ties` lists chord-member ties inferred by `restore_page_ties`, their affected measures,
  and accepted retractions matched to those operations. These are review prompts, not verifier failures; check the source before
  accepting the sustain. A confirmed wrong pair can be removed with an accepted `tie` patch.

## Reporting known defects

Use a short table:

| Measure | Defect | Evidence | Decision |
|---|---|---|---|
| m30 | OMR reads C8 | raw page XML / crop | keep as OMR defect or explicit correction |

Do not "fix" a pitch by guessing. If a correction is approved, record the correction and re-run
the verifier.

## Known limitations

- The agent/vision facts workflow (`prepare` → agent JSON → `validate`/`merge`) still requires
  per-page review and resolution of `unresolved` claims.
- Beam runs are regrouped against the active metre: `RestoreBeams` uses `BeamGrouper` to split
  compound (3+3) and asymmetric bars at their beat spans and to keep explicit syncopated level-1
  pairs, instead of rebuilding every same-value run as one group.
- OMR octave/ledger errors are preserved; the pipeline does not transpose or silently correct pitch.
