"""A credit whose placement on the page is not part of the claim says so before a render does.

`copyright` is the one credit like that: the claim is the text, but the display layer writes every
non-side credit into the first-page title frame, so a page whose copyright sits in the footer gets
it at the top.  ``credit_notices`` is what ``agent_facts.py validate`` and ``merge`` print.
"""

from __future__ import annotations

import unittest

from scorepipe.agent_facts import credit_notices


class CreditNoticeTest(unittest.TestCase):
    def test_a_copyright_credit_is_announced(self):
        notices = credit_notices({"credits": [{"type": "copyright", "text": "(c) 2024"}]})
        self.assertEqual(len(notices), 1)
        self.assertIn("title frame", notices[0])

    def test_an_ordinary_credit_is_not_announced(self):
        payload = {
            "credits": [
                {"type": "title", "text": "T"},
                {"type": "composer", "text": "Composed by C", "justify": "right"},
            ]
        }
        self.assertEqual(credit_notices(payload), [])

    def test_an_empty_payload_is_quiet(self):
        self.assertEqual(credit_notices({}), [])


if __name__ == "__main__":
    unittest.main()
