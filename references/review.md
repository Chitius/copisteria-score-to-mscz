# Delivery review loop

`scripts/review.py` is the operator entry point for the page-wise review. It combines:

- source page rendering;
- a stable score map;
- agent page facts (`agent-page*.json`);
- optional notation patches;
- the scorepipe run;
- before/after rendering;
- a machine-readable review report.

## Command

```bash
python scripts/review.py score.pdf \
  --pages path/to/omr-pages \
  --facts-dir review/facts \
  --patches review/patches.json \
  --outdir review/score
```

## Blocking policy

The loop writes `review-report.json` and exits 2 without running the **reviewed** pipeline when:

- a page has no `producer.pages` coverage;
- there are `unresolved` claims;
- there are proposed `corrections`;
- the source page count and rendered image count differ;
- `facts` or `patches` declare a mismatched `source_pdf_sha256` (`pdf_sha256`) — `merge` preserves
  the pages' `producer.pdf_sha256`, so this compares the real source;
- a notation patch fails validation.

Earlier in the run, two page files that disagree on `producer.pdf_sha256` cannot be merged: the loop
writes the disagreement as a `blocker` in `review-report.json` and exits 1 rather than picking one
page's hash.

A mechanical baseline (no agent facts, no patches) is still produced first when it is enabled, so
the delivery keeps a clean comparison even when the reviewed version is blocked.

A **dirty mechanical baseline is not a blocker**. It is the comparison tree, and an overfull voice
in it is exactly the condition the forced-truncation tree exists to repair; blocking on it would
prevent that repair from ever running. The baseline's exit code and its measure-length finding count
are recorded in `findings`, and `mechanical.ready` stays `false`. The acceptance gate is the
**delivered** run: the editable copy when it had to trim an overfull voice, otherwise the reviewed run.

The loop runs the forced-truncation copy **after** the reviewed one, and that copy is what ships
when it had to trim something: the root `score.mscz`/`score.pdf` become the truncated editable
copy, `rendered/` is rasterised again from it, and the untruncated reviewed tree moves to
`semantic/` (root MusicXML stays the untruncated semantic master). A reviewed failure is tolerated
only when every finding is a length complaint and the editable copy repairs it; any other verifier
finding still blocks. "Length complaint" is the shared `LENGTH_CODES` set (`measure-length`,
`mscx-measure-length`, `tuplet-length`, `mscx-tuplet-length`): a tuplet that does not add up inside
an overfull voice is the same OMR defect one level lower, and the truncation pass retimes it. The tolerated codes are listed in the report's `findings` and in
`reviewed_verifier_codes`. This keeps the page comparison byte-identical to the file the user
opens.

Explicit overrides for an interim review:

```bash
--allow-unresolved
--allow-corrections
```

Overrides do not remove the items from the report. A `ready: true` report still lists what was
overridden; do not present it as a fully reviewed delivery.

A claim that a reviewer checked and *cannot* be resolved (a bar the scan genuinely does not let
anyone read) is not an override: `--accept-unresolved <measure>[:<page>][,...]` together with
`--accept-reason "<rationale>"` records it in `accepted_unresolved`, keeps its evidence, and lists it
in `known-defects.md` as "unresolved (accepted)". The run stays `ready: true` without becoming
interim for that claim; claims that were not accepted still block (or override with
`--allow-unresolved`). A spec that matches no open claim is itself a blocker, because accepting
`m63` on a score whose open claim is `m53` is a typo, and a silent no-op would read as "accepted".

To explicitly accept a specific human-verified verifier finding (such as a source-inherent incomplete bar) without hiding it, pass `--accept-verifier <measure:code>[,...]` together with `--accept-reason "<rationale>"`, or pass `--accept-verifier-file <path>` (a JSON or text file of explicit `measure:code` entries and per-entry reasons; wildcards are rejected). Accepted findings are recorded in `review-report.json` under `accepted_findings`. Note that chord-member written-type/dot/ratio disagreements are reported under `chord-member-mismatch` rather than `tuplet-structure`. A mechanical baseline whose `baseline-stamp.json` matches the input page hashes and the output-changing flags is **reused by default** (`mechanical.reused: true`, and a `findings` line says so); a stale stamp is rebuilt with the reason printed, and `--no-reuse-mechanical` forces a rebuild for a diagnostic run (`--reuse-mechanical` remains accepted as a no-op alias). If the final measure ends early across all voices, pass `--pad-last-measure` when padding the final bar is appropriate.

