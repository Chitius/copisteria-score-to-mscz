"""Facts produced by an agent looking at rendered score pages.

The agent is a producer, not a pass.  This module validates and merges its JSON so a visual claim
cannot enter the score without page/evidence fields.  It deliberately does not call a model or
render pages; `scripts/agent_facts.py` owns that workflow.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from .instruments import INSTRUMENT_KEYS
from .core.line_words import has_line_word, is_gradual_word
from .core.tempo_words import TEMPO_WORDS, canonical_tempo_word

_OTTAVA_TEXT_RE = re.compile(r"\b(?:8va|8vb|15ma|15mb|22ma|22mb|ottava|loco)\b", re.IGNORECASE)
_PEDAL_TEXT_RE = re.compile(r"^(?:ped\.?|\*)$", re.IGNORECASE)
_DYNAMIC_TEXTS = {
    "pppp", "ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "ffff",
    "fp", "sf", "sfz", "sffz", "sfp", "rf", "rfz", "fz",
}

CREDIT_TYPES = {
    "title", "subtitle", "composer", "arranger", "transcriber", "lyricist", "translator", "copyright",
}
#: MusicXML's ``justify`` values, shared by credits and marks (the display layer writes the value
#: straight into ``<words justify="...">``).
TEXT_JUSTIFY = {"left", "center", "right"}
#: Kept for the schema-sync test and for callers that only deal with credits.
CREDIT_JUSTIFY = TEXT_JUSTIFY
MARK_KEYS = ("text", "rehearsal", "tempo", "metronome", "tempo_word")
PART_VALUE_KEYS = ("name", "abbreviation", "instrument", "sound", "midi_program", "midi_channel")
#: Every mark field that changes what is written into the score.  The merge dedup key uses all of
#: them: a ``tempo_word`` next to the same plain ``text``, a ``gradual`` span next to a bare
#: ``rit.``, or the same word on two different parts are different claims, and collapsing them
#: would silently drop a printed mark.
MARK_IDENTITY_FIELDS = (
    "part",
    "measure",
    "staff",
    "beat",
    "placement",
    "text",
    "rehearsal",
    "tempo",
    "metronome",
    "tempo_word",
    "gradual",
    "length_measures",
    "length_fractions",
    "dashes",
    "beat_unit",
    "italic",
    "font_size",
    "font_family",
    "font_weight",
    "justify",
    "literal_text",
)
#: Provenance hashes a page may declare on ``producer``; they must agree across a merged set.
PRODUCER_HASH_FIELDS = ("pdf_sha256", "musicxml_sha256")
#: MuseScore's GradualTempoChangeType values (``<tempoChangeType>``), all lowercase XML names.
GRADUAL_TYPES = {
    "ritardando",
    "rallentando",
    "accelerando",
    "stringendo",
    "allargando",
    "calando",
    "lentando",
    "morendo",
    "precipitando",
    "smorzando",
    "sostenuto",
}


def normalize_agent_facts(payload: dict) -> dict:
    """Normalize whitespace and legacy unresolved fields while preserving printed credit text."""
    normalized = copy.deepcopy(payload)
    for credit in normalized.get("credits") or []:
        if isinstance(credit, dict) and isinstance(credit.get("text"), str):
            credit["text"] = credit["text"].strip()
    for item in normalized.get("unresolved") or []:
        if isinstance(item, dict) and not item.get("reason") and item.get("note"):
            item["reason"] = item["note"]
    return normalized


def load_agent_facts(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def credit_notices(payload: dict) -> list[str]:
    """What a credit fact cannot say about its own placement, said before a render shows it.

    ``copyright`` is the one credit whose *position* on the page matters and is not part of the
    claim: the display layer writes every non-side credit into the first-page title frame, so a
    page whose copyright line sits in the footer gets it at the top.  Saying so at validate/merge
    time is cheaper than finding it in a render, and it stays a note: the credit itself is correct.
    """
    notices: list[str] = []
    for credit in payload.get("credits") or []:
        if not isinstance(credit, dict):
            continue
        if (credit.get("type") or "").strip().lower() == "copyright":
            notices.append(
                "a copyright credit is written into the first-page title frame, not the page "
                "footer; where the page prints it at the bottom, leave it to the delivery note"
            )
            break
    return notices


def validate_agent_facts(
    payload: dict,
    *,
    page_count: int | None = None,
    measure_count: int | None = None,
) -> list[str]:
    """Return human-readable problems for an agent-produced facts object.

    Evidence is required for visual facts: a page number plus either a PDF-coordinate bbox
    ``[x0, y0, x1, y1]`` or a crop path.  Confidence is optional but must be in [0, 1].
    """
    problems: list[str] = []
    if not isinstance(payload, dict):
        return ["facts must be a JSON object"]
    producer = payload.get("producer")
    if producer is not None and not isinstance(producer, dict):
        problems.append("producer must be an object")
    numbering = payload.get("numbering")
    if numbering is not None and not isinstance(numbering, dict):
        problems.append("numbering must be an object")
    elif isinstance(numbering, dict):
        offset = numbering.get("printed_offset")
        if isinstance(offset, bool) or not isinstance(offset, int):
            problems.append("numbering.printed_offset must be an integer")
        if "note" in numbering and not isinstance(numbering["note"], str):
            problems.append("numbering.note must be a string")
    for field in ("credits", "marks", "meters", "parts", "unresolved", "corrections"):
        value = payload.get(field)
        if value is not None and not isinstance(value, list):
            problems.append(f"{field} must be an array")

    for index, credit in enumerate(_section(payload, "credits")):
        _common_evidence(credit, f"credits[{index}]", problems, page_count)
        if not isinstance(credit, dict):
            continue
        credit_type = credit.get("type")
        if credit_type is not None and credit_type not in CREDIT_TYPES:
            problems.append(f"credits[{index}]: unknown type {credit_type!r}")
        if not isinstance(credit.get("text"), str) or not credit["text"].strip():
            problems.append(f"credits[{index}]: text must be a non-empty string")
        justify = credit.get("justify")
        if justify is not None and justify not in TEXT_JUSTIFY:
            problems.append(
                f"credits[{index}]: justify must be one of {sorted(TEXT_JUSTIFY)}, got {justify!r}"
            )
        text = credit.get("text")
        if isinstance(text, str) and text.strip().startswith(("©", "(c)", "(C)", "Copyright ")):
            if credit_type != "copyright":
                problems.append(
                    f"credits[{index}]: a copyright line must use type \"copyright\", "
                    f"got {credit_type!r} (credit-type-mismatch)"
                )

    for index, mark in enumerate(_section(payload, "marks")):
        prefix = f"marks[{index}]"
        _common_evidence(mark, prefix, problems, page_count)
        if not isinstance(mark, dict):
            continue
        if not isinstance(mark.get("measure"), int) or mark["measure"] < 1:
            problems.append(f"{prefix}: measure must be a positive integer")
        elif measure_count is not None and mark["measure"] > measure_count:
            problems.append(f"{prefix}: measure {mark['measure']} exceeds {measure_count}")
        if not any(mark.get(key) for key in MARK_KEYS):
            problems.append(f"{prefix}: empty mark (text/rehearsal/tempo/metronome/tempo_word)")
        if mark.get("gradual") is not None and mark["gradual"] not in GRADUAL_TYPES:
            problems.append(
                f"{prefix}: gradual must be one of {sorted(GRADUAL_TYPES)}, got {mark['gradual']!r}"
            )
        tempo_word = mark.get("tempo_word")
        if tempo_word is not None:
            canonical = canonical_tempo_word(tempo_word) if isinstance(tempo_word, str) else None
            if canonical is None:
                problems.append(
                    f"{prefix}: tempo_word must be one of {list(TEMPO_WORDS)}, got {tempo_word!r}"
                )
            elif tempo_word != canonical:
                problems.append(
                    f"{prefix}: tempo_word must use the palette spelling {canonical!r}, "
                    f"got {tempo_word!r}"
                )
        if "dashes" in mark and not isinstance(mark["dashes"], bool):
            problems.append(f"{prefix}: dashes must be true or false")
        if mark.get("dashes") and not has_line_word(str(mark.get("text") or "")):
            problems.append(
                f"{prefix}: dashes needs a cresc./dim. family word in text, got {mark.get('text')!r}"
            )
        if mark.get("placement") not in (None, "above", "below"):
            problems.append(f"{prefix}: placement must be above/below")
        justify = mark.get("justify")
        if justify is not None and justify not in TEXT_JUSTIFY:
            problems.append(
                f"{prefix}: justify must be one of {sorted(TEXT_JUSTIFY)}, got {justify!r}"
            )
        beat = mark.get("beat")
        if beat is not None and (not isinstance(beat, (int, float)) or beat < 0):
            problems.append(f"{prefix}: beat must be a non-negative number")
        staff = mark.get("staff")
        if staff is not None and (isinstance(staff, bool) or not isinstance(staff, int) or staff < 1):
            problems.append(f"{prefix}: staff must be a positive integer")
        if "literal_text" in mark and not isinstance(mark["literal_text"], bool):
            problems.append(f"{prefix}: literal_text must be true or false")
        if "needs_confirmation" in mark and not isinstance(mark["needs_confirmation"], bool):
            problems.append(f"{prefix}: needs_confirmation must be true or false")
        raw_text = mark.get("text")
        if isinstance(raw_text, str) and raw_text.strip() and not mark.get("literal_text"):
            stripped = raw_text.strip()
            if _OTTAVA_TEXT_RE.search(stripped):
                problems.append(
                    f"{prefix}: text {stripped!r} looks like an ottava marking; use a notation "
                    "patch (op='ottava') instead of plain mark text (or set literal_text: true) "
                    "(mark-should-use-patch)"
                )
            elif _PEDAL_TEXT_RE.match(stripped):
                problems.append(
                    f"{prefix}: text {stripped!r} looks like a pedal marking; use a notation "
                    "patch (op='pedal') instead of plain mark text (or set literal_text: true) "
                    "(mark-should-use-patch)"
                )
            elif stripped.lower() in _DYNAMIC_TEXTS:
                problems.append(
                    f"{prefix}: text {stripped!r} is a dynamic marking; use a notation "
                    "patch (op='dynamic') instead of plain mark text (or set literal_text: true) "
                    "(mark-should-use-patch)"
                )
            elif is_gradual_word(stripped) and not mark.get("gradual"):
                problems.append(
                    f"{prefix}: gradual tempo word {stripped!r} must set 'gradual' "
                    "(or set literal_text: true) (mark-missing-gradual)"
                )

    for index, meter in enumerate(_section(payload, "meters")):
        prefix = f"meters[{index}]"
        _common_evidence(meter, prefix, problems, page_count)
        if not isinstance(meter, dict):
            continue
        measure = meter.get("measure")
        if not isinstance(measure, int) or isinstance(measure, bool) or measure < 1:
            problems.append(f"{prefix}: measure must be a positive integer")
        elif measure_count is not None and measure > measure_count:
            problems.append(f"{prefix}: measure {measure} exceeds {measure_count}")
        for field in ("beats", "beat_type"):
            value = meter.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                problems.append(f"{prefix}: {field} must be a positive integer")

    for index, entry in enumerate(_section(payload, "parts")):
        prefix = f"parts[{index}]"
        _common_evidence(entry, prefix, problems, page_count)
        if not isinstance(entry, dict):
            continue
        if not isinstance(entry.get("part"), str) or not entry["part"].strip():
            problems.append(f"{prefix}: part must be a non-empty string")
        if not any(entry.get(key) is not None and entry.get(key) != "" for key in PART_VALUE_KEYS):
            problems.append(f"{prefix}: empty part instrument fact")
        inst = entry.get("instrument")
        if inst is not None and (not isinstance(inst, str) or inst not in INSTRUMENT_KEYS):
            problems.append(f"{prefix}: unknown instrument {inst!r}")
        prog = entry.get("midi_program")
        if prog is not None and (isinstance(prog, bool) or not isinstance(prog, int) or not 1 <= prog <= 128):
            problems.append(f"{prefix}: midi_program must be an integer 1..128")
        ch = entry.get("midi_channel")
        if ch is not None and (isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= 16):
            problems.append(f"{prefix}: midi_channel must be an integer 1..16")

    for index, correction in enumerate(_section(payload, "corrections")):
        prefix = f"corrections[{index}]"
        _common_evidence(correction, prefix, problems, page_count)
        if not isinstance(correction, dict):
            continue
        if not isinstance(correction.get("measure"), int) or correction["measure"] < 1:
            problems.append(f"{prefix}: measure must be a positive integer")
        elif measure_count is not None and correction["measure"] > measure_count:
            problems.append(f"{prefix}: measure {correction['measure']} exceeds {measure_count}")
        old = correction.get("from")
        new = correction.get("to")
        kind = correction.get("kind")
        if kind not in (
            None,
            "pitch",
            "octave",
            "duration",
            "delete",
            "add",
            "measure-replace",
            "span-replace",
        ):
            problems.append(
                f"{prefix}: kind must be pitch/octave/duration/delete/add/measure-replace/span-replace"
            )
        if kind == "measure-replace":
            from .corrections import _validate_measure_replace_spec

            problems.extend(_validate_measure_replace_spec(correction, prefix, None, None))
        elif kind == "span-replace":
            from .corrections import _validate_span_replace_spec

            problems.extend(_validate_span_replace_spec(correction, prefix, None, None))
        elif kind == "add":
            if not isinstance(correction.get("pitch"), str) or not correction["pitch"].strip():
                problems.append(f"{prefix}: add correction needs pitch")
            if new is not None or old is not None:
                problems.append(f"{prefix}: add correction names pitch, not from/to")
        else:
            if not isinstance(old, str) or not old.strip():
                problems.append(f"{prefix}: from must be a non-empty pitch")
            if kind == "delete":
                if new is not None:
                    problems.append(f"{prefix}: delete correction must not specify to")
            else:
                if not isinstance(new, str) or not new.strip():
                    problems.append(f"{prefix}: to must be a non-empty pitch")
                if old and new and old.strip().upper() == new.strip().upper():
                    problems.append(f"{prefix}: from and to are identical")
        # ``scorepipe.corrections.validate_corrections`` refuses an anchor without both fields, so
        # a proposal that omits them can never be accepted: report it here, not at apply time.
        beat = correction.get("beat")
        if beat is None and kind == "span-replace":
            # A span's anchor is its start beat; the validator reads the same field.
            beat = correction.get("start_beat")
        if (
            isinstance(beat, bool)
            or not isinstance(beat, (int, float))
            or beat < 0
        ):
            problems.append(f"{prefix}: beat must be a non-negative number")
        staff = correction.get("staff")
        if not isinstance(staff, int) or isinstance(staff, bool) or staff < 1:
            problems.append(f"{prefix}: staff must be a positive integer")
        if correction.get("status") not in (None, "proposed", "accepted", "rejected"):
            problems.append(f"{prefix}: status must be proposed/accepted/rejected")

    for index, item in enumerate(_section(payload, "unresolved")):
        prefix = f"unresolved[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{prefix}: must be an object")
            continue
        # ``note`` is the legacy spelling of ``reason`` (``normalize_agent_facts`` rewrites it on
        # its own copy); validation must not mutate the caller's payload.
        if not item.get("reason") and not item.get("note"):
            problems.append(f"{prefix}: reason is required")
        if "page" in item and not isinstance(item["page"], int):
            problems.append(f"{prefix}: page must be an integer")
    return problems


def _section(payload: dict, field: str) -> list:
    """The entries of one facts section.

    A section that is not an array was already reported by the caller; iterating a string or an
    object here would only produce one bogus "must be an object" per character or key.
    """
    value = payload.get(field)
    return value if isinstance(value, list) else []


def _common_evidence(item, prefix: str, problems: list[str], page_count: int | None) -> None:
    if not isinstance(item, dict):
        problems.append(f"{prefix}: must be an object")
        return
    page = item.get("page")
    if not isinstance(page, int) or page < 1:
        problems.append(f"{prefix}: page must be a positive integer")
    elif page_count is not None and page > page_count:
        problems.append(f"{prefix}: page {page} exceeds {page_count}")
    if not (item.get("evidence") or "").strip():
        problems.append(f"{prefix}: evidence is required")
    bbox = item.get("bbox")
    crop = item.get("crop")
    if bbox is not None:
        if (
            not isinstance(bbox, (list, tuple))
            or len(bbox) != 4
            or not all(isinstance(value, (int, float)) for value in bbox)
            or bbox[2] <= bbox[0]
            or bbox[3] <= bbox[1]
        ):
            problems.append(f"{prefix}: bbox must be [x0, y0, x1, y1]")
    elif not (isinstance(crop, str) and crop.strip()):
        problems.append(f"{prefix}: bbox or crop is required")
    confidence = item.get("confidence")
    if confidence is not None and (
        not isinstance(confidence, (int, float)) or not 0.0 <= float(confidence) <= 1.0
    ):
        problems.append(f"{prefix}: confidence must be between 0 and 1")


def _identity_value(value):
    """One claim field, normalized so two pages describing the same claim agree.

    Strings lose surrounding whitespace, numbers lose their int/float spelling (``0`` and ``0.0``
    are the same beat) and booleans stay distinct from the integers ``0``/``1``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 6)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return tuple(sorted((str(k), _identity_value(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_identity_value(v) for v in value)
    return value


def _claim_key(item: dict, fields: tuple[str, ...]) -> tuple:
    """A hashable identity for one claim, built from every semantic field it has."""
    return tuple(_identity_value(item.get(field)) for field in fields)


#: Evidence and lifecycle fields describe one claim rather than distinguishing two claims. Every
#: other correction field (kind, anchors, pitches, events, voices, ...) is part of its identity,
#: so a new semantic field is deduplicated correctly without maintaining another field list.
_CORRECTION_METADATA_FIELDS = frozenset(
    {
        "page",
        "bbox",
        "bbox_space",
        "crop",
        "evidence",
        "confidence",
        "status",
        "accepted_by",
        "reviewer",
        "note",
        "notes",
        "comment",
        "comments",
        "id",
    }
)


def _correction_key(correction: dict) -> tuple:
    """Full semantic identity of a correction, excluding only evidence/lifecycle metadata.

    A tuple built from only a few fields would collapse two ``span-replace`` corrections in the
    same measure (their start/end/events would not be part of it), silently losing one. Keeping the
    whole semantic payload also covers ``add`` pitch/duration and future fields.
    """
    return tuple(
        sorted(
            (field, _identity_value(value))
            for field, value in correction.items()
            if field not in _CORRECTION_METADATA_FIELDS and value is not None
        )
    )


def merge_agent_facts(parts: list[dict]) -> dict:
    """Merge agent page/part outputs, preserving first evidence for duplicate claims.

    ``producer.pdf_sha256`` / ``producer.musicxml_sha256`` are provenance, not claim data: a page
    that declares one pins the source document it was read from.  Dropping them here silently
    disabled the "facts were produced for a different source PDF" gate in the review loop, so the
    merge keeps the one value every page agrees on and refuses a mixed set.

    Duplicate claims are dropped by their *full* identity (see ``MARK_IDENTITY_FIELDS``): two
    marks that agree only on measure/beat/text/tempo are not duplicates -- one may carry the
    ``tempo_word`` that turns it into a real tempo, the other the ``gradual`` spanner, or they may
    sit on different parts.  Non-object entries are skipped (``validate_agent_facts`` reports
    them); this function never raises on them.
    """
    normalized_parts = [normalize_agent_facts(part) for part in parts]
    merged = {
        "producer": {"name": "agent-visual", "pages": []},
        "credits": [],
        "marks": [],
        "meters": [],
        "parts": [],
        "unresolved": [],
        "corrections": [],
    }
    pages: set[int] = set()
    numbering: dict | None = None
    numbering_offsets: set[int] = set()
    seen_credits: set[tuple] = set()
    seen_marks: set[tuple] = set()
    seen_parts: set[str] = set()
    seen_meters: set[tuple] = set()
    seen_corrections: set[tuple] = set()
    for part in normalized_parts:
        producer = part.get("producer") or {}
        if not isinstance(producer, dict):
            producer = {}
        for page in producer.get("pages") or []:
            if isinstance(page, int):
                pages.add(page)
        # ``numbering`` describes the whole score, so any page may declare it; the pages that do
        # must agree on the offset or every report label would be ambiguous.
        part_numbering = part.get("numbering")
        if isinstance(part_numbering, dict) and "printed_offset" in part_numbering:
            offset = part_numbering["printed_offset"]
            if not isinstance(offset, bool) and isinstance(offset, int):
                numbering_offsets.add(offset)
                if numbering is None:
                    numbering = dict(part_numbering)
        for credit in _section(part, "credits"):
            if not isinstance(credit, dict):
                continue
            key = (credit.get("type"), (credit.get("text") or "").strip())
            if key in seen_credits:
                continue
            seen_credits.add(key)
            merged["credits"].append(credit)
        for mark in _section(part, "marks"):
            if not isinstance(mark, dict):
                continue
            # ``needs_confirmation`` is draft review state, not a claim: a merged facts file must
            # not carry it (the inject pass would ignore it, but the file is also documentation).
            mark = {key: value for key, value in mark.items() if key != "needs_confirmation"}
            key = _claim_key(mark, MARK_IDENTITY_FIELDS)
            if key in seen_marks:
                continue
            seen_marks.add(key)
            merged["marks"].append(mark)
        for entry in _section(part, "meters"):
            if not isinstance(entry, dict):
                continue
            key = (entry.get("measure"), entry.get("beats"), entry.get("beat_type"))
            if key in seen_meters:
                continue
            seen_meters.add(key)
            merged["meters"].append(entry)
        for entry in _section(part, "parts"):
            if not isinstance(entry, dict):
                continue
            key = (entry.get("part") or "").strip()
            if not key or key in seen_parts:
                continue
            seen_parts.add(key)
            merged["parts"].append(entry)
        for correction in _section(part, "corrections"):
            if not isinstance(correction, dict):
                continue
            key = _correction_key(correction)
            if key in seen_corrections:
                continue
            seen_corrections.add(key)
            merged["corrections"].append(correction)
        merged["unresolved"].extend(
            item for item in _section(part, "unresolved") if isinstance(item, dict)
        )
    merged["producer"]["pages"] = sorted(pages)
    if len(numbering_offsets) > 1:
        raise ValueError(
            "agent facts disagree on numbering.printed_offset: "
            + ", ".join(str(offset) for offset in sorted(numbering_offsets))
        )
    if numbering is not None:
        merged["numbering"] = numbering
    for field in PRODUCER_HASH_FIELDS:
        value = _merged_producer_hash(normalized_parts, field)
        if value is not None:
            merged["producer"][field] = value
    return merged


def _merged_producer_hash(parts: list[dict], field: str) -> str | None:
    """Return the single ``producer.<field>`` value every declaring page shares.

    A missing hash on some page is not an error (an older page file may not record one); two
    different hashes are, because the merged facts would then describe two source documents.
    """
    declared: dict[str, list[str]] = {}
    for index, part in enumerate(parts):
        producer = part.get("producer")
        if not isinstance(producer, dict):
            continue
        value = producer.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        page_labels = [
            str(page) for page in producer.get("pages") or [] if isinstance(page, int)
        ]
        declared.setdefault(value, []).append("/".join(page_labels) or f"#{index + 1}")
    if len(declared) > 1:
        detail = "; ".join(
            f"pages {', '.join(labels)}: {value}" for value, labels in declared.items()
        )
        raise ValueError(f"agent facts disagree on producer.{field}: {detail}")
    return next(iter(declared), None)


def validate_agent_facts_bboxes(
    payload: dict,
    *,
    page_images: dict[int, Path] | None = None,
    detections: dict[int, list[dict]] | None = None,
    detection_image_sizes: dict[int, tuple[int, int]] | None = None,
    dpi: float | None = None,
) -> list[str]:
    """Warn when visual fact/correction bboxes point to blank space or miss detections.

    ``dpi`` is the page-image resolution a ``pdf-points`` bbox is converted with; ``None``
    reads it from each page image's pHYs metadata (150 when the image carries none).
    """
    from .bbox_probe import check_bbox_alignment

    if not page_images and not detections:
        return []
    items: list[tuple[str, dict]] = []
    for section in ("credits", "marks", "parts", "corrections"):
        for index, item in enumerate(payload.get(section) or []):
            if isinstance(item, dict):
                items.append((f"{section}[{index}]", item))
    return check_bbox_alignment(
        items,
        page_images=page_images,
        detections=detections,
        detection_image_sizes=detection_image_sizes,
        dpi=dpi,
    )
