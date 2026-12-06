"""Front-end loaders: turn page-level output into one score before the passes run.

copisteria writes one MusicXML per scanned page with per-page measure numbering and possibly a
page-local ``<divisions>`` resolution. Merging rescales all durations to one common divisions
(the LCM), renumbers measures globally, and leaves the structural passes to clean the join.
"""

from __future__ import annotations

import fractions
import math
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from .core.document import Document, parse_time_signature
from .core.page_order import page_number
from .core.page_order import page_sort_key as page_order_key


def page_coverage_errors(
    paths: list[str | Path], page_count: int, *, first_page: int = 1
) -> list[str]:
    """Return missing, duplicate and out-of-range OMR page files for the requested PDF range."""
    expected = set(range(first_page, first_page + page_count))
    found: dict[int, list[str]] = {}
    for path in paths:
        found.setdefault(page_number(path), []).append(Path(path).name)
    problems = []
    missing = sorted(expected - set(found))
    unexpected = sorted(set(found) - expected)
    duplicates = sorted(number for number, names in found.items() if len(names) > 1)
    if missing:
        problems.append(f"OMR page coverage is missing PDF page(s): {missing}")
    if unexpected:
        names = [name for number in unexpected for name in found[number]]
        problems.append(f"OMR page files are outside the requested PDF page range: {names}")
    if duplicates:
        problems.append(f"duplicate OMR MusicXML files for PDF page(s): {duplicates}")
    return problems


@dataclass
class MergedPages:
    document: Document
    pages: list[str] = field(default_factory=list)
    measure_counts: list[int] = field(default_factory=list)
    part_ids: list[str] = field(default_factory=list)
    omitted_parts: list[dict] = field(default_factory=list)

    def page_of_measure(self, measure_number: int) -> int:
        """1-based page for a global measure number (for page-level restoration passes)."""
        running = 0
        for page, count in enumerate(self.measure_counts, start=1):
            running += count
            if measure_number <= running:
                return page
        raise ValueError(f"measure {measure_number} is outside the merged score")


def _page_part_entries(
    page_root: ElementTree.Element, path: str | Path
) -> list[tuple[str, ElementTree.Element]]:
    parts = page_root.findall("part")
    if not parts:
        raise ValueError(f"{path}: page MusicXML has no <part>")
    entries: list[tuple[str, ElementTree.Element]] = []
    seen: set[str] = set()
    for index, part in enumerate(parts, start=1):
        part_id = part.get("id") or f"P{index}"
        if part_id in seen:
            raise ValueError(f"{path}: duplicate <part id={part_id!r}> in page MusicXML")
        seen.add(part_id)
        entries.append((part_id, part))
    return entries


def load_part_map(path: str | Path) -> tuple[list[str] | None, dict[int, list[str]]]:
    """Load an explicit page-to-roster mapping JSON file.

    Accepts either ``{"roster": ["P1", "P2"], "pages": {"1": ["P1", "P2"], "2": ["P2"]}}``
    or a bare ``{"1": ["P1", "P2"], "2": ["P2"]}`` object.
    """
    import json

    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("part-map JSON must be an object")
    roster = payload.get("roster")
    raw_pages = payload.get("pages") if "pages" in payload else payload
    if roster is not None:
        if not isinstance(roster, list) or not roster or not all(isinstance(p, str) and p.strip() for p in roster):
            raise ValueError("part-map roster must be a non-empty list of part IDs")
        roster = [p.strip() for p in roster]
    if not isinstance(raw_pages, dict):
        raise ValueError("part-map pages must be an object mapping 1-based page numbers to part ID lists")
    parsed: dict[int, list[str]] = {}
    for key, value in raw_pages.items():
        if key == "roster":
            continue
        try:
            page_idx = int(str(key).strip())
        except ValueError as exc:
            raise ValueError(f"part-map page key must be a positive integer, got {key!r}") from exc
        if page_idx < 1:
            raise ValueError(f"part-map page key must be >= 1, got {page_idx}")
        if not isinstance(value, list) or not value or not all(isinstance(p, str) and p.strip() for p in value):
            raise ValueError(f"part-map page {page_idx} must map to a non-empty list of part IDs")
        parsed[page_idx] = [p.strip() for p in value]
    return roster, parsed


def _part_staff_count(part_el: ElementTree.Element) -> int:
    for m in part_el.findall("measure"):
        st = m.findtext("attributes/staves")
        if st and st.strip().isdigit():
            return max(1, int(st.strip()))
    staves = {
        int(n.findtext("staff").strip())
        for n in part_el.findall(".//note")
        if n.findtext("staff") and n.findtext("staff").strip().isdigit()
    }
    return max(staves) if staves else 1


