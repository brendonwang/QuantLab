"""Global feature importance for the supported portable models."""

from math import fsum, isfinite

import numpy as np

from .features import FEATURE_COLUMNS
from .lightgbm_regression import LightGBMRegressor
from .ridge import RidgeRegressor


def model_feature_importance(
    model: RidgeRegressor | LightGBMRegressor,
) -> tuple[str, list[dict[str, str | float]]]:
    """Return ordered global coefficients or gain with within-model shares."""
    if isinstance(model, RidgeRegressor):
        if model._coefficients is None:
            raise RuntimeError("fit must be called before feature importance")
        values = np.asarray(model._coefficients, dtype=np.float64)
        method = "ridge_standardized_coefficient"
        importance = np.abs(values)
    elif isinstance(model, LightGBMRegressor):
        if model._model is None:
            raise RuntimeError("fit must be called before feature importance")
        values = np.asarray(
            model._model.feature_importance(importance_type="gain"), dtype=np.float64
        )
        importance = values.copy()
        method = "lightgbm_gain"
    else:
        raise TypeError("only supported Ridge and LightGBM models have feature importance")

    if values.shape != (len(FEATURE_COLUMNS),) or not np.isfinite(values).all():
        raise ValueError("model feature importance is invalid")
    if (importance < 0).any() or not np.isfinite(importance).all():
        raise ValueError("model feature importance is invalid")
    total = fsum(float(value) for value in importance)
    if not isfinite(total):
        raise ValueError("model feature importance is invalid")
    return method, [
        {
            "feature": feature,
            "value": float(value),
            "importance": float(weight),
            "share": float(weight / total) if total else 0.0,
        }
        for feature, value, weight in zip(FEATURE_COLUMNS, values, importance, strict=True)
    ]
