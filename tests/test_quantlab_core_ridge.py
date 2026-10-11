import unittest

import numpy as np
import polars as pl
from quantlab_core import FEATURE_COLUMNS, RidgeRegressor


def frame(rows: list[list[float]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=FEATURE_COLUMNS, orient="row")


class RidgeRegressorTests(unittest.TestCase):
    def test_fit_training_and_predict_validation(self) -> None:
        training = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(8)])
        target = np.linspace(0.01, 0.08, training.height)
        model = RidgeRegressor(alpha=0.5).fit(training, target)
        predictions = model.predict(frame([[20.0 + j for j in range(len(FEATURE_COLUMNS))]]))
        self.assertEqual(predictions.shape, (1,))
        self.assertTrue(np.isfinite(predictions).all())

    def test_rejects_misaligned_or_invalid_targets_and_alpha(self) -> None:
        x = frame([[1.0] * len(FEATURE_COLUMNS), [2.0] * len(FEATURE_COLUMNS)])
        with self.assertRaises(ValueError):
            RidgeRegressor().fit(x, np.array([0.1]))
        for y in (np.array([[0.1], [0.2]]), np.array([0.1, np.nan])):
            with self.assertRaises(ValueError):
                RidgeRegressor().fit(x, y)
        for alpha in (0, -1, np.inf, np.nan, True, "1"):
            with self.assertRaises(ValueError):
                RidgeRegressor(alpha)

    def test_negative_realized_returns_are_valid_targets(self) -> None:
        x = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(4)])
        model = RidgeRegressor().fit(x, np.array([-0.08, 0.01, -0.02, 0.04]))
        predictions = model.predict(x)
        self.assertTrue(np.isfinite(predictions).all())

    def test_constant_features_and_targets_are_finite(self) -> None:
        x = frame([[3.0] * len(FEATURE_COLUMNS)] * 3)
        model = RidgeRegressor().fit(x, np.array([0.02, 0.02, 0.02]))
        np.testing.assert_allclose(model.predict(x), [0.02, 0.02, 0.02])

    def test_prediction_does_not_refit_on_validation_partition(self) -> None:
        train = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(5)])
        validation = frame([[10.0 + j for j in range(len(FEATURE_COLUMNS))]])
        model = RidgeRegressor().fit(train, np.array([0.01, 0.02, 0.04, 0.08, 0.16]))
        before = model.predict(validation)
        model.predict(frame([[-1000.0 - j for j in range(len(FEATURE_COLUMNS))]]))
        np.testing.assert_array_equal(model.predict(validation), before)


if __name__ == "__main__":
    unittest.main()