def _extract_measure_meters(measures: list[ElementTree.Element], default_meter: tuple[int, int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    cur = default_meter
    for m in measures:
        # ``parse_time_signature`` is also what ``Document.time_signature`` uses, so an additive
        # ``3+2`` metre reads the same in the rebuilt attributes and in the timeline.
        declared = parse_time_signature(m.find("attributes/time"))
        if declared is not None:
            cur = (int(round(declared[0])), int(round(declared[1])))
        out.append(cur)
    return out


def _make_omitted_measure(
    *,
    measure_number: int,
    divisions: int,
    meter: tuple[int, int],
    staff_count: int,
    declare_divisions: bool,
    declare_meter: bool,
) -> ElementTree.Element:
    """Synthesize a standard full-measure rest bar for an explicitly omitted resting part."""
    measure = ElementTree.Element("measure", {"number": str(measure_number)})
    if declare_divisions or declare_meter or (measure_number == 1 and staff_count > 1):
        attrs = ElementTree.SubElement(measure, "attributes")
        if declare_divisions:
            ElementTree.SubElement(attrs, "divisions").text = str(divisions)
        if declare_meter:
            time_el = ElementTree.SubElement(attrs, "time")
            ElementTree.SubElement(time_el, "beats").text = str(meter[0])
            ElementTree.SubElement(time_el, "beat-type").text = str(meter[1])
        if measure_number == 1 and staff_count > 1:
            ElementTree.SubElement(attrs, "staves").text = str(staff_count)

    bar_ticks = max(1, int(round(divisions * (meter[0] * 4.0 / meter[1]))))
    for staff_idx in range(1, staff_count + 1):
        if staff_idx > 1:
            backup = ElementTree.SubElement(measure, "backup")
            ElementTree.SubElement(backup, "duration").text = str(bar_ticks)
        note = ElementTree.SubElement(measure, "note")
        ElementTree.SubElement(note, "rest", {"measure": "yes"})
        ElementTree.SubElement(note, "duration").text = str(bar_ticks)
        voice_id = str(1 if staff_idx == 1 else (staff_idx - 1) * 4 + 1)
        ElementTree.SubElement(note, "voice").text = voice_id
        if staff_count > 1:
            ElementTree.SubElement(note, "staff").text = str(staff_idx)
    return measure


def merge_pages(
    paths: list[str | Path],
    *,
    minimum_divisions: int | None = None,
    page_part_map: dict[int, list[str]] | None = None,
    part_roster: list[str] | None = None,
) -> MergedPages:
    """Merge per-page MusicXML into one score at a single ``<divisions>``.

    ``minimum_divisions`` raises that resolution without changing any sounding value: every
    duration and offset is rescaled by the same integer factor, so the merged score carries the
    same music.  A caller needs it when the pages were written on a grid that cannot express a
    printed rhythm at all -- a quintuplet needs a resolution divisible by 5, an 11-tuplet one
    divisible by 11, and a page written at 48 can hold neither.

    Without ``page_part_map``, every page must carry the exact same part ID sequence as page 1
    (mismatches raise ``ValueError``; missing parts are never silently dropped or padded).  When
    an explicit ``page_part_map`` is supplied for scores that omit silent staves on subsequent
    pages, each present page part is mapped to its declared global part ID and explicitly omitted
    parts receive standard full-measure rests recorded in ``MergedPages.omitted_parts``.
    """
    if not paths:
        raise ValueError("merge_pages needs at least one page")
    roots = [ElementTree.parse(str(path)).getroot() for path in paths]
    first = roots[0]
    part_list = first.find("part-list")
    if part_list is None:
        raise ValueError("page MusicXML has no part-list")

    if page_part_map is None and part_roster is None:
        page_parts: list[list[tuple[str, ElementTree.Element]]] = []
        expected_part_ids: list[str] | None = None
        for path, page_root in zip(paths, roots):
            entries = _page_part_entries(page_root, path)
            part_ids = [part_id for part_id, _part in entries]
            if expected_part_ids is None:
                expected_part_ids = part_ids
            elif part_ids != expected_part_ids:
                # Part ids are staff positions, not identities: once a page carries fewer of them there
                # is nothing left to align on, and padding one here would put another part's music on
                # the wrong staff.  The message names the cause, not only the two lists.
                raise ValueError(
                    f"{path}: page parts {part_ids} do not match first page parts {expected_part_ids} "
                    f"({len(part_ids)} of {len(expected_part_ids)} staves); a staff with no detected "
                    "measure box and fewer than two confident notes/rests is dropped before the page "
                    "is written, so an empty staff can disappear from a page (scorepipe.omr_hooks "
                    "keeps it; do not pad a missing part here)"
                )
            counts = {part_id: len(part.findall("measure")) for part_id, part in entries}
            unique_counts = set(counts.values())
            if len(unique_counts) > 1:
                raise ValueError(
                    f"{path}: parts disagree on measure count ({counts}); cannot align page safely"
                )
            page_parts.append(entries)

        if expected_part_ids is None:
            # Reached when the first page carries no ``<part>`` at all: there is no part sequence to
            # align the other pages against, so the merge cannot invent one.
            raise ValueError(f"{first}: the first page declares no <part>; cannot merge page batch")
        divisions = _target_divisions(roots, minimum_divisions)
        root = ElementTree.Element("score-partwise", {"version": first.get("version") or "4.0"})
        root.append(ElementTree.fromstring(ElementTree.tostring(part_list)))
        merged_parts = {
            part_id: ElementTree.SubElement(root, "part", {"id": part_id})
            for part_id in expected_part_ids
        }

        measure_counts: list[int] = []
        running_number = 0
        for entries in page_parts:
            page_measure_count = len(entries[0][1].findall("measure"))
            for part_id, page_part in entries:
                measures = page_part.findall("measure")
                target_part = merged_parts[part_id]
                active = divisions
                emitted = False
                for local_index, measure in enumerate(measures, start=1):
                    declared = _declared_divisions(measure)
                    if declared is not None:
                        active = declared
                    copy = ElementTree.fromstring(ElementTree.tostring(measure))
                    factor = divisions / active
                    _rescale_measure(copy, factor)
                    # The merged stream has a single rescaled resolution, so the leading measure of
                    # the part declares it and any later declaration is rewritten to the same value
                    # (never appended after `<time>`, never invented for a bar that had none).
                    _set_divisions(copy, divisions, create=not emitted)
                    emitted = True
                    copy.set("number", str(running_number + local_index))
                    target_part.append(copy)
            running_number += page_measure_count
            measure_counts.append(page_measure_count)
        if running_number == 0:
            raise ValueError("pages contain no measures")
        return MergedPages(
            document=Document(root),
            pages=[str(path) for path in paths],
            measure_counts=measure_counts,
            part_ids=expected_part_ids,
        )

    # Explicit roster / page-to-part mapping path (supports pages that intentionally omit silent staves).
    explicit_map = dict(page_part_map or {})
    derived_roster: list[str] = list(part_roster) if part_roster else []
    if not derived_roster:
        for p_idx in sorted(explicit_map):
            for pid in explicit_map[p_idx]:
                if pid not in derived_roster:
                    derived_roster.append(pid)
    if not derived_roster:
        derived_roster = [pid for pid, _ in _page_part_entries(roots[0], paths[0])]
    if len(set(derived_roster)) != len(derived_roster):
        raise ValueError(f"duplicate part IDs in roster: {derived_roster}")
    roster_set = set(derived_roster)

    mapped_pages: list[dict[str, ElementTree.Element]] = []
    score_part_meta: dict[str, ElementTree.Element] = {}
    staff_counts: dict[str, int] = {}

    for page_idx, (path, page_root) in enumerate(zip(paths, roots), start=1):
        entries = _page_part_entries(page_root, path)
        local_ids = [pid for pid, _ in entries]
        if page_idx in explicit_map:
            target_ids = list(explicit_map[page_idx])
        elif local_ids == derived_roster:
            target_ids = list(local_ids)
        else:
            raise ValueError(
                f"{path}: page {page_idx} parts {local_ids} do not match roster {derived_roster} "
                "and no explicit entry was provided in page_part_map"
            )
        if len(target_ids) != len(entries):
            raise ValueError(
                f"{path}: page {page_idx} part map {target_ids} has {len(target_ids)} ID(s) "
                f"but page MusicXML has {len(entries)} <part>(s)"
            )
        if len(set(target_ids)) != len(target_ids):
            raise ValueError(f"{path}: page {page_idx} part map has duplicate global IDs: {target_ids}")
        unknown = [pid for pid in target_ids if pid not in roster_set]
        if unknown:
            raise ValueError(f"{path}: page {page_idx} part map names unknown part(s) {unknown} not in roster {derived_roster}")

        counts = {pid: len(part.findall("measure")) for pid, part in entries}
        if len(set(counts.values())) > 1:
            raise ValueError(f"{path}: parts disagree on measure count ({counts}); cannot align page safely")

        page_pl = page_root.find("part-list")
        local_meta = {
            sp.get("id"): sp
            for sp in (page_pl.findall("score-part") if page_pl is not None else [])
            if sp.get("id")
        }
        page_mapping: dict[str, ElementTree.Element] = {}
        for (local_pid, part_el), global_pid in zip(entries, target_ids):
            page_mapping[global_pid] = part_el
            staff_counts[global_pid] = max(staff_counts.get(global_pid, 1), _part_staff_count(part_el))
            if global_pid not in score_part_meta and local_pid in local_meta:
                sp_copy = ElementTree.fromstring(ElementTree.tostring(local_meta[local_pid]))
                sp_copy.set("id", global_pid)
                score_part_meta[global_pid] = sp_copy
        mapped_pages.append(page_mapping)

    divisions = _target_divisions(roots, minimum_divisions)
    root = ElementTree.Element("score-partwise", {"version": first.get("version") or "4.0"})
    merged_pl = ElementTree.SubElement(root, "part-list")
    for global_pid in derived_roster:
        if global_pid in score_part_meta:
            merged_pl.append(score_part_meta[global_pid])
        else:
            sp = ElementTree.SubElement(merged_pl, "score-part", {"id": global_pid})
            ElementTree.SubElement(sp, "part-name").text = global_pid

    merged_parts = {
        pid: ElementTree.SubElement(root, "part", {"id": pid})
        for pid in derived_roster
    }
    emitted_by_part = {pid: False for pid in derived_roster}
    meter_by_part: dict[str, tuple[int, int] | None] = {pid: None for pid in derived_roster}
    global_meter: tuple[int, int] = (4, 4)
    measure_counts = []
    omitted_parts: list[dict] = []
    running_number = 0

    for page_idx, page_mapping in enumerate(mapped_pages, start=1):
        ref_part = next(iter(page_mapping.values()))
        ref_measures = ref_part.findall("measure")
        page_measure_count = len(ref_measures)
        page_meters = _extract_measure_meters(ref_measures, global_meter)
        if page_meters:
            global_meter = page_meters[-1]

        for global_pid in derived_roster:
            target_part = merged_parts[global_pid]
            if global_pid in page_mapping:
                measures = page_mapping[global_pid].findall("measure")
                active = divisions
                for local_index, measure in enumerate(measures, start=1):
                    declared = _declared_divisions(measure)
                    if declared is not None:
                        active = declared
                    copy = ElementTree.fromstring(ElementTree.tostring(measure))
                    factor = divisions / active
                    _rescale_measure(copy, factor)
                    _set_divisions(copy, divisions, create=not emitted_by_part[global_pid])
                    emitted_by_part[global_pid] = True
                    copy.set("number", str(running_number + local_index))
                    target_part.append(copy)
                    meter_by_part[global_pid] = page_meters[local_index - 1]
            else:
                st_count = staff_counts.get(global_pid, 1)
                for local_index in range(1, page_measure_count + 1):
                    m_num = running_number + local_index
                    bar_meter = page_meters[local_index - 1]
                    need_div = not emitted_by_part[global_pid]
                    need_meter = meter_by_part[global_pid] != bar_meter
                    rest_bar = _make_omitted_measure(
                        measure_number=m_num,
                        divisions=divisions,
                        meter=bar_meter,
                        staff_count=st_count,
                        declare_divisions=need_div,
                        declare_meter=need_meter,
                    )
                    emitted_by_part[global_pid] = True
                    meter_by_part[global_pid] = bar_meter
                    target_part.append(rest_bar)
                if page_measure_count > 0:
                    omitted_parts.append(
                        {
                            "page": page_idx,
                            "part": global_pid,
                            "start_measure": running_number + 1,
                            "end_measure": running_number + page_measure_count,
                            "measures": page_measure_count,
                        }
                    )

        running_number += page_measure_count
        measure_counts.append(page_measure_count)

    if running_number == 0:
        raise ValueError("pages contain no measures")
    return MergedPages(
        document=Document(root),
        pages=[str(path) for path in paths],
        measure_counts=measure_counts,
        part_ids=derived_roster,
        omitted_parts=omitted_parts,
    )


def _target_divisions(
    roots: list[ElementTree.Element], minimum: int | None = None
) -> int:
    """One resolution that every page can be rescaled to, raised to at least ``minimum``."""
    values: set[int] = set()
    for root in roots:
        for part in root.findall("part"):
            active = None
            for measure in part.findall("measure"):
                declared = _declared_divisions(measure)
                if declared is not None:
                    active = declared
                if active is not None:
                    values.add(active)
    if minimum is not None:
        if minimum <= 0:
            raise ValueError(f"minimum_divisions must be positive, got {minimum!r}")
        values.add(int(minimum))
    if not values:
        return 4
    target = 1
    for value in sorted(values):
        target = math.lcm(target, value)
    return target


def _declared_divisions(measure) -> int | None:
    text = measure.findtext("attributes/divisions")
    if text is None:
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value > 0 else None


#: Written note value -> beats, for the ratio-versus-grid check (``<type>`` text).
_NOTE_TYPE_BEATS = {
    "maxima": 32,
    "long": 16,
    "breve": 8,
    "whole": 4,
    "half": 2,
    "quarter": 1,
    "eighth": fractions.Fraction(1, 2),
    "16th": fractions.Fraction(1, 4),
    "32nd": fractions.Fraction(1, 8),
    "64th": fractions.Fraction(1, 16),
    "128th": fractions.Fraction(1, 32),
    "256th": fractions.Fraction(1, 64),
}


def _nominal_beats(note) -> fractions.Fraction | None:
    """The written length of one note from ``<type>`` and its dots, or ``None`` if unreadable."""
    text = (note.findtext("type") or "").strip().lower()
    base = _NOTE_TYPE_BEATS.get(text)
    if base is None:
        return None
    dots = len(note.findall("dot"))
    multiplier = fractions.Fraction(2) - fractions.Fraction(1, 2**dots)
    return fractions.Fraction(base) * multiplier


def tuplet_grid_warnings(
    paths: list[str | Path],
    divisions: int,
    measure_counts: list[int] | None = None,
) -> list[str]:
    """Report tuplets the merged grid cannot hold, and tuplets the reader wrote inconsistently.

    Two different defects share one symptom (a bar whose written durations do not add up):

    * **the grid is too coarse** -- a 5:4 group of 32nds needs ``divisions`` divisible by 5, and a
      1/48 grid has no integer tick for it (``6 * 4 / 5 = 4.8``).  ``--divisions`` fixes this, so
      the message names the grid that holds every ratio on the page (``divisions * lcm(actual)``).
    * **the reading is not self-consistent** -- the reader's own ``<duration>`` for a tuplet note
      is not an integer number of sounding ticks on the page's own grid, while its ``<type>``
      says it should be.  No ``--divisions`` value can fix that; the bar needs a correction,
      and this warning is often the only signal that the reader, not the grid, is wrong.

    ``measure_counts`` (the merged page lengths) lets the message name the delivered measure
    instead of the page-local one.  Both messages are advisory: nothing here edits the score.
    """
    if divisions <= 0:
        return []
    messages: list[str] = []
    offset = 0
    for page_index, path in enumerate(paths, start=1):
        try:
            root = ElementTree.parse(str(path)).getroot()
        except (OSError, ElementTree.ParseError):
            offset += measure_counts[page_index - 1] if measure_counts else 0
            continue
        coarse: list[tuple[int, int]] = []
        inconsistent: list[tuple[int, int]] = []
        first_coarse: str | None = None
        first_inconsistent: str | None = None
        for part in root.findall("part"):
            active: int | None = None
            for position, measure in enumerate(part.findall("measure"), start=1):
                declared = _declared_divisions(measure)
                if declared is not None:
                    active = declared
                if active is None:
                    continue
                factor = fractions.Fraction(divisions, active)
                for note in measure.findall("note"):
                    modification = note.find("time-modification")
                    if modification is None:
                        continue
                    actual = _positive_int(modification.findtext("actual-notes"))
                    normal = _positive_int(modification.findtext("normal-notes"))
                    if actual is None or normal is None:
                        continue
                    ratio = (actual, normal)
                    beats = _nominal_beats(note)
                    if beats is not None:
                        nominal = beats * divisions
                        if (nominal * normal / actual).denominator != 1:
                            if ratio not in coarse:
                                coarse.append(ratio)
                            first_coarse = first_coarse or _delivered_measure(measure, position, offset)
                            continue
                    # Nominal value fits: any remaining mismatch is the reader's own arithmetic.
                    duration = _positive_int(note.findtext("duration"))
                    if duration is None:
                        continue
                    if (duration * factor * normal / actual).denominator != 1:
                        if ratio not in inconsistent:
                            inconsistent.append(ratio)
                        first_inconsistent = first_inconsistent or _delivered_measure(
                            measure, position, offset
                        )
        if coarse:
            actuals = sorted({actual for actual, _normal in coarse})
            suggested = divisions
            for actual in actuals:
                suggested = suggested * actual // math.gcd(suggested, actual)
            label = ", ".join(f"{actual}:{normal}" for actual, normal in sorted(coarse))
            messages.append(
                f"page {page_index} measure {first_coarse or '?'}: {label} tuplets need a grid "
                f"divisible by {actuals[-1]}; the merged {divisions}-division grid cannot hold "
                f"them -- rerun with --divisions {suggested}"
            )
        if inconsistent:
            label = ", ".join(f"{actual}:{normal}" for actual, normal in sorted(inconsistent))
            messages.append(
                f"page {page_index} measure {first_inconsistent or '?'}: the OMR reading's {label} "
                f"tuplet durations do not add up on the page's own grid; no --divisions value "
                f"fixes that -- this bar needs a correction"
            )
        offset += measure_counts[page_index - 1] if measure_counts else 0
    return messages


def _delivered_measure(measure, position: int, offset: int) -> str:
    """The delivered (global) measure number of one page measure, printed first."""
    number = (measure.get("number") or "").strip()
    if number.isdigit() and offset == 0:
        return number
    if offset:
        return str(offset + position)
    return number or str(position)


def _positive_int(text) -> int | None:
    try:
        value = int(str(text).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def merged_divisions(document: Document) -> int:
    """The ``<divisions>`` a merged document declares, or ``0`` when it declares none.

    ``merge_pages`` writes one declaration per part, in the first measure's ``<attributes>``, so
    the first element found is the grid every page was rescaled to.
    """
    node = document.root.find(".//divisions")
    if node is None:
        return 0
    return _positive_int(node.text) or 0


def _rescale_measure(measure, factor: float) -> None:
    if abs(factor - 1.0) < 1e-9:
        return
    for duration in measure.iter("duration"):
        if duration.text:
            duration.text = str(int(round(int(duration.text) * factor)))
    for offset in measure.iter("offset"):
        if offset.text:
            offset.text = str(int(round(int(offset.text) * factor)))


def _set_divisions(measure, divisions: int, *, create: bool = False) -> None:
    """Write ``<divisions>`` where MusicXML allows it: **first** child of ``<attributes>``.

    The XSD orders the ``attributes`` children as ``divisions``, ``key``, ``time``, ``staves``,
    ``part-symbol``, ``instruments``, ``clef``, ... -- appending ``<divisions>`` after ``<time>``
    produces a document MuseScore only parses by grace.  ``create`` asks for a missing
    ``<divisions>``/``<attributes>`` to be made, which only the part's leading measure needs; a
    later bar that declares nothing is left alone and keeps inheriting the value.
    """
    attributes = measure.find("attributes")
    if attributes is None:
        if not create:
            return
        attributes = ElementTree.Element("attributes")
        measure.insert(0, attributes)
    element = attributes.find("divisions")
    if element is None:
        if not create:
            return
        element = ElementTree.Element("divisions")
        attributes.insert(0, element)
    elif list(attributes).index(element) != 0:
        attributes.remove(element)
        attributes.insert(0, element)
    element.text = str(divisions)


def load_pages(
    directory: str | Path,
    pattern: str = "*.musicxml",
    *,
    minimum_divisions: int | None = None,
    page_part_map: dict[int, list[str]] | None = None,
    part_roster: list[str] | None = None,
) -> MergedPages:
    paths = sorted(Path(directory).glob(pattern), key=page_sort_key)
    return merge_pages(
        paths,
        minimum_divisions=minimum_divisions,
        page_part_map=page_part_map,
        part_roster=part_roster,
    )


#: Numeric page order, never plain ``sorted()``.  A converter names its pages
#: ``score_p1.musicxml`` .. ``score_p10.musicxml`` (no zero padding is guaranteed), the same trap as
#: MuseScore's ``-1.svg`` .. ``-10.svg`` (AGENTS.md).  The rule itself lives in
#: :func:`scorepipe.core.page_order.page_sort_key`; this is the loader's long-standing name for it,
#: re-exported so callers (``review_excerpt``, the loader's tests) keep importing from here.
page_sort_key = page_order_key


#: The private spelling the loader's own tests and callers used before it became shared.
_page_sort_key = page_sort_key
