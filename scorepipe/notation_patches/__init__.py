"""Constrained notation patches: agent proposes symbols, the compiler writes MusicXML.

:data:`SUPPORTED_PATCH_OPS` is the single source of truth for which operations exist (and
``schemas/notation-patches.schema.json`` for their JSON shape); this docstring says what each family
does, not how many there are.  ``tuplet`` rewrites an
explicitly evidenced, continuous note segment with one duration ratio and bracket;
``chord-normalize`` gives every member of one chord the same written type (``type``/dots) without
retiming it; ``clef`` places a
staff clef at a musical anchor (and can retire the clef the OMR put elsewhere); ``key`` writes a key
signature (``<fifths>``, optionally ``<mode>``) at a measure and retires the one the OMR put
elsewhere; ``ottava``
(8va/8vb/15ma/15mb) is emitted as standard MusicXML ``<octave-shift>`` directions.  The remaining
ops -- for example ``pedal``, ``wedge``, ``dynamic``, ``repeat``, ``volta``, ``fermata``,
``navigation``, ``ornament``, ``glissando``, ``arpeggio``, ``parentheses``, ``lyric`` and
``harmony`` -- add their namesake direction or notation, and ``replace``/``remove`` modes retract
existing marks.  ``tie`` and ``slur`` support
add/replace/remove between exact note anchors (see ``apply_patches``'s ``trace``).
Evidence-backed pitch/octave/duration
``corrections`` are a separate payload living in :mod:`scorepipe.corrections`.  The agent never has to serialize mscx ids or location fractions.
"""

from __future__ import annotations

from .arpeggio import list_arpeggios
from .clef import list_clefs
from .keysig import list_keys
from .common import (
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
    NOTE_TYPE_BEATS,
    ORNAMENT_KINDS,
    OTTAVA_SUBTYPES,
    OTTAAVA_SUBTYPES,
    PARENTHESES_TARGETS,
    REPEAT_DIRECTIONS,
    SUPPORTED_PATCH_OPS,
    VOLTA_STOP_TYPES,
    WEDGE_SUBTYPES,
    describe_retracted_spans,
    load_patches,
    score_map,
)
from .compiler import apply_patches, validate_patch_bboxes, validate_patches, verify_patches
from .dynamic import list_dynamics
from .fermata import list_fermatas
from .glissando import list_glissandos, remove_glissandos
from .harmony import list_harmonies
from .lyric import list_lyrics
from .navigation import list_navigations
from .ornament import list_ornaments
from .ottava import list_octave_shifts, remove_octave_shifts
from .parentheses import list_parentheses
from .pedal import list_pedals, remove_pedals
from .repeat import list_repeats
from .volta import list_voltas
from .wedge import list_wedges, remove_wedges

__all__ = [
    "ARPEGGIO_DIRECTIONS",
    "ARPEGGIO_KINDS",
    "CLEF_SIGNS",
    "DYNAMIC_MARKS",
    "FERMATA_SHAPES",
    "FERMATA_TYPES",
    "GLISSANDO_LINE_TYPES",
    "HARMONY_KINDS",
    "LYRIC_SYLLABICS",
    "NAVIGATION_MARKS",
    "NOTE_TYPE_BEATS",
    "ORNAMENT_KINDS",
    "OTTAVA_SUBTYPES",
    "OTTAAVA_SUBTYPES",
    "PARENTHESES_TARGETS",
    "REPEAT_DIRECTIONS",
    "SUPPORTED_PATCH_OPS",
    "VOLTA_STOP_TYPES",
    "WEDGE_SUBTYPES",
    "apply_patches",
    "describe_retracted_spans",
    "list_arpeggios",
    "list_clefs",
    "list_dynamics",
    "list_fermatas",
    "list_glissandos",
    "list_harmonies",
    "list_keys",
    "list_lyrics",
    "list_navigations",
    "list_ornaments",
    "list_octave_shifts",
    "list_parentheses",
    "list_pedals",
    "list_repeats",
    "list_voltas",
    "list_wedges",
    "load_patches",
    "remove_glissandos",
    "remove_octave_shifts",
    "remove_pedals",
    "remove_wedges",
    "score_map",
    "validate_patch_bboxes",
    "validate_patches",
    "verify_patches",
]
