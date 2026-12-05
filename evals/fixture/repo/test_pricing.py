import unittest

from pricing import total


class TotalTest(unittest.TestCase):
    def test_sums_the_prices(self):
        self.assertEqual(total([10, 15]), 25)

    def test_an_empty_cart_totals_zero(self):
        self.assertEqual(total([]), 0)


if __name__ == "__main__":
    unittest.main()
