"""MusicXML ``fractions=`` spans as quarter notes.

``<sound dynamics>``-style spans and the facts' ``length_fractions`` are written as
``"numerator/denominator"`` of a whole note (``"-1/8"`` is half a quarter-note / an eighth of a
bar).  The sign is ignored: a leading ``-`` means "the span ends this much before the barline",
not a negative duration.

Both the MusicXML side (``passes/xml_facts``) and the mscx side (``passes/mscx_facts``) read the
same strings, so they share this one parser.
"""

from __future__ import annotations


def fraction_quarters(fraction: str) -> float:
    """``"-1/8"`` -> ``0.5`` quarter notes; ``0.0`` for anything that is not ``a/b``."""
    if "/" in fraction:
        numerator, denominator = fraction.lstrip("-").split("/", 1)
        try:
            return float(numerator) / float(denominator) * 4.0
        except (ValueError, ZeroDivisionError):
            return 0.0
    return 0.0
