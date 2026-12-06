# Notation patches

Facts describe metadata. Long-tail score symbols are better handled by a **constrained notation
patch** than by one facts channel per symbol.

The agent proposes an operation at musical anchors; the compiler writes standard MusicXML, and
MuseScore builds the real object. The agent never writes mscx ids or location fractions. The JSON
shape is in `schemas/notation-patches.schema.json`.

## Ottava (`8va` / `8vb` / `15ma` / `15mb`)

`subtype` is compiled to MusicXML `<octave-shift>` directions; MuseScore turns them into an
Ottava spanner of the matching type.

```json
{
  "patches": [
    {
      "op": "ottava",
      "subtype": "8va",
      "staff": 1,
      "start": {"measure": 31, "beat": 1},
      "end": {"measure": 31, "beat": 4},
      "page": 2,
      "bbox": [820, 1260, 1020, 1310],
      "bbox_space": "image-px",
      "evidence": "8va dashed bracket covers the last five notes of m31",
      "confidence": 0.72
    }
  ]
}
```

`start`/`end` are 1-based measure numbers and 0-based quarter-note beats. Both anchors must exist;
`end` must be at or after `start` (same-beat `start == end` is supported for single-chord `8va`/`8vb`
marks). `page` and `bbox`/`crop` are required evidence fields. When the OMR read the notes inside
the span at their **written** staff position (because the `8va`/`8vb` was missed or typed as plain
text), set `"shift_pitch": true` so the compiler transposes `<pitch><octave>` (`+1` for `8va`, `-1`
for `8vb`, `+2` for `15ma`, `-2` for `15mb`) alongside inserting `<octave-shift>` — keeping the
printed staff position unchanged while sounding shifted.

`page_probe.py ottava-audit --emit-patches patches.json` writes this patch shape for every printed
bracket the score does not cover — with no `bbox_space`, because its boxes are PDF points (the
default) — plus a top-level `schema`, `source_pdf` and `skipped` list: the dashed segments of one
stroke are merged first, the subtype
comes from the side of the staff (the printed numeral is not decodable in many exports), a stroke
that opens a printed `cresc.`/`rit.` word is skipped as a text line, and the start snaps to the
barline when it begins a system. It is a proposal list: confirm each entry with a crop and accept it
with `notation_patches.py accept` like any hand-written patch. For bitmap scans or dense scores
where vector-only `ottava-audit` does not apply, `page_probe.py rescan --run … --emit-patches patches.json`
surfaces missed `8va`/`8vb` brackets by re-running OMR detection on system strips (still a proposal
list to confirm with `crop` and promote with `notation_patches.py accept`).

MusicXML 4.0 specifies `<octave-shift type="down">` for `8va` (notated pitches shifted down so they
sound an octave higher, `placement="above"`) and `<octave-shift type="up">` for `8vb` (notated
pitches shifted up so they sound an octave lower, `placement="below"`). Verified against MuseScore
4.6 round-trip export/import: `type="down"` imports as `.mscx` `<subtype>8va</subtype>`, and
`type="up"` imports as `<subtype>8vb</subtype>`. The double-octave spellings follow the same rule
with `size="15"`: `15ma` is `type="down"` above the staff, `15mb` is `type="up"` below it.
Verified on MuseScore 4.6: `size="15"` imports as `<subtype>15ma</subtype>` and renders as a "15"
bracket. Both `start` and `stop` `<octave-shift>` directions carry `size` so MuseScore 4 imports
the written staff pitches accurately without double-shifting them.

`22ma` / `22mb` are **refused** with a reason: MuseScore 4.6 logs "unknown octave-shift size" and
drops the whole spanner on import (4.7 adds size 22), so the delivered score would print the notes
two octaves off with no bracket. Leave such a bracket unresolved, or notate it as `8va`/`8vb`. A
size the pipeline does not support that arrives by any other route (OMR, a hand-edited file) is
reported by the verifier as `octave-shift-size-unsupported`.

### `number` and the importer's 16 slots