## Pagination from the scan

**Do not enable this by default.** Only the review material needs to agree with the print page for
page, and `review-sheets.pdf` / `review-viewer.html` already repaginate their own render copy, so a
normal delivery should keep MuseScore's own pagination. Turn the flag on when the user explicitly
asks for a delivered `.mscz`/`score.pdf` that turns pages like the printed edition.

`--page-breaks-from-scan` copies the printed edition's page lengths (measures per scan page) into
the delivered `.mscz` as explicit `LayoutBreak` elements, so `score.pdf` turns pages like the book.
The breaks it writes are hard ones: they stay on the staves when the
user later changes the page style or the staff size, so a delivered file carrying them is worse to
re-engrave. Only the delivered file changes: the proof sheets and the viewer paginate their own
render copy (`prepare_paginated_mscz` strips the breaks again and reapplies them), so no review
artifact depends on the delivery carrying the scan's page turns. The step runs after the delivered
copy is chosen, then redraws `score.pdf` and `rendered/` because both describe the old layout.
`review-report.json` records `page_breaks` (`page_counts`, `pages`, `measures`, `rendered_pages`,
`applied`, `path`). A page count that does not add up to the score's measures, or a render that
produces no PDF, is a blocker — never a silently stale `score.pdf`.

The scan's page lengths only fit when the score's staff size and spacing need no more room per page
than the print. When MuseScore still lays the forced pages out over more sheets (a large staff size
does this), the forced breaks cost pages instead of saving them:
the delivered `.mscz` is restored to its own pagination, `score.pdf` is redrawn from it, and the run
records a finding naming both counts with `page_breaks.applied: false`. Change the page style (see
`--fit-pages`) rather than shipping a PDF whose page turns look arbitrary.

`--fit-pages` (implies `--page-breaks-from-scan`) makes that choice for you: it shrinks the style's
`<spatium>` until a render reaches the scan's page count, then bisects back up to the largest size
that still fits, so the delivery is as legible as the target allows instead of as small as the first
estimate. Each attempt is a render, so the loop is bounded (three shrinks, two refinements, and a
floor of 1.1 mm). What it settled on is recorded under `page_breaks.fit` in `review-report.json`
(attempts with their page counts, final `<spatium>`) and as a finding, because a fitted delivery is
denser than the printed edition even when it turns pages the same way. A fit that cannot reach the
target says how many pages the smallest tried style still needed.

## Fast iteration

`--dev` is the patch/render iteration preset:

```bash
python scripts/review.py score.pdf --pages path/to/omr-pages --facts-dir review/facts \
  --patches review/patches.json --outdir review/score --dev
```

It expands to `--no-forced-truncation --no-sheets --no-confidence --no-triage
--no-notehead-audit --no-key-audit --brief --allow-incomplete-delivery`: the cached mechanical
baseline is reused (that is the default now, so the preset no longer needs to ask for it), and the
forced tree, the measure-level proof sheets (with the interactive
viewer), the confidence heat map, the triage packets, and the notehead and key-signature audits are
skipped. (The confidence map is included in the preset because painting every page is not cheap and
adds nothing to one patch/render iteration; pass the individual flags instead if a debugging run
needs only some of them.)

A dev report cannot be mistaken for a final one: `review-report.json` (and `delivery.json`) record
`preset: "dev"`, the report is `interim: true`, and the skipped forced tree is listed in
`artifacts_missing`. Run the same command without `--dev` for the delivery; a final delivery never
depends on the preset. `--fast` is the older, more aggressive preset (it also skips the mechanical
baseline). `--always-forced-truncation` overrides only the "not-needed" skip below; it does not
override `--dev` / `--no-forced-truncation`.

`--dev` skips the proof sheets — exactly the thing a patch that changes a bracket or a beat needs to
look at — so use the variant below whenever the page check matters. For an iteration that
must still be checked against the page, keep the sheets and skip only the expensive extras:

