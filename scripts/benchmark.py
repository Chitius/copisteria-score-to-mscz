"""Evaluate OMR/repair MusicXML accuracy against ground-truth MusicXML or MSCZ scores."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scorepipe.benchmark import evaluate_pair, evaluate_suite, format_comparison_markdown  # noqa: E402
from scorepipe.console import harden_stdout  # noqa: E402

harden_stdout()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark candidate MusicXML against ground-truth scores")
    parser.add_argument("--golden", help="ground-truth .musicxml / .mscz path (single-pair mode)")
    parser.add_argument("--candidate", help="candidate .musicxml path (single-pair mode)")
    parser.add_argument("--baseline", help="optional baseline .musicxml or suite JSON for comparison")
    parser.add_argument("--manifest", help="JSON list of {name, golden, candidate} pairs")
    parser.add_argument("--musescore", help="optional MuseScore 4 executable for .mscz conversion")
    parser.add_argument("--json", action="store_true", help="print JSON output")
    parser.add_argument("-o", "--output", help="write JSON report to path")
    args = parser.parse_args(argv)

    if args.manifest:
        pairs = json.loads(Path(args.manifest).read_text(encoding="utf-8-sig"))
        cand_suite = evaluate_suite(pairs, musescore=args.musescore)
        if args.baseline:
            base_pairs = json.loads(Path(args.baseline).read_text(encoding="utf-8-sig"))
            base_suite = evaluate_suite(base_pairs, musescore=args.musescore)
            out = {"baseline": base_suite, "candidate": cand_suite}
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(format_comparison_markdown(base_suite, cand_suite))
        else:
            out = cand_suite
            print(json.dumps(out, ensure_ascii=False, indent=2))
        if args.output:
            Path(args.output).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    if not args.golden or not args.candidate:
        parser.error("provide either --manifest or both --golden and --candidate")

    cand_res = evaluate_pair(args.golden, args.candidate, musescore=args.musescore)
    if args.baseline:
        base_res = evaluate_pair(args.golden, args.baseline, name=cand_res["name"], musescore=args.musescore)
        out = {"baseline": base_res, "candidate": cand_res}
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(
                format_comparison_markdown(
                    {"scores": [base_res], "macro_avg": {
                        "pitch_onset_f1": base_res["pitch_onset"]["f1"],
                        "pitch_onset_duration_f1": base_res["pitch_onset_duration"]["f1"],
                        "total_verifiers": base_res["verifier_total"],
                        "clean_measure_pct": base_res["clean_measure_pct"],
                    }},
                    {"scores": [cand_res], "macro_avg": {
                        "pitch_onset_f1": cand_res["pitch_onset"]["f1"],
                        "pitch_onset_duration_f1": cand_res["pitch_onset_duration"]["f1"],
                        "total_verifiers": cand_res["verifier_total"],
                        "clean_measure_pct": cand_res["clean_measure_pct"],
                    }},
                )
            )
    else:
        out = cand_res
        print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.output:
        Path(args.output).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
