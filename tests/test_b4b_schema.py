"""Batch 4b-1: JSON Schema / Python validator alignment for facts and notation patches.

Every case here failed before the batch:

* the 12 non-``clef``/``tuplet`` patch validators accepted ``page`` *or* ``bbox`` *or* ``crop``,
  so a patch with a page number and no printed evidence passed validation; ``ottava`` did not
  check the evidence string at all;
* ``require_acceptance=True`` accepted a patch with no ``status`` (an omitted field is not an
  acceptance), and the schema only declared ``status``/``accepted_by`` for two of the 14 ops;
* ``schemas/facts.schema.json`` let a ``corrections`` entry without ``beat``/``staff`` through
  that ``scorepipe.corrections.validate_corrections`` then refuses;
* ``marks.length_fractions`` matched the empty string and ``"-"``; ``marks.justify`` had no enum
  and ``font_family``/``font_weight`` (read by ``scorepipe.passes.xml_facts``) were undeclared;
* ``validate_agent_facts`` raised ``AttributeError`` on a non-object claim and rewrote the
  caller's ``unresolved`` entries in place;
* ``merge_agent_facts`` deduplicated marks on (measure, beat, text, rehearsal, tempo) only, so a
  ``tempo_word``/``metronome``/``gradual``/``dashes``/``part`` variant was dropped as a duplicate;
* ``validate_corrections`` stopped checking anchors for every later entry once one entry had any
  problem.
"""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from xml.etree import ElementTree

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - optional dependency
    Draft202012Validator = None

from scorepipe.agent_facts import (
    MARK_IDENTITY_FIELDS,
    TEXT_JUSTIFY,
    merge_agent_facts,
    validate_agent_facts,
)
from scorepipe.corrections import validate_corrections
from scorepipe.core.document import Document
from scorepipe.notation_patches import SUPPORTED_PATCH_OPS, validate_patches

ROOT = Path(__file__).resolve().parents[1]
FACTS_SCHEMA = ROOT / "schemas" / "facts.schema.json"
PATCHES_SCHEMA = ROOT / "schemas" / "notation-patches.schema.json"

EVIDENCE = {
    "page": 3,
    "bbox": [120, 240, 180, 270],
    "bbox_space": "image-px",
    "evidence": "printed in the scan at m3",
}
ACCEPTED = {"status": "accepted", "accepted_by": "reviewer"}

