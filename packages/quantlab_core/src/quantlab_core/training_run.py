"""Reproducible training from a checksummed, explicitly licensed data snapshot."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import stat
import tempfile
from dataclasses import asdict, fields
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np
import polars as pl

from .calendar import is_xnys_session, xnys_sessions
from .features import FEATURE_COLUMNS, build_point_in_time_features
from .labels import five_session_forward_return
from .lightgbm_regression import LightGBMRegressor
from .market_data import (
    AlpacaMarketDataProvider,
    DailyOHLCV,
    _alpaca_provenance_label,
    _symbol,
)
from .model_bundle import export_model_bundle, validate_source_revision
from .model_evaluation import compare_walk_forward_predictions
from .model_search import bounded_hyperparameter_search
from .ridge import RidgeRegressor
from .strategies import momentum_baseline_predictions
from .synthetic import synthetic_daily_bars
from .temporal_split import purged_walk_forward_splits
from .training_job import load_training_job_bundle

_HEX = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_FORMAT = "quantlab-training-dataset-v2"
_ALPACA_MANIFEST_FORMAT = "quantlab-training-dataset-v3"
_SYNTHETIC_MANIFEST_FORMAT = "quantlab-synthetic-training-dataset-v1"
_UNKNOWN_AVAILABILITY = {
    "status": "unknown",
    "basis": "provider_publication_unverified",
}
_LEGACY_UNKNOWN_AVAILABILITY = {
    "status": "unknown",
    "basis": "legacy_manifest_without_declaration",
}
_SYNTHETIC_AVAILABILITY = {
    "status": "unavailable",
    "basis": "synthetic_data_has_no_provider_availability",
}
_RIGHTS_REVIEW_VERSION = 2
_LEGACY_RIGHTS_REVIEW_FIELDS = {
    "provider_plan",
    "terms_url",
    "reviewed_on",
    "source_retention_allowed",
    "derived_artifacts_allowed",
    "cloud_processing_allowed",
}
_RIGHTS_REVIEW_V2_FIELDS = _LEGACY_RIGHTS_REVIEW_FIELDS | {
    "rights_review_version",
    "personal_research_allowed",
    "local_visualization_allowed",
    "redistribution_allowed",
}
_RIGHTS_REVIEW_V2_SCOPES = (
    "personal_research_allowed",
    "local_visualization_allowed",
    "redistribution_allowed",
)
_SYNTHETIC_GENERATOR = "quantlab_core.synthetic_daily_bars"
_BAR_FIELDS = {field.name for field in fields(DailyOHLCV)} - {
    "corporate_action_events",
    "synthetic_provenance_json",
    "retrieved_at",
}
_BAR_OPTIONAL_FIELDS = {"synthetic_provenance_json", "retrieved_at"}
_BAR_METADATA_DEFAULTS = {
    "rights_review_json": None,
    "data_origin": "unspecified",
    "corporate_actions_status": "unknown",
}
_BAR_REQUIRED = {
    "session",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "provider",
    "license",
    "dividend_cash",
    "split_factor",
    "corporate_actions_status",
}
_BAR_NUMERIC = _BAR_FIELDS - {
    "session",
    "symbol",
    "provider",
    "license",
    "rights_review_json",
    "data_origin",
    "corporate_actions_status",
}
_NUMERIC_DTYPES = {
    pl.Int8,
    pl.Int16,
    pl.Int32,
    pl.Int64,
    pl.UInt8,
    pl.UInt16,
    pl.UInt32,
    pl.UInt64,
    pl.Float32,
    pl.Float64,
}
_ELIGIBILITY_SCHEMA = {"session": pl.Date, "symbols": pl.List(pl.String)}


def make_training_dataset_manifest(
    dataset_directory: str | Path,
    *,
    provider: str,
    provider_plan: str,
    eligibility_source: str,
    terms_url: str,
    reviewed_on: date,
    source_retention_allowed: bool,
    derived_artifacts_allowed: bool,
    cloud_processing_allowed: bool,
    personal_research_allowed: bool,
    local_visualization_allowed: bool,
    redistribution_allowed: bool,
    feed: str | None = None,
    availability_assumption: str | None = None,
) -> bytes:
    """Create a manifest for bars.parquet and eligibility.parquet.

    The rights fields record a human review; they do not verify a provider plan.
    """
    root = _data_directory(dataset_directory)
    if not isinstance(provider, str) or not provider.strip() or len(provider) > 64:
        raise ValueError("provider must be a short nonempty string")
    provider_name = provider.strip().casefold()
    if provider_name not in ("tiingo", "alpaca"):
        raise ValueError("training dataset manifests require Tiingo or Alpaca")
    if provider_name == "alpaca":
        if not isinstance(feed, str) or feed not in AlpacaMarketDataProvider._FEEDS:
            raise ValueError("Alpaca training requires a supported market-data feed")
    elif feed is not None:
        raise ValueError("feed is only supported for Alpaca training manifests")
    _validate_provider_plan(provider_name, provider_plan)
    _short_description(eligibility_source, "eligibility_source")
    availability = _provider_availability(availability_assumption)
    if not isinstance(reviewed_on, date):
        raise ValueError("reviewed_on must be a date")
    if any(
        type(value) is not bool
        for value in (
            personal_research_allowed,
            local_visualization_allowed,
            redistribution_allowed,
        )
    ):
        raise ValueError("rights-review permissions must be boolean values")
    _validate_terms_review(
        provider_name,
        terms_url,
        reviewed_on.isoformat(),
        source_retention_allowed,
        derived_artifacts_allowed,
        cloud_processing_allowed,
    )
    manifest = {
        "format": _ALPACA_MANIFEST_FORMAT if provider_name == "alpaca" else _MANIFEST_FORMAT,
        "provider": provider.strip(),
        "eligibility_source": eligibility_source.strip(),
        "availability": availability,
        "files": {
            name: _sha256_file(root / name) for name in ("bars.parquet", "eligibility.parquet")
        },
        "license_review": {
            "rights_review_version": _RIGHTS_REVIEW_VERSION,
            "provider_plan": provider_plan.strip(),
            "terms_url": terms_url,
            "reviewed_on": reviewed_on.isoformat(),
            "source_retention_allowed": source_retention_allowed,
            "derived_artifacts_allowed": derived_artifacts_allowed,
            "cloud_processing_allowed": cloud_processing_allowed,
            "personal_research_allowed": personal_research_allowed,
            "local_visualization_allowed": local_visualization_allowed,
            "redistribution_allowed": redistribution_allowed,
        },
    }
    if provider_name == "alpaca":
        manifest["market_data"] = {"feed": feed, "adjustment": "all"}
    return _canonical_json(manifest)


def make_synthetic_training_dataset_manifest(
    dataset_directory: str | Path,
    *,
    symbols: list[str] | tuple[str, ...],
    sessions: list[date] | tuple[date, ...],
    seed: int = 0,
) -> bytes:
    """Create a generated-only Parquet fixture and its strict content manifest."""
    root = _data_directory(dataset_directory)
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("synthetic generator seed must be an int")
    if any(not isinstance(symbol, str) for symbol in symbols):
        raise ValueError("synthetic symbols must be strings")
    tickers = tuple(sorted({_symbol(symbol) for symbol in symbols}))
    if len(tickers) != len(symbols) or "SPY" not in tickers or len(tickers) < 2:
        raise ValueError("synthetic symbols must be unique and include SPY plus one asset")
    if any(not isinstance(day, date) or isinstance(day, datetime) for day in sessions):
        raise ValueError("synthetic sessions must be XNYS dates")
    dates = tuple(sorted(sessions))
    if (
        len(dates) != len(sessions)
        or not dates
        or any(not isinstance(day, date) or not is_xnys_session(day) for day in dates)
    ):
        raise ValueError("synthetic sessions must be unique XNYS dates")
    if any(
        (root / name).exists() or (root / name).is_symlink()
        for name in ("bars.parquet", "eligibility.parquet")
    ):
        raise FileExistsError("synthetic training dataset files already exist")

    bars = synthetic_daily_bars(tickers, dates, seed)
    bars_frame = pl.DataFrame(
        [
            {name: value for name, value in asdict(bar).items() if name in _BAR_FIELDS}
            for bar in bars
        ]
    )
    eligible_symbols = [symbol for symbol in tickers if symbol != "SPY"]
    eligibility_frame = pl.DataFrame(
        {"session": dates, "symbols": [eligible_symbols for _ in dates]},
        schema=_ELIGIBILITY_SCHEMA,
    )
    created: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=".quantlab-synthetic-", dir=root) as temporary:
        temporary_root = Path(temporary)
        staged = (temporary_root / "bars.parquet", temporary_root / "eligibility.parquet")
        bars_frame.write_parquet(staged[0])
        eligibility_frame.write_parquet(staged[1])
        destinations = (root / "bars.parquet", root / "eligibility.parquet")
        try:
            for source, destination in zip(staged, destinations):
                os.link(source, destination)
                created.append(destination)
        except OSError:
            for destination in created:
                destination.unlink(missing_ok=True)
            raise

    manifest = {
        "format": _SYNTHETIC_MANIFEST_FORMAT,
        "provider": "synthetic",
        "eligibility_source": "all non-benchmark generated symbols per session",
        "availability": dict(_SYNTHETIC_AVAILABILITY),
        "generator": {
            "name": _SYNTHETIC_GENERATOR,
            "seed": seed,
            "symbols": list(tickers),
            "sessions": [day.isoformat() for day in dates],
            "eligibility_policy": "all_non_benchmark_symbols_each_session",
        },
        "files": {
            name: _sha256_file(root / name) for name in ("bars.parquet", "eligibility.parquet")
        },
    }
    return _canonical_json(manifest)


def run_training_job(
    job_bundle: bytes,
    dataset_manifest: bytes,
    dataset_directory: str | Path,
    *,
    source_revision: str,
) -> tuple[bytes, bytes]:
    """Train on development data only and return a model bundle and result JSON."""
    source_revision = validate_source_revision(source_revision)
    job, manifest, bars, eligible_by_session = _load_training_inputs(
        job_bundle, dataset_manifest, dataset_directory
    )
    training, validation = _training_validation_partitions(job, bars, eligible_by_session)

    training_features = training.select(FEATURE_COLUMNS)
    validation_features = validation.select(FEATURE_COLUMNS)
    training_targets = training["target"].to_numpy()
    validation_targets = validation["target"].to_numpy()
    model = _configured_model(job)
    model.fit(training_features, training_targets)
    predictions = model.predict(validation_features)
    validation_mse = float(np.mean((predictions - validation_targets) ** 2))
    if not math.isfinite(validation_mse) or validation_mse < 0:
        raise ValueError("validation MSE must be finite and nonnegative")
    model_bundle = export_model_bundle(
        model,
        validation_features.head(min(32, validation.height)),
        training_job=job_bundle,
        validation_mse=validation_mse,
        model_version=job["job_id"],
        source_revision=source_revision,
    )
    result = {
        "job_id": job["job_id"],
        "model_type": job["model"]["type"],
        "settings": job["model"],
        "train_rows": training.height,
        "validation_rows": validation.height,
        "validation_mse": validation_mse,
        "model_bundle_sha256": hashlib.sha256(model_bundle).hexdigest(),
        "dataset_manifest_sha256": hashlib.sha256(dataset_manifest).hexdigest(),
        "input_files_sha256": manifest["files"],
        "availability": _manifest_availability(manifest),
    }
    return model_bundle, _canonical_json(result)


def run_hyperparameter_search(
    job_bundle: bytes,
    dataset_manifest: bytes,
    dataset_directory: str | Path,
    candidates: Any,
) -> bytes:
    """Search declared development partitions; validation scores remain unverified."""
    provider = load_training_job_bundle(job_bundle)["dataset"]["provider"].casefold()
    if provider not in ("tiingo", "alpaca", "synthetic"):
        raise ValueError("hyperparameter search requires provider-backed or generated data")
    job, manifest, bars, eligible_by_session = _load_training_inputs(
        job_bundle, dataset_manifest, dataset_directory
    )
    training, validation = _training_validation_partitions(job, bars, eligible_by_session)
    result = bounded_hyperparameter_search(
        training.select(FEATURE_COLUMNS),
        training["target"].to_numpy(),
        validation.select(FEATURE_COLUMNS),
        validation["target"].to_numpy(),
        candidates,
        seed=job["seed"],
        model_type=job["model"]["type"],
    )
    report = {
        "format": (
            "quantlab-hyperparameter-search-synthetic-v1"
            if provider == "synthetic"
            else "quantlab-hyperparameter-search-v1"
        ),
        "job_id": job["job_id"],
        "dataset_manifest_sha256": hashlib.sha256(dataset_manifest).hexdigest(),
        "input_files_sha256": manifest["files"],
        "seed": job["seed"],
        "best_settings": result.best_settings,
        "best_validation_mse": result.best_validation_mse,
        "trials": [asdict(trial) for trial in result.trials],
        "verification_status": "unverified",
        "availability": _manifest_availability(manifest),
    }
    if provider == "synthetic":
        report["data_status"] = "synthetic_only_not_market_evidence"
    else:
        report["license_review"] = manifest["license_review"]
    return _canonical_json(report)


def _training_validation_partitions(
    job: dict[str, Any],
    bars: tuple[DailyOHLCV, ...],
    eligible_by_session: dict[date, tuple[str, ...]],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Apply run_training_job's common holdout, label-completeness, and split checks."""
    sessions = {bar.session for bar in bars}
    split = job["split"]
    data = job["dataset"]
    validation_end = date.fromisoformat(split["validation_end"])
    holdout_start = date.fromisoformat(data["holdout_start"])
    validation_to_holdout = xnys_sessions(validation_end, holdout_start)
    if len(validation_to_holdout) <= 7 or validation_to_holdout[6] >= holdout_start:
        raise ValueError("validation labels must finish before the untouched final holdout")
    final_label_session = validation_to_holdout[6]
    if any(session >= holdout_start for session in sessions):
        raise ValueError("training inputs must not contain final-holdout observations")
    if max(sessions) < final_label_session:
        raise ValueError("training inputs must include every validation label session")
    bars = tuple(bar for bar in bars if bar.session <= final_label_session)
    eligible_by_session = {
        session: symbols
        for session, symbols in eligible_by_session.items()
        if session <= final_label_session
    }
    features = build_point_in_time_features(
        bars, eligible_by_session, market_symbol=job["strategy"]["market_symbol"]
    )
    labeled = _labeled_development_features(bars, features, job)
    train_start = date.fromisoformat(split["train_start"])
    train_end = date.fromisoformat(split["train_end"])
    validation_start = date.fromisoformat(split["validation_start"])
    validation_end = date.fromisoformat(split["validation_end"])
    expected_features = features.filter(
        pl.col("session").is_between(train_start, train_end)
        | pl.col("session").is_between(validation_start, validation_end)
    ).select("session", "symbol")
    if expected_features.join(
        labeled.select("session", "symbol"), on=["session", "symbol"], how="anti"
    ).height:
        raise ValueError(
            "every train and validation feature row must have a complete forward label"
        )
    training = labeled.filter(pl.col("session").is_between(train_start, train_end))
    validation = labeled.filter(pl.col("session").is_between(validation_start, validation_end))
    if not training.height or not validation.height:
        raise ValueError(
            "training and validation partitions must both contain labeled feature rows"
        )
    return training, validation


