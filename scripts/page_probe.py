"""Visual coordinate probing CLI for agent facts/patches verification.

Subcommands:
  crop      Crop a PDF-point (or image-px) region from a rendered page PNG.
  ruler     Crop a band and draw a labeled PDF-point x-ruler on top.
  grid      Draw a bidirectional (x+y) coordinate grid onto a page or crop.
  columns   Scan horizontal ink runs in a band to locate small glyphs like '8'.
  ink-bbox  Find the tight ink bounding box inside a search window.
  notes     List OMR detections (dets_*.json) inside a coordinate band.
  annotate  Overlay barLine/note/octave detections onto a page or cropped band.
  stack     Stack a source page crop vertically above a delivered page crop.
  excerpt   Export a read-only <review> MusicXML excerpt for a page or measure range.
  vector-spans  List dashed lines (8va/15ma brackets, cresc./rit. lines) and solid pedal lines a
            vector PDF anchors on a text-layer glyph or word, as proposed evidence with PDF-point
            boxes and the side of the staff each line sits on. A dashed line whose printed word
            does not decode (Sibelius/Finale set "8va" in a font without ToUnicode) is still
            reported, as an `ottava?` candidate paired with the glyph just before it.
  words     List PDF text-layer words with PDF-point boxes (via poppler pdftotext -bbox).
  glyphs    Inventory of the music-font glyphs a vector PDF prints, with the positions (and,
            with --dets-dir/--musicxml-dir, the measure) of the rare ones: parentheses, ottava
            numerals, staccato dots, pedal marks.
  measures  Systems and numbered measure cells of a page (barline x positions).
  place     Locate page coordinate(s): system, staff, measure, estimated beat.
  survey    Compact whole-score summary (parts, meters, keys, directions, octave-shifts, tuplets).
  directions    List every <direction> of a MusicXML score with the tick it plays at.
  events    Print one measure's element stream: cursor position, notes, directions, backups
            (--musicxml: a post-pipeline score; --pages: the merged pre-pipeline page document).
  spanners  List the spanners of an .mscz with the measures and beats they cover.
  tuplets   Count the tuplet ratios an .mscz contains, overall and per measure.
  ottava-audit  Compare printed 8va/8vb bracket candidates with the score's octave shifts.
  tuplets-audit  Compare printed tuplet numerals with the tuplets the score holds.
  key-audit Compare printed key-signature glyphs with the key each measure is in.
  rescan    Re-run OMR symbol detection on system-strip crops to surface missed/reclassified marks.
  mscx      Count requested element tags of an .mscz's .mscx, and show the context of tag matches.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Sequence

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scorepipe.bbox_probe import (  # noqa: E402
    annotate_page,
    crop_page,
    detect_page_systems,
    discover_detection_paths,
    discover_page_images,
    ink_bbox,
    ink_bbox_many,
    px_per_pt,
    query_detections,
    render_grid,
    render_ruler,
    scan_ink_columns,
    scan_ink_columns_many,
    stack_crops,
    system_crop_box,
)
from scorepipe.cliargs import NoAbbrevArgumentParser, add_version_argument, parse_args  # noqa: E402
from scorepipe.console import harden_stdout  # noqa: E402
from scorepipe.delivery_context import load_delivery_context  # noqa: E402
from scorepipe.core.document import Document  # noqa: E402
from scorepipe.core.env import default_env_file as _default_env_file, load_env as _load_env, pick as _pick_env  # noqa: E402
from scorepipe.core.ink import PROBE_INK  # noqa: E402
from scorepipe.core.mscz import MsczArchive  # noqa: E402
from scorepipe.loader import load_pages  # noqa: E402
from scorepipe.notation_probe import (  # noqa: E402
    find_mscx_elements,
    list_directions,
    list_spanners,
    measure_events,
    mscx_root,
    parse_measure_spec,
    score_survey,
    tuplet_ratios,
)
from scorepipe.page_layout import dump, place_word  # noqa: E402
from scorepipe.producers.pdf import extract_words  # noqa: E402
from scorepipe.review_excerpt import extract_review_excerpt, page_measure_ranges, sha256_file  # noqa: E402
from scorepipe.text_strips import render_text_strips  # noqa: E402
from scorepipe.notehead_audit import audit_pdf_noteheads  # noqa: E402
from scorepipe.triage import build_triage_packets, parse_measure_list  # noqa: E402
from scorepipe.vector_spans import probe_pdf  # noqa: E402

harden_stdout()


class PageSelectionError(RuntimeError):
    """``--page`` was left out but the directory holds more than one page: the caller must pick."""


def _pick_page(args: argparse.Namespace, available: dict[int, object], source: str) -> int:
    """``--page``, or the only page ``available`` offers; several pages are a usage error."""
    if args.page is not None:
        return int(args.page)
    if len(available) == 1:
        return next(iter(available))
    listed = ", ".join(str(page) for page in sorted(available))
    raise PageSelectionError(
        f"--page is required: {source} holds {len(available)} pages; pass --page with one of {listed}"
    )


def _resolve_page_image(args: argparse.Namespace) -> Path:
    """The page PNG this call works on.

    ``--image`` is used verbatim.  With ``--pages-dir`` the page number is ``--page``, or the only
    page the directory holds; a multi-page directory without ``--page`` lists the page numbers and
    exits 2 instead of raising a bare ``TypeError`` (or silently picking one).  Page numbers are
    matched numerically from the file name, so ``page-1.png`` / ``page-01.png`` / ``page-001.png``
    and copisteria's rotation-suffixed ``<stem>_p01_r90.png`` all resolve to page 1; when a page
    exists both rotated and unrotated, the unrotated raster wins (``bbox_probe.discover_page_images``).
    """
    if getattr(args, "image", None):
        path = Path(args.image)
        if not path.is_file():
            raise RuntimeError(f"page image not found: {path}")
        return path
    pages_dir = Path(args.pages_dir)
    pages = discover_page_images(pages_dir)
    if not pages:
        raise RuntimeError(
            f"no page image found in {pages_dir} "
            "(looked for page-N.png, source-N.png, *_pNN.png, optionally with an _r90/_r180/_r270 suffix)"
        )
    page = _pick_page(args, pages, str(pages_dir))
    if page not in pages:
        listed = ", ".join(str(item) for item in sorted(pages))
        raise RuntimeError(f"could not find page {page} image in {pages_dir} (found pages: {listed})")
    return pages[page]


def _resolve_dets(args: argparse.Namespace) -> Path:
    """The detections JSON this call works on (same page-number rules as the page image)."""
    if getattr(args, "dets", None):
        path = Path(args.dets)
        if not path.is_file():
            raise RuntimeError(f"detections file not found: {path}")
        return path
    dets_dir = Path(args.dets_dir)
    dets = discover_detection_paths(dets_dir)
    if not dets:
        raise RuntimeError(f"no detections JSON found in {dets_dir} (looked for *_pNN.dets*.json)")
    page = _pick_page(args, dets, str(dets_dir))
    if page not in dets:
        listed = ", ".join(str(item) for item in sorted(dets))
        raise RuntimeError(f"could not find detections JSON for page {page} in {dets_dir} (found pages: {listed})")
    return dets[page]


def _add_page_source_args(
    parser: argparse.ArgumentParser, *, required: bool = True
) -> None:
    src = parser.add_mutually_exclusive_group(required=required)
    src.add_argument("--image", help="path to page PNG")
    src.add_argument(
        "--images-dir",
        "--pages-dir",
        dest="pages_dir",
        help="directory of page images (page-N.png / source-N.png / *_pNN.png)",
    )
    parser.add_argument(
        "--page",
        type=int,
        help="1-based page number (used with --pages-dir / --dets-dir); omit it to use the only "
        "page in the directory",
    )
    parser.add_argument(
        "--dpi",
        type=float,
        default=None,
        help="page PNG dpi for pdf-points boxes (default: infer from the page image's pHYs "
        "metadata, falling back to 150)",
    )
    parser.add_argument("--bbox-space", choices=("pdf-points", "image-px"), default="pdf-points")


def _parse_bbox(
    raw: Sequence[str] | str | None, *, flag: str = "--bbox"
) -> tuple[float, float, float, float] | None:
    """Parse 4 numbers from either 4 CLI args or one comma/space-separated string."""
    if raw is None:
        return None
    joined = raw if isinstance(raw, str) else " ".join(str(item) for item in raw)
    stripped = joined.strip().strip("[]()")
    parts = [token for token in re.split(r"[\s,]+", stripped) if token]
    if len(parts) != 4:
        raise ValueError(
            f"{flag} expects 4 numbers (e.g. 45 132 145 158 or '45,132,145,158'), got {raw!r}"
        )
    values: list[float] = []
    for token in parts:
        try:
            val = float(token)
        except ValueError as exc:
            raise ValueError(f"{flag}: invalid float {token!r}") from exc
        if not math.isfinite(val):
            raise ValueError(f"{flag}: non-finite value {token!r}")
        values.append(val)
    return (values[0], values[1], values[2], values[3])


def _add_box_args(parser: argparse.ArgumentParser) -> None:
    """One window on the command line, or a JSON list measured in one page decode.

    A per-page review measures a dozen windows; one process and one image decode per window was
    most of that time.  Both spellings feed the same measurement code, so the numbers cannot
    drift between them.
    """
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--bbox", nargs="+", metavar="COORD", help="X0 Y0 X1 Y1 or 'X0,Y0,X1,Y1'")
    group.add_argument(
        "--bboxes",
        metavar="FILE",
        help="JSON list of windows measured in one run: [[x0,y0,x1,y1], ...] or "
        '[{"name": "m12 dim.", "bbox": [x0,y0,x1,y1]}, ...]',
    )


def _parse_windows(path: str) -> list[dict]:
    """The windows of a ``--bboxes`` file, each with a label for the report."""
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if isinstance(payload, dict):
        payload = payload.get("boxes") or payload.get("windows") or []
    if not isinstance(payload, list) or not payload:
        raise ValueError(f"--bboxes: expected a non-empty JSON list of windows in {path}")
    windows: list[dict] = []
    for index, item in enumerate(payload, start=1):
        name = None
        raw = item
        if isinstance(item, dict):
            name = item.get("name") or item.get("label") or item.get("id")
            raw = item.get("bbox") or item.get("window")
        if isinstance(raw, str):
            raw = [token for token in re.split(r"[\s,]+", raw.strip().strip("[]()")) if token]
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            raise ValueError(f"--bboxes: window {index} is not 4 numbers: {item!r}")
        box = tuple(float(value) for value in raw)
        if not all(math.isfinite(value) for value in box):
            raise ValueError(f"--bboxes: window {index} has a non-finite coordinate: {item!r}")
        windows.append({"name": str(name) if name not in (None, "") else f"window {index}", "window": box})
    return windows



def _output_path(path: str) -> Path:
    """``--output`` with its parent directory created: a probe run is told where to write."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _write_text(output: str | None, text: str, *, note: str = "") -> Path | None:
    """Write ``text`` to ``--output`` (creating parents) or print it to stdout.

    Eleven subcommands end this way and the copies had already started to drift.  The details a
    copy forgets are the ones that matter: utf-8 bytes (the console may be a GBK code page, which
    cannot encode Japanese paths or music glyphs) and ``end=""`` on the stdout branch, so text
    that already ends in a newline is not followed by a blank line.
    """
    if not output:
        print(text, end="")
        return None
    out = _output_path(output)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}{note}")
    return out


def _save_image(output: str, image: Image.Image) -> Path:
    """Save a probe render (crop / ruler / grid / annotate / stack) to ``--output``."""
    out = _output_path(output)
    image.save(out)
    return out


def _cmd_crop(args: argparse.Namespace) -> int:
    if getattr(args, "measure", None) is not None:
        if not getattr(args, "render_dir", None):
            raise ValueError("crop --measure needs --render-dir (the proof sheets' _render/_score directory)")
        return _crop_delivered_measure(args)
    if getattr(args, "pdf_render", None):
        return _crop_rendered_page(args)
    if not (getattr(args, "image", None) or getattr(args, "pages_dir", None)):
        raise ValueError(
            "crop requires --measure with --render-dir, or --image, or --images-dir, "
            "or --pdf-render with --render-page"
        )
    image = _resolve_page_image(args)
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    if (bbox is None) == (args.system is None):
        raise ValueError("crop requires exactly one of --bbox or --system")
    if args.system is not None:
        box = system_crop_box(image, args.system, dpi=args.dpi)
        bbox_space = "image-px"
    else:
        box = bbox
        bbox_space = args.bbox_space
    out_img = crop_page(
        image,
        box,
        bbox_space=bbox_space,
        dpi=args.dpi,
        zoom=args.zoom,
        staff_guides=bool(getattr(args, "staff_guides", False)),
    )
    out = _save_image(args.output, out_img)
    print(f"wrote {out} ({out_img.width}x{out_img.height}px)")
    return 0


