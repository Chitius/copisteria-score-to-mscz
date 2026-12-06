# Documentation map

| Document | Use |
|---|---|
| [`../README.md`](../README.md) | user-facing guide (English): demo, install, review, limits |
| [`../README_ZH.md`](../README_ZH.md) | the same guide in Chinese |
| [`../SKILL.md`](../SKILL.md) | operator contract: setup, OMR, review, delivery |
| [`../AGENTS.md`](../AGENTS.md) | developer/agent contract: architecture red lines, measured traps |
| [`DEVELOPMENT.md`](DEVELOPMENT.md) | developer overview: architecture, workflow, flags, limitations |
| [`../references/environment.md`](../references/environment.md) | preflight and environment variables |
| [`../references/omr.md`](../references/omr.md) | page contract and OMR integration |
| [`../references/facts.md`](../references/facts.md) | facts schema and agent visual workflow |
| [`../references/agent-review.md`](../references/agent-review.md) | agent review/proposal protocol |
| [`../references/notation-patches.md`](../references/notation-patches.md) | constrained notation patches and range review |
| [`../references/review.md`](../references/review.md) | page-wise review loop, report contract and blocking policy |
| [`../references/troubleshooting.md`](../references/troubleshooting.md) | MuseScore import crashes and bisection |
| [`../references/delivery.md`](../references/delivery.md) | delivery checklist and known limitations |
| [`../scripts/preflight.py`](../scripts/preflight.py) | dependency probe, `--doctor`, writes `env.local.json` |
| [`../scripts/convert.py`](../scripts/convert.py) | PDF → OMR → merged MusicXML/`.mscz` draft |
| [`../scripts/agent_facts.py`](../scripts/agent_facts.py) | prepare/validate/merge agent visual facts |
| [`../scripts/review.py`](../scripts/review.py) | page-wise review → pipeline → render report |
| [`../scripts/review_sheet.py`](../scripts/review_sheet.py) | measure-level comparison sheets (`review-sheets.pdf`) |
| [`../scripts/review_confidence.py`](../scripts/review_confidence.py) | symbol-confidence heat map |
| [`../scripts/notation_patches.py`](../scripts/notation_patches.py) | map anchors and apply constrained patches |
| [`../scripts/page_probe.py`](../scripts/page_probe.py) | page/measure probes, crops, triage packets |
| [`../schemas/facts.schema.json`](../schemas/facts.schema.json) | agent-facts JSON schema |
| [`../schemas/notation-patches.schema.json`](../schemas/notation-patches.schema.json) | notation-patch JSON schema |
| [`DESIGN.md`](DESIGN.md) | compiler-style pipeline architecture and invariants |
| [`images/`](images/) | demo images referenced by the root README(s); no separate guide file |
