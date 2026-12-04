"""Front-end loaders: turn page-level output into one score before the passes run.

copisteria writes one MusicXML per scanned page with per-page measure numbering and possibly a
page-local ``<divisions>`` resolution. Merging rescales all durations to one common divisions
(the LCM), renumbers measures globally, and leaves the structural passes to clean the join.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from .core.document import Document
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


def merge_pages(paths: list[str | Path], *, minimum_divisions: int | None = None) -> MergedPages:
    """Merge per-page MusicXML into one score at a single ``<divisions>``.

    ``minimum_divisions`` raises that resolution without changing any sounding value: every
    duration and offset is rescaled by the same integer factor, so the merged score carries the
    same music.  A caller needs it when the pages were written on a grid that cannot express a
    printed rhythm at all -- a quintuplet needs a resolution divisible by 5, an 11-tuplet one
    divisible by 11, and a page written at 48 can hold neither.
    """
    if not paths:
        raise ValueError("merge_pages needs at least one page")
    roots = [ElementTree.parse(str(path)).getroot() for path in paths]
    first = roots[0]
    part_list = first.find("part-list")
    if part_list is None:
        raise ValueError("page MusicXML has no part-list")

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

    assert expected_part_ids is not None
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
) -> MergedPages:
    paths = sorted(Path(directory).glob(pattern), key=page_sort_key)
    return merge_pages(paths, minimum_divisions=minimum_divisions)


#: Numeric page order, never plain ``sorted()``.  A converter names its pages
#: ``score_p1.musicxml`` .. ``score_p10.musicxml`` (no zero padding is guaranteed), the same trap as
#: MuseScore's ``-1.svg`` .. ``-10.svg`` (AGENTS.md).  The rule itself lives in
#: :func:`scorepipe.core.page_order.page_sort_key`; this is the loader's long-standing name for it,
#: re-exported so callers (``review_excerpt``, the loader's tests) keep importing from here.
page_sort_key = page_order_key


#: The private spelling the loader's own tests and callers used before it became shared.
_page_sort_key = page_sort_key
