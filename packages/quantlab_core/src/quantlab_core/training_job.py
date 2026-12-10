"""Strict, portable configuration bundles for reproducible training jobs."""

from __future__ import annotations

import json
import math
import re
from datetime import date
from typing import Any

from .calendar import is_xnys_session, xnys_sessions
from .features import FEATURE_COLUMNS
from .market_data import AlpacaMarketDataProvider
from .temporal_split import (
    LABEL_PURGE_SESSIONS,
    MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE,
    MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE,
)

_FORMAT = "quantlab-training-job-v1"
_RESULT_FIELDS_V1 = [
    "job_id",
    "model_type",
    "settings",
    "train_rows",
    "validation_rows",
    "validation_mse",
    "model_bundle_sha256",
    "dataset_manifest_sha256",
    "input_files_sha256",
]
_RESULT_FIELDS_V2 = [*_RESULT_FIELDS_V1, "feature_availability"]
_RESULT_FIELDS_V3 = [*_RESULT_FIELDS_V2, "eligibility_availability"]
_TARGET = "absolute_five_session_open_to_open_return"
_SIGNAL_CUTOFF_MINUTES_DEFAULT = 0
_RETRIEVAL = (
    "Tiingo adjusted daily OHLCV from immutable Parquet inputs; "
    "no live retrieval or provider credential."
)
ALPACA_RETRIEVAL = (
    "Alpaca adjusted daily OHLCV from immutable Parquet inputs; "
    "no live retrieval or provider credential."
)
SYNTHETIC_RETRIEVAL = (
    "Generated synthetic feature rows and targets for an ephemeral smoke artifact; "
    "no external data provider, market-data license, or provider credential."
)
_HEX = re.compile(r"^[0-9a-f]{64}$")
_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FIELDS = {
    "format",
    "job_id",
    "strategy",
    "features",
    "target",
    "dataset",
    "split",
    "seed",
    "model",
    "output_schema",
}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def make_training_job_bundle(job: dict[str, Any]) -> bytes:
    """Validate and serialize a training job as canonical UTF-8 JSON."""
    job = _normalize_training_job_contract(job)
    validate_training_job(job)
    return (json.dumps(job, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def load_training_job_bundle(bundle: bytes) -> dict[str, Any]:
    """Decode and strictly validate a JSON training job bundle."""
    if not isinstance(bundle, bytes) or not bundle or len(bundle) > 64 * 1024:
        raise ValueError("training job bundle must be nonempty bytes under 64 KiB")
    try:
        job = json.loads(
            bundle,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("training job bundle must be valid JSON") from exc
    job = _normalize_training_job_contract(job)
    validate_training_job(job)
    return job


def _normalize_training_job_contract(job: Any) -> Any:
    """Add deterministic defaults and upgrade legacy output declarations."""
    if not isinstance(job, dict):
        return job
    normalized = dict(job)
    if isinstance(normalized.get("dataset"), dict):
        normalized["dataset"] = dict(normalized["dataset"])
        normalized["dataset"].setdefault(
            "signal_cutoff_minutes_after_close", _SIGNAL_CUTOFF_MINUTES_DEFAULT
        )
    output = normalized.get("output_schema")
    if isinstance(output, dict):
        legacy = {"format": "quantlab-training-result-v1", "required": _RESULT_FIELDS_V1}
        intermediate = {"format": "quantlab-training-result-v2", "required": _RESULT_FIELDS_V2}
        current = {"format": "quantlab-training-result-v3", "required": _RESULT_FIELDS_V3}
        if output in (legacy, intermediate):
            normalized["output_schema"] = current
    return normalized


def validate_training_job(job: Any) -> None:
    """Reject unsupported, unsafe, or leakage-prone training-job metadata."""
    if not isinstance(job, dict) or set(job) != _FIELDS:
        raise ValueError("training job fields are invalid")
    if job["format"] != _FORMAT:
        raise ValueError("unsupported training job format")
    if not isinstance(job["job_id"], str) or not _JOB_ID.fullmatch(job["job_id"]):
        raise ValueError("job_id is invalid")
    strategy = job["strategy"]
    if (
        not isinstance(strategy, dict)
        or set(strategy) != {"name", "market_symbol"}
        or strategy != {"name": "momentum_baseline", "market_symbol": "SPY"}
    ):
        raise ValueError("unsupported strategy configuration")
    if job["features"] != list(FEATURE_COLUMNS):
        raise ValueError("feature configuration does not match supported features")
    if job["target"] != {
        "name": _TARGET,
        "horizon_sessions": 5,
        "entry": "next_open",
        "exit": "open_after_five_sessions",
    }:
        raise ValueError("target configuration is fixed")
    dataset = job["dataset"]
    dataset_fields = {
        "provider",
        "manifest_sha256",
        "retrieval",
        "development_start",
        "development_end",
        "holdout_start",
        "holdout_end",
    }
    if not isinstance(dataset, dict):
        raise ValueError("dataset manifest fields are invalid")
    provider = dataset.get("provider")
    if provider not in ("tiingo", "alpaca", "synthetic"):
        raise ValueError("dataset provider is invalid")
    if provider == "alpaca":
        dataset_fields.add("market_data")
        market_data = dataset.get("market_data")
        if (
            not isinstance(market_data, dict)
            or set(market_data) != {"feed", "adjustment"}
            or market_data["feed"] not in AlpacaMarketDataProvider._FEEDS
            or market_data["adjustment"] != "all"
        ):
            raise ValueError("Alpaca training requires an allowed feed and adjustment=all")
    dataset_fields_with_cutoff = dataset_fields | {"signal_cutoff_minutes_after_close"}
    if set(dataset) not in (dataset_fields, dataset_fields_with_cutoff):
        raise ValueError("dataset manifest fields are invalid")
    cutoff_minutes = dataset.get(
        "signal_cutoff_minutes_after_close", _SIGNAL_CUTOFF_MINUTES_DEFAULT
    )
    if type(cutoff_minutes) is not int or not 0 <= cutoff_minutes <= 1440:
        raise ValueError("signal cutoff minutes after close must be an integer from 0 to 1440")
    if provider == "synthetic" and cutoff_minutes != 0:
        raise ValueError("synthetic training does not use a market-data signal cutoff")
    if not isinstance(dataset["manifest_sha256"], str) or not _HEX.fullmatch(
        dataset["manifest_sha256"]
    ):
        raise ValueError("dataset manifest is invalid")
    expected_retrieval = {
        "tiingo": _RETRIEVAL,
        "alpaca": ALPACA_RETRIEVAL,
        "synthetic": SYNTHETIC_RETRIEVAL,
    }[provider]
    if dataset["retrieval"] != expected_retrieval:
        raise ValueError("dataset retrieval method is unsupported")
    manifest_dates = {}
    try:
        for key in ("development_start", "development_end", "holdout_start", "holdout_end"):
            parsed = date.fromisoformat(dataset[key])
            if parsed.isoformat() != dataset[key] or not is_xnys_session(parsed):
                raise ValueError
            manifest_dates[key] = parsed
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError("dataset manifest boundaries must be XNYS session dates") from exc
    if not (
        manifest_dates["development_start"]
        < manifest_dates["development_end"]
        < manifest_dates["holdout_start"]
        < manifest_dates["holdout_end"]
    ):
        raise ValueError("dataset development and final-holdout boundaries are invalid")
    split = job["split"]
    if not isinstance(split, dict) or set(split) != {
        "train_start",
        "train_end",
        "validation_start",
        "validation_end",
        "purge_sessions",
    }:
        raise ValueError("split fields are invalid")
    try:
        dates = [
            date.fromisoformat(split[key])
            for key in ("train_start", "train_end", "validation_start", "validation_end")
        ]
    except (TypeError, ValueError) as exc:
        raise ValueError("split dates must use YYYY-MM-DD") from exc
    if any(
        value.isoformat() != split[key] or not is_xnys_session(value)
        for key, value in zip(
            ("train_start", "train_end", "validation_start", "validation_end"), dates
        )
    ):
        raise ValueError("split boundaries must be XNYS session dates")
    train_start, train_end, validation_start, validation_end = dates
    if not train_start < train_end < validation_start < validation_end:
        raise ValueError("split boundaries must be strictly chronological")
    if not (
        manifest_dates["development_start"] <= train_start
        and validation_end <= manifest_dates["development_end"]
        and manifest_dates["development_end"] < manifest_dates["holdout_start"]
    ):
        raise ValueError(
            "training and validation must remain within the manifest development period"
        )
    try:
        calendar = xnys_sessions(train_end, validation_start)
        holdout_gap = xnys_sessions(validation_end, manifest_dates["holdout_start"])
    except (OverflowError, ValueError) as exc:
        raise ValueError("training dates are outside the supported XNYS calendar") from exc
    if (
        len(calendar) - 1 < MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE
        or isinstance(split["purge_sessions"], bool)
        or not isinstance(split["purge_sessions"], int)
        or split["purge_sessions"] != LABEL_PURGE_SESSIONS
    ):
        raise ValueError(
            "split must keep six XNYS sessions between the final training label and validation"
        )
    if len(holdout_gap) - 1 < MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE:
        raise ValueError("validation labels must finish before the untouched final holdout")
    if (
        isinstance(job["seed"], bool)
        or not isinstance(job["seed"], int)
        or not 0 <= job["seed"] <= 2**32 - 1
    ):
        raise ValueError("seed must be an unsigned 32-bit integer")
    model = job["model"]
    if not isinstance(model, dict) or "type" not in model:
        raise ValueError("model configuration is invalid")
    try:
        valid_alpha = (
            isinstance(model.get("alpha"), (int, float))
            and not isinstance(model.get("alpha"), bool)
            and math.isfinite(model["alpha"])
            and model["alpha"] > 0
        )
    except OverflowError:
        valid_alpha = False
    if model["type"] == "ridge" and set(model) == {"type", "alpha"} and valid_alpha:
        pass
    elif (
        model["type"] == "lightgbm"
        and set(model) == {"type", "learning_rate", "num_leaves", "num_boost_round"}
        and isinstance(model["learning_rate"], (int, float))
        and not isinstance(model["learning_rate"], bool)
        and 0 < model["learning_rate"] <= 1
        and isinstance(model["num_leaves"], int)
        and not isinstance(model["num_leaves"], bool)
        and 2 <= model["num_leaves"] <= 255
        and isinstance(model["num_boost_round"], int)
        and not isinstance(model["num_boost_round"], bool)
        and 1 <= model["num_boost_round"] <= 1000
    ):
        pass
    else:
        raise ValueError("model type or settings are unsupported")
    if job["output_schema"] not in (
        {"format": "quantlab-training-result-v1", "required": _RESULT_FIELDS_V1},
        {"format": "quantlab-training-result-v2", "required": _RESULT_FIELDS_V2},
        {"format": "quantlab-training-result-v3", "required": _RESULT_FIELDS_V3},
    ):
        raise ValueError("expected output schema is unsupported")