The importer keeps the open shifts in a fixed table, and a span it cannot index is skipped
**silently**: the `Ottava` spanner is still created, the bracket prints, nothing is logged, but
`<Note><pitch>` is never folded back -- the staff then shows every note one octave too high and
playback adds that octave again. Measured on 4.6.5 with an isolated 8va: `number` 1..16 fold,
17 and above do not. `passes/xml_ottava.NumberOctaveShifts` therefore recycles numbers into that
range (a slot is released at a barline `stop` — a stop printed mid-bar keeps its slot until that bar
ends — and the lowest free slot is reused), so a score with
forty octave lines still hands the importer numbers 1..3; the constant lives in
`core.invariants.OCTAVE_SHIFT_NUMBER_LIMIT` and the verifier `octave-shift-number-out-of-range`
reports any file that arrives numbered above it.

You do not need to number anything yourself: a patch omits `number`, the pass pairs its start and
stop and assigns one. Reusing a `number` for two *overlapping* spans is the one thing that goes
wrong, and the pass never does it -- do not hand-write a number to "fix" pairing.

Because this fold happens inside MuseScore and can also be lost for a `stop` without `size`,
`mscz_export` re-reads the imported `.mscx` and compares it bar by bar with the MusicXML it sent
(`core/ottava_fold`). A disagreement is a blocker (`octave-shift-fold-mismatch`), not a warning:
the two files look equally correct on their own.

### Modes

`mode` is optional; the default is `add`. The semantics below are the octave-shift ones; the other
ops that carry a `mode` field are described in their own sections.

| mode | behavior |
|---|---|
| `add` | add a new spanner |
| `replace` | remove the octave shifts that overlap `start`..`end` on the target staff, then add this one |
| `remove` | remove the octave shifts that overlap `start`..`end` on the target staff |

Make the anchors cover the whole span you mean to replace: two non-overlapping `replace` patches on
one staff therefore leave each other alone. For a wrong OMR 8va on the bass staff, use `remove` on
staff 2 and `add` on staff 1. Do not let a single patch silently move a spanner between staves.

## Clef placement

A clef change that copisteria put on the wrong bar is one patch, not a hand edit. It writes a
standard MusicXML `<clef>` at the anchor measure and, when `from_measure` is given, retires the
clef the OMR placed there. There is no `beat`: a clef belongs to the barline.

```json
{
  "patches": [
    {
      "op": "clef",
      "measure": 56,
      "staff": 2,
      "clef": "F",
      "line": 4,
      "from_measure": 58,
      "status": "accepted",
      "page": 4,
      "bbox": [178, 138, 193, 163],
      "evidence": "bass clef is printed at the end of m55; copisteria read it at m58"
    }
  ]
}
```

`clef` is `G`, `F` or `C`; `line` is 1–5. The patch runs before the structural fixpoint, so the
redundant-clef pass can also drop a duplicate that follows. `status` must be `accepted` — the schema
enforces that from the start for `clef`, `key`, `tuplet` and `chord-normalize`, while every other op
is gated at apply time — and `page` + `bbox`/`crop` are always required.

## Key signature

A key signature the OMR read wrong, or put on the wrong bar, transposes every following note and
had no supported repair before this op (hand-editing the MusicXML is not allowed). It writes a
standard `<attributes><key><fifths>` at the anchor measure; with `from_measure` it retires the
copy the OMR put elsewhere. There is no `beat`: a key signature belongs to the barline.

```json
{
  "patches": [
    {
      "op": "key",
      "measure": 59,
      "fifths": 2,
      "mode": "major",
      "from_measure": 61,
      "status": "accepted",
      "page": 3,
      "bbox": [70, 330, 86, 348],
      "evidence": "naturals then two sharps are printed at the start of m59; copisteria read the change at m61"
    }
  ]
}
```