```bash
python scripts/review.py score.pdf --pages path/to/omr-pages --facts-dir review/facts \
  --patches review/patches.json --outdir review/iter \
  --reuse-mechanical --no-confidence --no-triage --no-notehead-audit --brief
```

That re-renders the score and the `review/sheets` comparison from the cached baseline in a fraction
of a full run's time. It is still not a delivery: the forced tree is skipped only if you also pass
`--no-forced-truncation`, and `--brief` says which artifacts are missing.

## Report

```text
review/score/
  score-map.json
  facts.json
  facts-corrections.json
  report.json               phases + trace + verifier of the delivered run
  review-report.json
  delivery.json             final review manifest (tool_version, preset, ready, artifact paths)
  timing-report.json
  pages/source-*.png
  score.musicxml            semantic master (untruncated)
  score.mscz                delivered editable copy (truncated when needed)
  score.pdf                 render of score.mscz
  truncation-report.json    only when the editable copy trimmed something
  rendered/source-*.png     raster of score.pdf
  review-sheets.pdf         all page comparisons in one A4-landscape PDF
  review-viewer.html        offline interactive viewer (a second build of review/sheets/review-viewer.html
                            whose panel URLs point at review/sheets/)
  review/sheets/            per-page proof sheets + review_sheet.md + the same PDF + review-viewer.html
  review/confidence/        per-page symbol heat map
  review/triage/            deep-read packet for the P0/P1 flagged bars + manifest.json
  known-defects.md          generated defects table (unresolved, undetected noteheads, inferred ties,
                            trims, findings) for the hand-off note
  semantic/                 only when truncated: untruncated reviewed tree
    score.musicxml
    score.mscz
    score.pdf
    report.json
  mechanical/
    baseline-stamp.json     hashes + flags the reused baseline was built from
    score.musicxml
    score.mscz
    score.pdf
    report.json
    rendered/source-*.png
  forced-truncation/
    score.musicxml
    score.mscz
    score.pdf
    report.json
    truncation-report.json
    rendered/source-*.png
```

`mechanical/` is the pipeline output without agent facts or patches. It is the comparison/baseline
artifact, not an alternative final delivery. `forced-truncation/` is absent when the reviewed run
verifies clean (see below): the report then says `status: "not-needed"` and no
`truncation-report.json` is written. `review-report.json` records page coverage, missing
pages, unresolved claims, corrections, patch count, the delivered `musicxml_sha256`, the mechanical baseline exits and artifact
paths, plus a `findings` list for non-blocking problems (such as a dirty baseline). Recorded-but-not-judged events — a patch bound to a different baseline hash, a run report without truncation counters — are collected under `notices` instead, so they cannot be mistaken for a defect of the delivered score. The patch-hash notice names the mechanical baseline (the comparison tree with no facts or patches); a mismatch is informational when the patch was accepted against a facts- or credit-injected draft, and the reviewed run still applies the patch by its note anchors. It also
keeps `reviewed_pipeline_exit` and `reviewed_verifier_codes` beside `pipeline_exit`, because
`pipeline_exit` follows the root artifacts once the forced copy ships; `preset` names a fast
iteration run (`"dev"`) and is absent for a normal final run.
`reviewed_pipeline_failures` records the reviewed run's `verify_patches` / `verify_corrections`
notes (they live in `analysis`, not `verifier`, so they cannot be accepted away), while the
`forced_truncation` object (when that tree ran) carries `pipeline_failures` and
`source_verifier_count` for the forced tree. `forced_truncation.counters` repeats the truncation
pass's own totals — `truncated_voices`, `deferred_voices`, `unresolved_voices` — because those, not
the wording of `operations`, decide `status` and whether the trimmed copy becomes the delivery; a
report written before the counters existed has an empty `counters` and falls back to reading
`operations`. A page rasterisation failure is a `blockers` entry
(`rendered pages failed: …`), not a finding, so it forces `ready: false`.

