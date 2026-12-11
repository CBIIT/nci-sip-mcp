"""Git hunks preserve both sides so a deletion can still select its owning function."""

import unittest
from dataclasses import asdict

from scripts.validation.mutation_source import hunks


class MutationDiffTest(unittest.TestCase):
    def test_deletion_retains_the_exact_old_range_and_empty_head_range(self):
        patch = "+++ b/src/example.py\n@@ -21,2 +13,0 @@\n-    x = 1\n-    y = 2\n"

        self.assertEqual(
            [asdict(hunk) for hunk in hunks(patch)],
            [
                {
                    "file": "src/example.py",
                    "old_start": 21,
                    "old_count": 2,
                    "start": 13,
                    "count": 0,
                    "removed": ("    x = 1", "    y = 2"),
                    "added": (),
                }
            ],
        )