def run_walk_forward_comparison(
    job_bundle: bytes,
    dataset_manifest: bytes,
    dataset_directory: str | Path,
) -> bytes:
    """Compare configured-model forecasts with momentum on purged development folds."""
    provider = load_training_job_bundle(job_bundle)["dataset"]["provider"]
    if provider not in ("tiingo", "alpaca", "synthetic"):
        raise ValueError("model comparison requires a supported dataset")
    job, manifest, bars, eligible_by_session = _load_training_inputs(
        job_bundle, dataset_manifest, dataset_directory
    )
    sessions = {bar.session for bar in bars}
    data = job["dataset"]
    development_start = date.fromisoformat(data["development_start"])
    development_end = date.fromisoformat(data["development_end"])
    holdout_start = date.fromisoformat(data["holdout_start"])
    holdout_end = date.fromisoformat(data["holdout_end"])
    if any(session >= holdout_start for session in sessions):
        raise ValueError("training inputs must not contain final-holdout observations")
    features = build_point_in_time_features(
        bars,
        eligible_by_session,
        market_symbol=job["strategy"]["market_symbol"],
    )
    labeled = _labeled_development_features(bars, features, job).filter(
        pl.col("session").is_between(development_start, development_end)
    )
    validation = purged_walk_forward_splits(
        labeled.select("session", "symbol", "target"),
        holdout_sessions=tuple(xnys_sessions(holdout_start, holdout_end)),
    )
    predictions: dict[str, list[pl.DataFrame]] = {
        "momentum_baseline": [],
        job["model"]["type"]: [],
    }
    for fold in validation.folds:
        training = fold.train.join(
            labeled.select("session", "symbol", *FEATURE_COLUMNS),
            on=["session", "symbol"],
            how="inner",
        ).sort(["session", "symbol"])
        actual_validation = fold.validation.sort(["session", "symbol"])
        validation_features = actual_validation.join(
            labeled.select("session", "symbol", *FEATURE_COLUMNS),
            on=["session", "symbol"],
            how="inner",
        ).sort(["session", "symbol"])
        model = _configured_model(job)
        model.fit(training.select(FEATURE_COLUMNS), training["target"].to_numpy())
        model_values = model.predict(validation_features.select(FEATURE_COLUMNS))
        predictions[job["model"]["type"]].append(
            pl.DataFrame(
                {
                    "session": validation_features["session"],
                    "symbol": validation_features["symbol"],
                    "prediction": model_values,
                }
            )
        )
        baseline = momentum_baseline_predictions(validation_features)
        predictions["momentum_baseline"].append(
            baseline.select(
                "session", "symbol", pl.col("expected_absolute_return_5d").alias("prediction")
            )
        )
        if actual_validation.select("session", "symbol").rows() != (
            validation_features.select("session", "symbol").rows()
        ):
            raise ValueError("walk-forward prediction rows do not match validation targets")
    report = asdict(compare_walk_forward_predictions(validation, predictions))
    payload = {
        "format": (
            "quantlab-model-comparison-synthetic-v1"
            if provider == "synthetic"
            else "quantlab-model-comparison-v2"
        ),
        "job_id": job["job_id"],
        "dataset_manifest_sha256": hashlib.sha256(dataset_manifest).hexdigest(),
        "input_files_sha256": manifest["files"],
        "report": report,
        "availability": _manifest_availability(manifest),
    }
    if provider == "synthetic":
        payload["data_status"] = "synthetic_only_not_market_evidence"
    else:
        payload["license_review"] = manifest["license_review"]
    return _canonical_json(_dates_to_iso(payload))


