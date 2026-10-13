"""Matched, purged walk-forward prediction diagnostics."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from math import fsum, isfinite
from statistics import median

import numpy as np
import polars as pl

from .calendar import xnys_sessions
from .temporal_split import (
    MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE,
    MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE,
    WalkForwardValidation,
)

_MODELS = {"momentum_baseline", "ridge", "lightgbm"}
_TARGET = "absolute_five_session_open_to_open_return"
_TARGET_COLUMN = "target"


@dataclass(frozen=True)
class ModelFoldMetrics:
    fold: int
    validation_start: date
    validation_end: date
    sample_count: int
    mse: float
    mae: float
    mse_delta_vs_momentum_baseline: float


@dataclass(frozen=True)
class ModelRobustnessSummary:
    model: str
    sample_count: int
    pooled_mse: float
    pooled_mae: float
    best_fold_mse: float
    median_fold_mse: float
    worst_fold_mse: float
    fold_mse_range: float
    pooled_mse_delta_vs_momentum_baseline: float
    folds: tuple[ModelFoldMetrics, ...]


@dataclass(frozen=True)
class ModelComparisonReport:
    target: str
    verification_status: str
    baseline_model: str
    models: tuple[ModelRobustnessSummary, ...]


def compare_walk_forward_predictions(
    validation: WalkForwardValidation,
    predictions: Mapping[str, Sequence[pl.DataFrame]],
) -> ModelComparisonReport:
    """Compare models on identical rows from T056's five development folds.

    Prediction frames must contain exactly `session`, `symbol`, and `prediction`.
    Holdout rows are absent; holdout dates are carried only for boundary checks and
    are never evaluated.
    Metrics are unverified prediction diagnostics, not evidence of profitability.
    """
    if not isinstance(validation, WalkForwardValidation) or len(validation.folds) != 5:
        raise ValueError("validation must contain the five purged development folds")
    holdout = validation.holdout_sessions
    if not holdout or any(
        not isinstance(session, date) or isinstance(session, datetime) for session in holdout
    ):
        raise ValueError("validation must retain XNYS holdout dates")
    if tuple(sorted(set(holdout))) != tuple(holdout):
        raise ValueError("validation must retain an ordered final holdout")
    if not isinstance(predictions, Mapping):
        raise TypeError("predictions must map model names to five prediction frames")

    models = set(predictions)
    if len(models) < 2 or "momentum_baseline" not in models or not models <= _MODELS:
        raise ValueError(
            "predictions must include the momentum baseline and another supported model"
        )
    if any(not isinstance(name, str) for name in models):
        raise ValueError("model names must be strings")
    if any(not isinstance(frames, Sequence) or len(frames) != 5 for frames in predictions.values()):
        raise ValueError("each model must provide one frame for each of five folds")

    all_fold_metrics: dict[str, list[ModelFoldMetrics]] = {name: [] for name in models}
    weighted_squared_errors: dict[str, list[float]] = {name: [] for name in models}
    weighted_absolute_errors: dict[str, list[float]] = {name: [] for name in models}
    prior_validation_end: date | None = None
    holdout_start = holdout[0]
    all_sessions = list(holdout)
    training_sessions: list[tuple[date, ...]] = []
    candidate_training_sessions: list[tuple[date, ...]] = []

    for fold_index, fold in enumerate(validation.folds):
        if not isinstance(fold.validation, pl.DataFrame):
            raise TypeError("walk-forward validation rows must be Polars DataFrames")
        if not isinstance(fold.train, pl.DataFrame):
            raise TypeError("walk-forward training rows must be Polars DataFrames")
        if not isinstance(fold.train_sessions, tuple) or not isinstance(
            fold.purged_train_sessions, tuple
        ):
            raise ValueError("training session boundaries must be tuples")
        if any(
            not isinstance(session, date) or isinstance(session, datetime)
            for session in (*fold.train_sessions, *fold.purged_train_sessions)
        ):
            raise ValueError("training sessions must be dates")
        if (
            not fold.train_sessions
            or tuple(sorted(set(fold.train_sessions))) != fold.train_sessions
        ):
            raise ValueError("training sessions must be nonempty, unique, and ordered")
        if tuple(sorted(set(fold.purged_train_sessions))) != fold.purged_train_sessions:
            raise ValueError("purged training sessions must be unique and ordered")
        if (
            fold.train.schema.get("session") != pl.Date
            or fold.train["session"].null_count()
            or tuple(sorted(set(fold.train["session"].to_list()))) != fold.train_sessions
        ):
            raise ValueError("training rows must match their session boundaries")
        frame = fold.validation
        required = {"session", "symbol", _TARGET_COLUMN}
        if not required <= set(frame.columns):
            raise ValueError("validation rows must contain session, symbol, and target columns")
        if frame.schema["session"] != pl.Date or frame.schema["symbol"] != pl.String:
            raise TypeError("validation session and symbol columns have invalid types")
        if frame.schema[_TARGET_COLUMN] not in (pl.Float32, pl.Float64):
            raise TypeError("validation target column must be floating point")
        if frame["session"].null_count() or frame["symbol"].null_count():
            raise ValueError("validation keys must not contain nulls")

        sessions = tuple(frame["session"].to_list())
        symbols = tuple(frame["symbol"].to_list())
        keys = tuple(zip(sessions, symbols))
        frame_sessions = tuple(sorted(set(sessions)))
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("validation rows must have unique session/symbol pairs")
        if any(not symbol or symbol != symbol.strip().upper() for symbol in symbols):
            raise ValueError("validation symbols must be normalized")
        if frame_sessions != tuple(fold.validation_sessions):
            raise ValueError("validation rows must match the fold session boundaries")
        if not frame_sessions or tuple(sorted(set(fold.validation_sessions))) != tuple(
            fold.validation_sessions
        ):
            raise ValueError("validation sessions must be nonempty, unique, and ordered")
        if any(
            not isinstance(session, date) or isinstance(session, datetime)
            for session in frame_sessions
        ):
            raise ValueError("validation sessions must be dates")
        if prior_validation_end is not None and prior_validation_end >= frame_sessions[0]:
            raise ValueError("validation folds must be chronological and non-overlapping")
        if frame_sessions[-1] >= holdout_start:
            raise ValueError("development validation folds must precede the final holdout")
        candidate_train = tuple(sorted((*fold.train_sessions, *fold.purged_train_sessions)))
        if len(candidate_train) != len(fold.train_sessions) + len(fold.purged_train_sessions):
            raise ValueError("training and purged session boundaries must not overlap")
        if candidate_train[-1] >= frame_sessions[0]:
            raise ValueError("training windows must precede their validation folds")
        if candidate_training_sessions and (
            candidate_train[0] != candidate_training_sessions[-1][0]
            or not set(candidate_training_sessions[-1]) <= set(candidate_train)
            or candidate_train[-1] <= candidate_training_sessions[-1][-1]
        ):
            raise ValueError("walk-forward training windows must expand across folds")
        prior_validation_end = frame_sessions[-1]
        all_sessions.extend((*fold.train_sessions, *fold.purged_train_sessions, *frame_sessions))
        training_sessions.append(tuple(fold.train_sessions))
        candidate_training_sessions.append(candidate_train)

        actual = frame[_TARGET_COLUMN].to_numpy().astype(np.float64, copy=False)
        if not np.isfinite(actual).all():
            raise ValueError("validation targets must be finite")
        errors: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for model in models:
            prediction_frame = predictions[model][fold_index]
            if not isinstance(prediction_frame, pl.DataFrame) or set(prediction_frame.columns) != {
                "session",
                "symbol",
                "prediction",
            }:
                raise ValueError(
                    "prediction frames must contain exactly session, symbol, and prediction"
                )
            if (
                prediction_frame.schema["session"] != pl.Date
                or prediction_frame.schema["symbol"] != pl.String
                or prediction_frame.schema["prediction"] not in (pl.Float32, pl.Float64)
            ):
                raise TypeError("prediction frame columns have invalid types")
            if prediction_frame["session"].null_count() or prediction_frame["symbol"].null_count():
                raise ValueError("prediction keys must not contain nulls")
            prediction_keys = tuple(
                zip(
                    prediction_frame["session"].to_list(),
                    prediction_frame["symbol"].to_list(),
                )
            )
            if len(set(prediction_keys)) != len(prediction_keys) or set(prediction_keys) != set(
                keys
            ):
                raise ValueError("every model must predict the same validation session/symbol rows")
            by_key = dict(zip(prediction_keys, prediction_frame["prediction"].to_numpy()))
            aligned = np.asarray([by_key[key] for key in keys], dtype=np.float64)
            if not np.isfinite(aligned).all():
                raise ValueError("predictions must be finite")
            with np.errstate(over="ignore", invalid="ignore"):
                residuals = aligned - actual
                squared_errors = residuals * residuals
                absolute_errors = np.abs(residuals)
            if not np.isfinite(squared_errors).all() or not np.isfinite(absolute_errors).all():
                raise ValueError("prediction errors must be finite")
            squared_total = float(np.sum(squared_errors))
            absolute_total = float(np.sum(absolute_errors))
            if not isfinite(squared_total) or not isfinite(absolute_total):
                raise ValueError("prediction error totals must be finite")
            errors[model] = (squared_errors, absolute_errors)
            weighted_squared_errors[model].append(squared_total)
            weighted_absolute_errors[model].append(absolute_total)

        sample_count = len(actual)
        baseline_mse = float(np.mean(errors["momentum_baseline"][0]))
        for model in models:
            mse = float(np.mean(errors[model][0]))
            mae = float(np.mean(errors[model][1]))
            all_fold_metrics[model].append(
                ModelFoldMetrics(
                    fold=fold_index + 1,
                    validation_start=frame_sessions[0],
                    validation_end=frame_sessions[-1],
                    sample_count=sample_count,
                    mse=mse,
                    mae=mae,
                    mse_delta_vs_momentum_baseline=mse - baseline_mse,
                )
            )

    calendar = set(xnys_sessions(min(all_sessions), max(all_sessions)))
    if any(session not in calendar for session in all_sessions):
        raise ValueError("training, validation, and holdout dates must be XNYS sessions")
    calendar_index = {session: index for index, session in enumerate(sorted(calendar))}
    for fold, train_sessions, candidate_train in zip(
        validation.folds, training_sessions, candidate_training_sessions
    ):
        validation_start = calendar_index[fold.validation_sessions[0]]
        if any(
            validation_start - calendar_index[session]
            < MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE
            for session in train_sessions
        ):
            raise ValueError("training labels must be purged before each validation fold")
        if any(
            validation_start - calendar_index[session]
            >= MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE
            for session in fold.purged_train_sessions
        ):
            raise ValueError("purged training rows must fall inside the six-session label gap")
        if any(calendar_index[session] >= validation_start for session in candidate_train):
            raise ValueError("training windows must precede their validation folds")
    if (
        calendar_index[holdout_start] - calendar_index[prior_validation_end]
        < MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE
    ):
        raise ValueError("validation labels must end before the untouched final holdout")

    summaries = []
    for model in sorted(models):
        fold_metrics = tuple(all_fold_metrics[model])
        sample_count = sum(metric.sample_count for metric in fold_metrics)
        fold_mses = tuple(metric.mse for metric in fold_metrics)
        try:
            pooled_mse = fsum(weighted_squared_errors[model]) / sample_count
            pooled_mae = fsum(weighted_absolute_errors[model]) / sample_count
            baseline_mse = fsum(weighted_squared_errors["momentum_baseline"]) / sample_count
        except OverflowError as exc:
            raise ValueError("pooled prediction metrics must be finite") from exc
        if not isfinite(pooled_mse) or not isfinite(pooled_mae) or not isfinite(baseline_mse):
            raise ValueError("pooled prediction metrics must be finite")
        summaries.append(
            ModelRobustnessSummary(
                model=model,
                sample_count=sample_count,
                pooled_mse=pooled_mse,
                pooled_mae=pooled_mae,
                best_fold_mse=min(fold_mses),
                median_fold_mse=median(fold_mses),
                worst_fold_mse=max(fold_mses),
                fold_mse_range=max(fold_mses) - min(fold_mses),
                pooled_mse_delta_vs_momentum_baseline=pooled_mse - baseline_mse,
                folds=fold_metrics,
            )
        )
    return ModelComparisonReport(
        target=_TARGET,
        verification_status="unverified",
        baseline_model="momentum_baseline",
        models=tuple(summaries),
    )
