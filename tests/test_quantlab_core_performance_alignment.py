import unittest
from datetime import date

from quantlab_core import (
    DailyBacktestSnapshot,
    DailyOHLCV,
    HistoricalBacktestResult,
    PortfolioLedger,
    analyze_backtest,
)

SESSIONS = (date(2024, 4, 1), date(2024, 4, 2), date(2024, 4, 3))


def spy(session, adjusted_close):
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


class BenchmarkAlignmentTests(unittest.TestCase):
    def test_benchmark_is_joined_by_session_not_input_order(self):
        result = HistoricalBacktestResult(
            tuple(DailyBacktestSnapshot(session, 100, 100, {}) for session in SESSIONS),
            PortfolioLedger(100),
        )

        analysis = analyze_backtest(
            result,
            [
                spy(SESSIONS[2], 90),
                spy(date(2024, 4, 4), 120),
                spy(SESSIONS[0], 100),
                spy(SESSIONS[1], 105),
            ],
        )

        self.assertEqual(tuple(point.session for point in analysis.benchmark_equity), SESSIONS)
        self.assertEqual(tuple(point.equity for point in analysis.benchmark_equity), (100, 105, 90))
