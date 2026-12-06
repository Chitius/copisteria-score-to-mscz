"""Per-symbol confidence scoring and suspect classification."""

from __future__ import annotations

from typing import Sequence

HEAD_WEIGHTS = {
    "cls": 2.0,
    "pos": 1.5,
    "voice": 1.0,
    "dots": 0.8,
    "onset_p": 1.0,
    "alter": 0.5,
    "grace": 0.5,
    "tup": 0.5,
}
LOW_P = 0.80
VERY_LOW_P = 0.55
# How much a context override matters depends on the head.  A reassigned voice or a re-read dot
# is routine (the model corrects these constantly and is usually right); a changed class, or a
# symbol the model decided does not exist, is not.
CHANGE_WEIGHT = {
    "cls": 3.0,
    "pos": 2.0,
    "alter": 1.5,
    "tup": 1.5,
    "dots": 1.0,
    "voice": 1.0,
    "grace": 1.0,
    "onset_p": 1.0,
}

COLOURS = {
    "existence": (214, 39, 40),
    "changed": (245, 158, 11),
    "attribute": (234, 179, 8),
    "low": (120, 170, 220),
}
KINDS = ("existence", "changed", "attribute", "low")


def _probability(value) -> float | None:
    """The probability a reading entry carries, or ``None`` when the value is not one.

    JSON does not remember that ``1.0`` was written as ``1``: a reading that goes through a JSON
    round trip can hold ``0``/``1`` as ``int``, and a strict ``isinstance(value, float)`` test
    silently dropped those.  The case that mattered: a symbol the reader gave ``real: 0`` (it is
    certain the symbol is *not* there) scored zero instead of being flagged for existence.

    ``bool`` is not a probability (``True`` would read as ``1``), and neither is a value outside
    ``0..1``: a probability above one would drive the nothing-to-do score *down*, hiding a symbol.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if 0.0 <= value <= 1.0 else None


def summarise(token: dict) -> dict:
    """Score one symbol from its per-head readings and keep the numbers that produced it."""
    reasons: list[dict] = []
    score = 0.0

    real = token.get("real") or {}
    p_real = _probability(real.get("p"))
    if p_real is not None:
        if 0.15 <= p_real <= 0.85:
            score += 2.0
            reasons.append({"head": "real", "value": p_real, "det": real.get("det"), "ev": real.get("ev")})
        elif p_real < 0.5:
            reasons.append({"head": "real", "value": p_real, "det": real.get("det"), "ev": real.get("ev")})

    for head, weight in HEAD_WEIGHTS.items():
        entry = token.get(head)
        if head == "onset_p":
            p = _probability(token.get("onset_p"))
            det = None
            value = None
            evidence = None
        else:
            if not isinstance(entry, dict):
                continue
            p = _probability(entry.get("p"))
            det = entry.get("det")
            value = entry.get("v")
            evidence = entry.get("ev")
        if p is None:
            continue
        changed = det is not None and value is not None and det != value
        if changed:
            score += CHANGE_WEIGHT.get(head, 1.0)
        if p < LOW_P:
            score += weight * (1.0 - p / LOW_P)
        if p < VERY_LOW_P:
            score += weight * 0.5
        if changed or p < LOW_P:
            reasons.append(
                {"head": head, "value": value, "p": p, "det": det, "ev": evidence, "changed": changed}
            )

    for head in ("chord", "tie"):
        p = _probability(token.get(head))
        if p is not None and 0.2 < p < 0.8:
            score += 1.0
            reasons.append({"head": head, "value": p})

    return {"score": round(score, 3), "reasons": reasons}


def classify(score: float, reasons: Sequence[dict]) -> str:
    """Name *why* a symbol is suspect; the order of the tests is the precedence.

    ``existence`` (red) comes first because an uncertain symbol detection is far more likely to
    be a missing or hallucinated mark than a routine context rewrite (e.g. voice/dot
    reassignment, which the context transformer usually gets right).  ``changed`` (amber-orange)
    marks any real override where the reader's final value differed from the detector's choice.
    """
    if any(reason["head"] == "real" for reason in reasons):
        return "existence"
    if any(reason.get("changed") for reason in reasons):
        return "changed"
    if score >= 2.0:
        return "attribute"
    return "low"
