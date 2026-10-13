"""Leakage-safe scaling for point-in-time model features."""

import numpy as np
import polars as pl

from .features import FEATURE_COLUMNS


class FeatureStandardizer:
    """Standardize the supported feature-only schema using explicitly fitted statistics."""

    def __init__(self) -> None:
        self._mean: np.ndarray | None = None
        self._scale: np.ndarray | None = None

    @staticmethod
    def _values(features: pl.DataFrame) -> np.ndarray:
        if not isinstance(features, pl.DataFrame):
            raise TypeError("features must be a Polars DataFrame")
        if tuple(features.columns) != FEATURE_COLUMNS:
            raise ValueError("features must use the exact supported ordered feature schema")
        if features.is_empty():
            raise ValueError("features must contain at least one row")
        if any(not dtype.is_numeric() for dtype in features.dtypes):
            raise TypeError("feature columns must be numeric")
        values = features.to_numpy().astype(np.float64, copy=False)
        if not np.isfinite(values).all():
            raise ValueError("features must not contain null, NaN, or infinite values")
        return values

    def fit(self, training_features: pl.DataFrame) -> "FeatureStandardizer":
        """Learn population means and scales from the training partition only."""
        values = self._values(training_features)
        with np.errstate(over="ignore", invalid="ignore"):
            mean = values.mean(axis=0)
            scale = values.std(axis=0)
        if not np.isfinite(mean).all() or not np.isfinite(scale).all():
            raise ValueError("training features produce non-finite preprocessing statistics")
        scale[scale == 0] = 1.0
        self._mean, self._scale = mean, scale
        return self

    def transform(self, features: pl.DataFrame) -> pl.DataFrame:
        """Apply fitted training statistics without learning from this partition."""
        if self._mean is None or self._scale is None:
            raise RuntimeError("fit must be called before transform")
        values = self._values(features)
        return pl.DataFrame((values - self._mean) / self._scale, schema=FEATURE_COLUMNS)