def _load_training_inputs(
    job_bundle: bytes, job_manifest: bytes, dataset_directory: str | Path
) -> tuple[dict[str, Any], dict[str, Any], tuple[DailyOHLCV, ...], dict[date, tuple[str, ...]]]:
    job = load_training_job_bundle(job_bundle)
    manifest = _load_dataset_manifest(
        job_manifest, job, allow_synthetic=job["dataset"]["provider"] == "synthetic"
    )
    if job["dataset"]["provider"] != "synthetic":
        review = manifest["license_review"]
        if (
            type(review.get("rights_review_version")) is not int
            or review["rights_review_version"] != _RIGHTS_REVIEW_VERSION
        ):
            raise ValueError("training requires a complete version 2 rights review")
        if review["personal_research_allowed"] is not True:
            raise ValueError("training requires affirmative personal-research permission")
        if review["source_retention_allowed"] is not True:
            raise ValueError("training requires affirmative source-retention permission")
        if review["derived_artifacts_allowed"] is not True:
            raise ValueError("training requires affirmative derived-artifact permission")
        if review["cloud_processing_allowed"] is not True:
            raise ValueError("training requires affirmative cloud-processing permission")
    root = _data_directory(dataset_directory)
    bars_bytes = _read_hashed_file(root / "bars.parquet", manifest["files"]["bars.parquet"])
    eligibility_bytes = _read_hashed_file(
        root / "eligibility.parquet", manifest["files"]["eligibility.parquet"]
    )
    try:
        bars_frame = pl.read_parquet(io.BytesIO(bars_bytes))
        eligibility_frame = pl.read_parquet(io.BytesIO(eligibility_bytes))
    except Exception as exc:
        raise ValueError("training dataset Parquet files are invalid") from exc
    bar_columns = set(bars_frame.columns)
    missing_fields = _BAR_FIELDS - bar_columns
    if (
        not bar_columns <= (_BAR_FIELDS | _BAR_OPTIONAL_FIELDS)
        or not missing_fields <= _BAR_METADATA_DEFAULTS.keys()
    ):
        raise ValueError("bars.parquet schema does not match DailyOHLCV")
    for name, default in _BAR_METADATA_DEFAULTS.items():
        if name not in bar_columns:
            bars_frame = bars_frame.with_columns(pl.lit(default, dtype=pl.String).alias(name))
    if (
        bars_frame.schema.get("session") != pl.Date
        or bars_frame.schema.get("symbol") != pl.String
        or bars_frame.schema.get("provider") != pl.String
        or bars_frame.schema.get("license") != pl.String
        or bars_frame.schema.get("rights_review_json") not in (pl.String, pl.Null)
        or bars_frame.schema.get("data_origin") != pl.String
        or bars_frame.schema.get("corporate_actions_status") != pl.String
        or any(
            bars_frame.schema.get(name) not in _NUMERIC_DTYPES
            and not (name.startswith("adjusted_") and bars_frame.schema.get(name) == pl.Null)
            for name in _BAR_NUMERIC
        )
        or any(bars_frame[name].null_count() for name in _BAR_REQUIRED)
    ):
        raise ValueError("bars.parquet schema does not match DailyOHLCV")
    if set(eligibility_frame.columns) != set(_ELIGIBILITY_SCHEMA) or any(
        eligibility_frame.schema.get(name) != dtype for name, dtype in _ELIGIBILITY_SCHEMA.items()
    ):
        raise ValueError("eligibility.parquet must contain Date session and List(String) symbols")
    try:
        bars = tuple(DailyOHLCV(**row) for row in bars_frame.iter_rows(named=True))
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("bars.parquet contains invalid OHLCV records") from exc
    if not bars or any(
        not isinstance(bar.provider, str)
        or not isinstance(bar.license, str)
        or bar.provider.casefold() != manifest["provider"].casefold()
        or not bar.license.strip()
        for bar in bars
    ):
        raise ValueError("every bar must identify the reviewed provider and license")
    for bar in bars:
        if bar.rights_review_json is not None:
            review_provider = json.loads(bar.rights_review_json).get("provider")
            if not isinstance(review_provider, str) or (
                review_provider.casefold() != bar.provider.casefold()
            ):
                raise ValueError("bar rights review provider does not match its provider")
    if manifest["provider"].casefold() == "alpaca":
        feed = manifest["market_data"]["feed"]
        expected_license = _alpaca_provenance_label(feed, "all")
        if any(
            bar.data_origin != "provider_api"
            or bar.license != expected_license
            or any(
                value is None
                for value in (
                    bar.adjusted_open,
                    bar.adjusted_high,
                    bar.adjusted_low,
                    bar.adjusted_close,
                    bar.adjusted_volume,
                )
            )
            for bar in bars
        ):
            raise ValueError(
                "Alpaca training requires adjustment=all OHLCV and matching feed provenance"
            )
    sessions = {bar.session for bar in bars}
    eligible_by_session: dict[date, tuple[str, ...]] = {}
    for session, symbols in eligibility_frame.iter_rows():
        if session in eligible_by_session or symbols is None:
            raise ValueError("eligibility sessions must be unique and nonnull")
        if any(not isinstance(symbol, str) for symbol in symbols):
            raise ValueError("eligible symbols must be strings")
        normalized = tuple(_symbol(symbol) for symbol in symbols)
        if len(normalized) != len(set(normalized)):
            raise ValueError("eligible symbols must be unique per session")
        eligible_by_session[session] = normalized
    if set(eligible_by_session) != sessions:
        raise ValueError("eligibility sessions must exactly match bar sessions")
    if manifest["provider"] == "synthetic":
        generator = manifest["generator"]
        expected_bars = synthetic_daily_bars(
            generator["symbols"],
            [date.fromisoformat(value) for value in generator["sessions"]],
            generator["seed"],
        )
        expected_eligibility = {
            date.fromisoformat(value): tuple(
                symbol for symbol in generator["symbols"] if symbol != "SPY"
            )
            for value in generator["sessions"]
        }
        if bars != expected_bars or eligible_by_session != expected_eligibility:
            raise ValueError("synthetic training inputs do not match the declared generator")
    return job, manifest, bars, eligible_by_session


