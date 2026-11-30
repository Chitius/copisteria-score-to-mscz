"""Read-only MusicXML page/range excerpts with inherited attributes and source SHA-256 checks."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Sequence
from xml.etree import ElementTree

from .core.document import Document
from .loader import page_sort_key


def sha256_file(path: str | Path) -> str:
    """Return lowercase hex SHA-256 digest of ``path``."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def page_measure_ranges(pages_dir: str | Path, pattern: str = "*.musicxml") -> list[dict]:
    """Compute 1-based inclusive global measure ranges per page MusicXML in ``pages_dir``.

    The page files are ordered by their **page number**, exactly as :func:`scorepipe.loader.
    load_pages` merges them (AGENTS.md "MuseScore 多页导出排序"): a plain ``sorted()`` puts
    ``score_p10`` between ``score_p1`` and ``score_p2``, so the excerpt ranges would point at the
    wrong pages of the merged score.
    """
    root = Path(pages_dir)
    if not root.is_dir():
        raise ValueError(f"pages directory not found: {root}")
    paths = sorted(root.glob(pattern), key=page_sort_key)
    if not paths:
        raise ValueError(f"no page MusicXML files matching {pattern!r} in {root}")
    ranges: list[dict] = []
    running = 1
    for page_index, path in enumerate(paths, start=1):
        xml_root = ElementTree.parse(str(path)).getroot()
        part = xml_root.find("part")
        if part is None:
            raise ValueError(f"{path}: page MusicXML has no <part>")
        count = len(part.findall("measure"))
        start = running
        end = running + count - 1 if count > 0 else running - 1
        ranges.append(
            {
                "page": page_index,
                "start_measure": start,
                "end_measure": end,
                "measure_count": count,
                "file": path.name,
            }
        )
        running += count
    return ranges


def inherited_attributes_at(
    doc: Document, part: ElementTree.Element, start_measure: int
) -> dict:
    """Collect effective ``divisions``, ``key``, ``time``, ``staves``, and ``clefs`` before ``start_measure``."""
    measures = doc.part_measures(part)
    if start_measure < 1 or start_measure > len(measures):
        raise ValueError(f"start_measure {start_measure} out of range 1..{len(measures)}")

    divisions_val: int | float = int(round(doc.divisions(part)))
    staves_val: int = doc.staff_count(part)
    key_info: dict | None = None
    time_info: dict | None = None
    clefs_by_staff: dict[str, dict] = {}

    for measure in measures[: max(0, start_measure - 1)]:
        for attributes in measure.findall("attributes"):
            div_text = attributes.findtext("divisions")
            if div_text is not None:
                try:
                    parsed = int(float(div_text.strip()))
                    if parsed > 0:
                        divisions_val = parsed
                except ValueError:
                    pass
            staves_text = attributes.findtext("staves")
            if staves_text is not None and staves_text.strip().isdigit():
                staves_val = int(staves_text.strip())
            key_el = attributes.find("key")
            if key_el is not None:
                fifths = key_el.findtext("fifths")
                if fifths is not None:
                    key_info = {
                        "fifths": fifths.strip(),
                        "mode": (key_el.findtext("mode") or "").strip() or None,
                    }
            time_el = attributes.find("time")
            if time_el is not None:
                beats = time_el.findtext("beats")
                beat_type = time_el.findtext("beat-type")
                if beats is not None and beat_type is not None:
                    time_info = {
                        "beats": beats.strip(),
                        "beat_type": beat_type.strip(),
                        "symbol": time_el.get("symbol"),
                    }
            for clef_el in attributes.findall("clef"):
                number = (clef_el.get("number") or "1").strip() or "1"
                sign = (clef_el.findtext("sign") or "").strip()
                if not sign:
                    continue
                line = (clef_el.findtext("line") or "").strip() or None
                octave_change = (clef_el.findtext("clef-octave-change") or "").strip() or None
                clefs_by_staff[number] = {
                    "number": number,
                    "sign": sign,
                    "line": line,
                    "clef_octave_change": octave_change,
                }

    clefs = [
        clefs_by_staff[k]
        for k in sorted(clefs_by_staff, key=lambda s: (int(s) if s.isdigit() else 999, s))
    ]
    return {
        "before_measure": start_measure,
        "divisions": divisions_val,
        "staves": staves_val,
        "key": key_info,
        "time": time_info,
        "clefs": clefs,
    }


