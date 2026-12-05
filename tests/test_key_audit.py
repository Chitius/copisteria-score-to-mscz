from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scorepipe.key_audit import (
    KIND_MISMATCH,
    KIND_REDUNDANT,
    KIND_UNRECORDED,
    audit_layout,
    format_report,
    implied_fifths,
    key_in_force,
    score_key_changes,
)

ROOT = Path(__file__).resolve().parents[1]
PAGE_PROBE = ROOT / "scripts" / "page_probe.py"


def _layout(cells_per_system=(3, 3), *, count_ok=True, first_measure=1):
    """A hand-built layout in the shape ``page_layout.page_cells`` returns."""
    systems = []
    measure = first_measure
    for index, count in enumerate(cells_per_system, start=1):
        cells = []
        for slot in range(count):
            x0 = slot * 200
            cells.append({"measure": measure, "bbox_px": [x0, index * 100, x0 + 200, index * 100 + 90]})
            measure += 1
        systems.append(
            {
                "system": index,
                "bbox_px": [0, index * 100, count * 200, index * 100 + 90],
                "cells": cells,
            }
        )
    return {"count_ok": count_ok, "systems": systems, "width_px": cells_per_system[0] * 200}


def _glyph(cls, x, y, conf=0.6):
    return {"cls": cls, "xyxy": [x - 10, y - 15, x + 10, y + 15], "conf": conf}


def _write_page_fixture(root: Path) -> dict[str, Path]:
    """A synthetic one-page, four-measure score laid out like an OMR work directory.

    ``work/pages`` holds the page raster and its detection cache, ``work/copisteria`` the per-page
    MusicXML, and ``score.musicxml`` the merged score: the shape ``resolve_page_sources`` looks
    for.  Nothing here comes from a real score.
    """
    work = root / "work"
    pages = work / "pages"
    page_xml = work / "copisteria"
    pages.mkdir(parents=True)
    page_xml.mkdir(parents=True)

    image = Image.new("RGB", (1200, 800), "white")
    draw = ImageDraw.Draw(image)
    for y in (100, 110, 120, 130, 140, 200, 210, 220, 230, 240):
        draw.line([(100, y), (900, y)], fill="black", width=2)
    for x in (100, 300, 500, 700, 900):
        draw.line([(x, 100), (x, 240)], fill="black", width=2)
    image.save(pages / "score_p01.png", dpi=(150, 150))

    dets = [
        {"cls": "barLine_single", "xyxy": [x, 100, x + 2, 240], "conf": 0.9}
        for x in (100, 300, 500, 700, 900)
    ]
    # One signature where the system starts, one mid-system repeating the key in force.
    dets.append({"cls": "keySig_3s", "xyxy": [150, 100, 172, 140], "conf": 0.8})
    dets.append({"cls": "keySig_3s", "xyxy": [620, 100, 642, 140], "conf": 0.55})
    (pages / "score_p01.dets_v7_1.json").write_text(json.dumps(dets), encoding="utf-8")

    measures = "".join(
        f'<measure number="{number}">'
        + (
            "<attributes><divisions>1</divisions><key><fifths>3</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
            if number == 1
            else ""
        )
        + "<note><pitch><step>A</step><octave>4</octave></pitch><duration>4</duration>"
        "<voice>1</voice><type>whole</type></note></measure>"
        for number in (1, 2, 3, 4)
    )
    musicxml = (
        '<?xml version="1.0"?><score-partwise version="4.0">'
        '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
        f'<part id="P1">{measures}</part></score-partwise>'
    )
    (root / "score.musicxml").write_text(musicxml, encoding="utf-8")
    (page_xml / "score_p01.musicxml").write_text(musicxml, encoding="utf-8")
    return {"pages": pages, "page_xml": page_xml, "score": root / "score.musicxml"}


