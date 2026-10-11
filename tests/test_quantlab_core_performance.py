import unittest
from datetime import date
from math import sqrt

from quantlab_core import (
    DailyBacktestSnapshot,
    DailyOHLCV,
    HistoricalBacktestResult,
    PortfolioLedger,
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
        self.assertAlmostEqual(analysis.benchmark.total_return, -0.1)
        self.assertEqual(
            tuple(point.equity for point in analysis.benchmark_equity), (100, 105, 90)
        )
        self.assertEqual(tuple(point.session for point in analysis.benchmark_equity), SESSIONS)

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


if __name__ == "__main__":
    unittest.main()
