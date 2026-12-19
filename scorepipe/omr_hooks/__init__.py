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
    RUN_DURATION_BY_BARS,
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
from .octaves import (
    fix_text_line_octaves,
    load_printed_ottavas,
    printed_ottavas,
    reconcile_octaves_with_print,
    synthesize_printed_ottavas,
)
from .spanners import (
    dedupe_octave_spanners,
    dedupe_pedal_spanners,
    wrap_attach_anchor_staff_spanners,
    wrap_chop_preserve_spanners,
)
from . import staves

RUNNER_SCRIPT = Path(__file__).resolve().with_name("runner.py")

_HOOKS_INSTALLED = False

#: The page image copisteria is transcribing right now.  The writer hook needs it to find the
#: per-page vector sidecar (the printed brackets), and copisteria only hands ``write`` the raster.
_CURRENT_PAGE: list[str | None] = [None]


def _page_image() -> str | None:
    return _CURRENT_PAGE[0]


def _engine_owned_features(copisteria_pkg) -> frozenset[str]:
    """Return every feature name implemented (and therefore governed) by ``copisteria_pkg``.

    Unions ``FORK_FEATURES`` (default-on guarantees) with ``scorepipe_fixes.FIX_FLAGS`` keys so
    that features the engine deliberately keeps opt-in (default-off) are never silently re-enabled
    by a duplicate runtime monkey-patch here.  Stock upstream exposes neither attribute, returning
    an empty set so all portable runtime hooks attach automatically.
    """
    owned: set[str] = set()
    raw_features = getattr(copisteria_pkg, "FORK_FEATURES", None)
    if isinstance(raw_features, (set, frozenset, list, tuple)):
        owned.update(str(item) for item in raw_features)
    fixes_mod = getattr(copisteria_pkg, "scorepipe_fixes", None)
    if fixes_mod is None:
        try:
            from copisteria import scorepipe_fixes as fixes_mod  # type: ignore[assignment]
        except Exception:
            fixes_mod = None
    fix_flags = getattr(fixes_mod, "FIX_FLAGS", None) if fixes_mod is not None else None
    if isinstance(fix_flags, dict):
        owned.update(str(key) for key in fix_flags)
    return frozenset(owned)


