import unittest
from datetime import date, datetime

from quantlab_core import DailyOHLCV, FixtureMarketDataProvider, Instrument, Universe


class MarketDataTests(unittest.TestCase):
    def setUp(self):
        self.bars = [
            DailyOHLCV("spy", date(2024, 1, 3), 101, 103, 100, 102, 12),
            DailyOHLCV("SPY", date(2024, 1, 2), 99, 102, 98, 101, 10),
            DailyOHLCV("QQQ", date(2024, 1, 2), 50, 51, 49, 50, 8),
        ]

    def test_schemas_normalize_and_reject_bad_market_values(self):
        self.assertEqual(Instrument("spy", "S&P 500").symbol, "SPY")
        self.assertEqual(Universe("core", (Instrument("spy", "S&P 500"),)).name, "core")
        for kwargs in (
            {"open": 0},
            {"high": 99},
            {"low": 104},
            {"close": float("nan")},
            {"volume": -1},
        ):
            values = dict(
                symbol="SPY",
                session=date(2024, 1, 2),
                open=100,
                high=102,
                low=99,
                close=101,
                volume=5,
            )
            values.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                DailyOHLCV(**values)

    def test_fixture_is_stable_and_filters_inclusive_range(self):
        provider = FixtureMarketDataProvider(self.bars)
        result = provider.get_daily("spy", date(2024, 1, 2), date(2024, 1, 3))
        self.assertEqual([bar.session for bar in result], [date(2024, 1, 2), date(2024, 1, 3)])
        self.assertEqual(result, provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3)))

    def test_rejects_duplicate_fixture_and_invalid_range(self):
        with self.assertRaises(ValueError):
            FixtureMarketDataProvider([self.bars[0], self.bars[0]])
        with self.assertRaises(ValueError):
            FixtureMarketDataProvider(self.bars).get_daily(
                "SPY", date(2024, 1, 3), date(2024, 1, 2)
            )

    def test_rejects_datetime_where_calendar_dates_are_required(self):
        with self.assertRaises(ValueError):
            DailyOHLCV("SPY", datetime(2024, 1, 2), 100, 102, 99, 101, 5)
        with self.assertRaises(ValueError):
            FixtureMarketDataProvider(self.bars).get_daily(
                "SPY", datetime(2024, 1, 2), date(2024, 1, 3)
            )


if __name__ == "__main__":
    unittest.main()
