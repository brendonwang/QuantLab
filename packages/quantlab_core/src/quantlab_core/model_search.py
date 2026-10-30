"""Small deterministic search over explicit training and validation partitions."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import polars as pl

from .lightgbm_regression import (
    LIGHTGBM_DEFAULT_LEARNING_RATE,
    LIGHTGBM_DEFAULT_NUM_BOOST_ROUND,
    LIGHTGBM_DEFAULT_NUM_LEAVES,
    LightGBMRegressor,
)
from .preprocessing import FeatureStandardizer
from .ridge import RidgeRegressor

MAX_SEARCH_CANDIDATES = 16


@dataclass(frozen=True)
class SearchTrial:
    settings: dict[str, int | float | str]
    validation_mse: float


@dataclass(frozen=True)
class HyperparameterSearchResult:
    best_settings: dict[str, int | float | str]
    best_validation_mse: float
    trials: tuple[SearchTrial, ...]


def normalize_hyperparameter_candidates(
    candidates: Sequence[Mapping[str, int | float | str]],
    model_type: str | None = None,
) -> tuple[tuple[str, dict[str, int | float | str]], ...]:
    """Return resolved model types with complete parameter-only settings maps."""
    if model_type is not None and (
        not isinstance(model_type, str) or model_type not in {"ridge", "lightgbm"}
    ):
        raise ValueError("model_type must be ridge or lightgbm")
    if (
        not isinstance(candidates, Sequence)
        or isinstance(candidates, (str, bytes, bytearray))
        or not candidates
        or len(candidates) > MAX_SEARCH_CANDIDATES
    ):
        raise ValueError(f"candidates must contain 1 to {MAX_SEARCH_CANDIDATES} settings")

    normalized = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            raise ValueError("each candidate must be a settings object")
        settings = dict(candidate)
        has_model_discriminator = "model" in settings
        candidate_model_type = settings.pop("model", None)
        if has_model_discriminator and (
            not isinstance(candidate_model_type, str)
            or candidate_model_type not in {"ridge", "lightgbm"}
        ):
            raise ValueError("candidate model must be ridge or lightgbm")
        if (
            model_type is not None
            and has_model_discriminator
            and candidate_model_type != model_type
        ):
            raise ValueError("candidate model does not match registered model type")
        selected_model_type = model_type or candidate_model_type or "ridge"
        if selected_model_type == "lightgbm":
            settings.setdefault("learning_rate", LIGHTGBM_DEFAULT_LEARNING_RATE)
            settings.setdefault("num_leaves", LIGHTGBM_DEFAULT_NUM_LEAVES)
            settings.setdefault("num_boost_round", LIGHTGBM_DEFAULT_NUM_BOOST_ROUND)
        normalized.append((selected_model_type, settings))
    return tuple(normalized)


def bounded_hyperparameter_search(
    training_features: pl.DataFrame,
    training_targets: np.ndarray,
    validation_features: pl.DataFrame,
    validation_targets: np.ndarray,
    candidates: Sequence[Mapping[str, int | float | str]],
    *,
    seed: int = 0,
    model_type: str | None = None,
) -> HyperparameterSearchResult:
    """Select by validation MSE; candidate order breaks exact ties deterministically."""
    if type(seed) is not int or not 0 <= seed <= 0xFFFFFFFF:
        raise ValueError("seed must be an unsigned 32-bit integer")
    training_x = FeatureStandardizer._values(training_features)
    validation_x = FeatureStandardizer._values(validation_features)
    train_y = _targets(training_targets, len(training_x), "training")
    validation_y = _targets(validation_targets, len(validation_x), "validation")
    normalized_candidates = normalize_hyperparameter_candidates(candidates, model_type)

    trials: list[SearchTrial] = []
    for candidate, (selected_model_type, settings) in zip(
        candidates, normalized_candidates, strict=True
    ):
        if selected_model_type == "ridge" and set(settings) == {"alpha"}:
            model = RidgeRegressor(**settings)
        elif selected_model_type == "lightgbm" and set(settings) <= {
            "learning_rate",
            "num_leaves",
            "num_boost_round",
        }:
            model = LightGBMRegressor(**settings, seed=seed)
        else:
            raise ValueError("candidate must specify ridge alpha or LightGBM settings")
        model.fit(training_features, train_y)
        predictions = model.predict(validation_features)
        mse = float(np.mean((predictions - validation_y) ** 2))
        if not np.isfinite(mse):
            raise ValueError("validation MSE must be finite")
        trial_settings = (
            {"model": selected_model_type, **settings}
            if model_type is None and "model" in candidate
            else settings
        )
        trials.append(SearchTrial(trial_settings, mse))

    winner = min(range(len(trials)), key=lambda index: (trials[index].validation_mse, index))
    return HyperparameterSearchResult(
        best_settings=dict(trials[winner].settings),
        best_validation_mse=trials[winner].validation_mse,
        trials=tuple(trials),
    )


def _targets(targets: np.ndarray, row_count: int, partition: str) -> np.ndarray:
    values = np.asarray(targets)
    if values.ndim != 1:
        raise ValueError(f"{partition} targets must be one-dimensional")
    if len(values) != row_count:
        raise ValueError(f"{partition} targets must align with feature rows")
    if values.dtype.kind not in "iuf":
        raise TypeError(f"{partition} targets must be numeric")
    values = values.astype(np.float64, copy=False)
    if not np.isfinite(values).all():
        raise ValueError(f"{partition} targets must be finite")
    return values