def install_hooks() -> dict[str, bool]:
    """Patch upstream ``copisteria`` entry points in place; safe to call repeatedly."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return {
            "assign": True,
            "fast_runs": True,
            "tremolos": True,
            "triplets": True,
            "staves": True,
            "octaves": True,
        }

    import copisteria
    from copisteria import front, pipeline, revise, write

    fork_features = _engine_owned_features(copisteria)

    installed = {
        "assign": False,
        "fast_runs": False,
        "tremolos": False,
        "triplets": False,
        "staves": False,
        "octaves": False,
    }

    need_assign_inside = "assign_inside_staff" not in fork_features
    need_assign_ottava = "assign_ottava_staff" not in fork_features
    if not (need_assign_inside or need_assign_ottava):
        installed["assign"] = True
    elif hasattr(front, "_assign") and hasattr(front, "_band"):
        orig_assign = front._assign

        def _hooked_assign(syms, staves, only=None):
            orig_assign(syms, staves, only=only)
            if need_assign_inside:
                fix_inside_staff_assignments(syms, staves, front._band, only=only)
            if need_assign_ottava:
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
    installed["staves"] = staves.install(front, fork_features=fork_features)

    need_clef_state = "mid_bar_clef_state" not in fork_features
    need_inside_pos = (
        "inside_staff_positions" not in fork_features
        and "outlier_pitch_guard" not in fork_features
    )
    need_fast_runs = "fast_runs" not in fork_features
    need_tremolos = "tremolos" not in fork_features
    need_triplets = "triplets" not in fork_features
    if not any((need_clef_state, need_inside_pos, need_fast_runs, need_tremolos, need_triplets)):
        installed["fast_runs"] = True
        installed["triplets"] = True
    elif hasattr(revise, "read_revised") and hasattr(pipeline, "read_revised"):
        orig_read_revised = revise.read_revised

        def _hooked_read_revised(*args, **kwargs):
            rd = orig_read_revised(*args, **kwargs)
            image = kwargs.get("image")
            if image is None and len(args) >= 7:
                image = args[6]
            if need_clef_state:
                fix_barline_clef_copies(rd)
            if need_inside_pos:
                fix_inside_staff_positions(rd)
            fast_run_measures: set[int] = set()
            if need_fast_runs:
                normalize_fast_beamed_runs(rd, image, touched_measures=fast_run_measures)
            tremolos = normalize_two_note_tremolos(rd, image) if need_tremolos else []
            incomplete_triplets = normalize_beamed_triplets(rd, image) if need_triplets else []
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

    need_cross_voice = "cross_voice_spanners" not in fork_features
    need_chop_preserve = "chop_preserve_spanners" not in fork_features
    need_brace_recovery = "grand_staff_brace_recovery" not in fork_features
    need_expr_dash = "expression_dash_octave_guard" not in fork_features
    need_dedupe = "dedupe_spanners" not in fork_features
    if hasattr(write, "write"):
        if need_cross_voice and hasattr(write, "_attach"):
            write._attach = wrap_attach_anchor_staff_spanners(write._attach)
        if need_chop_preserve and hasattr(write, "_chop"):
            write._chop = wrap_chop_preserve_spanners(write._chop)
        orig_write = write.write

        def _hooked_write(rd, *args, **kwargs):
            # A printed "cresc. ----" / "dim. ----" line is not an ottava: re-type it before the
            # writer reads the layout, or it draws a bracket and transposes the notes under it.
            texts = kwargs.get("texts")
            if texts is None and args:
                texts = args[0]
            image = kwargs.get("image")
            if image is None and len(args) >= 3:
                image = args[2]
            if need_brace_recovery:
                staves.recover_missing_grand_staff_braces(rd, image)
            if need_expr_dash:
                fix_text_line_octaves(rd, texts)
            # Vector PDF sidecar reconciliation stays active even on the scorepipe fork because
            # the fork itself has no PDF vector sidecar reader.
            page = _page_image()
            if page:
                anchors, dpi = load_printed_ottavas(page)
                reconcile_octaves_with_print(rd, anchors, dpi)
                synthesize_printed_ottavas(rd, anchors, dpi)
            if need_dedupe:
                dedupe_octave_spanners(rd)
                dedupe_pedal_spanners(rd)
            xml = orig_write(rd, *args, **kwargs)
            if need_fast_runs:
                fast_run_measures = getattr(rd, "_omr_fast_run_measures", None)
                if fast_run_measures:
                    xml = split_untyped_rests_xml(xml, fast_run_measures)
            if need_tremolos:
                tremolos = getattr(rd, "_omr_tremolos", None)
                if tremolos:
                    xml = apply_tremolo_xml(xml, tremolos)
            if need_triplets:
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

        # The per-page entry points are the only place the page image is named; remember it so the
        # writer hook can read that page's vector sidecar.  Restored after the page so a caller that
        # transcribes directly (no ``run_page``) never sees a stale path.
        def _page_hook(original):
            def hook(*args, **kwargs):
                previous = _CURRENT_PAGE[0]
                page = args[0] if args else (kwargs.get("png") or kwargs.get("page"))
                if page is not None:
                    _CURRENT_PAGE[0] = str(page)
                try:
                    return original(*args, **kwargs)
                finally:
                    _CURRENT_PAGE[0] = previous

            return hook

        for name in ("run_page", "transcribe"):
            original = getattr(pipeline, name, None)
            if callable(original):
                setattr(pipeline, name, _page_hook(original))
        installed["octaves"] = True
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
    "RUN_DURATION_BY_BARS",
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
    "fix_text_line_octaves",
    "load_printed_ottavas",
    "printed_ottavas",
    "reconcile_octaves_with_print",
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