`fifths` is signed like MusicXML: `-7` (seven flats) … `+7` (seven sharps); `0` is C major / A
minor. `mode` (`major`/`minor`) is optional — leave it off to print only the accidentals, which is
what most engraved scores show. `staff` is optional too: without it the patch writes one `<key>`
for the whole part (MuseScore applies it to every staff); with a staff number it writes
`<key number="N">`. MuseScore derives the cancellation naturals from the change on import
(verified by rendering a 7-sharp → 2-sharp change), so no `<cancel>` element is written.
`status` must be `accepted` and `page` + `bbox`/`crop` are required.

Proof for a key patch comes from the page: the key's accidentals after the barline (use
`page_probe.py crop`), and the OMR's current timeline from `page_probe.py survey` (it prints
`keys: m1:fifths=2, ...`). Read the patched result back with
`scorepipe.notation_patches.keysig.list_keys(doc)`; `scripts/notation_patches.py map` does not
list keys.

## Tuplet rhythm corrections

`tuplet` retimes an existing, complete run of pitched notes in one measure/staff/voice. It is for OMR
runs whose notes exist but whose ratios, written note types/dots, or internal forward gaps are wrong.
It never creates pitches, turns rests into notes, merges voices, crosses a barline, or nests tuplets.

The JSON blocks below the ottava and clef examples show **one entry of `patches`**, not a whole file:
`accept --patches` reads a document shaped `{"patches": [ … ]}` and rejects a bare object.

```json
{
  "op": "tuplet",
  "measure": 122,
  "staff": 1,
  "voice": "1",
  "start": {"measure": 122, "beat": 1, "pitch": "C#5"},
  "end": {"measure": 122, "beat": 1.8333333333333333, "pitch": "F#6"},
  "actual_notes": 5,
  "normal_notes": 4,
  "note_count": 5,
  "span_beats": 1,
  "status": "accepted",
  "page": 6,
  "bbox": [340, 675, 405, 725],
  "bbox_space": "image-px",
  "evidence": "one printed 5 bracket covers these five notes",
  "confidence": 0.98
}
```

For mixed-duration or mis-dotted tuplets (e.g. `eighth + dotted eighth + 16th` in a `3:2` triplet, or
when OMR dropped a dot from one chord member), provide the optional per-onset `notes` array (length
`note_count`), where each entry specifies `note_type`, optional `dots` (default `0`), optional
`pitch` (anchor verification only — pitches are never rewritten), and optional `duration` (checked
against `divisions * nominal * normal / actual`):

```json
"notes": [
  {"pitch": "D5", "note_type": "eighth", "dots": 0},
  {"pitch": "C#5", "note_type": "eighth", "dots": 1},
  {"pitch": "D5", "note_type": "16th", "dots": 0}
]
```

`actual_notes/normal_notes` define only the ratio. `note_count` independently counts base-note onsets;
a chord counts once. `span_beats` is the source-backed sounding extent in quarter beats. When `notes`
is omitted, all chord members must already agree on written duration; when `notes` is given, all
chord members at each position are normalized to that position's `note_type`, `dots`, and `<duration>`.
`end` is the last included note's onset, not the exclusive end of the bracket.

The patch must be explicitly `accepted` after reviewing the source evidence. Proposed or incomplete
patches are rejected. The compiler removes forward gaps inside the evidenced contiguous run, but rejects
rests, backup, other voices, missing/extra anchors, nested or boundary-crossing old tuplets, overlapping
patches, non-integer ticks and any mismatch with `note_count` or `span_beats`.

A ratio has to divide the score's `<divisions>`: the new tick is
`divisions * nominal * normal / actual`, so a `5:4` group needs a grid that is a multiple of 5 and an
`11:8` group one that is a multiple of 11. A page written on a 1/48 grid therefore cannot hold either,
and the patch is refused with `new duration is not an integer tick`. When the printed rhythm needs a
finer grid than the pages were written on, raise it while merging instead of editing the score:
`convert.py --divisions 240` / `review.py --divisions 240` (the scorepipe CLI passes the same flag).
Every duration and offset is rescaled by one integer factor, so nothing sounds differently and the
per-page OMR output stays untouched. Raising the grid makes the ratio *expressible*; it does not
correct a run whose note count the OMR read wrongly — that still needs the anchors and `notes` array
above.

