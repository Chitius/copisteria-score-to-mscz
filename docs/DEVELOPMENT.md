# Development guide

> This is the developer-facing overview that used to live in the repository root. The root
> [`README.md`](../README.md) (English) and [`README_ZH.md`](../README_ZH.md) (Chinese) are now the
> user-facing guides.

`copisteria-score-to-mscz` is a skill for turning a printed score PDF into a reviewed
MusicXML/MuseScore delivery.

The mechanical work lives in the `scorepipe` Python package: it merges per-page OMR output,
repairs structure to a fixed point, applies explicit facts, produces a `.mscz`, and verifies both
the MusicXML and the display score. The skill wrapper owns the part around it: environment
preflight, OMR invocation, evidence collection, visual review, and delivery.

Start with [`../SKILL.md`](../SKILL.md). The operational references are in
[`../references/`](../references/).

## Quick start

```bash
# Environment probe: reports what is missing; never installs or downloads.
python scripts/preflight.py --save env.local.json

# End-to-end pipeline draft: PDF -> copisteria page output -> scorepipe -> mscz + review PDF.
python scripts/convert.py "score.pdf" --env env.local.json --outdir "out/score" \
  --title "Title" --composer "Composer"

# Final delivery: page review + facts/patches + mechanical/reviewed/forced trees.
python scripts/review.py "score.pdf" --pages out/score/work/copisteria \
  --facts-dir review/facts --outdir "review/score"

# Pipeline only: use an existing page directory.
python -m scorepipe.cli path/to/pages -o out/score/score.musicxml --mscz-out out/score/score.mscz \
  --report out/report.json
```

`scripts/convert.py` is a pipeline draft; its `delivery.json` has `reviewed: false`. Use
`scripts/review.py` for the final delivery tree and acceptance checks.

### Operational flags

| Script | Flag | Meaning |
|---|---|---|
| `review.py` | `--no-mechanical` | omit the no-agent baseline (blocked unless `--allow-incomplete-delivery`) |
| `review.py` | `--no-forced-truncation` | omit the forced editable tree (same gate) |
| `review.py` | `--always-forced-truncation` | build the forced tree even when the reviewed run has no measure-length finding (the default records `status: "not-needed"`) |
| `review.py` | `--dev` | fast iteration preset: reuse the baseline and skip forced tree, proof sheets, confidence map, triage packets, the notehead audit and the key-signature audit; `preset: "dev"`, never a final delivery |
| `review.py` | `--no-sheets` | skip the measure-level page proof sheets (`review/sheets/`) and, with them, `review-viewer.html` |
| `review.py` | `--allow-incomplete-delivery` | explicit interim override; still records `artifacts_missing` |
| `review.py` | `--title` / `--composer` | inject manual credits before review |
| `review.py` | `--compare-golden` | compare the reviewed MusicXML with a golden file |
| `review.py` | `--allow-unresolved` / `--allow-corrections` | interim override; recorded as `overrides` |
| `review.py` / `notation_patches.py` | `--corrections` | apply accepted pitch/octave/duration corrections through the validated path |
| `review.py` | `--skip-facts` | no per-page facts yet: skip the coverage gate and deliver the reviewed tree without facts (`facts_skipped: true` + finding; `mechanical/` stays the separate baseline) |
| `convert.py` | `--force` | replace existing draft artifacts |
| `convert.py` | `--no-mscz` / `--no-pdf` | stop before/without render (draft only) |
| `scorepipe.cli` | `--truncate-overfull` | explicit forced-repair pass; requires `--mscz-out` |
| `notation_patches.py` | `apply --dry-run` | validate and report changes without writing |
| `notation_patches.py` | `accept --reviewer NAME` | promote selected notation patches (any supported op) or corrections |

