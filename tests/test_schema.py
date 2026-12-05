from __future__ import annotations

import json
import unittest
from pathlib import Path

try:
    from lxml import etree
except ImportError:  # pragma: no cover - optional dependency
    etree = None

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - optional dependency
    Draft202012Validator = None

from scorepipe.agent_facts import (
    CREDIT_JUSTIFY,
    CREDIT_TYPES,
    GRADUAL_TYPES,
    TEXT_JUSTIFY,
    merge_agent_facts,
    validate_agent_facts,
)
from scorepipe.core.tempo_words import TEMPO_WORDS
from scorepipe.instruments import INSTRUMENT_KEYS
from scorepipe.notation_patches import (
    ARPEGGIO_DIRECTIONS,
    ARPEGGIO_KINDS,
    CLEF_SIGNS,
    DYNAMIC_MARKS,
    FERMATA_SHAPES,
    FERMATA_TYPES,
    GLISSANDO_LINE_TYPES,
    HARMONY_KINDS,
    LYRIC_SYLLABICS,
    NAVIGATION_MARKS,
    ORNAMENT_KINDS,
    OTTAAVA_SUBTYPES,
    PARENTHESES_TARGETS,
    REPEAT_DIRECTIONS,
    SUPPORTED_PATCH_OPS,
    VOLTA_STOP_TYPES,
    WEDGE_SUBTYPES,
    validate_patches,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
SCHEMA = FIXTURES / "musicxml" / "sanity_schema.xsd"
SAMPLE = FIXTURES / "tiny.musicxml"
FACTS_SCHEMA = ROOT / "schemas" / "facts.schema.json"
PATCHES_SCHEMA = ROOT / "schemas" / "notation-patches.schema.json"


@unittest.skipIf(etree is None, "lxml is not installed")
class MusicXmlSchemaTest(unittest.TestCase):
    def test_sample_musicxml_validates(self):
        schema = etree.XMLSchema(etree.parse(str(SCHEMA)))
        document = etree.parse(str(SAMPLE))
        self.assertTrue(schema.validate(document), schema.error_log)


class JsonSchemaContractTest(unittest.TestCase):
    def test_facts_schema_enums_stay_in_sync_with_code(self):
        schema = json.loads(FACTS_SCHEMA.read_text(encoding="utf-8"))
        props = schema["properties"]
        self.assertEqual(
            set(props["credits"]["items"]["properties"]["type"]["enum"]), CREDIT_TYPES
        )
        self.assertEqual(
            set(props["credits"]["items"]["properties"]["justify"]["enum"]), CREDIT_JUSTIFY
        )
        self.assertEqual(
            set(props["marks"]["items"]["properties"]["justify"]["enum"]), TEXT_JUSTIFY
        )
        self.assertEqual(
            set(props["marks"]["items"]["properties"]["gradual"]["enum"]), GRADUAL_TYPES
        )
        self.assertEqual(
            set(props["marks"]["items"]["properties"]["tempo_word"]["enum"]), set(TEMPO_WORDS)
        )
        self.assertEqual(
            set(props["parts"]["items"]["properties"]["instrument"]["enum"]), set(INSTRUMENT_KEYS)
        )
        self.assertIn("producer", props)
        self.assertIn("unresolved", props)

    def test_patches_schema_enums_stay_in_sync_with_code(self):
        schema = json.loads(PATCHES_SCHEMA.read_text(encoding="utf-8"))
        defs = schema["$defs"]
        self.assertEqual(
            set(defs["ottava-patch"]["allOf"][1]["properties"]["subtype"]["enum"]),
            set(OTTAAVA_SUBTYPES),
        )
        self.assertEqual(
            set(defs["clef-patch"]["allOf"][1]["properties"]["clef"]["enum"]),
            CLEF_SIGNS,
        )
        self.assertEqual(
            set(defs["wedge-patch"]["allOf"][1]["properties"]["subtype"]["enum"]),
            set(WEDGE_SUBTYPES),
        )
        self.assertEqual(
            set(defs["dynamic-patch"]["allOf"][1]["properties"]["mark"]["enum"]),
            set(DYNAMIC_MARKS),
        )
        self.assertEqual(
            set(defs["repeat-patch"]["allOf"][1]["properties"]["direction"]["enum"]),
            set(REPEAT_DIRECTIONS),
        )
        self.assertEqual(
            set(defs["volta-patch"]["allOf"][1]["properties"]["stop_type"]["enum"]),
            set(VOLTA_STOP_TYPES),
        )
        self.assertEqual(
            set(defs["fermata-patch"]["allOf"][1]["properties"]["type"]["enum"]),
            set(FERMATA_TYPES),
        )
        self.assertEqual(
            set(defs["fermata-patch"]["allOf"][1]["properties"]["shape"]["enum"]),
            set(FERMATA_SHAPES),
        )
        self.assertEqual(
            set(defs["navigation-patch"]["allOf"][1]["properties"]["mark"]["enum"]),
            set(NAVIGATION_MARKS),
        )
        self.assertEqual(
            set(defs["ornament-patch"]["allOf"][1]["properties"]["kind"]["enum"]),
            set(ORNAMENT_KINDS),
        )
        self.assertEqual(
            set(defs["glissando-patch"]["allOf"][1]["properties"]["line_type"]["enum"]),
            set(GLISSANDO_LINE_TYPES),
        )
        self.assertEqual(
            set(defs["arpeggio-patch"]["allOf"][1]["properties"]["kind"]["enum"]),
            set(ARPEGGIO_KINDS),
        )
        self.assertEqual(
            set(defs["arpeggio-patch"]["allOf"][1]["properties"]["direction"]["enum"]),
            set(ARPEGGIO_DIRECTIONS),
        )
        self.assertEqual(
            set(defs["parentheses-patch"]["allOf"][1]["properties"]["target"]["enum"]),
            set(PARENTHESES_TARGETS),
        )
        self.assertEqual(
            set(defs["lyric-patch"]["allOf"][1]["properties"]["syllabic"]["enum"]),
            set(LYRIC_SYLLABICS),
        )
        self.assertEqual(
            set(defs["harmony-patch"]["allOf"][1]["properties"]["kind"]["enum"]),
            set(HARMONY_KINDS),
        )

    def test_patches_schema_covers_every_supported_op(self):
        schema = json.loads(PATCHES_SCHEMA.read_text(encoding="utf-8"))
        defs = schema["$defs"]
        schema_ops = {
            defs[item["$ref"].rsplit("/", 1)[-1]]["allOf"][1]["properties"]["op"]["const"]
            for item in schema["properties"]["patches"]["items"]["oneOf"]
        }
        self.assertEqual(schema_ops, set(SUPPORTED_PATCH_OPS))
        for op in ("tie", "slur"):
            note_pair = defs[f"{op}-patch"]["allOf"][1]
            self.assertEqual(
                note_pair["properties"]["mode"],
                {"enum": ["add", "replace", "remove"]},
            )
            self.assertEqual(
                note_pair["properties"]["start"], {"$ref": "#/$defs/note-anchor"}
            )
            self.assertEqual(note_pair["properties"]["end"], {"$ref": "#/$defs/note-anchor"})

    @unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
    def test_facts_schema_accepts_the_draft_review_flag_but_merge_drops_it(self):
        # ``marks[]`` is open (``additionalProperties: true``), so the review flag needs no new
        # enumerated property; it must still validate, and merge must not write it into facts.json.
        schema = json.loads(FACTS_SCHEMA.read_text(encoding="utf-8"))
        payload = {
            "producer": {"name": "agent-visual", "pages": [1], "pdf_sha256": "abc"},
            "marks": [
                {
                    "measure": 5,
                    "beat": 0,
                    "rehearsal": "A",
                    "page": 1,
                    "bbox": [60.0, 296.0, 69.0, 313.0],
                    "evidence": "boxed rehearsal letter above the second system",
                    "needs_confirmation": True,
                }
            ],
        }
        validator = Draft202012Validator(schema)
        self.assertEqual(list(validator.iter_errors(payload)), [])
        self.assertEqual(validate_agent_facts(payload, page_count=1), [])
        merged = merge_agent_facts([payload])
        self.assertEqual(len(merged["marks"]), 1)
        self.assertNotIn("needs_confirmation", merged["marks"][0])

    @unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
    def test_facts_payload_passes_both_json_schema_and_validator(self):
        schema = json.loads(FACTS_SCHEMA.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        payload = {
            "producer": {"name": "agent-visual", "pages": [1]},
            "credits": [
                {
                    "type": "title",
                    "text": "Song Title",
                    "page": 1,
                    "bbox": [200, 20, 400, 60],
                    "evidence": "top title",
                    "confidence": 0.99,
                }
            ],
            "marks": [
                {
                    "measure": 1,
                    "beat": 0,
                    "placement": "above",
                    "text": "rit.",
                    "gradual": "ritardando",
                    "length_measures": 2,
                    "page": 1,
                    "bbox": [50, 80, 120, 100],
                    "evidence": "rit. above m1",
                    "confidence": 0.95,
                },
                {
                    "measure": 1,
                    "beat": 0,
                    "tempo_word": "Vivace",
                    "page": 1,
                    "bbox": [50, 60, 120, 78],
                    "evidence": "bold tempo word above m1, no metronome mark printed",
                    "confidence": 0.98,
                }
            ],
            "parts": [
                {
                    "part": "P1",
                    "name": "Acoustic Guitar",
                    "abbreviation": "Guit.",
                    "instrument": "acoustic-guitar",
                    "page": 1,
                    "bbox": [20, 80, 90, 110],
                    "evidence": "staff 1 label: Acoustic Guitar",
                    "confidence": 0.98,
                }
            ],
            "corrections": [
                {
                    "measure": 3,
                    "beat": 1.5,
                    "staff": 1,
                    "voice": "1",
                    "from": "C8",
                    "to": "C7",
                    "status": "proposed",
                    "page": 1,
                    "bbox": [10, 20, 30, 40],
                    "evidence": "ledger line too high",
                }
            ],
            "unresolved": [{"page": 1, "measure": 2, "reason": "smudged dynamic"}],
        }
        errors = list(validator.iter_errors(payload))
        self.assertEqual(errors, [], [e.message for e in errors])
        self.assertEqual(validate_agent_facts(payload, page_count=1, measure_count=10), [])

    @unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
    def test_patches_payload_passes_both_json_schema_and_validator(self):
        schema = json.loads(PATCHES_SCHEMA.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        payload = {
            "patches": [
                {
                    "op": "ottava",
                    "part": "P2",
                    "subtype": "8vb",
                    "staff": 2,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 6, "beat": 3},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 100, 40],
                    "evidence": "8vb bracket under bass",
                },
                {
                    "op": "pedal",
                    "part": "P2",
                    "staff": 2,
                    "start": {"measure": 1, "beat": 0},
                    "changes": [{"measure": 2, "beat": 0}],
                    "end": {"measure": 2, "beat": 3},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 100, 40],
                    "evidence": "pedal line across m1-m2",
                },
                {
                    "op": "wedge",
                    "subtype": "crescendo",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 1},
                    "end": {"measure": 2, "beat": 2},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 100, 40],
                    "evidence": "cresc hairpin",
                },
                {
                    "op": "dynamic",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "mark": "mf",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 40],
                    "evidence": "mf at m1",
                },
                {
                    "op": "repeat",
                    "measure": 2,
                    "direction": "backward",
                    "times": 2,
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 80],
                    "evidence": "backward repeat at end of m2",
                },
                {
                    "op": "volta",
                    "start_measure": 2,
                    "end_measure": 2,
                    "number": "1",
                    "stop_type": "stop",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 80, 30],
                    "evidence": "1st ending bracket over m2",
                },
                {
                    "op": "fermata",
                    "measure": 3,
                    "beat": 0,
                    "staff": 1,
                    "type": "upright",
                    "shape": "normal",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 30, 30],
                    "evidence": "fermata over final note",
                },
                {
                    "op": "navigation",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "mark": "segno",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 30, 30],
                    "evidence": "segno above m1",
                },
                {
                    "op": "ornament",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "kind": "tremolo",
                    "slashes": 2,
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 30, 30],
                    "evidence": "2-slash tremolo on m1 beat 0",
                },
                {
                    "op": "glissando",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 1, "beat": 1},
                    "line_type": "wavy",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 50, 30],
                    "evidence": "wavy glissando",
                },
                {
                    "op": "arpeggio",
                    "measure": 1,
                    "beat": 0,
                    "staves": [1, 2],
                    "kind": "arpeggiate",
                    "direction": "up",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 30, 80],
                    "evidence": "grand-staff upward arpeggio",
                },
                {
                    "op": "parentheses",
                    "measure": 1,
                    "beat": 2,
                    "staff": 1,
                    "pitch": "E5",
                    "target": "both",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 10, 30, 30],
                    "evidence": "parenthesized optional notehead and accidental",
                },
                {
                    "op": "tie",
                    "part": "P2",
                    "mode": "remove",
                    "staff": 2,
                    "start": {"measure": 1, "beat": 3, "pitch": "B4"},
                    "end": {"measure": 2, "beat": 0, "pitch": "B4"},
                    "status": "accepted",
                    "accepted_by": "reviewer",
                    "page": 1,
                    "crop": "crops/tie.png",
                    "evidence": "spurious tie joining B4 across the barline",
                },
                {
                    "op": "slur",
                    "part": "P2",
                    "mode": "add",
                    "staff": 2,
                    "start": {"measure": 1, "beat": 3, "pitch": "B4"},
                    "end": {"measure": 2, "beat": 0, "pitch": "D5"},
                    "status": "accepted",
                    "accepted_by": "reviewer",
                    "page": 1,
                    "crop": "crops/slur.png",
                    "evidence": "phrase arc joining B4 to D5 across the barline",
                },
                {
                    "op": "clef",
                    "measure": 5,
                    "staff": 2,
                    "clef": "G",
                    "line": 2,
                    "from_measure": 4,
                    "status": "accepted",
                    "page": 1,
                    "crop": "crops/clef.png",
                    "evidence": "treble clef at m5",
                },
                {
                    "op": "tuplet",
                    "measure": 1,
                    "staff": 1,
                    "voice": "1",
                    "start": {"measure": 1, "beat": 0.0, "pitch": "D5"},
                    "end": {"measure": 1, "beat": 0.8333333333333334, "pitch": "D5"},
                    "actual_notes": 3,
                    "normal_notes": 2,
                    "note_count": 3,
                    "span_beats": 1,
                    "notes": [
                        {"pitch": "D5", "note_type": "eighth", "dots": 0, "duration": 4},
                        {"pitch": "C#5", "note_type": "eighth", "dots": 1, "duration": 6},
                        {"pitch": "D5", "note_type": "16th", "dots": 0, "duration": 2},
                    ],
                    "status": "accepted",
                    "page": 3,
                    "bbox": [1539, 2840, 2283, 3177],
                    "evidence": "mixed-duration triplet",
                },
            ]
        }
        errors = list(validator.iter_errors(payload))
        self.assertEqual(errors, [], [e.message for e in errors])
        non_tuplet = {"patches": [p for p in payload["patches"] if p["op"] != "tuplet"]}
        self.assertEqual(validate_patches(non_tuplet, require_acceptance=True), [])

        from xml.etree import ElementTree
        from scorepipe.core.document import Document

        tuplet_doc = Document(
            ElementTree.fromstring(
                """<score-partwise version="4.0">
                <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
                <part id="P1"><measure number="1">
                  <attributes><divisions>12</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
                  <note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><staff>1</staff></note>
                  <note><pitch><step>C</step><alter>1</alter><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><staff>1</staff></note>
                  <note><chord/><pitch><step>E</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice><type>eighth</type><dot/><staff>1</staff></note>
                  <forward><duration>2</duration><voice>1</voice><staff>1</staff></forward>
                  <note><pitch><step>D</step><octave>5</octave></pitch><duration>2</duration><voice>1</voice><type>16th</type><staff>1</staff></note>
                  <note><rest/><duration>36</duration><voice>1</voice><type>half</type><dot/><staff>1</staff></note>
                </measure></part>
                </score-partwise>"""
            )
        )
        tuplet_only = {"patches": [p for p in payload["patches"] if p["op"] == "tuplet"]}
        self.assertEqual(validate_patches(tuplet_only, tuplet_doc, require_acceptance=True), [])

    @unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
    def test_tie_and_slur_schema_allow_all_modes_but_require_complete_anchors(self):
        schema = json.loads(PATCHES_SCHEMA.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        for op in ("tie", "slur"):
            value = {
                "op": op,
                "staff": 1,
                "start": {"measure": 1, "beat": 3, "pitch": "B4"},
                "end": {"measure": 2, "beat": 0, "pitch": "B4"},
                "status": "accepted",
                "page": 1,
                "crop": f"crops/{op}.png",
                "evidence": "printed note pair",
            }
            for mode in (None, "add", "replace", "remove"):
                with self.subTest(op=op, mode=mode):
                    item = value if mode is None else {**value, "mode": mode}
                    self.assertEqual(list(validator.iter_errors({"patches": [item]})), [])
            bad_values = [
                {**value, "mode": "duplicate"},
                {key: item for key, item in value.items() if key != "staff"},
                {**value, "start": {"measure": 1, "beat": 3}},
            ]
            for bad in bad_values:
                with self.subTest(op=op, bad=bad):
                    self.assertTrue(list(validator.iter_errors({"patches": [bad]})))


if __name__ == "__main__":
    unittest.main()