#: One accepted, fully evidenced payload per operation.
ACCEPTED_PATCHES: dict[str, dict] = {
    "ottava": {
        "op": "ottava",
        "subtype": "8va",
        "staff": 1,
        "start": {"measure": 3, "beat": 0},
        "end": {"measure": 3, "beat": 2},
    },
    "pedal": {
        "op": "pedal",
        "staff": 1,
        "start": {"measure": 3, "beat": 0},
        "changes": [{"measure": 3, "beat": 2}],
        "end": {"measure": 3, "beat": 4},
        "line": True,
    },
    "wedge": {
        "op": "wedge",
        "subtype": "crescendo",
        "staff": 1,
        "start": {"measure": 3, "beat": 0},
        "end": {"measure": 3, "beat": 4},
        "niente": True,
    },
    "dynamic": {
        "op": "dynamic",
        "measure": 3,
        "beat": 0,
        "staff": 1,
        "mark": "mf",
    },
    "repeat": {"op": "repeat", "measure": 3, "direction": "backward", "times": 2},
    "volta": {
        "op": "volta",
        "start_measure": 3,
        "end_measure": 3,
        "number": "1, 2",
        "stop_type": "stop",
    },
    "fermata": {
        "op": "fermata",
        "measure": 3,
        "beat": 0,
        "staff": 1,
        "type": "upright",
        "shape": "normal",
    },
    "navigation": {
        "op": "navigation",
        "measure": 3,
        "beat": 0,
        "staff": 1,
        "mark": "segno",
    },
    "ornament": {
        "op": "ornament",
        "measure": 3,
        "beat": 0,
        "staff": 1,
        "kind": "tremolo",
        "slashes": 2,
    },
    "glissando": {
        "op": "glissando",
        "staff": 1,
        "start": {"measure": 3, "beat": 0},
        "end": {"measure": 3, "beat": 1},
        "line_type": "wavy",
    },
    "arpeggio": {
        "op": "arpeggio",
        "measure": 3,
        "beat": 0,
        "staves": [1, 2],
        "kind": "arpeggiate",
        "direction": "up",
    },
    "parentheses": {
        "op": "parentheses",
        "measure": 3,
        "beat": 0,
        "staff": 1,
        "pitch": "E5",
        "target": "both",
    },
    "key": {
        "op": "key",
        "measure": 3,
        "fifths": 2,
        "mode": "major",
    },
    "tie": {
        "op": "tie",
        "mode": "remove",
        "staff": 1,
        "start": {"measure": 3, "beat": 0, "pitch": "B4"},
        "end": {"measure": 3, "beat": 1, "pitch": "B4"},
    },
    "slur": {
        "op": "slur",
        "mode": "add",
        "staff": 1,
        "start": {"measure": 3, "beat": 0, "pitch": "B4"},
        "end": {"measure": 3, "beat": 1, "pitch": "D5"},
    },
    "clef": {
        "op": "clef",
        "measure": 3,
        "staff": 2,
        "clef": "F",
        "line": 4,
        "from_measure": 5,
    },
    "tuplet": {
        "op": "tuplet",
        "measure": 3,
        "staff": 1,
        "voice": "1",
        "start": {"measure": 3, "beat": 0, "pitch": "D5"},
        "end": {"measure": 3, "beat": 0.8333333333333334, "pitch": "D5"},
        "actual_notes": 3,
        "normal_notes": 2,
        "note_count": 3,
        "span_beats": 1,
    },
    "chord-normalize": {
        "op": "chord-normalize",
        "measure": 3,
        "beat": 1.5,
        "staff": 1,
        "voice": "1",
        "note_type": "16th",
        "dots": 0,
    },
    "lyric": {
        "op": "lyric",
        "measure": 1,
        "beat": 0,
        "staff": 1,
        "verse": 1,
        "text": "La",
        "syllabic": "single",
    },
    "harmony": {
        "op": "harmony",
        "measure": 1,
        "beat": 0,
        "staff": 1,
        "root": "C",
        "kind": "major-seventh",
        "bass": "G",
    },
}

#: Ops whose schema demands acceptance even for a proposal.
ALWAYS_ACCEPTED = ("clef", "key", "tuplet", "chord-normalize")


def accepted_patch(op: str, **overrides) -> dict:
    patch = dict(ACCEPTED_PATCHES[op], **EVIDENCE, **ACCEPTED)
    patch.update(overrides)
    return patch


def accepted_payload() -> dict:
    return {"patches": [accepted_patch(op) for op in ACCEPTED_PATCHES]}


def facts_payload(**sections) -> dict:
    payload = {"producer": {"name": "agent-visual", "pages": [1]}}
    payload.update(sections)
    return payload


def correction(**overrides) -> dict:
    item = {
        "measure": 1,
        "beat": 0,
        "staff": 1,
        "from": "C8",
        "to": "C7",
        "kind": "pitch",
        "status": "accepted",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "ledger line one octave too high",
    }
    item.update(overrides)
    return item


def fact_mark(**overrides) -> dict:
    mark = {
        "measure": 3,
        "beat": 0,
        "text": "Allegro",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "tempo above m3",
    }
    mark.update(overrides)
    return mark


def tiny_doc(note_xml: str) -> Document:
    return Document(
        ElementTree.fromstring(
            f"""<score-partwise version="4.0">
            <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
            <part id="P1"><measure number="1">
              <attributes><divisions>4</divisions>
                <time><beats>4</beats><beat-type>4</beat-type></time></attributes>
              {note_xml}
            </measure></part></score-partwise>"""
        )
    )


@unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
class PatchesSchemaAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(PATCHES_SCHEMA.read_text(encoding="utf-8"))
        cls.validator = Draft202012Validator(cls.schema)

    def schema_errors(self, payload: dict) -> list[str]:
        return [error.message for error in self.validator.iter_errors(payload)]

    def test_every_op_declares_the_acceptance_record(self):
        defs = self.schema["$defs"]
        self.assertIn("acceptance", defs)
        self.assertEqual(set(ACCEPTED_PATCHES), set(SUPPORTED_PATCH_OPS))
        for op in SUPPORTED_PATCH_OPS:
            with self.subTest(op=op):
                refs = [entry.get("$ref") for entry in defs[f"{op}-patch"]["allOf"]]
                self.assertIn("#/$defs/acceptance", refs)
                self.assertIn("#/$defs/evidence", refs)

    def test_every_accepted_patch_passes_schema_and_python(self):
        payload = accepted_payload()
        self.assertEqual(self.schema_errors(payload), [])
        non_tuplet = {"patches": [p for p in payload["patches"] if p["op"] != "tuplet"]}
        self.assertEqual(validate_patches(non_tuplet, require_acceptance=True), [])
        # ``tuplet`` additionally needs the score to check its note run against; without one the
        # only complaint may be the missing document (``tests/test_schema.py`` covers the
        # accepted-tuplet path against a real measure).
        tuplet_only = {"patches": [p for p in payload["patches"] if p["op"] == "tuplet"]}
        self.assertEqual(
            validate_patches(tuplet_only, require_acceptance=True),
            ["patches[0]: tuplet validation requires a document"],
        )

    def test_schema_and_python_reject_the_same_evidence_gaps(self):
        expected = {
            "page": "page must be a positive integer",
            "evidence": "evidence is required",
            "bbox": "bbox or crop is required",
        }
        for op in ACCEPTED_PATCHES:
            for missing, message in expected.items():
                with self.subTest(op=op, missing=missing):
                    patch = accepted_patch(op)
                    del patch[missing]
                    payload = {"patches": [patch]}
                    problems = validate_patches(payload)
                    self.assertTrue(
                        any(message in problem for problem in problems),
                        f"{op} without {missing}: {problems}",
                    )
                    self.assertTrue(
                        self.schema_errors(payload), f"{op} without {missing} passed the schema"
                    )


class PatchesEvidenceContractTest(unittest.TestCase):
    """A patch needs page + evidence + bbox/crop, and each is checked on its own."""

    def test_page_alone_is_not_evidence(self):
        for op in ACCEPTED_PATCHES:
            with self.subTest(op=op):
                page_only = accepted_patch(op)
                del page_only["bbox"]
                problems = validate_patches({"patches": [page_only]})
                self.assertTrue(any("bbox or crop is required" in p for p in problems), problems)

    def test_ottava_checks_the_evidence_string(self):
        silent = accepted_patch("ottava", evidence="")
        self.assertTrue(
            any("evidence is required" in p for p in validate_patches({"patches": [silent]}))
        )

    def test_malformed_bbox_is_reported(self):
        bad = accepted_patch("pedal", bbox=[1, 2])
        self.assertTrue(any("bbox must be" in p for p in validate_patches({"patches": [bad]})))

    def test_crop_alone_satisfies_the_visual_evidence(self):
        cropped = accepted_patch("dynamic")
        del cropped["bbox"]
        cropped["crop"] = "crops/dynamic-m3.png"
        self.assertEqual(validate_patches({"patches": [cropped]}), [])

    def test_require_acceptance_refuses_a_missing_status(self):
        for op in ACCEPTED_PATCHES:
            with self.subTest(op=op):
                patch = accepted_patch(op)
                del patch["status"]
                payload = {"patches": [patch]}
                self.assertTrue(
                    validate_patches(payload, require_acceptance=True),
                    "an omitted status is not an acceptance",
                )
                if op not in ALWAYS_ACCEPTED:
                    # without the apply gate the same payload is a legal proposal
                    self.assertEqual(validate_patches(payload), [])

    def test_require_acceptance_refuses_proposed(self):
        payload = {"patches": [accepted_patch("wedge", status="proposed")]}
        self.assertTrue(validate_patches(payload, require_acceptance=True))

    def test_unknown_status_is_rejected(self):
        payload = {"patches": [accepted_patch("wedge", status="rejected")]}
        self.assertTrue(any("status must be" in p for p in validate_patches(payload)))

    def test_accepted_by_must_be_a_non_empty_string(self):
        for value in ("", 7):
            with self.subTest(value=value):
                payload = {"patches": [accepted_patch("fermata", accepted_by=value)]}
                problems = validate_patches(payload)
                self.assertTrue(any("accepted_by" in p for p in problems), problems)


