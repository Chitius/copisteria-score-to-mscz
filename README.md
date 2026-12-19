<div align="right">

**English** · [中文](README_ZH.md)

</div>

# copisteria-score-to-mscz

[![License: MIT](https://img.shields.io/badge/License-MIT-0f766e.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-2563eb.svg)](pyproject.toml)
[![Outputs: MusicXML · MSCZ · PDF · MIDI](https://img.shields.io/badge/Outputs-MusicXML_%C2%B7_MSCZ_%C2%B7_PDF_%C2%B7_MIDI-1f2329.svg)](#what-you-get)

**Turn staff-notation PDFs into editable MusicXML, MuseScore 4 (`.mscz`), PDF, and MIDI**, and automatically produce review material keyed to recognition confidence. Recognition and repair run in local scripts and a small amount of fine-tuning is done by an AI (**even DeepSeek V4.1 Flash handles it with ease**), so human — or agent — attention lands only on the handful of measures that are genuinely suspect.

This project does not ask an AI to proofread measure by measure, and it does not promise a perfect transcription. It aims at one thing: **lifting the transcription to within the last mile of human (or strong-model) proofreading, as cheaply and quickly as possible.**

### Start right now

If MuseScore 4 is already installed, open your AI assistant (DeepSeek Harness, Codex, etc.) and paste **the prompt below** as-is:

```
Use the Skill at https://github.com/Chitius/copisteria-score-to-mscz to process <local path to your score PDF> and produce the complete delivery set.
```

Measured: DeepSeek V4.1 Flash **handles a \~10-page piano score in roughly 20–30 minutes for about ¥1\~2 at the official API's off-peak rate.** Time and cost both scale with page count and complexity. After the AI is done you can keep talking to it and authorize extra refinement of specific problems.

If you would rather not have the AI keep inspecting and re-editing difficult measures and you care more about turnaround, relax the instruction:

```
Use the Skill at https://github.com/Chitius/copisteria-score-to-mscz to process <local path to your score PDF>. If you hit hard errors, skip the fine repair and just deliver quickly.
```

With that instruction, DeepSeek V4.1 Flash usually finishes in under 10 minutes (many pages can still take longer).

---

## Core features

- **Compiler-style repair pipeline**: 60+ mechanical repair passes iterated to a fixed point, plus read-only verifiers (sounding notes are strictly conserved; pitches are never changed on a guess).
- **Deep display-layer repair on MuseScore 4 `.mscx`**: after the MusicXML import, real display-layer defects are fixed in place — hidden rests, padding voices, Italian tempo objects, `cresc. ----` dashed-line styling, SMuFL code points for metronome notes (so `♩` never prints as a letter), and octave-shift playback consistency.
- **The agent refines only the 5%–10% of difficult measures**: by default, overfull measures, verifier violations, red-flagged confidence, and notehead-count outliers are automatically packed into `review/triage/` (each measure gets a high-resolution crop of the source, a rendered comparison, and XML context). Combined with constrained notation patches and beat-conserving `measure-replace`, this sharply cuts agent proofreading time and cost.
- **Multi-format and multi-part export**: export MIDI, split individual parts, generate a concert-pitch (C) score, and align multi-part full scores across page turns with omitted resting staves.

---

## Recognition core: [copisteria](https://github.com/kobimusic/copisteria)

This project starts from the per-page recognition output of **[copisteria](https://github.com/kobimusic/copisteria)** (KobiMusic, Apache-2.0).

**[copisteria](https://github.com/kobimusic/copisteria)** is built for real scanned scores and turns page images into MusicXML: a symbol detector recognizes 270 classes of notation, then an evidence transformer reasons over whole-page context to decide pitch, voice, onset, rhythm, key signature, and time signature. Beyond MusicXML it also emits per-symbol reading evidence and inspectable HTML pages.

The upstream [OMR-NED benchmark](https://github.com/kobimusic/copisteria#benchmark) reports the following results on real scanned sets; the numbers are **error rates, lower is better**. copista-28m reaches 11.3% across 735 pages pooled from five datasets.

| System                | String quartet (252 pages) | Art song (55 pages) | Piano score (112 pages) |
| --------------------- | -------------------------: | ------------------: | ----------------------: |
| **copista-28m** |             **8.6%** |     **16.9%** |         **31.5%** |
| copista-2m            |                      11.1% |               17.0% |                   34.3% |
| Audiveris 5.11        |                      66.9% |               51.8% |                   62.6% |

> These numbers describe **copisteria itself and the upstream evaluation protocol**, not the accuracy of this project after repair.

This project picks up those per-page drafts: it attaches non-invasive in-process runtime hooks (without touching upstream source), merges the full score, repairs structure and display layers, produces `.mscz` / PDF / MIDI / parts, and ships proofreading aids.

### Measured improvement (OMR-NED benchmark)

On the public **Polish historical piano scans** ([`btrkeks/polish-scores`](https://huggingface.co/datasets/btrkeks/polish-scores), 28 of 112 pages sampled uniformly via `::4`), evaluated with the same [`efficient-musicdiff`](https://github.com/guang-yng/efficient-musicdiff/tree/646bef943f58aba093d467900908a3a455e1beed) pooled OMR-NED (lower is better) and grand-staff-aligned note F1:

| Stage | OMR-NED (All ↓) | Notes+Beams+Voicing ↓ | Pitch+Onset F1 ↑ | Verifiers ↓ (Clean %) |
| --- | ---: | ---: | ---: | ---: |
| Raw `copista-28m` (no deskew / hooks) | 35.09% | 25.92% | 0.7110 | 856 (50.8%) |
| `+ Scan deskew & runtime hooks` | **32.11%** | **22.61%** | 0.7540 | 742 (58.7%) |
| `+ Full scorepipe structural repair` | 33.92% | 23.56% | **0.7541** | **392 (78.4%)** |

> **Protocol note**: This uses the upstream `efficient-musicdiff@646bef94` pooled formula, evaluated over a 28-page stratified subset without Tesseract `.texts.json` sidecars (which explains why raw baseline sits above upstream's 112-page `31.5%`); the second column also includes `Beams | Voicing` (stricter than upstream's notes-and-rests-only `24.7%`). Because Polish ground truth omits dynamics/pedal marks and keeps edition-specific cross-beat beams, full structural repair cuts verifier violations by 54% (78.4% clean measures) while adding minor beam/mark diffs relative to the hook-only stage, still beating raw baseline. On public GitHub renders, Mozart String Quartet K.464 (4 pages) measures **5.40%** OMR-NED, closely matching upstream's rendered quartet figure (`5.8%`); upstream's gated HF Lieder set omits vocal staves and lyrics, so full-score Lieder numbers are not directly listed alongside it.

---

## What happens after the OMR draft

Below is the demo score, m16–18, showing the original score, the raw OMR MusicXML, and the repaired MusicXML. Both XML files are rendered directly by MuseScore.

![Single-system comparison of the original score, the raw OMR MusicXML, and the repaired MusicXML](docs/images/demo-omr-xml.png)

The repair above is produced entirely by the mechanical pipeline. This excerpt mainly demonstrates **beam grouping and local layout cleanup** — for example the bass line in m16/m18 is re-beamed by beat, the redundant page-boundary clef at the end of m17 is removed, and the slur over m18 is restored.

It **never changes pitches on a guess**. Titles, tempo, and supplementary score information can be injected by the agent through evidence-backed facts or constrained patches.

---

## Compare against the original, don't blindly trust the recognition

A delivery generates two proofreading materials that compare against the original score. In the comparison images, **a red measure = low recognition-engine confidence (review it carefully)**, and **a yellow measure = second-lowest confidence (take a quick look)**.

- **`review-sheets.pdf`**: the final delivered score, rendered paginated to match the original scan pages, on the left; the source PDF on the right. The same measure carries the same number and color, and the ones worth a human check are called out first.

![Measure-by-measure comparison per page: rendering on the left, original scan on the right](docs/images/demo-3-final.png)

- **`review-viewer.html`** (a lightweight interactive page): double-click to open. It offers **synced side-by-side highlighting of two pages**, **full-page optical wipe / opacity / red-cyan difference overlay**, **single-measure auto-aligned optical wipe**, and a priority list you can click to jump straight to a problem and export the measures still to fix as `triage-selection.json`.

![Offline review viewer: synced side-by-side, full-page and single-measure wipe, and a priority list of red/yellow bars](docs/images/demo-review-html.png)

- Red and yellow encode different review priorities; they do not mean the system has decided a measure is wrong.
- `≠` means the measure's duration is not legal; **an uncolored measure is not proof of correctness either**.
- `review/confidence/` provides symbol-level heat maps; `review/triage/` automatically bundles high-resolution crops and XML context for P0/P1 high-risk measures.

---

## What you get

| File / Directory                                             | Purpose                                                                                                                                                                    |
| ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `score.mscz`                                               | Display-repaired MuseScore 4 score, ready to play, edit, and re-layout                                                                                                     |
| `score.musicxml`                                           | Merged, repaired, untruncated semantic master file, importable into any notation software                                                                                  |
| `score.pdf`                                                | Rendered copy of the delivered score                                                                                                                                       |
| `review-viewer.html`                                       | Offline interactive optical-wipe proof page (side-by-side / full-page and single-measure wipe / export of the pending-fix list)                                            |
| `review-sheets.pdf`                                        | Measure-by-measure comparison PDF for every page                                                                                                                           |
| `review/triage/`                                           | Targeted deep-read packet generated automatically when high-risk or red-flagged measures exist (high-resolution source crops + five-color staff-line guides + XML context) |
| `known-defects.md`                                         | A "known defects" table generated from the report (unresolved, undetected noteheads, inferred ties, truncations, findings) that a delivery note can cite directly          |
| `score.mid` / `parts/` / `score-concert.musicxml`      | Optional exports: MIDI, separate part package, concert-pitch (C) score (`--export-midi` / `--export-parts` / `--concert-score`)                                      |
| `report.json` / `review-report.json` / `delivery.json` | Repair trace, read-only verification results, page coverage, notehead audit, and blockers                                                                                  |
| `work/copisteria/`                                         | Raw per-page OMR output, kept for full audit traceability                                                                                                                  |

A full delivery also keeps the `mechanical/` mechanical baseline and, where necessary, an editable `forced-truncation/` copy so the changes can be compared. The truncated copy is not the semantic master file; see [`references/delivery.md`](references/delivery.md) for the division of labor.

---

## Workflow

```text
PDF
  → copisteria per-page recognition + scorepipe non-invasive runtime hooks (staff/position guards, fast cross-staff beams, triplets, two-note tremolos)
  → per-page MusicXML + symbol confidence (optional --part-map to align full scores with omitted resting staves)
  → scorepipe structural fixed-point repair (merge, voices, durations, beams, cross-page ties/slurs)
  → facts / constrained notation patches / beat-conserving measure-replace (optional, evidence-backed, traceable)
  → MusicXML semantic master file (optional --concert-score / --export-parts)
  → MuseScore 4: .mscz display-layer fixed-point repair + score.pdf (optional --export-midi)
  → read-only validation + review-sheets.pdf + review-viewer.html + review/triage/ high-risk measure packets
```

The runtime hooks (`scorepipe/omr_hooks/`) are attached in-process and non-invasively without modifying the upstream `copisteria` source; add `--no-omr-hooks` when you want to compare against native output. The repair stage re-runs to a fixed point and the result is then checked by an independent read-only verifier; a command exiting successfully does not mean you can skip the render check.

---

## Quick start

### 1. Prepare dependencies and diagnose the environment

- **Python 3.10+**: runs this project.
- **[copisteria](https://github.com/kobimusic/copisteria) and model weights**: handles OMR; for best results use the maintained [`Chitius/copisteria` `scorepipe` branch](https://github.com/Chitius/copisteria/tree/scorepipe) (native OMR fixes, auto-detected via `FORK_FEATURES`). Stock upstream `kobimusic/copisteria` remains 100% supported — `scorepipe/omr_hooks/` automatically fills in the portable fixes at runtime.
- **MuseScore 4**: generates `.mscz`, renders the PDF, and exports MIDI.
- **poppler**: provides `pdfinfo`, `pdftoppm`, `pdfimages` (plus `pdftotext` and `pdftocairo`, needed for vector-PDF forensics).

`preflight.py` is **strictly read-only**: it does not download models, install system software, or modify the original PDF behind your back. Add `--doctor` and it prints the shortest install-and-configure commands for whatever is missing on the current OS:

```bash
git clone https://github.com/Chitius/copisteria-score-to-mscz.git
cd copisteria-score-to-mscz
python -m pip install -e .

# Diagnose missing dependencies and print platform-specific setup hints:
python scripts/preflight.py --doctor

# When copisteria lives in its own virtual environment, record the paths into env.local.json once:
python scripts/preflight.py \
  --omr-python "path/to/.venv-copisteria/Scripts/python.exe" \
  --repo "path/to/copisteria" \
  --save env.local.json
```

`env.local.json` stores only local tool paths (and is ignored by Git); later `convert.py`, `review.py`, and `review_sheet.py` runs read it automatically. See [`references/environment.md`](references/environment.md) for path configuration.

### 2. Generate a local draft from the PDF

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" \
  --title "Title" --composer "Composer"
```

This step performs per-page OMR, merge-and-repair, and rendering.

+ CPU is usually enough; add `--device cuda` for speed if you need it, and `--range 1-2` for a quick partial run;
+ add `--export-midi --export-parts --concert-score` to also export MIDI, separate parts, or a concert-pitch full score.
+ the generated `out/score/score.mscz` opens immediately, but it is still a draft awaiting review.

### 3. Generate the proof pages, high-risk triage packets, and delivery folder

If you have no per-page facts yet, first generate the mechanical baseline, the optical-wipe proof pages, and the high-risk measure triage packets:

```bash
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --skip-facts --title "Title" --composer "Composer" --outdir "review/score"
```

Open `review/score/review-viewer.html` (or `review-sheets.pdf`) to check, and look at the auto-generated `review/score/review/triage/manifest.json` (it only packs high-risk / red-flagged measures as source crops). `--skip-facts` means per-page agent facts are not read; credits passed explicitly on the command line (title, composer, etc.) are still injected. This version must not be described as "fully human-reviewed".

For complete evidence-backed review and incremental patching:

```bash
# 1. Prepare per-page visual proofreading material
python scripts/agent_facts.py prepare --pdf "score.pdf" --outdir review/facts

# 2. If you additionally ticked difficult measures in review-viewer.html, repackage the triage material as needed
python scripts/page_probe.py triage --musicxml out/score/score.musicxml \
  --sheets-dir review/score/review/sheets --selection triage-selection.json -o review/triage

# 3. Validate and merge facts, accept them after human review, then run the formal delivery
python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --facts-dir "review/facts" --outdir "review/score"
```

If you only need MusicXML, you can also process an existing per-page directory directly (pass `--part-map part-map.json` for multi-part scores with omitted resting staves):

```bash
python -m scorepipe.cli "out/score/work/copisteria" -o "out/score/score.musicxml"
```

---

## Facts, patches, surgical corrections, and AI assistants

- **facts**: inject explicit facts such as title, composer, tempo, rehearsal marks, and multi-part instrument metadata (`parts`: part names, short names, instrument presets or GM timbres). Every item must carry a page number and evidence. See [`references/facts.md`](references/facts.md).
- **Constrained notation patches**: use note anchors to add evidence-backed `ottava` (8va/8vb/15ma/15mb, including same-beat spans on a single chord), `tuplet`, `chord-normalize`, `clef`, `key`, `pedal`, `wedge` (hairpin), `dynamic`, `repeat`, `volta`, `fermata`, `navigation` (`segno`/`coda`), `ornament` (trill/mordent/turn/single-note tremolo), `glissando`, `arpeggio` (including cross-staff), `parentheses` (parenthesized notes/accidentals), `lyric` (syllables and hyphens), and `harmony` (chord symbols), plus `tie` / `slur` with precise two-ended add/replace/remove. See [`references/notation-patches.md`](references/notation-patches.md).
- **Controlled corrections (including `measure-replace`)**: after human acceptance, a single note's `pitch`/`octave`/`duration`/`delete`/`add`, and `measure-replace` for locally wrecked measures (e.g. a tuplet torn across voices) — a structured replacement of one measure in one staff that is forced through exact `Fraction` beat-conservation validation with automatic local `<divisions>` uplift, losslessly preserving the other staves of that measure together with chord symbols, figured bass, mid-measure barlines, and other non-note elements.
- **AI assistants**: this repository ships [`SKILL.md`](SKILL.md), which constrains the assistant to work as "purely local draft → precise proposals for red-flagged/triage measures only, guided by high-resolution and five-color staff-line images → human review and acceptance → re-verify and deliver". The assistant must never present unaccepted proposals as final results.

---

## Scope and limitations

- Aimed at **printed staff notation**, with **single-`<part>` scores** (grand-staff piano and single-line melody) as the stable main path.
- **Multi-`<part>` scores (experimental)**:

  - already supports whole-score merging for vocal + piano art songs, small chamber ensembles, and band scores, explicit `--part-map` completion of omitted-staff rests across page turns, per-part repair/truncation, concert-pitch C scores and split parts, automatic GM drum-key and cymbal `x` notehead mapping for single-staff drum kits, and instrument timbre injection through `parts` in `facts.json`;
  - complex percussion tuplets and non-English instrument labels still need human review via `review-viewer.html` / `review-sheets.pdf`.
- OMR can still produce octave, ledger-line, voice, rest, and dense-chord errors. Passing structural validation does not mean the pitches are right — **human review is not optional**.
- The PDF text layer may be misaligned or garbled; titles, composer, and tempo should follow the visual evidence on the page.
- One score per run; there is no built-in batch processing. Skewed scans, perspective distortion, or low resolution noticeably degrade recognition quality.

---

## Development and documentation

- [`SKILL.md`](SKILL.md): the agent/operator contract.
- [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) and [`docs/DESIGN.md`](docs/DESIGN.md): compiler-style architecture and development conventions.
- [`references/`](references/): detailed references on environment, OMR, facts, review, and delivery.
- Install dev dependencies before running the tests: `python -m pip install -e ".[dev]"`; then run `python -m pytest tests -q -p no:cacheprovider`.
- When filing an issue, include the page/measure number, the corresponding comparison page, and that page's OMR `reading.json`; do not attach local configuration such as `env.local.json`.

---

## License and acknowledgments

This project is released under the [MIT License](LICENSE).

OMR is performed by **[copisteria](https://github.com/kobimusic/copisteria)** (KobiMusic, Apache-2.0); this project handles the non-invasive hooks after it, plus merging, compiler-grade structural and display-layer repair, interactive review, and delivery. Thanks to the upstream authors for open-sourcing their work — see [`NOTICE`](NOTICE) for attribution. `.mscz`, PDF, and MIDI export use MuseScore 4; PDF page processing and vector forensics use poppler.
