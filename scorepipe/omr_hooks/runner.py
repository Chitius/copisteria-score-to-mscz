"""Standalone entry point executed by the OMR interpreter to run copisteria with hooks."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _ensure_repo_on_sys_path() -> None:
    """Append the repository root to ``sys.path`` so ``scorepipe.omr_hooks`` is importable.

    Appended rather than prepended so the OMR interpreter's own packages and working
    directory remain ahead of the scorepipe repository when resolving ``copisteria``.
    """
    repo_root = str(Path(__file__).resolve().parents[2])
    normalized = os.path.normcase(os.path.abspath(repo_root))
    if not any(
        os.path.normcase(os.path.abspath(entry or ".")) == normalized for entry in sys.path
    ):
        sys.path.append(repo_root)


def main(argv: list[str] | None = None) -> int:
    """Install runtime hooks (unless disabled via ``SCOREPIPE_NO_OMR_HOOKS``) and run pipeline."""
    _ensure_repo_on_sys_path()
    threads_raw = os.environ.get("SCOREPIPE_OMR_THREADS", "").strip()
    if threads_raw.isdigit() and int(threads_raw) >= 1:
        try:
            import torch

            torch.set_num_threads(int(threads_raw))
        except Exception:
            pass

    from copisteria import pipeline
    from scorepipe.omr_hooks import install_hooks

    if os.environ.get("SCOREPIPE_NO_OMR_HOOKS", "").strip().lower() not in ("1", "true", "yes"):
        install_hooks()
    if os.environ.get("SCOREPIPE_OMR_SHARD", "").strip().lower() in ("1", "true", "yes"):
        if hasattr(pipeline, "index"):
            pipeline.index = lambda *_args, **_kwargs: None
    result = pipeline.main(argv)
    return 0 if result is None else int(result)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