@unittest.skipIf(Draft202012Validator is None, "jsonschema is not installed")
class FactsSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(FACTS_SCHEMA.read_text(encoding="utf-8"))
        cls.validator = Draft202012Validator(cls.schema)

    def schema_errors(self, payload: dict) -> list[str]:
        return [error.message for error in self.validator.iter_errors(payload)]

    def test_corrections_require_beat_and_staff(self):
        self.assertEqual(self.schema_errors(facts_payload(corrections=[correction()])), [])
        for field in ("beat", "staff"):
            with self.subTest(field=field):
                item = correction()
                del item[field]
                self.assertTrue(self.schema_errors(facts_payload(corrections=[item])))
                self.assertTrue(
                    validate_corrections([item]), "validate_corrections must refuse it too"
                )

    def test_corrections_require_page_evidence_and_a_bbox_or_crop(self):
        for field in ("page", "evidence"):
            with self.subTest(field=field):
                item = correction()
                del item[field]
                self.assertTrue(self.schema_errors(facts_payload(corrections=[item])))
                self.assertTrue(validate_corrections([item]))
        cropped = correction()
        del cropped["bbox"]
        cropped["crop"] = "crops/ledger-m1.png"
        self.assertEqual(self.schema_errors(facts_payload(corrections=[cropped])), [])
        self.assertEqual(validate_corrections([cropped]), [])

    def test_length_fractions_needs_a_real_fraction(self):
        for value in ("", "-", "1", "1/", "/4"):
            with self.subTest(value=value):
                self.assertTrue(
                    self.schema_errors(facts_payload(marks=[fact_mark(length_fractions=value)])),
                    f"length_fractions {value!r} must not validate",
                )
        for value in ("1/4", "-1/8", "3/16"):
            with self.subTest(value=value):
                self.assertEqual(
                    self.schema_errors(facts_payload(marks=[fact_mark(length_fractions=value)])), []
                )

    def test_mark_justify_is_an_enum_in_schema_and_python(self):
        props = self.schema["properties"]["marks"]["items"]["properties"]
        self.assertEqual(set(props["justify"]["enum"]), TEXT_JUSTIFY)
        self.assertEqual(self.schema_errors(facts_payload(marks=[fact_mark(justify="center")])), [])
        self.assertEqual(validate_agent_facts(facts_payload(marks=[fact_mark(justify="center")])), [])
        self.assertTrue(self.schema_errors(facts_payload(marks=[fact_mark(justify="top")])))
        self.assertTrue(
            any(
                "justify" in problem
                for problem in validate_agent_facts(facts_payload(marks=[fact_mark(justify="top")]))
            )
        )

    def test_mark_font_family_and_weight_are_declared(self):
        props = self.schema["properties"]["marks"]["items"]["properties"]
        self.assertIn("font_family", props)
        self.assertIn("font_weight", props)
        payload = facts_payload(
            marks=[fact_mark(font_family="Times New Roman", font_weight="bold")]
        )
        self.assertEqual(self.schema_errors(payload), [])
        self.assertEqual(validate_agent_facts(payload), [])


class AgentFactsRobustnessTest(unittest.TestCase):
    def test_non_object_claims_report_a_problem_instead_of_raising(self):
        payload = facts_payload(
            credits=["x"], marks=["x"], parts=["x"], corrections=["x"], unresolved=["x"]
        )
        problems = validate_agent_facts(payload)
        for section in ("credits", "marks", "parts", "corrections", "unresolved"):
            with self.subTest(section=section):
                self.assertTrue(
                    any(
                        problem.startswith(f"{section}[0]: must be an object")
                        for problem in problems
                    ),
                    problems,
                )

    def test_a_non_array_section_is_reported_once(self):
        problems = validate_agent_facts(facts_payload(marks="not-an-array"))
        self.assertEqual(problems, ["marks must be an array"])

    def test_validation_does_not_mutate_the_callers_payload(self):
        payload = facts_payload(
            marks=[fact_mark()],
            credits=[
                {
                    "type": "title",
                    "text": "  Song Title  ",
                    "page": 1,
                    "bbox": [10, 10, 300, 60],
                    "evidence": "top of page 1",
                }
            ],
            unresolved=[{"page": 1, "note": "smudged dynamic"}],
        )
        before = copy.deepcopy(payload)
        self.assertEqual(validate_agent_facts(payload), [])
        self.assertEqual(payload, before, "validation normalised the caller's dict in place")


