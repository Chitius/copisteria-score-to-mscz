"""Batch 4c-2: the de-duplication contract (env, note values, pitch, page order, spanners).

The audit found the same small helpers copied into 2-4 places each, and two of the copies had
already drifted:

* ``_default_env_file`` / ``load_env`` / ``_pick`` in ``preflight.py``, ``convert.py``,
  ``review.py`` and ``review_sheet.py`` (``convert.py`` read the env file before the environment
  for one release, contradicting AGENTS.md);
* ``NOTE_TYPE_BEATS`` (3 copies), the ``step+alter+octave`` pitch key (6 copies) and
  ``_fraction_quarters`` (2 copies);
* ``_page_sort_key`` (4 copies, and ``proof_sheet.render``'s one only looked after the last ``-``,
  so ``rendered_10.png`` sorted as page 0);
* ``remove_wedges`` / ``remove_pedals`` still deleted *every* mark in a measure range, so two
  non-overlapping hairpins in one bar overwrote each other.

Everything here is a contract test for the shared module plus an equivalence test against the
implementation that was replaced, so a future copy cannot quietly drift again.
"""

from __future__ import annotations

import json
import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from scorepipe.core.env import default_env_file, load_env, pick
from scorepipe.core.fractions import fraction_quarters
from scorepipe.core.note_values import NOTE_TYPE_BEATS
from scorepipe.core.page_order import page_sort_key
from scorepipe.core.pass_base import Kind
from scorepipe.core.pitch import pitch_key, pitch_parts, unpitched_key
from scorepipe.notation_patches import apply_patches, validate_patches, verify_patches
from scorepipe.notation_patches.pedal import list_pedals
from scorepipe.notation_patches.wedge import list_wedges
from test_b3_patches import bar, build, note, pedal, promote, wedge

ENV_VARIABLES = ("SCOREPIPE_PYTHON", "COPISTERIA_PYTHON", "COPISTERIA_REPO", "MUSESCORE_EXE")


@contextmanager
def isolated_environment(**values):
    """The suite may run on a workstation that already points at a real interpreter."""
    saved = {name: os.environ.get(name) for name in ENV_VARIABLES}
    for name in ENV_VARIABLES:
        os.environ.pop(name, None)
    try:
        for name, value in values.items():
            os.environ[name] = value
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@contextmanager
def working_directory(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield path
    finally:
        os.chdir(previous)


class _TempCase(unittest.TestCase):
    def _tmp(self) -> Path:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)


# ---------------------------------------------------------------------------
# 1. one environment contract
# ---------------------------------------------------------------------------


