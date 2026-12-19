# Environment setup

`preflight.py` is read-only: it reports what is present and what is missing. It never installs
model weights, packages, or system tools. Ask the user before changing their environment.

## Preflight modes and required tools

The default `python scripts/preflight.py` checks a **complete PDF + MuseScore delivery**. Model
weights, MuseScore 4, and the poppler page tools `pdfinfo`/`pdftoppm` are required in this mode.
Use `--musicxml-only` only for an intentional MusicXML-only interim delivery: it removes the
MuseScore requirement, but still requires the OMR environment/source/weights and `pdfinfo`/`pdftoppm`
for page count and page images.

| Piece | Why | Probe |
|---|---|---|
| Python 3.10+ | runs `scorepipe` | `python --version` |
| `scorepipe` checkout | pipeline | `python -c "import scorepipe"` |
| OMR Python env | upstream `copisteria` (Python 3.12+) | `--omr-python` or `COPISTERIA_PYTHON` |
| copisteria source | upstream OMR engine | `--repo` or `COPISTERIA_REPO` |
| copisteria model weights | OMR inference | `models/**/*.pt` under the source checkout |
| MuseScore 4 (full mode) | `.mscz`, PDF render | `MUSESCORE_EXE` or common paths |
| poppler page tools | PDF page count and raster images | `pdfinfo`, `pdftoppm` |

Optional: `pdfimages` (embedded-image extraction; `pdftoppm` is the fallback), `pdftotext` (PDF
text layer and the `pdf-text-layer` producer), `pdftocairo` (SVG vector forensics for
`page_probe.py vector-spans`).

## Configure once

```bash
# Complete PDF + MuseScore delivery (default)
python scripts/preflight.py
python scripts/preflight.py --save env.local.json

# Intentional MusicXML-only interim delivery; MuseScore may be absent
python scripts/preflight.py --musicxml-only
```

`env.local.json` contains local paths only. Do not commit it or ship it with a delivery.

The equivalent shell variables are:

```text
SCOREPIPE_PYTHON      interpreter that can import scorepipe
COPISTERIA_PYTHON     interpreter that can import copisteria
COPISTERIA_REPO       upstream copisteria source checkout (contains models/)
MUSESCORE_EXE         MuseScore executable (MSCORE / MUSESCORE are accepted too)
SCOREPIPE_PDFTOTEXT   pdftotext binary for the PDF text-layer producer and `page_probe.py words`
```

`env.local.json` is a different namespace: it uses **lowercase keys**, and `preflight.py --save`
writes exactly these:

```json
{
  "python": "C:/Python312/python.exe",
  "omr_python": "C:/omr/.venv-copisteria/Scripts/python.exe",
  "copisteria_repo": "C:/copisteria",
  "musescore": "C:/Program Files/MuseScore 4/bin/MuseScore4.exe",
  "missing": []
}
```

A file written with the uppercase names is silently ignored — every lookup misses and falls through
to autodetection. `SCOREPIPE_PDFTOTEXT` has no `env.local.json` key at all: `pdftotext` comes from
the shell variable or `PATH`.

## Manual setup sketch

Use the user's own package manager/venv. A typical setup is:

```bash
# 1. Python environment for this repository
python -m venv .venv
# Windows
.venv/Scripts/python -m pip install -e .
# POSIX (use instead of the Windows command above)
.venv/bin/python -m pip install -e .

# 2. Separate OMR environment (recommended fork: Chitius/copisteria, branch scorepipe)
git clone -b scorepipe https://github.com/Chitius/copisteria.git path/to/copisteria
# (Stock upstream https://github.com/kobimusic/copisteria.git is also fully supported;
#  scorepipe/omr_hooks automatically detects FORK_FEATURES and skips native fixes.)
python -m venv .venv-copisteria
# Windows
.venv-copisteria/Scripts/python -m pip install -e path/to/copisteria
# POSIX (use instead of the Windows command above)
.venv-copisteria/bin/python -m pip install -e path/to/copisteria

# 3. Put copisteria weights in its source tree's models/ directory
#    (e.g. models/evidence-2m.pt and models/small/v7_obj-recall-30m_best.pt).
#    Check the copisteria README for the exact download commands; do not download them silently.
```

MuseScore 4 and poppler are system installs.

## MusicXML-only fallback without MuseScore

Skip both MuseScore-dependent outputs explicitly:

```bash
python scripts/convert.py "score.pdf" --outdir "out/score" --no-mscz --no-pdf

python scripts/review.py "score.pdf" --pages "out/score/work/copisteria" \
  --facts-dir "review/facts" --outdir "review/score" \
  --no-mscz --no-pdf --allow-incomplete-delivery
```

These are **interim** MusicXML + report outputs. The command above assumes `review/facts` holds one
`agent-page*.json` per page; run `review.py` with `--skip-facts` instead when you have no per-page
facts yet, because the facts-coverage gate stops the run before any tree is written. The review
override records the missing artifacts;
state that `.mscz`, score PDF, and rendered visual review were not produced, and do not describe the
result as a complete delivery.

## Why a separate OMR interpreter

copisteria pins Python 3.12+ and torch/opencv/scipy versions that are not the pipeline's
dependencies. Keeping it separate avoids breaking the pipeline tests and makes the boundary
explicit.
