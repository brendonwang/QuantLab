import unittest
from datetime import date, datetime

from quantlab_core.market_data import DailyOHLCV
from quantlab_core.synthetic import synthetic_daily_bars


class SyntheticDailyBarsTests(unittest.TestCase):
    def test_is_deterministic_sorted_and_valid_raw_ohlcv(self):
        symbols = ["qqq", "spy"]
        sessions = [date(2024, 1, 3), date(2024, 1, 2)]
        bars = synthetic_daily_bars(symbols, sessions, seed=12)
        self.assertEqual(bars, synthetic_daily_bars(symbols, sessions, seed=12))
        self.assertEqual(
            [(bar.symbol, bar.session) for bar in bars],
            [
                ("QQQ", date(2024, 1, 2)),
                ("QQQ", date(2024, 1, 3)),
                ("SPY", date(2024, 1, 2)),
                ("SPY", date(2024, 1, 3)),
            ],
        )
        self.assertTrue(all(isinstance(bar, DailyOHLCV) for bar in bars))
        self.assertTrue(
            all((bar.provider, bar.license) == ("synthetic", "generated") for bar in bars)
        )
        self.assertTrue(
            all(
                bar.open > 0
                and bar.low <= min(bar.open, bar.close)
                and bar.high >= max(bar.open, bar.close)
                and bar.volume >= 0
                for bar in bars
            )
        )
        self.assertNotEqual(bars, synthetic_daily_bars(symbols, sessions, seed=13))

    def test_rejects_invalid_inputs(self):
        for symbols, sessions, seed in (
            (["SPY", "spy"], [date(2024, 1, 2)], 0),
            (["SPY"], [date(2024, 1, 2), date(2024, 1, 2)], 0),
            (["SPY"], [datetime(2024, 1, 2)], 0),
            ([" bad"], [date(2024, 1, 2)], 0),
            (["SPY"], [date(2024, 1, 2)], True),
            (["SPY"], [date(2024, 1, 2)], 1.5),
        ):
            with (
                self.subTest(symbols=symbols, sessions=sessions, seed=seed),
                self.assertRaises(ValueError),
            ):
                synthetic_daily_bars(symbols, sessions, seed)


if __name__ == "__main__":
    unittest.main()