The table covers the flags a normal delivery run touches. The review loop's remaining switches —
pagination (`--page-breaks-from-scan`, `--fit-pages`), acceptance (`--accept-unresolved`,
`--accept-verifier`, `--accept-reason`), `--reuse-mechanical`, `--fast`, and the audit toggles
(`--no-confidence`, `--no-triage`, `--no-key-audit`, `--no-notehead-audit`) — are described in
[`references/review.md`](../references/review.md). Three are documented elsewhere: `--triage-rescan`
in [`../SKILL.md`](../SKILL.md), `--divisions` in
[`references/notation-patches.md`](../references/notation-patches.md), and `--part-map` in the root
README. The optional exports (`--export-midi`, `--export-parts`, `--concert-score`) are listed in
[`references/delivery.md`](../references/delivery.md).

## What the skill produces

| Artifact | Meaning |
|---|---|
| `score.musicxml` | repaired, merged MusicXML; the semantic master (untruncated) |
| `score.mscz` | delivered editable MuseScore container (truncated when the forced copy repaired a bar) |
| `score.pdf` | render of `score.mscz` — the file the comparison shows |
| `report.json` | phase rounds, pass trace, analysis, verifier violations |
| `delivery.json` | final review manifest (convert writes `reviewed:false` draft) |
| `semantic/` | only when truncated: the untruncated reviewed tree |
| `mechanical/` | no-agent-facts/no-patches comparison tree |
| `forced-truncation/` | the editable overfull-voice repair; `semantic_authority:false` |
| `work/copisteria/` | per-page OMR MusicXML, reading JSON and HTML |
| `review/confidence/` | per-page scan painted by OMR doubt, `review.md` in review order |
| `review/sheets/` | per-page measure-level proof sheet: this page's render beside its scan |
| `review/triage/` | auto-packaged deep-read packet for the P0/P1 flagged bars (high-resolution source crop, five-colour staff-line guide, render crop, XML context) with `manifest.json` |
| `review-viewer.html` | offline interactive proof viewer: synced side-by-side, full-page and measure-aligned optical wipe, red-cyan overlay, and export of the selected bars as `triage-selection.json` |
| `review-sheets.pdf` | all comparison pages in one A4-landscape PDF (300 dpi, cover/TOC, per-page footer) |
| `known-defects.md` | generated known-defects table (unresolved, undetected noteheads, inferred ties, trims, findings) for the hand-off note |
| `timing-report.json` | measure-length findings, mechanical baseline versus delivered |

Keep the page directory. It is the audit trail for page-level ties/slurs and for OMR defects.

## Workflow

1. **Configure** — `scripts/preflight.py` checks the pipeline interpreter, the separate
   upstream copisteria environment/checkout/weights, MuseScore and poppler. See
   [`references/environment.md`](../references/environment.md).
2. **OMR** — `scripts/convert.py` uses the built-in `scorepipe.copisteria` adapter to extract page
   PNGs into `work/pages/` and run upstream `copisteria.pipeline` into `work/copisteria/` via
   `scorepipe/omr_hooks/runner.py` (non-invasive runtime hooks; pass `--no-omr-hooks` or set
   `SCOREPIPE_NO_OMR_HOOKS=1` to run upstream directly). Feed scorepipe that per-page directory.
   See [`references/omr.md`](../references/omr.md).
3. **Repair** — scorepipe runs structural → inject → display fixed points and read-only
   verifiers. A non-empty verifier is a blocker, not a cosmetic warning.
4. **Facts** — apply explicit title/composer/marks facts. The text layer is a producer, not
   ground truth. The agent/vision producer has a prepared page packet and evidence-checking workflow;
   see [`references/facts.md`](../references/facts.md).
5. **Review** — start from `review/confidence/review.md`: it paints each scan by how much the OMR
   reader doubted each symbol (`scripts/review_confidence.py` produces the same map standalone;
   `review.py` runs it in-process), so the pages
   worth checking come first. Then run `scripts/review_sheet.py` for the measure-level view: each
   page's own render beside its scan, the same bars tinted and numbered on both. Finally render
   the `.mscz` to PDF, rasterize pages, and check the first/last systems, page joins, pickup, dense
   piano pages, ledger-line octaves, and text placement.
6. **Deliver** — follow [`references/delivery.md`](../references/delivery.md). Report known OMR
   defects by measure; do not silently transpose or invent notes.

## Pipeline shape

