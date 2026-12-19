# Facts and visual review

Facts are data extracted from the PDF or from an agent's inspection of the page. They are never
edits to the score; an inject pass applies them mechanically.

## Facts file at a glance

The schema is [`schemas/facts.schema.json`](../schemas/facts.schema.json). The object below is a
**subset**: it omits `producer`, `unresolved`, `numbering` and `corrections`, all of which later
sections use.

```json
{
  "credits": [
    {"type": "title", "text": "Song Title"},
    {"type": "subtitle", "text": "Original Soundtrack"},
    {"type": "composer", "text": "Original Artist: <artist>", "justify": "right"},
    {"type": "arranger", "text": "Arranged by: Arranger", "justify": "left"}
  ],
  "marks": [
    {
      "measure": 1,
      "beat": 0,
      "placement": "above",
      "text": "q = 72",
      "tempo": 72,
      "beat_unit": "quarter"
    },
    {
      "measure": 9,
      "beat": 0,
      "placement": "above",
      "rehearsal": "A",
      "text": "Allegro",
      "tempo_word": "Allegro"
    },
    {
      "measure": 75,
      "beat": 0,
      "placement": "above",
      "text": "rit.",
      "gradual": "ritardando",
      "length_measures": 2
    }
  ],
  "parts": [
    {
      "part": "P1",
      "name": "Acoustic Guitar",
      "abbreviation": "Guit.",
      "instrument": "acoustic-guitar"
    },
    {
      "part": "P4",
      "name": "Drumset",
      "abbreviation": "D. Set",
      "instrument": "drumset"
    }
  ],
  "meters": [
    {
      "measure": 1,
      "beats": 6,
      "beat_type": 8,
      "page": 1,
      "bbox": [182.9, 126.7, 205.0, 146.9],
      "evidence": "every staff prints 4/4 at m1, but each bar holds three beats"
    }
  ]
}
```

`meters` is the printed meter map: one entry per time signature the page prints, in measure order.
An entry states the meter that applies from that measure on, and it replaces the transcribed one —
a printed signature cannot be verified from the bar contents, so it is stated rather than inferred.
Once a map exists, every meter the page does **not** print is dropped: an invisible signature takes
layout space and leaves the reader counting a bar that is not the length of the meter in force. A
transcript that carries no map keeps the mechanical rule (drop an unprinted change that leaves the
bar its length, show one that changes it).

`measure` is 1-based; `beat` is 0-based in quarter-note beats within the measure. Optional `staff`
(1-based integer, default `1`) targets a specific staff within the part (e.g. `2` for piano left
hand / bass staff). `placement` is `above` or `below`.

For multi-`<part>` scores (experimental), `marks` accepts an optional `"part"` ID (defaults to the
first part) and `parts` injects per-part `<part-name>`, `<part-abbreviation>`, `<instrument-sound>`,
and GM `<midi-program>` / `<midi-channel>` (using a preset `"instrument"` key from
`schemas/facts.schema.json` or explicit `"sound"` / `"midi_program"` / `"midi_channel"`; percussion
parts preserve per-drum `<midi-unpitched>` bindings).

**No raw text for dedicated notation symbols:** `validate_agent_facts` rejects `marks[].text` that
looks like an ottava bracket (`8va`/`8vb`/`15ma`/`15mb`/`22ma`/`22mb`/`ottava`/`loco`), pedal mark
(`Ped.`/`*`), dynamic
(`p`..`fff`, `mp`, `mf`, `sfz`, `fp`, …), or a gradual tempo word missing `gradual` (`rit.`/`rall.`/
`accel.`). Use the corresponding `notation_patches` op (`ottava`, `pedal`, `dynamic`) or `gradual`
field instead; only if a reviewer intentionally wants non-functional literal text may they pass
`"literal_text": true`. Tempo-notation text such as `q = 72` is injected once with a `<sound tempo>`,
not duplicated as a metronome glyph. The beat-unit shorthand is expanded before the text is
written (`q = 72`, `q. = 72`; also `e`, `h`, `w`), because MuseScore prints a `<words>` text
verbatim and a delivery would otherwise show a literal `q`. The glyph is written with the music
font's own codepoint (SMuFL `noteQuarterUp`, `U+E1D5`), not the Unicode symbol `♩`: MuseScore
4.6.5 prints `♩` in a `<words>` text as the letter `J`. Text that already spells the unit as
`♩`/`♪` is rewritten the same way, and a tempo word beside the number (`Allegro q = 72`) keeps
its words. Check the render, not a re-exported MusicXML: MuseScore writes `♩` again on export.