def _labeled_development_features(
    bars: tuple[DailyOHLCV, ...], features: pl.DataFrame, job: dict[str, Any]
) -> pl.DataFrame:
    start = date.fromisoformat(job["dataset"]["development_start"])
    end = date.fromisoformat(job["dataset"]["development_end"])
    bar_rows: dict[str, list[DailyOHLCV]] = {}
    for bar in bars:
        bar_rows.setdefault(bar.symbol, []).append(bar)
    target_rows = []
    for symbol, history in bar_rows.items():
        history.sort(key=lambda bar: bar.session)
        if len(history) < 7:
            continue
        if job["dataset"]["provider"] == "alpaca":
            if any(bar.adjusted_open is None for bar in history):
                raise ValueError("Alpaca training labels require adjustment=all opens")
            opens = np.asarray([bar.adjusted_open for bar in history], dtype=np.float64)
        else:
            opens = np.asarray(
                [
                    bar.adjusted_open if bar.adjusted_open is not None else bar.open
                    for bar in history
                ],
                dtype=np.float64,
            )
        targets = five_session_forward_return(opens)
        for signal_session, target in zip((bar.session for bar in history[:-6]), targets):
            if start <= signal_session <= end:
                target_rows.append(
                    {"session": signal_session, "symbol": symbol, "target": float(target)}
                )
    targets = pl.DataFrame(
        target_rows, schema={"session": pl.Date, "symbol": pl.String, "target": pl.Float64}
    )
    return features.join(targets, on=["session", "symbol"], how="inner").sort(["session", "symbol"])