class MergeDedupIdentityTest(unittest.TestCase):
    #: Mark fields that describe the evidence, not the claim: two pages may crop the same mark
    #: differently and still describe one mark.
    WITHHELD = {"page", "bbox", "bbox_space", "crop", "evidence", "confidence"}

    def page(self, **overrides) -> dict:
        payload = facts_payload(marks=[])
        payload.update(overrides)
        return payload

    def test_the_dedup_table_covers_every_declared_mark_field(self):
        schema = json.loads(FACTS_SCHEMA.read_text(encoding="utf-8"))
        declared = set(schema["properties"]["marks"]["items"]["properties"]) - self.WITHHELD
        self.assertEqual(
            declared,
            set(MARK_IDENTITY_FIELDS),
            "a mark field that is not in MARK_IDENTITY_FIELDS is silently dropped as a duplicate",
        )

    def test_mark_identity_covers_every_semantic_field(self):
        sample = fact_mark(
            part="P2",
            measure=3,
            staff=2,
            beat=1.5,
            placement="above",
            rehearsal="A",
            tempo=88,
            metronome=120,
            tempo_word="Allegro",
            gradual="accelerando",
            length_measures=2,
            length_fractions="1/4",
            dashes=True,
            beat_unit="quarter",
            italic=True,
            font_size=12,
            font_family="Times New Roman",
            font_weight="bold",
            justify="center",
            literal_text=False,
        )
        self.assertEqual(set(sample) - self.WITHHELD, set(MARK_IDENTITY_FIELDS))
        for field in MARK_IDENTITY_FIELDS:
            with self.subTest(field=field):
                variant = dict(sample)
                value = sample[field]
                if field == "part":
                    variant[field] = "P1"
                elif isinstance(value, bool):
                    variant[field] = not value
                elif isinstance(value, (int, float)):
                    variant[field] = value + 1
                else:
                    variant[field] = f"{value}-other"
                merged = merge_agent_facts(
                    [self.page(marks=[sample]), self.page(marks=[variant])]
                )
                self.assertEqual(
                    len(merged["marks"]),
                    2,
                    f"marks differing only in {field} were collapsed into one claim",
                )

    def test_identical_marks_still_merge_and_int_float_beats_agree(self):
        merged = merge_agent_facts(
            [self.page(marks=[fact_mark(beat=0)]), self.page(marks=[fact_mark(beat=0.0)])]
        )
        self.assertEqual(len(merged["marks"]), 1)

    def test_same_word_on_two_parts_survives_the_merge(self):
        merged = merge_agent_facts(
            [
                self.page(marks=[fact_mark(part="P1")]),
                self.page(marks=[fact_mark(part="P2")]),
            ]
        )
        self.assertEqual([mark["part"] for mark in merged["marks"]], ["P1", "P2"])

    def test_non_object_claims_are_dropped_by_the_merge(self):
        merged = merge_agent_facts([self.page(marks=["x"], credits=[1], corrections=[None])])
        self.assertEqual(merged["marks"], [])
        self.assertEqual(merged["credits"], [])
        self.assertEqual(merged["corrections"], [])


class CorrectionsAnchorIsolationTest(unittest.TestCase):
    def doc(self) -> Document:
        return tiny_doc(
            "<note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration>"
            "<voice>1</voice><type>whole</type><staff>1</staff></note>"
        )

    def test_a_bad_entry_does_not_skip_anchor_checks_for_later_entries(self):
        items = [correction(staff=0), correction(beat=2, to="D5")]
        problems = validate_corrections(items, self.doc())
        self.assertTrue(any("staff must be a positive integer" in p for p in problems), problems)
        self.assertTrue(any("anchor matched no note" in p for p in problems), problems)

    def test_a_later_bad_entry_does_not_hide_an_earlier_anchor_problem(self):
        items = [correction(beat=2, to="D5"), correction(staff=0)]
        problems = validate_corrections(items, self.doc())
        self.assertTrue(any("anchor matched no note" in p for p in problems), problems)
        self.assertTrue(any("staff must be a positive integer" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
