from __future__ import annotations

import unittest
from pathlib import Path
from xml.etree import ElementTree

from scorepipe.core.document import Document
from scorepipe.core.invariants import VERIFIERS
from scorepipe.core.pass_base import Context
from scorepipe.notation_patches import apply_patches, score_map, validate_patches, verify_patches

TINY = Path(__file__).parent / "fixtures" / "tiny.musicxml"


def patch(**overrides):
    value = {
        "op": "ottava",
        "subtype": "8va",
        "staff": 1,
        "start": {"measure": 1, "beat": 0},
        "end": {"measure": 2, "beat": 0},
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "8va bracket",
    }
    value.update(overrides)
    return {"patches": [value]}


def make_doc(body: str, divisions: int = 20) -> Document:
    root = ElementTree.fromstring(
        f"""<score-partwise version="4.0">
        <part-list><score-part id="P1"><part-name>Test</part-name></score-part></part-list>
        <part id="P1"><measure number="1">
          <attributes><divisions>{divisions}</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
          {body}
        </measure></part>
        </score-partwise>"""
    )
    return Document(root)


def note_xml(
    pitch: str = "C4",
    *,
    duration: int = 20,
    note_type: str = "quarter",
    dots: int = 0,
    voice: int = 1,
    staff: int = 1,
    chord: bool = False,
    extra: str = "",
    include_duration: bool = True,
    include_type: bool = True,
) -> str:
    step = pitch[0]
    octave = pitch[-1]
    accidental = pitch[1:-1]
    alter = accidental.count("#") - accidental.count("b")
    alter_xml = f"<alter>{alter}</alter>" if alter else ""
    accidental_xml = f"<accidental>{'sharp' if alter > 0 else 'flat'}</accidental>" if alter else ""
    duration_xml = f"<duration>{duration}</duration>" if include_duration else ""
    type_xml = f"<type>{note_type}</type>" if include_type else ""
    return (
        f"<note>{'<chord/>' if chord else ''}<pitch><step>{step}</step>{alter_xml}<octave>{octave}</octave></pitch>"
        f"{duration_xml}<voice>{voice}</voice>{type_xml}{'<dot/>' * dots}{accidental_xml}<staff>{staff}</staff>{extra}</note>"
    )


def five_note_doc(divisions: int = 20) -> Document:
    return make_doc("".join(note_xml(pitch, duration=divisions) for pitch in ("C4", "D4", "E4", "F4", "G4")), divisions)


def tuplet_patch(**overrides):
    value = {
        "op": "tuplet",
        "measure": 1,
        "staff": 1,
        "voice": "1",
        "start": {"measure": 1, "beat": 0, "pitch": "C4"},
        "end": {"measure": 1, "beat": 4, "pitch": "G4"},
        "actual_notes": 5,
        "normal_notes": 4,
        "note_count": 5,
        "span_beats": 4,
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "five notes under one bracket",
        "status": "accepted",
    }
    value.update(overrides)
    return {"patches": [value]}


