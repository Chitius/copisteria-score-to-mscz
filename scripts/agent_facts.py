"""Agent visual-facts workflow: prepare page images, validate claims, merge page outputs.

The model is intentionally outside this script.  It inspects the prepared page images and writes
one JSON file per page (or a combined file); this tool only makes the packet and checks the
evidence, so no visual claim can reach the score without a page/evidence trail.
"""

from __future__ import annotations

import argparse
import glob
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scorepipe.agent_facts import (  # noqa: E402
    credit_notices,
    load_agent_facts,
    merge_agent_facts,
    normalize_agent_facts,
    validate_agent_facts,
    validate_agent_facts_bboxes,
)
from scorepipe.bbox_probe import (  # noqa: E402
    discover_detection_image_sizes,
    discover_detections,
    discover_page_images,
    image_dpi,
)
from scorepipe.cliargs import add_version_argument  # noqa: E402
from scorepipe.console import harden_stdout  # noqa: E402
from scorepipe.copisteria import pdf_page_count  # noqa: E402
from scorepipe.core.process import POPPLER_TIMEOUT, ascii_safe_path, run_tool  # noqa: E402
from scorepipe.review_excerpt import sha256_file  # noqa: E402

harden_stdout()


def _pdf_pages(pdf: Path) -> int | None:
    """PDF page count, or ``None`` when poppler cannot tell us (the packet is still usable).

    Same shared pdfinfo parsing as the review loop (:func:`scorepipe.copisteria.pdf_page_count`),
    with its "install poppler" ``RuntimeError`` turned into "unknown page count".
    """
    try:
        return pdf_page_count(pdf)
    except RuntimeError:
        return None


def _render(pdf: Path, outdir: Path, dpi: int) -> list[Path]:
    binary = shutil.which("pdftoppm")
    if not binary:
        raise RuntimeError("pdftoppm not found; install poppler or pass --images")
    outdir.mkdir(parents=True, exist_ok=True)
    prefix = outdir / "page"
    with ascii_safe_path(pdf) as safe_pdf:
        completed = run_tool(
            [binary, "-png", "-r", str(dpi), str(safe_pdf), str(prefix)],
            timeout=POPPLER_TIMEOUT,
            what="pdftoppm",
        )
    if completed.returncode != 0:
        raise RuntimeError(f"pdftoppm failed: {(completed.stderr or '').strip()[:500]}")
    return sorted(outdir.glob("page-*.png"))


