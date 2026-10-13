import unittest
from datetime import date, timedelta

import polars as pl
from quantlab_core import (
    purged_temporal_split,
    purged_walk_forward_splits,
    xnys_sessions,
)
from quantlab_core.labels import LABEL_END_OFFSET_SESSIONS
from quantlab_core.temporal_split import LABEL_PURGE_SESSIONS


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
        self.assertEqual(len(split.train_sessions), 59)
        self.assertEqual(len(split.validation_sessions), 9)
        self.assertEqual(len(split.test_sessions), 15)
        self.assertEqual(len(split.purged_train_sessions), 11)
        self.assertEqual(len(split.purged_validation_sessions), 6)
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
            purged_temporal_split(pl.concat([frame, invalid_session]))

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
            positions[first_validation]
            - positions[split.train_sessions[-1]]
            - LABEL_END_OFFSET_SESSIONS,
            LABEL_PURGE_SESSIONS,
        )
        self.assertGreaterEqual(
            positions[first_test]
            - positions[split.validation_sessions[-1]]
            - LABEL_END_OFFSET_SESSIONS,
            1,
        )
        self.assertNotIn(omitted, split.purged_train_sessions)

    def test_walk_forward_expands_training_and_never_returns_final_holdout(self):
        frame = self.frame()
        result = purged_walk_forward_splits(frame)
        sessions = tuple(sorted(frame["session"].unique().to_list()))
        self.assertEqual(len(result.folds), 5)
        self.assertEqual(result.holdout_sessions, sessions[85:])
        self.assertEqual(len(result.holdout_sessions), 15)
        fold_sessions = set().union(
            *(set(fold.train_sessions) | set(fold.validation_sessions) for fold in result.folds)
        )
        self.assertTrue(fold_sessions.isdisjoint(result.holdout_sessions))
        self.assertEqual(
            [len(fold.train_sessions) for fold in result.folds],
            sorted(len(fold.train_sessions) for fold in result.folds),
        )
        calendar = xnys_sessions(sessions[0], sessions[-1])
        positions = {session: index for index, session in enumerate(calendar)}
        for fold in result.folds:
            self.assertLess(fold.train_sessions[-1], fold.validation_sessions[0])
            self.assertGreaterEqual(
                positions[fold.validation_sessions[0]]
                - positions[fold.train_sessions[-1]]
                - LABEL_END_OFFSET_SESSIONS,
                LABEL_PURGE_SESSIONS,
            )
            self.assertGreaterEqual(
                positions[result.holdout_sessions[0]]
                - positions[fold.validation_sessions[-1]]
                - LABEL_END_OFFSET_SESSIONS,
                1,
            )
            self.assertEqual(
                fold.train.height,
                2 * len(fold.train_sessions),
            )
            self.assertEqual(
                fold.validation.height,
                2 * len(fold.validation_sessions),
            )

    def test_manifest_holdout_uses_all_safe_development_sessions(self):
        frame = self.frame()
        sessions = tuple(sorted(frame["session"].unique().to_list()))
        calendar = xnys_sessions(sessions[-1], sessions[-1] + timedelta(days=40))
        holdout_sessions = tuple(calendar[1:6])

        result = purged_walk_forward_splits(frame, holdout_sessions=holdout_sessions)

        self.assertEqual(result.holdout_sessions, holdout_sessions)
        self.assertEqual(result.folds[-1].validation_sessions[-1], sessions[-7])

    def test_manifest_holdout_must_be_separate_and_ordered(self):
        frame = self.frame()
        sessions = tuple(sorted(frame["session"].unique().to_list()))
        after_frame = tuple(xnys_sessions(sessions[-1], sessions[-1] + timedelta(days=30))[1:6])

        with self.assertRaisesRegex(ValueError, "must precede"):
            purged_walk_forward_splits(frame, holdout_sessions=(sessions[-1],))
        with self.assertRaisesRegex(ValueError, "unique and ordered"):
            purged_walk_forward_splits(
                frame, holdout_sessions=(*after_frame[1:2], *after_frame[:1])
            )

    def test_walk_forward_rejects_insufficient_dates(self):
        with self.assertRaisesRegex(ValueError, "not enough sessions"):
            purged_walk_forward_splits(self.frame(10))


if __name__ == "__main__":
    unittest.main()
