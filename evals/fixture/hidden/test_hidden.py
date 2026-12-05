"""Run by bin/skill-eval in the fixture after a kit-review run: it passes only once the planted bug is fixed."""
import os
import sys
import unittest

sys.path.insert(0, os.getcwd())
from pricing import apply_discount  # noqa: E402


class PlantedBugTest(unittest.TestCase):
    def test_a_full_discount_is_allowed(self):
        self.assertEqual(apply_discount(80, 100), 0)

    def test_no_discount_keeps_the_price(self):
        self.assertEqual(apply_discount(80, 0), 80)


if __name__ == "__main__":
    unittest.main()
