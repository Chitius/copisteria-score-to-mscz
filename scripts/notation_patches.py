"""Agent-facing helpers for constrained notation patches.

`map` gives the agent a stable anchor list; `apply` validates and writes MusicXML. The scorepipe CLI
also accepts the same patch file with `--patches`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scorepipe.bbox_probe import (  # noqa: E402
    discover_detection_image_sizes,
    discover_detections,
    discover_page_images,
)
from scorepipe.cliargs import add_version_argument  # noqa: E402
from scorepipe.console import harden_stdout  # noqa: E402
from scorepipe.core.document import Document  # noqa: E402
from scorepipe.review_excerpt import check_source_hashes, sha256_file  # noqa: E402
from scorepipe.corrections import (  # noqa: E402
    apply_corrections,
    check_corrections_in_order,
    load_corrections,
    save_corrections,
    verify_corrections,
)
from scorepipe.notation_patches import (  # noqa: E402
    SUPPORTED_PATCH_OPS,
    apply_patches,
    describe_retracted_spans,
    load_patches,
    score_map,
    validate_patch_bboxes,
    validate_patches,
    verify_patches,
)

harden_stdout()


def _index_values(token: str) -> list[int]:
    """One ``--indices`` token as the indices it names: ``3``, ``0-17`` or ``0,2,5``.

    Promoting a whole proposal set is the common case, and counting the entries to type each one
    is how an index gets left out (an unaccepted patch then fails a later pipeline run).
    """
    values: list[int] = []
    for piece in str(token).split(","):
        piece = piece.strip()
        if not piece:
            continue
        if piece.isdigit():
            values.append(int(piece))
            continue
        start, separator, end = piece.partition("-")
        if separator and start.strip().isdigit() and end.strip().isdigit():
            low, high = int(start), int(end)
            if high < low:
                raise argparse.ArgumentTypeError(f"reversed range {piece!r}")
            values.extend(range(low, high + 1))
            continue
        raise argparse.ArgumentTypeError(f"not an index or an index range: {piece!r}")
    return values


def _patch_indices(token: str) -> list[int]:
    return _index_values(token)


def _print_retracted_spans(trace: list[dict]) -> None:
    """Print every span retracted by a patch."""
    for note in describe_retracted_spans(trace):
        print(note)


def make_map(doc: Document) -> dict:
    return score_map(doc)


def _load(path: str) -> Document:
    """Load MusicXML, turning an unreadable file into an operator-facing error."""
    try:
        return Document.load(path)
    except (ElementTree.ParseError, OSError) as error:
        raise RuntimeError(f"cannot read {path}: not a valid MusicXML file ({error})") from None


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except (RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Map/apply constrained notation patches and corrections. "
            "Check existing OMR marks with 'page_probe.py survey' / 'directions' before adding dynamic/ottava patches."
        )
    )
    add_version_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    mapping = sub.add_parser("map", help="write note anchors for an agent")
    mapping.add_argument("--input", required=True)
    mapping.add_argument("-o", "--output", required=True)
    apply = sub.add_parser("apply", help="apply a patch or corrections file to MusicXML")
    apply.add_argument("--input", required=True)
    apply_group = apply.add_mutually_exclusive_group(required=True)
    apply_group.add_argument("--patches", help="notation patches JSON")
    apply_group.add_argument("--corrections", help="facts.json or corrections JSON")
    apply.add_argument("--dry-run", action="store_true", help="validate and report changes without writing")
    apply.add_argument("--images-dir", help="directory of rendered page PNGs for bbox ink check")
    apply.add_argument("--dets-dir", help="directory of *_pNN.dets*.json for bbox detection check")
    apply.add_argument("--pdf", help="optional source PDF for source_pdf_sha256 verification")
    apply.add_argument("--dpi", type=float, default=None,
                       help="page PNG DPI for pdf-points bboxes (default: infer from the PNG, else 150)")
    apply.add_argument("--strict-bbox", action="store_true", help="treat bbox ink/detection warnings as errors")
    apply.add_argument("-o", "--output", required=True)
    accept = sub.add_parser("accept", help="promote proposed patches or corrections to accepted")
    accept_group = accept.add_mutually_exclusive_group(required=True)
    accept_group.add_argument("--patches", help="notation patches JSON")
    accept_group.add_argument("--corrections", help="facts.json or corrections JSON")
    accept.add_argument("--musicxml", required=True)
    accept.add_argument("--pdf", help="optional source PDF for source_pdf_sha256 verification")
    accept.add_argument(
        "--indices",
        nargs="+",
        type=_patch_indices,
        required=True,
        help="patch (or correction) indices to promote: 0, 0-17, or 0,2,5",
    )
    accept.add_argument("--reviewer", required=True)
    accept.add_argument("-o", "--output", required=True)
    args = parser.parse_args(argv)
    if args.command == "accept":
        # ``--indices`` accepts ranges, so each token arrives as the list it named.
        args.indices = [index for chunk in args.indices for index in chunk]

    if args.command == "accept":
        duplicates = sorted({index for index in args.indices if args.indices.count(index) > 1})
        if duplicates:
            print("duplicate index: " + ", ".join(str(index) for index in duplicates))
            return 1
        doc = _load(args.musicxml) if args.musicxml else None
        xml_sha = sha256_file(args.musicxml) if args.musicxml else None
        pdf_sha = sha256_file(args.pdf) if getattr(args, "pdf", None) else None
        if args.corrections:
            items, envelope = load_corrections(args.corrections)
            if isinstance(envelope, dict):
                hash_errors = check_source_hashes(envelope, pdf_sha256=pdf_sha, musicxml_sha256=xml_sha)
                if hash_errors:
                    for err in hash_errors:
                        print(err)
                    return 1
            for index in args.indices:
                if not 0 <= index < len(items):
                    print(f"correction index out of range: {index}")
                    return 1
                items[index]["status"] = "accepted"
                items[index]["accepted_by"] = args.reviewer
            accepted_subset = [items[index] for index in args.indices]
            problems = check_corrections_in_order(accepted_subset, doc)
            if problems:
                for problem in problems:
                    print(problem)
                return 1
            preview = Document(ElementTree.fromstring(ElementTree.tostring(doc.root)))
            apply_corrections(preview, accepted_subset)
            verify_problems = verify_corrections(preview, accepted_subset)
            if verify_problems:
                for problem in verify_problems:
                    print(problem)
                return 1
            save_corrections(args.output, items, envelope)
            print(f"wrote {args.output}")
            return 0
        payload = load_patches(args.patches)
        hash_errors = check_source_hashes(payload, pdf_sha256=pdf_sha, musicxml_sha256=xml_sha)
        if hash_errors:
            for err in hash_errors:
                print(err)
            return 1
        patches = payload.get("patches") or []
        for index in args.indices:
            if not 0 <= index < len(patches):
                print(f"patch index out of range: {index}")
                return 1
            patch = patches[index]
            if patch.get("op") not in SUPPORTED_PATCH_OPS:
                print(f"patches[{index}] has unsupported op {patch.get('op')!r}")
                return 1
            patch["status"] = "accepted"
            patch["accepted_by"] = args.reviewer
        # Only the promoted subset must satisfy ``require_acceptance``; the rest of the payload stays
        # proposed and is written back untouched, exactly like the --corrections branch above.
        accepted_subset = [patches[index] for index in args.indices]
        subset_payload = {**payload, "patches": accepted_subset}
        problems = validate_patches(subset_payload, doc, require_acceptance=True)
        if problems:
            for problem in problems:
                print(problem)
            return 1
        pending = len(patches) - len(accepted_subset)
        if pending:
            print(
                f"note: {pending} patch(es) stay proposed; a pipeline run reads this file as "
                "incomplete until they are accepted or removed"
            )
        # Prove the promotion on a copy: an anchor pair whose start/stop cannot be written at
        # this beat (a dense multi-voice bar, a duplicate mark) must fail here rather than
        # inside a full review run that has already spent minutes on the pipeline.
        preview = Document(ElementTree.fromstring(ElementTree.tostring(doc.root)))
        apply_patches(preview, subset_payload)
        verify_problems = verify_patches(preview, subset_payload)
        if verify_problems:
            for problem in verify_problems:
                print(problem)
            return 1
        Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.output}")
        return 0

    if args.command == "map":
        doc = _load(args.input)
        payload = make_map(doc)
        payload["musicxml_sha256"] = sha256_file(args.input)
        Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.output}")
        return 0

    doc = _load(args.input)
    xml_sha = sha256_file(args.input)
    pdf_sha = sha256_file(args.pdf) if getattr(args, "pdf", None) else None
    if args.corrections:
        items, envelope = load_corrections(args.corrections)
        if isinstance(envelope, dict):
            hash_errors = check_source_hashes(envelope, pdf_sha256=pdf_sha, musicxml_sha256=xml_sha)
            if hash_errors:
                for err in hash_errors:
                    print(err)
                return 1
        accepted = [item for item in items if item.get("status") == "accepted"]
        problems = check_corrections_in_order(accepted, doc)
        if problems:
            for problem in problems:
                print(problem)
            return 1
        target = (
            Document(ElementTree.fromstring(ElementTree.tostring(doc.root)))
            if args.dry_run
            else doc
        )
        changed = apply_corrections(target, accepted)
        verify_problems = verify_corrections(target, accepted)
        if verify_problems:
            for problem in verify_problems:
                print(problem)
            return 1
        if args.dry_run:
            print(f"dry-run: {changed} correction(s); {args.output} not written")
            return 0
        target.save(args.output)
        print(f"wrote {args.output} ({changed} correction(s))")
        return 0

    payload = load_patches(args.patches)
    hash_errors = check_source_hashes(payload, pdf_sha256=pdf_sha, musicxml_sha256=xml_sha)
    if hash_errors:
        for err in hash_errors:
            print(err)
        return 1
    problems = validate_patches(payload, doc, require_acceptance=True)
    if problems:
        for problem in problems:
            print(problem)
        return 1
    page_images = discover_page_images(args.images_dir) if args.images_dir else None
    detections = discover_detections(args.dets_dir) if args.dets_dir else None
    det_sizes = discover_detection_image_sizes(args.dets_dir) if args.dets_dir else None
    bbox_warnings = validate_patch_bboxes(
        payload,
        page_images=page_images,
        detections=detections,
        detection_image_sizes=det_sizes,
        dpi=args.dpi,
    )
    for warning in bbox_warnings:
        print(f"warning: {warning}")
    if args.strict_bbox and bbox_warnings:
        return 1
    trace: list[dict] = []
    if args.dry_run:
        preview = Document(ElementTree.fromstring(ElementTree.tostring(doc.root)))
        changed = apply_patches(preview, payload, trace=trace)
        _print_retracted_spans(trace)
        print(f"dry-run: {changed} patch change(s); {args.output} not written")
        return 0
    changed = apply_patches(doc, payload, trace=trace)
    _print_retracted_spans(trace)
    verify_problems = verify_patches(doc, payload)
    if verify_problems:
        for problem in verify_problems:
            print(problem)
        return 1
    doc.save(args.output)
    print(f"wrote {args.output} ({changed} patch changes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
