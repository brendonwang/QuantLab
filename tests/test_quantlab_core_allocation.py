import unittest

from quantlab_core import equal_weight_targets


class EqualWeightTargetsTests(unittest.TestCase):
    def test_empty_selection_is_all_cash(self):
        self.assertEqual(equal_weight_targets([]), ({}, 1.0))

    def test_cap_remainder_is_cash_and_symbols_are_normalized_and_sorted(self):
        targets = equal_weight_targets(["qqq", "SPY", "IWM"])

        self.assertEqual(list(targets.weights), ["IWM", "QQQ", "SPY"])
        self.assertEqual(set(targets.weights.values()), {0.2})
        self.assertAlmostEqual(targets.cash_weight, 0.4)

    def test_uncapped_selection_invests_all_equity(self):
        targets = equal_weight_targets(["BBB", "AAA"], max_weight=0.6)

        self.assertEqual(targets.weights, {"AAA": 0.5, "BBB": 0.5})
        self.assertEqual(targets.cash_weight, 0.0)

    def test_rejects_duplicates_after_normalization(self):
        with self.assertRaisesRegex(ValueError, "unique after normalization"):
            equal_weight_targets(["spy", "SPY"])

    def test_rejects_invalid_max_weight(self):
        for max_weight in (0, -0.1, 1.1, float("nan"), float("inf"), True):
            with self.subTest(max_weight=max_weight), self.assertRaisesRegex(
                ValueError, "max_weight"
            ):
                equal_weight_targets(["SPY"], max_weight=max_weight)


if __name__ == "__main__":
    unittest.main()
