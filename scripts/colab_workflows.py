#!/usr/bin/env python3
"""Run QuantLab Colab workflows in the locked uv interpreter."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import zipfile
from dataclasses import asdict, replace
from datetime import date, timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any

import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    ExpectedReturns,
    OptimizerDiagnostics,
    PortfolioConstraints,
    SymbolSignal,
    TransactionCostModel,
    analyze_backtest,
    average_daily_dollar_volume,
    build_point_in_time_features,
    build_rebalance_events,
    estimate_5d_covariance,
    input_bars_sha256,
    load_model_bundle,
    load_training_job_bundle,
    make_synthetic_training_dataset_manifest,
    make_training_job_bundle,
    momentum_baseline_predictions,
    next_xnys_session,
    normalize_hyperparameter_candidates,
    optimize_portfolio,
    run_historical_backtest,
    run_hyperparameter_search,
    run_training_job,
    run_walk_forward_comparison,
    synthetic_daily_bars,
    xnys_sessions,
)
from quantlab_core.holdout_evaluation import (
    evaluate_frozen_holdout,
    make_holdout_snapshot_manifest,
)
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL
from quantlab_core.training_run import _load_dataset_manifest

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
ROOT = Path(__file__).resolve().parents[1]
_RIGHTS_REVIEW_BOOLEAN_FIELDS = (
    "personal_research_allowed",
    "source_retention_allowed",
    "derived_artifacts_allowed",
    "cloud_processing_allowed",
    "local_visualization_allowed",
    "redistribution_allowed",
)
_COLAB_REQUIRED_RIGHTS_REVIEW_FIELDS = (
    "personal_research_allowed",
    "source_retention_allowed",
    "derived_artifacts_allowed",
    "cloud_processing_allowed",
)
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


def _read(path: Path) -> bytes:
    return path.read_bytes()


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _load_json(data: bytes) -> Any:
    return json.loads(
        data,
        object_pairs_hook=_unique_json_object,
        parse_constant=_reject_json_constant,
    )


def _has_complete_colab_rights_review(review: Any) -> bool:
    return (
        isinstance(review, dict)
        and type(review.get("rights_review_version")) is int
        and review["rights_review_version"] == 2
        and all(
            type(review.get(field)) is bool for field in _RIGHTS_REVIEW_BOOLEAN_FIELDS
        )
        and all(
            review[field] is True for field in _COLAB_REQUIRED_RIGHTS_REVIEW_FIELDS
        )
    )


def _require_colab_rights_review(
    job: dict[str, Any], manifest_bytes: bytes, workflow: str
) -> None:
    if job["dataset"]["provider"].casefold() == "synthetic":
        return
    manifest = _load_json(manifest_bytes)
    if not _has_complete_colab_rights_review(manifest.get("license_review")):
        raise ValueError(
            f"Colab {workflow} requires rights_review_version=2, strict booleans for all rights "
            "scopes, and true personal research, source retention, derived artifacts, and cloud "
            "processing permissions."
        )


def _provider_review_is_readable(review: Any, manifest_review: Any) -> bool:
    if not isinstance(review, dict) or review != manifest_review:
        return False
    # Keep pre-v2 provider reports readable exactly as recorded, without inferring scopes.
    if "rights_review_version" not in review:
        return True
    return _has_complete_colab_rights_review(review)


def _validate_availability_declaration(
    value: Any, *, synthetic: bool, legacy: bool, label: str
) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"{label} availability declaration is invalid")
    if legacy:
        valid = value == _LEGACY_UNKNOWN_AVAILABILITY
    elif synthetic:
        valid = value == _SYNTHETIC_AVAILABILITY
    else:
        valid = value == _UNKNOWN_AVAILABILITY or (
            set(value) == {"status", "basis", "assumption"}
            and value["status"] == "reconstructed_assumption"
            and value["basis"] == "caller_supplied_assumption"
            and isinstance(value["assumption"], str)
            and bool(value["assumption"].strip())
            and len(value["assumption"]) <= 256
            and "\n" not in value["assumption"]
            and "\r" not in value["assumption"]
        )
    if not valid:
        raise ValueError(f"{label} availability declaration is invalid")


def _validate_output_availability(
    payload: dict[str, Any],
    expected: dict[str, str],
    *,
    synthetic: bool,
    legacy: bool,
    label: str,
) -> None:
    if "availability" not in payload:
        if legacy:
            return
        raise ValueError(f"{label} availability declaration is required")
    availability = payload["availability"]
    _validate_availability_declaration(
        availability, synthetic=synthetic, legacy=legacy, label=label
    )
    if availability != expected:
        raise ValueError(f"{label} availability declaration does not match the dataset manifest")


def _expected_feature_availability(manifest: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    provider = job["dataset"]["provider"].casefold()
    cutoff = job["dataset"].get("signal_cutoff_minutes_after_close", 0)
    files = manifest.get("files", {})
    base_files = {"bars.parquet", "eligibility.parquet"}
    if type(cutoff) is not int or not 0 <= cutoff <= 1440:
        raise ValueError("training job signal cutoff is invalid")
    if provider == "synthetic":
        if manifest.get("observation_history") is not None or set(files) != base_files:
            raise ValueError("synthetic datasets cannot declare observation history")
        return {"mode": "synthetic", "signal_cutoff_minutes_after_close": 0}
    descriptor = manifest.get("observation_history")
    if descriptor is None:
        if set(files) != base_files:
            raise ValueError("dataset file hashes do not match the observation history descriptor")
        return {"mode": "reconstructed_snapshot", "signal_cutoff_minutes_after_close": cutoff}
    if descriptor != {
        "format": "quantlab-observation-history-v1",
        "file": "observation_history.parquet",
    }:
        raise ValueError("dataset manifest observation history descriptor is invalid")
    if set(files) != base_files | {"observation_history.parquet"}:
        raise ValueError("dataset file hashes do not match the observation history descriptor")
    history_sha256 = files.get("observation_history.parquet")
    if not isinstance(history_sha256, str) or not _SHA.fullmatch(history_sha256):
        raise ValueError("dataset manifest observation history hash is invalid")
    return {
        "mode": "observed_receipt",
        "history_sha256": history_sha256,
        "signal_cutoff_minutes_after_close": cutoff,
    }


def _validate_output_feature_availability(
    payload: dict[str, Any], expected: dict[str, Any], *, required: bool, label: str
) -> None:
    value = payload.get("feature_availability")
    if value is None:
        if required:
            raise ValueError(f"{label} feature availability is required by output schema")
        return
    if not required:
        raise ValueError(f"{label} feature availability is undeclared by output schema")
    if not isinstance(value, dict) or value != expected:
        raise ValueError(
            f"{label} feature availability does not match manifest and cutoff policy"
        )


def _expected_eligibility_availability(
    manifest: dict[str, Any], job: dict[str, Any]
) -> dict[str, str]:
    if job["dataset"]["provider"].casefold() == "synthetic":
        return {"mode": "synthetic", "basis": "synthetic_generated_eligibility"}
    return {"mode": "reconstructed_snapshot", "basis": "current_manifest_snapshot_unverified"}


def _validate_output_eligibility_availability(
    payload: dict[str, Any], expected: dict[str, str], *, required: bool, label: str
) -> None:
    value = payload.get("eligibility_availability")
    if value is None:
        if required:
            raise ValueError(f"{label} eligibility availability is required by output schema")
        return
    if not required:
        raise ValueError(f"{label} eligibility availability is undeclared by output schema")
    if not isinstance(value, dict) or value != expected:
        raise ValueError(f"{label} eligibility availability does not match manifest provenance")


def _inputs(args: argparse.Namespace) -> tuple[bytes, bytes, dict[str, Any]]:
    job_bundle = _read(args.job_bundle)
    manifest = _read(args.dataset_manifest)
    return job_bundle, manifest, load_training_job_bundle(job_bundle)


def validate_training(args: argparse.Namespace) -> dict[str, Any]:
    _, manifest, job = _inputs(args)
    _load_dataset_manifest(manifest, job, allow_synthetic=True)
    _require_colab_rights_review(job, manifest, "training")
    return job


def _validate_revision(revision: str) -> str:
    if not _SHA.fullmatch(revision):
        raise ValueError("source revision must be a full Git SHA")
    return revision


def _require_clean_source_revision(revision: str) -> str:
    revision = _validate_revision(revision)
    actual_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()
    if actual_revision != revision:
        raise ValueError("source revision does not match the checked-out HEAD")
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()
    if status:
        raise ValueError("source checkout has tracked or untracked changes")
    return revision


def _synthetic_liquidity_window(bars_by_key, symbols, signal_session):
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    rows = []
    for symbol in symbols:
        for session in sessions:
            bar = bars_by_key.get((symbol, session))
            if bar is not None:
                rows.append(bar)
    # Leave missing rows for the core helper's existing validation.
    return tuple(rows)


def _validate_optimizer_events(
    events,
    optimization_invocations: int,
    ledger_entries,
    evaluation_sessions: tuple[date, ...],
) -> tuple[int, int, str]:
    fill_count = sum(1 for entry in ledger_entries if entry.fill.filled_quantity > 0)
    if optimization_invocations <= 0 or fill_count <= 0:
        raise ValueError("synthetic optimizer scenario produced no optimizer calls or fills")
    session_set = set(evaluation_sessions)
    invariant_count = 0
    canonical_events = []
    for event in events:
        diagnostics = event.optimizer_diagnostics
        if diagnostics is None:
            raise ValueError("synthetic optimizer event is missing diagnostics")
        weights = event.weights
        values = (
            diagnostics.expected_return_5d,
            diagnostics.expected_risk_5d,
            diagnostics.turnover_fraction,
            diagnostics.estimated_cost_fraction,
        )
        if event.actual_weights is None or event.actual_cash_weight is None:
            raise ValueError("synthetic optimizer event is missing actual allocation")
        if (
            event.signal_session not in session_set
            or event.execution_session not in session_set
            or event.execution_session != next_xnys_session(event.signal_session)
            or not weights
            or not all(
                math.isfinite(weight) and 0 <= weight <= 0.20 + 1e-12
                for weight in weights.values()
            )
            or not math.isfinite(event.cash_weight)
            or not -1e-12 <= event.cash_weight <= 1 + 1e-12
            or event.cash_weight < 0.10 - 1e-12
            or not math.isclose(
                math.fsum(weights.values()) + event.cash_weight,
                1.0,
                rel_tol=0.0,
                abs_tol=1e-9,
            )
            or not all(
                math.isfinite(weight) and -1e-12 <= weight <= 1 + 1e-12
                for weight in event.actual_weights.values()
            )
            or not math.isfinite(event.actual_cash_weight)
            or not -1e-12 <= event.actual_cash_weight <= 1 + 1e-12
            or not math.isclose(
                math.fsum(event.actual_weights.values()) + event.actual_cash_weight,
                1.0,
                rel_tol=0.0,
                abs_tol=1e-9,
            )
            or not math.isfinite(values[0])
            or not all(
                value is not None and math.isfinite(value) and value >= 0
                for value in values[1:]
            )
        ):
            raise ValueError(
                "synthetic optimizer event violated allocation or diagnostics invariants"
            )
        invariant_count += 1
        canonical_events.append(
            {
                "signal_session": event.signal_session.isoformat(),
                "execution_session": event.execution_session.isoformat(),
                "weights": dict(sorted(event.weights.items())),
                "cash_weight": event.cash_weight,
                "actual_weights": dict(sorted(event.actual_weights.items())),
                "actual_cash_weight": event.actual_cash_weight,
                "optimizer_diagnostics": {
                    "expected_return_5d": diagnostics.expected_return_5d,
                    "expected_risk_5d": diagnostics.expected_risk_5d,
                    "turnover_fraction": diagnostics.turnover_fraction,
                    "estimated_cost_fraction": diagnostics.estimated_cost_fraction,
                },
            }
        )
    if invariant_count != optimization_invocations:
        raise ValueError("synthetic optimizer event count does not match optimizer invocations")
    payload = json.dumps(
        canonical_events, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return invariant_count, fill_count, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_training_outputs(
    dataset_manifest: bytes,
    job: dict[str, Any],
    model_bundle: bytes,
    result_json: bytes,
    comparison_json: bytes,
    source_revision: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    result = _load_json(result_json)
    comparison = _load_json(comparison_json)
    manifest = _load_json(dataset_manifest)
    manifest_sha256 = hashlib.sha256(dataset_manifest).hexdigest()
    input_files_sha256 = manifest["files"]
    synthetic = job["dataset"]["provider"] == "synthetic"
    legacy_availability = "availability" not in manifest
    expected_availability = (
        _LEGACY_UNKNOWN_AVAILABILITY
        if legacy_availability
        else manifest["availability"]
    )
    if not legacy_availability:
        _validate_availability_declaration(
            expected_availability,
            synthetic=synthetic,
            legacy=False,
            label="dataset manifest",
        )
    required = set(job["output_schema"]["required"])
    feature_availability_required = "feature_availability" in required
    eligibility_availability_required = "eligibility_availability" in required
    expected_feature_availability = (
        _expected_feature_availability(manifest, job)
        if feature_availability_required or "feature_availability" in result
        else None
    )
    expected_eligibility_availability = (
        _expected_eligibility_availability(manifest, job)
        if eligibility_availability_required or "eligibility_availability" in result
        else None
    )
    if feature_availability_required or eligibility_availability_required:
        required.discard("feature_availability")
        required.discard("eligibility_availability")
    optional_fields = {"availability"} if legacy_availability else set()
    if feature_availability_required:
        optional_fields.add("feature_availability")
    if eligibility_availability_required:
        optional_fields.add("eligibility_availability")
    if not legacy_availability:
        required.add("availability")
    result_fields = set(result)
    if (
        not required <= result_fields
        or result_fields - required - optional_fields
        or result["job_id"] != job["job_id"]
    ):
        raise ValueError("training result does not match the declared output schema/job")
    _validate_output_availability(
        result,
        expected_availability,
        synthetic=synthetic,
        legacy=legacy_availability,
        label="training result",
    )
    _validate_output_feature_availability(
        result, expected_feature_availability or {},
        required=feature_availability_required, label="training result",
    )
    if "feature_availability" in result and not feature_availability_required:
        raise ValueError("training result feature availability is undeclared by output schema")
    _validate_output_eligibility_availability(
        result, expected_eligibility_availability or {},
        required=eligibility_availability_required, label="training result",
    )
    if "eligibility_availability" in result and not eligibility_availability_required:
        raise ValueError("training result eligibility availability is undeclared by output schema")
    for field in ("train_rows", "validation_rows"):
        count = result.get(field)
        if type(count) is not int or not 1 <= count <= 2**31 - 1:
            raise ValueError(f"training result {field} must be a positive signed 32-bit integer")
    if (
        result["model_type"] != job["model"]["type"]
        or json.dumps(result["settings"], sort_keys=True)
        != json.dumps(job["model"], sort_keys=True)
        or not isinstance(manifest.get("provider"), str)
        or manifest["provider"].casefold() != job["dataset"]["provider"]
        or job["dataset"]["manifest_sha256"] != manifest_sha256
        or result["dataset_manifest_sha256"] != manifest_sha256
        or result["model_bundle_sha256"] != hashlib.sha256(model_bundle).hexdigest()
        or result["input_files_sha256"] != input_files_sha256
        or isinstance(result["validation_mse"], bool)
        or not isinstance(result["validation_mse"], (int, float))
        or not math.isfinite(result["validation_mse"])
        or result["validation_mse"] < 0
    ):
        raise ValueError("training result failed provenance or metric validation")
    expected_comparison_fields = {
        "format", "job_id", "dataset_manifest_sha256", "input_files_sha256", "report"
    }
    if synthetic:
        expected_comparison_fields.add("data_status")
    else:
        expected_comparison_fields.add("license_review")
    feature_comparison_required = feature_availability_required
    eligibility_comparison_required = eligibility_availability_required
    if feature_comparison_required:
        expected_comparison_fields.add("feature_availability")
    if eligibility_comparison_required:
        expected_comparison_fields.add("eligibility_availability")
    comparison_optional_fields = {"availability"} if legacy_availability else set()
    if not legacy_availability:
        expected_comparison_fields.add("availability")
    if not isinstance(comparison, dict):
        raise ValueError("model comparison failed provenance or verification-status validation")
    _validate_output_availability(
        comparison,
        expected_availability,
        synthetic=synthetic,
        legacy=legacy_availability,
        label="model comparison",
    )
    _validate_output_feature_availability(
        comparison, expected_feature_availability or {},
        required=feature_comparison_required, label="model comparison",
    )
    _validate_output_eligibility_availability(
        comparison, expected_eligibility_availability or {},
        required=eligibility_comparison_required, label="model comparison",
    )
    if (
        not expected_comparison_fields <= set(comparison)
        or set(comparison) - expected_comparison_fields - comparison_optional_fields
        or comparison["format"] != (
            "quantlab-model-comparison-synthetic-v2"
            if synthetic and feature_comparison_required
            else "quantlab-model-comparison-synthetic-v1"
            if synthetic
            else "quantlab-model-comparison-v3"
            if feature_comparison_required
            else "quantlab-model-comparison-v2"
        )
        or comparison["job_id"] != job["job_id"]
        or comparison["dataset_manifest_sha256"] != manifest_sha256
        or comparison["input_files_sha256"] != input_files_sha256
        or (synthetic and comparison["data_status"] != "synthetic_only_not_market_evidence")
        or (
            not synthetic
            and not _provider_review_is_readable(
                comparison["license_review"], manifest.get("license_review")
            )
        )
        or not isinstance(comparison["report"], dict)
        or comparison["report"].get("verification_status") != "unverified"
    ):
        raise ValueError("model comparison failed provenance or verification-status validation")
    _, metadata = load_model_bundle(model_bundle)
    if (
        json.dumps(metadata["training_job"], sort_keys=True) != json.dumps(job, sort_keys=True)
        or metadata["validation_mse"] != result["validation_mse"]
        or metadata.get("source_revision") != source_revision
    ):
        raise ValueError("exported model metadata does not match the training result")
    return result, comparison


def _publish_directory(stage: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    stage.rename(destination)


def _training_output_root(output_root: Path) -> Path:
    if not output_root.is_absolute():
        raise ValueError("training output root must be an absolute path")
    if output_root.is_symlink():
        raise ValueError("training output root must be a non-symlink directory")
    resolved = output_root.resolve()
    try:
        resolved.relative_to(ROOT.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("training outputs must be written outside the source checkout")
    output_root.mkdir(parents=True, exist_ok=True)
    if not output_root.is_dir():
        raise ValueError("training output root must be a non-symlink directory")
    return resolved


def train(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _require_clean_source_revision(args.source_revision)
    job_bundle, dataset_manifest, job = _inputs(args)
    _require_colab_rights_review(job, dataset_manifest, "training")
    output_root = _training_output_root(args.output_root)
    output_directory = output_root / job["job_id"]
    if output_directory.exists() or output_directory.is_symlink():
        raise FileExistsError(output_directory)

    model_bundle, result_json = run_training_job(
        job_bundle,
        dataset_manifest,
        args.data_directory,
        source_revision=source_revision,
    )
    comparison_json = run_walk_forward_comparison(job_bundle, dataset_manifest, args.data_directory)
    result, comparison = _validate_training_outputs(
        dataset_manifest,
        job,
        model_bundle,
        result_json,
        comparison_json,
        source_revision,
    )
    with tempfile.TemporaryDirectory(dir=output_root, prefix=job["job_id"] + "-") as temporary:
        staged = Path(temporary)
        (staged / "model.qmodel").write_bytes(model_bundle)
        (staged / "training-result.json").write_bytes(result_json)
        (staged / "model-comparison.json").write_bytes(comparison_json)
        (staged / "dataset-manifest.json").write_bytes(dataset_manifest)
        (staged / "training-job.json").write_bytes(job_bundle)
        (staged / "source-revision.txt").write_text(source_revision + "\n")
        _publish_directory(staged, output_directory)
    return {"result": result, "comparison": comparison, "output_directory": str(output_directory)}


def _create_training_output_archive(
    output_directory: Path,
    archive_path: Path,
    source_revision: str,
    *,
    data_directory: Path | None = None,
) -> dict[str, Any]:
    source_revision = _validate_revision(source_revision)
    output_directory = Path(output_directory)
    if (
        not output_directory.is_absolute()
        or output_directory.is_symlink()
        or not output_directory.is_dir()
    ):
        raise ValueError("training output directory must be an absolute regular directory")
    if output_directory.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError("training outputs must be read from outside the source checkout")
    output_names = {
        "model.qmodel",
        "training-result.json",
        "model-comparison.json",
        "dataset-manifest.json",
        "training-job.json",
        "source-revision.txt",
    }
    output_entries = list(output_directory.iterdir())
    if (
        {path.name for path in output_entries} != output_names
        or any(path.is_symlink() or not path.is_file() for path in output_entries)
    ):
        raise ValueError("training output directory does not match the exact file allowlist")
    files = {path.name: _read(path) for path in output_entries}
    if files["source-revision.txt"] != (source_revision + "\n").encode("ascii"):
        raise ValueError("training outputs belong to a different source revision")
    job_bundle = files["training-job.json"]
    job = load_training_job_bundle(job_bundle)
    manifest_bytes = files["dataset-manifest.json"]
    manifest = _load_json(manifest_bytes)
    _require_colab_rights_review(job, manifest_bytes, "training output archive")
    _validate_training_outputs(
        manifest_bytes,
        job,
        files["model.qmodel"],
        files["training-result.json"],
        files["model-comparison.json"],
        source_revision,
    )

    provider = job["dataset"]["provider"].casefold()
    if provider == "synthetic":
        if data_directory is None:
            raise ValueError("synthetic training archive requires its generated input files")
        if set(manifest.get("files", {})) != {"bars.parquet", "eligibility.parquet"}:
            raise ValueError("synthetic training manifest has an invalid input-file allowlist")
        data_directory = Path(data_directory)
        data_entries = list(data_directory.iterdir()) if data_directory.is_dir() else []
        if (
            not data_directory.is_absolute()
            or data_directory.is_symlink()
            or {path.name for path in data_entries} != {"bars.parquet", "eligibility.parquet"}
            or any(path.is_symlink() or not path.is_file() for path in data_entries)
        ):
            raise ValueError("synthetic data directory does not match the exact input allowlist")
        for path in data_entries:
            content = _read(path)
            if manifest["files"].get(path.name) != hashlib.sha256(content).hexdigest():
                raise ValueError("synthetic training input does not match its manifest")
            files[f"dataset/{path.name}"] = content
    elif data_directory is not None:
        raise ValueError("provider input data is not included in the training output archive")

    archive_path = Path(archive_path)
    if (
        not archive_path.is_absolute()
        or archive_path.exists()
        or archive_path.is_symlink()
        or archive_path.parent.is_symlink()
        or not archive_path.parent.is_dir()
    ):
        raise ValueError("training archive path must be new and have a regular existing parent")
    try:
        archive_path.resolve().relative_to(ROOT.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("training archive must be written outside the source checkout")
    try:
        archive_path.resolve().relative_to(output_directory.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("training archive cannot be placed inside its source output directory")

    file_hashes = {
        name: hashlib.sha256(content).hexdigest() for name, content in sorted(files.items())
    }
    receipt = {
        "format": "quantlab-training-output-bundle-v1",
        "source_sha": source_revision,
        "job_id": job["job_id"],
        "provider": provider,
        "input_files_sha256": manifest["files"],
        "data_included": provider == "synthetic",
        "files": file_hashes,
    }
    receipt_bytes = (json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n").encode()
    created = False
    try:
        with archive_path.open("xb") as target:
            created = True
            with zipfile.ZipFile(
                target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
            ) as archive:
                for name, content in sorted((*files.items(), ("SHA256SUMS.json", receipt_bytes))):
                    info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(info, content)
        with zipfile.ZipFile(archive_path, "r") as archive:
            expected_names = sorted(set(files) | {"SHA256SUMS.json"})
            if archive.namelist() != expected_names or archive.testzip() is not None:
                raise ValueError("training archive member list or CRC validation failed")
            if _load_json(archive.read("SHA256SUMS.json")) != receipt:
                raise ValueError("training archive receipt does not match its source or outputs")
            for name, expected_hash in file_hashes.items():
                if hashlib.sha256(archive.read(name)).hexdigest() != expected_hash:
                    raise ValueError(f"training archive digest mismatch: {name}")
    except BaseException:
        if created:
            archive_path.unlink(missing_ok=True)
        raise
    return {
        "archive_path": str(archive_path),
        "archive_sha256": hashlib.sha256(_read(archive_path)).hexdigest(),
        "receipt": receipt,
    }


def archive_training_output(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _require_clean_source_revision(args.source_revision)
    return _create_training_output_archive(
        args.output_directory,
        args.archive_path,
        source_revision,
        data_directory=args.data_directory,
    )


def synthetic_model_comparison(args: argparse.Namespace) -> dict[str, Any]:
    """Train and compare a fixed-seed Ridge model on generated-only data."""
    source_revision = _require_clean_source_revision(args.source_revision)
    destination = args.output_directory
    if (
        not destination.is_absolute()
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", destination.name)
        or destination.name in {".", ".."}
    ):
        raise ValueError("output directory must be an absolute path with a simple name")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    parent = destination.parent
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("output parent must be an existing, non-symlink directory")
    resolved_parent = parent.resolve()
    try:
        resolved_parent.relative_to(ROOT.resolve())
    except ValueError:
        pass
    else:
        raise ValueError(
            "synthetic comparison artifacts must be written outside the source checkout"
        )
    destination = resolved_parent / destination.name
    sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
    data_directory_name = "dataset"
    with tempfile.TemporaryDirectory(
        dir=destination.parent, prefix=f".{destination.name}-"
    ) as temporary:
        stage = Path(temporary)
        dataset_directory = stage / data_directory_name
        dataset_directory.mkdir()
        dataset_manifest = make_synthetic_training_dataset_manifest(
            dataset_directory,
            symbols=("AAA", "BBB", "SPY"),
            sessions=sessions[:338],
            seed=20261021,
        )
        job = {
            "format": "quantlab-training-job-v1",
            "job_id": "synthetic-ridge-comparison-20261021",
            "strategy": {"name": "momentum_baseline", "market_symbol": "SPY"},
            "features": list(FEATURE_COLUMNS),
            "target": {
                "name": "absolute_five_session_open_to_open_return",
                "horizon_sessions": 5,
                "entry": "next_open",
                "exit": "open_after_five_sessions",
            },
            "dataset": {
                "provider": "synthetic",
                "manifest_sha256": hashlib.sha256(dataset_manifest).hexdigest(),
                "retrieval": SYNTHETIC_RETRIEVAL,
                "development_start": sessions[0].isoformat(),
                "development_end": sessions[337].isoformat(),
                "holdout_start": sessions[338].isoformat(),
                "holdout_end": sessions[370].isoformat(),
                "signal_cutoff_minutes_after_close": 0,
            },
            "split": {
                "train_start": sessions[205].isoformat(),
                "train_end": sessions[270].isoformat(),
                "validation_start": sessions[282].isoformat(),
                "validation_end": sessions[330].isoformat(),
                "purge_sessions": 6,
            },
            "seed": 20261021,
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {
                "format": "quantlab-training-result-v3",
                "required": [
                    "job_id", "model_type", "settings", "train_rows", "validation_rows",
                    "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256",
                    "input_files_sha256",
                    "feature_availability", "eligibility_availability",
                ],
            },
        }
        job_bundle = make_training_job_bundle(job)
        job = load_training_job_bundle(job_bundle)
        model_bundle, result_json = run_training_job(
            job_bundle, dataset_manifest, dataset_directory, source_revision=source_revision
        )
        comparison_json = run_walk_forward_comparison(
            job_bundle, dataset_manifest, dataset_directory
        )
        result, comparison = _validate_training_outputs(
            dataset_manifest, job, model_bundle, result_json, comparison_json, source_revision
        )
        (stage / "model.qmodel").write_bytes(model_bundle)
        (stage / "training-result.json").write_bytes(result_json)
        (stage / "model-comparison.json").write_bytes(comparison_json)
        (stage / "dataset-manifest.json").write_bytes(dataset_manifest)
        (stage / "training-job.json").write_bytes(job_bundle)
        (stage / "source-revision.txt").write_text(source_revision + "\n")
        _publish_directory(stage, destination)
    return {"result": result, "comparison": comparison, "output_directory": str(destination)}


def synthetic_holdout(args: argparse.Namespace) -> dict[str, Any]:
    """Train the existing synthetic Ridge baseline, then score its frozen holdout."""
    source_revision = _require_clean_source_revision(args.source_revision)
    destination = args.output_directory
    if (
        not destination.is_absolute()
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", destination.name)
        or destination.name in {".", ".."}
    ):
        raise ValueError("output directory must be an absolute path with a simple name")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    parent = destination.parent
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("output parent must be an existing, non-symlink directory")
    resolved_parent = parent.resolve()
    if resolved_parent.is_relative_to(ROOT.resolve()):
        raise ValueError("synthetic holdout artifacts must be written outside the source checkout")
    destination = resolved_parent / destination.name

    with tempfile.TemporaryDirectory(dir=resolved_parent, prefix=f".{destination.name}-") as temp:
        stage = Path(temp) / "stage"
        stage.mkdir()
        training_directory = stage / "training"
        synthetic_model_comparison(
            argparse.Namespace(
                output_directory=training_directory,
                source_revision=source_revision,
            )
        )
        training_manifest = _read(training_directory / "dataset-manifest.json")
        training_job = _read(training_directory / "training-job.json")
        training_result = _read(training_directory / "training-result.json")
        model_bundle = _read(training_directory / "model.qmodel")
        training_data = training_directory / "dataset"
        training_job_value = load_training_job_bundle(training_job)
        generator = _load_json(training_manifest)["generator"]
        training_sessions = [date.fromisoformat(value) for value in generator["sessions"]]
        holdout_end = date.fromisoformat(training_job_value["dataset"]["holdout_end"])
        tail_end = holdout_end
        for _ in range(6):
            tail_end = next_xnys_session(tail_end)
        holdout_sessions = xnys_sessions(training_sessions[0], tail_end)
        holdout_start = date.fromisoformat(training_job_value["dataset"]["holdout_start"])
        expected_holdout_sessions = xnys_sessions(holdout_start, holdout_end)
        if (
            len(training_sessions) != 338
            or len(expected_holdout_sessions) != 33
            or holdout_sessions[-1] != tail_end
        ):
            raise ValueError("synthetic training job does not declare the expected holdout window")

        holdout_directory = stage / "holdout"
        holdout_data = holdout_directory
        holdout_data.mkdir()
        holdout_manifest = make_synthetic_training_dataset_manifest(
            holdout_data,
            symbols=tuple(generator["symbols"]),
            sessions=holdout_sessions,
            seed=generator["seed"],
        )

        # Generated holdout history must reproduce every bar and eligibility row
        # already used to train the model; otherwise scoring is not comparable.
        for filename in ("bars.parquet", "eligibility.parquet"):
            training_frame = pl.read_parquet(training_data / filename).sort(
                ["session", "symbol"] if filename == "bars.parquet" else ["session"]
            )
            holdout_prefix = (
                pl.read_parquet(holdout_data / filename)
                .filter(pl.col("session") <= training_sessions[-1])
                .sort(["session", "symbol"] if filename == "bars.parquet" else ["session"])
            )
            if not training_frame.equals(holdout_prefix):
                raise ValueError(f"generated holdout {filename} differs from the training prefix")

        holdout_manifest_path = stage / "holdout-dataset-manifest.json"
        holdout_manifest_path.write_bytes(holdout_manifest)
        snapshot = make_holdout_snapshot_manifest(
            training_job,
            training_manifest,
            training_result,
            model_bundle,
            holdout_manifest,
        )
        snapshot_path = stage / "holdout-snapshot.json"
        snapshot_path.write_bytes(snapshot)
        report_bytes = evaluate_frozen_holdout(
            snapshot,
            training_job,
            training_manifest,
            training_result,
            model_bundle,
            holdout_manifest,
            holdout_data,
        )
        report = _load_json(report_bytes)
        if (
            report.get("signal_rows") != 66
            or report.get("holdout_start") != holdout_start.isoformat()
            or report.get("holdout_end") != holdout_end.isoformat()
            or report.get("evaluation_status") != "exploratory"
            or report.get("verification_status") != "unverified"
            or report.get("data_status") != "synthetic_only_not_market_evidence"
            or report.get("one_shot_guarantee") is not False
        ):
            raise ValueError("frozen synthetic holdout report failed required scope checks")
        report_path = stage / "holdout-report.json"
        report_path.write_bytes(report_bytes)
        _publish_directory(stage, destination)

    return {
        "output_directory": str(destination),
        "report": report,
        "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
    }


def create_holdout_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    """Bind immutable training and holdout inputs into a frozen snapshot manifest."""
    _validate_new_artifact_target(args.output)
    snapshot = make_holdout_snapshot_manifest(
        _read(args.training_job),
        _read(args.training_dataset_manifest),
        _read(args.training_result),
        _read(args.model_bundle),
        _read(args.holdout_dataset_manifest),
    )
    _write_new_artifact(args.output, snapshot)
    return {
        "snapshot_manifest": str(args.output),
        "snapshot_manifest_sha256": hashlib.sha256(snapshot).hexdigest(),
        "evaluation_status": "exploratory",
        "verification_status": "unverified",
        "one_shot_guarantee": False,
    }


def score_frozen_holdout(args: argparse.Namespace) -> dict[str, Any]:
    """Score a saved model against the explicitly bound holdout snapshot."""
    _validate_new_artifact_target(args.output)
    snapshot_manifest = _read(args.snapshot_manifest)
    report = evaluate_frozen_holdout(
        snapshot_manifest,
        _read(args.training_job),
        _read(args.training_dataset_manifest),
        _read(args.training_result),
        _read(args.model_bundle),
        _read(args.holdout_dataset_manifest),
        args.holdout_data_directory,
    )
    # Validate the returned payload before persisting it; the core scorer owns
    # the schema and rights validation for every supplied input.
    payload = _load_json(report)
    if (
        payload.get("evaluation_status") != "exploratory"
        or payload.get("verification_status") != "unverified"
        or payload.get("one_shot_guarantee") is not False
    ):
        raise ValueError("holdout report must remain explicitly exploratory and unverified")
    _write_new_artifact(args.output, report)
    return {
        "report": str(args.output),
        "report_sha256": hashlib.sha256(report).hexdigest(),
        "snapshot_manifest_sha256": hashlib.sha256(snapshot_manifest).hexdigest(),
        "evaluation_status": payload["evaluation_status"],
        "verification_status": payload["verification_status"],
        "one_shot_guarantee": payload["one_shot_guarantee"],
    }


def _write_new_artifact(path: Path, payload: bytes) -> None:
    _validate_new_artifact_target(path)
    descriptor, staged_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".staged"
    )
    staged_path = Path(staged_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # Same-directory hard-link publication is atomic and create-only: a
        # destination that appeared after preflight is never replaced.
        os.link(staged_path, path)
    finally:
        staged_path.unlink(missing_ok=True)


def _validate_new_artifact_target(path: Path) -> None:
    if not path.is_absolute() or not path.name or path.name in {".", ".."}:
        raise ValueError("output path must be absolute")
    parent = path.parent
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("output parent must be an existing, non-symlink directory")
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)


def _validate_search(
    report: dict[str, Any],
    candidates: Any,
    candidates_bytes: bytes,
    job: dict[str, Any],
    manifest_bytes: bytes,
    source_revision: str,
    training_job_sha256: str,
) -> None:
    if len(candidates_bytes) > 16 * 1024:
        raise ValueError("Candidate settings file must be at most 16 KiB.")
    normalized_candidates = [
        settings
        for _, settings in normalize_hyperparameter_candidates(
            candidates, job["model"]["type"]
        )
    ]
    manifest = json.loads(manifest_bytes)
    synthetic = job["dataset"]["provider"].casefold() == "synthetic"
    expected = {
        "format": (
            "quantlab-hyperparameter-search-synthetic-v2"
                if synthetic
                and "feature_availability"
                in job.get("output_schema", {}).get("required", [])
            else "quantlab-hyperparameter-search-synthetic-v1"
            if synthetic
            else "quantlab-hyperparameter-search-v2"
                if "feature_availability"
                in job.get("output_schema", {}).get("required", [])
            else "quantlab-hyperparameter-search-v1"
        ),
        "job_id": job["job_id"],
        "training_job_sha256": training_job_sha256,
        "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "input_files_sha256": manifest["files"],
        "seed": job["seed"],
        "source_revision": source_revision,
        "shared_core_version": version("quantlab-core"),
        "verification_status": "unverified",
    }
    if "feature_availability" in job.get("output_schema", {}).get("required", []):
        expected["feature_availability"] = _expected_feature_availability(manifest, job)
    if "eligibility_availability" in job.get("output_schema", {}).get("required", []):
        expected["eligibility_availability"] = _expected_eligibility_availability(manifest, job)
    elif "feature_availability" in report:
        raise ValueError(
            "Search report feature availability is undeclared by the training job schema."
        )
    if synthetic:
        expected["data_status"] = "synthetic_only_not_market_evidence"
        if "license_review" in report:
            raise ValueError("Synthetic search reports cannot include provider rights review.")
    else:
        review = manifest.get("license_review")
        report_review = report.get("license_review")
        if (
            not _has_complete_colab_rights_review(review)
            or not _has_complete_colab_rights_review(report_review)
            or report_review != review
        ):
            raise ValueError(
                "Search report requires rights_review_version=2 and affirmative provider rights."
            )
        expected["license_review"] = report_review
    if any(report.get(key) != value for key, value in expected.items()):
        raise ValueError("Search report provenance/status is invalid.")
    trials = report.get("trials")
    if (
        not isinstance(trials, list)
        or any(not isinstance(trial, dict) for trial in trials)
        or [trial.get("settings") for trial in trials] != normalized_candidates
    ):
        raise ValueError("Search report candidates do not match the uploaded settings.")
    best_mse = report.get("best_validation_mse")
    if (
        report.get("best_settings") not in normalized_candidates
        or isinstance(best_mse, bool)
        or not isinstance(best_mse, (int, float))
        or not math.isfinite(best_mse)
        or best_mse < 0
    ):
        raise ValueError("Search report selection or validation metric is invalid.")


def search(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _require_clean_source_revision(args.source_revision)
    job_bundle, dataset_manifest, job = _inputs(args)
    _require_colab_rights_review(job, dataset_manifest, "search")
    run_directory = args.run_directory
    required_outputs = {
        "model.qmodel",
        "training-result.json",
        "model-comparison.json",
        "dataset-manifest.json",
        "training-job.json",
        "source-revision.txt",
    }
    if not run_directory.is_dir() or not required_outputs <= {
        path.name for path in run_directory.iterdir()
    }:
        raise ValueError(
            "Run the training/export workflow for this job before hyperparameter search."
        )
    if (run_directory / "source-revision.txt").read_text() != source_revision + "\n":
        raise ValueError("Training outputs belong to a different source revision.")
    if _read(run_directory / "training-job.json") != job_bundle:
        raise ValueError("Training outputs belong to a different training job.")
    if _read(run_directory / "dataset-manifest.json") != dataset_manifest:
        raise ValueError("Training outputs belong to a different dataset manifest.")
    _validate_training_outputs(
        dataset_manifest,
        job,
        _read(run_directory / "model.qmodel"),
        _read(run_directory / "training-result.json"),
        _read(run_directory / "model-comparison.json"),
        source_revision,
    )
    candidates_bytes = _read(args.candidates)
    if len(candidates_bytes) > 16 * 1024:
        raise ValueError("Candidate settings file must be at most 16 KiB.")
    candidates = _load_json(candidates_bytes)
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 16:
        raise ValueError("Candidates must be a JSON array with 1 to 16 settings.")
    report_bytes = run_hyperparameter_search(
        job_bundle, dataset_manifest, args.data_directory, candidates
    )
    report = _load_json(report_bytes)
    if not isinstance(report, dict):
        raise ValueError("Search report must be a JSON object.")
    training_job_sha256 = hashlib.sha256(make_training_job_bundle(job)).hexdigest()
    report.update(
        training_job_sha256=training_job_sha256,
        source_revision=source_revision,
        shared_core_version=version("quantlab-core"),
    )
    _validate_search(
        report,
        candidates,
        candidates_bytes,
        job,
        dataset_manifest,
        source_revision,
        training_job_sha256,
    )
    report_bytes = (
        json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")
    search_path = run_directory / "hyperparameter-search.json"
    with search_path.open("xb") as output:
        output.write(report_bytes)
    return report


def synthetic_backtest(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _require_clean_source_revision(args.source_revision)
    seed = 20261011
    symbols = ("SPY", *(f"QL{index:03d}" for index in range(40)))
    start_date = date(2011, 1, 3)
    end_date = date(2024, 12, 31)
    initial_cash = 1_000_000.0
    max_weight = 0.20
    commission_bps = 1.0
    slippage_bps = 5.0
    participation_rate = 0.01
    sessions = xnys_sessions(start_date, end_date)
    bars = synthetic_daily_bars(symbols, sessions, seed=seed)
    bars = tuple(
        replace(
            bar,
            adjusted_open=bar.open,
            adjusted_high=bar.high,
            adjusted_low=bar.low,
            adjusted_close=bar.close,
        )
        if bar.symbol == "SPY"
        else bar
        for bar in bars
    )
    eligibility = {session: symbols for session in sessions}
    features = build_point_in_time_features(bars, eligibility, market_symbol="SPY")
    predictions = momentum_baseline_predictions(features.filter(pl.col("symbol") != "SPY"))
    first_session = features["session"].min()
    events = build_rebalance_events(predictions, first_session, sessions[-2], max_weight=max_weight)
    cost_model = TransactionCostModel(commission_bps, slippage_bps)
    backtest = run_historical_backtest(
        bars,
        events,
        initial_cash,
        cost_model,
        participation_rate=participation_rate,
    )
    performance = analyze_backtest(backtest, (bar for bar in bars if bar.symbol == "SPY"))
    bars_by_key = {(bar.symbol, bar.session): bar for bar in bars}
    # Keep the established baseline above intact; exercise the production optimizer
    # independently over the same generated bars and signal universe.
    optimizer_start = sessions[1260]
    optimizer_events = build_rebalance_events(
        predictions, optimizer_start, sessions[-2], max_weight=max_weight
    )
    predictions_by_session: dict[date, dict[str, dict[str, Any]]] = {}
    for row in predictions.select(
        "session",
        "symbol",
        "expected_absolute_return_5d",
        "expected_benchmark_return_5d",
        "expected_excess_return_5d",
    ).iter_rows(named=True):
        predictions_by_session.setdefault(row["session"], {})[row["symbol"]] = row
    optimized_count = 0

    def allocate(event, current_weights, signal_bars, equity):
        nonlocal optimized_count
        forecast = predictions_by_session.get(event.signal_session, {})
        selected = {
            symbol: row
            for symbol, row in forecast.items()
            if row["expected_absolute_return_5d"] > 0 or symbol in current_weights
        }
        if not selected or set(current_weights) - set(forecast):
            raise ValueError("synthetic optimizer lacks forecasts for selected or held symbols")
        expected = ExpectedReturns(
            event.signal_session,
            {symbol: row["expected_absolute_return_5d"] for symbol, row in selected.items()},
        )
        covariance = estimate_5d_covariance(bars, expected)
        symbols_for_optimizer = tuple(expected.values)
        constraints = PortfolioConstraints(
            signal_session=event.signal_session,
            current_weights={
                symbol: current_weights.get(symbol, 0.0) for symbol in symbols_for_optimizer
            },
            turnover_penalty=0.001,
            transaction_cost_model=cost_model,
            min_cash_weight=0.10,
            symbol_max_weights={symbol: 0.20 for symbol in symbols_for_optimizer},
            average_daily_dollar_volume=average_daily_dollar_volume(
                _synthetic_liquidity_window(
                    bars_by_key, symbols_for_optimizer, event.signal_session
                ),
                symbols_for_optimizer,
                event.signal_session,
            ),
            portfolio_equity=equity,
            participation_rate=participation_rate,
        )
        targets = optimize_portfolio(
            expected,
            covariance,
            risk_aversion=10.0,
            max_weight=0.20,
            constraints=constraints,
        )
        optimized_count += 1
        return replace(
            event,
            signals=tuple(
                SymbolSignal(
                    symbol,
                    row["expected_absolute_return_5d"],
                    row["expected_benchmark_return_5d"],
                    row["expected_excess_return_5d"],
                )
                for symbol, row in sorted(selected.items())
            ),
            weights=dict(targets.weights),
            cash_weight=targets.cash_weight,
            optimizer_diagnostics=OptimizerDiagnostics(
                expected_return_5d=targets.expected_return,
                expected_risk_5d=math.sqrt(max(0.0, targets.variance)),
                turnover_fraction=targets.turnover_fraction,
                estimated_cost_fraction=targets.estimated_cost_fraction,
            ),
        )

    optimized_backtest = run_historical_backtest(
        tuple(bar for bar in bars if bar.session >= optimizer_start),
        optimizer_events,
        initial_cash,
        cost_model,
        participation_rate=participation_rate,
        target_allocator=allocate,
    )
    optimized_rows = optimized_backtest.events
    evaluation_sessions = sessions[sessions.index(optimizer_start) :]
    invariant_count, fill_count, optimized_events_sha256 = _validate_optimizer_events(
        optimized_rows,
        optimized_count,
        optimized_backtest.final_ledger.entries,
        evaluation_sessions,
    )
    optimized_performance = analyze_backtest(
        optimized_backtest,
        (
            bar
            for bar in bars
            if bar.symbol == "SPY" and bar.session >= optimizer_start
        ),
    )
    report = {
        "format": "quantlab-synthetic-backtest-v2",
        "data_status": "synthetic_only_not_market_evidence",
        "source_revision": source_revision,
        "seed": seed,
        "input_bars_sha256": input_bars_sha256(bars),
        "parameters": {
            "symbols": list(symbols),
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "event_end": sessions[-2].isoformat(),
            "sessions": len(sessions),
            "bar_count": len(bars),
            "initial_cash": initial_cash,
            "max_weight": max_weight,
            "commission_bps": commission_bps,
            "slippage_bps": slippage_bps,
            "participation_rate": participation_rate,
            "strategy": "20-session momentum baseline with weekly rebalance",
        },
        "event_count": len(events),
        "strategy_metrics": asdict(performance.strategy),
        "benchmark_metrics": asdict(performance.benchmark),
        "benchmark_relative_return": performance.benchmark_relative_return,
        "tracking_error": performance.tracking_error,
        "information_ratio": performance.information_ratio,
        "optimizer_scenario": {
            "data_status": "synthetic_only_not_market_evidence",
            "evaluation_start_session": optimizer_start.isoformat(),
            "evaluation_end_session": sessions[-1].isoformat(),
            "covariance_history_start_session": sessions[0].isoformat(),
            "covariance_observations": 252,
            "covariance_horizon_sessions": 5,
            "simulated_session_count": len(optimized_backtest.daily),
            "parameters": {
                "max_weight": 0.20,
                "min_cash_weight": 0.10,
                "risk_aversion": 10.0,
                "turnover_penalty": 0.001,
                "commission_bps": commission_bps,
                "slippage_bps": slippage_bps,
                "participation_rate": participation_rate,
            },
            "optimizer_invocations": optimized_count,
            "optimized_signal_session_count": len(
                {event.signal_session for event in optimized_rows}
            ),
            "optimized_event_count": len(optimized_rows),
            "validated_invariant_count": invariant_count,
            "simulated_fill_count": fill_count,
            "input_bars_sha256": input_bars_sha256(bars),
            "event_outputs_sha256": optimized_events_sha256,
            "strategy_metrics": asdict(optimized_performance.strategy),
            "benchmark_metrics": asdict(optimized_performance.benchmark),
            "benchmark_relative_return": optimized_performance.benchmark_relative_return,
            "tracking_error": optimized_performance.tracking_error,
            "information_ratio": optimized_performance.information_ratio,
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, sort_keys=True, separators=(",", ":"), allow_nan=False)
        output.write("\n")
    print(f"Bars: {len(bars):,}; sessions: {len(sessions):,}; events: {len(events):,}")
    print(f"Synthetic-only report: {args.output}")
    print(f"Input SHA-256: {report['input_bars_sha256']}")
    optimizer_report = report["optimizer_scenario"]
    print(
        "Optimizer evaluation: "
        f"{optimizer_report['evaluation_start_session']}.."
        f"{optimizer_report['evaluation_end_session']}; "
        f"sessions={optimizer_report['simulated_session_count']:,}; "
        f"events={optimizer_report['optimized_event_count']:,}; "
        f"fills={optimizer_report['simulated_fill_count']:,}; "
        f"invariants={optimizer_report['validated_invariant_count']:,}; "
        f"event SHA-256={optimizer_report['event_outputs_sha256']}"
    )
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate-training")
    _add_job_inputs(validate)

    training = commands.add_parser("train")
    _add_job_inputs(training)
    training.add_argument("--data-directory", type=Path, required=True)
    training.add_argument("--output-root", type=Path, required=True)
    training.add_argument("--source-revision", required=True)

    archive_training = commands.add_parser("archive-training-output")
    archive_training.add_argument("--output-directory", type=Path, required=True)
    archive_training.add_argument("--archive-path", type=Path, required=True)
    archive_training.add_argument("--source-revision", required=True)
    archive_training.add_argument("--data-directory", type=Path)

    tuning = commands.add_parser("search")
    _add_job_inputs(tuning)
    tuning.add_argument("--data-directory", type=Path, required=True)
    tuning.add_argument("--run-directory", type=Path, required=True)
    tuning.add_argument("--source-revision", required=True)
    tuning.add_argument("--candidates", type=Path, required=True)

    backtest = commands.add_parser("synthetic-backtest")
    backtest.add_argument("--output", type=Path, required=True)
    backtest.add_argument("--source-revision", required=True)

    synthetic = commands.add_parser("synthetic-model-comparison")
    synthetic.add_argument("--output-directory", type=Path, required=True)
    synthetic.add_argument("--source-revision", required=True)

    synthetic_holdout_parser = commands.add_parser("synthetic-holdout")
    synthetic_holdout_parser.add_argument("--output-directory", type=Path, required=True)
    synthetic_holdout_parser.add_argument("--source-revision", required=True)

    holdout_manifest = commands.add_parser("create-holdout-snapshot")
    _add_holdout_artifact_inputs(holdout_manifest)
    holdout_manifest.add_argument("--output", type=Path, required=True)

    holdout_score = commands.add_parser("score-frozen-holdout")
    _add_holdout_artifact_inputs(holdout_score)
    holdout_score.add_argument("--snapshot-manifest", type=Path, required=True)
    holdout_score.add_argument("--holdout-data-directory", type=Path, required=True)
    holdout_score.add_argument("--output", type=Path, required=True)
    return parser


def _add_job_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--job-bundle", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)


def _add_holdout_artifact_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--training-job", type=Path, required=True)
    parser.add_argument("--training-dataset-manifest", type=Path, required=True)
    parser.add_argument("--training-result", type=Path, required=True)
    parser.add_argument("--model-bundle", type=Path, required=True)
    parser.add_argument("--holdout-dataset-manifest", type=Path, required=True)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {
        "validate-training": validate_training,
        "train": train,
        "archive-training-output": archive_training_output,
        "search": search,
        "synthetic-backtest": synthetic_backtest,
        "synthetic-model-comparison": synthetic_model_comparison,
        "synthetic-holdout": synthetic_holdout,
        "create-holdout-snapshot": create_holdout_snapshot,
        "score-frozen-holdout": score_frozen_holdout,
    }
    result = handlers[args.command](args)
    if args.command != "synthetic-backtest":
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