def _crop_rendered_page(args: argparse.Namespace) -> int:
    """Crop a page of a rendered PDF, e.g. the delivered ``score.pdf``.

    The source page cannot answer "did the injected mark land where the print has it": that
    question is about what MuseScore laid out.  The proof sheets show whole pages; this is the
    zoomed region of the render, with the same PDF-point boxes the rest of the review uses.
    """
    if getattr(args, "render_page", None) is None:
        raise ValueError("crop --pdf-render needs --render-page (1-based)")
    if getattr(args, "image", None) or getattr(args, "pages_dir", None):
        raise ValueError("crop --pdf-render cannot combine with --image or --images-dir")
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    if bbox is None:
        raise ValueError("crop --pdf-render needs --bbox (PDF points)")
    from scorepipe.pdf_render import render_pdf_page

    dpi = float(getattr(args, "render_dpi", None) or 150.0)
    image, cleanup = render_pdf_page(args.pdf_render, int(args.render_page), dpi=dpi)
    try:
        out_img = crop_page(
            image,
            bbox,
            bbox_space="pdf-points",
            dpi=dpi,
            zoom=args.zoom,
            staff_guides=bool(getattr(args, "staff_guides", False)),
        )
        out = _save_image(args.output, out_img)
        print(f"wrote {out} ({out_img.width}x{out_img.height}px)")
    finally:
        if cleanup is not None:
            cleanup.cleanup()
    return 0


def _crop_delivered_measure(args: argparse.Namespace) -> int:
    """Crop one measure of the *delivered* score out of the proof sheets' paginated render.

    That render (``review/sheets/_render/_score``) lays the delivered score out with the scan's
    page and system breaks, so its measure N is the bar to compare with the page's measure N;
    the box comes from the SVG barlines, not from a guess on a 30-inch page.
    """
    from scorepipe.proof_sheet.svg import render_atlas

    atlas = render_atlas(args.render_dir)
    wanted = int(args.measure)
    entry = next((row for row in atlas["measures"] if row["measure"] == wanted), None)
    if entry is None:
        raise ValueError(
            f"measure {wanted} is not in the render (it holds measures "
            f"1-{atlas['measures'][-1]['measure'] if atlas['measures'] else 0})"
        )
    x0, y0, x1, y1 = entry["bbox_px"]
    with Image.open(entry["image"]) as opened:
        width, height = opened.size
    pad_x, above, below = 14, 70, 26
    box = [max(0, x0 - pad_x), max(0, y0 - above), min(width, x1 + pad_x), min(height, y1 + below)]
    out_img = crop_page(
        entry["image"],
        box,
        bbox_space="image-px",
        dpi=None,
        zoom=args.zoom,
        staff_guides=bool(getattr(args, "staff_guides", False)),
    )
    out = _save_image(args.output, out_img)
    print(
        f"wrote {out} ({out_img.width}x{out_img.height}px): measure {wanted}, "
        f"render page {entry['page']} system {entry['system']} from {Path(entry['image']).name}"
    )
    return 0


def _cmd_atlas(args: argparse.Namespace) -> int:
    from scorepipe.proof_sheet.svg import render_atlas

    atlas = render_atlas(args.render_dir, pages_dir=args.page_xml_dir)
    if args.json:
        text = json.dumps(atlas, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = []
        for page in atlas["pages"]:
            state = "" if page["count_ok"] is None else ("" if page["count_ok"] else "  -- COUNT MISMATCH")
            lines.append(
                f"render page {page['page']}: {Path(page['image']).name} {page['size_px'][0]}x{page['size_px'][1]}px "
                f"dpi={page['dpi']} measures {page['measures']} ({page['cells']} cell(s)){state}"
            )
            for row in atlas["measures"]:
                if row["page"] == page["page"]:
                    lines.append(
                        f"  m{row['measure']:<4} system {row['system']} bbox_px {row['bbox_px']} "
                        f"bbox_pt {row['bbox_pt']}"
                    )
        lines.append(
            "  bbox_pt is in PDF points of the render page; crop a measure with "
            "`crop --render-dir DIR --measure N`"
        )
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


def _draw_band(render: Callable[..., Image.Image], args: argparse.Namespace) -> int:
    """The body ``ruler`` and ``grid`` share: they differ only in the renderer.

    ``render_ruler`` and ``render_grid`` take the same keywords, so keeping two copies of the body
    only meant that a new flag (or a fix to ``_save_image``) could reach one and miss the other.
    """
    image = _resolve_page_image(args)
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    out_img = render(
        image,
        bbox,
        bbox_space=args.bbox_space,
        dpi=args.dpi,
        step=args.step,
        zoom=args.zoom,
    )
    out = _save_image(args.output, out_img)
    print(f"wrote {out} ({out_img.width}x{out_img.height}px)")
    return 0


def _cmd_ruler(args: argparse.Namespace) -> int:
    return _draw_band(render_ruler, args)


def _cmd_grid(args: argparse.Namespace) -> int:
    return _draw_band(render_grid, args)


def _cmd_columns(args: argparse.Namespace) -> int:
    image = _resolve_page_image(args)
    if getattr(args, "bboxes", None):
        windows = _parse_windows(args.bboxes)
        runs_per_window = scan_ink_columns_many(
            image,
            [window["window"] for window in windows],
            bbox_space=args.bbox_space,
            dpi=args.dpi,
            threshold=args.threshold,
            min_gap=args.min_gap,
        )
        rows = [
            {"name": window["name"], "window": list(window["window"]), "runs": runs}
            for window, runs in zip(windows, runs_per_window)
        ]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for row in rows:
                print(f"{row['name']}: {row['window']}")
                for run in row["runs"]:
                    print(
                        f"  x {run['x0']:7.1f} .. {run['x1']:7.1f}  "
                        f"(width {run['width']:5.1f})  center {run['center']:7.1f}  "
                        f"ink={run['ink_pixels']}"
                    )
                if not row["runs"]:
                    print("  no ink")
        return 0
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    runs = scan_ink_columns(
        image,
        bbox,
        bbox_space=args.bbox_space,
        dpi=args.dpi,
        threshold=args.threshold,
        min_gap=args.min_gap,
    )
    if args.json:
        print(json.dumps(runs, ensure_ascii=False, indent=2))
    else:
        for run in runs:
            print(
                f"x {run['x0']:7.1f} .. {run['x1']:7.1f}  "
                f"(width {run['width']:5.1f})  center {run['center']:7.1f}  ink={run['ink_pixels']}"
            )
    return 0


def _cmd_ink_bbox(args: argparse.Namespace) -> int:
    image = _resolve_page_image(args)
    if getattr(args, "bboxes", None):
        windows = _parse_windows(args.bboxes)
        results = ink_bbox_many(
            image,
            [window["window"] for window in windows],
            bbox_space=args.bbox_space,
            dpi=args.dpi,
            threshold=args.threshold,
        )
        rows = []
        for window, found in zip(windows, results):
            row = {
                "name": window["name"],
                "window": list(window["window"]),
                "bbox": None,
                "ink_pixels": 0,
                "ink_ratio": 0.0,
                "clipped": False,
            }
            if found is not None:
                row.update(found)
            rows.append(row)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for row in rows:
                if row["bbox"] is None:
                    print(f"{row['name']}: no ink  (window {row['window']})")
                    continue
                flag = "  [clipped]" if row["clipped"] else ""
                print(
                    f"{row['name']}: ink bbox {args.bbox_space} {row['bbox']} "
                    f"(ink_ratio={row['ink_ratio']}){flag}"
                )
            if any(row["clipped"] for row in rows):
                print(
                    "  note: a clipped window is the window, not the mark; widen it before "
                    "using the box as evidence"
                )
        return 0
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    found = ink_bbox(
        image,
        bbox,
        bbox_space=args.bbox_space,
        dpi=args.dpi,
        threshold=args.threshold,
    )
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
    elif found is None:
        print("no ink")
    else:
        print(f"ink bbox {args.bbox_space}: {found['bbox']} (ink_ratio={found['ink_ratio']})")
        if found.get("clipped"):
            print(
                "  note: the ink reaches the window edge, so this box is the window; "
                "widen --bbox before using it as evidence"
            )
    return 0


def _cmd_notes(args: argparse.Namespace) -> int:
    dets = _resolve_dets(args)
    bbox = _parse_bbox(getattr(args, "bbox", None), flag="--bbox")
    if bbox is not None and any(v is not None for v in (args.x0, args.y0, args.x1, args.y1)):
        raise ValueError("notes cannot combine --bbox with --x0/--y0/--x1/--y1")
    if bbox is not None:
        x0, y0, x1, y1 = bbox
    else:
        x0, y0, x1, y1 = args.x0, args.y0, args.x1, args.y1
    rows = query_detections(
        dets,
        y0=y0,
        y1=y1,
        x0=x0,
        x1=x1,
        cls_prefix=None if args.cls_prefix == "all" else args.cls_prefix,
        bbox_space=args.bbox_space,
        dpi=args.dpi,
        image_path=args.image,
    )
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        unit = "pt" if args.bbox_space == "pdf-points" else "px"
        for row in rows:
            print(
                f"x={row['cx']:7.1f} y={row['cy']:7.1f} ({unit}) {row['cls']:<16} "
                f"w={row['width']:5.1f} conf={row['conf']}"
            )
    return 0


def _cmd_annotate(args: argparse.Namespace) -> int:
    image = _resolve_page_image(args)
    dets = _resolve_dets(args)
    out_img = annotate_page(
        image,
        dets,
        bbox=_parse_bbox(args.bbox, flag="--bbox"),
        bbox_space=args.bbox_space,
        dpi=args.dpi,
        zoom=args.zoom,
        start_measure=args.start_measure,
    )
    out = _save_image(args.output, out_img)
    print(f"wrote {out} ({out_img.width}x{out_img.height}px)")
    return 0


def _cmd_systems(args: argparse.Namespace) -> int:
    image = _resolve_page_image(args)
    info = detect_page_systems(image, dpi=args.dpi)
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"image={info['image']} ({info['width_px']}x{info['height_px']}px, dpi={info['dpi']}) systems={info['system_count']}")
    for row in info["systems"]:
        print(
            f"  system {row['system']}: bbox_pt={row['bbox_pt']} crop_pt={row['crop_pt']} "
            f"measures~={row['measures_estimated']}"
        )
        # Pitch arithmetic needs these, not the barline boxes: a staff spans its five lines, while
        # a barline box runs a little past them at both ends.
        for staff, lines in enumerate(row.get("staff_lines_pt") or [], start=1):
            if lines:
                printed = " ".join(f"{value:g}" for value in lines)
                print(f"    staff {staff} lines(pt, top->bottom): {printed}")
    return 0


def _cmd_stack(args: argparse.Namespace) -> int:
    src_sys = args.src_system if args.src_system is not None else args.system
    dst_sys = args.dst_system if args.dst_system is not None else args.system
    src_bbox = _parse_bbox(args.src_bbox, flag="--src-bbox")
    dst_bbox = _parse_bbox(args.dst_bbox, flag="--dst-bbox")
    if (src_bbox is None) == (src_sys is None):
        raise ValueError("stack source requires exactly one of --src-bbox or --system/--src-system")
    if (dst_bbox is None) == (dst_sys is None):
        raise ValueError("stack destination requires exactly one of --dst-bbox or --system/--dst-system")
    if src_sys is not None:
        src_box = system_crop_box(args.src_image, src_sys, dpi=args.src_dpi)
        src_space = "image-px"
    else:
        src_box = src_bbox
        src_space = args.src_bbox_space
    if dst_sys is not None:
        dst_box = system_crop_box(args.dst_image, dst_sys, dpi=args.dst_dpi)
        dst_space = "image-px"
    else:
        dst_box = dst_bbox
        dst_space = args.dst_bbox_space
    out_img = stack_crops(
        args.src_image,
        src_box,
        args.dst_image,
        dst_box,
        src_bbox_space=src_space,
        dst_bbox_space=dst_space,
        src_dpi=args.src_dpi,
        dst_dpi=args.dst_dpi,
        width=args.width,
    )
    out = _save_image(args.output, out_img)
    print(f"wrote {out} ({out_img.width}x{out_img.height}px)")
    return 0


