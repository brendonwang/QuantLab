"""Deterministic CPU LightGBM regression for the supported feature schema."""

from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl

from .features import FEATURE_COLUMNS
from .preprocessing import FeatureStandardizer


class LightGBMRegressor:
    """Fit LightGBM on an explicit partition and predict without refitting."""

    def __init__(self) -> None:
        self._params = {
            "objective": "regression",
            "metric": "l2",
            "learning_rate": 0.05,
            "num_leaves": 15,
            "deterministic": True,
            "force_col_wise": True,
            "num_threads": 1,
            "seed": 0,
            "verbosity": -1,
        }
        self._model: lgb.Booster | None = None

    @staticmethod
    def _features(features: pl.DataFrame) -> np.ndarray:
        # Reuse the shared exact-schema, numeric, finite-value validation.
        return FeatureStandardizer._values(features)

    def fit(self, training_features: pl.DataFrame, targets: np.ndarray) -> "LightGBMRegressor":
        """Fit using one finite realized absolute-return target per row."""
        x = self._features(training_features)
        targets = np.asarray(targets)
        if targets.ndim != 1:
            raise ValueError("targets must be one-dimensional")
        if len(targets) != len(x):
            raise ValueError("targets must align with training feature rows")
        if targets.dtype.kind not in "iuf":
            raise TypeError("targets must be numeric")
        y = targets.astype(np.float64, copy=False)
        if not np.isfinite(y).all():
            raise ValueError("targets must be finite absolute returns")
        dataset = lgb.Dataset(x, label=y, feature_name=list(FEATURE_COLUMNS))
        self._model = lgb.train(self._params, dataset, num_boost_round=100)
        return self

    def predict(self, features: pl.DataFrame) -> np.ndarray:
        """Predict with the fitted tree model."""
        if self._model is None:
            raise RuntimeError("fit must be called before predict")
        predictions = np.asarray(self._model.predict(self._features(features)), dtype=np.float64)
        if not np.isfinite(predictions).all():
            raise ValueError("prediction produced non-finite values")
        return predictions

    def save(self, path: str | Path) -> None:
        """Save a portable LightGBM text model."""
        if self._model is None:
            raise RuntimeError("fit must be called before save")
        self._model.save_model(str(path))

    @classmethod
    def load(cls, path: str | Path) -> "LightGBMRegressor":
        """Load a model only when its feature names match the supported schema."""
        model = cls()
        model._model = lgb.Booster(model_file=str(path))
        if model._model.feature_name() != list(FEATURE_COLUMNS):
            raise ValueError("model feature schema does not match supported columns")
        return model