Tuplet patches apply before the structural fixpoint; ottava, tie and slur patches retain their
post-pipeline timing. Re-run both MusicXML and MSCX verifiers and inspect the rendered result after
every application.

## Chord-member normalization

`chord-normalize` gives every member of **one** chord the same written value. OMR sometimes writes a
chord whose members disagree on `<type>`/`<dot>` while sharing one `<duration>` — an eighth head
beside a 32nd member, or a dotted member beside an undotted one — and MuseScore then draws mixed
flags while the bar's written length stops reconciling at import (`chord-member-mismatch`).

```json
{
  "op": "chord-normalize",
  "measure": 63,
  "beat": 3.5,
  "staff": 2,
  "note_type": "16th",
  "dots": 0,
  "status": "accepted",
  "page": 5,
  "bbox": [430, 520, 470, 560],
  "evidence": "the printed chord is four 16ths; one member was read as a 32nd"
}
```

The anchor is an **onset**, not a range: every note that starts at that beat on `staff` is a member
(and, when `voice` is omitted, every voice at that onset is normalized). The patch never retimes a
note — a `note_type`/`dots` combination whose `<duration>` would differ from what the member carries
is refused with both numbers, so a mistyped anchor or the wrong note value cannot move a note. A
member that carries `<time-modification>` is checked against the tuplet's ratio, which is how a
triplet's 16th (8 ticks at 48 divisions) is confirmed as a 16th and not a 32nd.

`pitches` is an alternative, voice-independent anchor for chords whose voice number is rewritten by
the structural passes between patch validation (on the page document) and application (after the
fixpoint):

```json
{
  "op": "chord-normalize",
  "measure": 58,
  "beat": 0,
  "staff": 2,
  "pitches": ["F#3", "C#3"],
  "note_type": "half",
  "dots": 0,
  "status": "accepted",
  "page": 4,
  "bbox": [300, 480, 340, 520],
  "evidence": "the printed chord is two half notes; one member was read as a quarter"
}
```

Every listed pitch must start at that onset; the patch rewrites exactly those members. Spell the pitch
the way the score writes it (`F#3`, not `Gb3`). Use this anchor whenever the verifier reports
`chord-member-mismatch` on a voice that `normalize_voice_numbers` renumbers between the two stages —
a `voice` anchor cannot match both documents, a pitch set can.

## Tie and slur note-pair patches

`tie` and `slur` both support `mode: "add" | "replace" | "remove"` (default `add`) with exact
`start`/`end` note anchors. Both anchors must uniquely identify a pitched note and the end must be
strictly after the start. A tie add/replace requires the same pitch and voice at both ends; a slur
may connect different pitches. Tie removal also accepts a cross-voice pair so an incorrect existing
tie can be cleaned up. Adds are idempotent, and a slur receives a number that does not collide in
its part, treating an unnumbered slur as number 1.

`remove` affects only the exact pair. `replace` retracts and rewrites the same kind at the same
anchors; it does not range-delete other spans. Convert between tie and slur with an explicit remove
plus add, never an implicit cross-type replacement. Partial or ambiguous pairs are left unchanged,
and verification checks the final pair rather than trusting the edit count.

For example, `restore_page_ties` may infer a tie for a chord member from another pitch's explicitly
recognised pair. Each such guess appears as an `INFERRED-TIE` operation in `report.json` and in the
reviewed `inferred_ties` report. If the source shows that the note belongs to a separate voice,
retract only that pair:

```json
{
  "op": "tie",
  "mode": "remove",
  "part": "P1",
  "staff": 1,
  "start": {"measure": 1, "beat": 3, "pitch": "B4"},
  "end": {"measure": 2, "beat": 0, "pitch": "B4"},
  "status": "accepted",
  "accepted_by": "reviewer-name",
  "page": 1,
  "crop": "crops/m1-m2.png",
  "evidence": "B4 is a separate voice; only G#5 has a printed tie"
}
```

