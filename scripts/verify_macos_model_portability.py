#!/usr/bin/env python3
"""Verify a source-bound synthetic model through the local Mac API without paper trading."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from quantlab_core import (
    MAX_MODEL_BUNDLE_BYTES,
    ParquetMarketDataStore,
    infer_five_session_returns,
    load_model_bundle,
    verifiable_synthetic_daily_bars,
    xnys_sessions,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
MAX_TRAINING_ARTIFACT_BYTES = 64 * 1024
_LEGACY_UNKNOWN_AVAILABILITY = {
    "status": "unknown",
    "basis": "legacy_manifest_without_declaration",
}
_SYNTHETIC_AVAILABILITY = {
    "status": "unavailable",
    "basis": "synthetic_data_has_no_provider_availability",
}
# These checks target loopback only; environment proxies must not redirect them.
urlopen = build_opener(ProxyHandler({})).open


def _expected_synthetic_availability(manifest: dict[str, object]) -> dict[str, str]:
    if "availability" not in manifest:
        return _LEGACY_UNKNOWN_AVAILABILITY
    if manifest["availability"] != _SYNTHETIC_AVAILABILITY:
        raise ValueError("dataset manifest availability declaration is invalid")
    return _SYNTHETIC_AVAILABILITY


def _validate_synthetic_output_availability(
    payload: dict[str, object], expected: dict[str, str], label: str
) -> None:
    if "availability" not in payload:
        return
    availability = payload["availability"]
    if availability not in (_LEGACY_UNKNOWN_AVAILABILITY, _SYNTHETIC_AVAILABILITY):
        raise ValueError(f"{label} availability declaration is invalid")
    if availability != expected:
        raise ValueError(f"{label} availability declaration does not match the dataset manifest")


def _request(
    base_url: str, path: str, *, body: bytes | None = None, content_type: str = "application/json"
):
    request = Request(
        f"{base_url}{path}",
        data=body,
        headers={"Content-Type": content_type} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def _start_api(port: int, env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _wait_ready(process: subprocess.Popen[str], base_url: str) -> None:
    deadline = time.monotonic() + 20
    while True:
        if process.poll() is not None:
            raise RuntimeError(f"API server exited early:\n{process.stdout.read()}")
        try:
            assert _request(base_url, "/api/health")["status"] == "ok"
            return
        except (URLError, TimeoutError):
            if time.monotonic() >= deadline:
                raise RuntimeError("API server did not become healthy within 20 seconds")
            time.sleep(0.1)


def _stop(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _forecast(base_url: str, artifact_id: str) -> dict:
    return _request(
        base_url,
        f"/api/models/{artifact_id}/predict",
        body=json.dumps(
            {
                "as_of": "2024-01-02",
                "eligible_symbols": ["QLSMOKE"],
                "eligibility_source": "synthetic ARM64 portability fixture",
            }
        ).encode(),
    )


def _check_forecast(forecast: dict, artifact_id: str, expected_value: float) -> float:
    assert forecast["artifact_id"] == artifact_id
    assert forecast["forecast_only"] is True and forecast["orders_created"] is False
    assert "targets" not in forecast and "weights" not in forecast
    rows = [row for row in forecast["predictions"] if row["symbol"] == "QLSMOKE"]
    assert len(rows) == 1
    value = rows[0]["expected_absolute_return_5d"]
    assert math.isfinite(value) and math.isclose(value, expected_value, rel_tol=0, abs_tol=1e-12)
    return value


def _require_checkout_source_sha(source_sha: str, checkout_sha: str) -> None:
    if source_sha != checkout_sha:
        raise ValueError("--source-sha does not match checked-out HEAD")


def _require_bundle_source_sha(bundle_source_sha: str, app_source_sha: str) -> None:
    if bundle_source_sha != app_source_sha:
        raise ValueError("model bundle source SHA does not match the app source SHA")


def _synthetic_model_bundle_source_sha(metadata: dict) -> str:
    if not isinstance(metadata, dict):
        raise ValueError("bundle metadata must describe a source-bound synthetic model")
    source_revision = metadata.get("source_revision")
    job = metadata.get("training_job")
    model_type = metadata.get("model_type")
    if (
        not isinstance(job, dict)
        or not isinstance(job.get("dataset"), dict)
        or not isinstance(job.get("model"), dict)
        or not isinstance(source_revision, str)
        or not SOURCE_SHA.fullmatch(source_revision)
        or not isinstance(model_type, str)
        or model_type not in {"ridge", "lightgbm"}
        or model_type != job["model"].get("type")
        or job["dataset"].get("provider") != "synthetic"
    ):
        raise ValueError(
            "bundle must be a synthetic ridge or lightgbm model with matching types "
            "and a full lowercase source SHA"
        )
    return source_revision


def _packaged_source_sha(root: Path) -> str:
    if (root / ".git").exists():
        raise ValueError("--packaged-app must target an installed package without Git metadata")
    try:
        manifest = json.loads((root / "release-manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("installed release manifest is unavailable") from None
    if not isinstance(manifest, dict):
        raise ValueError("installed release manifest is unavailable")
    source_sha = manifest.get("source_commit")
    if not isinstance(source_sha, str) or not SOURCE_SHA.fullmatch(source_sha):
        raise ValueError("installed release manifest has no full source SHA")
    return source_sha


def _market_bars(signal_session: date, market_symbol: str):
    sessions = xnys_sessions(date(2023, 1, 2), date(2024, 1, 3))
    return tuple(
        replace(
            bar,
            adjusted_open=bar.open,
            adjusted_high=bar.high,
            adjusted_low=bar.low,
            adjusted_close=bar.close,
            adjusted_volume=bar.volume,
        )
        for bar in verifiable_synthetic_daily_bars(
            {"QLSMOKE", market_symbol}, sessions, seed=2026
        )
    )


def _seed_market_data(data_dir: Path, bars) -> None:
    if not data_dir.is_absolute():
        raise ValueError("--data-dir must be an absolute path")
    if data_dir.is_symlink() or (data_dir.exists() and not data_dir.is_dir()):
        raise ValueError("--data-dir must be a real directory")
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    market_data_dir = data_dir / "market-data"
    if market_data_dir.is_symlink() or (market_data_dir.exists() and not market_data_dir.is_dir()):
        raise ValueError("synthetic model acceptance requires a real market-data directory")
    market_data_dir.mkdir(mode=0o700, exist_ok=True)
    market_db = market_data_dir / "market.duckdb"
    parquet_snapshot = market_db.with_suffix(".parquet")
    if any(path.exists() or path.is_symlink() for path in (market_db, parquet_snapshot)):
        raise ValueError("synthetic model acceptance refuses to replace existing market data")
    with ParquetMarketDataStore(market_db) as store:
        store.put(bars)


def _reference_value(model, bars, signal_session: date, market_symbol: str) -> float:
    history_start = xnys_sessions(signal_session - timedelta(days=365), signal_session)[-200]
    reference_bars = tuple(bar for bar in bars if history_start <= bar.session <= signal_session)
    value = infer_five_session_returns(
        model, reference_bars, signal_session, ["QLSMOKE"], market_symbol
    ).row(0, named=True)["expected_absolute_return_5d"]
    if not math.isfinite(value):
        raise ValueError("synthetic model reference inference was not finite")
    return value


def _check_no_orders(base_url: str, data_dir: Path) -> None:
    assert _request(base_url, "/api/paper-trading/accounts") == []
    with sqlite3.connect(data_dir / "quantlab.db") as db:
        assert db.execute("select count(*) from broker_order_intents").fetchone() == (0,)
        assert db.execute("select count(*) from simulated_accounts").fetchone() == (0,)


def _local_base_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("--base-url must be a local HTTP URL")
    return value.rstrip("/")


def _check_training_result_linkage(
    result: object, bundle_sha: str, manifest_sha: str, source_revision: str
) -> None:
    if (
        not isinstance(result, dict)
        or result.get("artifact_id") != bundle_sha
        or result.get("dataset_manifest_sha256") != manifest_sha
        or result.get("source_revision") != source_revision
        or result.get("data_provider") != "synthetic"
        or result.get("rights_status") != "synthetic_only_not_market_evidence"
        or result.get("verification_status") != "unverified"
        or not isinstance(result.get("result_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", result["result_sha256"])
    ):
        raise ValueError("training result does not match the model bundle")


def _read_receipt(
    path: Path, bundle_sha: str, manifest_sha: str, source_revision: str
) -> tuple[str, float, dict]:
    _, receipt = _read_json_object(path, "model acceptance receipt")
    if (
        not isinstance(receipt, dict)
        or receipt.get("artifact_id") != bundle_sha
        or not isinstance(receipt.get("forecast"), (int, float))
        or isinstance(receipt.get("forecast"), bool)
        or not math.isfinite(receipt["forecast"])
    ):
        raise ValueError("model acceptance receipt does not match this bundle")
    training_result = receipt.get("training_result")
    _check_training_result_linkage(training_result, bundle_sha, manifest_sha, source_revision)
    return bundle_sha, float(receipt["forecast"]), training_result


def _write_receipt(path: Path, artifact_id: str, forecast: float, training_result: dict) -> None:
    if path.is_symlink():
        raise ValueError("model acceptance receipt must not be a symlink")
    try:
        with path.open("x", encoding="utf-8") as receipt_file:
            json.dump(
                {
                    "artifact_id": artifact_id,
                    "forecast": forecast,
                    "training_result": training_result,
                },
                receipt_file,
            )
    except FileExistsError:
        raise ValueError("model acceptance receipt already exists") from None


def _check_registered_model(base_url: str, artifact_id: str) -> None:
    assert any(row["artifact_id"] == artifact_id for row in _request(base_url, "/api/models"))
    assert any(
        row["artifact_id"] == artifact_id for row in _request(base_url, "/api/models/active")
    )


def _import_activate(base_url: str, bundle: bytes, bundle_sha: str) -> None:
    imported = _request(
        base_url,
        "/api/models/import",
        body=bundle,
        content_type="application/octet-stream",
    )
    assert imported["artifact_id"] == bundle_sha and imported["integrity_validated"] is True
    registered = _request(base_url, f"/api/models/{bundle_sha}/register", body=b"")
    assert registered["artifact_id"] == bundle_sha
    activated = _request(base_url, f"/api/models/{bundle_sha}/activate", body=b"")
    assert activated["artifact_id"] == bundle_sha


def _unique_json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _reject_json_constant(value: str):
    raise ValueError(f"invalid JSON constant: {value}")


def _read_json_object(path: Path, label: str) -> tuple[bytes, dict]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} must be a regular non-symlink file")
    if not 0 < path.stat().st_size <= MAX_TRAINING_ARTIFACT_BYTES:
        raise ValueError(f"{label} must be nonempty and at most 64 KiB")
    data = path.read_bytes()
    if not 0 < len(data) <= MAX_TRAINING_ARTIFACT_BYTES:
        raise ValueError(f"{label} must be nonempty and at most 64 KiB")
    try:
        value = json.loads(
            data,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise ValueError(f"{label} must be valid JSON without duplicate keys") from None
    if not isinstance(value, dict):
        raise ValueError(f"{label} must contain a JSON object")
    return data, value


def _read_matching_training_artifacts(
    training_result_path: Path,
    dataset_manifest_path: Path,
    bundle_sha: str,
    metadata: dict,
) -> tuple[bytes, bytes, str]:
    training_result_bytes, training_result = _read_json_object(
        training_result_path, "training result"
    )
    dataset_manifest_bytes, manifest = _read_json_object(
        dataset_manifest_path, "dataset manifest"
    )
    if manifest.get("provider") != "synthetic":
        raise ValueError("dataset manifest must be synthetic")
    try:
        canonical_manifest = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise ValueError("dataset manifest is invalid") from None
    manifest_sha = hashlib.sha256(canonical_manifest).hexdigest()
    job = metadata["training_job"]
    if manifest_sha != job["dataset"]["manifest_sha256"]:
        raise ValueError("dataset manifest does not match the model bundle")
    if (
        training_result.get("model_bundle_sha256") != bundle_sha
        or training_result.get("dataset_manifest_sha256") != manifest_sha
        or training_result.get("input_files_sha256") != manifest.get("files")
    ):
        raise ValueError("training result does not match the model bundle and dataset manifest")
    return training_result_bytes, dataset_manifest_bytes, manifest_sha


def _import_training_result(
    base_url: str,
    dataset_manifest: bytes,
    training_result: bytes,
    bundle_sha: str,
    manifest_sha: str,
    source_revision: str,
) -> dict:
    registered = _request(
        base_url, "/api/training-dataset-manifests", body=dataset_manifest
    )
    assert registered["sha256"] == manifest_sha
    assert registered["verification_status"] == "unverified"
    imported = _request(
        base_url, "/api/training-results/import", body=training_result
    )
    _check_training_result_linkage(imported, bundle_sha, manifest_sha, source_revision)
    return imported


def _check_training_result_persisted(base_url: str, expected: dict) -> None:
    records = _request(base_url, "/api/training-results")
    assert isinstance(records, list)
    matching = [
        record for record in records if record.get("artifact_id") == expected["artifact_id"]
    ]
    assert len(matching) == 1 and matching[0] == expected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-bundle", type=Path, required=True)
    parser.add_argument("--source-sha", required=True, help="full SHA of the app being checked")
    parser.add_argument(
        "--mode", choices=("full", "prepare-data", "import", "restart"), default="full"
    )
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--base-url")
    parser.add_argument("--receipt-file", type=Path)
    parser.add_argument("--training-result", type=Path)
    parser.add_argument("--dataset-manifest", type=Path)
    parser.add_argument(
        "--packaged-app",
        action="store_true",
        help="verify the source SHA from this installed package's release manifest",
    )
    args = parser.parse_args()
    if (args.training_result is None) != (args.dataset_manifest is None):
        parser.error("--training-result and --dataset-manifest must be supplied together")
    if not SOURCE_SHA.fullmatch(args.source_sha):
        parser.error("--source-sha must be a full lowercase Git SHA")
    if args.mode == "full":
        if args.data_dir or args.base_url or args.receipt_file:
            parser.error("--data-dir, --base-url, and --receipt-file require a non-full mode")
        if args.training_result is None:
            parser.error("--mode full requires --training-result and --dataset-manifest")
    else:
        if args.training_result is not None and args.mode != "import":
            parser.error("--training-result and --dataset-manifest require --mode full or import")
        if args.mode == "import" and args.training_result is None:
            parser.error("packaged import mode requires --training-result and --dataset-manifest")
        if args.data_dir is None:
            parser.error(f"--mode {args.mode} requires --data-dir")
    if args.mode in {"import", "restart"}:
        if not args.packaged_app or not args.base_url or not args.receipt_file:
            parser.error(
                "import and restart modes require --packaged-app, --base-url, and --receipt-file"
            )
    elif args.mode != "full" and (args.base_url or args.receipt_file):
        parser.error("prepare-data mode does not accept --base-url or --receipt-file")
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This check must run on macOS ARM64.")
    if args.packaged_app:
        checkout_sha = _packaged_source_sha(ROOT)
        if args.source_sha != checkout_sha:
            raise ValueError("--source-sha does not match installed release manifest")
    else:
        checkout_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
        if not SOURCE_SHA.fullmatch(checkout_sha):
            raise SystemExit("Could not resolve a full local Git source SHA.")
        _require_checkout_source_sha(args.source_sha, checkout_sha)
        dirty_sources = subprocess.run(
            [
                "git",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                "apps/api",
                "packages/quantlab_core",
                "scripts/verify_macos_model_portability.py",
                "tests/test_verify_macos_model_portability.py",
                "pyproject.toml",
                "uv.lock",
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        if dirty_sources.stdout.strip():
            raise SystemExit(
                "Commit API, shared-core, verifier, and dependency sources before acceptance."
            )
    if args.model_bundle.is_symlink() or not args.model_bundle.is_file():
        raise ValueError("model bundle must be a regular non-symlink file")
    if args.model_bundle.stat().st_size > MAX_MODEL_BUNDLE_BYTES:
        raise ValueError("model bundle exceeds the size limit")
    bundle = args.model_bundle.read_bytes()
    model, metadata = load_model_bundle(bundle)
    bundle_source_sha = _synthetic_model_bundle_source_sha(metadata)
    model_type = metadata["model_type"]
    _require_bundle_source_sha(bundle_source_sha, checkout_sha)
    job = metadata["training_job"]
    signal_session = date(2024, 1, 2)
    market_symbol = job["strategy"]["market_symbol"]
    bundle_sha = hashlib.sha256(bundle).hexdigest()
    training_result_bytes = dataset_manifest_bytes = None
    manifest_sha = job["dataset"]["manifest_sha256"]
    if args.training_result is not None:
        training_result_bytes, dataset_manifest_bytes, manifest_sha = (
            _read_matching_training_artifacts(
                args.training_result, args.dataset_manifest, bundle_sha, metadata
            )
        )
    bars = _market_bars(signal_session, market_symbol)
    reference_value = _reference_value(model, bars, signal_session, market_symbol)

    if args.mode == "prepare-data":
        _seed_market_data(args.data_dir, bars)
        print(
            "PASS: prepared synthetic-only packaged model data "
            f"APP_SOURCE_SHA={checkout_sha} BUNDLE_SHA256={bundle_sha}"
        )
        return

    if args.mode in {"import", "restart"}:
        base_url = _local_base_url(args.base_url)
        if args.data_dir.is_symlink() or not args.data_dir.is_dir():
            raise ValueError("--data-dir must be a real existing directory")
        if args.mode == "import":
            _import_activate(base_url, bundle, bundle_sha)
            _check_registered_model(base_url, bundle_sha)
            imported_training_result = _import_training_result(
                base_url,
                dataset_manifest_bytes,
                training_result_bytes,
                bundle_sha,
                manifest_sha,
                bundle_source_sha,
            )
        else:
            artifact_id, prior_value, imported_training_result = _read_receipt(
                args.receipt_file, bundle_sha, manifest_sha, bundle_source_sha
            )
            _check_registered_model(base_url, artifact_id)
            _check_training_result_persisted(base_url, imported_training_result)
        current_value = _check_forecast(
            _forecast(base_url, bundle_sha), bundle_sha, reference_value
        )
        if args.mode == "import":
            _write_receipt(args.receipt_file, bundle_sha, current_value, imported_training_result)
        else:
            assert current_value == prior_value
        _check_no_orders(base_url, args.data_dir)
        training_result_status = (
            "training_result_imported=true"
            if args.mode == "import"
            else "training_result_persisted_after_restart=true"
        )
        print(
            f"PASS: packaged synthetic {model_type} model "
            f"MODE={args.mode} APP_SOURCE_SHA={checkout_sha} BUNDLE_SOURCE_SHA={bundle_source_sha} "
            f"MODEL_SHA256={bundle_sha} QLSMOKE_RETURN_5D={current_value:.12f} "
            f"{training_result_status} orders=0 targets=absent"
        )
        return

    with tempfile.TemporaryDirectory(prefix="quantlab-model-arm64-") as temp_dir:
        data_dir = Path(temp_dir) / "data"
        data_dir.mkdir(mode=0o700)
        static_dir = Path(temp_dir) / "static"
        static_dir.mkdir(mode=0o700)
        (static_dir / "index.html").write_text("<html>QuantLab</html>", encoding="utf-8")
        env = os.environ.copy()
        for key in (
            "TIINGO_API_TOKEN",
            "ALPACA_PAPER_API_KEY",
            "ALPACA_PAPER_SECRET_KEY",
            "TIINGO_RIGHTS_REVIEW_JSON",
            "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
        ):
            env.pop(key, None)
        env["QUANTLAB_DATA_DIR"] = str(data_dir)
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT / "apps" / "api"), str(ROOT / "packages" / "quantlab_core" / "src")]
        )
        _seed_market_data(data_dir, bars)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        process = _start_api(port, env)
        try:
            _wait_ready(process, base_url)
            _import_activate(base_url, bundle, bundle_sha)
            imported_training_result = None
            if training_result_bytes is not None:
                imported_training_result = _import_training_result(
                    base_url,
                    dataset_manifest_bytes,
                    training_result_bytes,
                    bundle_sha,
                    manifest_sha,
                    bundle_source_sha,
                )
            first_value = _check_forecast(
                _forecast(base_url, bundle_sha), bundle_sha, reference_value
            )
            _check_no_orders(base_url, data_dir)

            _stop(process)
            process = _start_api(port, env)
            _wait_ready(process, base_url)
            _check_registered_model(base_url, bundle_sha)
            if imported_training_result is not None:
                _check_training_result_persisted(base_url, imported_training_result)
            second_value = _check_forecast(
                _forecast(base_url, bundle_sha), bundle_sha, reference_value
            )
            assert second_value == first_value
            _check_no_orders(base_url, data_dir)
        finally:
            _stop(process)

    # The API has no forecast persistence endpoint/table; repeat inference after restart instead.
    training_result_status = ""
    if training_result_bytes is not None:
        training_result_status = (
            f" TRAINING_RESULT_FILE_SHA256={hashlib.sha256(training_result_bytes).hexdigest()}"
            f" DATASET_MANIFEST_SHA256={manifest_sha}"
            " training_result_persisted_after_restart=true"
        )
    print(
        f"PASS: synthetic {model_type} import/register/activate and forecast-only inference "
        f"APP_SOURCE_SHA={checkout_sha} BUNDLE_SOURCE_SHA={bundle_source_sha} "
        f"MODEL_SHA256={bundle_sha} "
        f"QLSMOKE_RETURN_5D={first_value:.12f} "
        f"REFERENCE_PARITY_ERROR={abs(first_value - reference_value):.12g} "
        f"orders=0 targets=absent restart=stable{training_result_status}"
    )


if __name__ == "__main__":
    main()