`tempo_word` declares a printed Italian tempo word that has **no metronome number** (`Vivace`,
`Andante`, …). Without it the word is plain `<words>`, which MuseScore imports as staff text — no
tempo effect, wrong style. With it the word is
written with a `<sound tempo>` and MuseScore makes it a real Tempo. The BPM is MuseScore's own
Tempo-palette convention (`Grave` 35, `Largo` 50, `Lento` 52.5, `Larghetto` 63, `Adagio` 71,
`Andante` 92, `Andantino` 94, `Moderato` 114, `Allegretto` 116, `Allegro` 144, `Vivace` 172,
`Presto` 187, `Prestissimo` 200 quarter notes per minute) — not a reading of the page, and nothing
is printed beyond the word itself. Optional `text` may add the words after it (`"tempo_word":
"Andante", "text": "Andante Misterioso"`); an explicit numeric `tempo` on the same mark still wins.
The verifier reports a tempo word stored as plain text as `tempo-word-as-text` (MusicXML) /
`mscx-tempo-word-as-text` (display layer), so a mark missing `tempo_word` cannot slip through.

`dashes: true` marks a printed **text line** — `cresc. ----`, `dim. ----`, `poco a poco cresc. ----`. The
words are written with a MusicXML `<dashes>` start and a stop `length_measures` bars later (default
1, i.e. the line ends at the next barline; `length_fractions` such as `1/4` add that fraction of a
bar), and MuseScore builds one dashed `TextLine` from them. A span that would end past the last bar
is written as plain words and reported in the trace. Plain `cresc.` text without dashes is also a
legitimate engraving, so the advisory checks `line-word-without-span` / `mscx-line-word-without-span`
(and `mscx-gradual-word-as-text` for a `rit.` left as staff text) only land in the report's
`analysis` section: they tell the reviewer where the page may have a line the score lost.

`gradual` marks a printed `rit.`/`rall.`/`accel.`/`string.`/`allarg.` word. Without it, a **manual**
facts file still injects the word as plain staff text, while the agent path refuses the mark as
`mark-missing-gradual` unless the claim sets `"literal_text": true`; with it the display pass
`upgrade_gradual_texts` replaces the text with a real paired `GradualTempoChange` spanner
(`beginText` keeps the printed word). Values:
`ritardando`, `rallentando`, `accelerando`, `stringendo`, `allargando`, `calando`, `lentando`,
`morendo`, `precipitando`, `smorzando`, `sostenuto` (MuseScore's full set; map the printed
abbreviation — `cal.` → `calando`, `smorz.` → `smorzando`, `sost.` → `sostenuto`). The spanner ends
`length_measures` measures after the fact measure (default 1); `length_fractions` (e.g. `1/4`) adds
that fraction of a bar past that measure's start, never before it — a negative value clamps to the
next barline instead of moving the end backwards. A span that would end past the last measure is
clamped to the final barline and reported in the pass notes, so a closing `rit.` in the final bar
still becomes a functional GradualTempoChange. Quote the printed word exactly — the text match is
literal, including italics.

The spanner is drawn as a dashed line even when the page prints only the word (`rit.` with no
line): that line is MuseScore's object for a gradual tempo change, and the printed word is kept as
its `beginText`. It is not a missing element to delete.

Keep the span on its own side of a tempo change. MuseScore ramps from the tempo in force where the
spanner starts to the one in force where it ends, so a span that runs past a `Tempo` leaves the
following bars at the *older* tempo — the score then plays the whole section at the wrong speed with
no wrong note for the verifier to find. End the ramp on the barline the next tempo starts at, and
the advisory `mscx-gradual-crosses-tempo` names any span that still crosses one.

