import unittest
from datetime import date
from unittest.mock import patch

import numpy as np
import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    DailyOHLCV,
    RidgeRegressor,
    build_point_in_time_features,
    infer_five_session_return_series,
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
                    DailyOHLCV(
                        symbol,
                        session,
                        close,
                        close + 1,
                        close - 1,
                        close,
                        1000,
                        corporate_actions_status="verified",
                    )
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

    def test_accepts_exact_200_session_window_through_signal_close(self):
        first_session = self.sessions[-200]
        bars = [bar for bar in self.bars if bar.session >= first_session]

        predictions = infer_five_session_returns(
            self.model, bars, self.signal_session, ["AAA"]
        )

        self.assertEqual(predictions["session"].to_list(), [self.signal_session])
        self.assertEqual(predictions["symbol"].to_list(), ["AAA"])
        self.assertAlmostEqual(predictions["expected_absolute_return_5d"][0], 0.05)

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

    def test_series_predicts_once_and_sorts_existing_point_in_time_features(self):
        eligible = {session: ("AAA", "BBB") for session in self.sessions}
        features = build_point_in_time_features(self.bars, eligible)
        features = features.tail(6).reverse()
        with patch.object(self.model, "predict", wraps=self.model.predict) as predict:
            result = infer_five_session_return_series(self.model, features)
        predict.assert_called_once()
        self.assertEqual(result.columns, ["session", "symbol", "expected_absolute_return_5d"])
        self.assertEqual(
            list(zip(result["session"].to_list(), result["symbol"].to_list())),
            sorted(zip(features["session"].to_list(), features["symbol"].to_list())),
        )
        np.testing.assert_allclose(result["expected_absolute_return_5d"], 0.05)

    def test_series_rejects_duplicate_pairs_invalid_sessions_and_invalid_forecasts(self):
        eligible = {session: ("AAA",) for session in self.sessions}
        frame = build_point_in_time_features(self.bars, eligible).tail(2)
        with self.assertRaisesRegex(ValueError, "unique session/symbol"):
            infer_five_session_return_series(self.model, pl.concat([frame, frame.head(1)]))
        invalid_session = frame.head(1).with_columns(pl.lit(date(2024, 1, 6)).alias("session"))
        with self.assertRaisesRegex(ValueError, "XNYS session"):
            infer_five_session_return_series(self.model, invalid_session)
        with patch.object(self.model, "predict", return_value=np.array([-1.01])):
            with self.assertRaisesRegex(ValueError, "invalid absolute-return forecast"):
                infer_five_session_return_series(self.model, frame)

    def test_series_normalizes_symbols_before_duplicate_validation(self):
        eligible = {session: ("AAA",) for session in self.sessions}
        frame = build_point_in_time_features(self.bars, eligible).tail(2)
        lowercase = frame.head(1).with_columns(pl.lit("aaa").alias("symbol"))

        result = infer_five_session_return_series(self.model, lowercase)
        self.assertEqual(result["symbol"].to_list(), ["AAA"])

        with self.assertRaisesRegex(ValueError, "unique session/symbol"):
            infer_five_session_return_series(self.model, pl.concat([frame.head(1), lowercase]))

    def test_series_rejects_invalid_ticker_symbols(self):
        eligible = {session: ("AAA",) for session in self.sessions}
        frame = build_point_in_time_features(self.bars, eligible).tail(1)
        invalid = frame.with_columns(pl.lit("BAD/TICKER").alias("symbol"))

        with self.assertRaisesRegex(ValueError, "valid ticker symbols"):
            infer_five_session_return_series(self.model, invalid)


if __name__ == "__main__":
    unittest.main()
