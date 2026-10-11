import unittest
from datetime import date
from unittest.mock import patch

import numpy as np
import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    DailyOHLCV,
    RidgeRegressor,
    infer_five_session_returns,
    xnys_sessions,
)


class LocalInferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = xnys_sessions(date(2024, 1, 2), date(2025, 2, 1))[-220:]
        cls.signal_session = cls.sessions[-1]
        cls.bars = []
        for symbol, growth in (("SPY", 0.001), ("AAA", 0.002), ("BBB", -0.001)):
            for index, session in enumerate(cls.sessions):
                close = 100 * (1 + growth) ** index
                cls.bars.append(
                    DailyOHLCV(symbol, session, close, close + 1, close - 1, close, 1000)
                )
        training = pl.DataFrame(
            [[float(row + column) for column in range(len(FEATURE_COLUMNS))] for row in range(3)],
            schema=FEATURE_COLUMNS,
            orient="row",
        )
        cls.training = training
        cls.model = RidgeRegressor().fit(training, np.full(3, 0.05))

    def test_returns_deterministic_forecasts_for_exact_point_in_time_universe(self):
        predictions = infer_five_session_returns(
            self.model, self.bars, self.signal_session, ["bbb", "aaa"]
        )
        self.assertEqual(predictions.columns, ["session", "symbol", "expected_absolute_return_5d"])
        self.assertEqual(predictions["session"].to_list(), [self.signal_session] * 2)
        self.assertEqual(predictions["symbol"].to_list(), ["AAA", "BBB"])
        np.testing.assert_allclose(predictions["expected_absolute_return_5d"], [0.05, 0.05])

    def test_negative_simple_return_is_valid_but_below_total_loss_is_rejected(self):
        negative_model = RidgeRegressor().fit(self.training, np.full(3, -0.05))
        predictions = infer_five_session_returns(
            negative_model, self.bars, self.signal_session, ["AAA"]
        )
        self.assertAlmostEqual(predictions["expected_absolute_return_5d"][0], -0.05)
        with patch.object(self.model, "predict", return_value=np.array([-1.01])):
            with self.assertRaisesRegex(ValueError, "invalid absolute-return forecast"):
                infer_five_session_returns(self.model, self.bars, self.signal_session, ["AAA"])

    def test_rejects_future_bars_duplicate_universe_members_and_incomplete_warmup(self):
        future_session = xnys_sessions(self.signal_session, date(2025, 2, 7))[-1]
        future_bar = DailyOHLCV("AAA", future_session, 100, 101, 99, 100, 1000)
        with self.assertRaisesRegex(ValueError, "after the signal"):
            infer_five_session_returns(
                self.model, [*self.bars, future_bar], self.signal_session, ["AAA"]
            )
        with self.assertRaisesRegex(ValueError, "must be unique"):
            infer_five_session_returns(self.model, self.bars, self.signal_session, ["AAA", "aaa"])
        short_sessions = self.sessions[-100:]
        short_bars = [bar for bar in self.bars if bar.session in short_sessions]
        with self.assertRaisesRegex(ValueError, "complete feature history"):
            infer_five_session_returns(self.model, short_bars, self.signal_session, ["AAA"])


if __name__ == "__main__":
    unittest.main()