Evidence binding: `producer.pdf_sha256` and `producer.musicxml_sha256` (as well as root `source_pdf_sha256` / `musicxml_sha256` on notation patch files) can be used to bind evidence to exact source files; use `python scripts/page_probe.py excerpt --musicxml ... --pages-dir ... --page N` to export a page `<review>` XML excerpt with `<inherited-attributes>` and SHA-256 digests.

## Producers

| Producer | Input | Status |
|---|---|---|
| `JsonProducer` | explicit `facts.json` | available |
| `TextLayerProducer` | TSV `measure/beat/placement/text` | available |
| `PdfTextProducer` | PDF text layer + measure boxes | available; garbled on some PDFs |
| agent/vision | rendered page + explicit transcript | available via `scripts/agent_facts.py` |

The text layer is not automatically correct. The demo score's PDF text layer produced spaced/garbled
tokens; do not trust it without checking the rendered page. The agent hand-off rules (per-page
coverage, proposal status, no direct score edits) are in [`agent-review.md`](agent-review.md).

## Agent visual facts

The agent inspects **source PDF pages**, not the repaired score. It writes JSON claims with page,
evidence and bbox/crop; the pipeline never receives an unverified "I saw a tempo" statement.

### 1. Prepare a page packet

```bash
python scripts/agent_facts.py prepare \
  --pdf "score.pdf" --outdir "review/facts"
```