```text
per-page MusicXML
  -> loader: LCM divisions, global measures, page context
  -> structural fixpoint: voice/measure/beam/tie/slur/page restoration
  -> facts (JSON only) -> inject fixpoint
  -> MusicXML verifier (read-only, at the end of every structural+inject outer round)
  -> MusicXML master
  -> MuseScore import -> display fixpoint on .mscx
  -> mscx verifier (read-only)
  -> report / render / delivery
```

The pipeline is a compiler-style fixed point: each mechanical pass declares what it owns and a
monotone measure; the runner repeats until a full round changes nothing; read-only verifiers run
afterwards. See [`DESIGN.md`](DESIGN.md) for the architecture and global pass invariants.

Useful commands:

```bash
python -m scorepipe.cli --list-passes
python -m scorepipe.cli score.musicxml --trace -o out.musicxml
python -m scorepipe.cli score.musicxml --mscz-out out.mscz --report out/report.json
python -m scorepipe.cli score.mscz --check
python -m scorepipe.cli pages/ --check
```

## Facts

Facts are JSON data, never direct edits:

```json
{
  "credits": [
    {"type": "title", "text": "Song Title"},
    {"type": "composer", "text": "<artist>"}
  ],
  "marks": [
    {"measure": 1, "beat": 0, "placement": "above", "text": "q = 72", "tempo": 72},
    {"measure": 9, "beat": 0, "placement": "above", "text": "Allegro", "tempo_word": "Allegro"}
  ]
}
```

Tempo notation is written once with a `<sound tempo>`; a printed tempo word with no number carries
`tempo_word` and gets MuseScore's palette BPM (`scorepipe/core/tempo_words.py`) so MuseScore imports
it as a Tempo rather than staff text — the verifier code `tempo-word-as-text` catches the plain-text
form. Arranger/transcriber credits append to the
composer line. A PDF text layer can be used through the producers; a scanned PDF with no usable
text layer still needs the agent/vision facts path.

### Agent visual facts

```bash
python scripts/agent_facts.py prepare --pdf score.pdf --outdir review/facts
python scripts/agent_facts.py validate --facts review/facts/agent-page01.json --pages 2
python scripts/agent_facts.py merge --parts review/facts/agent-page*.json --pages 2 -o review/facts/facts.json
python scripts/convert.py score.pdf --pages path/to/omr-pages \
  --facts review/facts/facts.json --outdir out/score
```

Every agent credit/mark must carry `page`, `evidence`, and `bbox`/`crop`; ambiguous items go in
`unresolved`. `merge` preserves printed credit text verbatim (only trimming surrounding whitespace),
so a printed role prefix such as `Original Artist: <artist>` stays in `credits[].text`; use
`"justify": "left" | "center" | "right"` to place left-aligned credits such as `Arranged by: ...` in
MuseScore's `poet` slot. See [`references/facts.md`](../references/facts.md).

### Constrained notation patches

Long-tail symbols are not forced into facts. The notation-patch compiler works at musical anchors
(`SUPPORTED_PATCH_OPS` in `scorepipe/notation_patches/common.py` is the authoritative list):
`tuplet`, `ottava` (`8va`/`8vb`/`15ma`/`15mb`), `chord-normalize`, `clef`, `key`, `pedal`,
`wedge` (hairpin), `dynamic`, `repeat`, `volta`, `fermata`, `navigation` (`segno`/`coda`), `ornament`,
`glissando`, `arpeggio`, `parentheses`, `lyric`, `harmony`, `tie` and `slur`; the last two support
exact-pair add/replace/remove.
The compiler writes standard MusicXML directions/elements and MuseScore builds the
spanner/bracket. Accepted pitch/octave/duration `corrections` go through the same validated path
(`scripts/notation_patches.py apply --corrections`):

```bash
python scripts/notation_patches.py map --input out/score/score.musicxml -o review/score-map.json
python -m scorepipe.cli pages/ -o out/score/score.musicxml --mscz-out out/score/score.mscz \
  --patches review/patches.json
```

See [`references/notation-patches.md`](../references/notation-patches.md). The patch compiler enforces
start/end staff and order; the rendered bracket still needs visual confirmation.

