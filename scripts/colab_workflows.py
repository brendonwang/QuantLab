#!/usr/bin/env python3
"""Run QuantLab Colab workflows in the locked uv interpreter."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import tempfile
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    TransactionCostModel,
    analyze_backtest,
    build_point_in_time_features,
    build_rebalance_events,
    input_bars_sha256,
    load_model_bundle,
    load_training_job_bundle,
    make_synthetic_training_dataset_manifest,
    make_training_job_bundle,
    momentum_baseline_predictions,
    run_historical_backtest,
    run_hyperparameter_search,
    run_training_job,
    run_walk_forward_comparison,
    synthetic_daily_bars,
    xnys_sessions,
)
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
ROOT = Path(__file__).resolve().parents[1]


def _read(path: Path) -> bytes:
    return path.read_bytes()


def _inputs(args: argparse.Namespace) -> tuple[bytes, bytes, dict[str, Any]]:
    job_bundle = _read(args.job_bundle)
    manifest = _read(args.dataset_manifest)
    return job_bundle, manifest, load_training_job_bundle(job_bundle)


def validate_training(args: argparse.Namespace) -> dict[str, Any]:
    _, _, job = _inputs(args)
    return job


def _validate_revision(revision: str) -> str:
    if not _SHA.fullmatch(revision):
        raise ValueError("source revision must be a full Git SHA")
    return revision


def _validate_training_outputs(
    dataset_manifest: bytes,
    job: dict[str, Any],
    model_bundle: bytes,
    result_json: bytes,
    comparison_json: bytes,
    source_revision: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    result = json.loads(result_json)
    comparison = json.loads(comparison_json)
    manifest = json.loads(dataset_manifest)
    manifest_sha256 = hashlib.sha256(dataset_manifest).hexdigest()
    input_files_sha256 = manifest["files"]
    required = set(job["output_schema"]["required"])
    if set(result) != required or result["job_id"] != job["job_id"]:
        raise ValueError("training result does not match the declared output schema/job")
    if (
        result["model_type"] != job["model"]["type"]
        or result["settings"] != job["model"]
        or result["dataset_manifest_sha256"] != manifest_sha256
        or result["model_bundle_sha256"] != hashlib.sha256(model_bundle).hexdigest()
        or result["input_files_sha256"] != input_files_sha256
        or isinstance(result["validation_mse"], bool)
        or not isinstance(result["validation_mse"], (int, float))
        or not math.isfinite(result["validation_mse"])
        or result["validation_mse"] < 0
    ):
        raise ValueError("training result failed provenance or metric validation")
    synthetic = manifest.get("provider") == "synthetic"
    expected_comparison_fields = {
        "format", "job_id", "dataset_manifest_sha256", "input_files_sha256", "report"
    }
    if synthetic:
        expected_comparison_fields.add("data_status")
    else:
        expected_comparison_fields.add("license_review")
    if (
        not isinstance(comparison, dict)
        or set(comparison) != expected_comparison_fields
        or comparison["format"] != (
            "quantlab-model-comparison-synthetic-v1"
            if synthetic
            else "quantlab-model-comparison-v2"
        )
        or comparison["job_id"] != job["job_id"]
        or comparison["dataset_manifest_sha256"] != manifest_sha256
        or comparison["input_files_sha256"] != input_files_sha256
        or (synthetic and comparison["data_status"] != "synthetic_only_not_market_evidence")
        or (
            not synthetic
            and (
                comparison["license_review"] != manifest.get("license_review")
                or comparison["license_review"].get("cloud_processing_allowed") is not True
            )
        )
        or not isinstance(comparison["report"], dict)
        or comparison["report"].get("verification_status") != "unverified"
    ):
        raise ValueError("model comparison failed provenance or verification-status validation")
    _, metadata = load_model_bundle(model_bundle)
    if (
        metadata["training_job"]["job_id"] != job["job_id"]
        or metadata["validation_mse"] != result["validation_mse"]
        or metadata.get("source_revision") != source_revision
    ):
        raise ValueError("exported model metadata does not match the training result")
    return result, comparison


def _publish_directory(stage: Path, destination: Path) -> None:
    if destination.exists():
        raise FileExistsError(destination)
    stage.rename(destination)


def train(args: argparse.Namespace) -> dict[str, Any]:
    job_bundle, dataset_manifest, job = _inputs(args)
    source_revision = _validate_revision(args.source_revision)
    output_root = args.output_root
    output_directory = output_root / job["job_id"]
    if output_directory.exists():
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
    output_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_root, prefix=job["job_id"] + "-") as temporary:
        staged = Path(temporary)
        (staged / "model.qmodel").write_bytes(model_bundle)
        (staged / "training-result.json").write_bytes(result_json)
        (staged / "model-comparison.json").write_bytes(comparison_json)
        (staged / "dataset-manifest.json").write_bytes(dataset_manifest)
        (staged / "source-revision.txt").write_text(source_revision + "\n")
        _publish_directory(staged, output_directory)
    return {"result": result, "comparison": comparison, "output_directory": str(output_directory)}


def synthetic_model_comparison(args: argparse.Namespace) -> dict[str, Any]:
    """Train and compare a fixed-seed Ridge model on generated-only data."""
    source_revision = _validate_revision(args.source_revision)
    actual_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()
    if actual_revision != source_revision:
        raise ValueError("source revision does not match the checked-out HEAD")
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
            sessions=sessions[:337],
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
                "format": "quantlab-training-result-v1",
                "required": [
                    "job_id", "model_type", "settings", "train_rows", "validation_rows",
                    "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256",
                    "input_files_sha256",
                ],
            },
        }
        job_bundle = make_training_job_bundle(job)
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


def _validate_search(
    report: dict[str, Any],
    candidates: Any,
    candidates_bytes: bytes,
    job: dict[str, Any],
    manifest_bytes: bytes,
) -> None:
    manifest = json.loads(manifest_bytes)
    expected = {
        "format": "quantlab-hyperparameter-search-v1",
        "job_id": job["job_id"],
        "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "input_files_sha256": manifest["files"],
        "license_review": manifest["license_review"],
        "seed": job["seed"],
        "verification_status": "unverified",
    }
    if any(report.get(key) != value for key, value in expected.items()):
        raise ValueError("Search report provenance/status is invalid.")
    trials = report.get("trials")
    if (
        not isinstance(trials, list)
        or any(not isinstance(trial, dict) for trial in trials)
        or [trial.get("settings") for trial in trials] != candidates
    ):
        raise ValueError("Search report candidates do not match the uploaded settings.")
    best_mse = report.get("best_validation_mse")
    if (
        not any(report.get("best_settings") == candidate for candidate in candidates)
        or isinstance(best_mse, bool)
        or not isinstance(best_mse, (int, float))
        or not math.isfinite(best_mse)
        or best_mse < 0
    ):
        raise ValueError("Search report selection or validation metric is invalid.")
    if len(candidates_bytes) > 16 * 1024:
        raise ValueError("Candidate settings file must be at most 16 KiB.")


def search(args: argparse.Namespace) -> dict[str, Any]:
    job_bundle, dataset_manifest, job = _inputs(args)
    source_revision = _validate_revision(args.source_revision)
    run_directory = args.run_directory
    required_outputs = {
        "model.qmodel",
        "training-result.json",
        "model-comparison.json",
        "dataset-manifest.json",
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
    candidates_bytes = _read(args.candidates)
    if len(candidates_bytes) > 16 * 1024:
        raise ValueError("Candidate settings file must be at most 16 KiB.")
    candidates = json.loads(candidates_bytes)
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 16:
        raise ValueError("Candidates must be a JSON array with 1 to 16 settings.")
    report_bytes = run_hyperparameter_search(
        job_bundle, dataset_manifest, args.data_directory, candidates
    )
    report = json.loads(report_bytes)
    if not isinstance(report, dict):
        raise ValueError("Search report must be a JSON object.")
    _validate_search(report, candidates, candidates_bytes, job, dataset_manifest)
    search_path = run_directory / "hyperparameter-search.json"
    with search_path.open("xb") as output:
        output.write(report_bytes)
    return report


def synthetic_backtest(args: argparse.Namespace) -> dict[str, Any]:
    source_revision = _validate_revision(args.source_revision)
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
    backtest = run_historical_backtest(
        bars,
        events,
        initial_cash,
        TransactionCostModel(commission_bps, slippage_bps),
        participation_rate=participation_rate,
    )
    performance = analyze_backtest(backtest, (bar for bar in bars if bar.symbol == "SPY"))
    report = {
        "format": "quantlab-synthetic-backtest-v1",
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
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, sort_keys=True, separators=(",", ":"), allow_nan=False)
        output.write("\n")
    print(f"Bars: {len(bars):,}; sessions: {len(sessions):,}; events: {len(events):,}")
    print(f"Synthetic-only report: {args.output}")
    print(f"Input SHA-256: {report['input_bars_sha256']}")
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
    return parser


def _add_job_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--job-bundle", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handlers = {
        "validate-training": validate_training,
        "train": train,
        "search": search,
        "synthetic-backtest": synthetic_backtest,
        "synthetic-model-comparison": synthetic_model_comparison,
    }
    result = handlers[args.command](args)
    if args.command != "synthetic-backtest":
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
