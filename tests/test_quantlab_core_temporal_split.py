import unittest
from datetime import date, timedelta

import polars as pl
from quantlab_core import purged_temporal_split, xnys_sessions


class PurgedTemporalSplitTests(unittest.TestCase):
    def frame(self, count=100):
        start = date(2020, 1, 1)
        sessions = xnys_sessions(start, start + timedelta(days=count * 2))[:count]
        rows = [
            {"session": session, "symbol": symbol, "value": i}
            for i, session in enumerate(sessions)
            for symbol in ("AAA", "BBB")
        ]
        return pl.DataFrame(rows).sample(fraction=1, shuffle=True, seed=9)

    def test_splits_whole_sorted_dates_and_reports_purges(self):
        split = purged_temporal_split(self.frame())
        self.assertEqual(len(split.train_sessions), 65)
        self.assertEqual(len(split.validation_sessions), 10)
        self.assertEqual(len(split.test_sessions), 15)
        self.assertEqual(len(split.purged_train_sessions), 5)
        self.assertEqual(len(split.purged_validation_sessions), 5)
        for partition, sessions in (
            (split.train, split.train_sessions),
            (split.validation, split.validation_sessions),
            (split.test, split.test_sessions),
        ):
            actual_sessions = partition["session"].unique(maintain_order=True).to_list()
            self.assertEqual(actual_sessions, list(sessions))
            self.assertEqual(partition.height, 2 * len(sessions))
            self.assertEqual(partition["session"].to_list(), sorted(partition["session"].to_list()))
        self.assertLess(split.train_sessions[-1], split.validation_sessions[0])
        self.assertLess(split.validation_sessions[-1], split.test_sessions[0])

    def test_validates_types_fractions_and_nonempty_purged_partitions(self):
        frame = self.frame()
        with self.assertRaisesRegex(TypeError, "Polars"):
            purged_temporal_split([])
        with self.assertRaisesRegex(ValueError, "sum to less"):
            purged_temporal_split(frame, 0.6, 0.4)
        with self.assertRaisesRegex(ValueError, "not enough sessions"):
            purged_temporal_split(self.frame(20))
        with self.assertRaisesRegex(TypeError, "Date"):
            purged_temporal_split(frame.with_columns(pl.col("session").cast(pl.String)))
        with self.assertRaisesRegex(ValueError, "XNYS"):
            invalid_session = pl.DataFrame(
                {"session": [date(2020, 1, 4)], "symbol": ["AAA"], "value": [0]}
            )
            purged_temporal_split(
                pl.concat([frame, invalid_session])
            )

    def test_purge_uses_calendar_distance_when_an_observed_session_is_missing(self):
        frame = self.frame()
        omitted = sorted(frame["session"].unique().to_list())[68]
        frame = frame.filter(pl.col("session") != omitted)
        split = purged_temporal_split(frame)
        first_validation = split.validation_sessions[0]
        first_test = split.test_sessions[0]
        calendar = xnys_sessions(frame["session"].min(), frame["session"].max())
        positions = {session: index for index, session in enumerate(calendar)}
        self.assertGreaterEqual(
            positions[first_validation] - positions[split.train_sessions[-1]], 6
        )
        self.assertGreaterEqual(
            positions[first_test] - positions[split.validation_sessions[-1]], 6
        )
        self.assertNotIn(omitted, split.purged_train_sessions)


if __name__ == "__main__":
    unittest.main()
