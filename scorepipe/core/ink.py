"""Grayscale cut-offs that answer "is this pixel ink?" for each stage that measures a page.

The same page is measured at several sensitivities because the stages ask different questions: the
page mask must still see a faint staff line, the row projection must not mistake a light mark for
whitespace, a glyph crop must find the strokes of a notehead, and a system-extent measurement must
reach the faded right end of a light scan.  The numbers are therefore *not* one tunable: raising
one to match another silently changes what that stage detects.  Each cut-off is named for the job
it answers so a reader can tell them apart at the call site.
"""

from __future__ import annotations

#: Whole-page ink mask the staff/system detector runs on (``proof_sheet.geometry.ink_mask``):
#: deliberately tolerant, because a faint staff line on a light scan must still register as ink.
PAGE_INK = 160

#: Per-row projection used to collapse blank page bands
#: (``proof_sheet.geometry.collapse_blank_bands``): a row counts as inked if anything in it is
#: darker than this, so the faintest mark keeps its band from being trimmed away as whitespace.
ROW_INK = 200

#: Glyph/notehead-level ink inside a small staff crop (``bbox_probe.detect_crop_staff_lines``):
#: strict enough that a printed stroke is ink while the paper halo around it is not.
GLYPH_INK = 175

#: Horizontal reach of a printed system -- scan-cell right edges in the proof sheets,
#: ``page_layout`` and ``bbox_probe.detect_page_systems``: sensitive enough to include the faded
#: right end of a light scan, so a cell is measured where the print ends and not short of it.
SYSTEM_INK = 190

#: Ink a measure-label badge must not cover when composing the proof sheet
#: (``proof_sheet.compose.annotate``): the reading is the same as :data:`SYSTEM_INK`, but the
#: question is occlusion -- move the label -- rather than measuring an extent, so it keeps its
#: own name.
LABEL_INK = 190

#: Ink test when auditing whether a fact/patch bbox landed on blank paper
#: (``bbox_probe.check_bbox_alignment``): tolerant on the same principle as :data:`PAGE_INK`, so
#: faint print counts as "there is something here" instead of raising a false blank-space warning.
AUDIT_INK = 160

#: Operator-facing default cut for the probe commands (``page_probe columns|ink-bbox
#: --threshold``): the plain mid-grey, kept naive on purpose so someone debugging a bbox sees
#: exactly the ink the flag promises and can lower or raise it themselves.
PROBE_INK = 128
