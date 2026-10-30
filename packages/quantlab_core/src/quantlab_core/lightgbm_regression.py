"""Deterministic CPU LightGBM regression for the supported feature schema."""

from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl

from .features import FEATURE_COLUMNS
from .preprocessing import FeatureStandardizer

LIGHTGBM_DEFAULT_LEARNING_RATE = 0.05
LIGHTGBM_DEFAULT_NUM_LEAVES = 15
LIGHTGBM_DEFAULT_NUM_BOOST_ROUND = 100


class LightGBMRegressor:
    """Fit LightGBM on an explicit partition and predict without refitting."""

    def __init__(
        self,
        learning_rate: float = LIGHTGBM_DEFAULT_LEARNING_RATE,
        num_leaves: int = LIGHTGBM_DEFAULT_NUM_LEAVES,
        num_boost_round: int = LIGHTGBM_DEFAULT_NUM_BOOST_ROUND,
        seed: int = 0,
    ) -> None:
        if isinstance(learning_rate, (bool, np.bool_)) or not isinstance(
            learning_rate, (int, float, np.integer, np.floating)
        ):
            raise ValueError("learning_rate must be positive, finite, and at most 1")
        try:
            learning_rate = float(learning_rate)
        except OverflowError:
            raise ValueError("learning_rate must be positive, finite, and at most 1") from None
        if not np.isfinite(learning_rate) or not 0 < learning_rate <= 1:
            raise ValueError("learning_rate must be positive, finite, and at most 1")
        if (
            isinstance(num_leaves, bool)
            or not isinstance(num_leaves, int)
            or not 2 <= num_leaves <= 255
        ):
            raise ValueError("num_leaves must be an integer from 2 to 255")
        if (
            isinstance(num_boost_round, bool)
            or not isinstance(num_boost_round, int)
            or not 1 <= num_boost_round <= 1000
        ):
            raise ValueError("num_boost_round must be an integer from 1 to 1000")
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32 - 1:
            raise ValueError("seed must be an unsigned 32-bit integer")
        self._params = {
            "objective": "regression",
            "metric": "l2",
            "learning_rate": float(learning_rate),
            "num_leaves": num_leaves,
            "deterministic": True,
            "force_col_wise": True,
            "num_threads": 1,
            "seed": seed,
            "verbosity": -1,
        }
        self._num_boost_round = num_boost_round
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
        self._model = lgb.train(self._params, dataset, num_boost_round=self._num_boost_round)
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