def _instructions(payload: dict) -> str:
    images = "\n".join(f"- `{image['path']}` (page {image['page']})" for image in payload["images"])
    pdf_sha = payload.get("pdf_sha256")
    producer_snippet = (
        f'{{"name": "agent-visual", "pages": [1], "pdf_sha256": "{pdf_sha}"}}'
        if pdf_sha
        else '{{"name": "agent-visual", "pages": [1]}}'
    )
    return f"""# Agent visual facts packet

你正在校对一份 OMR 乐谱的**原始 PDF 页面**。不要根据音乐常识猜测；只记录页面上确实看得见的内容。

## 输入

{images}

## 输出

写一个 JSON 文件，结构如下（只写你确认的事实；不确定的放入 `unresolved`）：

```json
{{
  "producer": {producer_snippet},
  "credits": [
    {{"type": "title", "text": "Title", "page": 1, "bbox": [x0, y0, x1, y1],
     "evidence": "top centre title", "confidence": 0.98}}
  ],
  "marks": [
    {{"measure": 1, "beat": 0, "placement": "above", "text": "q = 72", "tempo": 72,
     "page": 1, "bbox": [x0, y0, x1, y1], "evidence": "tempo at top left", "confidence": 0.95}},
    {{"measure": 1, "beat": 0, "placement": "above", "tempo_word": "Vivace",
     "page": 1, "bbox": [x0, y0, x1, y1], "evidence": "bold tempo word, no metronome number printed", "confidence": 0.95}},
    {{"measure": 9, "beat": 0, "placement": "below", "text": "cresc.", "dashes": true, "length_measures": 2,
     "page": 1, "bbox": [x0, y0, x1, y1], "evidence": "dashed line from m9 to the m10 barline", "confidence": 0.9}}
  ],
  "unresolved": [
    {{"page": 1, "measure": 3, "reason": "text is clipped; cannot decide whether it is a tempo term"}}
  ],
  "corrections": [
    {{"measure": 30, "beat": 3.5, "staff": 1, "from": "C8", "to": "C7",
     "page": 1, "bbox": [x0, y0, x1, y1], "evidence": "ledger-line octave looks one too high",
     "confidence": 0.4, "status": "proposed"}}
  ]
}}
```

要求：

- 每个 credit/mark/correction 必须有 `page`、`evidence`，以及 PDF 坐标 `bbox` 或裁图 `crop`；
- `bbox` 默认使用 `pdf-points`（与 `manifest.json` 的 `dpi` 对应）；若测量的是像素坐标，必须显式写 `"bbox_space": "image-px"`，不可眼估；
- `credits[].text` 保留原谱印刷字样（如 `"Composed by: <composer>"`、`"Arranged by: <arranger>"`），可用可选字段 `"justify": "left" | "center" | "right"` 标注对齐侧；`type` 取 `title | subtitle | composer | arranger | transcriber | lyricist | translator | copyright`，页脚/页首的 `© …` 版权行必须用 `copyright`（validate 会拒绝标成 composer/arranger 的版权行）；
- `confidence` 是 0–1 的小数；
- `measure` 从 1 开始，`beat` 从 0 开始；
- `rit.`/`rall.`/`accel.`/`string.`/`allarg.`/`cal.`/`smorz.`/`sost.` 这类渐慢/渐快术语，除 `text` 外必须加
  `"gradual"`，取值为 `ritardando | rallentando | accelerando | stringendo | allargando | calando |
  lentando | morendo | precipitando | smorzando | sostenuto`（MuseScore 全集；缩写对应全称），
  否则只会被注入成纯文字 `StaffText`，不会变成真正的 `GradualTempoChange` 连线；
  跨度用 `length_measures`（默认 1）/ `length_fractions` 指定；
- 印刷的意大利语速度词（`Vivace`、`Andante`、`Allegro` 等，谱面**没有**节拍器数字）必须写
  `"tempo_word": "<MuseScore 面板拼写>"`（Grave/Largo/Lento/Larghetto/Adagio/Andante/Andantino/
  Moderato/Allegretto/Allegro/Vivace/Presto/Prestissimo），不要自己编 BPM；只写 `text` 会被注入成
  纯文字 `StaffText`，在 MuseScore 里没有速度效力（verifier 会报 `tempo-word-as-text`）。
  带附加词时用 `text` 补全（如 `"tempo_word": "Andante", "text": "Andante Misterioso"`）；
  谱面若印了数字（`♩ = 78`），照常用 `text` + `tempo`；
- 谱面印成 `cresc. ----`、`dim. ----`、`poco a poco cresc. ----` 这类**带虚线的文字**时，除 `text` 外必须加
  `"dashes": true`，跨度用 `length_measures`（默认 1 = 到下一小节线）/ `length_fractions` 指定，
  否则只剩一个孤立的词、虚线丢失；谱面若只印了 `cresc.` 一个词而没有线，就不要加 `dashes`；
- 不存在的标记不要编造；看不清就放 `unresolved`；
- 音高疑点只能放 `corrections`，不要写进 `marks`；默认 `status="proposed"`，不要自行声称已批准；
- 每一页都要在 `producer.pages` 中声明；`merge --pages N` 默认要求全部页覆盖。

## 命令

```bash
# 1. 先看当页语义边界，再列出本页的小节格，最后局部放大并实测紧致 bbox
python scripts/page_probe.py excerpt --musicxml out/score/score.musicxml --pages-dir out/score/work/copisteria --page 1 --summary
# 每个系统的小节格与编号；拿到坐标后用 place 定位到 system / staff / measure（矢量 PDF 加 --pdf 用印刷小节号锚定）
python scripts/page_probe.py measures --pages-dir . --page 1 --dets-dir path/to/omr-pages --musicxml-dir out/score/work/copisteria --pdf score.pdf
python scripts/page_probe.py place --pages-dir . --page 1 --dets-dir path/to/omr-pages --musicxml-dir out/score/work/copisteria --bbox 60 60 90 72 --placement above
python scripts/page_probe.py grid --pages-dir . --page 1 -o grid-p1.png
# 源文件是矢量 PDF 时：列出 8va/cresc./rit. 虚线与 Ped. 实线踏板证据（proposed），再用 crop 逐条核实；8va 与 8vb 同为 "8"，须看线在谱表上/下方
python scripts/page_probe.py vector-spans --pdf score.pdf --page 1 --json
python scripts/page_probe.py crop --pages-dir . --page 1 --bbox 60 60 300 180 --zoom 2 -o crop-p1.png
python scripts/page_probe.py ink-bbox --pages-dir . --page 1 --bbox 60 60 300 180 --json

# 2. 校验、合并并回流审阅
python scripts/agent_facts.py validate --facts agent-page01.json --pages {payload['page_count']} --strict-bbox
python scripts/agent_facts.py merge --parts agent-page*.json --pages {payload['page_count']} --strict-bbox -o facts.json
python scripts/convert.py score.pdf --pages path/to/omr-pages --facts facts.json
```
"""


