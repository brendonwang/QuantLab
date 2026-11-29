import unittest
from datetime import date

from quantlab_core import DailyOHLCV, RebalanceEvent, TransactionCostModel, run_historical_backtest


class BacktestAccountingTests(unittest.TestCase):
    def test_each_daily_snapshot_reconciles_cash_and_close_marked_positions(self):
        sessions = (date(2024, 4, 1), date(2024, 4, 2))
        bars = (
            DailyOHLCV(
                "SPY", sessions[0], 100, 100, 100, 100, 1000, corporate_actions_status="verified"
            ),
            DailyOHLCV(
                "SPY", sessions[1], 100, 110, 100, 110, 1000, corporate_actions_status="verified"
            ),
        )
        event = RebalanceEvent(sessions[0], sessions[1], (), {"SPY": 0.5}, 0.5)

        result = run_historical_backtest(bars, (event,), 1000, TransactionCostModel(0, 0))
        bars_by_session = {}
        for bar in bars:
            bars_by_session.setdefault(bar.session, {})[bar.symbol] = bar

        for snapshot in result.daily:
            marked_equity = snapshot.cash + sum(
                quantity * bars_by_session[snapshot.session][symbol].close
                for symbol, quantity in snapshot.positions.items()
            )
            self.assertEqual(snapshot.equity, marked_equity)

        self.assertEqual(tuple(snapshot.equity for snapshot in result.daily), (1000, 1050))
        self.assertEqual(tuple(snapshot.cash for snapshot in result.daily), (1000, 500))