`sheets` reports the proof-sheet stage: `dir`, `exit`, and `pdf`/`html` when the delivery-root
copies exist, plus `render_mode` (which left column the sheets compared — the delivered `.mscz` or a
fallback) and `status` when `review/sheets/review_sheet_summary.json` was written. The summary keeps
alignment separate from confidence: `status` is `aligned`, `aligned_with_confidence_prompts` or
`incomplete`; `alignment` names the aligned/unaligned/partial pages, and `confidence_prompts` (also
mirrored as the legacy `issues` key) holds the red/yellow/length counts. A non-zero `exit` adds a
finding that names the outcome: a partial alignment, "no MuseScore renderer was available", or "no
sheet was produced".

When a facts gate stops the run early (facts that cannot be merged, an invalid facts payload, a
`--skip-facts` conflict), `review-report.json` is written with `ready: false`, `blockers` and
`errors` and none of the artifact sections, so a reader can tell a refused run from a complete one.
Incomplete page coverage is not one of them: it lands in `blockers`, and the run still writes
`review-report.json` (with `ready: false`) plus `timing-report.json` before exiting 2.

`inferred_ties` is a non-blocking audit of chord-member ties guessed by `restore_page_ties` from a
different pitch's explicit tie pair. It contains `count`, affected `measures`, the exact
`operations` (part, staff, pitch and both note anchors), and accepted `retractions` whose complete
part/staff/pitch/anchor key matches one of those operations. Unrelated tie removals remain in the
run's general patch analysis. The same
object is copied to `delivery.json`; the forced tree keeps its own copy. An inference is not a
verifier error and does not change `ready`, but it tells the reviewer exactly which stop note may
have lost its re-attack. After visual confirmation, an accepted `tie` patch with `mode: "remove"`
can retract that exact pair; the original inference remains visible beside the retraction.

`timing-report.json` compares the length findings between the mechanical baseline and the reviewed
output. The length group is the shared `LENGTH_CODES` set (named at the top of this file), not only
the two measure codes, and a forced-truncation
report contributes both its `verifier` (delivered `.mscx`) and its `source_verifier` (untruncated
MusicXML) findings, so a trimmed bar cannot look resolved. `introduced` and `resolved` list the
per-bar deltas; it reports `available: false` instead of inventing deltas when one of the two runs
did not produce a report.

`forced-truncation/` is enabled by default. It is the reviewed score with overfull voices forced to
the bar line so the measure can be opened and edited in MuseScore. It is **not** semantically
authoritative (`semantic_authority: false`); `truncation-report.json` lists every removed or
shortened rest/note and the review report includes the same operations. Shortened elements may use
an explicit `<duration>`; `irregular_durations` lists those operations, and `spanner_risks` lists
removed/shortened chords that carried a Tie/Slur/Spanner. Both must be inspected in the rendered
PDF. If the forced copy is not verifier-clean or has `UNRESOLVED` operations, the review is
blocked. `forced_truncation.status` is one of `not-needed` (nothing to trim, see below), `skipped`
(`--no-mscz` prevents the trim; `--no-forced-truncation` omits the object entirely), `applied` (a
voice was really trimmed), `noop` (the tree ran but only
deferred/refused work, so the reviewed tree stays at the root), `unresolved` (some voice could not
be trimmed) or `failed` (the forced run did not verify clean). Only `applied` promotes the trimmed
copy to the delivery root.

The forced copy exists for exactly one job: trimming an overfull voice. When the reviewed run
exits 0 and its `reviewed_verifier_codes` contain no length code (`LENGTH_CODES`), there is nothing
to trim, so the tree is **not built**. `review-report.json` records
`forced_truncation.status: "not-needed"` with
`reason: "the reviewed run has no measure-length finding; there is no overfull voice to trim"`,
empty `operations`/`unresolved`/`irregular_durations`/`spanner_risks`, `verifier_count: 0`,
`source_verifier_count: 0`, `ready: true`, and `dir` pointing at the directory that was deliberately
not created. `ready` stays true, no `artifacts_missing` entry is added, and no
`truncation-report.json` is written. This is the normal outcome for a clean score: a second pipeline
run plus MuseScore render would only normalise explicit durations and compact padding rests, changing
neither the delivered music nor the root artifacts. `--always-forced-truncation` builds the tree
anyway (diagnostic use, or to reproduce the old unconditional behaviour); `--no-forced-truncation`
still omits it entirely for an interim run and records it in `artifacts_missing`.

