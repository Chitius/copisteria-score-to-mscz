# Troubleshooting

## MuseScore crashes while importing MusicXML

A schema-valid file can still crash MuseScore's importer. Reproduce outside the pipeline:

```bash
MuseScore4.exe -o out.mscz score.musicxml
```

A non-zero exit means the file is not importable, even if `xmllint` says it validates. Two other
failure modes produce no useful exit code, so check both: a wedged import that never returns (the
pipeline bounds MuseScore with `MUSESCORE_TIMEOUT`, 600 s, and turns a hang into a timeout error),
and a zero exit that wrote nothing. Bound a manual run with a timeout and confirm `out.mscz` exists
and is non-empty.

### Known importer traps

- **A `<forward>` that fills the rest of a bar and is followed by `<backup>`** with a duration not
  on a quarter-beat grid. Example: 26040 ticks at 10080 divisions (`31/12` beats). The
  `normalize_forward_durations` pass rounds it down and shortens the following backup.
- **A tuplet rest whose duration is not representable as a plain rest**, e.g. a 1680-tick 16th
  rest with `<time-modification>3:2</time-modification>`. The `normalize_tuplet_rests` pass makes
  it a plain grid rest and removes the time-modification.
- **A grace note MuseScore will not keep as a grace.** MuseScore 4.6 imports `<grace/>` +
  `<type>eighth</type>` as a *real* eighth note, and a tie between two grace notes as a real note
  too, so the bar grows by the grace's written value (one measured score, m111/m112, +0.5 beat
  each). Its own export writes acciaccaturas as 16th graces; `normalize_grace_notes` rewrites the
  type and `reconcile_tie_slurs` drops grace-to-grace ties. Symptoms: `mscx-measure-length` in bars
  that the MusicXML verifier calls clean.
- A missing `id` on `<part>` (or one with no matching `<score-part id>` in `<part-list>`) is invalid
  MusicXML; MuseScore 4.6.5 imported one such file anyway, so do not read a successful import as
  proof that the pairing is right. When bisecting, check that every `<part id>` has its `<score-part>`
  twin.

### Bisect a crashing file

Make prefixes of the score (`first 8`, `16`, `32`, ... measures), import each, and find the first
failing prefix. Then dump that measure and remove one construct at a time (forward, backup, tuplet
rest, chord member). Keep the failing prefix as a regression fixture.

This is how a long file narrows down to the few measures that carry each failing construct: the
bisection finds the measure, the one-at-a-time removal names the element.

### After the crash is fixed

A file can import but still have display measure-length warnings. Those are separate structural
issues; do not call the score delivered just because MuseScore opens it. Run the full verifier and
inspect the rendered pages.

## `UnicodeEncodeError` from an operator script

On a Windows console whose code page is GBK (936), printing a character outside that code page
raises `UnicodeEncodeError` and aborts the script mid-table. `preflight.py` hit this because its
probe decodes subprocess output with `errors="replace"`, which can produce U+FFFD. Every operator
script calls `scorepipe.console.harden_stdout()` before it prints anything; if you add a script,
call it too (`tests/test_console.py` enforces this). The encoding is left untouched on purpose, so
Chinese paths stay readable on a Chinese console instead of turning into mojibake.

## CJK filenames print as boxes in the proof-sheet cover

`scorepipe.core.text_face.font()` picks a CJK face from the script the text uses;
`scorepipe.proof_sheet.compose._font` and `._covers` are aliases kept because the tests patch those
names. Malgun Gothic is a Korean face: it loads fine but draws simplified Chinese as `.notdef` boxes,
so it must not win for Han text. `text_face.covers()` renders each non-Latin character and compares it
with the font's `.notdef` box, so a loaded-but-glyphless candidate is skipped.

## One bar looks wrong and a full review run takes minutes

There is no single-bar command yet; the existing probes compose into one. Point every one of them at
the same measure before believing any of them:

```bash
# delivered side: the exact box of measure 68 in the proof sheets' paginated render
python scripts/page_probe.py crop --render-dir review/score/review/sheets/_render/_score \
  --measure 68 --zoom 3 -o bar-render.png

# scan side: which cell of which page that measure is, and what the reader found there
python scripts/page_probe.py measures --pages-dir review/facts --page 5 \
  --dets-dir out/score/work/pages --musicxml-dir out/score/work/copisteria \
  --pdf score.pdf --printed-offset 0
python scripts/page_probe.py notes --dets-dir out/score/work/pages --page 5 \
  --bbox "289,352,570,440" --bbox-space pdf-points --cls-prefix all --json

# what the delivery actually holds there
python scripts/page_probe.py events --musicxml review/score/score.musicxml --measure 68
python scripts/page_probe.py excerpt --musicxml review/score/score.musicxml --measures 68
```

`notes` lists the printed noteheads with their boxes and `events` the delivered onsets; two images of
a 32nd-note run do not tell B3 from C4, those two listings do. `crop --render-dir --measure N` needs
`review/sheets/_render/_score`, which only exists after a run that built the proof sheets
(`--no-sheets` leaves no atlas); every other command above works on the delivery alone. The reader's
own pitch for a printed notehead comes from `page_probe.py notehead-audit`, which also names the
ones it never detected.

Once the bar needs a correction rather than a look, check it against the verifier in seconds
(`notation_patches.py apply` + `scorepipe.cli`) before paying for a review run; see
[`facts.md`](facts.md#check-a-correction-before-spending-a-review-run). That loop is the MusicXML
half only -- the display-layer verifiers need the `.mscz` import that `review.py` performs.

## Read a printed pitch from the page

`page_probe.py systems --json` reports, per system, the five staff-line y positions of every staff in
PDF points (`staff_lines_pt`, top to bottom; the text output prints the same numbers). Together with
a notehead's detected `cy` that is the whole arithmetic:

- one step is half the line spacing -- on a 150 dpi A4 page the lines sit 5.2 pt apart, so a step is
  about 2.6 pt;
- the bottom line of a treble staff is E4 (bass staff: G2), so `steps = round((bottom_line_y - cy) / step)`
  counted up from that line gives the diatonic degree, and the key signature in force gives the pitch.

Two traps make this go wrong when it is done by eye instead:

- **a barline box is not the staff.** The detection box around a barline is a stroke box and runs a
  little past the staff at both ends (20.7 pt tall against the staff's 20.2 pt on one measured page),
  so a pitch derived from it lands half a step out. `staff_lines_pt` or a `crop --staff-guides`
  overlay (its colours are labelled `L5`..`L1` at the left edge) are the two sources that describe
  the lines themselves.
- **the line positions say nothing about accidentals.** They give the pitch under the key signature;
  a printed sharp, flat or natural is a separate `accid_*` detection in the same band. A run that
  reads D from the lines and ignores the sharp printed beside it writes D instead of D#.

## A tuplet bar will not verify and `--divisions` does not help

`scorepipe` prints two different warnings after the merge; they mean different things:

- `… tuplets need a grid divisible by 5; … rerun with --divisions 240` — the merged resolution
  cannot express the ratio (a 5:4 group of 32nds has no integer tick on a 1/48 grid). Raise the
  grid; nothing else is wrong.
- `the OMR reading's … tuplet durations do not add up on the page's own grid; no --divisions value
  fixes that -- this bar needs a correction` — the reader wrote a `<duration>` that its own `<type>`
  and ratio contradict, so the bar is over- or under-full whichever grid it is merged on, and no
  resolution changes that. Fix the bar with a `measure-replace` / `span-replace` correction (see
  `references/facts.md`), not with `--divisions`.

## `*.octava.json` field order

```json
{"page": 1, "dpi": 300.0, "bbox_space": "pdf-points",
 "anchors": [{"line": [109.3, 569.4, 167.9], "side": "above"}]}
```

`line` is `[x0, x1, y]` — start x, end x, y, in PDF points, *not* `[x0, y0, x1]`. The y sits just
outside the staff the bracket belongs to (`side` says which side), which is what pairs a printed
bracket with an image-layer spanner; `scorepipe.omr_hooks.octaves` reads it, and a page without
the sidecar keeps the upstream behaviour.

## Which scripts read `env.local.json`

`preflight.py`, `convert.py`, `review.py` and `review_sheet.py` accept `--env` and fall back to
`./env.local.json`, then `<repo>/env.local.json`. `agent_facts.py`, `page_probe.py` and
`notation_patches.py` take explicit paths only: passing `--env` there is an argparse error, not a
silently ignored flag.