class EnvModuleTest(_TempCase):
    def test_caller_directory_beats_the_repository(self):
        work = self._tmp()
        caller = work / "caller"
        repo = work / "repo"
        caller.mkdir()
        repo.mkdir()
        (repo / "env.local.json").write_text("{}", encoding="utf-8")
        with working_directory(caller):
            self.assertEqual(default_env_file(repo), repo / "env.local.json")
            (caller / "env.local.json").write_text("{}", encoding="utf-8")
            self.assertEqual(default_env_file(repo), caller / "env.local.json")

    def test_an_absent_autodetected_file_is_no_defaults(self):
        work = self._tmp()
        with working_directory(work):
            self.assertIsNone(default_env_file(work / "nowhere"))

    def test_load_env_tolerates_missing_unreadable_and_non_object_files(self):
        work = self._tmp()
        self.assertEqual(load_env(None), {})
        self.assertEqual(load_env(work / "nope.json"), {})
        broken = work / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual(load_env(broken), {})
        listing = work / "list.json"
        listing.write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(load_env(listing), {})

    def test_load_env_reads_a_bom_file(self):
        work = self._tmp()
        path = work / "env.local.json"
        path.write_text('\ufeff{"musescore": "x"}', encoding="utf-8")
        self.assertEqual(load_env(path), {"musescore": "x"})

    def test_pick_is_cli_then_environment_then_env_file(self):
        with isolated_environment():
            self.assertEqual(pick("cli", "MUSESCORE_EXE", {"musescore": "file"}, "musescore"), "cli")
        with isolated_environment(MUSESCORE_EXE="env"):
            self.assertEqual(pick("cli", "MUSESCORE_EXE", {"musescore": "file"}, "musescore"), "cli")
            self.assertEqual(pick(None, "MUSESCORE_EXE", {"musescore": "file"}, "musescore"), "env")
        with isolated_environment():
            self.assertEqual(pick(None, "MUSESCORE_EXE", {"musescore": "file"}, "musescore"), "file")
            self.assertIsNone(pick(None, "MUSESCORE_EXE", {}, "musescore"))

    def test_every_script_picks_the_same_value_for_the_same_inputs(self):
        """The four scripts had their own ``_pick``; one contract means one answer."""
        from scripts import convert as convert_script
        from scripts import preflight as preflight_script
        from scripts import review as review_script

        cases = [
            (("cli",), {"SCOREPIPE_PYTHON": "env"}),
            ((), {"SCOREPIPE_PYTHON": "env"}),
            ((), {}),
        ]
        for argv_value, environment in cases:
            with isolated_environment(**environment):
                explicit = argv_value[0] if argv_value else None
                answers = {
                    preflight_script._pick(explicit, "SCOREPIPE_PYTHON", {"python": "file"}, "python"),
                    convert_script._pick(explicit, "SCOREPIPE_PYTHON", {"python": "file"}, "python"),
                    review_script._pick(explicit, "SCOREPIPE_PYTHON", {"python": "file"}, "python"),
                }
                self.assertEqual(len(answers), 1, answers)

    def test_the_scripts_default_env_file_is_the_shared_one(self):
        from scripts import convert as convert_script
        from scripts import preflight as preflight_script
        from scripts import review as review_script
        from scripts import review_sheet as review_sheet_script

        modules = (convert_script, preflight_script, review_script, review_sheet_script)
        work = self._tmp()
        with working_directory(work):
            # Whatever this checkout happens to have beside the repository (env.local.json is
            # gitignored), every script must resolve the same file.
            expected = default_env_file(convert_script.ROOT)
            for module in modules:
                self.assertEqual(module._default_env_file(), expected, module.__name__)
            (work / "env.local.json").write_text("{}", encoding="utf-8")
            for module in modules:
                self.assertEqual(
                    module._default_env_file(), work / "env.local.json", module.__name__
                )

    def test_review_helpers_read_the_shared_env_file(self):
        from scorepipe.review.helpers import _default_env_file, _load_config

        work = self._tmp()
        path = work / "env.local.json"
        path.write_text(json.dumps({"python": "p"}), encoding="utf-8")
        self.assertEqual(_load_config(path), {"python": "p"})
        with working_directory(work):
            self.assertEqual(_default_env_file(work), path)

    def test_every_script_reads_the_env_file_with_the_shared_loader(self):
        from scripts import convert as convert_script
        from scripts import preflight as preflight_script
        from scripts import review as review_script
        from scripts import review_sheet as review_sheet_script

        work = self._tmp()
        path = work / "env.local.json"
        payload = {
            "python": "file-python",
            "omr_python": "file-omr",
            "copisteria_repo": "file-repo",
            "musescore": "file-mscore",
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(convert_script._load_config(str(path)), payload)
        self.assertEqual(review_script._load_config(path), payload)
        self.assertEqual(review_sheet_script._load_config(path), payload)
        self.assertEqual(preflight_script.load_env(path), payload)


class PdfPagesTest(unittest.TestCase):
    """``_pdf_pages`` was copied into ``review/helpers.py`` and ``scripts/agent_facts.py``."""

    def test_the_two_copies_share_the_copisteria_reader(self):
        from unittest.mock import patch

        from scripts import agent_facts as agent_facts_script
        from scorepipe.review import helpers as review_helpers

        with patch.object(review_helpers, "pdf_page_count", return_value=3) as shared:
            self.assertEqual(review_helpers._pdf_pages(Path("score.pdf")), 3)
            self.assertEqual(shared.call_count, 1)
        with patch.object(agent_facts_script, "pdf_page_count", return_value=3) as shared:
            self.assertEqual(agent_facts_script._pdf_pages(Path("score.pdf")), 3)
            self.assertEqual(shared.call_count, 1)

    def test_a_workstation_without_poppler_reports_unknown_pages(self):
        from unittest.mock import patch

        from scripts import agent_facts as agent_facts_script
        from scorepipe.review import helpers as review_helpers

        with patch.object(review_helpers, "pdf_page_count", side_effect=RuntimeError("no pdfinfo")):
            self.assertIsNone(review_helpers._pdf_pages(Path("score.pdf")))
        with patch.object(agent_facts_script, "pdf_page_count", side_effect=RuntimeError("no pdfinfo")):
            self.assertIsNone(agent_facts_script._pdf_pages(Path("score.pdf")))


# ---------------------------------------------------------------------------
# 2. one note-value / pitch / fraction vocabulary
# ---------------------------------------------------------------------------


class NoteValuesTest(unittest.TestCase):
    def test_the_three_note_type_tables_are_one_object(self):
        from scorepipe.core.invariants import NOTE_TYPE_BEATS as verifier_table
        from scorepipe.notation_patches.common import NOTE_TYPE_BEATS as patch_table
        from scorepipe.passes.xml_junk_voices import NOTE_TYPE_BEATS as junk_table

        self.assertIs(verifier_table, NOTE_TYPE_BEATS)
        self.assertIs(patch_table, NOTE_TYPE_BEATS)
        self.assertIs(junk_table, NOTE_TYPE_BEATS)

    def test_the_table_covers_every_written_value(self):
        self.assertEqual(NOTE_TYPE_BEATS["whole"], 4)
        self.assertEqual(NOTE_TYPE_BEATS["eighth"], 1 / 2)
        self.assertEqual(len(NOTE_TYPE_BEATS), 14)

    def test_the_mscx_duration_map_is_the_same_rows_as_floats(self):
        from scorepipe.core.note_values import DURATION_TYPE_BEATS
        from scorepipe.passes import mscx_fragments, mscx_ties

        self.assertIs(mscx_ties.DURATIONS, DURATION_TYPE_BEATS)
        self.assertIs(mscx_fragments.DURATION_TYPE_BEATS, DURATION_TYPE_BEATS)
        self.assertEqual(DURATION_TYPE_BEATS["breve"], 8.0)
        self.assertEqual(DURATION_TYPE_BEATS["64th"], 0.0625)
        self.assertEqual(
            DURATION_TYPE_BEATS, {name: float(value) for name, value in NOTE_TYPE_BEATS.items()}
        )


class PitchTest(unittest.TestCase):
    @staticmethod
    def _note(step, alter, octave):
        import xml.etree.ElementTree as ElementTree

        body = f"<step>{step}</step>"
        if alter is not None:
            body += f"<alter>{alter}</alter>"
        body += f"<octave>{octave}</octave>"
        return ElementTree.fromstring(f"<note><pitch>{body}</pitch></note>")

    def test_the_key_is_the_historical_step_alter_octave_string(self):
        for step, alter, octave in (("C", None, 4), ("F", "1", 4), ("B", "-1", 3), ("G", "2", 5)):
            pitch = self._note(step, alter, octave).find("pitch")
            expected = (
                (pitch.findtext("step") or "")
                + (pitch.findtext("alter") or "0")
                + (pitch.findtext("octave") or "")
            )
            self.assertEqual(pitch_key(self._note(step, alter, octave)), expected)
        self.assertNotEqual(pitch_key(self._note("F", None, 4)), pitch_key(self._note("F", "1", 4)))

    def test_pitch_parts_matches_the_key(self):
        note_element = self._note("A", "-1", 2)
        self.assertEqual(pitch_parts(note_element), ("A", "-1", "2"))
        self.assertEqual("".join(pitch_parts(note_element) or ()), pitch_key(note_element))
        self.assertEqual(pitch_parts(self._note("A", None, 2))[1], "0")

    def test_a_rest_or_unpitched_note_has_no_pitch_key(self):
        import xml.etree.ElementTree as ElementTree

        rest = ElementTree.fromstring("<note><rest/><duration>4</duration></note>")
        self.assertIsNone(pitch_key(rest))
        self.assertIsNone(pitch_parts(rest))
        unpitched = ElementTree.fromstring(
            "<note><unpitched><display-step>C</display-step>"
            "<display-octave>5</display-octave></unpitched><duration>4</duration></note>"
        )
        self.assertIsNone(pitch_key(unpitched))
        self.assertEqual(unpitched_key(unpitched), "U:C5")

    def test_the_tail_profile_still_ignores_the_alter_on_purpose(self):
        """``xml_tail`` compares bar profiles by written octave only; that is a kept difference."""
        from scorepipe.passes.xml_tail import _profile

        def measure_for(alter: str):
            body = (
                f"<note><pitch><step>F</step>{alter}<octave>4</octave></pitch>"
                "<duration>16</duration><voice>1</voice><type>whole</type></note>"
            )
            doc = build(bar(1, body))
            return doc, doc.part_measures(doc.part_by_id("P1"))[0]

        natural, natural_measure = measure_for("")
        sharp, sharp_measure = measure_for("<alter>1</alter>")
        self.assertEqual(_profile(natural, natural_measure)["pitches"], ("F4",))
        self.assertEqual(
            _profile(natural, natural_measure)["pitches"],
            _profile(sharp, sharp_measure)["pitches"],
        )


class FractionsTest(unittest.TestCase):
    def test_both_fact_passes_share_one_parser(self):
        from scorepipe.passes.mscx_facts import _fraction_quarters as mscx_version
        from scorepipe.passes.xml_facts import _fraction_quarters as xml_version

        self.assertIs(xml_version, fraction_quarters)
        self.assertIs(mscx_version, fraction_quarters)

    def test_the_values_are_whole_note_fractions_in_quarters(self):
        self.assertEqual(fraction_quarters("-1/8"), 0.5)
        self.assertEqual(fraction_quarters("1/4"), 1.0)
        self.assertEqual(fraction_quarters("1/0"), 0.0)
        self.assertEqual(fraction_quarters("3"), 0.0)
        self.assertEqual(fraction_quarters(""), 0.0)


# ---------------------------------------------------------------------------
# 3. one page order
# ---------------------------------------------------------------------------


class PageOrderTest(unittest.TestCase):
    NAMES = (
        "page-1.svg",
        "page-01.svg",
        "page-10.svg",
        "score_p1.musicxml",
        "score_p10.musicxml",
        "-1.svg",
        "-10.svg",
        "cover.png",
        "rendered_10.png",
        "paginated_svg-2.svg",
    )

    def test_every_old_spelling_is_the_same_function(self):
        from scorepipe import omr
        from scorepipe.loader import _page_sort_key as loader_private
        from scorepipe.loader import page_sort_key as loader_public
        from scorepipe.proof_sheet import _page_sort_key as sheet_private
        from scorepipe.proof_sheet import page_sort_key as sheet_public
        from scorepipe.proof_sheet.render import _page_sort_key as render_private

        for function in (
            omr._page_sort_key,
            loader_public,
            loader_private,
            sheet_public,
            sheet_private,
            render_private,
        ):
            self.assertIs(function, page_sort_key)

    def test_the_unified_rule_in_numbers(self):
        expected = {
            "page-1.svg": (1, "page-1.svg"),
            "page-01.svg": (1, "page-01.svg"),
            "page-10.svg": (10, "page-10.svg"),
            "score_p1.musicxml": (1, "score_p1.musicxml"),
            "score_p10.musicxml": (10, "score_p10.musicxml"),
            "score_p01_r270.musicxml": (1, "score_p01_r270.musicxml"),
            "-1.svg": (1, "-1.svg"),
            "-10.svg": (10, "-10.svg"),
            "cover.png": (0, "cover.png"),
            "rendered_10.png": (10, "rendered_10.png"),
            # A rotation suffix is not the page number: 90/180/270 are angles, and the old rule
            # read them as the page whenever the name had no ``_pN`` marker.
            "rendered_10_r90.png": (10, "rendered_10_r90.png"),
            "page-3_r180.png": (3, "page-3_r180.png"),
            "score_p02_r90.svg": (2, "score_p02_r90.svg"),
        }
        for name, key in expected.items():
            self.assertEqual(page_sort_key(Path(name)), key)

    def test_the_old_render_rule_differed_and_the_new_one_wins(self):
        """``proof_sheet.render`` used to look only after the last ``-`` (audit §四.2)."""

        def old_render_rule(path: Path) -> tuple[int, str]:
            stem = path.stem
            if "-" in stem:
                suffix = stem.rsplit("-", 1)[1]
                if suffix.isdigit():
                    return int(suffix), path.name
            return 0, path.name

        differed = [
            name
            for name in self.NAMES
            if old_render_rule(Path(name)) != page_sort_key(Path(name))
        ]
        self.assertEqual(differed, ["score_p1.musicxml", "score_p10.musicxml", "rendered_10.png"])
        self.assertEqual(page_sort_key(Path("rendered_10.png"))[0], 10)

    def test_a_mixed_directory_sorts_numerically_with_names_first(self):
        names = [Path(name) for name in self.NAMES]
        self.assertEqual(
            [path.name for path in sorted(names, key=page_sort_key)],
            [
                "cover.png",
                "-1.svg",
                "page-01.svg",
                "page-1.svg",
                "score_p1.musicxml",
                "paginated_svg-2.svg",
                "-10.svg",
                "page-10.svg",
                "rendered_10.png",
                "score_p10.musicxml",
            ],
        )


# ---------------------------------------------------------------------------
# 4. wedge/pedal replace/remove work per spanner, not per measure range
# ---------------------------------------------------------------------------


class WedgeSpanTest(unittest.TestCase):
    @staticmethod
    def _quarters():
        return build(
            bar(1, "".join(note(step, 5, 4) for step in "CDEF"))
            + bar(2, note("G", 5, 16, note_type="whole"), attributes=False)
        )

    def test_two_non_overlapping_wedge_replaces_both_survive(self):
        doc = self._quarters()
        first = {"patches": [promote(wedge(start=(1, 0), end=(1, 1)))]}
        second = {
            "patches": [promote(wedge(subtype="diminuendo", start=(1, 2), end=(1, 3), mode="replace"))]
        }
        self.assertEqual(validate_patches(first, doc), [])
        self.assertEqual(validate_patches(second, doc), [])
        apply_patches(doc, first)
        apply_patches(doc, second)
        self.assertEqual(
            [(span["measure"], span["type"]) for span in list_wedges(doc)],
            [(1, "crescendo"), (1, "stop"), (1, "diminuendo"), (1, "stop")],
        )
        self.assertEqual(verify_patches(doc, first), [])
        self.assertEqual(verify_patches(doc, second), [])

    def test_remove_retracts_only_the_hairpin_inside_the_range(self):
        doc = self._quarters()
        both = {
            "patches": [
                promote(wedge(start=(1, 0), end=(1, 1))),
                promote(wedge(start=(1, 2), end=(1, 3))),
            ]
        }
        apply_patches(doc, both)
        removal = {"patches": [promote(wedge(start=(1, 2), end=(1, 3), mode="remove"))]}
        self.assertEqual(validate_patches(removal, doc), [])
        self.assertEqual(apply_patches(doc, removal), 2)
        self.assertEqual(
            [(span["measure"], span["type"]) for span in list_wedges(doc)],
            [(1, "crescendo"), (1, "stop")],
        )
        self.assertEqual(verify_patches(doc, removal), [])

    def test_a_retracted_hairpin_is_written_to_the_trace(self):
        doc = self._quarters()
        apply_patches(doc, {"patches": [promote(wedge(start=(1, 0), end=(1, 1)))]})
        trace: list[dict] = []
        replacement = {
            "patches": [promote(wedge(subtype="diminuendo", start=(1, 0), end=(1, 1), mode="replace"))]
        }
        apply_patches(doc, replacement, trace=trace)
        self.assertEqual(
            trace,
            [
                {
                    "op": "wedge",
                    "action": "remove-span",
                    "staff": "1",
                    "number": "1",
                    "start": {"measure": 1, "beat": 0.0},
                    "end": {"measure": 1, "beat": 1.0},
                }
            ],
        )
        self.assertEqual([span["type"] for span in list_wedges(doc)], ["diminuendo", "stop"])

    def test_a_hairpin_that_only_touches_the_range_is_left_alone(self):
        doc = self._quarters()
        apply_patches(doc, {"patches": [promote(wedge(start=(1, 0), end=(1, 1)))]})
        later = {"patches": [promote(wedge(start=(1, 1), end=(1, 2), mode="replace"))]}
        apply_patches(doc, later)
        self.assertEqual(len(list_wedges(doc)), 4)


class PedalSpanTest(unittest.TestCase):
    @staticmethod
    def _quarters():
        return build(
            bar(1, "".join(note(step, 5, 4) for step in "CDEF"))
            + bar(2, note("G", 5, 16, note_type="whole"), attributes=False)
        )

    def test_two_non_overlapping_pedals_both_survive_a_replace(self):
        doc = self._quarters()
        first = {
            "patches": [
                promote(pedal(start=(1, 0), end=(1, 1), changes=[{"measure": 1, "beat": 0.5}]))
            ]
        }
        second = {"patches": [promote(pedal(start=(1, 2), end=(1, 3), mode="replace"))]}
        apply_patches(doc, first)
        self.assertEqual(apply_patches(doc, second), 2)
        self.assertEqual(
            [(item["measure"], item["type"]) for item in list_pedals(doc)],
            [(1, "start"), (1, "change"), (1, "stop"), (1, "start"), (1, "stop")],
        )
        self.assertEqual(verify_patches(doc, first), [])
        self.assertEqual(verify_patches(doc, second), [])

    def test_removing_a_pedal_takes_its_start_change_and_stop(self):
        doc = self._quarters()
        with_change = {
            "patches": [
                promote(pedal(start=(1, 0), end=(1, 2), changes=[{"measure": 1, "beat": 1}]))
            ]
        }
        other = {"patches": [promote(pedal(start=(1, 2), end=(1, 3)))]}
        apply_patches(doc, with_change)
        apply_patches(doc, other)
        removal = {"patches": [promote(pedal(start=(1, 0), end=(1, 2), mode="remove"))]}
        trace: list[dict] = []
        self.assertEqual(apply_patches(doc, removal, trace=trace), 3)
        self.assertEqual(
            [(item["measure"], item["type"]) for item in list_pedals(doc)],
            [(1, "start"), (1, "stop")],
        )
        self.assertEqual(trace[0]["op"], "pedal")
        self.assertEqual(trace[0]["action"], "remove-span")
        self.assertEqual(verify_patches(doc, removal), [])

    def test_an_unmatched_pedal_stop_stays_removable(self):
        """A ``stop`` with no ``start`` is still a direction a ``remove`` must be able to retract."""
        body = (
            '<direction placement="below"><direction-type>'
            '<pedal type="stop" line="yes" sign="no"/></direction-type><staff>1</staff></direction>'
            + note("C", 5, 16, note_type="whole")
        )
        doc = build(bar(1, body))
        removal = {"patches": [promote(pedal(start=(1, 0), end=(1, 0), mode="remove"))]}
        self.assertEqual(apply_patches(doc, removal), 1)
        self.assertEqual(list_pedals(doc), [])


# ---------------------------------------------------------------------------
# 5. dead code that must stay dead
# ---------------------------------------------------------------------------


class DeadCodeTest(unittest.TestCase):
    def test_kind_has_no_fact_member(self):
        """``Kind.FACT`` was skipped by ``run_phase`` and declared by no pass."""
        self.assertEqual(set(Kind.__members__), {"MECHANICAL", "ANALYSIS"})

    def test_the_ottava_typo_is_only_a_deprecated_alias(self):
        from scorepipe.notation_patches import OTTAVA_SUBTYPES, OTTAAVA_SUBTYPES

        self.assertIs(OTTAAVA_SUBTYPES, OTTAVA_SUBTYPES)
        self.assertEqual(sorted(OTTAVA_SUBTYPES), ["15ma", "15mb", "8va", "8vb"])

    def test_the_removed_helpers_are_gone(self):
        from scorepipe import omr
        from scorepipe.passes import mscx_canonical, mscx_dedupe, mscx_facts, mscx_ties
        from scorepipe.passes import xml_beams, xml_voice_merge

        self.assertFalse(hasattr(omr, "default_python"))
        self.assertFalse(hasattr(mscx_canonical, "_voice_children"))
        self.assertFalse(hasattr(mscx_dedupe, "TEXT_TAGS"))
        self.assertFalse(hasattr(mscx_facts, "_before_first_staff"))
        self.assertFalse(hasattr(mscx_ties, "_pitch_midi"))
        for name in ("_beat_length", "_split_by_beat", "_has_beam", "_last_begin"):
            self.assertFalse(hasattr(xml_beams, name), name)
        self.assertFalse(hasattr(xml_voice_merge, "_forward"))

    def test_the_legend_takes_no_unused_colour_counts(self):
        import inspect

        from scorepipe.proof_sheet.compose import draw_legend, legend_size

        for function in (legend_size, draw_legend):
            parameters = list(inspect.signature(function).parameters)
            self.assertNotIn("red", parameters)
            self.assertNotIn("yellow", parameters)


if __name__ == "__main__":
    unittest.main()