The compiler removes the corresponding start/stop `<tie>` and `<notations><tied>` elements without
touching another chord member's tie. Tie and slur patches run **after** the structural fixpoint, so
page restoration and tie/slur reconciliation cannot immediately rewrite them. The report retains
both an original inference and any later retraction. Proposed patches, missing evidence, missing
anchors and ambiguous matches are never applied.

## Workflow

```bash
# 1. Export stable note anchors (with musicxml_sha256) for the agent.
python scripts/notation_patches.py map \
  --input out/score/score.musicxml -o review/score-map.json

# 2. Agent looks at page images + score-map / page_probe excerpt and writes patches.json
#    (optionally binding top-level source_pdf_sha256 and musicxml_sha256).

# 3. Promote a reviewed tuplet proposal to accepted (checks declared hashes; pass --pdf if checking PDF hash).
python scripts/notation_patches.py accept \
  --patches review/patches.json --musicxml out/score/score.musicxml \
  --indices 0 --reviewer "reviewer-name" -o review/patches.accepted.json

# 4. Validate/apply. Either script:
python scripts/notation_patches.py apply \
  --input out/score/score.musicxml --patches review/patches.accepted.json \
  -o out/score/score.patched.musicxml

# or the pipeline CLI (tuplet before structural, ottava after inject):
python -m scorepipe.cli path/to/pages -o out/score/score.musicxml --mscz-out out/score/score.mscz \
  --patches review/patches.accepted.json --report out/report.json
```

`apply`, `review --patches` and the pipeline CLI only accept a file that went through `accept`:
every patch must carry `status: "accepted"` (a missing `status` does not count) and `accepted_by`
is written by `accept`. Every patch, proposed or accepted, needs `page` + `evidence` + `bbox` or
`crop`; a `replace`/`remove` patch retracts only the spanners overlapping its own range and lists
each retracted span in the run report.

## Pedal, wedge (hairpin), and dynamic patches

- **`pedal`**: writes MusicXML `<pedal>` directions between `start` and `end` (with optional `changes` anchors, `line` boolean, `placement`, and `mode`: `add`/`replace`/`remove`). A printed solid `Ped.` line is proposed evidence from `page_probe.py vector-spans`; the applied anchors still come from the score map, never from the bbox.
- **`wedge`**: writes MusicXML `<wedge>` crescendo/diminuendo hairpins (`subtype`: `crescendo` | `diminuendo`, optional `niente` boolean, `placement`, and `mode`).
- **`dynamic`**: writes a MusicXML `<dynamics>` mark at `measure`, `beat`, and `staff` (`mark` in standard dynamic symbols such as `pp`..`ff`, `mp`, `mf`, `sfz`, `fp`, etc., with optional `placement` and `mode`).

## Repeats, voltas, fermatas, and navigation

- **`repeat`**: writes forward (`location="left"`) or backward (`location="right"`) repeat barlines at `measure` (`direction`: `forward` | `backward`, optional `times` >= 2 on backward repeats, `mode`: `add`/`replace`/`remove`).
- **`volta`**: writes ending brackets (`start_measure`, `end_measure`, `number` such as `"1"` or `"1, 2"`, optional `stop_type`: `stop` | `discontinue`, optional `text`, `mode`: `add`/`replace`/`remove`). Merges cleanly with `<repeat>` on the same barline.
- **`fermata`**: attaches `<fermata>` to the note or rest at `measure`, `beat`, `staff` (optional `voice`, `type`: `upright` | `inverted`, `shape`: `normal` | `angled` | `square`, `mode`: `add`/`replace`/`remove`).
- **`navigation`**: writes `<segno/>` or `<coda/>` direction marks at `measure`, `beat`, `staff` (`mark`: `segno` | `coda`, optional `placement`: `above` | `below`, `mode`: `add`/`replace`/`remove`).

## Ornaments, glissandos, arpeggios, and parentheses

