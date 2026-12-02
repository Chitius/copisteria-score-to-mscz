"""External facts: the text layer and the agent are producers, never passes.

A facts file is plain JSON:

    {"marks": [{"measure": 9, "beat": 0, "placement": "above",
                "rehearsal": "A", "text": "Allegro", "tempo": 110, "beat_unit": "quarter"}]}

The inject pass below is mechanical and idempotent; it never invents a fact.
"""

from __future__ import annotations

import json
from pathlib import Path

from .core.document import Document
from .instruments import INSTRUMENT_KEYS, resolve_instrument


def load_facts(path: str | Path | None) -> dict:
    if not path:
        return {}
    # BOM tolerant: the file may come from PowerShell or an agent writer
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if (data.get("producer") or {}).get("name") == "agent-visual":
        from .agent_facts import normalize_agent_facts

        data = normalize_agent_facts(data)
    return data


def validate_fact_targets(facts: dict, doc: Document) -> list[str]:
    """Return document-specific target errors for mark and part-instrument facts.

    A missing or empty ``part`` selects the document's default part, just as it does during mark
    injection. Mark measures are one-based positions within the resolved part, not global measure
    numbers. This check is read-only and complements :func:`validate_facts`' field validation.
    """
    problems: list[str] = []
    for section in ("marks", "parts"):
        for index, entry in enumerate(facts.get(section) or []):
            if not isinstance(entry, dict):
                continue
            prefix = f"{section}[{index}]"
            part_id = entry.get("part") or None
            try:
                part = doc.part_by_id(part_id)
            except ValueError:
                problems.append(f"{prefix}: unknown part {part_id!r}")
                continue
            if section != "marks":
                continue
            measure = entry.get("measure")
            if not isinstance(measure, int) or isinstance(measure, bool) or measure < 1:
                problems.append(f"{prefix}: measure must be a positive integer")
                continue
            measure_count = len(doc.part_measures(part))
            if measure > measure_count:
                resolved_id = next(
                    current_id for current_id, candidate in doc.iter_parts() if candidate is part
                )
                problems.append(
                    f"{prefix}: measure {measure} exceeds {measure_count} "
                    f"for part {resolved_id!r}"
                )
    return problems


def validate_facts(facts: dict) -> list[str]:
    problems: list[str] = []
    for index, meter in enumerate(facts.get("meters") or []):
        if not isinstance(meter, dict):
            problems.append(f"meters[{index}]: must be an object")
            continue
        if not isinstance(meter.get("measure"), int) or meter["measure"] < 1:
            problems.append(f"meters[{index}]: measure must be a positive integer")
        for field in ("beats", "beat_type"):
            value = meter.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                problems.append(f"meters[{index}]: {field} must be a positive integer")
    for index, mark in enumerate(facts.get("marks") or []):
        if not isinstance(mark.get("measure"), int) or mark["measure"] < 1:
            problems.append(f"marks[{index}]: measure must be a positive integer")
        if not any(mark.get(key) for key in ("text", "rehearsal", "tempo", "metronome", "tempo_word")):
            problems.append(f"marks[{index}]: empty mark")
        if mark.get("placement") not in (None, "above", "below"):
            problems.append(f"marks[{index}]: placement must be above/below")
    for index, entry in enumerate(facts.get("parts") or []):
        if not isinstance(entry, dict):
            problems.append(f"parts[{index}]: must be an object")
            continue
        if not isinstance(entry.get("part"), str) or not entry["part"].strip():
            problems.append(f"parts[{index}]: part must be a non-empty string")
        if not any(
            entry.get(key) is not None and entry.get(key) != ""
            for key in ("name", "abbreviation", "instrument", "sound", "midi_program", "midi_channel")
        ):
            problems.append(f"parts[{index}]: empty part instrument fact")
        inst = entry.get("instrument")
        if inst is not None and (not isinstance(inst, str) or resolve_instrument(inst) is None):
            problems.append(
                f"parts[{index}]: unknown instrument {inst!r} (known: {len(INSTRUMENT_KEYS)} presets)"
            )
        prog = entry.get("midi_program")
        if prog is not None and (isinstance(prog, bool) or not isinstance(prog, int) or not 1 <= prog <= 128):
            problems.append(f"parts[{index}]: midi_program must be an integer 1..128")
        ch = entry.get("midi_channel")
        if ch is not None and (isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= 16):
            problems.append(f"parts[{index}]: midi_channel must be an integer 1..16")
    return problems
