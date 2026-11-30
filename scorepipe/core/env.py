"""One environment contract for every operator script.

``preflight.py --save`` writes ``env.local.json`` once and every later command reads it back.  The
precedence is fixed by AGENTS.md ("环境配置一致性"):

    CLI flag > environment variable > env.local.json > autodetect

This module is the only place that decides what an env file is, where the autodetected one lives,
and how a value is picked.  It used to be copied into ``preflight.py``, ``convert.py``,
``review.py`` and ``review_sheet.py``; the copies drifted (``convert.py`` read the env file before
the environment for one release), which is exactly what one module prevents.

An *autodetected* file that does not exist means "no saved defaults" and yields ``{}``; an
explicitly named ``--env`` that does not exist is a typo and each script rejects it with
``error: env file not found: <path>`` before this module is called (``review.py`` reports it through
``argparse`` for exit code 2, the others print to stderr and return 1).
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def default_env_file(start: str | Path) -> Path | None:
    """``env.local.json`` beside the caller (cwd), else beside the repository ``start``."""
    for candidate in (Path.cwd() / "env.local.json", Path(start) / "env.local.json"):
        if candidate.is_file():
            return candidate
    return None


def load_env(path: str | Path | None) -> dict:
    """Read ``--save``'s file; missing, unreadable or non-object content means "no defaults".

    Tolerant on purpose: an env file is a convenience, never the reason a delivery stops.  A
    malformed file therefore behaves like a missing autodetected one (``{}``), and the CLI flag or
    environment variable that the operator did pass still wins.
    """
    if not path:
        return {}
    source = Path(path)
    if not source.is_file():
        return {}
    try:
        payload = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def pick(explicit: str | None, variable: str, config: dict, key: str) -> str | None:
    """Explicit flag > environment variable > env file > nothing (the caller autodetects).

    The env file is a saved default, never an override of the shell that launched the run.
    """
    return explicit or os.environ.get(variable) or (config.get(key) or None)
