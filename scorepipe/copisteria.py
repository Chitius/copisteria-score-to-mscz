"""Built-in adapter for running upstream ``copisteria`` per page on a PDF.

Replaces the legacy external ``copisteria-to-musicxml/scripts/convert.py`` wrapper so this
repository only depends on upstream ``kobimusic/copisteria``, poppler, and Pillow:

1. Extract each PDF page into ``<work>/pages/<stem>_pNN.png`` (using ``pdfimages`` when a page
   holds a single embedded scan, otherwise ``pdftoppm`` at 300 dpi, applying PDF ``/Rotate``).
   A page whose physical size would rasterise past :data:`MAX_LONG_SIDE` /
   :data:`MAX_PAGE_PIXELS` is rendered at a capped dpi instead: some exports are a 5x-A4 page
   (2976x4209 pt) whose embedded scan is 217 MP, which Pillow refuses to open and which the
   OMR reader does not need.
2. Run ``python -m copisteria.pipeline`` over those PNGs with ``cwd=<copisteria_repo>`` so
   per-page ``.musicxml``, ``.reading.json`` and ``.html`` land in ``<work>/copisteria/`` and
   cached ``.dets_*.json`` detections stay beside the page images in ``<work>/pages/``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

from .core.process import (
    ENV_PROBE_TIMEOUT,
    OMR_TIMEOUT,
    PDFINFO_TIMEOUT,
    POPPLER_TIMEOUT,
    ascii_safe_path,
    run_tool,
)

RENDER_DPI = 300
#: Long-side ceiling for an extracted page: 4200 px is A4 at ~360 dpi, so an A4 page keeps the
#: requested dpi and an oversized page is rendered smaller instead of exploding into pixels.
MAX_LONG_SIDE = 4200
#: Hard pixel ceiling for the raster handed to Pillow/OpenCV (A4 at 300 dpi is 8.7 MP).
MAX_PAGE_PIXELS = 40_000_000

_PDFINFO_PAGES = re.compile(r"^Pages:\s+(\d+)", re.MULTILINE)
_PDFINFO_SIZE = re.compile(r"^Page\s+(\d+)\s+size:\s+([\d.]+)\s+x\s+([\d.]+)\s+pts", re.MULTILINE)
_PDFINFO_ROTATION = re.compile(r"^Page\s+(\d+)\s+rot:\s+(-?\d+)", re.MULTILINE)


def _pdfinfo(
    pdf: Path, first: int | None = None, last: int | None = None
) -> subprocess.CompletedProcess | None:
    """One ``pdfinfo`` run; ``None`` when the binary is missing.

    ``pdfinfo -f N -l M`` prints ``Pages: <total>`` *and* one ``size``/``rot`` line per page, so
    a single call answers "how many pages", "how big is each one" and "is each one rotated".
    The same command used to be run three times per extraction -- twice with an identical argv.
    """
    binary = shutil.which("pdfinfo")
    if not binary:
        return None
    args = [binary]
    if first is not None and last is not None:
        args.extend(["-f", str(first), "-l", str(last)])
    with ascii_safe_path(pdf) as safe_pdf:
        args.append(str(safe_pdf))
        return run_tool(args, timeout=PDFINFO_TIMEOUT, what="pdfinfo")


def pdf_page_layout(
    pdf: Path, first: int, last: int
) -> tuple[dict[int, int], dict[int, tuple[float, float]]]:
    """Per-page rotation and PDF-point size in **one** ``pdfinfo`` call.

    Empty maps when ``pdfinfo`` is missing or fails: page rotation and size are hints for the
    raster, never a reason to abort an extraction.
    """
    completed = _pdfinfo(pdf, first, last)
    if completed is None or completed.returncode != 0:
        return {}, {}
    rotations = {
        int(number): int(angle) % 360
        for number, angle in _PDFINFO_ROTATION.findall(completed.stdout)
    }
    sizes = {
        int(number): (float(width), float(height))
        for number, width, height in _PDFINFO_SIZE.findall(completed.stdout)
    }
    return rotations, sizes


def pdf_page_count(pdf: Path) -> int:
    completed = _pdfinfo(pdf)
    if completed is None:
        raise RuntimeError("pdfinfo not found; install poppler to extract pages from a PDF")
    if completed.returncode != 0:
        raise RuntimeError(
            f"pdfinfo failed ({completed.returncode}): {(completed.stderr or '').strip()[:300]}"
        )
    match = _PDFINFO_PAGES.search(completed.stdout)
    if not match:
        raise RuntimeError(f"could not read page count from pdfinfo output for {pdf}")
    return int(match.group(1))


def pdf_page_rotations(
    pdf: Path,
    first: int,
    last: int,
    *,
    layout: tuple[dict[int, int], dict[int, tuple[float, float]]] | None = None,
) -> dict[int, int]:
    """Page ``/Rotate`` angles; ``layout`` is an already-read :func:`pdf_page_layout` result."""
    rotations = layout[0] if layout is not None else pdf_page_layout(pdf, first, last)[0]
    return rotations


def pdf_page_sizes(
    pdf: Path,
    first: int,
    last: int,
    *,
    layout: tuple[dict[int, int], dict[int, tuple[float, float]]] | None = None,
) -> dict[int, tuple[float, float]]:
    """Page width/height in PDF points; ``layout`` is an already-read :func:`pdf_page_layout`."""
    sizes = layout[1] if layout is not None else pdf_page_layout(pdf, first, last)[1]
    return sizes


def page_render_dpi(width: float, height: float, requested: int = RENDER_DPI) -> int:
    """Raster dpi for one page, capped so an oversized page stays a sane raster.

    ``width``/``height`` are PDF points.  A 5x-A4 page (2976x4209 pt) would need ~217 MP at
    300 dpi: Pillow refuses to open that (``DecompressionBombError``) and the OMR reader gains
    nothing from it.  The same page at 72 dpi is 12.5 MP and reads like A4 at 360 dpi, which is
    the density the detector expects.  A normal A4 page keeps the requested 300 dpi.
    """
    if width <= 0 or height <= 0:
        return requested
    by_side = math.ceil(72 * MAX_LONG_SIDE / max(width, height))
    by_pixels = math.floor(72 * math.sqrt(MAX_PAGE_PIXELS / (width * height)))
    return max(1, min(requested, by_side, by_pixels))


def raster_dpi(
    page_size: tuple[float, float] | None,
    image_size: tuple[int, int],
    *,
    turn: int = 0,
) -> tuple[float, float] | None:
    """Effective dpi of one extracted page raster: pixels per PDF point, times 72.

    ``pdfimages`` hands back the embedded scan unchanged, so its resolution is whatever the
    scanner used (a 2480x3509 A4 raster is 300 dpi, not the 150 dpi ``agent_facts prepare``
    renders), and a capped oversized page is rendered at a lower dpi than ``RENDER_DPI``.  Storing
    the true factor in the PNG lets every ``pdf-points`` -> pixel conversion read it back
    (``bbox_probe.image_dpi``) instead of guessing.  ``None`` when the page size is unknown (no
    ``pdfinfo``), because then there is nothing trustworthy to record.

    A ``/Rotate`` 90/270 page is saved rotated (``expand=True``), so the axes swap with it; a
    square-pixel scan is unaffected by the swap, and a non-square one is still far closer than a
    fixed 150 dpi guess.
    """
    if page_size is None:
        return None
    width_pt, height_pt = (float(value) for value in page_size)
    width_px, height_px = (int(value) for value in image_size)
    if width_pt <= 0 or height_pt <= 0 or width_px <= 0 or height_px <= 0:
        return None
    if int(turn) % 180 == 90:
        width_pt, height_pt = height_pt, width_pt
    return (72.0 * width_px / width_pt, 72.0 * height_px / height_pt)


def parse_page_range(page_range: str | None, total_pages: int) -> tuple[int, int]:
    """Parse ``None``, ``"3"``, or ``"2-5"`` into an inclusive 1-based ``(first, last)`` pair."""
    if total_pages < 1:
        raise ValueError(f"PDF has no pages ({total_pages})")
    if not page_range:
        return 1, total_pages
    text = page_range.strip()
    if "-" in text:
        low_text, _, high_text = text.partition("-")
        try:
            first = int(low_text.strip()) if low_text.strip() else 1
            last = int(high_text.strip()) if high_text.strip() else total_pages
        except ValueError as error:
            raise ValueError(f"invalid page range: {page_range!r}") from error
    else:
        try:
            first = last = int(text)
        except ValueError as error:
            raise ValueError(f"invalid page range: {page_range!r}") from error
    if first < 1 or last < first or last > total_pages:
        raise ValueError(f"page range {first}-{last} is outside 1-{total_pages}")
    return first, last


def safe_page_stem(pdf: Path) -> str:
    """ASCII-safe prefix for extracted page PNGs.

    OpenCV and ``pdfimages`` on Windows can fail on non-ASCII paths, and two different CJK PDFs
    would otherwise collapse to the same ``score`` stem.  Keep plain ASCII stems readable and add
    a short deterministic hash whenever characters were stripped or replaced.
    """
    raw = pdf.stem
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_")
    if cleaned and cleaned == raw:
        return cleaned
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    base = cleaned[:32].strip("_") if cleaned else "score"
    return f"{base}_{digest}"


def _run_pdfimages(pdf: Path, number: int, prefix: Path) -> list[Path]:
    binary = shutil.which("pdfimages")
    if not binary:
        return []
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool(
            [binary, "-png", "-f", str(number), "-l", str(number), str(safe_pdf), str(prefix)],
            timeout=POPPLER_TIMEOUT,
            what="pdfimages",
        )
    parts = sorted(prefix.parent.glob(f"{prefix.name}-*.png"))
    if completed.returncode == 0 and len(parts) == 1:
        return parts
    for part in parts:
        part.unlink(missing_ok=True)
    return []


def _run_pdftoppm(pdf: Path, number: int, prefix: Path, dpi: int) -> list[Path]:
    binary = shutil.which("pdftoppm")
    if not binary:
        raise RuntimeError("pdftoppm not found; install poppler to render PDF pages")
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool(
            [
                binary,
                "-r",
                str(dpi),
                "-gray",
                "-png",
                "-f",
                str(number),
                "-l",
                str(number),
                str(safe_pdf),
                str(prefix),
            ],
            timeout=POPPLER_TIMEOUT,
            what="pdftoppm",
        )
    parts = sorted(prefix.parent.glob(f"{prefix.name}-*.png"))
    if completed.returncode != 0 or not parts:
        raise RuntimeError(
            f"pdftoppm failed on page {number} of {pdf.name}: {(completed.stderr or '').strip()[:300]}"
        )
    return parts


def _extract_page_parts(
    pdf: Path, number: int, prefix: Path, dpi: int, page_dpi: int
) -> list[Path]:
    """Raw raster pieces for one page: the embedded scan, or ``pdftoppm`` when that is unusable.

    ``page_dpi < dpi`` means the page is physically oversized, so its embedded scan would be
    enormous too; render it directly at the capped dpi.  A page the size of A4 still goes through
    ``pdfimages`` (native scan, no resampling), but a scan that still trips Pillow's decompression
    guard falls back to ``pdftoppm`` at ``page_dpi`` instead of crashing the run.
    """
    from PIL import Image

    if page_dpi < dpi:
        return _run_pdftoppm(pdf, number, prefix, page_dpi)
    parts = _run_pdfimages(pdf, number, prefix)
    if not parts:
        return _run_pdftoppm(pdf, number, prefix, page_dpi)
    try:
        with Image.open(parts[0]) as probe:
            pixels = probe.width * probe.height
            probe.verify()
    except (Image.DecompressionBombError, OSError):
        pixels = None
    if pixels is None or pixels > MAX_PAGE_PIXELS:
        for part in parts:
            part.unlink(missing_ok=True)
        return _run_pdftoppm(pdf, number, prefix, page_dpi)
    return parts


def _write_vector_sidecar(
    pdf: Path, number: int, page: Path, raster: tuple[float, float] | None
) -> None:
    """Record the printed brackets this page's vector layer carries, for the OMR octave hook.

    The image reader cannot tell a printed ottava numeral from a printed ``cresc.`` word -- both are
    "a dashed line off the staff" -- so it reads a text line as an 8va and transposes the notes under
    it.  ``scorepipe.vector_spans`` can tell them apart (it pairs every dashed stroke with its
    numeral or word), so its page report is handed to the OMR process as a sidecar the hook reads.
    A page with no text layer (a scan) or a host without poppler gets no sidecar at all, and the hook
    then leaves the reading exactly as upstream produced it.

    Nothing host specific goes into the sidecar: a page number, the raster's points-to-pixels factor
    and the anchors, so a work directory can be kept or shipped as evidence.
    """
    from .omr_hooks.octaves import printed_ottavas, sidecar_path

    sidecar = sidecar_path(page)
    try:
        from . import vector_spans

        report = vector_spans.probe_pdf(pdf, number)
    except Exception:
        # Best-effort evidence: a poppler that is missing, a page it cannot read, or a text layer
        # that breaks the shared reader must never fail the conversion itself.  The hook then runs
        # without anchors, which is the upstream behaviour.
        sidecar.unlink(missing_ok=True)
        return
    if not report.get("vector_layer"):
        sidecar.unlink(missing_ok=True)
        return
    if raster is None:
        from .bbox_probe import image_dpi

        dpi_value = float(image_dpi(page))
    else:
        # ``raster_dpi`` returns (x, y) -- a square-pixel raster is the normal case, and the hook
        # only needs one factor to turn PDF points into pixels.
        dpi_value = float(raster[0])
    payload = {
        "page": number,
        "dpi": dpi_value,
        "bbox_space": "pdf-points",
        "anchors": printed_ottavas(report),
    }
    sidecar.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def extract_pdf_pages(
    pdf: str | Path,
    out_dir: str | Path,
    *,
    page_range: str | None = None,
    dpi: int = RENDER_DPI,
    force: bool = False,
) -> list[Path]:
    """Write requested PDF pages as greyscale PNGs inside ``out_dir``.

    Existing page images are reused by default; ``force`` explicitly invalidates that cache.
    """
    from PIL import Image

    pdf_path = Path(pdf).resolve()
    target_dir = Path(out_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    prefix_stem = safe_page_stem(pdf_path)

    with ascii_safe_path(pdf_path) as safe_pdf:
        total = pdf_page_count(safe_pdf)
        first, last = parse_page_range(page_range, total)
        layout = pdf_page_layout(safe_pdf, first, last)
        rotations = pdf_page_rotations(safe_pdf, first, last, layout=layout)
        sizes = pdf_page_sizes(safe_pdf, first, last, layout=layout)
        width = max(2, len(str(last)))

        extracted: list[Path] = []
        for number in range(first, last + 1):
            turn = rotations.get(number, 0)
            stem = f"{prefix_stem}_p{number:0{width}d}" + (f"_r{turn}" if turn else "")
            target = target_dir / f"{stem}.png"
            if force or not target.is_file():
                page_width, page_height = sizes.get(number, (0.0, 0.0))
                page_dpi = page_render_dpi(page_width, page_height, dpi)
                temp_prefix = target_dir / f".{stem}"
                parts = _extract_page_parts(safe_pdf, number, temp_prefix, dpi, page_dpi)
                try:
                    with Image.open(parts[0]) as image:
                        grey = image.convert("L")
                        if turn:
                            grey = grey.rotate(-turn, expand=True)
                        # Record the true points-to-pixels factor so a later pdf-points bbox is not
                        # scaled with a guessed dpi (Pillow drops ``info["dpi"]`` on save, so it has
                        # to be passed explicitly).
                        raster = raster_dpi(
                            sizes.get(number), (grey.width, grey.height), turn=turn
                        )
                        if raster is None:
                            grey.save(target)
                        else:
                            grey.save(target, dpi=raster)
                finally:
                    for part in parts:
                        part.unlink(missing_ok=True)
                _write_vector_sidecar(safe_pdf, number, target, raster)
            else:
                from .omr_hooks.octaves import sidecar_path

                if not sidecar_path(target).is_file():
                    _write_vector_sidecar(safe_pdf, number, target, None)
            extracted.append(target)
    return extracted


def check_copisteria_import(interpreter: str) -> None:
    completed = run_tool(
        [interpreter, "-c", "import copisteria"],
        timeout=ENV_PROBE_TIMEOUT,
        what="copisteria import probe",
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(
            f"OMR interpreter cannot import copisteria ({interpreter}): {detail[:400]}"
        )


HOOKS_SCRIPT = Path(__file__).resolve().with_name("omr_hooks") / "runner.py"


def build_copisteria_command(
    omr_python: str,
    page_paths: list[Path],
    raw_dir: Path,
    *,
    detector: str = "28m",
    device: str | None = None,
    hooks: bool = True,
) -> list[str]:
    entry = [str(HOOKS_SCRIPT)] if hooks else ["-m", "copisteria.pipeline"]
    command = [
        omr_python,
        *entry,
        *[str(path) for path in page_paths],
        "--detector",
        detector,
        "--out",
        str(raw_dir),
    ]
    if device:
        command.extend(["--device", device])
    return command


def run_copisteria(
    pdf: str | Path,
    work_dir: str | Path,
    *,
    omr_python: str,
    repo: str | Path,
    detector: str = "28m",
    device: str | None = None,
    page_range: str | None = None,
    dpi: int = RENDER_DPI,
    force: bool = False,
    hooks: bool = True,
) -> tuple[Path, list[str]]:
    """Extract PDF pages and run upstream ``copisteria.pipeline`` into ``<work_dir>/copisteria``."""
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise RuntimeError(f"copisteria repository not found: {repo_path}")
    check_copisteria_import(omr_python)

    work = Path(work_dir).resolve()
    pages_dir = work / "pages"
    raw_dir = work / "copisteria"
    raw_dir.mkdir(parents=True, exist_ok=True)

    page_paths = extract_pdf_pages(pdf, pages_dir, page_range=page_range, dpi=dpi, force=force)
    command = build_copisteria_command(
        omr_python, page_paths, raw_dir, detector=detector, device=device, hooks=hooks
    )
    print("+ " + " ".join(command))
    completed = run_tool(
        command,
        timeout=OMR_TIMEOUT,
        what="copisteria.pipeline",
        cwd=repo_path,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    if output.strip():
        print(output.rstrip())
    if completed.returncode != 0:
        raise RuntimeError(
            f"copisteria.pipeline failed ({completed.returncode}); "
            f"verify --repo ({repo_path}) and --omr-python ({omr_python})"
        )
    xmls = sorted(raw_dir.glob("*.musicxml"))
    if not xmls:
        raise RuntimeError(f"copisteria.pipeline produced no page MusicXML in {raw_dir}")
    return raw_dir, command
