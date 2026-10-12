import unittest

import numpy as np
import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    LightGBMRegressor,
    RidgeRegressor,
    model_feature_importance,
)


def frame() -> pl.DataFrame:
    values = np.random.default_rng(42).normal(size=(40, len(FEATURE_COLUMNS)))
    return pl.DataFrame(values, schema=FEATURE_COLUMNS, orient="row")


class ModelImportanceTests(unittest.TestCase):
    def test_ridge_returns_signed_standardized_coefficients_and_shares(self):
        features = frame()
        target = features[FEATURE_COLUMNS[0]].to_numpy() - features[FEATURE_COLUMNS[1]].to_numpy()
        model = RidgeRegressor().fit(features, target)

        method, rows = model_feature_importance(model)

        self.assertEqual(method, "ridge_standardized_coefficient")
        self.assertEqual([row["feature"] for row in rows], list(FEATURE_COLUMNS))
        self.assertGreater(rows[0]["value"], 0)
        self.assertLess(rows[1]["value"], 0)
        self.assertAlmostEqual(sum(row["share"] for row in rows), 1.0)

    def test_lightgbm_returns_gain_and_zero_shares_when_no_gain(self):
        features = frame()
        model = LightGBMRegressor(num_boost_round=2).fit(
            features, np.full(features.height, 0.01)
        )

        method, rows = model_feature_importance(model)

        self.assertEqual(method, "lightgbm_gain")
        self.assertEqual([row["feature"] for row in rows], list(FEATURE_COLUMNS))
        self.assertTrue(all(row["value"] == row["importance"] for row in rows))
        self.assertTrue(all(row["share"] == 0 for row in rows))


if __name__ == "__main__":
    unittest.main()
