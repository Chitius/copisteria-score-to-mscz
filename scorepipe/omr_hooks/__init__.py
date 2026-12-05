"""Non-invasive runtime hooks for upstream ``copisteria.pipeline``.

Hooks are installed in process by :mod:`scorepipe.omr_hooks.runner` before
delegating to ``copisteria.pipeline.main``, leaving the upstream OMR checkout
unmodified.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .assign import (
    fix_inside_staff_assignments,
    fix_inside_staff_positions,
    fix_ottava_staff_assignments,
    ottava_side,
)
from .clefs import fix_barline_clef_copies
from .fast_runs import (
    BEAMED_NOTE_CLASSES,
    NOTE_QUARTER_BEATS,
    RUN_DURATION_CANDIDATES,
    normalize_fast_beamed_runs,
    pick_run_duration,
    split_untyped_rests_xml,
)
from .geometry import (
    active_bar_beats,
    active_clef,
    clef_step_offset,
    count_beam_bars,
    has_adjacent_dot,
    has_stem_to_beam,
    is_hollow_notehead,
    measure_number_for,
    parse_meter_beats,
    staff_band,
)
from .tremolos import (
    TremoloSpec,
    apply_tremolo_xml,
    normalize_two_note_tremolos,
    split_duration_to_rests,
)
from .triplets import (
    IncompleteTripletSpec,
    apply_incomplete_triplet_xml,
    normalize_beamed_triplets,
)
from . import staves

RUNNER_SCRIPT = Path(__file__).resolve().with_name("runner.py")

_HOOKS_INSTALLED = False


def install_hooks() -> dict[str, bool]:
    """Patch upstream ``copisteria`` entry points in place; safe to call repeatedly."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return {"assign": True, "fast_runs": True, "tremolos": True, "triplets": True, "staves": True}

    from copisteria import front, pipeline, revise, write

    installed = {
        "assign": False,
        "fast_runs": False,
        "tremolos": False,
        "triplets": False,
        "staves": False,
    }

    if hasattr(front, "_assign") and hasattr(front, "_band"):
        orig_assign = front._assign

        def _hooked_assign(syms, staves, only=None):
            orig_assign(syms, staves, only=only)
            fix_inside_staff_assignments(syms, staves, front._band, only=only)
            fix_ottava_staff_assignments(syms, staves, front._band, only=only)

        front._assign = _hooked_assign
        installed["assign"] = True
    else:
        print(
            "warning: copisteria.front._assign/_band not found; skipping assign hook",
            file=sys.stderr,
        )

    # A staff that prints no symbol on the page is still part of the system; keep it, or the page
    # loses a part and every staff below it moves up one place.
    installed["staves"] = staves.install(front)

    if hasattr(revise, "read_revised") and hasattr(pipeline, "read_revised"):
        orig_read_revised = revise.read_revised

        def _hooked_read_revised(*args, **kwargs):
            rd = orig_read_revised(*args, **kwargs)
            image = kwargs.get("image")
            if image is None and len(args) >= 7:
                image = args[6]
            fix_barline_clef_copies(rd)
            fix_inside_staff_positions(rd)
            fast_run_measures: set[int] = set()
            normalize_fast_beamed_runs(rd, image, touched_measures=fast_run_measures)
            tremolos = normalize_two_note_tremolos(rd, image)
            incomplete_triplets = normalize_beamed_triplets(rd, image)
            try:
                if fast_run_measures:
                    rd._omr_fast_run_measures = fast_run_measures
                if tremolos:
                    rd._omr_tremolos = tremolos
                if incomplete_triplets:
                    rd._omr_incomplete_triplets = incomplete_triplets
            except AttributeError:
                pass
            return rd

        revise.read_revised = _hooked_read_revised
        pipeline.read_revised = _hooked_read_revised
        installed["fast_runs"] = True
        installed["triplets"] = True
    else:
        print(
            "warning: copisteria.revise.read_revised not found; skipping reading hooks",
            file=sys.stderr,
        )

    if hasattr(write, "write"):
        orig_write = write.write

        def _hooked_write(rd, *args, **kwargs):
            xml = orig_write(rd, *args, **kwargs)
            fast_run_measures = getattr(rd, "_omr_fast_run_measures", None)
            if fast_run_measures:
                xml = split_untyped_rests_xml(xml, fast_run_measures)
            tremolos = getattr(rd, "_omr_tremolos", None)
            if tremolos:
                xml = apply_tremolo_xml(xml, tremolos)
            incomplete_triplets = getattr(rd, "_omr_incomplete_triplets", None)
            if incomplete_triplets:
                xml = apply_incomplete_triplet_xml(xml, incomplete_triplets)
            return xml

        write.write = _hooked_write
        if (
            hasattr(pipeline, "write")
            and pipeline.write is not write
            and hasattr(pipeline.write, "write")
        ):
            pipeline.write.write = _hooked_write
        installed["tremolos"] = True
    else:
        print(
            "warning: copisteria.write.write not found; skipping XML post-hooks",
            file=sys.stderr,
        )

    _HOOKS_INSTALLED = True
    return installed


__all__ = [
    "BEAMED_NOTE_CLASSES",
    "IncompleteTripletSpec",
    "NOTE_QUARTER_BEATS",
    "RUNNER_SCRIPT",
    "RUN_DURATION_CANDIDATES",
    "TremoloSpec",
    "active_bar_beats",
    "active_clef",
    "apply_incomplete_triplet_xml",
    "apply_tremolo_xml",
    "clef_step_offset",
    "count_beam_bars",
    "fix_barline_clef_copies",
    "fix_inside_staff_assignments",
    "fix_inside_staff_positions",
    "fix_ottava_staff_assignments",
    "has_adjacent_dot",
    "has_stem_to_beam",
    "install_hooks",
    "is_hollow_notehead",
    "measure_number_for",
    "normalize_beamed_triplets",
    "normalize_fast_beamed_runs",
    "normalize_two_note_tremolos",
    "ottava_side",
    "parse_meter_beats",
    "pick_run_duration",
    "split_duration_to_rests",
    "split_untyped_rests_xml",
    "staff_band",
    "staves",
]