This renders `page-*.png` and writes `instructions.md` plus `manifest.json` (which records `pdf_sha256`, `dpi`, and each page's pixel `width`/`height`). Give the agent the page images and instructions. Each claim must include `page`, `evidence`, and `bbox` or `crop`:

`numbering` is optional and describes the whole score, so declare it in any one page file: delivered measure = printed measure + `printed_offset` (typically `1` when the print leaves its pickup bar unnumbered). When it is present, the review report, `--brief` and the proof-sheet badges show both numbers (`m133 (print 132)`, badge `133 (p132)`); pages that declare different offsets are refused.

```json
{
  "producer": {"name": "agent-visual", "pages": [1]},
  "credits": [
    {"type": "title", "text": "Song Title", "page": 1,
     "bbox": [240, 20, 360, 60],
     "evidence": "top centre title", "confidence": 0.98}
  ],
  "marks": [
    {"measure": 1, "beat": 0, "placement": "above", "text": "q = 72", "tempo": 72,
     "page": 1, "bbox": [60, 70, 110, 95],
     "evidence": "tempo above the first system", "confidence": 0.95}
  ],
  "unresolved": [
    {"page": 1, "measure": 3, "reason": "text is clipped; cannot decide"}
  ],
  "numbering": {"printed_offset": 1, "note": "the print does not number the pickup bar"}
}
```

`bbox` is in PDF points `[x0, y0, x1, y1]`; `crop` may replace it. If the agent measures the
rendered image, add `"bbox_space": "image-px"`; otherwise omit it and use PDF points. `evidence`
is mandatory for agent facts (manual facts may omit it).

### 2. Validate and merge

```bash
python scripts/agent_facts.py validate --facts review/facts/agent-page01.json --pages 2 --measures 31
python scripts/agent_facts.py merge --parts review/facts/agent-page*.json --pages 2 -o review/facts/facts.json
```

Invalid evidence fails; it is not silently dropped. Duplicate claims are de-duplicated and the
first evidence is kept. `merge` preserves printed credit text verbatim (only trimming surrounding
whitespace); use optional `"justify": "left" | "center" | "right"` on `credits[]` to place
left-aligned credits (such as `Arranged by: ...`) in MuseScore's `poet` slot separate from
right-aligned `composer`.

A `copyright` credit is written into the first-page **title frame**, not the page footer: the
display layer puts every non-side credit there. When the page prints the line at the bottom, leave
it to the delivery note; `agent_facts.py validate` and `merge` print a note saying where it lands.

### 3. Apply and re-check

```bash
python scripts/convert.py score.pdf --pages path/to/omr-pages \
  --facts review/facts/facts.json --outdir out/score
```

`merge` writes three files:

- `facts.json` — the whole merged object: credits, marks, meters and parts for injection, plus
  `comments`/`unresolved`, `numbering` and corrections retained for audit;
- `facts-corrections.json` — a separate pitch/rhythm correction review;
- `facts-report.json` — covered pages, missing pages, unresolved claims, counts, and `bbox_warnings` (checked against page images/detections when available; pass `--images-dir`, `--dets-dir`, or `--strict-bbox`).

Pitch/octave/duration corrections are **never injected automatically**. A correction has `from`, `to`, page,
bbox and evidence; it starts as `"status": "proposed"`. Review it with a human before applying
anything. Once accepted, pass the accepted file to `review.py --corrections` (so `scorepipe.cli` applies and
verifies it during the reviewed run) or apply it directly at unique note anchors and re-render:

```bash
python scripts/notation_patches.py accept --corrections review/facts/facts-corrections.json \
  --musicxml out/score/score.musicxml --indices 0 --reviewer "reviewer-name" \
  -o review/facts/facts-corrections.accepted.json
python scripts/review.py score.pdf --pages path/to/omr-pages \
  --facts-dir review/facts --corrections review/facts/facts-corrections.accepted.json \
  --outdir review/score
```

`--allow-corrections` in `review.py` only records an explicit override and never changes the pitch.

### Check a correction before spending a review run

Neither `convert.py` nor `scorepipe.cli` takes `--corrections`, so iterating on one bar through
`review.py` costs a full run (renders, proof sheets, audits: minutes). Apply the accepted file to a
scratch copy and run the verifier on it instead -- seconds, and the same correction code that
`review.py` will use:

```bash
# 1. apply the accepted corrections to a scratch MusicXML
python scripts/notation_patches.py apply \
  --input out/score/score.musicxml \
  --corrections review/facts/facts-corrections.accepted.json \
  -o _scratch/score-corrected.musicxml

# 2. structural + inject phases and the MusicXML verifier, no MuseScore
python -m scorepipe.cli _scratch/score-corrected.musicxml \
  -o _scratch/score-checked.musicxml --report _scratch/checked-report.json
# → "verifier: clean"
```

Use `apply --dry-run` for the validation alone (beat-grid, unique anchors, bbox inside the page),
and add `--dets-dir out/score/work/pages --strict-bbox` when the evidence boxes should be checked
against the OMR detections instead of the page images.

**This is the MusicXML half only.** Without `--mscz-out` there is no MuseScore import, so none of
the display-layer verifiers run (`mscx-measure-length`, `mscx-tuplet-length`,
`octave-shift-fold`, `mscx-tempo-word-as-text`, ...). "clean" here means the correction is
structurally sound, not that the delivery is: the accepted gate is still
`review.py`'s `.mscz` verifier, and the bar is not reviewed until the rendered page has been
compared with the scan. A correction that passes this loop but was retyped from a misread crop
passes it just as cleanly -- the loop checks the edit's arithmetic, not its evidence.

### 4. Page coverage

`merge --pages N` refuses incomplete coverage by default. Use `--allow-missing-pages` only for a
partial/interim review, and keep `missing_pages` in the report.

### 5. Correction review

A visible pitch/rhythm anomaly belongs in a separate `corrections` array, never in `marks`:

```json
{
  "measure": 30,
  "beat": 3.5,
  "staff": 1,
  "from": "C8",
  "to": "C7",
  "status": "proposed",
  "page": 2,
  "bbox": [100, 900, 140, 940],
  "bbox_space": "image-px",
  "evidence": "ledger-line octave looks one too high",
  "confidence": 0.4
}
```

`merge` writes `facts-corrections.json`. It is a review queue: it is not injected into the score
automatically, and `status` must remain `proposed` until a human accepts or rejects it (via `scripts/notation_patches.py accept --corrections ...`).
To delete a visually confirmed OMR ghost note (e.g. a spurious ledger-line chord member), set `"kind": "delete"` and omit `"to"`: deleting a chord member removes it directly, deleting a chord head promotes the next member, and deleting a standalone note turns it into an equal-duration rest.

To restore a notehead the page prints but the OMR never wrote (`page_probe.py notehead-audit --dets-dir ...` lists them with their measure, and `--emit-corrections PATH` proposes the chord-member ones directly), set `"kind": "add"` with `pitch` instead of `from`/`to`. It never moves the bar, so it takes one of two shapes, both pinned to what the score already holds in that staff and `voice`:

- the OMR wrote a **rest** where the print has a note: name the rest's written `duration` (`"pitch": "D3", "duration": "quarter"`) and the rest of exactly that length becomes the note; a rest of another length is refused, not split;
- the print shows one **more member of a chord** the score already has (`"pitch": "D3", "chord": true`): the member copies the chord's duration and joins it; a pitch already in the chord is refused.

A note that stands where the print has nothing else needs a `delete` first; several entries in one file apply in order, so a chord can be built from a rest with one rest-replacing `add` followed by `chord: true` members. As with every correction the entry stays `proposed` until a reviewer accepts it.

### Rewriting one beat span (`span-replace`)

A printed fast run that the OMR merged into plain notes — eleven sixteenths in the space of eight, a quintuplet inside one beat — cannot be expressed by `add` (it cannot split a duration) or by `tuplet` (it does not change the note count), and `measure-replace` would demand retyping every voice of the bar. `span-replace` rewrites **one staff, one voice, one beat range**:

```json
{
  "kind": "span-replace",
  "measure": 64, "staff": 1, "voice": "1",
  "start_beat": 2, "end_beat": 3,
  "events": [
    {"pitch": "G4", "duration": "16th", "tuplet": "5:4"},
    {"pitch": "A4", "duration": "16th", "tuplet": "5:4"},
    {"pitch": "B4", "duration": "16th", "tuplet": "5:4"},
    {"pitch": "C5", "duration": "16th", "tuplet": "5:4"},
    {"pitch": "D5", "duration": "16th", "tuplet": "5:4"}
  ],
  "status": "proposed", "page": 6, "bbox": [200, 690, 420, 730],
  "evidence": "five printed sixteenths squeezed into one beat; the OMR wrote four plain notes"
}
```

The events must sound **exactly** the span length (`end_beat - start_beat`); a mismatch, a span past the barline, or a duration that no reachable `<divisions>` grid can express is refused with the reason. A leading grace event (`"grace": true`) consumes no time and may travel with the first sounded event when the rewritten slice starts on a printed grace note; the grace's pitch is not treated as a sounding-pitch anchor by verification. The other voices of the measure are preserved, and the bar keeps its length, so the trailing measures stay aligned. The collisions a reviewer must check first are ties and slurs that ran into the replaced notes: name a `"tie": "start"` / `"stop"` on the events when the printed line continues. `verify_corrections` then re-checks that the span's pitches are present in that measure, staff and beat range after the pipeline.

A printed fast run has to be typed from the crops, and the reason is measured rather than
assumed. Reading the *heads* is solvable: `pdftotext -bbox` batches a beamed group into word boxes
(a box can carry several heads) and a chord shares one box, while the SVG draws each
head as its own `<use>` with its own baseline — `notehead_audit.printed_noteheads` recovers them,
since the large majority of glyph instances on a printed page are heads.

What is *not* solvable from geometry alone is where the group **starts and ends**. On a real page the
printed five-note group and the plain sixteenths around it are spaced almost identically,
and the numeral sits between two plausible five-column windows; the run is bounded by a
barline on one side only. The evidence that settles it is the bracket or slur the engraver printed
over the group, which nothing in the pipeline reads yet. So `tuplets-audit --emit-patches` reports
the numeral in `skipped` with the counts, and a human types the `span-replace` from the crops.

Re-render after injection. A fact is not finished until the credit/mark appears in the expected
place. Keep unresolved claims in the report; do not turn them into guessed facts.

## Rules

1. One fact per visible mark; do not infer a mark from musical expectations.
2. Keep page and bbox/crop so a human can verify the claim.
3. Unknown or ambiguous marks go in `unresolved`, never silently into `marks`.
4. A visual pass may propose pitch corrections, but must record the page evidence and must not
   apply them without an explicit correction step.
5. Re-render and re-check after injection.