def prepare(args: argparse.Namespace) -> int:
    pdf = Path(args.pdf).resolve()
    outdir = Path(args.outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    render_dpi = 150 if args.dpi is None else int(args.dpi)
    manifest_dpi = float(render_dpi)
    if args.images:
        source = Path(args.images).resolve()
        images = sorted(source.glob("*.png"))
        if not images:
            raise RuntimeError(f"no PNG images in {source}")
        page_count = len(images)
        if args.dpi is None:
            # ``manifest.json``'s ``dpi`` is what a ``pdf-points`` bbox is converted with later, so
            # it has to describe the images in hand, not the resolution the CLI would have rendered
            # at.  Recording the 150 default against 300-dpi copisteria pages shifted every check.
            manifest_dpi = float(image_dpi(images[0]))
    else:
        if not pdf.is_file():
            raise RuntimeError(f"PDF not found: {pdf}")
        page_count = _pdf_pages(pdf) or 0
        images = _render(pdf, outdir, render_dpi)
    if not images:
        raise RuntimeError("no page images were produced")
    from PIL import Image

    pdf_sha256 = sha256_file(pdf) if pdf.is_file() else None
    image_entries: list[dict] = []
    for index, image in enumerate(images, start=1):
        with Image.open(image) as im:
            image_entries.append(
                {
                    "page": index,
                    "path": str(image),
                    "width": im.width,
                    "height": im.height,
                }
            )
    payload = {
        "source": str(pdf),
        "pdf_sha256": pdf_sha256,
        "dpi": manifest_dpi,
        "page_count": len(images),
        "images": image_entries,
    }
    (outdir / "manifest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "instructions.md").write_text(_instructions(payload), encoding="utf-8")
    print(f"prepared {len(images)} page image(s) in {outdir}")
    print(f"instructions: {outdir / 'instructions.md'}")
    do_scaffold = bool(getattr(args, "scaffold", False) or getattr(args, "scaffold_dir", None))
    if do_scaffold:
        scaffold_dir = (
            Path(args.scaffold_dir).resolve()
            if getattr(args, "scaffold_dir", None)
            else outdir / "facts"
        )
        scaffold_dir.mkdir(parents=True, exist_ok=True)
        width = max(2, len(str(len(images))))
        created = 0
        skipped = 0
        for page in range(1, len(images) + 1):
            target = scaffold_dir / f"agent-page{page:0{width}d}.json"
            if target.exists():
                skipped += 1
                continue
            producer: dict[str, object] = {"name": "agent-visual", "pages": [page]}
            if pdf_sha256:
                producer["pdf_sha256"] = pdf_sha256
            skeleton = {
                "producer": producer,
                "credits": [],
                "marks": [],
                "meters": [],
                "parts": [],
                "corrections": [],
                "unresolved": [],
            }
            target.write_text(json.dumps(skeleton, ensure_ascii=False, indent=2), encoding="utf-8")
            created += 1
        suffix = f" ({skipped} existing skipped)" if skipped else ""
        print(f"scaffolded {created} page file(s) in {scaffold_dir}{suffix}")
    return 0 if page_count == 0 or len(images) == page_count else 1


def _bbox_check_gap(images_dir: Path, dets_dir: str | None, page_images: dict, detections) -> str | None:
    """Why the bbox check had nothing to look at, or ``None`` when it did run.

    ``validate_agent_facts_bboxes`` returns ``[]`` both when every bbox is fine and when it had no
    page image to compare against.  Reporting the second case as silence turns the evidence gate
    into a no-op exactly where it matters, so the caller is told which one it got.
    """
    if page_images or detections:
        return None
    where = f"no page images under {images_dir}"
    if dets_dir:
        where += f" and no detections under {dets_dir}"
    return f"bbox check did not run: {where} (unchecked, not clean)"


def validate(args: argparse.Namespace) -> int:
    payload = load_agent_facts(args.facts)
    problems = validate_agent_facts(
        payload, page_count=args.pages, measure_count=args.measures
    )
    images_dir = Path(args.images_dir) if args.images_dir else Path(args.facts).resolve().parent
    page_images = discover_page_images(images_dir)
    detections = discover_detections(args.dets_dir) if args.dets_dir else None
    det_sizes = discover_detection_image_sizes(args.dets_dir) if args.dets_dir else None
    bbox_warnings = validate_agent_facts_bboxes(
        payload,
        page_images=page_images,
        detections=detections,
        detection_image_sizes=det_sizes,
        dpi=args.dpi,
    )
    gap = _bbox_check_gap(images_dir, args.dets_dir, page_images, detections)
    if gap:
        # ``--strict-bbox`` asked for the gate; an empty result would otherwise read as a pass.
        (problems if args.strict_bbox else bbox_warnings).append(gap)
    for problem in problems:
        print(problem)
    for warning in bbox_warnings:
        print(f"warning: {warning}")
    print(f"agent facts: {len(payload.get('credits') or [])} credits, "
          f"{len(payload.get('marks') or [])} marks, "
          f"{len(payload.get('meters') or [])} meters, "
          f"{len(payload.get('parts') or [])} parts, "
          f"{len(payload.get('corrections') or [])} corrections, "
          f"{len(payload.get('unresolved') or [])} unresolved")
    for notice in credit_notices(payload):
        print(f"note: {notice}")
    if problems or (args.strict_bbox and bbox_warnings):
        return 1
    return 0


def expand_parts(values: list[str]) -> tuple[list[Path], list[str]]:
    """Expand a directory or a shell-style pattern; PowerShell does not expand globs itself.

    The documented call is ``merge --parts review/facts/agent-page*.json``.  On Windows the
    literal pattern reaches argparse, so a plain ``Path`` would fail with "file not found".
    A directory is accepted too because that is what the review workflow already has.
    """
    expanded: list[Path] = []
    unmatched: list[str] = []
    for value in values:
        path = Path(value)
        if path.is_dir():
            found = sorted(path.glob("agent-page*.json")) or sorted(path.glob("*.json"))
            if found:
                expanded.extend(found)
            else:
                unmatched.append(value)
        elif any(token in value for token in "*?["):
            matches = sorted(Path(match) for match in glob.glob(value))
            if matches:
                expanded.extend(matches)
            else:
                unmatched.append(value)
        else:
            expanded.append(path)
    unique: list[Path] = []
    for path in expanded:
        if path not in unique:
            unique.append(path)
    return unique, unmatched


def merge(args: argparse.Namespace) -> int:
    if args.pages is None and not args.allow_missing_pages:
        print("merge requires --pages N unless --allow-missing-pages is explicit")
        return 1
    paths, unmatched = expand_parts(args.parts)
    if unmatched:
        for value in unmatched:
            print(f"no file matched: {value}")
        return 1
    if not paths:
        print("no agent page files to merge")
        return 1
    parts = []
    for path in paths:
        payload = normalize_agent_facts(load_agent_facts(path))
        problems = validate_agent_facts(payload, page_count=args.pages, measure_count=args.measures)
        if problems:
            for problem in problems:
                print(f"{path}: {problem}")
            return 1
        parts.append(payload)
    merged = merge_agent_facts(parts)
    images_dir = Path(args.images_dir) if args.images_dir else paths[0].resolve().parent
    page_images = discover_page_images(images_dir)
    detections = discover_detections(args.dets_dir) if args.dets_dir else None
    det_sizes = discover_detection_image_sizes(args.dets_dir) if args.dets_dir else None
    bbox_warnings = validate_agent_facts_bboxes(
        merged,
        page_images=page_images,
        detections=detections,
        detection_image_sizes=det_sizes,
        dpi=args.dpi,
    )
    gap = _bbox_check_gap(images_dir, args.dets_dir, page_images, detections)
    if gap:
        bbox_warnings.append(gap)
    for warning in bbox_warnings:
        print(f"warning: {warning}")
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")

    covered = sorted(merged["producer"].get("pages") or [])
    missing_pages = []
    if args.pages:
        missing_pages = [page for page in range(1, args.pages + 1) if page not in covered]
    corrections_path = destination.with_name(destination.stem + "-corrections.json")
    corrections_path.write_text(
        json.dumps(merged.get("corrections") or [], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = {
        "expected_pages": args.pages,
        "covered_pages": covered,
        "missing_pages": missing_pages,
        "credits": len(merged.get("credits") or []),
        "marks": len(merged.get("marks") or []),
        "unresolved": merged.get("unresolved") or [],
        "corrections": merged.get("corrections") or [],
        "bbox_warnings": bbox_warnings,
        "complete": not missing_pages and not merged.get("unresolved"),
    }
    report_path = destination.with_name(destination.stem + "-report.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {destination}")
    print(f"corrections: {corrections_path}")
    print(f"review report: {report_path}")
    for notice in credit_notices(merged):
        print(f"note: {notice}")
    if args.strict_bbox and bbox_warnings:
        return 1
    if missing_pages:
        print(f"missing reviewed pages: {missing_pages}")
        if not args.allow_missing_pages:
            print("refusing incomplete page coverage (use --allow-missing-pages to override)")
            return 1
    return 0


def draft_marks(args: argparse.Namespace) -> int:
    """List the printed marks of a vector PDF (or scan dets under ``--scan``) against ``score.musicxml``."""
    if getattr(args, "scan", False):
        if not args.dets_dir:
            raise ValueError("--scan requires --dets-dir")
        from scorepipe.scan_draft import draft_scan_symbols

        result = draft_scan_symbols(
            pdf=Path(args.pdf) if args.pdf else None,
            pages_dir=Path(args.pages_dir),
            dets_dir=Path(args.dets_dir),
            musicxml=Path(args.musicxml),
            musicxml_dir=args.musicxml_dir,
            pages=sorted(set(args.page)) if args.page else None,
            printed_offset=args.printed_offset,
            min_conf=float(getattr(args, "min_conf", 0.30)),
            symbols_outdir=getattr(args, "symbols_out", None),
            patches_out=getattr(args, "patches_out", None),
        )
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        summary = result["summary"]
        print(
            f"scan draft: {summary['total']} symbol(s); verdict {summary['by_verdict']}; "
            f"kind {summary['by_kind']}; {summary['proposed_patches']} proposed patch(es)"
        )
        print(f"report: {output}")
        if args.patches_out:
            print(f"patches: {args.patches_out}")
        return 0

    from scorepipe.marks_draft import UNASSIGNED_CREDIT, draft_pages

    pdf = Path(args.pdf)
    result = draft_pages(
        pdf=pdf,
        pages_dir=Path(args.pages_dir),
        dets_dir=args.dets_dir,
        musicxml_dir=args.musicxml_dir,
        musicxml=Path(args.musicxml),
        printed_offset=args.printed_offset,
        pages=set(args.page) if args.page else None,
        pdftotext=args.pdftotext,
        pdftocairo=getattr(args, "pdftocairo", None),
    )
    result["source_pdf"] = {"path": str(pdf), "sha256": sha256_file(pdf)}
    result["printed_offset"] = args.printed_offset
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    offset = args.printed_offset
    for entry in result["entries"]:
        measure = entry["measure"]
        label = f"m{measure}" if measure is not None else "m?"
        if measure is not None and offset and entry.get("printed_measure"):
            label += f" (print {entry['printed_measure']})"
        print(
            f"p{entry['page']} {label:16s} {entry['kind']:11s} {entry['text']!r:22s} "
            f"{entry['state']:16s} -> {entry['action']}"
        )
    summary = result["summary"]
    print(
        f"summary: {summary['total']} mark(s); state {summary['by_state']}; kind {summary['by_kind']}; "
        f"{len(summary['todo'])} to act on"
    )
    for credit in result.get("credits") or []:
        note = "  (names no role: type it yourself)" if credit["type"] == UNASSIGNED_CREDIT else ""
        print(f"p{credit['page']} {'credit':16s} {credit['type']:11s} {credit['text']!r}{note}")
    for warning in result["warnings"]:
        print(f"warning: {warning}")

    written = 0
    if args.facts_out:
        target = Path(args.facts_out)
        target.mkdir(parents=True, exist_ok=True)
        by_page: dict[int, list[dict]] = {}
        for entry in result["entries"]:
            # Every text-shaped proposal goes into the page file, including the ones that still
            # ask for a crop (``confirm-then-add-fact``: a rehearsal letter, a gradual word, a
            # line word).  Leaving those out is what forced the reviewer to merge them by hand.
            # A dynamic is notation and is applied through a patch, never written as a plain word.
            if entry["action"] not in ("add-fact", "confirm-then-add-fact"):
                continue
            if entry["kind"] == "dynamic":
                continue
            mark = dict(entry["suggested"])
            if entry["action"] == "confirm-then-add-fact":
                # Review state, not claim data: merge drops it again (scorepipe.agent_facts).
                mark["needs_confirmation"] = True
            by_page.setdefault(entry["page"], []).append(mark)
        credits_by_page: dict[int, list[dict]] = {}
        for credit in result.get("credits") or []:
            # A line that names no role is not written anywhere: its slot is the reviewer's call.
            if credit["type"] == UNASSIGNED_CREDIT:
                continue
            credits_by_page.setdefault(credit["page"], []).append(
                {key: value for key, value in credit.items() if key != "status"}
            )
        # A page with nothing to suggest still needs its file: ``merge --pages N`` refuses partial
        # coverage, so writing only the pages that had suggestions left the set unmergeable.
        pages = (
            list(result.get("pages") or [])
            + [page for page in by_page if page not in (result.get("pages") or [])]
            + [page for page in credits_by_page if page not in (result.get("pages") or [])]
        )
        for page_number in sorted(set(pages)):
            marks = by_page.get(page_number, [])
            credits = credits_by_page.get(page_number, [])
            path = target / f"agent-page{page_number:02d}.json"
            if path.exists():
                print(
                    f"kept existing {path} (merge the suggestions in with "
                    f"`python scripts/agent_facts.py promote --draft {output} --page {page_number} --index N`)"
                )
                continue
            payload = {
                "producer": {"name": "agent-visual", "pages": [page_number], "pdf_sha256": result["source_pdf"]["sha256"]},
                "credits": credits,
                "marks": marks,
                **({"numbering": {"printed_offset": offset}} if offset else {}),
            }
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            written += 1
            needs_confirmation = sum(1 for mark in marks if mark.get("needs_confirmation"))
            print(
                f"wrote {path} ({len(marks)} suggested mark(s), {len(credits)} credit(s), "
                f"{needs_confirmation} need confirmation)"
            )
    print(f"report: {output}")
    low = sum(1 for entry in result["entries"] if entry["confidence"] == "low")
    if low:
        print(f"{low} entr{'y' if low == 1 else 'ies'} to confirm by eye before acting (not a failure)")
    # A draft normally contains entries that still need a look, so a non-zero exit is opt-in:
    # ``draft && validate`` must not break just because a mark was placed in a repaired cell.
    if args.fail_on_low_confidence and low:
        return 1
    return 0


def _page_file_name(page: int) -> str:
    return f"agent-page{page:02d}.json"


def _draft_pdf_sha256(payload: dict) -> str | None:
    """The source PDF digest a draft recorded (``producer.pdf_sha256`` or ``source_pdf.sha256``)."""
    producer = payload.get("producer")
    if isinstance(producer, dict) and isinstance(producer.get("pdf_sha256"), str):
        return producer["pdf_sha256"]
    source = payload.get("source_pdf")
    if isinstance(source, dict) and isinstance(source.get("sha256"), str):
        return source["sha256"]
    return None


def promote(args: argparse.Namespace) -> int:
    """Copy one confirmed entry of a draft into its page file (the merge-by-hand step, scripted)."""
    draft_path = Path(args.draft)
    if not draft_path.is_file():
        print(f"error: draft not found: {draft_path}", file=sys.stderr)
        return 1
    try:
        payload = load_agent_facts(draft_path)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read draft {draft_path}: {exc}", file=sys.stderr)
        return 1
    entries = payload.get("entries")
    if not isinstance(entries, list):
        print(f"error: {draft_path} has no 'entries' array (is it a draft file?)", file=sys.stderr)
        return 1
    total = len(entries)
    if not 0 <= args.index < total:
        print(
            f"error: --index {args.index} is out of range (the draft has {total} entries, 0..{total - 1})",
            file=sys.stderr,
        )
        return 1
    entry = entries[args.index]
    if not isinstance(entry, dict):
        print(f"error: draft entry #{args.index} is not an object", file=sys.stderr)
        return 1
    description = f"#{args.index} ({entry.get('kind')} {entry.get('text')!r})"
    output = (
        Path(args.output)
        if args.output
        else draft_path.resolve().parent / _page_file_name(args.page)
    )
    if args.drop:
        print(f"dropped draft entry {description}: nothing recorded")
        return 0
    page_entries = [
        item for item in entries if isinstance(item, dict) and item.get("page") == args.page
    ]
    if not page_entries and not output.is_file():
        print(
            f"error: page {args.page} has no draft entries and {output} does not exist; "
            "check --page (or -o for another page file)",
            file=sys.stderr,
        )
        return 1
    suggested = entry.get("suggested")
    if not isinstance(suggested, dict):
        print(f"error: draft entry {description} has no suggested fact; nothing to promote", file=sys.stderr)
        return 1
    if "op" in suggested:
        print(
            f"error: draft entry {description} proposes the notation patch {suggested['op']!r}, "
            "not a facts mark; apply it with scripts/notation_patches.py",
            file=sys.stderr,
        )
        return 1
    # ``status`` and ``needs_confirmation`` are draft review state; a page file holds claims.
    fact = {
        key: value for key, value in suggested.items() if key not in ("status", "needs_confirmation")
    }
    # A hand-written draft may carry the evidence box on the entry rather than on its suggestion.
    for key in ("bbox", "bbox_space"):
        if key not in fact and entry.get(key) is not None:
            fact[key] = entry[key]
    if not fact.get("evidence") and entry.get("evidence"):
        fact["evidence"] = entry["evidence"]
    if args.measure is not None:
        fact["measure"] = args.measure
    if args.beat is not None:
        fact["beat"] = args.beat
    if fact.get("beat") is None:
        fact.pop("beat", None)
    measure = fact.get("measure")
    if not isinstance(measure, int) or isinstance(measure, bool) or measure < 1:
        print(f"error: draft entry {description} has no measure; pass --measure M", file=sys.stderr)
        return 1
    if output.is_file():
        try:
            page_payload = load_agent_facts(output)
        except (OSError, ValueError) as exc:
            print(f"error: cannot read page file {output}: {exc}", file=sys.stderr)
            return 1
        if not isinstance(page_payload, dict):
            print(f"error: page file {output} is not a facts object", file=sys.stderr)
            return 1
    else:
        page_payload = {
            "credits": [],
            "marks": [],
            "meters": [],
            "parts": [],
            "corrections": [],
            "unresolved": [],
        }
    if not isinstance(page_payload.get("producer"), dict):
        producer: dict[str, object] = {"name": "agent-visual", "pages": [args.page]}
        sha256 = _draft_pdf_sha256(payload)
        if sha256:
            producer["pdf_sha256"] = sha256
        page_payload = {"producer": producer, **page_payload}
    marks = page_payload.setdefault("marks", [])
    if not isinstance(marks, list):
        print(f"error: {output}: marks must be an array", file=sys.stderr)
        return 1
    marks.append(fact)
    problems = validate_agent_facts(page_payload)
    if problems:
        for problem in problems:
            print(f"error: {output}: {problem}", file=sys.stderr)
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(page_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"promoted draft entry {description} into {output} ({len(marks)} mark(s) on page {args.page})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare/validate/merge agent visual facts")
    add_version_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="render source PDF pages and write instructions")
    prep.add_argument("--pdf", required=True)
    prep.add_argument("--outdir", required=True)
    prep.add_argument("--images", help="use an existing PNG directory instead of rendering")
    prep.add_argument(
        "--dpi",
        type=float,
        default=None,
        help="page-image resolution: the PDF render resolution (default 150), or what --images were "
        "rendered at when they carry no pHYs (default: measured from the images)",
    )
    prep.add_argument(
        "--scaffold",
        action="store_true",
        help="write empty schema-valid agent-pageNN.json skeletons (never overwrites existing files)",
    )
    prep.add_argument(
        "--scaffold-dir",
        help="directory for scaffolded agent-pageNN.json files (default: <outdir>/facts; implies --scaffold)",
    )
    prep.set_defaults(func=prepare)

    check = sub.add_parser("validate", help="check page/evidence fields")
    check.add_argument("--facts", required=True)
    check.add_argument("--pages", type=int)
    check.add_argument("--measures", type=int)
    check.add_argument("--images-dir", help="directory of rendered page PNGs for bbox ink check")
    check.add_argument("--dets-dir", help="directory of *_pNN.dets_*.json for bbox detection check")
    check.add_argument(
        "--dpi",
        type=float,
        default=None,
        help="page-image resolution a pdf-points bbox is converted with (default: read the PNG "
        "pHYs, 150 when it carries none; copisteria page images are 300)",
    )
    check.add_argument("--strict-bbox", action="store_true", help="treat bbox ink/detection warnings as errors")
    check.set_defaults(func=validate)

    combine = sub.add_parser("merge", help="merge page/part JSON files")
    combine.add_argument("--parts", nargs="+", required=True)
    combine.add_argument("-o", "--output", required=True)
    combine.add_argument("--pages", type=int)
    combine.add_argument("--measures", type=int)
    combine.add_argument("--images-dir", help="directory of rendered page PNGs for bbox ink check")
    combine.add_argument("--dets-dir", help="directory of *_pNN.dets*.json for bbox detection check")
    combine.add_argument(
        "--dpi",
        type=float,
        default=None,
        help="page-image resolution a pdf-points bbox is converted with (default: read the PNG "
        "pHYs, 150 when it carries none; copisteria page images are 300)",
    )
    combine.add_argument("--strict-bbox", action="store_true", help="treat bbox ink/detection warnings as errors")
    combine.add_argument("--allow-missing-pages", action="store_true")
    combine.set_defaults(func=merge)

    draft = sub.add_parser(
        "draft",
        help="vector PDF: list every printed mark from the text layer, place it in its bar and say "
        "whether the OMR already has it (proposed; nothing is injected)",
    )
    draft.add_argument("--pdf", required=True)
    draft.add_argument("--pages-dir", required=True, help="directory of page images (review/facts)")
    draft.add_argument("--dets-dir", help="directory of *_pNN.dets_*.json (barline detections)")
    draft.add_argument("--musicxml-dir", help="per-page OMR MusicXML (numbers the bars like the score)")
    draft.add_argument("--musicxml", required=True, help="merged/repaired score.musicxml to compare against")
    draft.add_argument("--page", type=int, action="append", help="only this page (repeatable)")
    draft.add_argument("--printed-offset", type=int, default=0, help="delivered measure minus printed measure")
    draft.add_argument("--pdftotext", help="path to poppler's pdftotext (default: PATH)")
    draft.add_argument("--pdftocairo", help="path to poppler's pdftocairo (default: PATH)")
    draft.add_argument("-o", "--output", required=True, help="draft JSON")
    draft.add_argument(
        "--facts-out",
        help=(
            "also write one agent-pageNN.json per page holding every suggested fact, including "
            "the confirm-then-add-fact ones (marked needs_confirmation: true); existing files are "
            "never overwritten, and a page with no suggestion gets an empty file so `merge --pages N` "
            "still covers it"
        ),
    )
    draft.add_argument(
        "--scan",
        action="store_true",
        help="scan mode: reconcile OMR detections (dets) against score.musicxml instead of a PDF text layer",
    )
    draft.add_argument(
        "--patches-out",
        help="with --scan: also write proposed patches JSON (dynamic/pedal/wedge/fermata)",
    )
    draft.add_argument(
        "--symbols-out",
        help="with --scan: directory to write per-page draft-symbols/page-NN.json audit files",
    )
    draft.add_argument(
        "--min-conf",
        type=float,
        default=0.30,
        help="with --scan: minimum detection confidence before marking doubtful (default 0.30)",
    )
    draft.add_argument(
        "--fail-on-low-confidence",
        action="store_true",
        help="exit 1 when any entry still needs a look (default: exit 0; a draft normally has some)",
    )
    draft.set_defaults(func=draft_marks)

    promote_parser = sub.add_parser(
        "promote",
        help="copy one confirmed draft entry into its agent-pageNN.json (by 0-based draft index)",
    )
    promote_parser.add_argument("--draft", required=True, help="draft JSON written by `draft`")
    promote_parser.add_argument("--page", type=int, required=True, help="page whose file receives the entry")
    promote_parser.add_argument("--index", type=int, required=True, help="0-based index in the draft entries list")
    promote_parser.add_argument("--measure", type=int, help="override the draft measure")
    promote_parser.add_argument("--beat", type=float, help="override the draft beat (0 is honoured)")
    promote_parser.add_argument(
        "--drop",
        action="store_true",
        help="record nothing and exit 0 (the rejected-proposal path; no file is created)",
    )
    promote_parser.add_argument(
        "-o",
        "--output",
        help="page file to write (default: <draft dir>/agent-pageNN.json)",
    )
    promote_parser.set_defaults(func=promote)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
