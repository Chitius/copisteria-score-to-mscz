"""Non-invasive runtime hooks for upstream ``copisteria.pipeline``.

Hooks are installed in process by :mod:`scorepipe.omr_hooks.runner` before
delegating to ``copisteria.pipeline.main``, leaving the upstream OMR checkout
unmodified.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .assign import fix_inside_staff_assignments
from .fast_runs import (
    BEAMED_NOTE_CLASSES,
    NOTE_QUARTER_BEATS,
    RUN_DURATION_CANDIDATES,
    normalize_fast_beamed_runs,
    pick_run_duration,
)
from .geometry import (
    active_bar_beats,
    count_beam_bars,
    has_stem_to_beam,
    parse_meter_beats,
    staff_band,
)

RUNNER_SCRIPT = Path(__file__).resolve().with_name("runner.py")

_HOOKS_INSTALLED = False


def install_hooks() -> dict[str, bool]:
    """Patch upstream ``copisteria`` entry points in place; safe to call repeatedly."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return {"assign": True, "fast_runs": True}

    from copisteria import front, pipeline, revise

    installed = {"assign": False, "fast_runs": False}

    if hasattr(front, "_assign") and hasattr(front, "_band"):
        orig_assign = front._assign

        def _hooked_assign(syms, staves, only=None):
            orig_assign(syms, staves, only=only)
            fix_inside_staff_assignments(syms, staves, front._band, only=only)

        front._assign = _hooked_assign
        installed["assign"] = True
    else:
        print(
            "warning: copisteria.front._assign/_band not found; skipping assign hook",
            file=sys.stderr,
        )

    if hasattr(revise, "read_revised") and hasattr(pipeline, "read_revised"):
        orig_read_revised = revise.read_revised

        def _hooked_read_revised(*args, **kwargs):
            rd = orig_read_revised(*args, **kwargs)
            image = kwargs.get("image")
            if image is None and len(args) >= 7:
                image = args[6]
            normalize_fast_beamed_runs(rd, image)
            return rd

        revise.read_revised = _hooked_read_revised
        pipeline.read_revised = _hooked_read_revised
        installed["fast_runs"] = True
    else:
        print(
            "warning: copisteria.revise.read_revised not found; skipping fast-run hook",
            file=sys.stderr,
        )

    _HOOKS_INSTALLED = True
    return installed


__all__ = [
    "BEAMED_NOTE_CLASSES",
    "NOTE_QUARTER_BEATS",
    "RUNNER_SCRIPT",
    "RUN_DURATION_CANDIDATES",
    "active_bar_beats",
    "count_beam_bars",
    "fix_inside_staff_assignments",
    "has_stem_to_beam",
    "install_hooks",
    "normalize_fast_beamed_runs",
    "parse_meter_beats",
    "pick_run_duration",
    "staff_band",
]
