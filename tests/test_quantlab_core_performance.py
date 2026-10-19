import unittest
from datetime import date
from math import nextafter, sqrt
from statistics import stdev

from quantlab_core import (
    DailyBacktestSnapshot,
    DailyOHLCV,
    HistoricalBacktestResult,
    PortfolioLedger,
    SimulatedOrderFill,
    analyze_backtest,
)

SESSIONS = (date(2024, 4, 1), date(2024, 4, 2), date(2024, 4, 3))


def result(equities=(100, 110, 99)):
    snapshots = tuple(
        DailyBacktestSnapshot(session, equity, equity, {})
        for session, equity in zip(SESSIONS, equities)
    )
    return HistoricalBacktestResult(snapshots, PortfolioLedger(100))


def spy(session, adjusted_close):
    if adjusted_close is None:
        return DailyOHLCV("SPY", session, 100, 101, 99, 100, 1)
    return DailyOHLCV(
        "SPY",
        session,
        100,
        101,
        99,
        100,
        1,
        adjusted_open=adjusted_close,
        adjusted_high=adjusted_close + 1,
        adjusted_low=adjusted_close - 1,
        adjusted_close=adjusted_close,
    )


class BacktestPerformanceTests(unittest.TestCase):
    def test_metrics_and_spy_equity_use_aligned_adjusted_closes(self):
        analysis = analyze_backtest(
            result(),
            [spy(session, close) for session, close in zip(SESSIONS, (100, 105, 90))],
        )
        self.assertAlmostEqual(analysis.strategy.total_return, -0.01)
        self.assertAlmostEqual(analysis.strategy.max_drawdown, -0.1)
        self.assertAlmostEqual(analysis.strategy.annualized_volatility, sqrt(0.02 * 252))
        self.assertAlmostEqual(analysis.strategy.sharpe_ratio, 0)
        self.assertAlmostEqual(analysis.strategy.sortino_ratio, 0)
        self.assertAlmostEqual(
            analysis.strategy.calmar_ratio, analysis.strategy.annualized_return / 0.1
        )
        self.assertAlmostEqual(analysis.benchmark.total_return, -0.1)
        self.assertEqual(tuple(point.equity for point in analysis.benchmark_equity), (100, 105, 90))
        self.assertEqual(tuple(point.session for point in analysis.benchmark_equity), SESSIONS)
        self.assertAlmostEqual(analysis.benchmark_relative_return, 0.09)
        active = (0.10 - 0.05, -0.10 - (90 / 105 - 1))
        self.assertAlmostEqual(analysis.tracking_error, stdev(active) * sqrt(252))
        self.assertAlmostEqual(
            analysis.information_ratio, sum(active) / 2 / stdev(active) * sqrt(252)
        )

    def test_one_snapshot_has_defined_total_and_drawdown_only(self):
        single = HistoricalBacktestResult(
            (DailyBacktestSnapshot(SESSIONS[0], 50, 50, {}),), PortfolioLedger(50)
        )
        analysis = analyze_backtest(single, [spy(SESSIONS[0], 100)])
        for metrics in (analysis.strategy, analysis.benchmark):
            self.assertEqual(metrics.total_return, 0)
            self.assertEqual(metrics.max_drawdown, 0)
            self.assertIsNone(metrics.annualized_return)
            self.assertIsNone(metrics.annualized_volatility)
            self.assertIsNone(metrics.sharpe_ratio)
            self.assertIsNone(metrics.sortino_ratio)
            self.assertIsNone(metrics.calmar_ratio)
        self.assertIsNone(analysis.tracking_error)
        self.assertIsNone(analysis.information_ratio)

    def test_requires_consecutive_xnys_snapshot_sessions(self):
        adjacent = HistoricalBacktestResult(
            tuple(DailyBacktestSnapshot(session, 100, 100, {}) for session in SESSIONS[:2]),
            PortfolioLedger(100),
        )
        self.assertEqual(
            analyze_backtest(
                adjacent, [spy(session, 100) for session in SESSIONS[:2]]
            ).strategy.total_return,
            0,
        )

        gap = HistoricalBacktestResult(
            (
                DailyBacktestSnapshot(SESSIONS[0], 100, 100, {}),
                DailyBacktestSnapshot(SESSIONS[2], 100, 100, {}),
            ),
            PortfolioLedger(100),
        )
        with self.assertRaisesRegex(ValueError, "consecutive XNYS"):
            analyze_backtest(gap, [spy(session, 100) for session in (SESSIONS[0], SESSIONS[2])])

    def test_flat_series_has_undefined_volatility_and_sharpe(self):
        flat = analyze_backtest(
            result((100, 100, 100)),
            [spy(session, 100) for session in SESSIONS],
        )
        for metrics in (flat.strategy, flat.benchmark):
            self.assertEqual(metrics.total_return, 0)
            self.assertEqual(metrics.max_drawdown, 0)
            self.assertIsNone(metrics.annualized_volatility)
            self.assertIsNone(metrics.sharpe_ratio)
            self.assertIsNone(metrics.sortino_ratio)
            self.assertIsNone(metrics.calmar_ratio)

    def test_rejects_missing_duplicate_off_session_and_invalid_series(self):
        valid = [spy(session, 100 + index) for index, session in enumerate(SESSIONS)]
        with self.assertRaisesRegex(ValueError, "missing SPY"):
            analyze_backtest(result(), valid[:-1])
        with self.assertRaisesRegex(ValueError, "unique sessions"):
            analyze_backtest(result(), [*valid, valid[0]])
        with self.assertRaisesRegex(ValueError, "XNYS"):
            analyze_backtest(result(), [*valid, spy(date(2024, 4, 6), 100)])
        with self.assertRaisesRegex(ValueError, "adjusted_close is required"):
            analyze_backtest(result(), [spy(session, None) for session in SESSIONS])
        with self.assertRaisesRegex(ValueError, "positive"):
            analyze_backtest(result((100, 0, 99)), valid)

    def test_fifo_metrics_include_fees_dividends_and_splits(self):
        ledger = PortfolioLedger(100).apply_fill(
            SimulatedOrderFill("buy", "SPY", SESSIONS[0], "buy", 2, 2, 0, 10), 2
        )
        ledger = ledger.apply_corporate_action(
            DailyOHLCV(
                "SPY", SESSIONS[1], 5, 6, 4, 5, 100, split_factor=2, dividend_cash=1,
                corporate_actions_status="verified",
            )
        )
        ledger = ledger.apply_fill(
            SimulatedOrderFill("sell", "SPY", SESSIONS[2], "sell", 2, 2, 0, 5.5), 1
        )
        self.assertEqual(ledger.corporate_actions[0].cash_change, 4)
        self.assertEqual(ledger.corporate_actions[0].dividend_cash, 1)
        snapshots = (
            DailyBacktestSnapshot(SESSIONS[0], 100, 100, {}),
            DailyBacktestSnapshot(SESSIONS[1], 102, 82, {"SPY": 4}),
            DailyBacktestSnapshot(SESSIONS[2], 103, 92, {"SPY": 2}),
        )
        analysis = analyze_backtest(
            HistoricalBacktestResult(snapshots, ledger),
            [spy(session, 100) for session in SESSIONS],
        )
        self.assertAlmostEqual(analysis.strategy.profit_loss, 3)
        self.assertAlmostEqual(analysis.strategy.turnover, 31 / ((100 + 102 + 103) / 3))
        self.assertAlmostEqual(analysis.strategy.exposure, (0 + 20 / 102 + 11 / 103) / 3)
        self.assertEqual(analysis.strategy.win_rate, 1)
        self.assertIsNone(analysis.benchmark.win_rate)
        self.assertEqual(analysis.benchmark.turnover, 0)
        self.assertEqual(analysis.benchmark.exposure, 1)

    def test_unfilled_sell_with_no_price_does_not_break_turnover(self):
        ledger = PortfolioLedger(100).apply_fill(
            SimulatedOrderFill("unfilled", "SPY", SESSIONS[0], "sell", 1, 0, 1, None)
        )
        single = HistoricalBacktestResult(
            (DailyBacktestSnapshot(SESSIONS[0], 100, 100, {}),), ledger
        )
        analysis = analyze_backtest(single, [spy(SESSIONS[0], 100)])
        self.assertEqual(analysis.strategy.turnover, 0)
        self.assertIsNone(analysis.strategy.win_rate)

    def test_tiny_valid_sell_is_counted(self):
        quantity = 1e-13
        ledger = PortfolioLedger(1).apply_fill(
            SimulatedOrderFill("tiny-buy", "SPY", SESSIONS[0], "buy", quantity, quantity, 0, 1)
        )
        ledger = ledger.apply_fill(
            SimulatedOrderFill("tiny-sell", "SPY", SESSIONS[1], "sell", quantity, quantity, 0, 2)
        )
        snapshots = (
            DailyBacktestSnapshot(SESSIONS[0], 1, 1, {}),
            DailyBacktestSnapshot(SESSIONS[1], 1 + quantity, 1 + quantity, {}),
        )
        analysis = analyze_backtest(
            HistoricalBacktestResult(snapshots, ledger),
            [spy(session, 100) for session in SESSIONS[:2]],
        )
        self.assertEqual(analysis.strategy.win_rate, 1)
        self.assertGreater(analysis.strategy.turnover, 0)

    def test_fifo_keeps_a_lot_after_a_partial_sell(self):
        ledger = PortfolioLedger(100).apply_fill(
            SimulatedOrderFill("buy", "SPY", SESSIONS[0], "buy", 2, 2, 0, 10)
        )
        ledger = ledger.apply_fill(
            SimulatedOrderFill("sell-one", "SPY", SESSIONS[1], "sell", 1, 1, 0, 11)
        )
        ledger = ledger.apply_fill(
            SimulatedOrderFill("sell-two", "SPY", SESSIONS[2], "sell", 1, 1, 0, 12)
        )
        snapshots = (
            DailyBacktestSnapshot(SESSIONS[0], 100, 80, {"SPY": 2}),
            DailyBacktestSnapshot(SESSIONS[1], 102, 91, {"SPY": 1}),
            DailyBacktestSnapshot(SESSIONS[2], 103, 103, {}),
        )
        analysis = analyze_backtest(
            HistoricalBacktestResult(snapshots, ledger),
            [spy(session, 100) for session in SESSIONS],
        )
        self.assertEqual(analysis.strategy.win_rate, 1)

    def test_fifo_reconciles_fractional_lot_residuals_without_allowing_oversells(self):
        ledger = PortfolioLedger(100)
        for order_id in ("buy-one", "buy-two"):
            ledger = ledger.apply_fill(
                SimulatedOrderFill(order_id, "SPY", SESSIONS[0], "buy", 0.1, 0.1, 0, 10)
            )
        ledger = ledger.apply_fill(
            SimulatedOrderFill("partial-sale", "SPY", SESSIONS[1], "sell", 0.05, 0.05, 0, 11)
        )
        remaining = ledger.positions["SPY"]
        oversell = nextafter(remaining, float("inf"))
        with self.assertRaisesRegex(ValueError, "short position"):
            ledger.apply_fill(
                SimulatedOrderFill(
                    "oversell",
                    "SPY",
                    SESSIONS[2],
                    "sell",
                    oversell,
                    oversell,
                    0,
                    12,
                )
            )

        ledger = ledger.apply_fill(
            SimulatedOrderFill(
                "close-position",
                "SPY",
                SESSIONS[2],
                "sell",
                remaining,
                remaining,
                0,
                12,
            )
        )
        self.assertEqual(ledger.positions, {})
        snapshots = (
            DailyBacktestSnapshot(SESSIONS[0], 100, 98, {"SPY": 0.2}),
            DailyBacktestSnapshot(SESSIONS[1], 100.2, 98.55, {"SPY": remaining}),
            DailyBacktestSnapshot(SESSIONS[2], ledger.cash, ledger.cash, {}),
        )
        analysis = analyze_backtest(
            HistoricalBacktestResult(snapshots, ledger),
            [spy(session, 100) for session in SESSIONS],
        )
        self.assertEqual(analysis.strategy.win_rate, 1)


if __name__ == "__main__":
    unittest.main()
