#!/usr/bin/env python3
"""One proof sheet per page: the delivered render beside the scan, the same bars coloured.

    python scripts/review_sheet.py --pages out/song/work/copisteria --report out/song/report.json
    python scripts/review_sheet.py --work-dir out/song/work --musescore "C:/.../MuseScore4.exe"

A page is ``<stem>.musicxml`` + ``<stem>.reading.json`` + ``<stem>.png`` in the same directory (or
the scan in a sibling ``pages/`` directory).  By default the whole delivered score (``score.mscz``,
falling back to the repaired ``score.musicxml``; auto-discovered nearby or passed with ``--score``)
is rendered once with page breaks matching the scan pages, so the left column is the file the user
opens; ``--raw-pages`` renders each page's OMR MusicXML on its own for debugging.  Both sides are
cut into measures by measured barlines and a bar that can be lined up gets the same colour and the
same global measure number on both.

Every page image is also bound into ``review-sheets.pdf`` (A4 landscape, page order), because one
file is what a human opens.  A page whose bar counts cannot be reconciled is left untinted and
reported as a failure: an overlay on the wrong bar is worse than none.  Exit 0 = every page
aligned, 1 = some page did not, 2 = bad arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scorepipe import proof_sheet  # noqa: E402
from scorepipe.cliargs import add_version_argument  # noqa: E402
from scorepipe.console import harden_stdout  # noqa: E402
from scorepipe.core.env import default_env_file as _default_env_file_for_root  # noqa: E402
from scorepipe.core.env import load_env as _load_config  # noqa: E402
from scorepipe.core.env import pick  # noqa: E402
from scorepipe.core.page_order import page_sort_key  # noqa: E402
from scorepipe.discovery import find_musescore  # noqa: E402

harden_stdout()


def _default_env_file() -> Path | None:
    """``env.local.json`` beside the caller, else beside the repository (``scorepipe.core.env``)."""
    return _default_env_file_for_root(ROOT)


def _resolve_musescore(explicit: str | None, config: dict) -> str | None:
    """CLI flag > ``MUSESCORE_EXE`` > env file > autodiscovery (``scorepipe.core.env.pick``)."""
    return find_musescore(pick(explicit, "MUSESCORE_EXE", config, "musescore"))


def _stems(directory: Path) -> list[str]:
    """Page stems: a MusicXML only counts as a page when it has a reading beside it.

    A merged ``score.musicxml`` may sit in the same directory (it is the title source); it is not
    a page and must not become one just because it is a MusicXML.
    """
    stems = (
        path.name[: -len(".musicxml")]
        for path in directory.glob("*.musicxml")
        if (directory / f"{path.stem}.reading.json").is_file()
    )
    return sorted(stems, key=page_sort_key)


def build_pages(directory: Path, scan_dir: Path | None) -> list[proof_sheet.SheetPage]:
    """Pair each page MusicXML with its reading, scan and detection cache, in numeric page order."""
    pages: list[proof_sheet.SheetPage] = []
    offset = 0
    for stem in _stems(directory):
        musicxml = directory / f"{stem}.musicxml"
        reading = directory / f"{stem}.reading.json"
        scan = (scan_dir / f"{stem}.png") if scan_dir else (directory / f"{stem}.png")
        if not reading.is_file():
            raise FileNotFoundError(f"{stem}: no {stem}.reading.json next to the page MusicXML")
        if not scan.is_file():
            raise FileNotFoundError(f"{stem}: no page image (looked for {scan})")
        dets = next(iter(sorted(scan.parent.glob(f"{stem}.dets_*.json"))), None)
        if dets is None:
            dets = next(iter(sorted(directory.glob(f"{stem}.dets_*.json"))), None)
        pages.append(
            proof_sheet.SheetPage(
                stem=stem,
                scan=scan,
                musicxml=musicxml,
                reading=reading,
                offset=offset,
                dets=dets,
            )
        )
        offset += proof_sheet.page_measure_count(musicxml)
    return pages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_version_argument(parser)
    parser.add_argument("--pages", type=Path, help="directory with <stem>.musicxml and <stem>.reading.json")
    parser.add_argument("--work-dir", type=Path, help="the OMR work dir (uses <work>/copisteria and <work>/pages)")
    parser.add_argument("--scan-dir", type=Path, help="where the page images are, if not beside the MusicXML")
    parser.add_argument("--report", type=Path, help="scorepipe report.json; marks measure-length mismatches with =")
    parser.add_argument(
        "--score",
        type=Path,
        help="delivered score.mscz (preferred) or repaired score.musicxml to render on the left column, "
        "paginated to match the scan pages (default: auto-discover nearby score.mscz / score.musicxml)",
    )
    parser.add_argument(
        "--raw-pages",
        action="store_true",
        help="render each page's raw OMR MusicXML instead of the delivered score (for OMR debugging)",
    )
    parser.add_argument(
        "--title-from",
        type=Path,
        help="merged score.musicxml (or score.mscz); supplies the cover title (and first-page header in --raw-pages mode)",
    )
    parser.add_argument(
        "--title",
        help="score title for the combined PDF cover (default: the title credit of --title-from)",
    )
    parser.add_argument(
        "--source-name",
        help="source file name, shown on the cover and in each page's footer",
    )
    parser.add_argument("--out", type=Path, help="output directory (default: <pages>/sheet)")
    parser.add_argument("--musescore", help="MuseScore executable (default: discover)")
    parser.add_argument(
        "--env",
        help="env.local.json written by preflight.py (default: ./env.local.json or <repo>/env.local.json); "
        "an explicit --musescore or MUSESCORE_EXE still wins",
    )
    parser.add_argument("--red", type=float, default=proof_sheet.RED_MIN, help="score at or above which a bar is red (default 3.0)")
    parser.add_argument("--yellow", type=float, default=proof_sheet.YELLOW_MIN, help="score at which a bar turns yellow (default 1.5)")
    parser.add_argument("--width", type=int, default=proof_sheet.COLUMN_WIDTH, help="width of each column in pixels")
    parser.add_argument(
        "--printed-offset",
        type=int,
        default=0,
        help="delivered measure number minus printed measure number (facts.numbering.printed_offset); badges and the priority list then show both numbers, e.g. 133 (p132)",
    )
    parser.add_argument(
        "--no-offset",
        action="store_true",
        help="number measures from 1 on every page instead of continuing across the score",
    )
    parser.add_argument(
        "--no-html",
        action="store_true",
        help="skip generating the interactive review-viewer.html proof viewer",
    )
    parser.add_argument(
        "--embed-images",
        action="store_true",
        help="embed panel PNGs as base64 data URIs inside review-viewer.html for single-file sharing",
    )
    args = parser.parse_args(argv)

    if args.env and not Path(args.env).is_file():
        # Explicitly named and missing is a typo; an absent autodetected env.local.json is normal.
        print(f"error: env file not found: {args.env}", file=sys.stderr)
        return 1
    config = _load_config(Path(args.env) if args.env else _default_env_file())

    if args.pages is None and args.work_dir is None:
        parser.error("give --pages or --work-dir")
    if args.yellow < 0 or args.red < args.yellow:
        parser.error("--red must be >= --yellow, and both non-negative")

    directory = args.pages or (args.work_dir / "copisteria")
    if not directory.is_dir():
        parser.error(f"page directory not found: {directory}")
    scan_dir = args.scan_dir or (None if args.pages else args.work_dir / "pages")
    pages = build_pages(directory, scan_dir)
    if args.no_offset:
        pages = [
            proof_sheet.SheetPage(
                stem=page.stem, scan=page.scan, musicxml=page.musicxml, reading=page.reading, dets=page.dets
            )
            for page in pages
        ]
    if not pages:
        parser.error(f"no page MusicXML in {directory}")

    if args.score is not None and args.raw_pages:
        parser.error("--score and --raw-pages cannot be used together")
    if args.score is not None and not args.score.is_file():
        parser.error(f"score file not found: {args.score}")

    score_path = None
    if not args.raw_pages:
        if args.score is not None:
            score_path = args.score
        else:
            search_roots = [directory.parent, directory.parent.parent, directory]
            for filename in ("score.mscz", "score.musicxml"):
                for root in search_roots:
                    candidate = root / filename
                    if candidate.is_file():
                        score_path = candidate
                        break
                if score_path is not None:
                    break
        if score_path is None:
            parser.error(
                "final score not found; pass --score score.mscz/score.musicxml "
                "or explicitly use --raw-pages for OMR debugging"
            )

    title_source = args.title_from
    if title_source is None:
        for candidate in (directory.parent / "score.musicxml", directory.parent.parent / "score.musicxml", directory / "score.musicxml"):
            if candidate.is_file():
                title_source = candidate
                break

    musescore = _resolve_musescore(args.musescore, config)
    if not args.raw_pages and not musescore:
        parser.error("MuseScore is required for delivered-score sheets; use --raw-pages for OMR debugging")
    out_dir = args.out or (directory / "sheet")
    summary = proof_sheet.review_sheets(
        pages,
        out_dir,
        musescore=musescore,
        report_path=args.report,
        red_min=args.red,
        yellow_min=args.yellow,
        width=args.width,
        title_source=title_source,
        title=args.title,
        source_name=args.source_name,
        score_path=score_path,
        printed_offset=args.printed_offset,
        write_html=not args.no_html,
        embed_images=args.embed_images,
    )
    for page in summary["outputs"]["pages"]:
        report = json.loads(Path(page["json"]).read_text(encoding="utf-8"))
        warn = f" ({len(report['warnings'])} warning(s))" if report["warnings"] else ""
        print(
            f"{page['page']}: red {len(report['red'])} / yellow {len(report['yellow'])} "
            f"/ {report['measures']} measure(s){warn}"
        )
    for failure in summary["failures"]:
        print(f"{failure.get('page')}: {failure['code']}: {failure['message']}", file=sys.stderr)
    print(
        f"status: {summary['status']} ({summary['pages']}/{summary['requested_pages']} pages, "
        f"mode: {summary.get('render_mode', 'raw-pages')})"
    )
    print(f"priority list: {summary['outputs']['markdown']}")
    if summary["outputs"].get("pdf"):
        print(f"combined PDF:  {summary['outputs']['pdf']}")
    if summary["outputs"].get("html"):
        print(f"html viewer:   {summary['outputs']['html']}")
    return 1 if summary["status"] == "incomplete" else 0


if __name__ == "__main__":
    sys.exit(main())
