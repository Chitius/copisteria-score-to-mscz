<div align="right">

[中文](README.md) · **English**

</div>

# copisteria-score-to-mscz

[![License: MIT](https://img.shields.io/badge/License-MIT-0f766e.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-2563eb.svg)](pyproject.toml)
[![Local Core: $0 API](https://img.shields.io/badge/Local_Core-%240_API-16a34a.svg)](#workflow)
[![Outputs: MusicXML · MSCZ · PDF · MIDI](https://img.shields.io/badge/Outputs-MusicXML_%C2%B7_MSCZ_%C2%B7_PDF_%C2%B7_MIDI-1f2329.svg)](#what-you-get)

**Convert printed staff-notation PDFs into editable MusicXML, MuseScore 4 (`.mscz`), PDF, and MIDI — with an offline optical-wipe proof viewer and targeted flagged-measure triage packets.**

Recognition, compiler-grade structural repair, MuseScore display-layer cleanup, and rendering all run locally (**$0 external API cost for the core pipeline**). The goal is a **reliable, auditable, directly editable score** that focuses human or AI reviewer attention exclusively on the small fraction of bars that actually need it.

---

## Highlights

- **Compiler-grade fixed-point pipeline (MIT · lightweight deps)**: 61 mechanical passes (plus one read-only analysis pass), each declaring single-property ownership and a monotone measure, run to a fixed point with hash-carried convergence and read-only verifiers backed by 1,500+ automated contract tests (no sounding note may silently disappear, and pitches are never guessed). Core Python dependencies are only `pillow` and `numpy`.
- **Deep MuseScore 4 `.mscx` display-layer repair**: Fixes real MuseScore import issues directly on `.mscx` — hidden real rests, padding voices, Italian tempo objects, `cresc. ----` dashed line styling, SMuFL metronome noteheads, and octave-shift playback consistency — while keeping `score.musicxml` as the untruncated semantic master.
- **Zero-dependency offline optical-wipe viewer (`review-viewer.html`)**: Opens locally in any modern browser with no backend server or CDN. Provides **synced side-by-side**, **full-page curtain / opacity / red-cyan overlay**, and **measure-aligned optical wipe** (automatically aligns a single bar across scan and delivered render even when system breaks differ), plus one-click export of `triage-selection.json`.
- **Surgical refinement loop for the 5%–10% flagged bars**: `review.py` automatically packages P0/P1 flagged bars (length mismatches, verifier failures, red proof-sheet measures, notehead-audit gaps) into `review/triage/` with zoomed clean crops, delivered render crops, and compact XML context — paired with 20 constrained notation patch ops and beat-conserving `measure-replace`.
- **Multi-format & multi-part exports**: Supports `--export-midi`, `--export-parts` (per-part MusicXML & `.mscz`), `--concert-score` (concert-pitch C-score), and explicit `--part-map` alignment for multi-part scores that omit silent staves on later pages.

---

## Recognition core: [copisteria](https://github.com/kobimusic/copisteria)

This project starts from the per-page recognition output of **[copisteria](https://github.com/kobimusic/copisteria)** (KobiMusic, Apache-2.0). Built for real-world scanned scores, copisteria turns page images into MusicXML: a symbol detector recognizes 270 classes of notation, and an evidence transformer reasons over whole-page context to determine pitch, voice, onsets, rhythm, key signatures, and time signatures. Beyond MusicXML, it also emits per-symbol reading evidence and inspectable HTML pages.

The upstream [OMR-NED benchmark](https://github.com/kobimusic/copisteria#benchmark) reports the following results on real scanned sets; numbers are **error rates — lower is better**:

| System                | String quartet (252 pages) | Art song (55 pages) | Piano score (112 pages) |
| --------------------- | -------------------------: | ------------------: | ----------------------: |
| **copista-28m** |             **8.6%** |     **16.9%** |         **31.5%** |
| copista-2m            |                      11.1% |               17.0% |                   34.3% |
| Audiveris 5.11        |                      66.9% |               51.8% |                   62.6% |

Upstream also reports an 11.3% error rate for copista-28m across 735 pages pooled from five datasets. These numbers describe **copisteria itself and the upstream evaluation protocol**, not the accuracy of this project after repair.

This project takes over those per-page drafts: attaching non-invasive in-process runtime hooks (without modifying upstream source), merging full scores, repairing structure and display layers, exporting `.mscz` / PDF / MIDI / parts, and generating interactive and printable review materials. If you only need raw OMR output or want to study the recognition model, use copisteria directly.

---

## See the effect first: what happens after the OMR draft

Below is the demo score, m16–18, showing the original score, the raw OMR MusicXML, and the repaired MusicXML side by side. Both XML files are rendered directly by MuseScore; the original spans a page turn here, so the first group includes two systems.

![Single-system comparison of the original, raw OMR MusicXML, and repaired MusicXML](docs/images/demo-omr-xml.png)

This excerpt mainly demonstrates **beam-grouping and local layout cleanup** — for example, the left hand in m16 and m18 is re-beamed by beat, the redundant page-boundary clef at the end of m17 is removed, and the slur over m18 is restored. It is not proof of recognition accuracy; pitch, voice, and other differences between the original and the result still require human verification. Measure durations, ties, and post-import MuseScore structure are checked separately by the reports and review tools.

It **never changes pitches by guesswork**. Titles, tempo marks, and supplementary notation are injected through evidence-backed facts or constrained patches.

---

## Compare against the original — don't blindly trust the recognition

Delivery generates two complementary review entry points by default:

- **`review-viewer.html`** (offline interactive viewer): Double-click in any browser for **synced side-by-side highlighting**, **full-page curtain / opacity / red-cyan overlay**, and **measure-aligned optical wipe**, with a prioritized issue sidebar and `triage-selection.json` export.
- **`review-sheets.pdf`** (printable & archival): The delivered score rendering on the left (`score.mscz` when available, else repaired `score.musicxml`, paginated to match the scan pages) and the original scan on the right; matching measures share the same number and color.

![Page-by-page measure comparison: rendering on the left, original scan on the right](docs/images/demo-3-final.png)

- Red and yellow indicate review priority tiers — they do not mean the system has judged a bar wrong.
- `≠` marks a measure-duration mismatch; an uncolored measure is not proof of correctness either.
- `review/confidence/` provides symbol-level heatmaps; `review/triage/` automatically bundles zoomed clean crops, 5-line color staff guides, render crops, and XML context for P0/P1 flagged bars.

---

## What you get

| File / Directory                                             | Purpose                                                                                                  |
| ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------- |
| `score.mscz`                                               | Display-repaired MuseScore 4 score ready to play, edit, and re-layout                                    |
| `score.musicxml`                                           | Merged, repaired, untruncated semantic master importable into any notation app                           |
| `score.pdf`                                                | Rendered copy of the delivered score                                                                     |
| `review-viewer.html`                                       | **Offline interactive optical-wipe proof viewer** (side-by-side, page/measure wipe, triage export) |
| `review-sheets.pdf`                                        | Measure-by-measure comparison PDF for every page                                                         |
| `review/triage/`                                           | Auto-packaged zoomed clean + 5-line staff-guide crops and XML context for flagged measures               |
| `known-defects.md`                                         | A generated "known defects" table (unresolved, undetected noteheads, inferred ties, trims, findings) that a delivery note can cite directly |
| `score.mid` / `parts/` / `score-concert.musicxml`      | Optional exports via `--export-midi` / `--export-parts` / `--concert-score`                        |
| `report.json` / `review-report.json` / `delivery.json` | Repair traces, read-only verifier results, page coverage, notehead audit, and blockers                   |
| `work/copisteria/`                                         | Raw per-page OMR output retained for full audit traceability                                             |

A full delivery also keeps the `mechanical/` baseline and, when needed, an editable `forced-truncation/` copy for comparison. The truncated copy is not the semantic master; see [`references/delivery.md`](references/delivery.md).

---

## Workflow

```text
PDF
  → per-page recognition by copisteria + non-invasive scorepipe runtime hooks (staff/position guards, rapid runs, triplets, two-note tremolos)
  → per-page MusicXML + symbol confidence (optional --part-map for omitted resting staves)
  → scorepipe structural fixpoint (merge, voices, durations, beams, cross-page ties/slurs)
  → facts, constrained notation patches, and beat-conserving measure-replace (optional, evidence-backed)
  → MusicXML semantic master (optional --concert-score / --export-parts)
  → MuseScore 4: .mscz display fixpoint + score.pdf (optional --export-midi)
  → read-only validation + review-sheets.pdf + review-viewer.html + review/triage/ packets
```

The runtime hooks (`scorepipe/omr_hooks/`) attach non-invasively in process without modifying the upstream `copisteria` checkout, and can be disabled with `--no-omr-hooks` to compare against raw upstream output. The repair stages iterate to a fixed point and are checked by independent read-only verifiers; a zero exit code does not replace visual inspection.

---

## Quick start

### 1. Prepare dependencies & diagnose environment

- **Python 3.10+**: runs this project.
- **[copisteria](https://github.com/kobimusic/copisteria) and model weights**: handles OMR; set up in its own Python environment per upstream docs.
- **MuseScore 4**: generates `.mscz`, renders PDF, and exports MIDI.
- **poppler**: provides `pdfinfo`, `pdftoppm`, `pdfimages` (plus `pdftotext` and `pdftocairo` for vector-PDF forensics).

`preflight.py` is **strictly read-only** — it downloads nothing, installs nothing, and never modifies your PDF. Pass `--doctor` to print OS-specific install and setup commands for any missing tool:

```bash
git clone https://github.com/Chitius/copisteria-score-to-mscz.git
cd copisteria-score-to-mscz
python -m pip install -e .

# Diagnose missing tools and print OS-specific setup instructions:
python scripts/preflight.py --doctor

# When copisteria lives in its own venv, record paths once into env.local.json:
python scripts/preflight.py \
  --omr-python "path/to/.venv-copisteria/Scripts/python.exe" \
  --repo "path/to/copisteria" \
  --save env.local.json
```

`env.local.json` stores only local tool paths, is ignored by Git, and must not be committed; subsequent `convert.py`, `review.py`, and `review_sheet.py` runs pick it up automatically. See [`references/environment.md`](references/environment.md).

### 2. Generate a local draft from a PDF ($0 API cost)

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" \
  --title "Title" --composer "Composer"
```

This runs per-page OMR, merge/repair, and rendering. Pass `--device cuda` on NVIDIA GPUs, `--detector 2m` for the lighter detector, or `--range 1-2` for a quick test; add `--export-midi --export-parts --concert-score` when you also want MIDI, split parts, or a concert-pitch C-score.

### 3. Generate review viewer, triage packets, and delivery folder

If you do not have per-page facts yet, start with the mechanical baseline:

```bash
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --skip-facts --title "Title" --composer "Composer" --outdir "review/score"
```

Open `review/score/review-viewer.html` (or `review-sheets.pdf`) to inspect, and review `review/score/review/triage/manifest.json` for the zoomed clean + 5-line staff-guide packets of any P0/P1 flagged measures. `--skip-facts` skips per-page agent facts while still injecting explicit CLI credits; do not describe that run as fully human-reviewed.

For a full evidence-backed review and targeted refinement:

```bash
# 1. Prepare page images and manifest
python scripts/agent_facts.py prepare --pdf "score.pdf" --outdir review/facts

# 2. Optional: repackage measures manually flagged in review-viewer.html
python scripts/page_probe.py triage --musicxml out/score/score.musicxml \
  --sheets-dir review/score/review/sheets --selection triage-selection.json -o review/triage

# 3. Validate/merge facts, accept proposals, and run formal review
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --facts-dir "review/facts" --outdir "review/score"
```

If you only need MusicXML, process an existing per-page directory directly (pass `--part-map part-map.json` for scores with omitted resting staves):

```bash
python -m scorepipe.cli "out/score/work/copisteria" -o "out/score/score.musicxml"
```

---

## Facts, patches, surgical corrections, and AI assistants

- **facts**: inject explicit facts such as title, composer, tempo, rehearsal marks, and multi-part instrument metadata (`parts`); every item requires a page number and visual evidence. See [`references/facts.md`](references/facts.md).
- **20 constrained notation patch ops**: anchor-based `ottava` (8va/8vb/15ma/15mb, including single-chord same-beat), `tuplet`, `chord-normalize`, `clef`, `key`, `pedal`, `wedge` (hairpin), `dynamic`, `repeat`, `volta`, `fermata`, `navigation` (`segno`/`coda`), `ornament` (trill/mordent/turn/tremolo), `glissando`, `arpeggio` (including cross-staff), `parentheses`, `lyric` (syllables/hyphens/extenders), `harmony` (chord symbols), and exact add/replace/remove `tie` / `slur` pairs. See [`references/notation-patches.md`](references/notation-patches.md).
- **Controlled corrections (including `measure-replace`)**: human-accepted `pitch`, `octave`, `duration`, `delete`, `add`, and single-staff `measure-replace` for severely mangled bars (enforces exact `Fraction` beat conservation, automatically scales local `<divisions>` for tuplets such as quintuplets, and preserves untouched sibling staves plus the non-note content of the bar: chord symbols, figured bass and mid-bar barlines).
- **AI assistants**: [`SKILL.md`](SKILL.md) defines the operational contract: local draft first → targeted inspection of flagged triage packets with 5-line staff guides → human acceptance → verified re-render. Proposals are never treated as accepted without explicit promotion.

---

## Scope and limitations

- Targets **printed staff notation**, with **single-`<part>` scores** (grand-staff piano and solo-line parts) as the primary stable path.
- **Multi-`<part>` scores (experimental)**: supports voice + piano art songs, small ensembles, and band scores, including explicit `--part-map` omitted-staff alignment, per-part repair/truncation, concert-pitch C-score and split parts export, automatic GM drumset mapping with cymbal `x` noteheads, and `facts.json` `parts` instrument assignment. Complex drum tuplets and non-Western instrument labels still require review in `review-viewer.html` / `review-sheets.pdf`. Handwritten scores, numbered notation (jianpu), and tablature are not validated.
- OMR can still produce octave, ledger-line, voice, rest, and dense-chord errors. Passing structural validation does not prove pitches are right — **human review is not optional**.
- The PDF text layer may be misaligned or garbled; titles, composer, and tempo must come from visual page evidence.
- Processes one score at a time; no built-in batch runner. Skewed, perspective-distorted, or low-resolution scans degrade recognition quality.

---

## Development and documentation

- [`SKILL.md`](SKILL.md): operational contract for agents/operators.
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) and [`docs/DESIGN.md`](docs/DESIGN.md): compiler-style architecture and development notes.
- [`references/`](references/): detailed references on environment, OMR, facts, review, and delivery.
- Install dev dependencies with `python -m pip install -e ".[dev]"`; run tests with `python -m pytest tests -q -p no:cacheprovider`.
- When filing an issue, include the page/measure number, the corresponding comparison page, and that page's OMR `reading.json`; do not attach local configuration such as `env.local.json`.

---

## License and acknowledgments

This project is released under the [MIT License](LICENSE).

OMR is performed by **[copisteria](https://github.com/kobimusic/copisteria)** (KobiMusic, Apache-2.0); this project handles the non-invasive hooks, merging, compiler-grade structural and display-layer repair, interactive review, and delivery. Thanks to the upstream authors for open-sourcing their work — see [`NOTICE`](NOTICE) for attribution. `.mscz`, PDF, and MIDI export use MuseScore 4; PDF page processing and vector forensics use poppler.