def _parse_measure_range(spec: str) -> tuple[int, int]:
    cleaned = spec.strip()
    if "-" in cleaned:
        left, right = cleaned.split("-", 1)
        return int(left), int(right)
    val = int(cleaned)
    return val, val


def _cmd_excerpt(args: argparse.Namespace) -> int:
    page_num = args.page
    page_range: list[int] | None = None
    if page_num is None and not args.measures:
        raise ValueError("excerpt requires --measures and/or --page")
    if page_num is not None and args.page_xml_dir:
        ranges = page_measure_ranges(args.page_xml_dir)
        entry = next((item for item in ranges if item["page"] == page_num), None)
        if entry is None:
            raise RuntimeError(f"page {page_num} out of range 1..{len(ranges)}")
        page_range = [entry["start_measure"], entry["end_measure"]]
    if args.measures:
        start_measure, end_measure = _parse_measure_range(args.measures)
    else:
        if page_range is None:
            raise RuntimeError(
                "--page without --measures requires --page-xml-dir to resolve page measure boundaries"
            )
        start_measure, end_measure = page_range[0], page_range[1]

    excerpt = extract_review_excerpt(
        args.musicxml,
        start_measure=start_measure,
        end_measure=end_measure,
        page=page_num,
        part_id=args.part,
        source_pdf=args.pdf,
    )
    if page_range is not None:
        excerpt["page_measures"] = page_range
    if args.json:
        payload = {k: v for k, v in excerpt.items() if k != "xml"}
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.summary:
        inh = excerpt["inherited_attributes"]
        clefs = ", ".join(
            f"s{c['number']}:{c['sign']}{c['line'] or ''}" for c in (inh.get("clefs") or [])
        )
        key = inh.get("key")
        key_str = f"fifths={key['fifths']}" if key else "none"
        time = inh.get("time")
        time_str = f"{time['beats']}/{time['beat_type']}" if time else "none"
        page_label = f"page={page_num}"
        if page_range is not None:
            page_label += f", page_measures={page_range[0]}-{page_range[1]}"
        lines = [
            f"excerpt part={excerpt['part']} measures={start_measure}-{end_measure} "
            f"({page_label}) musicxml_sha256={excerpt['musicxml_sha256'][:12]}..."
        ]
        if excerpt.get("source_pdf_sha256"):
            lines[0] += f" pdf_sha256={excerpt['source_pdf_sha256'][:12]}..."
        lines.append(
            f"inherited before m{start_measure}: divisions={inh['divisions']} key={key_str} "
            f"time={time_str} staves={inh['staves']} clefs=[{clefs}]"
        )
        for row in excerpt["measures_summary"]:
            extras = []
            if row["has_tuplet"]:
                extras.append("tuplet")
            if row["clefs"]:
                extras.append("clefs=" + ",".join(row["clefs"]))
            if row["directions"]:
                extras.append("dirs=" + "; ".join(row["directions"]))
            suffix = (" | " + " ".join(extras)) if extras else ""
            lines.append(
                f"  m{row['number']:>3} [{row['meter']}] voices={','.join(row['voices'])} "
                f"notes={row['note_count']} rests={row['rest_count']}{suffix}"
            )
        text = "\n".join(lines) + "\n"
    else:
        text = excerpt["xml"]

    _write_text(args.output, text, note=f" (m{start_measure}-{end_measure})")
    return 0


def _cmd_vector_spans(args: argparse.Namespace) -> int:
    report = probe_pdf(
        args.pdf,
        args.page,
        pdftotext=getattr(args, "pdftotext", None),
        pdftocairo=getattr(args, "pdftocairo", None),
    )
    report["source_pdf_sha256"] = sha256_file(args.pdf)
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [f"page {report['page']}: vector layer {'yes' if report['vector_layer'] else 'NO'}; "
                 f"{len(report['spans'])} span(s), {len(report['unresolved'])} unresolved"]
        for span in report["spans"]:
            x0, x1, y = span["line"]
            extra = f"  ({span['note']})" if span["note"] else ""
            side = span.get("extra", {}).get("side")
            where = f" {side:>5} staff" if side else ""
            lines.append(
                f"  {span['kind']:9s} {span['label']:8s} x {x0:7.1f}..{x1:7.1f} y={y:7.1f} "
                f"len {x1 - x0:5.0f}pt{where}  bbox {span['bbox']}{extra}"
            )
        for item in report["unresolved"]:
            candidate = item.get("candidate")
            lines.append(
                f"  UNRESOLVED {item['kind']:9s} {item['label']:8s} at x={item['anchor'][0]:7.1f}: {item['reason']}"
                + (f"\n    candidate: {candidate} -- {item['hint']}" if candidate else "")
            )
        for candidate in report.get("ottava_candidates") or []:
            x0, x1, y = candidate["line"]
            side = candidate["side"] or "?"
            glyph = candidate["glyph"]
            glyph_text = f"glyph x={glyph['x']} gap={glyph['gap']}" if glyph else "no glyph"
            lines.append(
                f"  ottava?   x {x0:7.1f}..{x1:7.1f} y={y:7.1f} "
                f"len {candidate['length']:5.0f}pt {side:>5} staff  {glyph_text}  bbox {candidate['bbox']}"
            )
        if report.get("ottava_candidates"):
            lines.append(
                "  candidates are proposed evidence: the printed numeral is not decodable, so "
                "confirm the bracket (and 8va vs 8vb) with crop before writing a patch"
            )
        lines.extend(f"  note: {note}" for note in report["notes"])
        lines.append("  all spans are proposed evidence; confirm subtype and measure anchors before writing a patch/mark")
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


def _cmd_directions(args: argparse.Namespace) -> int:
    doc = Document.load(args.musicxml)
    rows = list_directions(doc, measures=parse_measure_spec(args.measure), kind=args.kind)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("no directions")
        return 0
    for row in rows:
        detail = row["kind"]
        for key in ("type", "number", "size"):
            if row[key]:
                detail += f" {key}={row[key]}"
        if row["text"]:
            detail += f" text={row['text']!r}"
        print(
            f"m{row['measure']:>4} staff {row['staff']:<2} onset {row['onset']:>7.2f} "
            f"offset {row['offset']:>4}  {detail}"
        )
    return 0


def _cmd_events(args: argparse.Namespace) -> int:
    if getattr(args, "pages", None):
        # Patch anchors need the document the pipeline started from: the merged page files, with
        # the OMR's own element order, before any structural pass rewrote it.
        doc = load_pages(args.pages).document
    else:
        doc = Document.load(args.musicxml)
    try:
        events = measure_events(doc, args.measure)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(events, ensure_ascii=False, indent=2))
        return 0
    for event in events:
        at = f"{event['at']:>6.2f}"
        if event["kind"] in ("note", "rest"):
            line = (
                f"{at}  {event['kind']:<4} voice {event['voice']} staff {event['staff']} "
                f"beats {event['beats']:g}"
            )
            if event["pitch"]:
                line += f" {event['pitch']}"
            if event["chord"]:
                line += "  (chord member)"
        elif event["kind"] == "direction":
            shift = f" {event['shift']}" if event["shift"] else ""
            number = f" number={event['number']}" if event["number"] else ""
            line = (
                f"{at}  direction {event['type']}{shift}{number} staff {event['staff']} "
                f"offset {event['offset']}"
            )
        else:
            line = f"{at}  {event['kind']} {event.get('beats', 0):g}"
        print(line)
    return 0


def _cmd_spanners(args: argparse.Namespace) -> int:
    doc = MsczArchive.open(args.mscz).document
    rows = list_spanners(doc, measures=parse_measure_spec(args.measure))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("no spanners")
        return 0
    for row in rows:
        end = (
            f"m{row['end_measure']}@{row['end']:g}"
            if row["end_measure"] is not None and row["end"] is not None
            else "unresolved"
        )
        subtype = row["subtype"]
        if subtype:
            # A numeric subtype is an enum (a hairpin direction); a word is the printed symbol.
            subtype = f" subtype={subtype}" if subtype.isdigit() else f" {subtype}"
        else:
            subtype = ""
        warning = "  [ends before it starts]" if row["backwards"] else ""
        print(
            f"{row['kind']}{subtype} staff {row['staff']}: "
            f"m{row['start_measure']}@{row['start']:g} -> {end} "
            f"(measures={row['measures']} fractions={row['fractions']}){warning}"
        )
    return 0


def _cmd_tuplets(args: argparse.Namespace) -> int:
    doc = MsczArchive.open(args.mscz).document
    data = tuplet_ratios(doc)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"{data['total']} tuplet(s) in {len(data['measures'])} measure(s)")
    for ratio, count in data["ratios"].items():
        print(f"  {ratio:<18} {count}")
    return 0


def _cmd_mscx(args: argparse.Namespace) -> int:
    """Element-tag counts of the delivered ``.mscx``, plus the context of the matches ``--find`` names."""
    tags = [token for token in re.split(r"[,\s]+", args.count or "") if token]
    if not tags:
        raise ValueError("--count parsed no element tag; pass e.g. --count Tempo,RehearsalMark")
    if args.limit < 1:
        raise ValueError(f"--limit must be at least 1, got {args.limit}")
    root = mscx_root(args.mscz)
    counts = Counter(element.tag for element in root.iter())
    for tag in tags:
        print(f"{tag:<16} {counts.get(tag, 0)}")
    if args.find:
        for row in find_mscx_elements(args.mscz, args.find, limit=args.limit):
            print(f"{row['tag']}  {row['context']}")
    return 0


def _cmd_notehead_audit(args: argparse.Namespace) -> int:
    report = audit_pdf_noteheads(
        args.pdf,
        musicxml_path=args.musicxml,
        pages_dir=args.page_xml_dir,
        pdftotext=args.pdftotext,
        dets_dir=args.dets_dir,
    )
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    elif not report["vector_layer"]:
        text = f"vector_layer: NO ({report.get('note', 'no vector noteheads')})\n"
    else:
        lines = [
            f"vector_layer: YES (encoding={report['encoding']}, pages={report['page_count']}, "
            f"pdf_noteheads={report['total_pdf_noteheads']})"
        ]
        for row in report["pages"]:
            omr = row.get("omr_notes")
            omr_str = (
                f"  omr={omr:<5} ties={row.get('omr_tie_stops', 0):<3} diff={row['diff']:+d}"
                if omr is not None
                else ""
            )
            flag = "  [POSSIBLE DROP]" if row.get("possible_dropped_notes") else ""
            lines.append(
                f"  p{row['page']:02d}: pdf={row['pdf_noteheads']:<5} "
                f"(w={row['whole']}, h={row['half']}, b={row['black']}){omr_str}{flag}"
            )
        if "total_omr_notes" in report:
            lines.append(
                f"total: pdf={report['total_pdf_noteheads']} omr={report['total_omr_notes']} "
                f"ties={report['total_omr_tie_stops']} diff={report.get('total_diff', 0):+d}"
            )
        lines.extend(_detail_lines(report.get("detail")))
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    emit = getattr(args, "emit_corrections", None)
    if emit:
        from scorepipe.notehead_audit import propose_notehead_corrections

        if not args.musicxml:
            print("error: --emit-corrections needs --musicxml (the chord a notehead joins)")
            return 1
        proposal = propose_notehead_corrections(report, args.musicxml)
        target = _output_path(emit)
        target.write_text(
            json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"proposed {len(proposal['corrections'])} correction(s), "
            f"{len(proposal['needs_crop'])} need a crop -> {target}"
        )
    return 0


