# Agent review and proposal protocol

This is the operational contract and visual-review methodology for an agent doing score review.
The agent is a **producer**: it inspects source page images and read-only score excerpts, and writes
review JSON. It never edits MusicXML, `.mscz`, or `.mscx` in place.

## Inputs

- `prepare` output in its `--outdir`: `page-*.png` (or the PNGs passed with `--images`), `instructions.md`,
  and `manifest.json` (recording `pdf_sha256`, `dpi`, and each page's pixel `width`/`height`);
- `score-map.json` from `scripts/notation_patches.py map` (includes `musicxml_sha256`);
- per-page `<review>` XML excerpts or `--summary` from `scripts/page_probe.py excerpt`
  (effective `<inherited-attributes>` + measure summaries + the MusicXML digest, plus the PDF
  digest when `--pdf` is passed);
- optional `review-sheets.pdf` / `work/pages/*.dets_*.json` detection caches / text-layer facts.

Do not use the repaired `.mscz` as the only source of truth for printed marks; always compare
against the source PDF page.

## Standard visual review loop (4 stages)

Follow this coarse-to-fine loop on every page. It works uniformly on clean vector exports and
noisy/skewed scans without assuming straight staff lines or high-DPI scans:

1. **Page context first (semantic + provenance)**:
   - Read `manifest.json` and copy `pdf_sha256` into `producer.pdf_sha256`.
   - Run `page_probe.py survey --musicxml ... --page-xml-dir ...` once for a whole-score overview
     (measure count, time/key timeline, existing directions/octave-shifts, and tuplet summary), and
     `page_probe.py excerpt --musicxml ... --page-xml-dir ... --page N --summary` per page before
     touching pixels.
   - **Check before adding**: before proposing any `dynamic`, `ottava`, `pedal`, or `wedge` patch,
     run `page_probe.py directions` (or `spanners` on `.mscz`) to confirm OMR has not already
     emitted the mark. Use `mode: "replace"` to adjust an existing mark. Only `dynamic` and
     `ottava` refuse a blind `mode: "add"` when an overlapping/same-position mark already exists;
     `pedal` and `wedge` validate the mode value alone, so the `directions`/`spanners` check above
     is what protects you there.
2. **Coarse-to-fine visual measurement**:
   - **Vector PDF: list the marks, do not hunt for them.** `python scripts/agent_facts.py draft --pdf score.pdf --pages-dir review/facts --dets-dir ... --musicxml-dir ... --musicxml out/score/score.musicxml --printed-offset N -o review/facts/draft.json` reads every mark the text layer carries (rehearsal letters, tempo and metronome words, `rit.`/`rall.`, `cresc.`/`dim.`, dynamics), places each in its bar and compares it with the score. `--musicxml` is the tree to check against: the mechanical baseline or the `convert.py` output before facts, i.e. what the OMR produced. Each entry is one of: `present` (already in the score -- verify, add nothing), `present-as-text` (the OMR wrote the words as plain staff text, so `rit.`, a rehearsal letter or a `cresc.` line still needs a fact), `missing` / `nearby` (the print has it and the score does not, or has it only one bar away; a dynamic is proposed as a `dynamic` patch and is never a text mark). `confirm-then-...` means the placement was uncertain (repaired cell, gap between systems) and the crop must decide. Every suggestion is `proposed`; check it against a `crop` before it enters a facts or patches file.

     `--facts-out DIR` writes the suggested text marks as `agent-pageNN.json` skeletons (existing files are kept; a page with nothing to suggest still gets an empty file, because `merge --pages N` refuses partial coverage). `draft` exits 0 even when entries still need a look — pass `--fail-on-low-confidence` if a pipeline should stop on them.

     `draft` also lists the notehead parentheses the page prints (`kind: parentheses`), with the pitch read from the staff lines and, when the bar holds exactly one note of that pitch, a ready `parentheses` patch; otherwise it asks for a crop first. Credit lines that name no role (a title, a subtitle, a composer's name set apart from its label) are listed with type `unassigned` so they can be typed by hand — they are never written into a facts file. Performance words that are neither dynamics nor spanners — `r.h.`/`l.h.`, `sempre`, `leggiero`, `loco`, `sub.`, `più` — are listed with kind `expression` and proposed as plain staff text; the OMR usually drops them and nothing else in the pipeline notices, and `loco` carries `literal_text: true` because the facts validator would otherwise read it as an ottava term.
   - **List what the page prints before hunting for it.** `python scripts/page_probe.py glyphs --pdf score.pdf --dets-dir out/score/work/pages --musicxml-dir out/score/work/copisteria` counts every music-font glyph of a vector PDF (noteheads, parentheses, staccato dots, ottava numerals, pedal marks, rests) and places the rare ones in the score: `U+E0F5 -> m62@~2.4 staff 1 (on-staff)`. That one table is the evidence list for parentheses, ottava and articulation marks; `--codepoints E0A4` positions a common glyph too. It is proposed evidence: confirm with a `crop`, then write the patch.
   - **Read the notehead audit's located lines.** `page_probe.py notehead-audit --pdf score.pdf --musicxml score.musicxml --page-xml-dir out/score/work/copisteria --dets-dir out/score/work/pages` pairs every printed notehead with an OMR detection and names the ones without one, with their measure (`p01 x=517.7 y=1310.2 U+E0A4  m7@~1.4 staff 2 (on-staff)  bbox [512, 1298, 523, 1322]`). Such a notehead is printed but absent from the score: confirm it with a `crop`, read its pitch from the staff lines, and restore it with an `add` correction (`references/facts.md`). The beat is an estimate from x; check the onset against `events` before writing the anchor. A notehead between two staves is attributed to the nearer staff; when it is close to both, `staff_ambiguous` is set and `--emit-corrections` sends it to `needs_crop` instead of guessing a pitch.
   - Run `page_probe.py measures` once per page before locating any mark: it lists each system and its numbered measure cells with barline x positions, so a word or detection box is placed with `page_probe.py place` instead of by grouping barline boxes by hand. `--musicxml-dir` numbers the cells from the score's first measure and checks the page's count; `--pdf` (vector PDF) anchors every system with its printed bar number, so a missed barline no longer shifts later numbers; `--printed-offset` applies `facts.numbering`. Always pass `--dets-dir`: without it the barlines are read from ink, and a dense page splits into several times too many cells.
   - `place` answers system, staff, measure, the share of the bar (`x_fraction`) and an estimated beat. The estimate is linear in the bar and engraving is not: use it to pick the anchor, then confirm the beat with `events`/`excerpt`. A rehearsal mark, tempo word or bar number sits just left of the barline it belongs to: pass its full `--bbox` so the box's right edge anchors it to the bar that barline starts, and `--placement above` when it is printed above a system. A point in the gap between two systems names both candidates (`alternative`); cells marked `inferred` had a boundary repaired and should be checked in a crop.
   - Run full-page `page_probe.py grid` (defaults to `pdf-points` matching `prepare`'s `dpi`) to
     read coarse `[x0, y0, x1, y1]` windows for titles, tempo/pedal words, dynamics, or suspect bars.
   - Run `page_probe.py crop --zoom 2` on any small or faint mark (e.g. `8va`, `rit.`, accidentals)
     to confirm it with your own eyes.
   - Run `page_probe.py ink-bbox` (or `columns` for horizontal glyph clusters) inside that window to
     measure the tight evidence `bbox`. Never eyeball `bbox` numbers.
3. **Musical anchor alignment (for patches & corrections)**:
   - When proposing `ottava`, `pedal`, `wedge`, `tuplet`, or `corrections`, inspect
     `page_probe.py excerpt --measures A-B` and `score-map.json` for exact
     `measure` / `beat` / `staff` / `voice` / `pitch` anchors.
   - If you need to align a small printed mark (like an `8` or hairpin tip) to specific noteheads,
     use `page_probe.py notes` or `annotate` with the page's `dets*.json`.
   - Bind top-level `"source_pdf_sha256"` and `"musicxml_sha256"` in `patches.json`.
4. **Validation & post-render comparison**:
   - Run `scripts/agent_facts.py validate` (with `--dets-dir` and `--strict-bbox`) per page, then
     `merge --strict-bbox`.
   - After human acceptance and re-rendering, inspect `review-sheets.pdf` and use
     `page_probe.py stack` (passing `--src-bbox-space` / `--dst-bbox-space` when mixing spaces) to
     compare source and delivered crops top-over-bottom.

## `page_probe.py` quick reference

Every subcommand also takes `-o FILE` **before** the subcommand (`page_probe.py -o notes.json notes …`):
everything it prints is then written to that file as UTF-8, which keeps Japanese paths and music
glyphs intact on a GBK console and works for the subcommands that have no `-o` of their own. A
`*.json` output name implies `--json` **on the subcommands that have that flag** (and says so on
stderr); `crop`, `ruler`, `grid`, `annotate`, `stack` and `mscx` have no `--json`, so there the file
holds plain text — check before `json.load`.

Options are never abbreviated: `--musicxml` is not a spelling of `--musicxml-dir`, and using one
where the subcommand does not take it fails with the name of the flag that subcommand accepts.

Every path a probe needs can also come from the delivery directory itself:

```bash
python scripts/page_probe.py --run review/score survey --json
python scripts/page_probe.py crop --run review/score --page 3 --bbox "100,200,300,400" -o crop.png
```

`--run DIR` (on either side of the subcommand) reads `DIR/delivery.json` and the standard `work/`
layout, then fills only the paths that subcommand accepts and the command line did not already
name; the resolved mapping is printed on stderr. Page images and the per-page OMR MusicXML are two
different answers, so each has its own flag: `--images-dir` (alias `--pages-dir`) holds the page
PNGs, `--page-xml-dir` (also accepts `--pages-dir`) the per-page MusicXML. Where a subcommand has
only one of the three, `--pages-dir` fills it: on `notes` and `key-audit` it aliases `--dets-dir`, on
`excerpt` and `notehead-audit` it aliases `--page-xml-dir` — the flag always means "whichever page
directory this subcommand needs".

| Review task | Subcommand | Typical flags |
|---|---|---|
| Whole-score survey (meters, keys, directions, tuplets) | `survey` | `--musicxml ... [--page-xml-dir ...] [--json]` |
| Check if OMR already emitted a mark (avoid duplicate add) | `directions` / `spanners` | `directions --musicxml ... [--kind octave-shift\|dynamics]` / `spanners --mscz ...` |
| Page attributes & measure summary | `excerpt` | `--musicxml ... --page-xml-dir ... --page N [--measures A-B] --summary` |
| Exact XML for suspect bars | `excerpt` | `--musicxml ... --measures A-B [--page N] [-o out.xml]` |
| Detect staff systems & crop boxes | `systems` | `--pages-dir ... --page N [--json]` |
| Systems and numbered measure cells of a page (barline x positions) | `measures` | `--pages-dir review/facts --page N --dets-dir out/score/work/pages --musicxml-dir out/score/work/copisteria [--pdf score.pdf --printed-offset 1] [--json -o page-N.layout.json]` |
| Which system / staff / measure a page coordinate is in | `place` | `--pages-dir review/facts --page N --dets-dir ... --musicxml-dir ... [--pdf score.pdf] (--bbox "X0,Y0,X1,Y1" \| --x X --y Y \| --points "x,y;x,y") [--placement above\|below] [--json]` |
| Coarse X+Y coordinate lookup | `grid` | `--pages-dir ... --page N [--step 100] -o grid.png` |
| Zoomed visual check (with optional 5-line color staff guides) | `crop` | `--images-dir ... --page N (--bbox "X0,Y0,X1,Y1" \| --system N) --zoom 2 [--staff-guides] -o crop.png` |
| The same crop taken from a **rendered** PDF (did the injected mark land?) | `crop` | `--pdf-render score.pdf --render-page N --render-dpi 150 --bbox "X0,Y0,X1,Y1" -o crop.png` |
| Flagged-measure triage packets (clean + staff-guide crops & XML context for P0/P1 bars only; `--rescan` adds 3-view OMR consensus) | `triage` | `--musicxml score.musicxml [--sheets-dir review/sheets] [--report review-report.json] [--selection triage-selection.json] [--measures "79,90-91"] [--rescan] -o review/triage` |
| System-strip OMR re-detection for bitmap scans and dense scores (surfaces missed `ottava`/`dynamic`/`pedal` marks; `--emit-patches` writes draft `ottava` proposals) | `rescan` | `--run review/score [--page N] [--multi-view] [--emit-patches patches.json] [--json]` |
| One measure of the **delivered** score, from the proof sheets' paginated render | `crop` / `atlas` | `crop --render-dir review/score/review/sheets/_render/_score --measure N --zoom 2 -o m.png`; `atlas --render-dir ... [--pages-dir ...]` lists every measure's box (that render is one full page per scan page and can be a 30-inch tall page when the normal render's page count disagrees — read the boxes from `atlas`, never guess windows on it) |
| Tight evidence `bbox` | `ink-bbox` | `--pages-dir ... --page N --bbox "X0,Y0,X1,Y1" --json` (`clipped: true` means the ink reached the window edge: widen it, the box is the window) |
| Horizontal glyph positions (e.g. `8`) | `columns` | `--pages-dir ... --page N --bbox "X0,Y0,X1,Y1" --json` |
| Fine X-axis ruler on a staff band | `ruler` | `--pages-dir ... --page N --bbox "X0,Y0,X1,Y1" --step 50 --zoom 2 -o ruler.png` |
| OMR notehead / barline / octave box query | `notes` | `--dets-dir ... --page N [--bbox-space pdf-points] [--bbox "X0,Y0,X1,Y1"] [--cls-prefix note\|octave\|all] [--json]` |
| OMR detection overlay image | `annotate` | `--pages-dir ... --page N --dets-dir ... -o overlay.png [--bbox ...] [--zoom 2] [--start-measure M]` |
| Top-over-bottom source vs render diff | `stack` | `--src-image ... --dst-image ... (--system N \| --src-system S --dst-system D \| --src-bbox ... --dst-bbox ...) -o stack.png` |
| PDF text-layer words with PDF-point boxes; `--text-only` drops the tokens a music font leaks (noteheads, stems, beaming bars, lone letters), which is how the printed expression words become readable. `--place` adds the system/staff/measure/beat each word is printed in, located by its glyph baseline (needs `--page` and `--images-dir`; a word with no baseline is reported unplaced) | `words` | `--pdf score.pdf [--page N] [--bbox "X0,Y0,X1,Y1"] [--text-only] [--json] [--place --images-dir ... [--dets-dir ...] [--musicxml-dir ...]]` |
| Dashed 8va/15ma brackets and `cresc.`/`rit.` lines, plus solid `Ped.` pedal lines, in a **vector** PDF | `vector-spans` | `--pdf score.pdf --page N [--json]` |
| Printed octave brackets versus the score's own `<octave-shift>` spans (the "which 8va is missing" list); `--emit-patches PATH` writes the uncovered rows as ready `ottava` patches (segments of one stroke merged, `cresc.`/`rit.` lines excluded), still a proposal to confirm with a crop | `ottava-audit` | `--pdf score.pdf --pages-dir review/facts --musicxml score.musicxml [--musicxml-dir out/score/work/copisteria --dets-dir out/score/work/pages] [--emit-patches patches.json] [--json]` |
| Printed tuplet numerals (3/5/6/7/9/11/13) versus the measures the score marks as tuplets; numerals outside every system (footer page numbers, credits) land in `ignored`, not in the missing list. `--emit-patches PATH` proposes a `tuplet` patch when the bar holds exactly that many equal notes in one voice, and puts every other numeral in `skipped` with the counts a `span-replace` needs | `tuplets-audit` | `--pdf score.pdf --images-dir review/facts --musicxml score.musicxml [--musicxml-dir ... --dets-dir ...] [--emit-patches patches.json] [--json]` |
| Every direction of a score, with the tick it plays at | `directions` | `--musicxml ... [--measure A-B] [--kind octave-shift] [--json]` |
| One measure's element stream: cursor, notes, directions, backups | `events` | `--musicxml ... --measure N [--json]` |
| Spanner start and end, in measures and beats | `spanners` | `--mscz score.mscz [--measure A-B] [--json]` |
| Tuplet ratios the score contains | `tuplets` | `--mscz score.mscz [--json]` |
| Vector-PDF notehead count audit (SMuFL, MuseScore 2, and the legacy Chaconne/Opus code points `œ`/`˙`/`w`); with `--dets-dir`, the printed noteheads the OMR never detected and their measure, staff-wise pitch (from the staff lines plus the clef and key in force), and with `--emit-corrections PATH` the ones restoreable as a chord member as proposed `add` corrections (the rest go to `needs_crop` with the reason and, when the onset was ambiguous, the `candidates` a crop has to choose from) | `notehead-audit` | `--pdf score.pdf [--musicxml score.musicxml --page-xml-dir ... --dets-dir out/score/work/pages] [--emit-corrections corrections.json] [--json]` |
| Printed **key-signature glyphs** versus the key each measure is in. A signature is printed at a system start and where the key changes; a `keySig_*` detection anywhere else is judged: identical to the key in force → `redundant-mid-system` (a chord's accidentals read as a key signature, which is how a bar ends up sounding one key off while the verifier stays clean), a key the score never changes to → `unrecorded-key-change` (a lost key change), and a system-start glyph that disagrees with the measure's key → `system-start-key-mismatch`. Overlapping duplicate boxes for one printed glyph are merged. Advisory evidence only: nothing is proposed or patched | `key-audit` | `--pages-dir out/score/work/pages [--page N] [--dets-dir ... --musicxml-dir out/score/work/copisteria] --musicxml out/score/score.musicxml [--json -o key-audit.json]` |
| Inventory of the music-font glyphs a vector PDF prints; positions and measure of the rare ones | `glyphs` | `--pdf score.pdf [--page N] [--codepoints E0F5,E0F6] [--max-count 20] [--dets-dir ... --musicxml-dir ...] [--json -o glyphs.json]` |

`glyphs` reads the codepoints from the text layer (exact in x) and each glyph's true y from the
page's SVG, where every glyph is a `<use>` at its baseline; only the `<use>` elements inside the
word's own box count, so the clefs stacked at the left margin of every system stay apart.  A word
that carries several glyphs (a chord's noteheads, the numeral above a chord) shares one box and
reports every baseline in it; the placed result names the staff of each.

`vector-spans` reads only vector PDFs (MuseScore/Finale exports) and only with poppler; a scan
reports `vector layer NO` and says so — that is *not* "the page has no 8va". Every span it lists is
**proposed evidence** with a PDF-point bbox: the text-layer anchor (an ottava numeral glyph, a
`cresc.`/`rit.` word, or a `Ped.` glyph) paired with the line that starts 0–6 pt after it. 8va and
8vb print the same numeral "8", so the report also says which side of the staff the line sits on
(`above`/`below`); confirm it with `crop`, map x to measure/beat anchors with `excerpt`, then write
the patch or the `dashes`/`gradual` mark yourself.  Pedal lines are solid; a solid line cannot be
found by x alone (MuseScore cuts the staff into fragments that start right after most glyphs), so a
pedal line is accepted only when the stroke is tied to the `Ped.` glyph's baseline and lies off the
staff — measured 0 false positives with every word of twelve real pages treated as a `Ped.`.
`UNRESOLVED` rows (anchors without exactly one line, a `Ped.` with no line — the asterisk style,
pedal lines of an export the probe does not know, e.g. MuseScore 3) must be reviewed by eye.
Measured on the pedal rule: every word of twelve real pages treated as a `Ped.` anchor produced
0 false positives in 6821 candidates, and all seven hooked, continued and plain pedal lines of five
MuseScore 4 mock files were found. MuseScore 3 pedal lines are unverified (no sample yet), so a miss
there stays `UNRESOLVED`; a `cresc.` word is matched as `line-word` and never mistaken for an ottava.

## Coordinate-space, credit, and provenance discipline

- **Coordinate space**: `pdf-points` (the default) matches `prepare`'s `page-*.png` at
  `manifest.json`'s `dpi` (default `150`). If you measure pixels on another image (e.g. a 300-DPI
  `work/pages/*.png`), you **must** declare `"bbox_space": "image-px"` on that item; never mix the
  two silently.

  | Source | Units | Can be trusted in |
  |---|---|---|
  | `prepare`'s `page-N.png`, `crop`/`grid`/`ruler` with `--bbox-space pdf-points` | PDF points | x and y |
  | OMR `dets*.json` boxes (`notes`, `annotate` with `--bbox-space image-px`) | pixels of the OMR raster (300 dpi on A4, lower when `page_render_dpi` caps an oversized page) | x and y, in that raster |
  | the same boxes with `--bbox-space pdf-points` | PDF points | x and y |
  | `words` / `pdftotext -bbox` boxes | PDF points | x only: y is the font box (81.7 pt tall on a MuseScore 3 export, 30–40 pt off on MuseScore 4) |
  | `glyphs` positions, `vector-spans` anchors and lines | PDF points | x and y (y is the glyph's SVG baseline) |
  | `measures` / `place` cells | PDF points | x and y once `--dets-dir` is given; without it the barlines come from ink |

  Always pass `--dets-dir` to `measures` and `place`, whichever page image you probe.
- **Printed credits**: Preserve printed role prefixes verbatim in `credits[].text` (e.g.
  `"Composed by: <composer>"`, `"Arranged by: <arranger>"`), and set `"justify": "left" | "center" | "right"`
  to match the page layout (left-aligned credits land in MuseScore's `poet` slot, separate from
  right-aligned `composer`).
- **Source hashes**: Always record `producer.pdf_sha256` on facts and `source_pdf_sha256` +
  `musicxml_sha256` on patches so stale files are caught before injection/application.

## Output files

```text
review/facts/agent-page01.json
review/facts/agent-page02.json
...
```

Each file declares `producer.pages` containing the page it actually reviewed. The merge step
rejects missing coverage.

## Proposal shapes

Correction (pitch/rhythm review):

```json
{"measure": 30, "beat": 3.5, "staff": 1, "from": "C8", "to": "C7",
 "status": "proposed", "page": 2, "bbox": [820, 1260, 1020, 1310], "bbox_space": "image-px",
 "evidence": "ledger-line octave looks one too high", "confidence": 0.4}
```

Notation patch (`ottava` / `tuplet` / etc.): see [`notation-patches.md`](notation-patches.md). The
`start`/`end` must name a real measure/beat and, for tuplets, the first/last note pitch. A `tuplet`
patch must also carry `note_count` and `span_beats` — both are required by the schema and validated;
read them from the score's notes, never from a bad bar length.

## Hand-off and acceptance

Run:

```bash
python scripts/agent_facts.py validate --facts review/facts/agent-page01.json --pages N \
  --dets-dir out/score/work/pages --strict-bbox
python scripts/agent_facts.py merge --parts review/facts/agent-page*.json --pages N \
  --dets-dir out/score/work/pages --strict-bbox -o review/facts/facts.json
python scripts/notation_patches.py accept --patches review/patches.json \
  --musicxml out/score/score.musicxml --pdf score.pdf --indices 0 --reviewer "name" \
  -o review/patches.accepted.json
```

`merge` writes `facts-corrections.json` and `facts-report.json` (including `bbox_warnings`;
`--strict-bbox` fails on warnings). A missing page, `unresolved` item, hash mismatch, or proposed
correction blocks the default review. Acceptance is an explicit human step; then run
`scripts/review.py` and inspect `rendered/`, `review-sheets.pdf`, and `score.pdf`.

## Hard stops & anti-patterns

- Do not edit `.musicxml`, `.mscz`, or `.mscx` directly.
- Do not write throwaway Python scripts to dump `score.musicxml` or crop pages when
  `scripts/page_probe.py` (`excerpt`, `grid`, `crop`, `ink-bbox`, `columns`, `stack`) already does it.
- Do not guess `bbox` coordinates by eye, and do not infer scan measure boxes on skewed/noisy scans.
- Do not strip printed credit prefixes or omit `"bbox_space": "image-px"` when using pixel coords.
- Do not turn a correction into a note/rest edit, and do not set `status: accepted` without a reviewer.
- Do not claim a visual fix without a new render.
- If an anchor/range is ambiguous, leave it `unresolved` rather than expanding it to look plausible.