## Delivery review

```bash
python scripts/review.py score.pdf --pages path/to/omr-pages \
  --facts-dir review/facts --patches review/patches.json --outdir review/score
```

The review stops before the **reviewed** pipeline when pages are missing, unresolved claims or
proposed corrections remain; the no-facts `mechanical/` baseline still runs, which is what the
comparison trees are built from. `--allow-unresolved` / `--allow-corrections` are explicit interim
overrides;
the report still lists what was overridden. A no-facts/no-patches baseline is written to
`mechanical/`; the root `score.*` files are the reviewed version. Keep both. `timing-report.json`
compares measure-length findings between the two. The default `forced-truncation/` tree trims
overfull voices so MuseScore can edit them; it is marked `semantic_authority: false` and records
every operation in `truncation-report.json`. A clean reviewed run has nothing to trim, so that tree
is recorded as `forced_truncation.status: "not-needed"` and is not built (no directory, no second
pipeline run; `--always-forced-truncation` restores the unconditional build). When a trim actually
happens it becomes the delivery: root `score.mscz`/`score.pdf` are the truncated copy (so
`rendered/` shows what ships), the untruncated reviewed tree moves to `semantic/`, and root
`score.musicxml` stays the untruncated semantic master. The measure-level page comparison is built
last, from the delivered tree: `review/sheets/` holds the per-page images and `review-sheets.pdf` at
the delivery root binds them into one A4-landscape file (`--no-sheets` skips it; a failure is a
finding, not a blocker). For patch/render iteration use the `--dev` preset from the flag table above
(it also skips triage packets, the notehead audit and the key-signature audit); it is never a final
delivery. See [`references/review.md`](../references/review.md).

## Known limitations

- Agent/vision facts support page preparation, coverage checks, evidence validation and corrections
  review; delivery still requires per-page review and resolving `unresolved`/`corrections`.
- The notation-patch compiler supports the operations listed above, but a patch's range must be
  explicitly evidenced; `22ma`/`22mb` octave shifts are rejected because MuseScore 4.6 drops size 22 on
  import, and the rendered spanner/bracket still needs visual confirmation.
- Beam reconstruction groups each staff/voice against the effective metre's beat spans (compound and
  asymmetric metres included) through `BeamGrouper`; it does not create cross-staff beams.
- Voice merge keeps tuplets whose durations do not change and leaves the staff unmerged when a tuplet
  note would have to be retimed.
- OMR octave/ledger errors are preserved and reported, not silently corrected.
- MuseScore can crash on schema-valid but importer-hostile XML. Reproduce crashes with the MuseScore
  CLI and bisect them; see [`references/troubleshooting.md`](../references/troubleshooting.md).
- PDF text layers can be garbled; verify extracted metadata against the page image.

## Repository map

```text
SKILL.md                 skill operator contract
scripts/preflight.py     read-only environment probe
scripts/convert.py       PDF -> OMR pages -> scorepipe -> mscz/pdf
scripts/agent_facts.py   prepare/validate/merge agent visual facts
scripts/notation_patches.py  map anchors / apply constrained notation patches
scripts/review.py        page review -> pipeline -> render report
scripts/review_sheet.py  measure-level proof sheets + review-viewer.html
scripts/review_confidence.py  OMR symbol-confidence heat map
scripts/page_probe.py    page/measure probes, crops and audits, triage packets
schemas/                 facts and notation-patch JSON schemas
scorepipe/               the Python pipeline
references/              setup, OMR, facts, delivery references
docs/                    architecture and developer guide
tests/                   regression suite and Lieder corpus
```

## Development

Install the development extra before running the tests:

```bash
python -m pip install -e ".[dev]"
python -m pytest tests -q -p no:cacheprovider
```

The test suite covers pass contracts, fixed-point convergence, MusicXML/mscx verifiers, page
restoration, facts injection, pickup/beam/measure regressions, and the OpenScore Lieder corpus.
When adding a mechanical pass, add its fixture and contract in `tests/test_pass_sanity.py`.
