import unittest
from unittest.mock import patch

import numpy as np
import polars as pl
from quantlab_core import FEATURE_COLUMNS, LightGBMRegressor, bounded_hyperparameter_search
from quantlab_core.ridge import RidgeRegressor


def frame(rows):
    return pl.DataFrame(rows, schema=FEATURE_COLUMNS, orient="row")


class ModelSearchTests(unittest.TestCase):
    def setUp(self):
        self.train = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(3)])
        self.validation = frame([[4.0 + j for j in range(len(FEATURE_COLUMNS))]])
        self.train_y = np.array([0.01, 0.02, 0.03])
        self.validation_y = np.array([0.04])

    def test_caps_candidates_at_sixteen(self):
        with self.assertRaisesRegex(ValueError, "1 to 16"):
            bounded_hyperparameter_search(
                self.train,
                self.train_y,
                self.validation,
                self.validation_y,
                [{"alpha": 1.0}] * 17,
            )

    def test_seed_is_uint32_and_reaches_lightgbm(self):
        with self.assertRaisesRegex(ValueError, "unsigned 32-bit"):
            bounded_hyperparameter_search(
                self.train,
                self.train_y,
                self.validation,
                self.validation_y,
                [{"model": "lightgbm"}],
                seed=True,
            )
        with patch("quantlab_core.model_search.LightGBMRegressor") as model:
            model.return_value.predict.return_value = np.array([0.04])
            bounded_hyperparameter_search(
                self.train,
                self.train_y,
                self.validation,
                self.validation_y,
                [{"model": "lightgbm"}],
                seed=0xFFFFFFFF,
            )
            self.assertEqual(model.call_args.kwargs["seed"], 0xFFFFFFFF)

    def test_validates_partitions_and_candidate_settings(self):
        with self.assertRaisesRegex(ValueError, "schema"):
            bounded_hyperparameter_search(
                self.train,
                self.train_y,
                self.validation.select(list(reversed(FEATURE_COLUMNS))),
                self.validation_y,
                [{"alpha": 1.0}],
            )
        with self.assertRaisesRegex(ValueError, "validation targets"):
            bounded_hyperparameter_search(
                self.train, self.train_y, self.validation, np.array([np.nan]), [{"alpha": 1.0}]
            )
        with self.assertRaisesRegex(ValueError, "positive and finite"):
            bounded_hyperparameter_search(
                self.train, self.train_y, self.validation, self.validation_y, [{"alpha": -1.0}]
            )

    def test_bounds_lightgbm_search_complexity_and_parameters(self):
        with self.assertRaisesRegex(ValueError, "learning_rate"):
            LightGBMRegressor(learning_rate=True)
        with self.assertRaisesRegex(ValueError, "num_leaves"):
            LightGBMRegressor(num_leaves=256)
        with self.assertRaisesRegex(ValueError, "num_boost_round"):
            LightGBMRegressor(num_boost_round=1001)

    def test_ties_keep_candidate_order_and_fit_only_training_rows(self):
        fitted_rows = []
        original_fit = RidgeRegressor.fit

        def fit_spy(model, features, targets):
            fitted_rows.append(features)
            return original_fit(model, features, targets)

        candidates = [{"alpha": 0.5}, {"alpha": 0.5}]
        with patch.object(RidgeRegressor, "fit", fit_spy):
            result = bounded_hyperparameter_search(
                self.train, self.train_y, self.validation, self.validation_y, candidates
            )
        self.assertEqual(result.best_settings, candidates[0])
        self.assertEqual(len(result.trials), 2)
        self.assertEqual(result.trials[0].validation_mse, result.trials[1].validation_mse)
        self.assertEqual(fitted_rows, [self.train, self.train])


if __name__ == "__main__":
    unittest.main()