def _detail_lines(detail: dict | None) -> list[str]:
    """The text form of a notehead audit's ``detail``: printed noteheads without a detection."""
    if not detail:
        return []
    lines = []
    for row in detail["pages"]:
        if row.get("layout_error"):
            lines.append(f"  p{row['page']:02d}: layout unavailable ({row['layout_error']})")
        else:
            counts = f"printed {row['printed_noteheads']} / detections {row['note_detections']}"
            if row.get("score_notes") is not None:
                counts += f" / score {row['score_notes']}"
                if row.get("still_missing"):
                    counts += f" ({row['still_missing']} still missing from the score)"
                else:
                    counts += " (every printed notehead is in the score)"
            lines.append(
                f"  p{row['page']:02d}: {row['noteheads_without_detection']} printed notehead(s) "
                f"without a detection, {row['detections_without_notehead']} detection(s) without "
                f"a notehead ({counts})"
            )
    for item in detail["unmatched"]:
        if item.get("measure") is not None:
            where = (
                f"m{item['measure']}@~{item['beat_estimate']:g} staff {item['staff']} "
                f"({item['staff_position']})"
                if item.get("beat_estimate") is not None
                else f"m{item['measure']}"
            )
        else:
            where = "measure unknown"
        missing = f" ({item['missing']} missing)" if item["missing"] > 1 else ""
        lines.append(
            f"    p{item['page']:02d} x={item['x']} y={item['y']} {' '.join(item['codepoints'])}"
            f"{missing}  {where}  bbox {item['bbox']}"
        )
    for row in detail.get("measures_short") or []:
        lines.append(
            f"    m{row['measure']} staff {row['staff']}: the OMR detected {row['detections']} note(s) "
            f"there but the score holds {row['score_notes']}"
        )
    if detail.get("measures_short"):
        lines.append("  the lines just above were detected but did not reach the score; compare the measure with a crop")
    if detail["unmatched"]:
        still = sum(max(0, int(row.get("still_missing") or 0)) for row in detail["pages"])
        lines.append(
            "  each line above is printed on the page but was not detected by the OMR"
            + (
                "; the page totals say note(s) are still missing from the score: confirm one "
                "with a crop, then add it with an accepted correction"
                if still
                else "; the page totals say every printed notehead is now in the score"
                " (restored by corrections)"
            )
        )
    return lines


def _cmd_glyphs(args: argparse.Namespace) -> int:
    from scorepipe.glyph_inventory import glyph_report

    codepoints = [
        token.strip().lstrip("Uu+")
        for token in re.split(r"[,\s]+", args.codepoints or "")
        if token.strip()
    ]
    report = glyph_report(
        args.pdf,
        page=args.page,
        codepoints=codepoints or None,
        max_count=args.max_count,
        with_baselines=not args.no_baselines,
        pdftotext=args.pdftotext,
        pdftocairo=args.pdftocairo,
    )
    layouts = _glyph_layouts(args, report)
    if layouts:
        from scorepipe.page_layout import locate

        for row in report["positions"]:
            layout = layouts.get(row["page"])
            if layout is None or not row.get("baselines"):
                continue
            row["placed"] = [
                {
                    key: value
                    for key, value in locate(row["x"], y, layout).items()
                    if key in ("system", "staff", "staff_position", "measure", "beat_estimate")
                }
                for y in row["baselines"]
            ]
    report["source_pdf_sha256"] = sha256_file(args.pdf)
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [
            f"{'page ' + str(report['page']) if report['page'] else 'all pages'}: "
            f"{report['glyph_words']} text-layer word(s) with music glyphs, {report['glyphs']} glyph(s)"
        ]
        for item in report["inventory"]:
            name = item["name"] or ""
            pages = ",".join(str(number) for number in item["pages"])
            lines.append(f"  {item['codepoint']}  {name:26s} {item['count']:>5}  p{pages}")
        lines.append(f"  positions of: {', '.join(report['positioned_codepoints']) or 'none'}")
        for row in report["positions"]:
            placed = ""
            for spot in row.get("placed") or []:
                if spot.get("measure") is None:
                    continue
                beat = f"@~{spot['beat_estimate']:g}" if spot.get("beat_estimate") is not None else ""
                placed += f"  -> m{spot['measure']}{beat} staff {spot['staff']} ({spot['staff_position']})"
            baselines = ",".join(f"{value:g}" for value in row.get("baselines", [])) or "?"
            lines.append(
                f"    p{row['page']:02d} x={row['x']:<7g} y={baselines:<13s} {' '.join(row['codepoints'])}"
                f"  {' '.join(name for name in row['names'] if name)}{placed}"
            )
        lines.append("  note: " + str(report["note"]))
        lines.append("  all positions are proposed evidence (pdf-points); confirm with a crop before writing a fact or patch")
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


def _glyph_layouts(args: argparse.Namespace, report: dict) -> dict[int, object]:
    """Page layouts for placing glyphs, when ``--dets-dir`` and ``--musicxml-dir`` were given."""
    if not (args.dets_dir and args.musicxml_dir):
        return {}
    from scorepipe.bbox_probe import detection_image, discover_detection_paths
    from scorepipe.page_layout import build_layout
    from scorepipe.producers.pdf import extract_words

    layouts: dict[int, object] = {}
    for page, dets_path in sorted(discover_detection_paths(args.dets_dir).items()):
        if report["page"] is not None and page != report["page"]:
            continue
        raster = detection_image(dets_path)
        if raster is None:
            continue
        layouts[page] = build_layout(
            raster,
            page=page,
            dets_dir=args.dets_dir,
            musicxml_dir=args.musicxml_dir,
            words=extract_words(args.pdf, pdftotext=args.pdftotext, page=page),
        )
    return layouts


def _cmd_survey(args: argparse.Namespace) -> int:
    doc = Document.load(args.musicxml)
    data = score_survey(doc, pages_dir=args.page_xml_dir, part_id=args.part)
    if args.json:
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [
            f"survey part={data['part']} measures={data['measure_count']} staves={data['staves']} "
            f"(parts={len(data['parts'])})"
        ]
        if data["pages"]:
            page_summary = ", ".join(
                f"p{p['page']}:m{p['start_measure']}-{p['end_measure']}" for p in data["pages"]
            )
            lines.append(f"pages ({len(data['pages'])}): {page_summary}")
        if data["time_signatures"]:
            ts_str = ", ".join(
                f"m{t['measure']}:{t['beats']}/{t['beat_type']}" for t in data["time_signatures"]
            )
            lines.append(f"meters: {ts_str}")
        if data["key_signatures"]:
            ks_str = ", ".join(
                f"m{k['measure']}:fifths={k['fifths']}" + (f"({k['mode']})" if k.get("mode") else "")
                for k in data["key_signatures"]
            )
            lines.append(f"keys: {ks_str}")
        dirs = data["directions"]
        kinds_str = ", ".join(f"{k}={v}" for k, v in dirs["by_kind"].items()) or "none"
        lines.append(
            f"directions ({dirs['total']}, dynamics_marks={dirs['dynamics_count']}): {kinds_str}"
        )
        if dirs["octave_shifts"]:
            oct_items = []
            for o in dirs["octave_shifts"]:
                end = f"m{o['end']['measure']}@{o['end']['beat']:g}" if o["end"] else "unclosed"
                oct_items.append(
                    f"s{o['staff']} {o['subtype']}#{o['number']} "
                    f"m{o['start']['measure']}@{o['start']['beat']:g}->{end}"
                )
            lines.append("octave-shifts: " + "; ".join(oct_items))
        if dirs["words"]:
            preview = "; ".join(
                f"m{w['measure']}@{w['beat']:g} {w['text']!r}" for w in dirs["words"][:12]
            )
            more = f" (+{len(dirs['words']) - 12} more)" if len(dirs["words"]) > 12 else ""
            lines.append(f"words ({len(dirs['words'])}): {preview}{more}")
        tup = data["tuplets"]
        ratios_str = ", ".join(f"{k}={v}" for k, v in tup["bracket_ratios"].items()) or "none"
        lines.append(
            f"tuplets: ratios=[{ratios_str}] modified_notes={tup['modified_note_count']} "
            f"bracket_measures={len(tup['measures_with_brackets'])}"
        )
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


def _cmd_words(args: argparse.Namespace) -> int:
    placing = bool(getattr(args, "place", False))
    if placing:
        _require_word_layout(args)
    rows = extract_words(args.pdf, pdftotext=args.pdftotext, page=args.page)
    if placing:
        from scorepipe.glyph_inventory import attach_baselines
        from scorepipe.vector_spans import page_svg

        # The text layer carries the word but not its true y: the glyph baseline in the page SVG
        # does, and that y is what the measure cells are keyed on.
        rows = attach_baselines(
            rows, page_svg(args.pdf, int(args.page), getattr(args, "pdftocairo", None))
        )
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    if bbox is not None:
        bx0, by0, bx1, by1 = bbox
        filtered = []
        for row in rows:
            cx = (row["x0"] + row["x1"]) / 2.0
            cy = (row["y0"] + row["y1"]) / 2.0
            if bx0 <= cx <= bx1 and by0 <= cy <= by1:
                filtered.append(row)
        rows = filtered
    if getattr(args, "text_only", False):
        from scorepipe.glyph_inventory import is_text_word

        rows = [row for row in rows if is_text_word(row.get("text", ""))]
    if placing:
        page, layout = _build_layout(args)
        untrusted = layout.get("count_ok") is False
        placed_rows = []
        for row in rows:
            row = {**row, **place_word(row, layout)}
            if row.get("placed") and untrusted:
                # Same rule as ``place``: a cell the layout does not trust is not an anchor.
                row = _withhold_measure(row)
            placed_rows.append(row)
        rows = placed_rows
        numbering = (
            "page-local (no --musicxml-dir: this is not the score's measure number)"
            if layout.get("expected") is None
            else "score"
        )
    else:
        page, layout, numbering = None, None, None
    if args.json:
        payload = {
            "source": str(args.pdf),
            "page": args.page,
            "bbox_space": "pdf-points",
            "count": len(rows),
            "placed": placing,
            "words": rows,
        }
        if placing:
            payload.update(
                {
                    "measure_numbering": numbering,
                    "count_ok": layout["count_ok"],
                    "cell_warning": CELL_TRUST_NOTE if layout.get("count_ok") is False else None,
                }
            )
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif not rows:
        text = "no words\n"
    else:
        header = ""
        if placing:
            header = (
                f"page {page}: {len(layout['systems'])} system(s), {layout['count']} measure cell(s)"
                f" -- measure numbering: {numbering}\n"
            )
        text = header + "\n".join(
            f"p{row['page']:02d} [{row['x0']:6.1f}, {row['y0']:6.1f}, {row['x1']:6.1f}, {row['y1']:6.1f}]"
            f"  {row['text']}{_word_place_suffix(args, row) if placing else ''}"
            for row in rows
        ) + "\n"
    _write_text(args.output, text)
    return 0


def _require_word_layout(args: argparse.Namespace) -> None:
    """``words --place`` needs one page's rasters: the cells come from the page image."""
    if getattr(args, "page", None) is None:
        raise ValueError(
            "words --place needs --page: the measure cells are read from one page's raster"
        )
    if not (getattr(args, "pages_dir", None) or getattr(args, "image", None)):
        raise ValueError(
            "words --place needs --images-dir (the page PNGs) so the measure cells can be read"
        )


def _word_place_suffix(args: argparse.Namespace, row: dict) -> str:
    """``m12@~2.1 staff 1`` (or why the word could not be placed)."""
    if not row.get("placed"):
        return f"  [{row.get('reason') or 'not placed'}]"
    measure = row.get("measure")
    label = f"m{measure}" if measure is not None else "no measure"
    if measure is not None and getattr(args, "printed_offset", 0) and row.get("printed_measure"):
        label += f" (print {row['printed_measure']})"
    beat = f"@~{row['beat_estimate']:g}" if row.get("beat_estimate") is not None else ""
    staff = f" staff {row['staff']}" if row.get("staff") else ""
    note = f"  [{row['reason']}]" if row.get("reason") and row.get("inside") is False else ""
    if row.get("cell_trust") == "unverified":
        note += f"  [cells unverified: m{row['unverified_measure']}]"
    return f"  {label}{beat}{staff}{note}"


def _layout_page_number(args: argparse.Namespace) -> int:
    """The page number a ``measures``/``place`` call refers to (``--page``, else the only page)."""
    if args.page is not None:
        return int(args.page)
    if getattr(args, "image", None):
        return 1
    return _pick_page(args, discover_page_images(args.pages_dir), str(args.pages_dir))


def _layout_words(args: argparse.Namespace, page: int):
    """Text-layer words of the page when ``--pdf`` was given, else ``None``."""
    if not getattr(args, "pdf", None):
        return None
    return extract_words(args.pdf, pdftotext=getattr(args, "pdftotext", None), page=page)


def _build_layout(args: argparse.Namespace):
    from scorepipe.page_layout import build_layout as _build

    image = _resolve_page_image(args)
    page = _layout_page_number(args)
    return page, _build(
        image,
        page=page,
        dets_dir=args.dets_dir,
        musicxml_dir=args.musicxml_dir,
        dpi=args.dpi,
        printed_offset=args.printed_offset,
        words=_layout_words(args, page),
    )


