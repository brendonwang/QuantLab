"""Separately manifested, frozen model forecast evaluation on a final holdout.

This scorer consumes a holdout snapshot distinct from the training snapshot. Its
checks bind the supplied artifacts; they cannot prove exclusive custody or that
this is the first time anyone has inspected the holdout.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from .calendar import xnys_sessions
from .features import FEATURE_COLUMNS, build_point_in_time_features
from .labels import LABEL_END_OFFSET_SESSIONS, five_session_forward_return
from .model_bundle import load_model_bundle, validate_source_revision
from .strategies import momentum_baseline_predictions
from .training_job import load_training_job_bundle, make_training_job_bundle
from .training_run import (
    _canonical_json,
    _data_directory,
    _eligibility_availability,
    _feature_availability,
    _load_dataset_manifest,
    _load_observation_history,
    _load_training_inputs,
    _manifest_availability,
    _xnys_close_cutoffs,
)

_FORMAT = "quantlab-frozen-holdout-snapshot-v2"
_REPORT_FORMAT = "quantlab-frozen-holdout-report-v2"
_SHA256_LEN = 64


def make_holdout_snapshot_manifest(
    training_job_bundle: bytes,
    training_dataset_manifest: bytes,
    training_result: bytes,
    model_bundle: bytes,
    holdout_dataset_manifest: bytes,
) -> bytes:
    """Create a deterministic cross-binding for a distinct holdout snapshot.

    The holdout data manifest is validated against an otherwise identical copy
    of the training job whose dataset-manifest digest points at the holdout
    manifest. The original job and training artifacts remain unchanged.
    """
    job, result, metadata, training_manifest, holdout_manifest = _validate_artifacts(
        training_job_bundle,
        training_dataset_manifest,
        training_result,
        model_bundle,
        holdout_dataset_manifest,
    )
    training_feature_availability = _feature_availability(training_manifest, job["dataset"])
    holdout_feature_availability = _feature_availability(holdout_manifest, job["dataset"])
    _require_matching_feature_availability(
        training_feature_availability, holdout_feature_availability
    )
    return _canonical_json(
        {
            "format": _FORMAT,
            "job_id": job["job_id"],
            "provider": job["dataset"]["provider"],
            "training_job_sha256": _sha256(training_job_bundle),
            "training_dataset_manifest_sha256": _sha256(training_dataset_manifest),
            "training_result_sha256": _sha256(training_result),
            "model_bundle_sha256": _sha256(model_bundle),
            "holdout_dataset_manifest_sha256": _sha256(holdout_dataset_manifest),
            "holdout_input_files_sha256": holdout_manifest["files"],
            "training_input_files_sha256": training_manifest["files"],
            "feature_availability": holdout_feature_availability,
            "eligibility_availability": _eligibility_availability(job["dataset"]),
            "holdout_start": job["dataset"]["holdout_start"],
            "holdout_end": job["dataset"]["holdout_end"],
            "availability": _manifest_availability(holdout_manifest),
            "availability_verification_status": _availability_verification_status(
                holdout_manifest, job["dataset"]["provider"]
            ),
            "eligibility_source": holdout_manifest["eligibility_source"],
            "point_in_time_universe_verification_status": "unverified",
            "verification_status": "unverified",
            "evaluation_status": "exploratory",
            "rights_review": holdout_manifest.get("license_review"),
            "source_revision": metadata.get("source_revision"),
            "model_type": result["model_type"],
            "contract_limitations": [
                "snapshot hashes bind supplied bytes but do not prove exclusive custody",
                "the evaluator cannot guarantee this is the first holdout evaluation",
            ],
        }
    )


def evaluate_frozen_holdout(
    snapshot_manifest: bytes,
    training_job_bundle: bytes,
    training_dataset_manifest: bytes,
    training_result: bytes,
    model_bundle: bytes,
    holdout_dataset_manifest: bytes,
    holdout_dataset_directory: str | Path,
) -> bytes:
    """Score saved forecasts and momentum on identical, fully labeled holdout rows.

    No training, fitting, selection, or tuning occurs in this function. The
    returned canonical JSON contains forecast errors only, not a PnL claim.
    """
    if not isinstance(snapshot_manifest, bytes):
        raise TypeError("snapshot_manifest must be bytes")
    expected_snapshot = make_holdout_snapshot_manifest(
        training_job_bundle,
        training_dataset_manifest,
        training_result,
        model_bundle,
        holdout_dataset_manifest,
    )
    if snapshot_manifest != expected_snapshot:
        raise ValueError("holdout snapshot manifest does not match supplied artifact hashes")
    job, result, metadata, training_manifest, holdout_manifest = _validate_artifacts(
        training_job_bundle,
        training_dataset_manifest,
        training_result,
        model_bundle,
        holdout_dataset_manifest,
    )
    holdout_job = dict(job)
    holdout_job["dataset"] = dict(job["dataset"])
    holdout_job["dataset"]["manifest_sha256"] = _sha256(holdout_dataset_manifest)
    holdout_job_bytes = make_training_job_bundle(holdout_job)
    loaded_job, loaded_manifest, bars, eligibility = _load_training_inputs(
        holdout_job_bytes, holdout_dataset_manifest, holdout_dataset_directory
    )
    _assert_provider_match(job, loaded_job, loaded_manifest)
    training_feature_availability = _feature_availability(training_manifest, job["dataset"])
    holdout_feature_availability = _feature_availability(holdout_manifest, job["dataset"])
    _require_matching_feature_availability(
        training_feature_availability, holdout_feature_availability
    )
    observation_history = _load_observation_history(
        _data_directory(holdout_dataset_directory), holdout_manifest
    )

    holdout_start = date.fromisoformat(job["dataset"]["holdout_start"])
    holdout_end = date.fromisoformat(job["dataset"]["holdout_end"])
    required_tail = xnys_sessions(
        holdout_end, _next_session(holdout_end, LABEL_END_OFFSET_SESSIONS)
    )
    if len(required_tail) != LABEL_END_OFFSET_SESSIONS + 1:
        raise ValueError("holdout label tail does not contain six XNYS sessions")
    available_sessions = {bar.session for bar in bars}
    if any(session not in available_sessions for session in required_tail):
        raise ValueError("holdout dataset is missing the six-session label tail")

    feature_options: dict[str, Any] = {}
    if observation_history is not None:
        feature_options = {
            "observation_history": observation_history,
            "signal_cutoffs": _xnys_close_cutoffs(
                {bar.session for bar in bars},
                minutes_after_close=job["dataset"].get("signal_cutoff_minutes_after_close", 0),
            ),
        }
    features = build_point_in_time_features(
        bars,
        eligibility,
        market_symbol=job["strategy"]["market_symbol"],
        **feature_options,
    )
    signal_features = features.filter(pl.col("session").is_between(holdout_start, holdout_end))
    if signal_features.is_empty():
        raise ValueError("holdout contains no eligible feature rows")
    labels = _holdout_labels(bars, holdout_start, holdout_end, job["dataset"]["provider"])
    keys = ["session", "symbol"]
    feature_keys = signal_features.select(keys).sort(keys)
    labels = labels.join(feature_keys, on=keys, how="semi")
    label_keys = labels.select(keys).sort(keys)
    if feature_keys.rows() != label_keys.rows():
        raise ValueError("holdout features and complete labels must have identical keys")
    scored = signal_features.join(labels, on=keys, how="inner").sort(keys)
    model, _ = load_model_bundle(model_bundle)
    prediction = model.predict(scored.select(FEATURE_COLUMNS))
    baseline = momentum_baseline_predictions(scored)
    actual = scored["target"].to_numpy()
    baseline_values = baseline["expected_absolute_return_5d"].to_numpy()
    key_rows = [
        [session.isoformat(), symbol] for session, symbol in scored.select(keys).iter_rows()
    ]
    key_digest = _sha256(_canonical_json(key_rows))
    availability = _manifest_availability(holdout_manifest)
    report: dict[str, Any] = {
        "format": _REPORT_FORMAT,
        "job_id": job["job_id"],
        "provider": job["dataset"]["provider"],
        "model_type": result["model_type"],
        "source_revision": metadata.get("source_revision"),
        "training_job_sha256": _sha256(training_job_bundle),
        "model_bundle_sha256": _sha256(model_bundle),
        "training_result_sha256": _sha256(training_result),
        "training_dataset_manifest_sha256": _sha256(training_dataset_manifest),
        "holdout_dataset_manifest_sha256": _sha256(holdout_dataset_manifest),
        "holdout_snapshot_sha256": _sha256(snapshot_manifest),
        "holdout_input_files_sha256": holdout_manifest["files"],
        "training_input_files_sha256": json.loads(snapshot_manifest)["training_input_files_sha256"],
        "feature_availability": holdout_feature_availability,
        "eligibility_availability": _eligibility_availability(job["dataset"]),
        "holdout_start": holdout_start.isoformat(),
        "holdout_end": holdout_end.isoformat(),
        "label_tail_sessions": LABEL_END_OFFSET_SESSIONS,
        "signal_rows": scored.height,
        "signal_key_sha256": key_digest,
        "availability": availability,
        "availability_verification_status": _availability_verification_status(
            holdout_manifest, job["dataset"]["provider"]
        ),
        "eligibility_source": holdout_manifest["eligibility_source"],
        "point_in_time_universe_verification_status": "unverified",
        "verification_status": "unverified",
        "evaluation_status": "exploratory",
        "forecast_metrics": {
            "target": "absolute_five_session_open_to_open_return",
            "metric_basis": "forecast_error_only_no_pnl_claim",
            "model_mse": _mse(prediction, actual),
            "model_mae": _mae(prediction, actual),
            "momentum_baseline_mse": _mse(baseline_values, actual),
            "momentum_baseline_mae": _mae(baseline_values, actual),
        },
        "exclusive_custody_claimed": False,
        "one_shot_guarantee": False,
    }
    if job["dataset"]["provider"] == "synthetic":
        report["data_status"] = "synthetic_only_not_market_evidence"
    else:
        report["license_review"] = holdout_manifest["license_review"]
        report["data_status"] = "provider_data_availability_and_rights_as_declared"
    return _canonical_json(report)


def _validate_artifacts(
    job_bytes: bytes,
    training_manifest_bytes: bytes,
    result_bytes: bytes,
    bundle_bytes: bytes,
    holdout_manifest_bytes: bytes,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    job = load_training_job_bundle(job_bytes)
    if job["dataset"]["provider"] not in {"alpaca", "tiingo", "synthetic"}:
        raise ValueError("unsupported holdout provider")
    training_manifest = _load_dataset_manifest(
        training_manifest_bytes, job, allow_synthetic=job["dataset"]["provider"] == "synthetic"
    )
    _require_training_derived_rights(training_manifest, job["dataset"]["provider"])
    result = _decode_canonical_json(result_bytes, "training result")
    # `load_training_job_bundle` normalizes older schemas in-memory. Inspect the
    # already-validated source declaration to preserve its exact compatibility
    # contract while choosing which provenance fields the result must carry.
    source_job = json.loads(job_bytes)
    declared_result_fields = set(source_job["output_schema"]["required"])
    require_feature_availability = "feature_availability" in declared_result_fields
    require_eligibility_availability = "eligibility_availability" in declared_result_fields
    required_result = {
        "job_id",
        "model_type",
        "settings",
        "train_rows",
        "validation_rows",
        "validation_mse",
        "model_bundle_sha256",
        "dataset_manifest_sha256",
        "input_files_sha256",
        "availability",
    }
    declared_shape = set(required_result)
    if require_feature_availability:
        declared_shape.add("feature_availability")
    if require_eligibility_availability:
        declared_shape.add("eligibility_availability")
    normalized_shape = set(required_result) | {
        "feature_availability",
        "eligibility_availability",
    }
    if (
        frozenset(result) not in {frozenset(declared_shape), frozenset(normalized_shape)}
        or result["job_id"] != job["job_id"]
        or result["model_type"] != job["model"]["type"]
        or result["settings"] != job["model"]
        or result["model_bundle_sha256"] != _sha256(bundle_bytes)
        or result["dataset_manifest_sha256"] != _sha256(training_manifest_bytes)
        or result["input_files_sha256"] != training_manifest["files"]
        or result["availability"] != _manifest_availability(training_manifest)
        or (
            "feature_availability" in result
            and _canonical_json(result["feature_availability"])
            != _canonical_json(_feature_availability(training_manifest, job["dataset"]))
        )
        or (
            "eligibility_availability" in result
            and _canonical_json(result["eligibility_availability"])
            != _canonical_json(_eligibility_availability(job["dataset"]))
        )
        or type(result["train_rows"]) is not int
        or result["train_rows"] <= 0
        or type(result["validation_rows"]) is not int
        or result["validation_rows"] <= 0
        or isinstance(result["validation_mse"], bool)
        or not isinstance(result["validation_mse"], (int, float))
        or not math.isfinite(result["validation_mse"])
        or result["validation_mse"] < 0
    ):
        raise ValueError("training result does not bind the supplied job, data, and bundle")
    _, metadata = load_model_bundle(bundle_bytes)
    if metadata.get("training_job") != job or metadata.get("training_job_sha256") not in (
        None,
        _sha256(job_bytes),
    ):
        raise ValueError("model bundle does not bind the supplied training job")
    if metadata.get("model_type") != result["model_type"]:
        raise ValueError("model bundle type does not match the training result")
    if metadata.get("validation_mse") != result["validation_mse"]:
        raise ValueError("training result validation MSE does not match the saved model bundle")
    try:
        validate_source_revision(metadata.get("source_revision"))
    except ValueError as exc:
        raise ValueError("model bundle must bind a full source revision") from exc
    _validate_holdout_availability(holdout_manifest_bytes)
    holdout_job = dict(job)
    holdout_job["dataset"] = dict(job["dataset"])
    holdout_job["dataset"]["manifest_sha256"] = _sha256(holdout_manifest_bytes)
    holdout_manifest = _load_dataset_manifest(
        holdout_manifest_bytes,
        holdout_job,
        allow_synthetic=job["dataset"]["provider"] == "synthetic",
    )
    _require_training_derived_rights(holdout_manifest, job["dataset"]["provider"])
    return job, result, metadata, training_manifest, holdout_manifest


def _validate_holdout_availability(manifest_bytes: bytes) -> None:
    manifest = _decode_canonical_json(manifest_bytes, "holdout dataset manifest")
    if "availability" not in manifest:
        raise ValueError("holdout dataset availability must be explicitly declared")


def _require_training_derived_rights(manifest: dict[str, Any], provider: str) -> None:
    if provider == "synthetic":
        return
    review = manifest.get("license_review")
    if (
        not isinstance(review, dict)
        or type(review.get("rights_review_version")) is not int
        or review["rights_review_version"] != 2
    ):
        raise ValueError(
            "holdout scoring requires a complete version 2 training-data rights review"
        )
    permissions = (
        ("personal_research_allowed", "personal-research"),
        ("source_retention_allowed", "source-retention"),
        ("derived_artifacts_allowed", "derived-artifact"),
        ("cloud_processing_allowed", "cloud-processing"),
    )
    for field, label in permissions:
        if review.get(field) is not True:
            raise ValueError(f"holdout scoring requires affirmative {label} permission")


def _availability_verification_status(manifest: dict[str, Any], provider: str) -> str:
    availability = _manifest_availability(manifest)
    if provider == "synthetic":
        return "not_applicable_synthetic"
    if availability["status"] == "reconstructed_assumption":
        return "assumed_not_independently_verified"
    return "unknown"


def _require_matching_feature_availability(
    training: dict[str, Any], holdout: dict[str, Any]
) -> None:
    """Reject holdout scoring when its feature time basis differs from training."""
    if training.get("mode") != holdout.get("mode") or training.get(
        "signal_cutoff_minutes_after_close"
    ) != holdout.get("signal_cutoff_minutes_after_close"):
        raise ValueError("holdout feature availability must match training mode and signal cutoff")


def _assert_provider_match(
    training_job: dict[str, Any], holdout_job: dict[str, Any], manifest: dict[str, Any]
) -> None:
    expected = dict(training_job)
    expected["dataset"] = dict(training_job["dataset"])
    expected["dataset"]["manifest_sha256"] = holdout_job["dataset"]["manifest_sha256"]
    if (
        expected != holdout_job
        or manifest["provider"].casefold() != training_job["dataset"]["provider"].casefold()
    ):
        raise ValueError("holdout snapshot provider or training-job configuration differs")
    if (
        training_job["dataset"]["provider"] == "alpaca"
        and manifest["market_data"] != training_job["dataset"]["market_data"]
    ):
        raise ValueError("holdout Alpaca feed or adjustment differs from the training job")


def _holdout_labels(bars: tuple[Any, ...], start: date, end: date, provider: str) -> pl.DataFrame:
    grouped: dict[str, list[Any]] = {}
    for bar in bars:
        grouped.setdefault(bar.symbol, []).append(bar)
    rows = []
    for symbol, history in grouped.items():
        history.sort(key=lambda bar: bar.session)
        if provider == "alpaca":
            if any(bar.adjusted_open is None for bar in history):
                raise ValueError("Alpaca holdout labels require adjustment=all opens")
            opens = np.asarray([bar.adjusted_open for bar in history], dtype=np.float64)
        else:
            opens = np.asarray(
                [
                    bar.adjusted_open if bar.adjusted_open is not None else bar.open
                    for bar in history
                ],
                dtype=np.float64,
            )
        if len(history) <= LABEL_END_OFFSET_SESSIONS:
            continue
        targets = five_session_forward_return(opens)
        for bar, target in zip(history[:-LABEL_END_OFFSET_SESSIONS], targets):
            if start <= bar.session <= end:
                rows.append({"session": bar.session, "symbol": symbol, "target": float(target)})
    return pl.DataFrame(
        rows, schema={"session": pl.Date, "symbol": pl.String, "target": pl.Float64}
    )


def _decode_canonical_json(data: bytes, description: str) -> dict[str, Any]:
    if not isinstance(data, bytes):
        raise TypeError(f"{description} must be bytes")
    try:
        value = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{description} must be valid JSON") from exc
    if not isinstance(value, dict) or _canonical_json(value) != data:
        raise ValueError(f"{description} must be canonical JSON")
    return value


def _mse(prediction: np.ndarray, actual: np.ndarray) -> float:
    if not np.isfinite(prediction).all():
        raise ValueError("forecast predictions must be finite")
    return float(np.mean((prediction - actual) ** 2))


def _mae(prediction: np.ndarray, actual: np.ndarray) -> float:
    if not np.isfinite(prediction).all():
        raise ValueError("forecast predictions must be finite")
    return float(np.mean(np.abs(prediction - actual)))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _next_session(day: date, count: int) -> date:
    return xnys_sessions(day, date(day.year + 2, 12, 31))[count]