A trim can only remove or shorten durations, so the tree is **also not built** when the reviewed run
already carries a finding it cannot repair — a broken tuplet bracket, overlapping pedal spans, a
chord whose members disagree about their written type, an unfolded octave shift. The second pipeline
run and its render would fail exactly the same checks, and that failure would block a delivery whose
root artifacts are the untruncated reviewed tree anyway; the report would also claim a `content_loss`
that never shipped (measured on a 20-page scan: 80 s, 170 trims, 3 unresolved voices, and precisely
that misleading line). `forced_truncation.status` is then `not-needed` with a `reason` naming those
codes, and the run records a `findings` entry saying the delivered score is the untruncated reviewed
tree; the only remaining blocker is the reviewed run's own exit. Codes a reviewer accepted with
`--accept-verifier` do not count as unrepairable: once only length findings are left, the tree is
built as before. `--always-forced-truncation` overrides this rule too.

A clean verifier on the trimmed copy does not mean the music is complete: the trim itself is what
closed the overfull bars. `review-report.json` therefore carries `content_loss` at the top level
(`count`, `measures`, `operations`, `spanner_risks`), repeats it as the first entry of `findings`
and in `delivery.json`. `ready` stays true, but a delivery with `content_loss.count > 0` must say
which measures were shortened or removed and must point to the untruncated `score.musicxml`; do
not describe it as a complete transcription. `delivered_elements` counts the marks and spanners in
the delivered `.mscz` (rehearsal marks, tempo and gradual tempo changes, dynamics, hairpins,
octave lines, ties, slurs, notes); read those numbers from the report instead of counting by hand,
and count spanners per element, not per start/stop tag. With `--brief` the same facts are printed
as `content_loss:` and `delivered:` lines, and `exit note:` explains a non-zero `pipeline_exit`
on a ready delivery (accepted findings plus length findings the editable copy trimmed).

Inside `forced-truncation/report.json`, `verifier` lists what is still wrong in the **delivered**
(truncated) `.mscx`, while `source_verifier` lists the findings of the **untruncated MusicXML** (the
semantic master): it is always written and may be `[]`. The forced run exits 0 only when every code
in `source_verifier` ∪ `verifier` is a `LENGTH_CODES` code and no `verify_patches` /
`verify_corrections` check failed.
The review calls the tree `forced_clean` when a readable forced report exists, the truncated
`verifier` is empty or fully accepted with `--accept-verifier`, every remaining unaccepted finding
in `source_verifier` ∪ `verifier` is a length code, no patch/correction verification failed, and
the forced run exited 0 or exited 1 only because every remaining finding was accepted. `ready`
additionally requires no `UNRESOLVED` truncation operation and an existing `.mscz`/render.
`forced_truncation.source_verifier_count` (number of untruncated-source findings) and
`forced_truncation.pipeline_failures` (verification notes) expose the same facts in
`review-report.json`.

When the forced copy actually trimmed something, it becomes the delivery: the root `score.mscz`/
`score.pdf` are the truncated copy, `truncation-report.json` sits at the root, `rendered/` is
rasterised from that PDF, and the untruncated reviewed tree is kept under `semantic/`. Root
`score.musicxml` stays the untruncated semantic master — the trim is an mscx display repair and is
not reflected in MusicXML — and `review-report.json` records that split in `delivery_note`.


If the reviewed pipeline fails after producing an MSCZ, review still renders and rasterises that
draft when possible, then writes the report with `ready: false`; the failed run remains
non-deliverable.

## Confidence heat map (review aid, never a gate)

`scripts/review_confidence.py` reads copisteria's `<page>.reading.json` and paints each scan by
how much the reader doubted each symbol: red where the reader was unsure the symbol exists at all,
amber-orange where the context rewrote the detector's choice, yellow where an attribute probability
is low.  The rank is the point: an uncertain detection is the shape of a missing or invented mark,
while a routine voice/dot reassignment is usually the context transformer doing its job.
The page is numbered in review order; the JSON keeps every symbol that scored above zero,
including the ones without a box.