def _cmd_key_audit(args: argparse.Namespace) -> int:
    """Judge every printed key-signature glyph against the key its measure is in (read-only)."""
    from scorepipe.key_audit import (
        audit_layout,
        detections_in_page_space,
        format_report,
        score_key_changes,
    )
    from scorepipe.page_layout import detection_size_for

    changes = score_key_changes(args.musicxml)
    dets_dir = Path(args.dets_dir or args.pages_dir) if (args.dets_dir or args.pages_dir) else None
    if dets_dir is None:
        raise RuntimeError("key-audit needs --dets-dir (or --pages-dir when the detections live there)")
    dets_by_page = discover_detection_paths(dets_dir)
    if args.image:
        pages = {int(args.page or 1): Path(args.image)}
    else:
        pages = discover_page_images(Path(args.pages_dir))
        if args.page is not None:
            if int(args.page) not in pages:
                raise RuntimeError(f"no page {args.page} image in {args.pages_dir}")
            pages = {int(args.page): pages[int(args.page)]}
    reports: list[dict] = []
    for page, image in sorted(pages.items()):
        page_args = argparse.Namespace(**vars(args))
        page_args.image = str(image)
        page_args.page = page
        page_args.dets_dir = str(dets_dir)
        page_args.pdf = None
        page_args.pdftotext = None
        _, layout = _build_layout(page_args)
        dets_path = dets_by_page.get(page)
        if dets_path is None:
            raise RuntimeError(f"no detections JSON for page {page} in {dets_dir}")
        size = detection_size_for(dets_dir, page)
        if not size or not size[0]:
            raise RuntimeError(f"could not read the raster size of page {page} in {dets_dir}")
        report = audit_layout(
            layout,
            detections_in_page_space(dets_path, layout["width_px"], size[0]),
            changes,
            page=page,
        )
        report["detections"] = str(dets_path)
        reports.append(report)
    if args.json:
        text = json.dumps({"key_changes": changes, "pages": reports}, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [format_report(report) for report in reports]
        total = sum(len(report["findings"]) for report in reports)
        lines.append(
            "key changes in the score: "
            + (
                ", ".join(f"m{measure}={_fifths_words(fifths)}" for measure, fifths in sorted(changes.items()))
                if changes
                else "none printed"
            )
        )
        lines.append(f"{total} glyph(s) to check")
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


def _fifths_words(fifths: int) -> str:
    if fifths == 0:
        return "0"
    return f"{fifths}s" if fifths > 0 else f"{-fifths}f"


def _cmd_measures(args: argparse.Namespace) -> int:
    page, layout = _build_layout(args)
    if args.json:
        text = dump(layout) + "\n"
    else:
        points = px_per_pt(layout["dpi"])
        status = (
            f"expected {layout['expected']}"
            + ("" if layout["count_ok"] else " -- COUNT MISMATCH")
            if layout["expected"] is not None
            else "no page MusicXML given; numbered from 1"
        )
        lines = [
            f"page {page}: {len(layout['systems'])} system(s), {layout['count']} measure cell(s)"
            f" ({status})"
        ]
        for system in layout["systems"]:
            left, top, right, bottom = (value / points for value in system["bbox_px"])
            cells = system["cells"]
            first = cells[0]["measure"] if cells else None
            last = cells[-1]["measure"] if cells else None
            printed = f" (print {first - args.printed_offset}-{last - args.printed_offset})" if args.printed_offset and first else ""
            lines.append(
                f"system {system['system']}: y {top:.1f}-{bottom:.1f}pt x {left:.1f}-{right:.1f}pt "
                f"{system['staves']} staff/staves  m{first}-m{last}{printed} ({len(cells)})"
            )
            if cells:
                edges = " ".join(f"{cell['bbox_pt'][0]:.1f}" for cell in cells) + f" {cells[-1]['bbox_pt'][2]:.1f}"
                lines.append(f"  barlines x: {edges}")
        for warning in layout["warnings"]:
            lines.append(f"warning: {warning}")
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


CELL_TRUST_NOTE = (
    "the page's cells do not match the measure count its MusicXML declares; "
    "measure numbers are withheld"
)


def _withhold_measure(row: dict) -> dict:
    """Move a cell-derived measure to ``unverified_measure`` when the layout does not trust it.

    ``page_layout`` already reports ``count_ok: false`` when the cells it found disagree with the
    score's own count, but a per-point ``measure`` still reads like an answer.  Keeping the number
    under a name that says what it is stops a caller from writing a patch anchor to the wrong bar.
    """
    withheld = dict(row)
    measure = withheld.get("measure")
    if measure is not None:
        withheld["unverified_measure"] = measure
        withheld["measure"] = None
        withheld["cell_trust"] = "unverified"
    alternative = withheld.get("alternative")
    if isinstance(alternative, dict):
        alternative = dict(alternative)
        if alternative.get("measure") is not None:
            alternative["unverified_measure"] = alternative["measure"]
            alternative["measure"] = None
        withheld["alternative"] = alternative
    return withheld


def _place_points(args: argparse.Namespace) -> list[tuple[float, float]]:
    """The points to locate: the centre of ``--bbox``, or ``--x``/``--y``, or ``--points``."""
    if args.points:
        points = []
        for token in re.split(r"[;|\s]+", args.points.strip()):
            if not token:
                continue
            parts = token.split(",")
            if len(parts) != 2:
                raise ValueError(f"--points expects 'x,y' pairs separated by ';' or spaces, got {token!r}")
            points.append((float(parts[0]), float(parts[1])))
        return points
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    if bbox is not None:
        if args.x is not None or args.y is not None:
            raise ValueError("place accepts --bbox, --x/--y or --points, not a combination")
        return [((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)]
    if args.x is None or args.y is None:
        raise ValueError("place needs --bbox, --x with --y, or --points")
    return [(float(args.x), float(args.y))]


def _cmd_ottava_audit(args: argparse.Namespace) -> int:
    """Printed octave brackets versus the score's ``<octave-shift>`` spans."""
    from scorepipe.ottava_audit import audit_octave_shifts

    report = audit_octave_shifts(
        args.pdf,
        args.pages_dir,
        args.musicxml,
        dets_dir=args.dets_dir,
        musicxml_dir=args.musicxml_dir,
        printed_offset=args.printed_offset,
    )
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [
            f"octave brackets: {len(report['candidates'])} printed candidate(s), "
            f"{report['uncovered_count']} uncovered; score has {len(report['score_spans'])} octave shift(s)"
        ]
        for row in report["candidates"]:
            where = f"m{row['start_measure']}" if row.get("start_measure") is not None else "m?"
            if row.get("end_measure") not in (None, row.get("start_measure")):
                where += f"-m{row['end_measure']}"
            state = "covered" if row["covered"] else "UNCOVERED"
            spans = "".join(
                f"  {span['subtype']} m{span['start_measure']}-m{span['end_measure']}"
                for span in row["score_spans"]
            )
            lines.append(
                f"  p{row['page']:02d} {row['side'] or '?':>5}  {where:14s} "
                f"x {row['x0']:6.1f}..{row['x1']:6.1f}  {state}{spans}"
            )
        for page in report["pages"]:
            if page["layout_ok"] is False:
                lines.append(f"  p{page['page']:02d}: measure numbers withheld (layout count mismatch)")
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    emit = getattr(args, "emit_patches", None)
    if emit:
        from scorepipe.ottava_audit import propose_ottava_patches

        proposal = propose_ottava_patches(report)
        target = _output_path(emit)
        target.write_text(
            json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"proposed {len(proposal['patches'])} ottava patch(es), "
            f"skipped {len(proposal['skipped'])} line(s) -> {target}"
        )
    return 0


def _cmd_tuplets_audit(args: argparse.Namespace) -> int:
    """Printed tuplet numerals versus the score's own tuplets."""
    from scorepipe.tuplet_audit import audit_printed_tuplets

    report = audit_printed_tuplets(
        args.pdf,
        args.pages_dir,
        args.musicxml,
        dets_dir=args.dets_dir,
        musicxml_dir=args.musicxml_dir,
        printed_offset=args.printed_offset,
    )
    if args.json:
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = [
            f"tuplet numerals: {len(report['candidates'])} printed, "
            f"{report['missing_count']} in a measure with no tuplet; "
            f"score has tuplets in {len(report['tuplet_measures'])} measure(s)"
        ]
        if report.get("ignored_count"):
            lines.append(
                f"  ignored {report['ignored_count']} numeral(s) outside every system "
                "(page numbers and other page furniture)"
            )
        for row in report["candidates"]:
            where = f"m{row['measure']}" if row["measure"] is not None else "m?"
            lines.append(
                f"  p{row['page']:02d} '{row['text']}' {where:6s} {row['state']:8s} "
                f"score tuplet notes={row['score_tuplet_notes']}"
            )
        for page in report["pages"]:
            if page["layout_ok"] is False:
                lines.append(f"  p{page['page']:02d}: measure numbers withheld (layout count mismatch)")
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    if getattr(args, "emit_patches", None):
        from scorepipe.tuplet_audit import propose_tuplet_patches

        proposals = propose_tuplet_patches(report, args.musicxml)
        path = Path(args.emit_patches)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(proposals, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"patches: {len(proposals['patches'])} proposed, "
            f"{len(proposals['skipped'])} skipped -> {path}"
        )
    return 0


def _cmd_place(args: argparse.Namespace) -> int:
    from scorepipe.page_layout import locate

    page, layout = _build_layout(args)
    points = _place_points(args)
    # Without ``--musicxml-dir`` the cells are numbered from the page's own first bar, so on any
    # page but page 1 the answer is a page-local index, not the score's measure number.  Saying so
    # is the whole point of this subcommand: a number that looks right is worse than no number.
    page_local = layout.get("expected") is None
    numbering_note = (
        "page-local (no --musicxml-dir: this is not the score's measure number)"
        if page_local
        else "score"
    )
    box_right = None
    bbox = _parse_bbox(args.bbox, flag="--bbox")
    if bbox is not None:
        box_right = bbox[2]
    rows = [
        locate(
            x,
            y,
            layout,
            bbox_space=args.bbox_space,
            placement=args.placement,
            box_right=box_right,
        )
        for x, y in points
    ]
    cells_untrusted = layout.get("count_ok") is False
    if cells_untrusted:
        rows = [_withhold_measure(row) for row in rows]
    if args.json:
        payload = {
            "page": page,
            "bbox_space": args.bbox_space,
            "printed_offset": args.printed_offset,
            "count_ok": layout["count_ok"],
            "cell_warning": CELL_TRUST_NOTE if cells_untrusted else None,
            "measure_numbering": numbering_note,
            "points": [
                {"x": x, "y": y, **row} for (x, y), row in zip(points, rows)
            ],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = []
        for (x, y), row in zip(points, rows):
            measure = row.get("measure")
            label = f"m{measure}" if measure is not None else "no measure"
            if measure is not None and args.printed_offset and row.get("printed_measure"):
                label += f" (print {row['printed_measure']})"
            beat = f"@~{row['beat_estimate']:g}" if row.get("beat_estimate") is not None else ""
            staff = f"staff {row['staff']}" if row.get("staff") else "staff ?"
            fraction = f"x={row['x_fraction']:.2f}" if row.get("x_fraction") is not None else ""
            note = f"  [{row['reason']}]" if row.get("reason") else ""
            if row.get("cell_trust") == "unverified":
                note += f"  [cells unverified: m{row['unverified_measure']}]"
            alternative = row.get("alternative")
            if alternative:
                note += f"  [between systems: m{alternative['measure']} in system {alternative['system']}]"
            if row.get("anchor"):
                note += f"  [{row['anchor']}]"
            lines.append(
                f"({x:g}, {y:g}) {args.bbox_space}: system {row['system']} {staff} "
                f"{row['staff_position']}  {label}{beat}  {fraction}{note}"
            )
        for warning in layout["warnings"]:
            lines.append(f"warning: {warning}")
        if page_local:
            lines.append(
                f"warning: no --musicxml-dir, so m* above is a page-local index (page {page}); "
                "pass --musicxml-dir to get the score's measure numbers"
            )
        if layout.get("count_ok") is False:
            lines.append(
                f"warning: {CELL_TRUST_NOTE}; run `measures` and check the repaired cells "
                "(pass --dets-dir so the barlines come from the OMR detections)"
            )
        text = "\n".join(lines) + "\n"
    _write_text(args.output, text)
    return 0


def _resolve_omr_env(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve ``(omr_python, copisteria_repo)`` via CLI > env > env.local.json."""
    explicit_env = getattr(args, "env", None)
    if explicit_env:
        env_path = Path(explicit_env)
        if not env_path.is_file():
            raise FileNotFoundError(f"env file not found: {env_path}")
    else:
        env_path = _default_env_file(ROOT)
    config = _load_env(env_path)
    omr_python = (
        _pick_env(getattr(args, "omr_python", None), "COPISTERIA_PYTHON", config, "omr_python")
        or sys.executable
    )
    repo = _pick_env(getattr(args, "repo", None), "COPISTERIA_REPO", config, "copisteria_repo")
    if not repo:
        raise RuntimeError(
            "copisteria repository not configured; pass --repo, set COPISTERIA_REPO, "
            "or run scripts/preflight.py --save"
        )
    return str(omr_python), str(repo)


def _cmd_rescan(args: argparse.Namespace) -> int:
    """Re-run OMR symbol detection on system-strip crops (read-only)."""
    from scorepipe.rescan_probe import (
        DEFAULT_FAMILIES,
        format_rescan_report,
        probe_pages,
        propose_rescan_patches,
    )

    omr_python, repo = _resolve_omr_env(args)
    systems = (
        [int(tok) for tok in re.split(r"[\s,]+", str(args.system).strip()) if tok]
        if getattr(args, "system", None)
        else None
    )
    families = (
        tuple(tok.strip() for tok in str(args.families).split(",") if tok.strip())
        if getattr(args, "families", None)
        else DEFAULT_FAMILIES
    )
    report = probe_pages(
        image=getattr(args, "image", None),
        pages_dir=getattr(args, "pages_dir", None),
        page=getattr(args, "page", None),
        dets=getattr(args, "dets", None),
        dets_dir=getattr(args, "dets_dir", None),
        musicxml=getattr(args, "musicxml", None),
        musicxml_dir=getattr(args, "musicxml_dir", None),
        systems=systems,
        families=families,
        min_conf=(float(args.min_conf) if args.min_conf is not None else None),
        multi_view=bool(getattr(args, "multi_view", False)),
        printed_offset=int(args.printed_offset or 0),
        dpi=args.dpi,
        omr_python=omr_python,
        repo=repo,
        detector=args.detector,
        device=getattr(args, "device", None),
    )
    text = (
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.json
        else format_rescan_report(report)
    )
    _write_text(args.output, text)
    emit = getattr(args, "emit_patches", None)
    if emit:
        proposal = propose_rescan_patches(report)
        target = _output_path(emit)
        target.write_text(
            json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"proposed {len(proposal['patches'])} ottava patch(es), "
            f"skipped {len(proposal['skipped'])} line(s) -> {target}"
        )
    return 0


def _cmd_triage(args: argparse.Namespace) -> int:
    explicit = parse_measure_list(args.measures) if args.measures else None
    omr_python: str | None = None
    repo: str | None = None
    if args.rescan:
        omr_python, repo = _resolve_omr_env(args)
    manifest = build_triage_packets(
        args.musicxml,
        args.outdir,
        pages_dir=args.pages_dir,
        musicxml_dir=args.musicxml_dir,
        dets_dir=args.dets_dir,
        sheets_dir=args.sheets_dir,
        render_dir=args.render_dir,
        report_path=args.report,
        selection_path=args.selection,
        explicit_measures=explicit,
        include_yellow=bool(args.include_yellow),
        printed_offset=int(args.printed_offset or 0),
        zoom=float(args.zoom),
        dpi=args.dpi,
        rescan=bool(args.rescan),
        omr_python=omr_python,
        repo=repo,
        detector=args.detector,
        device=getattr(args, "device", None),
    )
    if args.json:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        total = manifest["total_measures"]
        flagged = manifest["flagged_count"]
        pct = manifest["flagged_ratio"] * 100.0
        print(f"triage: {flagged}/{total} measure(s) flagged ({pct:.1f}%) -> {Path(args.outdir) / 'manifest.json'}")
        for pkt in manifest["packets"]:
            reasons = ", ".join(pkt["reasons"])
            page_str = f"p.{pkt['page']}" if pkt.get("page") else "p.?"
            print(f"  [{pkt['priority']}] m{pkt['measure']} ({page_str}, {pkt['meter']}): {reasons} -> {pkt['dir']}/")
    return 0


def _cmd_text_strips(args: argparse.Namespace) -> int:
    image_path = _resolve_page_image(args)
    result = render_text_strips(
        image_path,
        args.output,
        dpi=args.dpi,
        zoom=args.zoom,
        json_out=args.json_out,
    )
    print(
        f"wrote {result['out']} ({result['strip_count']} strip(s), "
        f"{result['systems']} system(s), aligned={result['aligned_to_staves']})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = NoAbbrevArgumentParser(
        description=(
            "Probe page coordinates, ink runs, OMR detections, and score directions/structure. "
            "Run 'survey' or 'directions' before proposing dynamic/ottava patches."
        )
    )
    add_version_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    parser.add_argument(
        "-o",
        "--output",
        dest="capture_output",
        metavar="FILE",
        help=(
            "before the subcommand: write everything it prints to this UTF-8 file (for any "
            "subcommand, including those without their own -o). A .json name implies --json."
        ),
    )
    parser.add_argument(
        "--run",
        metavar="DIR",
        help=(
            "delivery directory: fill every path this subcommand accepts from its delivery.json "
            "(and the standard work/ layout). An explicit flag still wins."
        ),
    )

    p_crop = sub.add_parser("crop", help="crop a coordinate box or 1-based system from a page PNG")
    _add_page_source_args(p_crop, required=False)
    p_crop.add_argument("--bbox", nargs="+", metavar="COORD", help="X0 Y0 X1 Y1 or 'X0,Y0,X1,Y1'")
    p_crop.add_argument("--system", type=int, help="1-based staff system index to crop")
    p_crop.add_argument("--zoom", type=float, default=1.0)
    p_crop.add_argument(
        "--staff-guides",
        action="store_true",
        help="overlay subtle color-coded 5-line staff guides (L5..L1) and margin ledger ticks",
    )
    p_crop.add_argument("--measure", type=int, help="crop this measure of the delivered score (with --render-dir)")
    p_crop.add_argument(
        "--pdf-render",
        metavar="PDF",
        help=(
            "render this PDF's --render-page to a PNG and crop that raster (e.g. the delivered "
            "score.pdf, to check where an injected mark actually landed)"
        ),
    )
    p_crop.add_argument("--render-page", type=int, help="1-based page of --pdf-render")
    p_crop.add_argument(
        "--render-dpi", type=float, default=150.0, help="dpi to render that page at (default 150)"
    )
    p_crop.add_argument("--render-dir", help="review/sheets/_render/_score: the proof sheets' paginated render")
    p_crop.add_argument("-o", "--output", required=True)
    p_crop.set_defaults(func=_cmd_crop)

    p_atlas = sub.add_parser(
        "atlas",
        help="measure boxes of the delivered score's paginated render (the proof sheets' _render/_score directory)",
    )
    p_atlas.add_argument("--render-dir", required=True, help="directory holding *_svg-N.svg and *_render-N.png")
    p_atlas.add_argument(
        "--page-xml-dir",
        "--pages-dir",
        dest="page_xml_dir",
        help="optional per-page OMR MusicXML directory, to check each page's cell count",
    )
    p_atlas.add_argument("--json", action="store_true")
    p_atlas.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_atlas.set_defaults(func=_cmd_atlas)

    p_sys = sub.add_parser("systems", help="detect staff system bands and crop boxes on a page PNG")
    _add_page_source_args(p_sys)
    p_sys.add_argument("--json", action="store_true")
    p_sys.set_defaults(func=_cmd_systems)

    p_ruler = sub.add_parser("ruler", help="crop a band and overlay an x-ruler")
    _add_page_source_args(p_ruler)
    p_ruler.add_argument("--bbox", nargs="+", required=True, metavar="COORD")
    p_ruler.add_argument("--step", type=float, default=50.0)
    p_ruler.add_argument("--zoom", type=float, default=2.0)
    p_ruler.add_argument("-o", "--output", required=True)
    p_ruler.set_defaults(func=_cmd_ruler)

    p_grid = sub.add_parser("grid", help="draw a bidirectional (x+y) coordinate grid onto a page or crop")
    _add_page_source_args(p_grid)
    p_grid.add_argument("--bbox", nargs="+", metavar="COORD")
    p_grid.add_argument("--step", type=float, default=100.0)
    p_grid.add_argument("--zoom", type=float, default=1.0)
    p_grid.add_argument("-o", "--output", required=True)
    p_grid.set_defaults(func=_cmd_grid)

    p_cols = sub.add_parser("columns", help="scan horizontal ink runs inside a band")
    _add_page_source_args(p_cols)
    _add_box_args(p_cols)
    p_cols.add_argument("--threshold", type=int, default=PROBE_INK)
    p_cols.add_argument("--min-gap", type=float, default=8.0)
    p_cols.add_argument("--json", action="store_true")
    p_cols.set_defaults(func=_cmd_columns)

    p_ink = sub.add_parser("ink-bbox", help="report tight ink bbox inside a window")
    _add_page_source_args(p_ink)
    _add_box_args(p_ink)
    p_ink.add_argument("--threshold", type=int, default=PROBE_INK)
    p_ink.add_argument("--json", action="store_true")
    p_ink.set_defaults(func=_cmd_ink_bbox)

    p_notes = sub.add_parser("notes", help="query OMR detection boxes in a coordinate band")
    dets_src = p_notes.add_mutually_exclusive_group(required=True)
    dets_src.add_argument("--dets", help="path to dets_*.json")
    dets_src.add_argument(
        "--dets-dir",
        "--pages-dir",
        dest="dets_dir",
        help=(
            "directory containing *_pNN.dets_*.json; the OMR page directory is usually the same "
            "one, so --pages-dir is accepted as its alias"
        ),
    )
    p_notes.add_argument("--page", type=int)
    p_notes.add_argument("--bbox", nargs="+", metavar="COORD", help="X0 Y0 X1 Y1 or 'X0,Y0,X1,Y1'")
    p_notes.add_argument("--y0", type=float)
    p_notes.add_argument("--y1", type=float)
    p_notes.add_argument("--x0", type=float)
    p_notes.add_argument("--x1", type=float)
    p_notes.add_argument("--bbox-space", choices=("image-px", "pdf-points"), default="image-px")
    p_notes.add_argument(
        "--dpi",
        type=float,
        default=None,
        help="OMR detection raster dpi when --bbox-space=pdf-points (default: sibling PNG pHYs, else 300)",
    )
    p_notes.add_argument("--image", help="optional OMR page PNG for dpi inference")
    p_notes.add_argument("--cls-prefix", default="note", help="class prefix filter or 'all'")
    p_notes.add_argument("--json", action="store_true")
    p_notes.set_defaults(func=_cmd_notes)

    p_ann = sub.add_parser("annotate", help="overlay OMR detections onto a page or crop")
    _add_page_source_args(p_ann)
    ann_dets = p_ann.add_mutually_exclusive_group(required=True)
    ann_dets.add_argument("--dets", help="path to dets_*.json")
    ann_dets.add_argument("--dets-dir", help="directory containing *_pNN.dets_*.json")
    p_ann.add_argument("--bbox", nargs="+", metavar="COORD")
    p_ann.add_argument("--zoom", type=float, default=1.0)
    p_ann.add_argument("--start-measure", type=int)
    p_ann.add_argument("-o", "--output", required=True)
    p_ann.set_defaults(func=_cmd_annotate)

    p_stack = sub.add_parser("stack", help="stack source crop above rendered crop")
    p_stack.add_argument("--src-image", required=True)
    p_stack.add_argument("--src-bbox", nargs="+", metavar="COORD")
    p_stack.add_argument("--src-bbox-space", choices=("pdf-points", "image-px"), default="pdf-points")
    p_stack.add_argument("--dst-image", required=True)
    p_stack.add_argument("--dst-bbox", nargs="+", metavar="COORD")
    p_stack.add_argument("--dst-bbox-space", choices=("pdf-points", "image-px"), default="pdf-points")
    p_stack.add_argument("--system", type=int, help="1-based staff system index for both source and destination")
    p_stack.add_argument("--src-system", type=int, help="1-based staff system index in source image")
    p_stack.add_argument("--dst-system", type=int, help="1-based staff system index in destination image")
    p_stack.add_argument("--src-dpi", type=float, default=None, help="source page dpi (default: infer, else 150)")
    p_stack.add_argument("--dst-dpi", type=float, default=None, help="delivered page dpi (default: infer, else 150)")
    p_stack.add_argument("--width", type=int, default=1800)
    p_stack.add_argument("-o", "--output", required=True)
    p_stack.set_defaults(func=_cmd_stack)

    p_exc = sub.add_parser("excerpt", help="export a <review> MusicXML excerpt for a page or measure range")
    p_exc.add_argument("--musicxml", required=True, help="merged/repaired score.musicxml")
    p_exc.add_argument("--measures", help="single measure N or inclusive range A-B")
    p_exc.add_argument("--page", type=int, help="1-based page number (requires --page-xml-dir when --measures is omitted)")
    p_exc.add_argument(
        "--page-xml-dir",
        "--pages-dir",
        dest="page_xml_dir",
        help="directory of per-page OMR MusicXML files",
    )
    p_exc.add_argument("--pdf", help="optional source PDF for source_pdf_sha256")
    p_exc.add_argument("--part", help="optional part id (default: first part)")
    p_exc.add_argument("--summary", action="store_true", help="print compact measure summary instead of XML")
    p_exc.add_argument("--json", action="store_true", help="print metadata and measure summaries as JSON")
    p_exc.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_exc.set_defaults(func=_cmd_excerpt)

    p_vec = sub.add_parser(
        "vector-spans",
        help="list dashed lines (8va/15ma brackets, cresc./rit. lines) and solid Ped. pedal lines a vector PDF anchors on a glyph or word",
    )
    p_vec.add_argument("--pdf", required=True, help="source PDF (vector export; scans have no text layer)")
    p_vec.add_argument("--page", type=int, required=True, help="1-based page number")
    p_vec.add_argument("--pdftotext", help="path to poppler's pdftotext (default: PATH)")
    p_vec.add_argument("--pdftocairo", help="path to poppler's pdftocairo (default: PATH)")
    p_vec.add_argument("--json", action="store_true", help="print the report as JSON")
    p_vec.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_vec.set_defaults(func=_cmd_vector_spans)

    p_ott = sub.add_parser(
        "ottava-audit",
        help="compare printed 8va/8vb brackets (vector PDF) with the score's own octave shifts",
    )
    p_ott.add_argument("--pdf", required=True, help="source PDF (vector export with a text layer)")
    p_ott.add_argument(
        "--images-dir",
        "--pages-dir",
        dest="pages_dir",
        required=True,
        help="page images directory (agent_facts prepare)",
    )
    p_ott.add_argument("--musicxml", required=True, help="repaired score.musicxml")
    p_ott.add_argument("--musicxml-dir", help="per-page OMR MusicXML (measure numbers from the score)")
    p_ott.add_argument("--dets-dir", help="directory of *_pNN.dets_*.json barline detections")
    p_ott.add_argument("--printed-offset", type=int, default=0, help="delivered measure minus printed measure")
    p_ott.add_argument("--json", action="store_true", help="print the report as JSON")
    p_ott.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_ott.add_argument(
        "--emit-patches",
        metavar="PATH",
        help=(
            "also write the uncovered brackets as ready 'ottava' patches (a proposal: confirm the "
            "numeral with a crop before accepting them)"
        ),
    )
    p_ott.set_defaults(func=_cmd_ottava_audit)

    p_key = sub.add_parser(
        "key-audit",
        help="compare every printed key-signature glyph with the key its measure is in",
    )
    _add_page_source_args(p_key)
    p_key.add_argument(
        "--dets-dir",
        "--dets",
        dest="dets_dir",
        help="directory of *_pNN.dets_*.json (defaults to --pages-dir, where the OMR writes them)",
    )
    p_key.add_argument("--musicxml", required=True, help="merged score MusicXML (its key changes)")
    p_key.add_argument(
        "--musicxml-dir", help="per-page OMR MusicXML (numbers the measure cells from the score)"
    )
    p_key.add_argument(
        "--printed-offset", type=int, default=0, help="delivered measure minus printed measure"
    )
    p_key.add_argument("--json", action="store_true", help="print the report as JSON")
    p_key.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_key.set_defaults(func=_cmd_key_audit)

    p_tua = sub.add_parser(
        "tuplets-audit",
        help="compare printed tuplet numerals (3/5/6/7/9/11/13) with the score's own tuplets",
    )
    p_tua.add_argument("--pdf", required=True, help="source PDF (vector export with a text layer)")
    p_tua.add_argument(
        "--images-dir",
        "--pages-dir",
        dest="pages_dir",
        required=True,
        help="page images directory (agent_facts prepare)",
    )
    p_tua.add_argument("--musicxml", required=True, help="repaired score.musicxml")
    p_tua.add_argument("--musicxml-dir", help="per-page OMR MusicXML (measure numbers from the score)")
    p_tua.add_argument("--dets-dir", help="directory of *_pNN.dets_*.json barline detections")
    p_tua.add_argument("--printed-offset", type=int, default=0, help="delivered measure minus printed measure")
    p_tua.add_argument(
        "--emit-patches",
        metavar="FILE",
        help=(
            "write ready tuplet patch proposals for the numerals whose bar already holds that many "
            "equal notes (a run the OMR merged goes to 'skipped' with the counts a span-replace needs)"
        ),
    )
    p_tua.add_argument("--json", action="store_true", help="print the report as JSON")
    p_tua.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_tua.set_defaults(func=_cmd_tuplets_audit)

    p_dir = sub.add_parser("directions", help="list every <direction> of a MusicXML score with the tick it plays at")
    p_dir.add_argument("--musicxml", required=True, help="MusicXML score (merged or a page file)")
    p_dir.add_argument("--measure", help="keep one measure or a range, e.g. 9 or 9-12")
    p_dir.add_argument("--kind", help="direction-type to keep, e.g. octave-shift, pedal, words, dynamics")
    p_dir.add_argument("--json", action="store_true", help="print the rows as JSON")
    p_dir.set_defaults(func=_cmd_directions)

    p_ev = sub.add_parser("events", help="print one measure's element stream: cursor, notes, directions")
    ev_src = p_ev.add_mutually_exclusive_group(required=True)
    ev_src.add_argument("--musicxml", help="MusicXML score (merged, or one page file)")
    ev_src.add_argument(
        "--pages",
        metavar="PAGE_DIR",
        help="directory of per-page OMR MusicXML: print the merged pre-pipeline page document",
    )
    p_ev.add_argument("--measure", type=int, required=True, help="1-based measure number")
    p_ev.add_argument("--json", action="store_true", help="print the rows as JSON")
    p_ev.set_defaults(func=_cmd_events)

    p_sp = sub.add_parser("spanners", help="list the spanners of an .mscz and the measures/beats they cover")
    p_sp.add_argument("--mscz", required=True, help="MuseScore archive (.mscz)")
    p_sp.add_argument("--measure", help="keep spanners starting in one measure or a range, e.g. 9 or 9-12")
    p_sp.add_argument("--json", action="store_true", help="print the rows as JSON")
    p_sp.set_defaults(func=_cmd_spanners)

    p_tup = sub.add_parser("tuplets", help="count the tuplet ratios an .mscz contains")
    p_tup.add_argument("--mscz", required=True, help="MuseScore archive (.mscz)")
    p_tup.add_argument("--json", action="store_true", help="print the counts as JSON")
    p_tup.set_defaults(func=_cmd_tuplets)

    p_mscx = sub.add_parser(
        "mscx",
        help="count element tags of an .mscz's .mscx, and show the context of the matches --find names",
    )
    p_mscx.add_argument("--mscz", required=True, help="MuseScore archive (.mscz)")
    p_mscx.add_argument(
        "--count",
        required=True,
        metavar="TAG[,TAG...]",
        help="element tags to count, comma/space separated, e.g. Tempo,RehearsalMark",
    )
    p_mscx.add_argument(
        "--find",
        metavar="SUBSTRING",
        help="also print up to --limit elements whose tag or directly held text contains this text",
    )
    p_mscx.add_argument("--limit", type=int, default=5, help="at most this many --find matches (default 5)")
    p_mscx.set_defaults(func=_cmd_mscx)

    p_nh = sub.add_parser(
        "notehead-audit",
        help="audit vector-PDF notehead counts (SMuFL, MuseScore 2, legacy MacRoman music fonts)",
    )
    p_nh.add_argument("--pdf", required=True, help="source PDF")
    p_nh.add_argument("--musicxml", help="optional MusicXML to compare pitched note counts")
    p_nh.add_argument(
        "--page-xml-dir",
        "--pages-dir",
        dest="page_xml_dir",
        help="optional per-page OMR XML directory for per-page mapping",
    )
    p_nh.add_argument(
        "--dets-dir",
        help="optional directory with the OMR detection JSON (*_pNN.dets_*.json): pairs every "
        "printed notehead with a detection and places the ones without one in the score",
    )
    p_nh.add_argument("--pdftotext", help="path to poppler's pdftotext (default: PATH)")
    p_nh.add_argument("--json", action="store_true", help="print report as JSON")
    p_nh.add_argument(
        "--emit-corrections",
        metavar="PATH",
        help=(
            "also write the printed noteheads the OMR never detected as proposed 'add' corrections "
            "(chord members only: a notehead whose duration cannot be read stays in needs_crop)"
        ),
    )
    p_nh.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_nh.set_defaults(func=_cmd_notehead_audit)

    p_glyphs = sub.add_parser(
        "glyphs",
        help="inventory of the music-font glyphs a vector PDF prints, with the positions of the rare ones",
    )
    p_glyphs.add_argument("--pdf", required=True, help="source PDF (vector export)")
    p_glyphs.add_argument("--page", type=int, help="1-based page number (default: all pages)")
    p_glyphs.add_argument(
        "--codepoints",
        help="only position these codepoints, e.g. E0F5,E0F6 (default: every glyph printed at most --max-count times)",
    )
    p_glyphs.add_argument("--max-count", type=int, default=20, help="rare means printed at most this often")
    p_glyphs.add_argument("--no-baselines", action="store_true", help="skip the SVG read that gives each glyph its true y")
    p_glyphs.add_argument("--pdftotext", help="path to poppler's pdftotext (default: PATH)")
    p_glyphs.add_argument("--pdftocairo", help="path to poppler's pdftocairo (default: PATH)")
    p_glyphs.add_argument("--dets-dir", help="directory with the OMR detection JSON, to place glyphs in the score")
    p_glyphs.add_argument("--musicxml-dir", help="directory of per-page OMR MusicXML, to number the measures")
    p_glyphs.add_argument("--json", action="store_true")
    p_glyphs.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_glyphs.set_defaults(func=_cmd_glyphs)

    p_survey = sub.add_parser(
        "survey",
        help="compact whole-score overview: parts, meters, keys, directions, octave-shifts, tuplets",
    )
    p_survey.add_argument("--musicxml", required=True, help="MusicXML score")
    p_survey.add_argument(
        "--page-xml-dir",
        "--pages-dir",
        dest="page_xml_dir",
        help="optional directory of per-page OMR MusicXML files",
    )
    p_survey.add_argument("--part", help="optional part id (default: first part)")
    p_survey.add_argument("--json", action="store_true", help="print the survey as JSON")
    p_survey.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_survey.set_defaults(func=_cmd_survey)

    p_words = sub.add_parser(
        "words",
        help="list PDF text-layer words with PDF-point boxes (via poppler pdftotext -bbox)",
    )
    p_words.add_argument("--pdf", required=True, help="source PDF")
    p_words.add_argument("--page", type=int, help="1-based page number (default: all pages)")
    p_words.add_argument("--bbox", nargs="+", metavar="COORD", help="filter by PDF-point box X0 Y0 X1 Y1")
    p_words.add_argument("--pdftotext", help="path to poppler's pdftotext (default: PATH)")
    p_words.add_argument(
        "--text-only",
        action="store_true",
        help=(
            "drop the tokens a music font leaks into the text layer (noteheads, stems, beaming "
            "bars) and single letters; keep words and the p/f dynamics"
        ),
    )
    p_words.add_argument("--json", action="store_true", help="print the word list as JSON")
    p_words.add_argument(
        "--place",
        action="store_true",
        help=(
            "add the system/staff/measure/beat each word is printed in; needs --page and the "
            "page rasters (--images-dir). The y comes from the glyph baseline in the page SVG, "
            "not from the text-layer font box."
        ),
    )
    words_source = p_words.add_mutually_exclusive_group()
    words_source.add_argument("--image", help="page PNG of the probed page (with --place)")
    words_source.add_argument(
        "--images-dir",
        "--pages-dir",
        dest="pages_dir",
        help="directory of page images (with --place)",
    )
    p_words.add_argument(
        "--dets-dir",
        help="OMR detection JSON (*_pNN.dets_*.json); barlines are read from it when given, else from ink",
    )
    p_words.add_argument(
        "--musicxml-dir",
        help="per-page OMR MusicXML: numbers the cells from the score's first measure",
    )
    p_words.add_argument("--printed-offset", type=int, default=0)
    p_words.add_argument("--dpi", type=float, default=None)
    p_words.add_argument(
        "--pdftocairo", help="path to poppler's pdftocairo (default: PATH; used by --place)"
    )
    p_words.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_words.set_defaults(func=_cmd_words)

    def _add_layout_args(parser: argparse.ArgumentParser) -> None:
        _add_page_source_args(parser)
        parser.add_argument(
            "--dets-dir",
            help="directory with the OMR detection JSON (*_pNN.dets_*.json); barlines are read from it when given, else from ink",
        )
        parser.add_argument(
            "--musicxml-dir",
            help="directory of per-page OMR MusicXML: numbers cells from the score's first measure and checks the count",
        )
        parser.add_argument(
            "--printed-offset",
            type=int,
            default=0,
            help="delivered measure number minus printed measure number (facts.numbering.printed_offset)",
        )
        parser.add_argument(
            "--pdf",
            help="source PDF (vector export): its printed bar numbers anchor each system's first cell",
        )
        parser.add_argument("--pdftotext", help="path to poppler's pdftotext (default: PATH)")

    p_measures = sub.add_parser(
        "measures",
        help="systems and numbered measure cells of a page, with barline x positions",
    )
    _add_layout_args(p_measures)
    p_measures.add_argument("--json", action="store_true")
    p_measures.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_measures.set_defaults(func=_cmd_measures)

    p_place = sub.add_parser(
        "place",
        help="locate page coordinate(s): system, staff, measure and an estimated beat",
    )
    _add_layout_args(p_place)
    p_place.add_argument("--bbox", nargs="+", metavar="COORD", help="box X0 Y0 X1 Y1; its centre is located")
    p_place.add_argument("--x", type=float, help="x in --bbox-space units")
    p_place.add_argument("--y", type=float, help="y in --bbox-space units")
    p_place.add_argument("--points", help="several 'x,y' pairs separated by ';' or spaces")
    p_place.add_argument(
        "--placement",
        choices=("above", "below"),
        help="for a point in the gap between two systems: the system it is printed above / below",
    )
    p_place.add_argument("--json", action="store_true")
    p_place.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_place.set_defaults(func=_cmd_place)

    p_triage = sub.add_parser(
        "triage",
        help="package zoomed clean/staff-guide crops and XML context for flagged measures only",
    )
    p_triage.add_argument("--musicxml", required=True, help="repaired score.musicxml")
    p_triage.add_argument("--outdir", "-o", required=True, help="output directory for triage packets & manifest.json")
    p_triage.add_argument(
        "--images-dir",
        "--pages-dir",
        dest="pages_dir",
        help="source page PNG directory (e.g. review/facts or work/pages)",
    )
    p_triage.add_argument("--musicxml-dir", help="per-page OMR MusicXML directory (for global measure-to-page mapping)")
    p_triage.add_argument("--dets-dir", help="optional OMR detection JSON directory")
    p_triage.add_argument("--sheets-dir", help="review/sheets directory (reads red/yellow/length issues and panel crops)")
    p_triage.add_argument("--render-dir", help="optional review/sheets/_render/_score directory for delivered measure crops")
    p_triage.add_argument("--report", help="optional report.json or review-report.json (verifier, advisories, unresolved)")
    p_triage.add_argument("--selection", help="optional triage-selection.json exported from review-viewer.html")
    p_triage.add_argument("--measures", help="optional explicit measure list/ranges, e.g. '18,79,90-92'")
    p_triage.add_argument("--include-yellow", action="store_true", help="also include yellow-tier proof-sheet measures")
    p_triage.add_argument("--printed-offset", type=int, default=0)
    p_triage.add_argument("--zoom", type=float, default=2.5, help="zoom factor for source crops (default 2.5)")
    p_triage.add_argument("--dpi", type=float, default=None)
    p_triage.add_argument(
        "--rescan",
        action="store_true",
        help="run 3-view OMR perturbation re-detection on flagged measures and attach consensus to context.json",
    )
    p_triage.add_argument("--env", help="optional env.local.json path (for --rescan)")
    p_triage.add_argument("--omr-python", help="OMR Python interpreter path (for --rescan)")
    p_triage.add_argument("--repo", help="upstream copisteria repository path (for --rescan)")
    p_triage.add_argument("--detector", default="28m", help="copisteria detector checkpoint (default 28m)")
    p_triage.add_argument("--device", help="OMR device (e.g. cpu, cuda)")
    p_triage.add_argument("--json", action="store_true", help="print manifest.json to stdout")
    p_triage.set_defaults(func=_cmd_triage)

    p_rescan = sub.add_parser(
        "rescan",
        help="re-run OMR symbol detection on system-strip crops to surface missed or reclassified marks",
    )
    _add_page_source_args(p_rescan, required=True)
    p_rescan.add_argument("--dets", help="full-page detections JSON (with --image)")
    p_rescan.add_argument("--dets-dir", help="directory of full-page *_pNN.dets*.json files")
    p_rescan.add_argument("--musicxml", help="optional MusicXML to check whether ottava findings are already covered")
    p_rescan.add_argument("--musicxml-dir", help="per-page OMR MusicXML directory (for global measure numbering)")
    p_rescan.add_argument("--system", help="optional 1-based system number(s), comma-separated")
    p_rescan.add_argument(
        "--families",
        default="ottava,dynamic,pedal",
        help="comma-separated mark families to compare (default: ottava,dynamic,pedal)",
    )
    p_rescan.add_argument(
        "--min-conf",
        type=float,
        default=None,
        help="minimum strip-detection confidence to report (default: 0.08 for ottava, 0.25 for dynamic/pedal)",
    )
    p_rescan.add_argument(
        "--multi-view",
        action="store_true",
        help="run both standard system strips and tight-margin wide-vertical strips for higher recall on dense/tall-ledger systems",
    )
    p_rescan.add_argument("--printed-offset", type=int, default=0)
    p_rescan.add_argument("--env", help="optional env.local.json path")
    p_rescan.add_argument("--omr-python", help="OMR Python interpreter path")
    p_rescan.add_argument("--repo", help="upstream copisteria repository path")
    p_rescan.add_argument("--detector", default="28m", help="copisteria detector checkpoint (default 28m)")
    p_rescan.add_argument("--device", help="OMR device (e.g. cpu, cuda)")
    p_rescan.add_argument(
        "--emit-patches",
        metavar="PATH",
        help="write uncovered missed ottava findings as proposed draft patches JSON",
    )
    p_rescan.add_argument("--json", action="store_true", help="print report as JSON")
    p_rescan.add_argument("-o", "--output", help="write output to file instead of stdout")
    p_rescan.set_defaults(func=_cmd_rescan)

    p_strips = sub.add_parser(
        "text-strips",
        help="build a zoomed contact sheet of candidate text bands (above/between/below staves)",
    )
    _add_page_source_args(p_strips)
    p_strips.add_argument("--zoom", type=float, default=2.5, help="zoom factor for strips (default 2.5)")
    p_strips.add_argument("-o", "--output", required=True, help="output contact-sheet PNG path")
    p_strips.add_argument("--json", dest="json_out", help="optional JSON metadata output path")
    p_strips.set_defaults(func=_cmd_text_strips)

    argv = list(sys.argv[1:] if argv is None else argv)
    run_dir = _take_run_argument(argv)
    if run_dir:
        context = load_delivery_context(run_dir)
        print(context.describe(), file=sys.stderr)
        _inject_run_paths(argv, sub, context)

    args = parse_args(parser, argv)
    capture = getattr(args, "capture_output", None)
    if capture:
        _require_json_capture(args, capture)
        # Everything the subcommand prints, as UTF-8 in a file: the console may be a GBK code
        # page that turns Japanese paths and music glyphs into ``?``.  Placed before the
        # subcommand, this reaches every subcommand, also those without an ``-o`` of their own.
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = _run_command(args)
        out = _output_path(capture)
        out.write_text(buffer.getvalue(), encoding="utf-8")
        print(f"wrote {out}")
        return code
    return _run_command(args)


#: The paths a delivery manifest can answer, and the option each subcommand spells them with.
#: A command that does not take one of these simply never receives it.  The image directory has no
#: ``--pages-dir`` fallback: that spelling is an alias of ``--page-xml-dir`` on the commands that
#: read per-page XML, so injecting it there would answer a different question.
_RUN_INJECTABLE = (
    ("musicxml", "--musicxml"),
    ("pdf", "--pdf"),
    ("page_xml_dir", "--page-xml-dir"),
    ("page_xml_dir", "--musicxml-dir"),
    ("images_dir", "--images-dir"),
    ("dets_dir", "--dets-dir"),
    ("mscz", "--mscz"),
    ("report", "--report"),
)

#: Options that already pick a page source on their own: filling the directory would be a second,
#: conflicting answer to the same question.
_RUN_CONFLICTS = {"--images-dir": ("--image",)}


def _take_run_argument(argv: list[str]) -> str | None:
    """Remove ``--run DIR`` / ``--run=DIR`` from ``argv`` and return ``DIR``.

    Dropped from the vector so the option works on either side of the subcommand (``page_probe.py
    --run out survey`` and ``page_probe.py survey --run out``); the paths it resolves are appended
    to ``argv`` afterwards, which is what satisfies each subcommand's own required flags.
    """
    value: str | None = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--run" and index + 1 < len(argv):
            value = argv[index + 1]
            del argv[index : index + 2]
            continue
        if token.startswith("--run="):
            value = token.split("=", 1)[1]
            del argv[index]
            continue
        index += 1
    return value


def _command_token(argv: list[str], sub: "argparse._SubParsersAction") -> str | None:
    """The subcommand ``argparse`` will pick: the first bare token, skipping option values.

    Matching any token against the command names is not enough -- ``-o survey`` names an output
    file, and treating it as the command injected that command's flags into the real one.
    """
    index = 0
    while index < len(argv):
        token = argv[index]
        if token.startswith("-"):
            index += 1 if "=" in token else 2
            continue
        return token if token in sub.choices else None
    return None


def _inject_run_paths(
    argv: list[str], sub: "argparse._SubParsersAction", context
) -> None:
    """Append the delivery paths ``args.command`` accepts but ``argv`` does not spell out."""
    command = _command_token(argv, sub)
    if command is None:
        return
    parser = sub.choices[command]
    given = {
        option
        for action in parser._actions  # noqa: SLF001 - argparse has no public inventory
        for option in action.option_strings
        if option in argv or any(token.startswith(option + "=") for token in argv)
    }
    for field, option in _RUN_INJECTABLE:
        value = getattr(context, field, None)
        if value is None or option in given:
            continue
        action = next(
            (item for item in parser._actions if option in item.option_strings),  # noqa: SLF001
            None,
        )
        if action is None:
            continue
        if any(conflict in given for conflict in _RUN_CONFLICTS.get(option, ())):
            continue
        argv.extend([option, str(value)])
        given.update(action.option_strings)


def _require_json_capture(args: argparse.Namespace, capture: str) -> None:
    """A ``*.json`` capture means JSON output, not a report that happens to be named ``.json``.

    ``-o`` writes whatever the subcommand prints; naming that file ``report.json`` and receiving a
    human-readable listing is a trap, because the caller's next step is ``json.load``.  When the
    subcommand has a ``--json`` flag it is turned on here; when it has none the note says so
    instead of letting a text file look like JSON.
    """
    if Path(capture).suffix.lower() != ".json":
        return
    if not hasattr(args, "json"):
        print(
            f"note: '{args.command}' has no --json; {capture} will hold plain text",
            file=sys.stderr,
        )
        return
    if not args.json:
        args.json = True
        print(
            f"note: --output {capture} is JSON, so --json is implied for '{args.command}'",
            file=sys.stderr,
        )


def _run_command(args: argparse.Namespace) -> int:
    try:
        return args.func(args)
    except PageSelectionError as exc:
        # A missing --page in a multi-page directory is a usage error (2), not a failed probe.
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