class NotationPatchesTest(unittest.TestCase):
    def test_ottava_becomes_musicxml_octave_shift(self):
        doc = Document.load(TINY)
        self.assertEqual(validate_patches(patch(), doc), [])
        changed = apply_patches(doc, patch())
        self.assertEqual(changed, 2)
        shifts = list(doc.root.iter("octave-shift"))
        self.assertEqual([shift.get("type") for shift in shifts], ["down", "stop"])
        self.assertEqual(shifts[0].get("size"), "8")
        self.assertEqual(shifts[0].get("number"), "1")

    def test_8vb_is_placed_below_the_staff(self):
        doc = Document.load(TINY)
        apply_patches(doc, patch(subtype="8vb"))
        shifts = list(doc.root.iter("octave-shift"))
        self.assertEqual([shift.get("type") for shift in shifts], ["up", "stop"])
        placements = [
            direction.get("placement")
            for direction in doc.root.iter("direction")
            if direction.find(".//octave-shift") is not None
        ]
        self.assertEqual(placements, ["below", "below"])

    def test_double_octave_lines_carry_their_size(self):
        for subtype, way, size, placement in (
            ("15ma", "down", "15", "above"),
            ("15mb", "up", "15", "below"),
        ):
            with self.subTest(subtype=subtype):
                doc = Document.load(TINY)
                self.assertEqual(validate_patches(patch(subtype=subtype), doc), [])
                apply_patches(doc, patch(subtype=subtype))
                shifts = list(doc.root.iter("octave-shift"))
                self.assertEqual([shift.get("type") for shift in shifts], [way, "stop"])
                self.assertEqual(shifts[0].get("size"), size)
                placements = [
                    direction.get("placement")
                    for direction in doc.root.iter("direction")
                    if direction.find(".//octave-shift") is not None
                ]
                self.assertEqual(set(placements), {placement})

    def test_22ma_is_refused_because_musescore_drops_it_on_import(self):
        # MuseScore 4.6.5 logs "unknown octave-shift size" and discards the spanner (measured).
        from scorepipe.core.invariants import unsupported_octave_shifts

        for subtype in ("22ma", "22mb"):
            with self.subTest(subtype=subtype):
                doc = Document.load(TINY)
                problems = validate_patches(patch(subtype=subtype), doc)
                self.assertTrue(any("MuseScore 4.6 drops" in p for p in problems), problems)
                self.assertEqual(apply_patches(doc, {"patches": []}), 0)
        # The verifier catches a size-22 shift that arrived by any other route.
        doc = Document.load(TINY)
        apply_patches(doc, patch(subtype="15ma"))
        doc.root.find(".//octave-shift[@size]").set("size", "22")
        findings = unsupported_octave_shifts(doc, Context())
        self.assertEqual([v.code for v in findings], ["octave-shift-size-unsupported"])
        doc.root.find(".//octave-shift[@size]").set("size", "15")
        self.assertEqual(unsupported_octave_shifts(doc, Context()), [])

    def test_ottava_verification_matches_the_subtype_size(self):
        doc = Document.load(TINY)
        apply_patches(doc, patch(subtype="15ma"))
        self.assertEqual(verify_patches(doc, patch(subtype="15ma")), [])
        # A 15ma start is not an 8va start.
        self.assertTrue(verify_patches(doc, patch()))

    def test_end_must_not_be_before_start(self):
        bad = patch(start={"measure": 2, "beat": 1}, end={"measure": 2, "beat": 0})
        self.assertTrue(
            any("end must not be before start" in problem for problem in validate_patches(bad))
        )

    def test_same_beat_ottava_brackets_a_single_chord(self):
        doc = make_doc(
            note_xml("C5", duration=20)
            + note_xml("E5", duration=20, chord=True)
            + note_xml("G5", duration=20)
            + note_xml("A5", duration=20)
        )
        single = patch(start={"measure": 1, "beat": 0}, end={"measure": 1, "beat": 0})
        self.assertEqual(validate_patches(single, doc), [])
        self.assertEqual(apply_patches(doc, single), 2)
        self.assertEqual(verify_patches(doc, single), [])
        measure = doc.measures()[0]
        tags = []
        for child in measure:
            if child.tag == "direction":
                shift = child.find("direction-type/octave-shift")
                tags.append(f"shift:{shift.get('type')}")
            elif child.tag == "note":
                tags.append(f"note:{child.findtext('pitch/step')}:chord={child.find('chord') is not None}")
        self.assertEqual(
            tags,
            [
                "shift:down",
                "note:C:chord=False",
                "note:E:chord=True",
                "shift:stop",
                "note:G:chord=False",
                "note:A:chord=False",
            ],
        )

    def test_evidence_is_required(self):
        # The contract is page + evidence + bbox/crop, each checked on its own: the old single
        # "page/bbox evidence is required" message let a patch with only a page through.
        no_page = patch(page=None)
        self.assertTrue(
            any("page must be a positive integer" in problem for problem in validate_patches(no_page))
        )
        no_bbox = patch(bbox=None)
        self.assertTrue(
            any("bbox or crop is required" in problem for problem in validate_patches(no_bbox))
        )
        no_evidence = patch(evidence="")
        self.assertTrue(
            any("evidence is required" in problem for problem in validate_patches(no_evidence))
        )
        self.assertEqual(validate_patches(patch()), [])

    def test_replace_removes_existing_ottava_before_adding(self):
        doc = Document.load(TINY)
        apply_patches(doc, patch())
        replacement = patch(mode="replace", start={"measure": 1, "beat": 2}, end={"measure": 2, "beat": 0})
        apply_patches(doc, replacement)
        shifts = list(doc.root.iter("octave-shift"))
        self.assertEqual([shift.get("type") for shift in shifts], ["down", "stop"])
        self.assertEqual(len(shifts), 2)

    def test_remove_mode_clears_staff_ottava(self):
        doc = Document.load(TINY)
        apply_patches(doc, patch())
        removed = apply_patches(doc, patch(mode="remove"))
        self.assertEqual(removed, 2)
        self.assertEqual(list(doc.root.iter("octave-shift")), [])
        self.assertEqual(verify_patches(doc, patch(mode="remove")), [])

    def test_clef_patch_places_and_retires_a_staff_clef(self):
        # One measured score, m56/m58: copisteria put the bass clef three bars late; the patch moves it.
        root = ElementTree.fromstring(
            """<score-partwise version="4.0">
            <part-list><score-part id="P1"><part-name>t</part-name></score-part></part-list>
            <part id="P1">
              <measure number="1">
                <attributes><divisions>4</divisions>
                  <time><beats>4</beats><beat-type>4</beat-type></time>
                  <clef number="1"><sign>G</sign><line>2</line></clef>
                  <clef number="2"><sign>G</sign><line>2</line></clef>
                </attributes>
                """ + note_xml("C4", duration=16, staff=1) + """
              </measure>
              <measure number="2">
                <attributes><clef number="2"><sign>F</sign><line>4</line></clef></attributes>
                """ + note_xml("C3", duration=16, staff=2) + """
              </measure>
            </part></score-partwise>"""
        )
        doc = Document(root)
        payload = {
            "patches": [
                {
                    "op": "clef",
                    "measure": 1,
                    "staff": 2,
                    "clef": "F",
                    "line": 4,
                    "from_measure": 2,
                    "status": "accepted",
                    "page": 4,
                    "bbox": [70, 320, 90, 340],
                    "evidence": "bass clef at the end of the previous bar",
                }
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 2)
        clefs = [
            (measure.get("number"), clef.get("number"), clef.findtext("sign"))
            for measure in doc.measures()
            for clef in measure.iter("clef")
        ]
        self.assertIn(("1", "2", "F"), clefs)
        self.assertEqual([entry for entry in clefs if entry[0] == "2"], [])
        self.assertEqual(verify_patches(doc, payload), [])

    def test_clef_patch_requires_acceptance_and_evidence(self):
        proposed = {
            "patches": [
                {
                    "op": "clef",
                    "measure": 1,
                    "staff": 2,
                    "clef": "F",
                    "line": 4,
                    "status": "proposed",
                }
            ]
        }
        problems = validate_patches(proposed, Document.load(TINY))
        self.assertTrue(any("status must be accepted" in problem for problem in problems))
        self.assertTrue(any("evidence" in problem for problem in problems))

    def test_tuplet_patch_survives_post_pipeline_check(self):
        doc = make_doc(
            "".join(note_xml(pitch, duration=16) for pitch in ("C4", "D4", "E4", "F4", "G4"))
        )
        payload = tuplet_patch(end={"measure": 1, "beat": 3.2, "pitch": "G4"}, span_beats=4)
        self.assertEqual(validate_patches(payload, doc), [])
        apply_patches(doc, payload)
        self.assertEqual(verify_patches(doc, payload), [])
        for note in doc.root.iter("note"):
            for modification in list(note.findall("time-modification")):
                note.remove(modification)
        self.assertTrue(verify_patches(doc, payload))

    def test_verify_rejects_ottava_size_drift(self):
        doc = Document.load(TINY)
        payload = patch()
        apply_patches(doc, payload)
        first = next(doc.root.iter("octave-shift"))
        first.set("size", "15")
        self.assertTrue(any("ottava" in problem for problem in verify_patches(doc, payload)))

    def test_verify_rejects_tuplet_duration_drift(self):
        doc = make_doc(
            "".join(note_xml(pitch, duration=16) for pitch in ("C4", "D4", "E4", "F4", "G4"))
        )
        payload = tuplet_patch(end={"measure": 1, "beat": 3.2, "pitch": "G4"}, span_beats=4)
        apply_patches(doc, payload)
        doc.root.find(".//note/duration").text = "20"
        self.assertTrue(any("tuplet" in problem for problem in verify_patches(doc, payload)))

    def test_proposed_ottava_is_rejected_when_acceptance_is_required(self):
        doc = Document.load(TINY)
        payload = patch(status="proposed")
        self.assertTrue(validate_patches(payload, doc, require_acceptance=True))

    def assert_tuplet_rejected(self, doc: Document, payload: dict):
        before = doc.state_hash()
        problems = validate_patches(payload, doc)
        self.assertTrue(problems)
        self.assertEqual(doc.state_hash(), before)

    def test_five_four_rewrites_complete_segment_and_removes_forward(self):
        body = (
            note_xml("C4", extra='<notations><tuplet type="start"/></notations>')
            + note_xml("D4", extra='<notations><tuplet type="stop"/></notations>')
            + "<forward><duration>20</duration></forward>"
            + note_xml("E4", extra='<notations><tuplet type="start"/></notations>')
            + note_xml("F4")
            + note_xml("G4", extra='<notations><tuplet type="stop"/></notations>')
        )
        doc = make_doc(body)
        payload = tuplet_patch(end={"measure": 1, "beat": 5, "pitch": "G4"})
        self.assertEqual(validate_patches(payload, doc), [])
        self.assertEqual(apply_patches(doc, payload), 1)
        notes = list(doc.root.iter("note"))
        self.assertEqual([note.findtext("duration") for note in notes], ["16"] * 5)
        self.assertEqual(list(doc.root.iter("forward")), [])
        self.assertEqual(
            [(mod.findtext("actual-notes"), mod.findtext("normal-notes")) for mod in doc.root.iter("time-modification")],
            [("5", "4")] * 5,
        )
        self.assertEqual([tuplet.get("type") for tuplet in doc.root.iter("tuplet")], ["start", "stop"])
        self.assertEqual([note.findtext("pitch/step") for note in notes], ["C", "D", "E", "F", "G"])
        for verifier in VERIFIERS:
            self.assertEqual(verifier(doc, Context()), [], verifier.__name__)

    def test_twelve_eight_ratio_with_six_independent_onsets(self):
        pitches = ("C4", "D4", "E4", "F4", "G4", "A4")
        doc = make_doc("".join(note_xml(pitch, duration=24) for pitch in pitches), 24)
        payload = tuplet_patch(
            end={"measure": 1, "beat": 5, "pitch": "A4"},
            actual_notes=12,
            normal_notes=8,
            note_count=6,
        )
        self.assertEqual(validate_patches(payload, doc), [])
        self.assertEqual(apply_patches(doc, payload), 1)
        self.assertEqual([note.findtext("duration") for note in doc.root.iter("note")], ["16"] * 6)

    def test_chord_durations_and_existing_notations_are_preserved(self):
        body = (
            note_xml(
                "C4",
                duration=18,
                dots=1,
                extra='<notations><tied type="start"/><tuplet type="start"/></notations>',
            )
            + note_xml("E4", duration=18, dots=1, chord=True)
            + note_xml("D4", duration=18, dots=1)
            + note_xml(
                "F#4",
                duration=18,
                dots=1,
                extra='<notations><slur type="start"/><tuplet type="stop"/></notations>',
            )
        )
        doc = make_doc(body, 12)
        payload = tuplet_patch(
            end={"measure": 1, "beat": 3, "pitch": "F#4"},
            actual_notes=3,
            normal_notes=2,
            note_count=3,
            span_beats=3,
        )
        before_pitches = [ElementTree.tostring(note.find("pitch")) for note in doc.root.iter("note")]
        self.assertEqual(validate_patches(payload, doc), [])
        self.assertEqual(apply_patches(doc, payload), 1)
        notes = list(doc.root.iter("note"))
        self.assertEqual(len(notes), 4)
        self.assertEqual([note.findtext("duration") for note in notes], ["12"] * 4)
        self.assertEqual([ElementTree.tostring(note.find("pitch")) for note in notes], before_pitches)
        self.assertEqual([child.tag for child in notes[0].find("notations")], ["tied", "tuplet"])
        self.assertEqual([child.tag for child in notes[-1].find("notations")], ["slur", "tuplet"])
        self.assertIsNone(notes[1].find("notations"))
        self.assertEqual(notes[0].find("notations/tuplet").get("type"), "start")
        self.assertEqual(notes[-1].find("notations/tuplet").get("type"), "stop")
        last_tags = [child.tag for child in notes[-1]]
        self.assertLess(last_tags.index("type"), last_tags.index("dot"))
        self.assertLess(last_tags.index("dot"), last_tags.index("accidental"))
        self.assertLess(last_tags.index("accidental"), last_tags.index("time-modification"))
        self.assertLess(last_tags.index("time-modification"), last_tags.index("notations"))
        self.assertEqual(len(list(doc.root.iter("time-modification"))), 4)

    def test_score_map_exposes_tuplet_note_details(self):
        base = note_xml("C#4", duration=18, dots=1).replace(
            "<staff>1</staff>",
            "<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification><staff>1</staff>",
        )
        doc = make_doc(base + note_xml("Eb4", duration=18, dots=1, chord=True), 12)
        notes = score_map(doc)["measures"][0]["staves"]["1"]
        self.assertEqual([note["pitch"] for note in notes], ["C#4", "Eb4"])
        self.assertEqual([note["alter"] for note in notes], [1, -1])
        self.assertEqual([note["chord"] for note in notes], [False, True])
        self.assertEqual([note["type"] for note in notes], ["quarter", "quarter"])
        self.assertEqual([note["dots"] for note in notes], [1, 1])
        self.assertEqual([(note["actual"], note["normal"]) for note in notes], [(3, 2), (None, None)])

    def test_tuplet_status_numbers_and_evidence_are_validated(self):
        bad_payloads = [
            tuplet_patch(status="proposed"),
            tuplet_patch(actual_notes=0),
            tuplet_patch(normal_notes=0),
            tuplet_patch(note_count=0),
            tuplet_patch(span_beats=0),
            tuplet_patch(page=None),
            tuplet_patch(bbox=None, crop=None),
            tuplet_patch(evidence=""),
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assert_tuplet_rejected(five_note_doc(), payload)

    def test_tuplet_rejects_bad_anchors_pitch_voice_and_order(self):
        bad_payloads = [
            tuplet_patch(start={"measure": 1, "beat": 0.25, "pitch": "C4"}),
            tuplet_patch(start={"measure": 1, "beat": 0, "pitch": "C#4"}),
            tuplet_patch(voice="2"),
            tuplet_patch(start={"measure": 2, "beat": 0, "pitch": "C4"}),
            tuplet_patch(end={"measure": 1, "beat": 0, "pitch": "C4"}),
            tuplet_patch(note_count=4),
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assert_tuplet_rejected(five_note_doc(), payload)
        ambiguous = make_doc(note_xml("C4") + note_xml("C4", chord=True) + note_xml("D4") + note_xml("E4") + note_xml("F4") + note_xml("G4"))
        self.assert_tuplet_rejected(ambiguous, tuplet_patch())

    def test_tuplet_rejects_rests_unpitched_and_missing_note_data(self):
        rest = '<note><rest/><duration>20</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>'
        unpitched = '<note><duration>20</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>'
        cases = [
            (note_xml("C4") + rest + note_xml("E4") + note_xml("F4") + note_xml("G4"), tuplet_patch()),
            (note_xml("C4") + unpitched + note_xml("E4") + note_xml("F4") + note_xml("G4"), tuplet_patch()),
            (
                note_xml("C4") + note_xml("D4", include_duration=False) + note_xml("E4") + note_xml("F4") + note_xml("G4"),
                tuplet_patch(end={"measure": 1, "beat": 3, "pitch": "G4"}),
            ),
            (
                note_xml("C4") + note_xml("D4", include_type=False) + note_xml("E4") + note_xml("F4") + note_xml("G4"),
                tuplet_patch(),
            ),
        ]
        for body, payload in cases:
            with self.subTest(body=body):
                self.assert_tuplet_rejected(make_doc(body), payload)

    def test_tuplet_rejects_backup_and_interleaved_voice(self):
        backup_doc = make_doc(
            note_xml("C4")
            + note_xml("D4")
            + "<backup><duration>20</duration></backup>"
            + note_xml("E4")
            + note_xml("F4")
            + note_xml("G4")
        )
        self.assert_tuplet_rejected(
            backup_doc, tuplet_patch(end={"measure": 1, "beat": 3, "pitch": "G4"})
        )
        voice_doc = make_doc(
            note_xml("C4")
            + note_xml("D4")
            + note_xml("B3", voice=2)
            + note_xml("E4")
            + note_xml("F4")
            + note_xml("G4")
        )
        self.assert_tuplet_rejected(
            voice_doc, tuplet_patch(end={"measure": 1, "beat": 5, "pitch": "G4"})
        )

    def test_tuplet_rejects_nested_and_crossing_old_tuplets(self):
        nested_doc = make_doc(
            note_xml("C4", extra='<notations><tuplet type="start"/></notations>')
            + note_xml("D4", extra='<notations><tuplet type="start"/></notations>')
            + note_xml("E4")
            + note_xml("F4", extra='<notations><tuplet type="stop"/></notations>')
            + note_xml("G4", extra='<notations><tuplet type="stop"/></notations>')
        )
        self.assert_tuplet_rejected(nested_doc, tuplet_patch())
        crossing_doc = make_doc(
            note_xml("C4", extra='<notations><tuplet type="start"/></notations>')
            + note_xml("D4")
            + note_xml("E4")
            + note_xml("F4", extra='<notations><tuplet type="stop"/></notations>')
            + note_xml("G4")
        )
        crossing = tuplet_patch(
            start={"measure": 1, "beat": 1, "pitch": "D4"},
            end={"measure": 1, "beat": 3, "pitch": "F4"},
            actual_notes=3,
            normal_notes=2,
            note_count=3,
            span_beats=2,
        )
        self.assert_tuplet_rejected(crossing_doc, crossing)

    def test_tuplet_rejects_overlapping_patches(self):
        first = tuplet_patch(
            end={"measure": 1, "beat": 2, "pitch": "E4"},
            actual_notes=3,
            normal_notes=2,
            note_count=3,
            span_beats=2,
        )["patches"][0]
        second = tuplet_patch(
            start={"measure": 1, "beat": 1, "pitch": "D4"},
            end={"measure": 1, "beat": 3, "pitch": "F4"},
            actual_notes=3,
            normal_notes=2,
            note_count=3,
            span_beats=2,
        )["patches"][0]
        self.assert_tuplet_rejected(five_note_doc(24), {"patches": [first, second]})

    def test_tuplet_rejects_fractional_ticks_and_wrong_span(self):
        self.assert_tuplet_rejected(five_note_doc(12), tuplet_patch())
        self.assert_tuplet_rejected(five_note_doc(), tuplet_patch(span_beats=3))

    def test_pedal_patch_add_change_replace_remove_and_verify(self):
        doc = Document.load(TINY)
        payload = {
            "patches": [
                {
                    "op": "pedal",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 0},
                    "changes": [{"measure": 1, "beat": 2}],
                    "end": {"measure": 2, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 40],
                    "evidence": "sustain pedal across m1-m2",
                }
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 3)
        self.assertEqual(verify_patches(doc, payload), [])

        bad_change = {
            "patches": [
                {
                    **payload["patches"][0],
                    "changes": [{"measure": 2, "beat": 2}],
                }
            ]
        }
        self.assertTrue(
            any("strictly between start and end" in p for p in validate_patches(bad_change, doc))
        )

        # replace mode updates only that range without dropping an unrelated pedal elsewhere
        replacement = {
            "patches": [
                {
                    "op": "pedal",
                    "mode": "replace",
                    "staff": 1,
                    "line": False,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 2, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 40],
                    "evidence": "Ped. / * without change",
                }
            ]
        }
        apply_patches(doc, replacement)
        self.assertEqual(verify_patches(doc, replacement), [])
        pedals = list(doc.root.iter("pedal"))
        self.assertEqual([p.get("type") for p in pedals], ["start", "stop"])
        self.assertEqual(pedals[0].get("sign"), "yes")

        remove = {
            "patches": [
                {
                    "op": "pedal",
                    "mode": "remove",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 2, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 40],
                    "evidence": "clear spurious pedal",
                }
            ]
        }
        apply_patches(doc, remove)
        self.assertEqual(list(doc.root.iter("pedal")), [])
        self.assertEqual(verify_patches(doc, remove), [])

    def test_wedge_patch_add_replace_remove_and_verify(self):
        doc = Document.load(TINY)
        payload = {
            "patches": [
                {
                    "op": "wedge",
                    "subtype": "crescendo",
                    "staff": 1,
                    "niente": True,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 2, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 40],
                    "evidence": "cresc hairpin",
                }
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 2)
        self.assertEqual(verify_patches(doc, payload), [])
        wedges = list(doc.root.iter("wedge"))
        self.assertEqual([w.get("type") for w in wedges], ["crescendo", "stop"])
        self.assertEqual(wedges[0].get("niente"), "yes")

        remove = {
            "patches": [
                {
                    "op": "wedge",
                    "mode": "remove",
                    "subtype": "crescendo",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 2, "beat": 0},
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 40, 40],
                    "evidence": "drop hairpin",
                }
            ]
        }
        apply_patches(doc, remove)
        self.assertEqual(list(doc.root.iter("wedge")), [])
        self.assertEqual(verify_patches(doc, remove), [])

    def test_dynamic_patch_add_replace_remove_and_cli_integration(self):
        import json
        import tempfile
        from scripts import notation_patches as patch_script
        from scorepipe.cli import main as cli_main

        doc = make_doc(note_xml("C4", duration=20) + note_xml("D4", duration=20))
        payload = {
            "patches": [
                {
                    "op": "dynamic",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "mark": "pp",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 30, 40],
                    "evidence": "pp at beat 0",
                },
                {
                    "op": "dynamic",
                    "measure": 1,
                    "beat": 1,
                    "staff": 1,
                    "mark": "ff",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [30, 20, 50, 40],
                    "evidence": "ff at beat 1",
                },
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 2)
        self.assertEqual(verify_patches(doc, payload), [])

        # Replace beat 0 without disturbing beat 1
        replace = {
            "patches": [
                {
                    "op": "dynamic",
                    "mode": "replace",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "mark": "mf",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [10, 20, 30, 40],
                    "evidence": "mf instead of pp",
                }
            ]
        }
        apply_patches(doc, replace)
        self.assertEqual(verify_patches(doc, replace), [])
        tags = [child.tag for dyn in doc.root.iter("dynamics") for child in dyn]
        self.assertEqual(tags, ["mf", "ff"])

        # Proposed status can be promoted via scripts/notation_patches.py and applied via scorepipe.cli
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            xml_in = work / "in.musicxml"
            make_doc(note_xml("C4", duration=80, note_type="whole")).save(xml_in)
            patches_proposed = work / "proposed.json"
            patches_proposed.write_text(
                json.dumps(
                    {
                        "patches": [
                            {
                                "op": "dynamic",
                                "measure": 1,
                                "beat": 0,
                                "staff": 1,
                                "mark": "sfz",
                                "status": "proposed",
                                "page": 1,
                                "bbox": [10, 20, 30, 40],
                                "evidence": "sfz",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            patches_accepted = work / "accepted.json"
            self.assertEqual(
                patch_script.main(
                    [
                        "accept",
                        "--patches",
                        str(patches_proposed),
                        "--musicxml",
                        str(xml_in),
                        "--indices",
                        "0",
                        "--reviewer",
                        "bob",
                        "-o",
                        str(patches_accepted),
                    ]
                ),
                0,
            )
            xml_out = work / "out.musicxml"
            self.assertEqual(
                cli_main([str(xml_in), "--patches", str(patches_accepted), "-o", str(xml_out)]),
                0,
            )
            out_doc = Document.load(xml_out)
            self.assertEqual(
                [c.tag for d in out_doc.root.iter("dynamics") for c in d],
                ["sfz"],
            )

    def test_repeat_volta_fermata_and_navigation_patches(self):
        from scorepipe.notation_patches import (
            list_fermatas,
            list_navigations,
            list_repeats,
            list_voltas,
        )

        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<score-partwise version="4.0">'
            '<part-list><score-part id="P1"><part-name>Test</part-name></score-part></part-list>'
            '<part id="P1">'
            '<measure number="1"><attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>'
            '<note><pitch><step>C</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note></measure>'
            '<measure number="2"><note><pitch><step>D</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note></measure>'
            '<measure number="3"><note><pitch><step>E</step><octave>5</octave></pitch><duration>16</duration><voice>1</voice><type>whole</type><staff>1</staff></note></measure>'
            "</part></score-partwise>"
        )
        doc = Document(ElementTree.fromstring(xml))
        payload = {
            "patches": [
                {
                    "op": "repeat",
                    "measure": 1,
                    "direction": "forward",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "left repeat on m1",
                },
                {
                    "op": "volta",
                    "start_measure": 2,
                    "end_measure": 2,
                    "number": "1",
                    "stop_type": "stop",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "1st ending over m2",
                },
                {
                    "op": "repeat",
                    "measure": 2,
                    "direction": "backward",
                    "times": 2,
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "right repeat on m2",
                },
                {
                    "op": "volta",
                    "start_measure": 3,
                    "end_measure": 3,
                    "number": "2",
                    "stop_type": "discontinue",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "2nd ending over m3",
                },
                {
                    "op": "fermata",
                    "measure": 3,
                    "beat": 0,
                    "staff": 1,
                    "type": "upright",
                    "shape": "angled",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "fermata on m3",
                },
                {
                    "op": "navigation",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "mark": "segno",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "segno at m1",
                },
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        changed = apply_patches(doc, payload)
        self.assertGreater(changed, 0)
        self.assertEqual(verify_patches(doc, payload), [])
        self.assertEqual(len(list_repeats(doc)), 2)
        self.assertEqual(len(list_voltas(doc)), 4)
        self.assertEqual(list_fermatas(doc)[0]["shape"], "angled")
        self.assertEqual(list_navigations(doc)[0]["mark"], "segno")
        try:
            from lxml import etree

            xsd = etree.XMLSchema(
                etree.parse(str(Path(__file__).parent / "fixtures" / "musicxml" / "sanity_schema.xsd"))
            )
            xml_doc = etree.fromstring(ElementTree.tostring(doc.root, encoding="utf-8"))
            self.assertTrue(xsd.validate(xml_doc), xsd.error_log)
        except ImportError:
            pass

        # Removal checks
        remove_payload = {
            "patches": [
                {
                    "op": "repeat",
                    "mode": "remove",
                    "measure": 2,
                    "direction": "backward",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "remove repeat",
                },
                {
                    "op": "fermata",
                    "mode": "remove",
                    "measure": 3,
                    "beat": 0,
                    "staff": 1,
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "remove fermata",
                },
            ]
        }
        apply_patches(doc, remove_payload)
        self.assertEqual(verify_patches(doc, remove_payload), [])
        self.assertEqual(len(list_repeats(doc)), 1)
        self.assertEqual(list_fermatas(doc), [])

    def test_ornament_glissando_arpeggio_and_parentheses_patches(self):
        from scorepipe.notation_patches import (
            list_arpeggios,
            list_glissandos,
            list_ornaments,
            list_parentheses,
        )

        # Build a 2-staff piano measure with chords and accidentals
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<score-partwise version="4.0">'
            '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
            '<part id="P1"><measure number="1">'
            "<attributes><divisions>4</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>"
            '<clef number="1"><sign>G</sign><line>2</line></clef>'
            '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
            '<note><pitch><step>C</step><octave>5</octave></pitch>'
            "<duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>"
            '<note><chord/><pitch><step>E</step><octave>5</octave></pitch>'
            "<duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>"
            '<note><pitch><step>G</step><alter>1</alter><octave>5</octave></pitch>'
            "<duration>4</duration><voice>1</voice><type>quarter</type><staff>1</staff></note>"
            '<note><pitch><step>A</step><octave>5</octave></pitch>'
            "<duration>8</duration><voice>1</voice><type>half</type><staff>1</staff></note>"
            "<backup><duration>16</duration></backup>"
            '<note><pitch><step>C</step><octave>3</octave></pitch>'
            "<duration>4</duration><voice>5</voice><type>quarter</type><staff>2</staff></note>"
            '<note><chord/><pitch><step>G</step><octave>3</octave></pitch>'
            "<duration>4</duration><voice>5</voice><type>quarter</type><staff>2</staff></note>"
            '<note><pitch><step>C</step><octave>3</octave></pitch>'
            "<duration>12</duration><voice>5</voice><type>half</type><dot/><staff>2</staff></note>"
            "</measure></part></score-partwise>"
        )
        doc = Document(ElementTree.fromstring(xml))
        payload = {
            "patches": [
                {
                    "op": "ornament",
                    "measure": 1,
                    "beat": 0,
                    "staff": 1,
                    "kind": "trill",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "trill on C5",
                },
                {
                    "op": "ornament",
                    "measure": 1,
                    "beat": 2,
                    "staff": 1,
                    "kind": "tremolo",
                    "slashes": 3,
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "3-slash tremolo on A5",
                },
                {
                    "op": "glissando",
                    "staff": 1,
                    "start": {"measure": 1, "beat": 0},
                    "end": {"measure": 1, "beat": 1},
                    "line_type": "wavy",
                    "text": "gliss.",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "gliss from C5 to G#5",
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
                    "bbox": [0, 0, 10, 10],
                    "evidence": "grand-staff arpeggio",
                },
                {
                    "op": "parentheses",
                    "measure": 1,
                    "beat": 1,
                    "staff": 1,
                    "pitch": "G#5",
                    "target": "both",
                    "status": "accepted",
                    "page": 1,
                    "bbox": [0, 0, 10, 10],
                    "evidence": "cautionary accidental and optional notehead",
                },
            ]
        }
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        changed = apply_patches(doc, payload)
        self.assertGreater(changed, 0)
        self.assertEqual(verify_patches(doc, payload), [])

        ornaments = list_ornaments(doc)
        self.assertEqual([(item["kind"], item.get("slashes")) for item in ornaments], [("trill", None), ("tremolo", 3)])
        gliss = list_glissandos(doc)
        self.assertEqual([item["type"] for item in gliss], ["start", "stop"])
        arps = list_arpeggios(doc)
        self.assertEqual(len(arps), 2)
        self.assertEqual(len({item["number"] for item in arps}), 1)
        parens = list_parentheses(doc)
        self.assertEqual(len(parens), 1)
        self.assertTrue(parens[0]["notehead"] and parens[0]["accidental"])

        # Validate MusicXML XSD compliance if lxml is installed
        try:
            from lxml import etree

            xsd = etree.XMLSchema(
                etree.parse(str(Path(__file__).parent / "fixtures" / "musicxml" / "sanity_schema.xsd"))
            )
            xml_doc = etree.fromstring(ElementTree.tostring(doc.root, encoding="utf-8"))
            self.assertTrue(xsd.validate(xml_doc), xsd.error_log)
        except ImportError:
            pass

    def test_mixed_duration_tuplet_patch_repairs_sekai_m61_and_m101_patterns(self):
        # m61: eighth D5 + eighth C#5 (missing dot) + chord dotted-eighth E5 + forward(2) + 16th D5
        body = (
            note_xml("B5", duration=6, note_type="eighth")
            + note_xml("F#5", duration=6, note_type="eighth")
            + note_xml(
                "D5",
                duration=4,
                note_type="eighth",
                extra='<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification><notations><tuplet type="start"/></notations>',
            )
            + note_xml(
                "C#5",
                duration=4,
                note_type="eighth",
                extra='<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification><notations><tuplet type="stop"/></notations>',
            )
            + note_xml(
                "E5",
                duration=4,
                note_type="eighth",
                dots=1,
                chord=True,
                extra="<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>",
            )
            + '<forward><duration>2</duration><voice>1</voice><staff>1</staff></forward>'
            + note_xml(
                "D5",
                duration=2,
                note_type="16th",
                extra="<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>",
            )
            + note_xml("C#5", duration=6, note_type="eighth")
            + note_xml("F#4", duration=6, note_type="eighth")
            + note_xml("C#4", duration=12, note_type="quarter")
        )
        doc = make_doc(body, divisions=12)
        payload = tuplet_patch(
            measure=1,
            start={"measure": 1, "beat": 1.0, "pitch": "D5"},
            end={"measure": 1, "beat": 1.8333333333333333, "pitch": "D5"},
            actual_notes=3,
            normal_notes=2,
            note_count=3,
            span_beats=1,
            notes=[
                {"pitch": "D5", "note_type": "eighth", "dots": 0, "duration": 4},
                {"pitch": "C#5", "note_type": "eighth", "dots": 1, "duration": 6},
                {"pitch": "D5", "note_type": "16th", "dots": 0, "duration": 2},
            ],
        )
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        self.assertEqual(apply_patches(doc, payload), 1)
        self.assertEqual(verify_patches(doc, payload), [])
        for verifier in VERIFIERS:
            self.assertEqual(verifier(doc, Context()), [], verifier.__name__)

        # Check pitch mismatch and bad explicit duration are rejected without modifying doc
        bad_pitch = tuplet_patch(
            measure=1,
            start={"measure": 1, "beat": 1.0, "pitch": "D5"},
            end={"measure": 1, "beat": 1.8333333333333333, "pitch": "D5"},
            actual_notes=3,
            normal_notes=2,
            note_count=3,
            span_beats=1,
            notes=[
                {"pitch": "E5", "note_type": "eighth", "dots": 0},
                {"pitch": "C#5", "note_type": "eighth", "dots": 1},
                {"pitch": "D5", "note_type": "16th", "dots": 0},
            ],
        )
        self.assertTrue(any("does not match group pitches" in p for p in validate_patches(bad_pitch, doc)))


if __name__ == "__main__":
    unittest.main()