```bash
python scripts/review_confidence.py --work-dir out/song/work        # per-page images + review.md
python scripts/review_confidence.py --readings out/song/work/copisteria \
  --page-dir out/song/work/pages --rendered-dir out/song/rendered    # put the render beside the scan
```

`review.py` runs it automatically when the page directory has readings (skip with
`--no-confidence`). A missing reading, a page without an image or a broken JSON is reported as
`skipped`/`failed`/`incomplete` and never blocks delivery — the map orders attention, it does not
decide anything. Rendered pages are paired by stem; `--pair-rendered-order` pairs them
positionally and is only correct when the render is paginated like the scan.

## Page proof sheets (measure-level comparison)

`scripts/review_sheet.py` renders the **delivered score** (`--score score.mscz`, falling back to
repaired `score.musicxml` when no `.mscz` exists), paginated with forced page breaks to match the
scan pages, and puts each page beside its original scan with the same bars tinted and the same
global measure number above them. Pass `--raw-pages` only when debugging raw per-page OMR output.
This is the measure-level companion to the symbol heat map: the heat map says which glyph is
doubtful, the sheet says whether the delivered score and the scan agree bar for bar. `review.py`
runs it automatically after the delivery is chosen (passing the delivered `score.mscz`) and writes
`review/sheets/` (skip with `--no-sheets`); a failure is recorded as a finding, never a blocker.

The same stage writes **`review-viewer.html`**, an offline viewer over the same panels: two pages
side by side with synced highlighting, full-page curtain / opacity / red-cyan overlay, a single
measure wiped against the scan with its bars aligned automatically, and a priority list that jumps
to a bar and exports the selection as `triage-selection.json` (feed that file to `page_probe.py
triage`). It lands in `review/sheets/review-viewer.html` and is copied to the delivery root, so it
sits next to `score.pdf`; `--no-html` skips it for a sheets-only run, and `--embed-images` inlines
the panel PNGs as data URIs so the one file can be handed to someone else. Because the viewer is
built by the sheets stage, `--no-sheets` skips it too. A viewer that fails to build is a finding,
not a blocker.

For standalone use, pass `--score` and `--report` explicitly:

```bash
python scripts/review_sheet.py --pages out/song/work/copisteria --score out/song/score.mscz --report out/song/report.json
python scripts/review_sheet.py --pages review/pages --scan-dir review/scans --score review/score/score.mscz --report review/score/report.json --musescore "/path/to/MuseScore4"
```

In the default delivered-score mode, failing to auto-discover a score or MuseScore is an error; it
does not silently fall back to raw OMR pages. Only `--raw-pages` selects that debugging mode.

What gets tinted: a bar's score is its strongest **content-doubt** symbol -- class, position,
accidental, tuplet or existence. Routine `voice`/`dots`/`onset` fixes are numerous on dense piano
pages (they occur on nearly every eighth note) and the reader is usually right, so they stay in the
symbol heat map and in `score` but do not tint a bar -- tinting by all suspects paints most bars of a
dense page, which makes the colour useless as a priority list.

How the two sides are aligned:

- every page is analyzed first, then built; the tiers are absolute (`red >= 3.0`, `yellow >= 1.5`,
  the same heads and weights everywhere) so a score means the same thing on every page, and the
  priority list is ranked across the whole score;
- the **render side reads MuseScore's own SVG export**: `<polyline class="BarLine">` elements carry
  exact vector geometry, so barlines and systems are measured, not guessed. Both staves of a grand
  staff emit overlapping barline segments, which is how systems are grouped, and a double barline
  drawn as two near-coincident polylines is folded into the cell on its left
  (`render_source: "svg"` in the `.compare.json`). The raster ink test (`render_source: "ink"`) is
  only a fallback for a MuseScore build that writes no SVG;
