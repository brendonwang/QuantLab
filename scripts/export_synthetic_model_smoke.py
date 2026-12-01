#!/usr/bin/env python3
"""Export one explicitly synthetic Ridge bundle for cross-platform smoke checks."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

from colab_browser_smoke import (
    ROOT,
    _expected_synthetic_availability,
    _validate_synthetic_output_availability,
    checked_out_source_revision,
)

SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def export_smoke(source_revision: str, output_directory: Path) -> dict[str, object]:
    if not SHA.fullmatch(source_revision):
        raise ValueError("source revision must be a full lowercase Git SHA")
    actual_revision = checked_out_source_revision()
    if actual_revision != source_revision:
        raise ValueError("source revision does not match the checked-out HEAD")
    if not output_directory.is_absolute() or not re.fullmatch(
        r"[A-Za-z0-9._-]{1,128}", output_directory.name
    ) or output_directory.name in {".", ".."}:
        raise ValueError("output directory must be an absolute path with a simple name")
    if output_directory.exists() or output_directory.is_symlink():
        raise FileExistsError(output_directory)
    parent = output_directory.parent
    if not parent.is_dir() or parent.is_symlink():
        raise ValueError("output parent must be an existing, non-symlink directory")
    resolved_parent = parent.resolve()
    try:
        resolved_parent.relative_to(ROOT.resolve())
    except ValueError:
        pass
    else:
        raise ValueError("smoke artifacts must be written outside the source checkout")
    output_directory = resolved_parent / output_directory.name

    core_source = str(ROOT / "packages" / "quantlab_core" / "src")
    if core_source not in sys.path:
        sys.path.insert(0, core_source)
    from quantlab_core import (
        FEATURE_COLUMNS,
        load_model_bundle,
        make_synthetic_training_dataset_manifest,
        make_training_job_bundle,
        run_training_job,
        xnys_sessions,
    )
    from quantlab_core.training_job import SYNTHETIC_RETRIEVAL

    sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
    data_sessions = sessions[:338]
    training_temporary = tempfile.TemporaryDirectory(
        prefix=f".{output_directory.name}-inputs-", dir=parent
    )
    training_directory = Path(training_temporary.name)
    try:
        dataset_manifest = make_synthetic_training_dataset_manifest(
            training_directory,
            symbols=("SPY", "AAA", "BBB"),
            sessions=data_sessions,
            seed=42,
        )
        job_bundle = make_training_job_bundle(
            {
                "format": "quantlab-training-job-v1",
                "job_id": "quantlab-ridge-synthetic-smoke",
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
                "seed": 42,
                "model": {"type": "ridge", "alpha": 1.0},
                "output_schema": {
                    "format": "quantlab-training-result-v1",
                    "required": [
                        "job_id",
                        "model_type",
                        "settings",
                        "train_rows",
                        "validation_rows",
                        "validation_mse",
                        "model_bundle_sha256",
                        "dataset_manifest_sha256",
                        "input_files_sha256",
                    ],
                },
            }
        )
        bundle, training_result = run_training_job(
            job_bundle,
            dataset_manifest,
            training_directory,
            source_revision=source_revision,
        )
    finally:
        training_temporary.cleanup()

    _, metadata = load_model_bundle(bundle)
    job = metadata["training_job"]
    manifest = json.loads(dataset_manifest)
    expected_availability = _expected_synthetic_availability(manifest)
    result = json.loads(training_result)
    _validate_synthetic_output_availability(
        result, expected_availability, "synthetic training result"
    )
    bundle_sha256 = hashlib.sha256(bundle).hexdigest()
    if (
        result.get("job_id") != job["job_id"]
        or result.get("model_type") != "ridge"
        or result.get("model_bundle_sha256") != bundle_sha256
        or result.get("dataset_manifest_sha256") != job["dataset"]["manifest_sha256"]
        or result.get("input_files_sha256") != manifest["files"]
        or any(
            isinstance(result.get(key), bool)
            or not isinstance(result.get(key), int)
            or result[key] < 1
            for key in ("train_rows", "validation_rows")
        )
        or isinstance(result.get("validation_mse"), bool)
        or not isinstance(result.get("validation_mse"), (int, float))
        or not math.isfinite(result["validation_mse"])
        or result["validation_mse"] < 0
    ):
        raise ValueError("synthetic training result does not match the exported model")
    if (
        metadata.get("source_revision") != source_revision
        or job["dataset"]["provider"] != "synthetic"
        or job["model"]["type"] != "ridge"
    ):
        raise ValueError("exported smoke bundle does not match its declared source and fixture")
    receipt = {
        "format": "quantlab-synthetic-model-smoke-v1",
        "source_sha": source_revision,
        "model_type": "ridge",
        "target": job["target"]["name"],
        "synthetic_only": True,
        "performance_claim": False,
        "training_result_import": (
            "not attempted by exporter; synthetic import remains unverified; "
            "provider-backed import remains rights-gated"
        ),
        "synthetic_fixture_manifest_sha256": job["dataset"]["manifest_sha256"],
        "training_result_sha256": hashlib.sha256(training_result).hexdigest(),
        "model_bundle_sha256": bundle_sha256,
    }
    with tempfile.TemporaryDirectory(prefix=".quantlab-ridge-smoke-", dir=parent) as temporary:
        stage = Path(temporary) / output_directory.name
        stage.mkdir(mode=0o700)
        (stage / "model.qmodel").write_bytes(bundle)
        (stage / "training-result.json").write_bytes(training_result)
        (stage / "dataset-manifest.json").write_bytes(dataset_manifest)
        (stage / "smoke-result.json").write_text(
            json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        stage.rename(output_directory)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    if platform.system() != "Linux":
        raise SystemExit("This synthetic model export is restricted to Linux/Colab.")
    receipt = export_smoke(args.source_revision, args.output_directory)
    print(
        "COLAB_MODEL_SMOKE "
        f"SOURCE_SHA={receipt['source_sha']} "
        f"MODEL_SHA256={receipt['model_bundle_sha256']} "
        f"FIXTURE_SHA256={receipt['synthetic_fixture_manifest_sha256']} "
        "MODEL=ridge SYNTHETIC_ONLY=true PERFORMANCE_CLAIM=false"
    )


if __name__ == "__main__":
    main()
