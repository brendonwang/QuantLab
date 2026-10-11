import unittest
from datetime import date

from quantlab_core import (
    PortfolioLedger,
    SimulatedOrderFill,
    TransactionCostModel,
)


def fill(quantity=10, price=100, requested_quantity=None):
    requested = quantity if requested_quantity is None else requested_quantity
    return SimulatedOrderFill(
        "cost-test",
        "SPY",
        date(2024, 4, 1),
        "buy",
        requested,
        quantity,
        requested - quantity,
        price,
    )


class TransactionCostTests(unittest.TestCase):
    def test_estimates_components_on_filled_raw_notional_and_applies_total_as_fee(self):
        order_fill = fill()
        estimate = TransactionCostModel(10, 20).estimate(order_fill)
        self.assertEqual(estimate.commission, 1)
        self.assertEqual(estimate.slippage, 2)
        self.assertEqual(estimate.total, 3)
        ledger = PortfolioLedger(2000).apply_fill(order_fill, fee=estimate.total)
        self.assertEqual(ledger.cash, 997)
        self.assertEqual(order_fill.fill_price, 100)

    def test_cost_sensitivity_uses_only_the_actual_partial_fill(self):
        partial = fill(quantity=4, price=100, requested_quantity=10)
        low = TransactionCostModel(0, 5).estimate(partial)
        high = TransactionCostModel(10, 20).estimate(partial)
        self.assertEqual(low.total, 0.2)
        self.assertEqual(high.commission, 0.4)
        self.assertEqual(high.slippage, 0.8)
        self.assertGreater(high.total, low.total)

    def test_zero_fill_has_zero_cost_and_explicit_zero_rates_are_supported(self):
        empty = SimulatedOrderFill(
            "empty", "SPY", date(2024, 4, 1), "buy", 5, 0, 5, None
        )
        self.assertEqual(TransactionCostModel(0, 0).estimate(empty).total, 0)
        self.assertEqual(TransactionCostModel(0, 0).estimate(fill()).total, 0)

    def test_rejects_invalid_rates_fills_and_overflow(self):
        for rate in (-1, float("nan"), float("inf"), True):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                TransactionCostModel(rate, 0)
        model = TransactionCostModel(10, 20)
        for invalid in (
            SimulatedOrderFill("bad", "SPY", date(2024, 4, 1), "buy", 1, -1, 2, 10),
            SimulatedOrderFill("bad", "SPY", date(2024, 4, 1), "buy", 1, 1, 0, 0),
            SimulatedOrderFill("bad", "SPY", date(2024, 4, 1), "buy", 1, float("nan"), 0, 10),
            SimulatedOrderFill("bad", "SPY", date(2024, 4, 1), "buy", 1, 1, 0, float("inf")),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                model.estimate(invalid)
        huge = SimulatedOrderFill(
            "huge", "SPY", date(2024, 4, 1), "buy", 1e308, 1e308, 0, 1e308
        )
        with self.assertRaisesRegex(ValueError, "finite"):
            model.estimate(huge)


if __name__ == "__main__":
    unittest.main()