def _configured_model(job: dict[str, Any]) -> RidgeRegressor | LightGBMRegressor:
    config = job["model"]
    if config["type"] == "ridge":
        return RidgeRegressor(alpha=config["alpha"])
    return LightGBMRegressor(
        learning_rate=config["learning_rate"],
        num_leaves=config["num_leaves"],
        num_boost_round=config["num_boost_round"],
        seed=job["seed"],
    )


def _dates_to_iso(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _dates_to_iso(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_dates_to_iso(item) for item in value]
    return value


def _provider_availability(assumption: str | None) -> dict[str, str]:
    if assumption is None:
        return dict(_UNKNOWN_AVAILABILITY)
    _short_description(assumption, "availability_assumption")
    return {
        "status": "reconstructed_assumption",
        "basis": "caller_supplied_assumption",
        "assumption": assumption.strip(),
    }


def _manifest_availability(manifest: dict[str, Any]) -> dict[str, str]:
    declaration = manifest.get("availability")
    if declaration is None:
        return dict(_LEGACY_UNKNOWN_AVAILABILITY)
    return dict(declaration)


def _validate_availability(value: Any, provider: str, *, synthetic: bool) -> None:
    if not isinstance(value, dict):
        raise ValueError("dataset availability declaration is invalid")
    if synthetic:
        if value != _SYNTHETIC_AVAILABILITY:
            raise ValueError("synthetic dataset availability declaration is invalid")
        return
    if value == _UNKNOWN_AVAILABILITY:
        return
    if (
        set(value) == {"status", "basis", "assumption"}
        and value["status"] == "reconstructed_assumption"
        and value["basis"] == "caller_supplied_assumption"
    ):
        _short_description(value["assumption"], "availability_assumption")
        return
    raise ValueError(f"{provider} dataset availability declaration is invalid")


def _load_dataset_manifest(
    data: bytes, job: dict[str, Any], *, allow_synthetic: bool = False
) -> dict[str, Any]:
    if not isinstance(data, bytes) or not data or len(data) > 64 * 1024:
        raise ValueError("dataset manifest must be nonempty bytes under 64 KiB")
    provider = job["dataset"]["provider"]
    if provider == "synthetic" and not allow_synthetic:
        raise ValueError("provider-backed dataset review is required for training")
    if provider not in ("tiingo", "alpaca", "synthetic"):
        raise ValueError("unsupported training dataset provider")
    if hashlib.sha256(data).hexdigest() != job["dataset"]["manifest_sha256"]:
        raise ValueError("dataset manifest does not match the training job")
    try:
        manifest = json.loads(
            data,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("dataset manifest must be valid JSON") from exc
    if provider == "synthetic":
        expected_fields = {
            "format",
            "provider",
            "eligibility_source",
            "generator",
            "files",
        }
        generator = manifest.get("generator") if isinstance(manifest, dict) else None
        if (
            not isinstance(manifest, dict)
            or set(manifest) - expected_fields - {"availability"}
            or not expected_fields <= set(manifest)
            or manifest["format"] != _SYNTHETIC_MANIFEST_FORMAT
            or manifest["provider"] != "synthetic"
            or manifest["eligibility_source"] != "all non-benchmark generated symbols per session"
            or not isinstance(generator, dict)
            or set(generator) != {"name", "seed", "symbols", "sessions", "eligibility_policy"}
            or generator["name"] != _SYNTHETIC_GENERATOR
            or not isinstance(generator["seed"], int)
            or isinstance(generator["seed"], bool)
            or generator["eligibility_policy"] != "all_non_benchmark_symbols_each_session"
            or not isinstance(generator["symbols"], list)
            or not isinstance(generator["sessions"], list)
        ):
            raise ValueError("synthetic dataset manifest fields are invalid")
        try:
            if any(not isinstance(value, str) for value in generator["symbols"]):
                raise ValueError
            symbols = [_symbol(value) for value in generator["symbols"]]
            sessions = [date.fromisoformat(value) for value in generator["sessions"]]
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("synthetic generator metadata is invalid") from exc
        if (
            symbols != generator["symbols"]
            or symbols != sorted(set(symbols))
            or len(symbols) < 2
            or "SPY" not in symbols
            or not sessions
            or [value.isoformat() for value in sessions] != generator["sessions"]
            or sessions != sorted(set(sessions))
            or any(not is_xnys_session(value) for value in sessions)
        ):
            raise ValueError("synthetic generator metadata is invalid")
        if "availability" in manifest:
            _validate_availability(manifest["availability"], provider, synthetic=True)
        _validate_manifest_file_hashes(manifest["files"])
        return manifest
    expected_fields = {
        "format",
        "provider",
        "eligibility_source",
        "files",
        "license_review",
    }
    if provider == "alpaca":
        expected_fields.add("market_data")
    if (
        not isinstance(manifest, dict)
        or set(manifest) - expected_fields - {"availability"}
        or not expected_fields <= set(manifest)
    ):
        raise ValueError("dataset manifest fields are invalid")
    if (
        manifest["format"]
        != (_ALPACA_MANIFEST_FORMAT if provider == "alpaca" else _MANIFEST_FORMAT)
        or not isinstance(manifest["provider"], str)
        or manifest["provider"].casefold() != job["dataset"]["provider"].casefold()
        or not isinstance(manifest["eligibility_source"], str)
        or not manifest["eligibility_source"].strip()
        or len(manifest["eligibility_source"]) > 256
        or "\n" in manifest["eligibility_source"]
        or "\r" in manifest["eligibility_source"]
    ):
        raise ValueError("dataset manifest source or file digests are invalid")
    if provider == "alpaca":
        market_data = manifest["market_data"]
        if (
            not isinstance(market_data, dict)
            or set(market_data) != {"feed", "adjustment"}
            or market_data["feed"] not in AlpacaMarketDataProvider._FEEDS
            or market_data["adjustment"] != "all"
            or job["dataset"].get("market_data") != market_data
        ):
            raise ValueError("Alpaca training requires a matching feed and adjustment=all manifest")
    _validate_manifest_file_hashes(manifest["files"])
    review = manifest["license_review"]
    if not isinstance(review, dict):
        raise ValueError("dataset license review fields are invalid")
    if "rights_review_version" not in review:
        if set(review) != _LEGACY_RIGHTS_REVIEW_FIELDS:
            raise ValueError("dataset license review fields are invalid")
    elif (
        type(review["rights_review_version"]) is not int
        or review["rights_review_version"] != _RIGHTS_REVIEW_VERSION
        or set(review) != _RIGHTS_REVIEW_V2_FIELDS
        or any(type(review[field]) is not bool for field in _RIGHTS_REVIEW_V2_SCOPES)
    ):
        raise ValueError("dataset license review fields are invalid")
    _validate_terms_review(
        provider,
        review["terms_url"],
        review["reviewed_on"],
        review["source_retention_allowed"],
        review["derived_artifacts_allowed"],
        review["cloud_processing_allowed"],
    )
    if "rights_review_version" in review:
        _validate_provider_plan(provider, review["provider_plan"])
    else:
        _short_description(review["provider_plan"], "provider_plan")
    if "availability" in manifest:
        _validate_availability(manifest["availability"], provider, synthetic=False)
    return manifest


def _validate_manifest_file_hashes(files: Any) -> None:
    if (
        not isinstance(files, dict)
        or set(files) != {"bars.parquet", "eligibility.parquet"}
        or any(not isinstance(value, str) or not _HEX.fullmatch(value) for value in files.values())
    ):
        raise ValueError("dataset manifest source or file digests are invalid")


def _validate_terms_review(
    provider: str,
    terms_url: Any,
    reviewed_on: Any,
    source_retention_allowed: Any,
    derived_artifacts_allowed: Any,
    cloud_processing_allowed: Any,
) -> None:
    if not isinstance(terms_url, str) or len(terms_url) > 2048:
        raise ValueError(
            f"terms_url must be an HTTPS {provider.title()} URL without embedded credentials"
        )
    try:
        parsed_url = urlsplit(terms_url)
        parsed_url.port
    except ValueError as exc:
        raise ValueError(
            f"terms_url must be an HTTPS {provider.title()} URL without embedded credentials"
        ) from exc
    domain = {"tiingo": "tiingo.com", "alpaca": "alpaca.markets"}.get(provider)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.netloc
        or not parsed_url.hostname
        or any(character.isspace() for character in terms_url)
        or domain is None
        or not (
            parsed_url.hostname.casefold() == domain
            or parsed_url.hostname.casefold().endswith(f".{domain}")
        )
        or parsed_url.username
        or parsed_url.password
    ):
        raise ValueError(
            f"terms_url must be an HTTPS {provider.title()} URL without embedded credentials"
        )
    if not isinstance(reviewed_on, str):
        raise ValueError("reviewed_on must be a date")
    try:
        review_date = date.fromisoformat(reviewed_on)
    except ValueError as exc:
        raise ValueError("reviewed_on must be a date") from exc
    if review_date.isoformat() != reviewed_on or review_date > date.today():
        raise ValueError("reviewed_on must be a valid date no later than today")
    if not all(
        type(value) is bool
        for value in (
            source_retention_allowed,
            derived_artifacts_allowed,
            cloud_processing_allowed,
        )
    ):
        raise ValueError("license review permissions must be boolean values")


def _data_directory(value: str | Path) -> Path:
    root = Path(value)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("dataset directory must be an existing non-symlink directory")
    return root.resolve(strict=True)


def _short_description(value: Any, name: str) -> None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or "\n" in value
        or "\r" in value
    ):
        raise ValueError(f"{name} must be a short nonempty string")


def _validate_provider_plan(provider: str, provider_plan: Any) -> None:
    _short_description(provider_plan, "provider_plan")
    if provider == "tiingo" and re.search(
        r"\b(starter|trial)\b", provider_plan, re.IGNORECASE
    ):
        raise ValueError("Tiingo Starter/trial plans are not supported for training manifests")


def _read_hashed_file(path: Path, expected_sha256: str) -> bytes:
    with _open_regular_file(path) as source:
        data = source.read()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError(f"dataset file checksum mismatch: {path.name}")
    return data


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with _open_regular_file(path) as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_regular_file(path: Path):
    if path.is_symlink():
        raise ValueError("dataset files must be regular non-symlink files")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise ValueError("dataset files must be regular non-symlink files") from exc
    source = os.fdopen(descriptor, "rb")
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        source.close()
        raise ValueError("dataset files must be regular non-symlink files")
    return source


def _canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")