- the scan is a raster, so it keeps the reader's own `barLine_*` detections
  (`<stem>.dets_*.json`) when present, with the ink test as a fallback. When the reader missed a
  barline, the reader's change records still give the true bar count for that system: a missing
  **final** barline is closed at the staff's right edge (where that barline stands, so it is not a
  guess); a missing **internal** barline splits the widest cell and both halves are marked
  `scan_cells_inferred` and left untinted. Everything after the repair keeps its measured boundary,
  so one missed barline no longer throws away the page;
- the render and the scan should each detect as many measures as the page MusicXML declares. A
  final double barline emits a second stroke on the staff edge, so a trailing cell narrower than
  20% of its system's median is folded into the bar on its left (`trailing_slivers_folded`) and the
  page still aligns completely. If the counts still disagree, the sheet tints the sturdy prefix:
  systems are compared in order and the tint stops at the first system whose two counts differ, so
  a wrong bar is never painted. The action is recorded in `render_layout_mismatch` /
  `scan_layout_mismatch` with the number of bars it could tint. `aligned` is true only when both
  columns were overlaid in full; otherwise `partial` / `tinted_measures` say how far it got, and
  the cover shows "partial k/m" (or "scan only" for a MusicXML-only run);
- measure numbers are global (page offsets are summed from the earlier pages' measure counts; use
  `--no-offset` to number every page from 1) and `≠` marks a bar with a measure-length violation
  from the scorepipe report;
- both sides get the same colour and the same filled badge; a tall-page render spreads its systems
  over 30 inches, so blank bands taller than 5% of the page are collapsed before drawing (the count
  is recorded as `render_collapsed_bands`), while the scan keeps its real spacing;
- the legend (red/yellow rows, the `≠` row when there are length errors, and a footnote) sits in
  the caption band under both columns, never over the music;
- in the default delivered-score mode the left column already is the delivered `score.mscz`, so it
  carries the score's own title/credit block; `--title-from` (default: the nearest merged
  `score.musicxml` in `<pages>/../`, `<pages>/../../` or `<pages>/`) supplies the **cover** title
  and, only with `--raw-pages`, injects the merged score's header into the first page render,
  because a page file carries notes but no title. In `--raw-pages` mode the credits are positioned
  with the title centred near the top and the composer right-aligned,
  since MuseScore otherwise stacks them at the bottom of the page. The copy is written next to the
  render, never over the OMR page file.

Known limit: the scan side depends on the reader's barline detections. A missed final barline is
closed at the staff edge; a missed internal barline splits the widest
cell, and both halves of that split are marked `scan_cells_inferred` and left untinted so a guessed
boundary never paints a bar. The render column stays exact either way.


Outputs: `<page>.compare.png`, `<page>.compare.json`,
`review-sheets.pdf` (every page bound into one A4-landscape 300-dpi file, in page order, opened by a
cover/TOC page that lists page number, OMR page stem, measure count, red/yellow count and alignment;
each comparison page carries a footer with the score name, the source file name and `page i/N`),
`review_sheet.md` (the score-wide priority list: objective length errors first, then by score) and
`review_sheet_summary.json` (`status`: `aligned`, `aligned_with_confidence_prompts` or `incomplete`;
`alignment` and `confidence_prompts` keep the two questions separate, with `issues` retained as the
legacy confidence-count alias; exit 1 when incomplete).
`review.py` copies `review-sheets.pdf` to the delivery root as well and records it in
`review-report.json` / `delivery.json`, so the human-facing file sits next to `score.pdf`.
`_render/` under `review/sheets/` is the per-page render cache (the exact MusicXML/PDF/SVG the sheet
used); it is evidence, not an output.

A sliver cell (a stem read as a barline) is folded into its neighbour, except for the first and
last bar of a system, which are short for real.

A page whose MusicXML renders as several pages is also *stacked*; that is kept.

## Required human checks

- Start from `review/confidence/review.md`: it ranks what to verify first, per page.
- Open `review-sheets.pdf` and work through `review/sheets/review_sheet.md` in order: each tinted
  bar is tinted in the same colour and the same number on both columns.
- Compare the source and rendered page around every patch, especially 8va extent.
- Resolve or explicitly accept every unresolved/correction.
- Confirm credits and tempo placement in the rendered first page.
- Keep the review directory and the OMR page directory with the delivery.
