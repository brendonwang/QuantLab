import unittest
from dataclasses import replace
from datetime import date

from quantlab_core import DailyOHLCV, PortfolioLedger, SimulatedOrderFill


def fill(
    order_id="buy-1", symbol="spy", side="buy", quantity=2, price=10, session=date(2024, 4, 1)
):
    return SimulatedOrderFill(
        order_id, symbol, session, side, quantity, quantity, 0, price
    )


def action(split_factor=1, dividend_cash=0.5, symbol="SPY", session=date(2024, 4, 1)):
    return DailyOHLCV(
        symbol,
        session,
        49,
        50,
        48,
        49,
        1000,
        adjusted_open=98,
        adjusted_high=100,
        adjusted_low=96,
        adjusted_close=98,
        dividend_cash=dividend_cash,
        split_factor=split_factor,
        corporate_actions_status="verified",
    )


class PortfolioLedgerTests(unittest.TestCase):
    def test_unverified_corporate_action_status_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be verified"):
            PortfolioLedger(100).apply_corporate_action(
                replace(action(), corporate_actions_status="snapshot")
            )

    def test_applies_fills_and_marks_equity_without_rounding(self):
        ledger = PortfolioLedger(100).apply_fill(fill(), fee=0.25)
        self.assertEqual(ledger.cash, 79.75)
        self.assertEqual(dict(ledger.positions), {"SPY": 2.0})
        self.assertEqual(ledger.entries[0].cash_change, -20.25)
        self.assertEqual(ledger.equity({"spy": 10.125}), 100.0)
        sold = ledger.apply_fill(fill("sell-1", side="sell", quantity=0.5, price=11), fee=0.1)
        self.assertEqual(sold.cash, 85.15)
        self.assertEqual(sold.positions["SPY"], 1.5)

    def test_flat_and_ten_percent_price_scenarios_preserve_exact_equity(self):
        initial_cash = 1000
        invested = PortfolioLedger(initial_cash).apply_fill(
            fill("fully-invested", quantity=10, price=100)
        )

        self.assertEqual(invested.cash, 0)
        self.assertEqual(invested.equity({"SPY": 100}), initial_cash)
        appreciated = invested.equity({"SPY": 110})
        self.assertEqual(appreciated, 1100)
        self.assertAlmostEqual(appreciated / initial_cash - 1, 0.10)

    def test_unchanged_price_loss_equals_charged_execution_fee(self):
        initial_cash = 1003.5
        fee = 3.5
        invested = PortfolioLedger(initial_cash).apply_fill(
            fill("fee-bearing", quantity=10, price=100), fee=fee
        )

        final_equity = invested.equity({"SPY": 100})
        self.assertEqual(invested.cash, 0)
        self.assertEqual(final_equity, 1000)
        self.assertEqual(initial_cash - final_equity, fee)

    def test_exact_replay_is_same_ledger_and_conflicting_reuse_fails(self):
        ledger = PortfolioLedger(100).apply_fill(fill())
        self.assertIs(ledger.apply_fill(fill()), ledger)
        with self.assertRaisesRegex(ValueError, "already been applied"):
            ledger.apply_fill(fill(price=11))
        with self.assertRaisesRegex(ValueError, "already been applied"):
            ledger.apply_fill(fill(), fee=0.01)

    def test_accepts_t033_floating_residual_and_hides_journal_constructor(self):
        requested = 939149.1627785106
        filled = 358007.6406725051
        unfilled = requested - filled
        partial = SimulatedOrderFill(
            "partial", "SPY", date(2024, 4, 1), "buy", requested, filled, unfilled, 1
        )
        result = PortfolioLedger(1e9).apply_fill(partial)
        self.assertEqual(result.positions["SPY"], filled)
        with self.assertRaises(TypeError):
            PortfolioLedger(100, {}, result.entries)

    def test_equity_rejects_overflow_and_duplicate_normalized_marks(self):
        ledger = PortfolioLedger(100).apply_fill(fill(quantity=2))
        with self.assertRaisesRegex(ValueError, "equity must be finite"):
            ledger.equity({"SPY": 1e308})
        with self.assertRaisesRegex(ValueError, "duplicate normalized"):
            ledger.equity({"SPY": 10, "spy": 10})

    def test_fill_requires_xnys_session_and_string_side(self):
        bad_date = SimulatedOrderFill(
            "bad-date", "SPY", date(2024, 3, 30), "buy", 1, 1, 0, 10
        )
        bad_side = SimulatedOrderFill(
            "bad-side", "SPY", date(2024, 4, 1), None, 1, 1, 0, 10
        )
        for invalid in (bad_date, bad_side):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                PortfolioLedger(100).apply_fill(invalid)

    def test_split_precedes_dividend_and_raw_equity_is_preserved(self):
        before = PortfolioLedger(0, {"SPY": 3})
        after = before.apply_corporate_action(action(split_factor=2, dividend_cash=1))
        self.assertEqual(after.positions["SPY"], 6)
        self.assertEqual(after.cash, 6)
        self.assertEqual(after.corporate_actions[0].cash_change, 6)
        self.assertEqual(after.equity({"SPY": 49}), before.equity({"SPY": 100}))

    def test_split_only_and_dividend_only_preserve_raw_mark_equity(self):
        before = PortfolioLedger(0, {"SPY": 3})
        split = before.apply_corporate_action(action(split_factor=2, dividend_cash=0))
        self.assertEqual(split.positions["SPY"], 6)
        self.assertEqual(split.cash, 0)
        self.assertEqual(split.equity({"SPY": 49}), before.equity({"SPY": 98}))

        ex_dividend = before.apply_corporate_action(action(dividend_cash=1))
        self.assertEqual(ex_dividend.cash, 3)
        self.assertEqual(ex_dividend.positions["SPY"], 3)
        self.assertEqual(ex_dividend.equity({"SPY": 49}), before.equity({"SPY": 50}))

    def test_ex_date_buy_is_excluded_after_prior_holdings_receive_split_dividend(self):
        before = PortfolioLedger(100, {"SPY": 2})
        ex_date = date(2024, 4, 1)
        adjusted = before.apply_corporate_action(
            action(session=ex_date, split_factor=2, dividend_cash=1)
        )
        bought = adjusted.apply_fill(fill("ex-date-buy", quantity=3, price=10, session=ex_date))

        self.assertEqual(adjusted.positions["SPY"], 4)
        self.assertEqual(adjusted.corporate_actions[0].cash_change, 4)
        self.assertEqual(bought.positions["SPY"], 7)
        self.assertEqual(bought.cash, 74)
        self.assertIs(
            bought.apply_corporate_action(
                action(session=ex_date, split_factor=2, dividend_cash=1)
            ),
            bought,
        )

    def test_dividend_only_replay_conflict_and_zero_position_recording(self):
        empty = PortfolioLedger(100)
        row = action(dividend_cash=1)
        applied_empty = empty.apply_corporate_action(row)
        bought = applied_empty.apply_fill(fill(quantity=2, price=49))
        self.assertIs(bought.apply_corporate_action(row), bought)
        self.assertEqual(bought.cash, 2)
        held = PortfolioLedger(0, {"SPY": 2})
        credited = held.apply_corporate_action(row)
        self.assertIs(credited.apply_corporate_action(row), credited)
        self.assertEqual(credited.cash, 2)
        self.assertEqual(credited.positions["SPY"], 2)
        with self.assertRaisesRegex(ValueError, "reused with different data"):
            credited.apply_corporate_action(action(dividend_cash=2))
        with self.assertRaisesRegex(ValueError, "reused with different data"):
            credited.apply_corporate_action(action(dividend_cash=0))
        self.assertEqual(credited.equity({"SPY": 49}), 100)

    def test_same_day_fill_cannot_receive_new_corporate_action(self):
        bought = PortfolioLedger(100).apply_fill(fill(quantity=2, price=49))
        with self.assertRaisesRegex(ValueError, "chronological order"):
            bought.apply_corporate_action(action(split_factor=2, dividend_cash=1))

    def test_events_must_follow_one_global_chronological_order(self):
        day_one, day_two = date(2024, 4, 1), date(2024, 4, 2)
        later_action = PortfolioLedger(100).apply_corporate_action(
            action(session=day_two)
        )
        with self.assertRaisesRegex(ValueError, "chronological order"):
            later_action.apply_fill(fill(session=day_one))

        later_fill = PortfolioLedger(100).apply_fill(fill(session=day_two))
        with self.assertRaisesRegex(ValueError, "chronological order"):
            later_fill.apply_corporate_action(action(session=day_one))

        same_day_fill = PortfolioLedger(100).apply_fill(fill())
        with self.assertRaisesRegex(ValueError, "chronological order"):
            same_day_fill.apply_corporate_action(action(symbol="QQQ"))

    def test_rejects_invalid_cash_short_positions_fills_and_fees(self):
        with self.assertRaisesRegex(ValueError, "cash negative"):
            PortfolioLedger(19).apply_fill(fill())
        with self.assertRaisesRegex(ValueError, "short position"):
            PortfolioLedger(0).apply_fill(fill("sell", side="sell"))
        for fee in (-1, float("inf"), True):
            with self.subTest(fee=fee), self.assertRaises(ValueError):
                PortfolioLedger(100).apply_fill(fill(), fee)
        with self.assertRaisesRegex(ValueError, "cash must be finite"):
            PortfolioLedger(10**1000)
        invalid = SimulatedOrderFill("bad", "SPY", date(2024, 4, 1), "buy", 1, -1, 2, 10)
        with self.assertRaises(ValueError):
            PortfolioLedger(100).apply_fill(invalid)

    def test_zero_fill_fee_and_missing_or_invalid_marks_are_rejected(self):
        empty_fill = SimulatedOrderFill("zero", "SPY", date(2024, 4, 1), "buy", 1, 0, 1, None)
        ledger = PortfolioLedger(100).apply_fill(empty_fill)
        with self.assertRaisesRegex(ValueError, "zero-quantity"):
            PortfolioLedger(100).apply_fill(empty_fill, fee=0.01)
        held = PortfolioLedger(100).apply_fill(fill())
        with self.assertRaisesRegex(ValueError, "missing raw mark"):
            held.equity({})
        for price in (0, -1, float("nan"), float("inf")):
            with self.subTest(price=price), self.assertRaises(ValueError):
                held.equity({"SPY": price})
        self.assertEqual(ledger.cash, 100)


if __name__ == "__main__":
    unittest.main()
