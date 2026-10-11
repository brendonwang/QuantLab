"""Deterministic Ridge regression for the supported feature schema."""

import numpy as np
import polars as pl

from .features import FEATURE_COLUMNS
from .preprocessing import FeatureStandardizer


class RidgeRegressor:
    """Fit Ridge on an explicit training partition and predict without refitting."""

    def __init__(self, alpha: float = 1.0) -> None:
        if (
            isinstance(alpha, (bool, np.bool_))
            or not isinstance(alpha, (int, float, np.integer, np.floating))
            or not np.isfinite(alpha)
            or alpha <= 0
        ):
            raise ValueError("alpha must be positive and finite")
        self.alpha = float(alpha)
        self._standardizer = FeatureStandardizer()
        self._coefficients: np.ndarray | None = None
        self._intercept: float | None = None

    def fit(self, training_features: pl.DataFrame, targets: np.ndarray) -> "RidgeRegressor":
        """Fit using one finite absolute-return target per training row."""
        if not isinstance(training_features, pl.DataFrame):
            raise TypeError("training_features must be a Polars DataFrame")
        targets = np.asarray(targets)
        if targets.ndim != 1:
            raise ValueError("targets must be one-dimensional")
        if len(targets) != training_features.height:
            raise ValueError("targets must align with training feature rows")
        y = targets.astype(np.float64, copy=False)
        if not np.isfinite(y).all():
            raise ValueError("targets must be finite absolute returns")

        self._standardizer.fit(training_features)
        x = self._standardizer.transform(training_features).to_numpy()
        y_mean = float(y.mean())
        centered_y = y - y_mean
        coefficients = np.linalg.solve(
            x.T @ x + self.alpha * np.eye(len(FEATURE_COLUMNS)), x.T @ centered_y
        )
        if not np.isfinite(coefficients).all() or not np.isfinite(y_mean):
            raise ValueError("fit produced non-finite parameters")
        self._coefficients, self._intercept = coefficients, y_mean
        return self

    def predict(self, features: pl.DataFrame) -> np.ndarray:
        """Predict with the training-only standardization statistics."""
        if self._coefficients is None or self._intercept is None:
            raise RuntimeError("fit must be called before predict")
        values = self._standardizer.transform(features).to_numpy()
        predictions = values @ self._coefficients + self._intercept
        if not np.isfinite(predictions).all():
            raise ValueError("prediction produced non-finite values")
        return predictions
