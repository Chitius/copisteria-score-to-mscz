"""Make the repository root and the tests directory importable without an install.

``python -m pytest`` from the repository root puts the root on ``sys.path`` by itself, which is why
``from scripts import ...`` works there; a bare ``pytest tests`` (or an IDE run) does not, and the
collection then fails before a single test runs.  The tests also import their shared helpers as
``from support import ...``, which needs this directory on the path.
"""

from __future__ import annotations

import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent

for entry in (ROOT, TESTS):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))
