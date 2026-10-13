import unittest
from dataclasses import replace
from datetime import date

import numpy as np
import polars as pl
from quantlab_core import (
    compare_walk_forward_predictions,
    purged_walk_forward_splits,
    xnys_sessions,
)


class ModelEvaluationTests(unittest.TestCase):
    def setUp(self):
        sessions = xnys_sessions(date(2020, 1, 1), date(2020, 12, 31))[:100]
        self.frame = pl.DataFrame(
            [
                {"session": session, "symbol": symbol, "target": target}
                for index, session in enumerate(sessions)
                for symbol, target in (("AAA", 0.01), ("BBB", -0.02))
            ]
        )
        self.validation = purged_walk_forward_splits(self.frame)

    def predictions(self):
        result = {name: [] for name in ("momentum_baseline", "ridge", "lightgbm")}
        for fold_index, fold in enumerate(self.validation.folds):
            base = fold.validation.select("session", "symbol")
            target = fold.validation["target"].to_numpy()
            values = {
                "momentum_baseline": np.zeros(len(target)),
                "ridge": target.copy(),
                "lightgbm": target + (fold_index + 1) * 0.01,
            }
            for model, prediction in values.items():
                result[model].append(
                    pl.DataFrame(
                        {
                            "session": base["session"],
                            "symbol": base["symbol"],
                            "prediction": prediction,
                        }
                    )
                )
        return result

    def test_reports_matched_pooled_and_fold_metrics_without_holdout(self):
        report = compare_walk_forward_predictions(self.validation, self.predictions())
        by_model = {summary.model: summary for summary in report.models}
        self.assertEqual(report.target, "absolute_five_session_open_to_open_return")
        self.assertEqual(report.verification_status, "unverified")
        self.assertEqual(len(by_model["ridge"].folds), 5)
        self.assertEqual(by_model["ridge"].pooled_mse, 0.0)
        self.assertEqual(by_model["ridge"].pooled_mse_delta_vs_momentum_baseline, -0.00025)
        self.assertAlmostEqual(by_model["lightgbm"].fold_mse_range, 0.0024)
        self.assertEqual(by_model["momentum_baseline"].pooled_mse_delta_vs_momentum_baseline, 0.0)
        self.assertLess(
            by_model["ridge"].folds[-1].validation_end, self.validation.holdout_sessions[0]
        )

    def test_aligns_prediction_rows_by_session_and_symbol(self):
        predictions = self.predictions()
        predictions["ridge"] = [frame.reverse() for frame in predictions["ridge"]]
        report = compare_walk_forward_predictions(self.validation, predictions)
        ridge = next(summary for summary in report.models if summary.model == "ridge")
        self.assertEqual(ridge.pooled_mse, 0.0)

    def test_rejects_missing_baseline_or_incomplete_prediction_rows(self):
        predictions = self.predictions()
        with self.assertRaisesRegex(ValueError, "momentum baseline"):
            compare_walk_forward_predictions(self.validation, {"ridge": predictions["ridge"]})
        predictions["ridge"][0] = predictions["ridge"][0].head(1)
        with self.assertRaisesRegex(ValueError, "same validation"):
            compare_walk_forward_predictions(self.validation, predictions)

    def test_rejects_nonfinite_predictions_and_wrong_fold_count(self):
        predictions = self.predictions()
        predictions["ridge"][0] = predictions["ridge"][0].with_columns(
            pl.lit(float("nan")).alias("prediction")
        )
        with self.assertRaisesRegex(ValueError, "finite"):
            compare_walk_forward_predictions(self.validation, predictions)
        with self.assertRaisesRegex(ValueError, "five purged"):
            compare_walk_forward_predictions(
                self.validation.__class__(
                    self.validation.folds[:4], self.validation.holdout_sessions
                ),
                self.predictions(),
            )

    def test_rejects_training_rows_that_cross_validation_or_mismatch_boundaries(self):
        fold = self.validation.folds[0]
        mismatched_fold = replace(fold, train_sessions=fold.train_sessions[:-1])
        mismatched = replace(self.validation, folds=(mismatched_fold, *self.validation.folds[1:]))
        with self.assertRaisesRegex(ValueError, "training rows must match"):
            compare_walk_forward_predictions(mismatched, self.predictions())

        first_validation = fold.validation_sessions[0]
        calendar = xnys_sessions(self.frame["session"].min(), first_validation)
        recent_training_session = calendar[-12]
        train = pl.concat(
            [fold.train, self.frame.filter(pl.col("session") == recent_training_session)]
        )
        purged = tuple(
            session for session in fold.purged_train_sessions if session != recent_training_session
        )
        leaking_fold = replace(
            fold,
            train=train,
            train_sessions=(*fold.train_sessions, recent_training_session),
            purged_train_sessions=purged,
        )
        leaking = replace(self.validation, folds=(leaking_fold, *self.validation.folds[1:]))
        with self.assertRaisesRegex(ValueError, "purged before each validation"):
            compare_walk_forward_predictions(leaking, self.predictions())

    def test_rejects_nonexpanding_training_windows(self):
        fold = self.validation.folds[1]
        first_session = fold.train_sessions[0]
        trimmed_fold = replace(
            fold,
            train=fold.train.filter(pl.col("session") != first_session),
            train_sessions=fold.train_sessions[1:],
        )
        nonexpanding = replace(
            self.validation,
            folds=(self.validation.folds[0], trimmed_fold, *self.validation.folds[2:]),
        )
        with self.assertRaisesRegex(ValueError, "training windows must expand"):
            compare_walk_forward_predictions(nonexpanding, self.predictions())

    def test_rejects_validation_labels_that_reach_the_holdout(self):
        fold = self.validation.folds[-1]
        calendar = xnys_sessions(fold.validation_sessions[-1], self.validation.holdout_sessions[0])
        unsafe_holdout = (calendar[-2], *self.validation.holdout_sessions)
        unsafe = replace(self.validation, holdout_sessions=unsafe_holdout)
        with self.assertRaisesRegex(ValueError, "untouched final holdout"):
            compare_walk_forward_predictions(unsafe, self.predictions())


if __name__ == "__main__":
    unittest.main()
