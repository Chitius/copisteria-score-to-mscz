"""A measure's directions must stay in time order even when it has several voices.

``<backup>`` restarts the cursor for the next voice, so that voice's onsets are numerically
smaller than the leading voice's while sitting later in the document.  An anchor search that
mixes both streams can therefore write a late beat in front of an early one; a spanner is read
in document order, so its stop then ends up before its start and the pair is reported as broken.
"""

from __future__ import annotations

import unittest

from scorepipe.notation_patches import apply_patches, list_octave_shifts, validate_patches, verify_patches
from test_pass_sanity import build, measure, note

TWO_VOICE_BAR = (
    note("C", 4, 4)
    + note("D", 4, 4)
    + note("E", 4, 4)
    + note("F", 4, 4)
    + "<backup><duration>16</duration></backup>"
    + "<forward><duration>2</duration></forward>"
    + note("G", 4, 2, voice="2")
    + "<forward><duration>14</duration></forward>"
)


def ottava(*, start: float, end: float) -> dict:
    return {
        "op": "ottava",
        "subtype": "8va",
        "staff": 1,
        "start": {"measure": 1, "beat": start},
        "end": {"measure": 1, "beat": end},
        "status": "accepted",
        "accepted_by": "test",
        "page": 1,
        "bbox": [10, 20, 30, 40],
        "evidence": "printed bracket over the second half of the bar",
    }


class DirectionAnchorOrder(unittest.TestCase):
    def _apply(self, patch: dict):
        doc = build(measure(1, TWO_VOICE_BAR))
        payload = {"patches": [patch]}
        self.assertEqual(validate_patches(payload, doc, require_acceptance=True), [])
        apply_patches(doc, payload)
        return doc, verify_patches(doc, payload)

    def test_late_voice_cannot_pull_an_early_anchor_behind_a_late_one(self):
        # The second voice's eighth note starts at beat 0.5 but sits after the whole first voice
        # in the document; without a single-stream search the start anchor lands behind the stop.
        doc, problems = self._apply(ottava(start=0.5, end=2.5))
        self.assertEqual(problems, [])
        kinds = [shift["type"] for shift in list_octave_shifts(doc) if shift["measure"] == 1]
        self.assertEqual(kinds, ["down", "stop"])

    def test_two_anchors_past_the_leading_voice_keep_start_before_stop(self):
        # Both beats lie after the last onset the leading voice reaches, so both resolve to the
        # bar's end; the stop must still be written after the start.
        doc, problems = self._apply(ottava(start=3.5, end=3.9))
        self.assertEqual(problems, [])
        kinds = [shift["type"] for shift in list_octave_shifts(doc) if shift["measure"] == 1]
        self.assertEqual(kinds, ["down", "stop"])


if __name__ == "__main__":
    unittest.main()