def _describe_direction(direction: ElementTree.Element) -> list[str]:
    items: list[str] = []
    for dt in direction.findall("direction-type"):
        for child in dt:
            tag = child.tag
            if tag == "words":
                txt = (child.text or "").strip()
                if txt:
                    items.append(f"words:{txt}")
            elif tag == "rehearsal":
                txt = (child.text or "").strip()
                if txt:
                    items.append(f"rehearsal:{txt}")
            elif tag == "dynamics":
                marks = [sub.tag for sub in child]
                if marks:
                    items.append("dynamics:" + ",".join(marks))
            elif tag == "wedge":
                items.append(f"wedge:{child.get('type') or ''}")
            elif tag == "pedal":
                items.append(f"pedal:{child.get('type') or ''}")
            elif tag == "octave-shift":
                items.append(f"octave-shift:{child.get('type') or ''}:{child.get('size') or '8'}")
            elif tag == "dashes":
                items.append(f"dashes:{child.get('type') or ''}")
            elif tag == "metronome":
                unit = (child.findtext("beat-unit") or "").strip()
                pm = (child.findtext("per-minute") or "").strip()
                items.append(f"metronome:{unit}={pm}")
    # ``<sound>`` is a sibling of ``<direction-type>``, not a child: inside the loop above it was
    # reported once per ``direction-type`` (a double ``tempo:`` for words+dashes) and never for a
    # direction that carries only ``<sound tempo>``.
    sound = direction.find("sound")
    if sound is not None and sound.get("tempo"):
        items.append(f"tempo:{sound.get('tempo')}")
    return items


def summarize_measure(
    measure: ElementTree.Element, divisions: float, meter: tuple[float, float]
) -> dict:
    """Return a compact read-only summary of one measure's voices, notes, tuplets, and directions."""
    voices: set[str] = set()
    note_count = 0
    rest_count = 0
    has_tuplet = False
    directions: list[str] = []
    clefs: list[str] = []

    for child in measure:
        if child.tag == "note":
            staff = (child.findtext("staff") or "1").strip()
            voice = (child.findtext("voice") or "1").strip()
            voices.add(f"s{staff}v{voice}")
            if child.find("rest") is not None:
                rest_count += 1
            else:
                note_count += 1
            if child.find("time-modification") is not None or child.find("notations/tuplet") is not None:
                has_tuplet = True
        elif child.tag == "direction":
            directions.extend(_describe_direction(child))
        elif child.tag == "attributes":
            for clef_el in child.findall("clef"):
                num = (clef_el.get("number") or "1").strip()
                sign = (clef_el.findtext("sign") or "").strip()
                if sign:
                    clefs.append(f"s{num}:{sign}{clef_el.findtext('line') or ''}")

    beats_num = int(meter[0]) if float(meter[0]).is_integer() else meter[0]
    beat_type_num = int(meter[1]) if float(meter[1]).is_integer() else meter[1]
    return {
        "number": measure.get("number") or "",
        "meter": f"{beats_num}/{beat_type_num}",
        "divisions": int(divisions) if float(divisions).is_integer() else divisions,
        "voices": sorted(voices),
        "note_count": note_count,
        "rest_count": rest_count,
        "has_tuplet": has_tuplet,
        "directions": directions,
        "clefs": clefs,
    }


def render_review_xml(excerpt: dict, measure_elements: Sequence[ElementTree.Element]) -> str:
    """Render a ``<review>`` XML excerpt string with ``<inherited-attributes>`` and ``<measure-range>``."""
    attrs = {
        "version": "1",
        "part": str(excerpt["part"]),
        "start-measure": str(excerpt["start_measure"]),
        "end-measure": str(excerpt["end_measure"]),
    }
    if excerpt.get("page") is not None:
        attrs["page"] = str(excerpt["page"])
    attrs["musicxml-sha256"] = str(excerpt["musicxml_sha256"])
    if excerpt.get("source_pdf_sha256"):
        attrs["source-pdf-sha256"] = str(excerpt["source_pdf_sha256"])

    root = ElementTree.Element("review", attrs)

    sources = ElementTree.SubElement(root, "sources")
    ElementTree.SubElement(
        sources,
        "musicxml",
        {
            "path": str(excerpt["musicxml_path"]),
            "sha256": str(excerpt["musicxml_sha256"]),
            "total-measures": str(excerpt["total_measures"]),
        },
    )
    if excerpt.get("source_pdf_sha256"):
        ElementTree.SubElement(
            sources,
            "source-pdf",
            {
                "path": str(excerpt.get("source_pdf_path") or ""),
                "sha256": str(excerpt["source_pdf_sha256"]),
            },
        )

    inh = excerpt["inherited_attributes"]
    inh_el = ElementTree.SubElement(
        root,
        "inherited-attributes",
        {"before-measure": str(inh["before_measure"])},
    )
    ElementTree.SubElement(inh_el, "divisions").text = str(inh["divisions"])
    if inh.get("key") is not None:
        key_el = ElementTree.SubElement(inh_el, "key")
        ElementTree.SubElement(key_el, "fifths").text = str(inh["key"]["fifths"])
        if inh["key"].get("mode"):
            ElementTree.SubElement(key_el, "mode").text = str(inh["key"]["mode"])
    if inh.get("time") is not None:
        time_attrs = {}
        if inh["time"].get("symbol"):
            time_attrs["symbol"] = str(inh["time"]["symbol"])
        time_el = ElementTree.SubElement(inh_el, "time", time_attrs)
        ElementTree.SubElement(time_el, "beats").text = str(inh["time"]["beats"])
        ElementTree.SubElement(time_el, "beat-type").text = str(inh["time"]["beat_type"])
    ElementTree.SubElement(inh_el, "staves").text = str(inh["staves"])
    for clef in inh.get("clefs") or []:
        clef_el = ElementTree.SubElement(inh_el, "clef", {"number": str(clef["number"])})
        ElementTree.SubElement(clef_el, "sign").text = str(clef["sign"])
        if clef.get("line"):
            ElementTree.SubElement(clef_el, "line").text = str(clef["line"])
        if clef.get("clef_octave_change"):
            ElementTree.SubElement(clef_el, "clef-octave-change").text = str(
                clef["clef_octave_change"]
            )

    range_el = ElementTree.SubElement(
        root,
        "measure-range",
        {
            "start": str(excerpt["start_measure"]),
            "end": str(excerpt["end_measure"]),
            "count": str(len(measure_elements)),
        },
    )
    for measure in measure_elements:
        range_el.append(copy.deepcopy(measure))

    ElementTree.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(
        root, encoding="unicode"
    ) + "\n"


