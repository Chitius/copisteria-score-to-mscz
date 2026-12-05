"""Read the paths a saved delivery already declares.

``convert.py`` and ``review.py`` both write a ``delivery.json`` next to the score, and every probe
needs some subset of the same paths: the page images, the per-page OMR MusicXML, the merged score,
the source PDF, the detection caches.  Retyping them is where a caller picks the wrong directory
(``--pages-dir`` used to mean both the images and the per-page MusicXML) and where a run dies on a
path that was never checked.

The context is a plain lookup, not a guess: a value comes from the manifest when the manifest has
it, and otherwise from the standard artifact names a delivery directory holds.  A path that does
not exist is never returned.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .bbox_probe import discover_detection_paths, discover_page_images


@dataclass(frozen=True)
class DeliveryContext:
    """The paths one delivery directory can answer, all of them existing when not ``None``."""

    root: Path
    pdf: Path | None = None
    musicxml: Path | None = None
    mscz: Path | None = None
    report: Path | None = None
    page_xml_dir: Path | None = None
    images_dir: Path | None = None
    dets_dir: Path | None = None

    def describe(self) -> str:
        """One line per resolved path, for the note a command prints before it runs."""
        lines = [f"run: {self.root}"]
        for label, value in (
            ("score", self.musicxml),
            ("pdf", self.pdf),
            ("page xml", self.page_xml_dir),
            ("images", self.images_dir),
            ("detections", self.dets_dir),
            ("mscz", self.mscz),
            ("report", self.report),
        ):
            if value is not None:
                lines.append(f"  {label}: {value}")
        return "\n".join(lines)


def load_delivery_context(root: str | Path) -> DeliveryContext:
    """Resolve ``root`` (a delivery directory, with or without ``delivery.json``)."""
    base = Path(root).expanduser()
    if not base.is_dir():
        raise RuntimeError(f"delivery directory not found: {base}")
    manifest = _read_manifest(base / "delivery.json")
    artifacts = manifest.get("artifacts")
    artifacts = artifacts if isinstance(artifacts, dict) else {}
    page_sources = manifest.get("page_sources")
    page_sources = page_sources if isinstance(page_sources, dict) else {}

    pdf = _existing(_as_path(manifest.get("pdf")) or _source_pdf_path(manifest.get("source_pdf")))
    musicxml = _existing(_as_path(artifacts.get("musicxml"))) or _existing(base / "score.musicxml")
    mscz = _existing(_as_path(artifacts.get("mscz"))) or _existing(base / "score.mscz")
    report = (
        _existing(_as_path(artifacts.get("report")))
        or _existing(base / "review-report.json")
        or _existing(base / "report.json")
    )
    page_xml_dir = _existing(_as_path(page_sources.get("page_xml_dir"))) or _first_dir_with_musicxml(
        [
            _as_path(manifest.get("page_dir")),
            _as_path(artifacts.get("pages")),
            base / "pages",
            base / "work" / "copisteria",
        ]
    )
    # A review delivery records where its rasters and detection caches are; without that, a
    # directory of page PNGs and a directory of detections from another raster could be paired and
    # the barline cells would be read from boxes that do not line up.
    images_dir = _existing(_as_path(page_sources.get("images_dir"))) or _first_page_image_dir(
        [base / "work" / "pages", base / "pages", base / "images", base]
    )
    dets_dir = _existing(_as_path(page_sources.get("dets_dir"))) or _first_dets_dir(
        [base / "work" / "pages", images_dir, base / "pages"]
    )

    found = any(
        value is not None
        for value in (pdf, musicxml, mscz, report, page_xml_dir, images_dir, dets_dir)
    )
    if not manifest and not found:
        raise RuntimeError(
            f"not a delivery directory: {base} "
            "(expected delivery.json, score.musicxml or a pages/ work/ layout)"
        )
    return DeliveryContext(
        root=base,
        pdf=pdf,
        musicxml=musicxml,
        mscz=mscz,
        report=report,
        page_xml_dir=page_xml_dir,
        images_dir=images_dir,
        dets_dir=dets_dir,
    )


def _read_manifest(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"delivery.json is not valid JSON: {path}: {exc}") from exc
    return payload if isinstance(payload, dict) else {}


def _as_path(value) -> Path | None:
    if isinstance(value, str) and value.strip():
        return Path(value).expanduser()
    return None


def _source_pdf_path(source) -> Path | None:
    """``review.py`` writes ``source_pdf`` as ``{"path": ..., "sha256": ...}``."""
    if isinstance(source, dict):
        return _as_path(source.get("path"))
    return _as_path(source)


def _existing(path: Path | None) -> Path | None:
    return path if path is not None and path.exists() else None


def _first_dir_with_musicxml(candidates) -> Path | None:
    for candidate in candidates:
        if candidate is None or not candidate.is_dir():
            continue
        if any(candidate.glob("*.musicxml")):
            return candidate
    return None


def _first_page_image_dir(candidates) -> Path | None:
    for candidate in candidates:
        if candidate is None or not candidate.is_dir():
            continue
        if discover_page_images(candidate):
            return candidate
    return None


def _first_dets_dir(candidates) -> Path | None:
    for candidate in candidates:
        if candidate is None or not candidate.is_dir():
            continue
        if discover_detection_paths(candidate):
            return candidate
    return None
