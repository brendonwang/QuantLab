import tempfile
import unittest
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl
from quantlab_core import FEATURE_COLUMNS, LightGBMRegressor


def frame(rows: list[list[float]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=FEATURE_COLUMNS, orient="row")


class LightGBMRegressorTests(unittest.TestCase):
    def test_fit_predict_and_negative_realized_returns(self) -> None:
        x = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(30)])
        y = np.linspace(-0.08, -0.01, x.height)
        model = LightGBMRegressor().fit(x, y)
        predictions = model.predict(x)
        self.assertEqual(predictions.shape, (x.height,))
        self.assertTrue(np.isfinite(predictions).all())
        self.assertTrue((predictions < 0).all())

    def test_rejects_unfitted_predict_bad_schema_and_nonfinite_values(self) -> None:
        model = LightGBMRegressor()
        with self.assertRaises(RuntimeError):
            model.predict(frame([[1.0] * len(FEATURE_COLUMNS)]))
        reordered = frame([[1.0] * len(FEATURE_COLUMNS)]).select(list(reversed(FEATURE_COLUMNS)))
        with self.assertRaises(ValueError):
            model.fit(reordered, np.array([0.1]))
        invalid = frame([[float("nan")] * len(FEATURE_COLUMNS)])
        with self.assertRaises(ValueError):
            model.fit(invalid, np.array([0.1]))

    def test_rejects_bad_targets_and_uses_deterministic_cpu_defaults(self) -> None:
        x = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(3)])
        for y in (
            np.array([0.1]),
            np.array([[0.1], [0.2], [0.3]]),
            np.array([0.1, np.nan, 0.3]),
            np.array([True, False, True]),
            np.array(["0.1", "0.2", "0.3"]),
            np.array([object(), object(), object()], dtype=object),
        ):
            with self.assertRaises((ValueError, TypeError)):
                LightGBMRegressor().fit(x, y)
        params = LightGBMRegressor()._params
        self.assertEqual(params["seed"], 0)
        self.assertTrue(params["deterministic"])
        self.assertTrue(params["force_col_wise"])
        self.assertEqual(params["num_threads"], 1)

    def test_saved_model_loads_with_the_same_feature_schema_and_predictions(self) -> None:
        x = frame([[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(30)])
        model = LightGBMRegressor().fit(x, np.linspace(-0.08, 0.01, x.height))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "model.txt"
            model.save(path)
            loaded = LightGBMRegressor.load(path)
        np.testing.assert_allclose(loaded.predict(x), model.predict(x), rtol=0, atol=1e-12)

    def test_save_requires_a_fitted_model(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(RuntimeError):
                LightGBMRegressor().save(Path(temporary) / "model.txt")

    def test_load_rejects_a_different_feature_schema(self) -> None:
        features = lgb.Dataset(
            np.ones((3, len(FEATURE_COLUMNS))),
            label=np.zeros(3),
            feature_name=list(reversed(FEATURE_COLUMNS)),
        )
        booster = lgb.train({"objective": "regression", "verbosity": -1}, features, 1)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "incompatible-model.txt"
            booster.save_model(str(path))
            with self.assertRaisesRegex(ValueError, "feature schema"):
                LightGBMRegressor.load(path)


if __name__ == "__main__":
    unittest.main()
