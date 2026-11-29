import unittest
from datetime import date
from math import isnan, sqrt
from statistics import mean, stdev

import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    DailyOHLCV,
    build_point_in_time_features,
    xnys_sessions,
)


class PointInTimeFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sessions = xnys_sessions(date(2024, 1, 2), date(2025, 2, 1))[:220]

    def bars(self, change_future=False):
        result = []
        for symbol, growth in (("SPY", 0.001), ("AAA", 0.002), ("BBB", -0.001)):
            for index, session in enumerate(self.sessions):
                close = 100 * (1 + growth) ** index
                if change_future and index >= 215:
                    close *= 20
                result.append(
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
        return result

    def test_future_bars_do_not_change_prior_features_and_ranks_use_eligibility(self):
        membership = {session: ("AAA", "BBB") for session in self.sessions}
        first = build_point_in_time_features(self.bars(), membership)
        changed = build_point_in_time_features(self.bars(True), membership)
        self.assertIsInstance(first, pl.DataFrame)
        self.assertEqual(first.columns[:2], ["session", "symbol"])
        self.assertEqual(
            first.filter(pl.col("session") == self.sessions[-6])["momentum_20"].to_list(),
            changed.filter(pl.col("session") == self.sessions[-6])["momentum_20"].to_list(),
        )
        self.assertEqual(set(first["symbol"].unique().to_list()), {"AAA", "BBB"})
        self.assertNotIn("SPY", first["symbol"].to_list())
        last_session = self.sessions[-1]
        rows = first.filter(pl.col("session") == last_session).sort("symbol")
        self.assertAlmostEqual(
            rows.filter(pl.col("symbol") == "AAA")["momentum_5_percentile_rank"][0], 1.0
        )
        self.assertAlmostEqual(
            rows.filter(pl.col("symbol") == "BBB")["momentum_5_percentile_rank"][0], 0.5
        )

    def test_appending_future_sessions_preserves_all_prior_features(self):
        prior_sessions = self.sessions[:215]
        prior_end = prior_sessions[-1]
        bars = self.bars()
        prior_bars = [bar for bar in bars if bar.session <= prior_end]
        prior_membership = {session: ("AAA", "BBB") for session in prior_sessions}
        full_membership = {session: ("AAA", "BBB") for session in self.sessions}

        prior = build_point_in_time_features(prior_bars, prior_membership)
        appended = build_point_in_time_features(bars, full_membership).filter(
            pl.col("session") <= prior_end
        )
        prior_rows, appended_rows = prior.rows(named=True), appended.rows(named=True)
        self.assertEqual(len(prior_rows), len(appended_rows))
        for before, after in zip(prior_rows, appended_rows):
            self.assertEqual(
                (before["session"], before["symbol"]),
                (after["session"], after["symbol"]),
            )
            for name in FEATURE_COLUMNS:
                self.assertEqual(isnan(before[name]), isnan(after[name]))
                if not isnan(before[name]):
                    self.assertEqual(before[name], after[name], name)

    def test_rejects_missing_membership_session(self):
        membership = {session: ("AAA", "BBB") for session in self.sessions[1:]}
        with self.assertRaisesRegex(ValueError, "missing eligibility"):
            build_point_in_time_features(self.bars(), membership)

    def test_incomplete_eligible_symbol_does_not_change_ready_symbol_rank(self):
        baseline_membership = {session: ("AAA", "BBB") for session in self.sessions}
        baseline = build_point_in_time_features(self.bars(), baseline_membership)
        extra_bars = self.bars()
        extra_bars.extend(
            DailyOHLCV(
                "NEW", session, 50, 51, 49, 50, 1000, corporate_actions_status="verified"
            )
            for session in self.sessions[-50:]
        )
        membership = {
            session: ("AAA", "BBB", "NEW") if session in self.sessions[-50:] else ("AAA", "BBB")
            for session in self.sessions
        }
        with_incomplete = build_point_in_time_features(extra_bars, membership)
        day = self.sessions[-1]
        baseline_rank = baseline.filter((pl.col("session") == day) & (pl.col("symbol") == "AAA"))[
            "momentum_20_percentile_rank"
        ][0]
        incomplete_rank = with_incomplete.filter(
            (pl.col("session") == day) & (pl.col("symbol") == "AAA")
        )["momentum_20_percentile_rank"][0]
        self.assertAlmostEqual(baseline_rank, incomplete_rank)
        self.assertNotIn("NEW", with_incomplete["symbol"].to_list())

    def test_adjusted_returns_prior_only_volume_dollar_volume_and_spy_features(self):
        bars = []
        for symbol, base in (("SPY", 200), ("AAA", 100)):
            for i, session in enumerate(self.sessions):
                adjusted_close = base + i
                adjusted_volume = 4000 if i == len(self.sessions) - 1 else 2000
                bars.append(
                    DailyOHLCV(
                        symbol,
                        session,
                        50 + i,
                        51 + i,
                        49 + i,
                        50 + i,
                        1000,
                        adjusted_open=adjusted_close,
                        adjusted_high=adjusted_close + 0.2,
                        adjusted_low=adjusted_close - 0.2,
                        adjusted_close=adjusted_close,
                        adjusted_volume=adjusted_volume,
                    )
                )
        self.assertTrue(all(bar.corporate_actions_status == "unknown" for bar in bars))
        membership = {session: ("AAA",) for session in self.sessions}
        result = build_point_in_time_features(bars, membership)
        row = result.filter((pl.col("session") == self.sessions[-1]) & (pl.col("symbol") == "AAA"))
        self.assertAlmostEqual(row["momentum_5"][0], 319 / 314 - 1)
        self.assertAlmostEqual(row["momentum_20"][0], 319 / 299 - 1)
        self.assertAlmostEqual(row["momentum_60"][0], 319 / 259 - 1)
        self.assertAlmostEqual(row["relative_volume_20"][0], 2.0)
        self.assertAlmostEqual(row["dollar_volume"][0], (50 + len(self.sessions) - 1) * 1000)
        expected_returns = [
            (100 + i) / (99 + i) - 1 for i in range(len(self.sessions) - 20, len(self.sessions))
        ]
        self.assertAlmostEqual(row["short_term_reversal"][0], -expected_returns[-1])
        self.assertAlmostEqual(row["volatility_20"][0], stdev(expected_returns) * sqrt(252))
        self.assertAlmostEqual(row["atr_14"][0], 1.2 / 319)
        self.assertAlmostEqual(row["moving_average_distance_20"][0], 319 / 309.5 - 1)
        spy_momentum = 419 / 399 - 1
        self.assertAlmostEqual(row["spy_momentum_20"][0], spy_momentum)
        self.assertAlmostEqual(row["spy_momentum_60"][0], 419 / 359 - 1)
        self.assertAlmostEqual(
            row["market_relative_strength_20"][0], (319 / 299 - 1) - spy_momentum
        )
        spy_ma = sum(200 + i for i in range(len(self.sessions) - 200, len(self.sessions))) / 200
        self.assertAlmostEqual(row["spy_ma_200_distance"][0], 419 / spy_ma - 1)

    def test_rolling_means_match_statistics_mean(self):
        bars = []
        for symbol, base in (("SPY", 200), ("AAA", 100)):
            for i, session in enumerate(self.sessions):
                close = base + i / 7
                bars.append(
                    DailyOHLCV(
                        symbol,
                        session,
                        close,
                        close + (i % 5 + 1) / 10,
                        close - (i % 3 + 1) / 10,
                        close,
                        1000 + (i % 17),
                        corporate_actions_status="verified",
                    )
                )
        result = build_point_in_time_features(
            bars, {session: ("AAA",) for session in self.sessions}
        )
        row = result.filter(
            (pl.col("session") == self.sessions[-1]) & (pl.col("symbol") == "AAA")
        )
        closes = [100 + i / 7 for i in range(len(self.sessions))]
        volumes = [1000 + i % 17 for i in range(len(self.sessions))]
        true_ranges = [(0 % 5 + 1) / 10 + (0 % 3 + 1) / 10]
        true_ranges.extend(
            max(
                (i % 5 + 1) / 10 + (i % 3 + 1) / 10,
                abs(closes[i] + (i % 5 + 1) / 10 - closes[i - 1]),
                abs(closes[i] - (i % 3 + 1) / 10 - closes[i - 1]),
            )
            for i in range(1, len(self.sessions))
        )
        self.assertAlmostEqual(
            row["moving_average_distance_20"][0],
            closes[-1] / mean(closes[-20:]) - 1,
            places=15,
        )
        self.assertAlmostEqual(
            row["relative_volume_20"][0], volumes[-1] / mean(volumes[-21:-1]), places=15
        )
        self.assertAlmostEqual(
            row["atr_14"][0], mean(true_ranges[-14:]) / closes[-1], places=15
        )
        daily_returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        self.assertAlmostEqual(
            row["volatility_20"][0], stdev(daily_returns[-20:]) * sqrt(252), places=15
        )

    def test_empty_result_has_stable_columns(self):
        short_sessions = self.sessions[:100]
        bars = [
            DailyOHLCV(
                symbol, session, 100, 101, 99, 100, 1000,
                corporate_actions_status="verified",
            )
            for symbol in ("SPY", "AAA")
            for session in short_sessions
        ]
        result = build_point_in_time_features(
            bars, {session: ("AAA",) for session in short_sessions}
        )
        self.assertTrue(result.is_empty())
        self.assertEqual(result.columns[:2], ["session", "symbol"])
        self.assertIn("spy_ma_200_distance", result.columns)

    def test_raw_features_reject_unverified_action_snapshot(self):
        sessions = self.sessions[:2]
        bars = [
            DailyOHLCV(
                symbol,
                session,
                100,
                101,
                99,
                100,
                1000,
                corporate_actions_status="snapshot",
            )
            for symbol in ("SPY", "AAA")
            for session in sessions
        ]
        with self.assertRaisesRegex(ValueError, "raw prices require verified corporate actions"):
            build_point_in_time_features(bars, {session: ("AAA",) for session in sessions})

    def test_spy_200_session_feature_uses_trailing_200_closes(self):
        sessions = self.sessions[:200]
        bars = [
            DailyOHLCV(
                symbol, session, 100 + i, 101 + i, 99 + i, 100 + i, 1000,
                corporate_actions_status="verified",
            )
            for symbol in ("SPY", "AAA")
            for i, session in enumerate(sessions)
        ]
        result = build_point_in_time_features(
            bars, {session: ("AAA",) for session in sessions}
        )
        self.assertNotIn(sessions[198], result["session"].to_list())
        self.assertIn(sessions[199], result["session"].to_list())
        row = result.filter(
            (pl.col("session") == sessions[199]) & (pl.col("symbol") == "AAA")
        )
        self.assertAlmostEqual(row["spy_ma_200_distance"][0], 299 / 199.5 - 1)


if __name__ == "__main__":
    unittest.main()