- **`ornament`**: attaches `<ornaments>` (`kind`: `trill` | `mordent` | `inverted-mordent` | `turn` | `inverted-turn` | `delayed-turn` | `tremolo`; `tremolo` emits single-note tremolo with optional `slashes` 1–5) at `measure`, `beat`, `staff` (optional `voice`, `placement`, `mode`).
- **`glissando`**: attaches paired `<glissando>` `start`/`stop` spanners between `start` and `end` anchors on `staff` (optional `voice`, `line_type`: `wavy` | `solid` | `dashed` | `dotted`, optional `text`, `mode`).
- **`arpeggio`**: attaches `<arpeggiate>` or `<non-arpeggiate>` at `measure`, `beat`, targeting either `staff` or a `staves` array (e.g. `[1, 2]` for a grand-staff cross-staff arpeggio sharing one `number`; optional `voice`, `kind`: `arpeggiate` | `non-arpeggiate`, `direction`: `none` | `up` | `down`, `mode`).
- **`parentheses`**: sets `parentheses="yes"` on the `<notehead>` (`target: notehead`, the default) or the `<accidental>` (`target: accidental`, or `both`) of the note matching `measure`, `beat`, `staff`, and `pitch` (optional `voice`, `mode`: `add` | `remove`).

All of these support optional `part` targeting (defaulting to the first part) and require `page` + `bbox`/`crop` + `evidence`.

## Lyrics

- **`lyric`**: attaches (or removes) one `<lyric>` syllable on the pitched note at `measure`, `beat`, `staff` (optional `voice` to disambiguate a shared onset). `verse` defaults to `1`; `text` is required for `add`/`replace`; `syllabic` is `single` | `begin` | `middle` | `end` (default `single`, which is also how a plain one-syllable word is written); `extend` (boolean) continues the syllable under the following notes — the printed hyphen between `begin` and `end` is MuseScore's own engraving, not a second element. `mode`: `add` | `replace` | `remove`.

## Harmony (chord symbols)

- **`harmony`**: writes a `<harmony>` mark at `measure`, `beat` (optional `staff`, defaulting to the first). `root` is a step with an optional accidental (`C`, `F#`, `Bb`); `kind` is a MusicXML harmony kind such as `major`, `minor`, `dominant`, `major-seventh`, `minor-seventh`, `half-diminished`, `suspended-fourth`, `power`, or `none` (default `major`); optional `bass` for a slash chord, and optional `text` to override the printed symbol instead of letting the renderer derive it from `root`/`kind`. `mode`: `add` | `replace` | `remove`.

## 8va range safety

The range is the risky part. The patch has one `staff` field; the compiler enforces:

- end is at or after start (same-beat single-chord ottava is allowed; end before start is rejected);
- measures exist;
- the start direction carries the expected `type` and `size`, and the stop is matched on its
  `number` (the verifier does not compare the stop's `size`);
- evidence and a bbox/crop are present in the schema.

The delivery loop must then:

1. render the patched `.mscz`;
2. inspect the start/end systems and the bracket extent;
3. if the end is ambiguous, keep it `unresolved` or revise the anchors;
4. never let the agent silently extend the spanner to "look plausible".

Pixel coordinates are evidence only; the applied range comes from musical anchors, not bbox.

## Scope

The supported patch operations are `ottava` (including single-chord same-beat), `clef`, `key`,
constrained same-voice `tuplet`, `chord-normalize`, `pedal`, `wedge`, `dynamic`, `repeat`, `volta`, `fermata`, `navigation`, `ornament`, `glissando`, `arpeggio`, `parentheses`, `lyric`, `harmony`, and exact-pair `tie`/`slur` add, replace and remove. Controlled pitch/octave/duration/delete/add `corrections` share the same `scripts/notation_patches.py accept/apply` CLI via `--corrections`: an `add` restores a printed note the OMR missed by turning a rest of the same duration into the note, or by joining a chord already in the score. Cross-voice rhythm repair and a note with no rest to take over still require dedicated compilers and render regressions.