def extract_review_excerpt(
    musicxml_path: str | Path,
    *,
    start_measure: int,
    end_measure: int,
    page: int | None = None,
    part_id: str | None = None,
    source_pdf: str | Path | None = None,
) -> dict:
    """Extract a read-only ``<review>`` excerpt for measures ``start_measure..end_measure``."""
    xml_path = Path(musicxml_path)
    doc = Document.load(xml_path)
    part = doc.part_by_id(part_id)
    resolved_part_id = part.get("id") or "P1"
    measures = doc.part_measures(part)
    total = len(measures)
    if start_measure < 1 or end_measure < start_measure or end_measure > total:
        raise ValueError(
            f"measure range {start_measure}..{end_measure} out of bounds for {resolved_part_id} (1..{total})"
        )

    musicxml_sha = sha256_file(xml_path)
    pdf_sha: str | None = None
    pdf_name: str | None = None
    if source_pdf is not None:
        pdf_path = Path(source_pdf)
        if not pdf_path.is_file():
            raise FileNotFoundError(f"source PDF not found: {pdf_path}")
        pdf_sha = sha256_file(pdf_path)
        pdf_name = pdf_path.name

    inherited = inherited_attributes_at(doc, part, start_measure)
    selected = measures[start_measure - 1 : end_measure]
    summaries = [
        summarize_measure(
            measure,
            doc.effective_divisions(measure, part),
            doc.effective_time_signature(measure, part),
        )
        for measure in selected
    ]

    excerpt = {
        "part": resolved_part_id,
        "page": page,
        "start_measure": start_measure,
        "end_measure": end_measure,
        "total_measures": total,
        "musicxml_path": xml_path.name,
        "musicxml_sha256": musicxml_sha,
        "source_pdf_path": pdf_name,
        "source_pdf_sha256": pdf_sha,
        "inherited_attributes": inherited,
        "measures_summary": summaries,
    }
    excerpt["xml"] = render_review_xml(excerpt, selected)
    return excerpt


def check_source_hashes(
    payload: dict,
    *,
    pdf_sha256: str | None = None,
    musicxml_sha256: str | None = None,
) -> list[str]:
    """Verify optional declared ``source_pdf_sha256`` / ``musicxml_sha256`` against actual digests."""
    if not isinstance(payload, dict):
        return []
    producer = payload.get("producer") if isinstance(payload.get("producer"), dict) else {}
    mismatches: list[str] = []

    declared_pdf = (
        payload.get("source_pdf_sha256")
        or payload.get("pdf_sha256")
        or producer.get("pdf_sha256")
    )
    if (
        pdf_sha256
        and isinstance(declared_pdf, str)
        and declared_pdf.strip()
        and declared_pdf.strip().lower() != pdf_sha256.strip().lower()
    ):
        mismatches.append(
            f"source_pdf_sha256 mismatch: declared {declared_pdf.strip()[:12]}..., actual {pdf_sha256[:12]}..."
        )

    declared_xml = payload.get("musicxml_sha256") or producer.get("musicxml_sha256")
    if (
        musicxml_sha256
        and isinstance(declared_xml, str)
        and declared_xml.strip()
        and declared_xml.strip().lower() != musicxml_sha256.strip().lower()
    ):
        mismatches.append(
            f"musicxml_sha256 mismatch: declared {declared_xml.strip()[:12]}..., actual {musicxml_sha256[:12]}..."
        )
    return mismatches
