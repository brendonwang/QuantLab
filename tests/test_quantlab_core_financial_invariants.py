import unittest
from datetime import date

from quantlab_core import (
    DailyOHLCV,
    RebalanceEvent,
    TransactionCostModel,
    run_historical_backtest,
)


def bar(session, *, open_price=100, close=100, split=1, dividend=0):
    return DailyOHLCV(
        "SPY",
        session,
        open_price,
        max(open_price, close),
        min(open_price, close),
        close,
        100_000,
        adjusted_open=1,
        adjusted_high=2,
        adjusted_low=0.5,
        adjusted_close=1,
        dividend_cash=dividend,
        split_factor=split,
        corporate_actions_status="verified",
    )


class FinancialInvariantTests(unittest.TestCase):
    def test_cost_split_dividend_accounting_and_input_order_are_deterministic(self):
        signal, execution, action, liquidation = (
            date(2024, 4, 1),
            date(2024, 4, 2),
            date(2024, 4, 3),
            date(2024, 4, 4),
        )
        bars = [
            bar(signal),
            bar(execution),
            bar(action, open_price=49.5, close=49.5, split=2, dividend=0.5),
            bar(liquidation, open_price=49.5, close=49.5),
        ]
        events = [
            RebalanceEvent(signal, execution, (), {"SPY": 0.5}, 0.5),
            RebalanceEvent(action, liquidation, (), {}, 1),
        ]
        cost_model = TransactionCostModel(10, 20)

        result = run_historical_backtest(bars, events, 1000, cost_model)
        reversed_result = run_historical_backtest(
            reversed(bars), reversed(events), 1000, cost_model
        )

        self.assertEqual(result, reversed_result)
        after_buy, after_actions = result.daily[1:3]
        self.assertAlmostEqual(after_buy.cash, 498.5)
        self.assertEqual(after_buy.positions, {"SPY": 5})
        self.assertAlmostEqual(after_buy.equity, 998.5)
        self.assertAlmostEqual(after_actions.cash, 503.5)
        self.assertEqual(after_actions.positions, {"SPY": 10})
        self.assertAlmostEqual(after_actions.equity, 998.5)

        entry = result.final_ledger.entries[0]
        self.assertEqual(entry.fill.filled_quantity, 5)
        self.assertAlmostEqual(entry.fee, 1.5)
        self.assertAlmostEqual(entry.cash_change, -501.5)
        corporate_action = result.final_ledger.corporate_actions[0]
        self.assertEqual(corporate_action.shares_before, 5)
        self.assertEqual(corporate_action.shares_after, 10)
        self.assertEqual(corporate_action.cash_change, 5)
        for snapshot in result.daily:
            marked_positions = sum(
                quantity * next(
                    item.close
                    for item in bars
                    if item.symbol == symbol and item.session == snapshot.session
                )
                for symbol, quantity in snapshot.positions.items()
            )
            self.assertAlmostEqual(snapshot.equity, snapshot.cash + marked_positions)
            self.assertGreaterEqual(snapshot.cash, 0)
            self.assertTrue(all(quantity >= 0 for quantity in snapshot.positions.values()))


if __name__ == "__main__":
    unittest.main()
