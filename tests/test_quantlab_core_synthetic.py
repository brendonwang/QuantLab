import importlib.util
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

from quantlab_core import (
    ParquetMarketDataStore,
    is_verified_synthetic_bar,
    verifiable_synthetic_daily_bars,
)
from quantlab_core.market_data import DailyOHLCV
from quantlab_core.synthetic import synthetic_daily_bars

TARGETED_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "colab_browser_targeted.py"
TARGETED_SPEC = importlib.util.spec_from_file_location(
    "colab_browser_targeted", TARGETED_SCRIPT
)
assert TARGETED_SPEC is not None and TARGETED_SPEC.loader is not None
TARGETED = importlib.util.module_from_spec(TARGETED_SPEC)
TARGETED_SPEC.loader.exec_module(TARGETED)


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
        self.assertTrue(all(bar.synthetic_provenance_json is None for bar in bars))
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

    def test_stateless_generated_provenance_verifies_sparse_sessions_independently(self):
        sessions = (date(2024, 1, 2), date(2024, 4, 1))
        bars = verifiable_synthetic_daily_bars(("SPY", "QQQ"), sessions, seed=12)
        self.assertTrue(all(is_verified_synthetic_bar(bar) for bar in bars))
        self.assertTrue(
            all(
                (bar.adjusted_open, bar.adjusted_high, bar.adjusted_low, bar.adjusted_close)
                == (bar.open, bar.high, bar.low, bar.close)
                and bar.adjusted_volume == bar.volume
                for bar in bars
            )
        )
        changed = replace(
            bars[-1],
            high=bars[-1].high + 1,
            close=bars[-1].close + 1,
        )
        self.assertFalse(is_verified_synthetic_bar(changed))

    def test_verifiable_generator_has_varied_open_to_open_returns(self):
        sessions = tuple(
            date(2024, 1, day) for day in (2, 3, 4, 5, 8)
        )
        bars = verifiable_synthetic_daily_bars(("SPY",), sessions, seed=12)
        opens = [bar.open for bar in bars]
        returns = [current / previous - 1 for previous, current in zip(opens, opens[1:])]
        self.assertTrue(all(is_verified_synthetic_bar(bar) for bar in bars))
        self.assertTrue(any(value != 0 for value in returns))
        self.assertGreater(len(set(returns)), 1)

    def test_research_model_fixture_persists_verified_synthetic_only_bars(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            signal_date = TARGETED.seed_targeted_model_data(data_dir)
            signal_session = date.fromisoformat(signal_date)
            with ParquetMarketDataStore(
                data_dir / "market-data" / "market.duckdb"
            ) as store:
                bars = tuple(
                    bar
                    for symbol in ("SPY", "QLTARGET")
                    for bar in store.get_daily(
                        symbol, date(2024, 1, 2), signal_session
                    )
                )

        self.assertTrue(bars)
        self.assertEqual({bar.symbol for bar in bars}, {"SPY", "QLTARGET"})
        self.assertTrue(all(is_verified_synthetic_bar(bar) for bar in bars))
        self.assertEqual({bar.provider for bar in bars}, {"synthetic"})
        self.assertEqual({bar.license for bar in bars}, {"generated"})
        self.assertEqual({bar.data_origin for bar in bars}, {"synthetic_generated"})


if __name__ == "__main__":
    unittest.main()