class KeySignatureAuditTest(unittest.TestCase):
    def test_implied_fifths_reads_the_detector_class(self):
        self.assertEqual(implied_fifths("keySig_3s"), 3)
        self.assertEqual(implied_fifths("keySig_2f"), -2)
        # A class without a ``s``/``f`` suffix names no count; it is never judged.
        for unknown in ("keySig_0", "keySig_any", "keySig_", "note_quarter", "", None):
            with self.subTest(unknown=unknown):
                self.assertIsNone(implied_fifths(unknown))

    def test_key_in_force_is_the_last_printed_change(self):
        changes = {1: -1, 29: 3, 54: -2}
        self.assertEqual(key_in_force(changes, 1), -1)
        self.assertEqual(key_in_force(changes, 28), -1)
        self.assertEqual(key_in_force(changes, 29), 3)
        self.assertEqual(key_in_force(changes, 53), 3)
        self.assertEqual(key_in_force(changes, 54), -2)
        self.assertIsNone(key_in_force({}, 5))

    def test_score_key_changes_reads_the_first_part(self):
        musicxml = (
            '<?xml version="1.0"?><score-partwise version="4.0">'
            "<part-list><score-part id=\"P1\"><part-name>Piano</part-name></score-part></part-list>"
            '<part id="P1">'
            '<measure number="1"><attributes><key><fifths>-1</fifths></key></attributes></measure>'
            '<measure number="2"></measure>'
            '<measure number="3"><attributes><key><fifths>3</fifths></key></attributes></measure>'
            "</part></score-partwise>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "score.musicxml"
            path.write_text(musicxml, encoding="utf-8")
            self.assertEqual(score_key_changes(path), {1: -1, 3: 3})

    def test_system_start_glyph_that_matches_the_key_is_not_reported(self):
        report = audit_layout(_layout(), [_glyph("keySig_3s", 100, 150)], {1: 3})
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["key_signature_glyphs"], 1)

    def test_system_start_glyph_that_disagrees_is_reported(self):
        report = audit_layout(_layout(), [_glyph("keySig_2f", 100, 150)], {1: 3})
        (finding,) = report["findings"]
        self.assertEqual(finding["kind"], KIND_MISMATCH)
        self.assertEqual(finding["measure"], 1)

    def test_mid_system_glyph_repeating_the_key_in_force_is_reported(self):
        # A key in force is never reprinted mid-system: these glyphs are a chord's accidentals.
        report = audit_layout(_layout(), [_glyph("keySig_3s", 700, 150)], {1: 3})
        (finding,) = report["findings"]
        self.assertEqual(finding["kind"], KIND_REDUNDANT)
        self.assertEqual(finding["measure"], 3)
        self.assertEqual(finding["implied_fifths"], 3)

    def test_mid_system_glyph_at_a_real_key_change_is_not_reported(self):
        report = audit_layout(
            _layout((3, 1)), [_glyph("keySig_2f", 100, 250)], {1: 3, 4: -2}
        )
        self.assertEqual(report["findings"], [])

    def test_mid_system_glyph_of_a_change_the_score_lost_is_reported(self):
        report = audit_layout(_layout(), [_glyph("keySig_2f", 700, 150)], {1: 3})
        (finding,) = report["findings"]
        self.assertEqual(finding["kind"], KIND_UNRECORDED)
        self.assertIn("does not change key", finding["detail"])

    def test_glyph_outside_every_system_is_reported_without_a_measure(self):
        report = audit_layout(_layout(), [_glyph("keySig_1f", 100, 900)], {1: 3})
        (finding,) = report["findings"]
        self.assertEqual(finding["kind"], "outside-system")
        self.assertIsNone(finding["measure"])
        self.assertFalse(finding["measure_trusted"])

    def test_untrusted_cells_mark_the_measure_numbers(self):
        report = audit_layout(_layout(count_ok=False), [_glyph("keySig_3s", 700, 150)], {1: 3})
        self.assertFalse(report["measure_numbers_trusted"])
        self.assertFalse(report["findings"][0]["measure_trusted"])

    def test_two_boxes_on_one_printed_key_signature_are_one_glyph(self):
        # The detector emits overlapping candidates for a single printed signature; counting both
        # used to report the same bar twice.
        strong = _glyph("keySig_3s", 700, 150, conf=0.99)
        weak = _glyph("keySig_3s", 702, 151, conf=0.5)
        report = audit_layout(_layout(), [strong, weak], {1: 3})
        self.assertEqual(report["key_signature_glyphs"], 1)
        self.assertEqual(report["duplicate_boxes_merged"], 1)
        self.assertEqual(len(report["findings"]), 1)
        self.assertEqual(report["findings"][0]["conf"], 0.99)

    def test_format_report_names_the_measure_and_the_kind(self):
        report = audit_layout(_layout(), [_glyph("keySig_3s", 700, 150)], {1: 3}, page=2)
        text = format_report(report)
        self.assertIn("page 2", text)
        self.assertIn("m3", text)
        self.assertIn(KIND_REDUNDANT, text)

    def test_cli_reads_a_page_and_its_detections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = _write_page_fixture(root)

            completed = subprocess.run(
                [
                    sys.executable,
                    str(PAGE_PROBE),
                    "key-audit",
                    "--pages-dir",
                    str(paths["pages"]),
                    "--musicxml",
                    str(paths["score"]),
                    "--musicxml-dir",
                    str(paths["page_xml"]),
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(completed.stdout)
            (finding,) = report["pages"][0]["findings"]
            self.assertEqual(finding["kind"], KIND_REDUNDANT)
            self.assertEqual(finding["measure"], 3)


class ReviewKeyAuditTest(unittest.TestCase):
    """The audit as ``review.py`` calls it: advisories, never a blocker."""

    def _args(self, pages: Path, *, skip: bool = False):
        from types import SimpleNamespace

        return SimpleNamespace(pages=str(pages), no_key_audit=skip)

    def test_review_audit_reports_the_bar_in_its_advisories(self):
        from scorepipe.review.runner import _key_audit

        with tempfile.TemporaryDirectory() as tmp:
            paths = _write_page_fixture(Path(tmp))
            report = {"artifacts": {"musicxml": str(paths["score"])}}
            audit = _key_audit(report, self._args(paths["page_xml"]))
        self.assertTrue(audit["available"], audit)
        self.assertEqual(audit["count"], 1)
        self.assertEqual(audit["pages"][0]["findings"][0]["measure"], 3)
        self.assertIn("m3", audit["notes"][0])
        self.assertIn(KIND_REDUNDANT, audit["notes"][0])

    def test_review_audit_is_skipped_on_request(self):
        from scorepipe.review.runner import _key_audit

        with tempfile.TemporaryDirectory() as tmp:
            paths = _write_page_fixture(Path(tmp))
            report = {"artifacts": {"musicxml": str(paths["score"])}}
            self.assertIsNone(_key_audit(report, self._args(paths["page_xml"], skip=True)))

    def test_review_audit_says_why_it_could_not_run(self):
        from scorepipe.review.runner import _key_audit

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages = root / "work" / "copisteria"
            pages.mkdir(parents=True)
            (root / "work" / "pages").mkdir()
            report = {"artifacts": {"musicxml": str(root / "missing.musicxml")}}
            audit = _key_audit(report, self._args(pages))
        # No score to compare against means no audit, not a crash and not a false finding.
        self.assertIsNone(audit)

    def test_review_audit_without_page_images_reports_unavailable(self):
        from scorepipe.review.runner import _key_audit

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages = root / "work" / "copisteria"
            pages.mkdir(parents=True)
            (root / "work" / "pages").mkdir()
            score = root / "score.musicxml"
            score.write_text("<score-partwise><part/></score-partwise>", encoding="utf-8")
            audit = _key_audit({"artifacts": {"musicxml": str(score)}}, self._args(pages))
        self.assertFalse(audit["available"])
        self.assertIn("not next to --pages", audit["reason"])


class SyntheticCorpusTest(unittest.TestCase):
    """The fixture that separates a chord's accidentals from a real mid-system key change."""

    PATH = Path(__file__).parent / "fixtures" / "key_audit" / "corpus.musicxml"

    def test_the_fixture_keeps_the_two_shapes_apart(self):
        from scorepipe.key_audit import score_key_changes

        changes = score_key_changes(self.PATH)
        self.assertEqual(changes, {1: 3, 6: -2}, "A major, then a mid-system change to B flat")

        from xml.etree import ElementTree

        measures = ElementTree.parse(self.PATH).getroot().find("part").findall("measure")
        self.assertEqual(len(measures), 12)
        accidental = [
            note.findtext("accidental")
            for note in measures[4].findall("note")
            if note.findtext("accidental")
        ]
        self.assertEqual(
            accidental, ["natural", "natural", "natural", "flat"],
            "bar 5 is the accidental cluster (three naturals then a flat)",
        )

    def test_the_audit_does_not_report_a_real_mid_system_change(self):
        # The fixture's own detections (measured on a rendered page): four accidentals in bar 5 and
        # one key signature at the start of bar 6.  The modulation must survive, and the cluster
        # must not be guessed at.
        layout = _layout((6, 6))
        detections = [
            _glyph("accid_natural", 850, 130),
            _glyph("accid_flat", 880, 135),
            _glyph("keySig_2f", 1100, 130),
        ]
        report = audit_layout(layout, detections, {1: 3, 6: -2})
        self.assertEqual(report["findings"], [])


if __name__ == "__main__":
    unittest.main()
