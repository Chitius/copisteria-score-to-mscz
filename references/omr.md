# OMR stage

## Page contract

The OMR step must leave **one MusicXML per PDF page** in a directory, plus its reading/debug
files. The scorepipe page loader uses those files to:

- merge page-local measure numbering into a global score;
- normalize differing `<divisions>` across pages;
- restore page-level ties, slurs, pedals, wedges, arpeggios and articulations.

Do not feed the OMR tool's final merged MusicXML to the pipeline: it has already lost the page
context needed by the restoration passes, and its converter may already have applied
voice-merge heuristics of its own.

Typical copisteria layout:

```text
work/
  copisteria/
    input_<hash>_p01.musicxml
    input_<hash>_p02.musicxml
    input_<hash>_p01.reading.json
    input_<hash>_p01.html
  pages/
    input_<hash>_p01.png
```

`scripts/convert.py` locates the directory containing the page `*.musicxml` files and passes that
directory to `scorepipe`.

## Wrapper

```bash
python scripts/convert.py score.pdf --outdir out/score --env env.local.json \
  --title "Title" --composer "Composer"
```

It runs:

1. the built-in `scorepipe.copisteria` adapter, which extracts greyscale page PNGs into `work/pages/`
   (`pdfimages` for single embedded scans, otherwise `pdftoppm` at 300 dpi, lowered automatically
   for oversized pages by `page_render_dpi`, applying PDF `/Rotate`)
   and runs upstream `copisteria.pipeline.main` into `work/copisteria/` via
   `scorepipe/omr_hooks/runner.py` (installing non-invasive in-process hooks for inside-staff
   assignment/position guards, 3+ bar rapid beamed runs, beamed triplets, two-note tremolos, bar
   clefs copied from a change printed inside the bar, and the silent staves of a system — a staff
   whose bar prints no symbol still belongs to the page, and dropping it removes one part and moves
   every staff below it up a place — without modifying the upstream checkout; pass `--no-omr-hooks`
   or set `SCOREPIPE_NO_OMR_HOOKS=1` to invoke `python -m copisteria.pipeline` directly);
2. `scorepipe` on `work/copisteria`;
3. MuseScore conversion and PDF render, if available.

No external `copisteria-to-musicxml` wrapper or `music21` installation is required. Keep `work/pages/`
and `work/copisteria/` intact: the reading JSONs (`*.reading.json`) feed both `review_confidence.py`
and `review_sheet.py`, while the detection caches (`*.dets_*.json`) beside the PNGs are read by
`review_sheet.py` and by the `page_probe.py` audits and triage packets (`notehead-audit`,
`key-audit`, `glyphs`).

## OMR failures that are not pipeline failures

Keep these in the report, do not hide them:

- a note on the wrong side of a barline (pickup placement);
- an octave/ledger-line hallucination (e.g. C8 where the page has a lower note);
- a whole voice/beam missing because the detector did not see it;
- page seams with duplicated or missing measures.

The pipeline can repair structure, but it must not invent a missing pitch. Use explicit facts or
manual corrections, and show the page evidence.

## Page count checks

Before accepting an OMR run, compare:

```text
pdfinfo pages  ==  number of page MusicXML files
```

and inspect at least the first and last page. If a page is missing, stop; do not deliver a score
with a silent gap.
