import unittest
from datetime import date

from quantlab_core import DailyOHLCV, SimulatedMarketOrder, simulate_market_order_fill


class SimulatedOrderTests(unittest.TestCase):
    def setUp(self):
        self.order = SimulatedMarketOrder("order-1", "spy", date(2024, 3, 28), "buy", 20.5)
        self.bar = DailyOHLCV(
            "SPY", date(2024, 4, 1), 101, 104, 100, 103, 1000,
            corporate_actions_status="verified",
        )

    def test_validates_order_fields_and_xnys_signal_session(self):
        for args in [
            ("", "SPY", date(2024, 3, 28), "buy", 1),
            ("id", "SPY", date(2024, 3, 29), "buy", 1),
            ("id", "SPY", date(2024, 3, 28), "hold", 1),
            ("id", "SPY", date(2024, 3, 28), None, 1),
            ("id", "SPY", date(2024, 3, 28), "buy", 0),
            ("id", "SPY", date(2024, 3, 28), "buy", float("inf")),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                SimulatedMarketOrder(*args)

    def test_requires_matching_symbol_and_exact_next_session(self):
        with self.assertRaisesRegex(ValueError, "symbol"):
            simulate_market_order_fill(
                self.order, DailyOHLCV("QQQ", self.bar.session, 100, 101, 99, 100, 1000)
            )
        for session in (date(2024, 3, 28), date(2024, 4, 2)):
            with self.subTest(session=session), self.assertRaisesRegex(ValueError, "session"):
                simulate_market_order_fill(
                    self.order, DailyOHLCV("SPY", session, 101, 104, 100, 103, 1000)
                )

    def test_next_session_fill_is_deterministic_and_uses_raw_open(self):
        self.assertEqual(self.order.eligible_session, date(2024, 4, 1))
        first = simulate_market_order_fill(self.order, self.bar)
        self.assertEqual(first, simulate_market_order_fill(self.order, self.bar))
        self.assertEqual(first.filled_quantity, 10)
        self.assertEqual(first.unfilled_quantity, 10.5)
        self.assertEqual(first.fill_price, 101)
        self.assertEqual(first.order_id, "order-1")

    def test_partial_and_unfilled_remainders_respect_volume_cap(self):
        small = SimulatedMarketOrder("small", "SPY", date(2024, 3, 28), "sell", 2.25)
        self.assertEqual(simulate_market_order_fill(small, self.bar).filled_quantity, 2.25)
        large_sell = SimulatedMarketOrder("large-sell", "SPY", date(2024, 3, 28), "sell", 20.5)
        capped_sell = simulate_market_order_fill(large_sell, self.bar)
        self.assertEqual(capped_sell.filled_quantity, 10)
        self.assertEqual(capped_sell.unfilled_quantity, 10.5)
        zero_volume = DailyOHLCV(
            "SPY", self.bar.session, 101, 104, 100, 103, 0,
            corporate_actions_status="verified",
        )
        result = simulate_market_order_fill(self.order, zero_volume)
        self.assertEqual(result.filled_quantity, 0)
        self.assertEqual(result.unfilled_quantity, 20.5)
        self.assertIsNone(result.fill_price)

    def test_rejects_invalid_participation_rate(self):
        with self.assertRaisesRegex(ValueError, "participation_rate"):
            simulate_market_order_fill(self.order, self.bar, 1.1)

    def test_requires_verified_corporate_actions_status(self):
        for status in ("unknown", "snapshot"):
            bar = DailyOHLCV(
                "SPY", self.bar.session, 101, 104, 100, 103, 1000,
                corporate_actions_status=status,
            )
            with self.subTest(status=status), self.assertRaisesRegex(
                ValueError, "corporate actions status"
            ):
                simulate_market_order_fill(self.order, bar)


if __name__ == "__main__":
    unittest.main()
