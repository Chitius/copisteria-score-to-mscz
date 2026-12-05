"""Pitch identity for MusicXML notes: one key, one triple, one unpitched fallback.

Notes are compared all over the pipeline (duplicate detection, voice merging, tie pairing), and
every comparison needs the same answer to "which pitch is this?".  The string key is the historical
minimal form: ``step + alter + octave``, where a missing ``<alter>`` counts as ``"0"``.  For example
``F4`` -> ``"F04"`` and ``F#4`` -> ``"F14"``; the key never needs a separator because each field is
fixed-shape in valid MusicXML (and only ever compared with the same builder's output).

Percussion is written with ``<unpitched><display-step>/<display-octave>`` instead, which two callers
compare as ``"U:<step><octave>"`` (:func:`unpitched_key`).  Display spellings ("F#4", "F4") are a
different job and stay in their own modules.
"""

from __future__ import annotations


def pitch_key(note) -> str | None:
    """``"step+alter+octave"`` for a pitched note, ``None`` when the note has no ``<pitch>``."""
    pitch = note.find("pitch")
    if pitch is None:
        return None
    return (
        (pitch.findtext("step") or "")
        + (pitch.findtext("alter") or "0")
        + (pitch.findtext("octave") or "")
    )


def pitch_parts(note) -> tuple[str, str, str] | None:
    """``(step, alter, octave)`` as written, ``None`` when the note has no ``<pitch>``.

    Missing ``<alter>`` is ``"0"`` (the MusicXML default) and a missing step/octave is ``""``;
    callers that need a complete pitch test the fields themselves (see ``_pitch`` in
    ``passes/xml_voice_merge``).
    """
    pitch = note.find("pitch")
    if pitch is None:
        return None
    return (
        pitch.findtext("step") or "",
        pitch.findtext("alter") or "0",
        pitch.findtext("octave") or "",
    )


def unpitched_key(note) -> str | None:
    """``"U:<display-step><display-octave>"`` for an ``<unpitched>`` note, else ``None``."""
    unpitched = note.find("unpitched")
    if unpitched is None:
        return None
    return (
        "U:"
        + (unpitched.findtext("display-step") or "")
        + (unpitched.findtext("display-octave") or "")
    )


_STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def midi(note) -> int | None:
    """The note's MIDI number, ``None`` when it carries no usable ``<pitch>``.

    Used where a caller has to compare a pitch with MuseScore's own ``<pitch>`` numbers (tie
    pairing, the octave-shift fold check).  A microtonal ``<alter>`` is rounded, and an unpitched
    note (percussion) has no number at all.
    """
    parts = pitch_parts(note)
    if parts is None:
        return None
    step, alter, octave = parts
    step = step.strip().upper()
    if step not in _STEP_SEMITONES:
        return None
    try:
        return (int(octave) + 1) * 12 + _STEP_SEMITONES[step] + int(round(float(alter)))
    except ValueError:
        return None
