#!/usr/bin/env python3
"""Verify one synthetic Ridge bundle through the local Mac API without paper trading."""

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
from urllib.request import Request, urlopen

from quantlab_core import (
    MAX_MODEL_BUNDLE_BYTES,
    ParquetMarketDataStore,
    infer_five_session_returns,
    load_model_bundle,
    synthetic_daily_bars,
    xnys_sessions,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-bundle", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    args = parser.parse_args()
    if not SOURCE_SHA.fullmatch(args.source_sha):
        parser.error("--source-sha must be a full lowercase Git SHA")
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This check must run on macOS ARM64.")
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
    ).stdout.strip()
    if dirty_sources:
        raise SystemExit(
            "Commit API, shared-core, verifier, and dependency sources before acceptance."
        )
    if args.model_bundle.is_symlink() or not args.model_bundle.is_file():
        raise ValueError("model bundle must be a regular non-symlink file")
    if args.model_bundle.stat().st_size > MAX_MODEL_BUNDLE_BYTES:
        raise ValueError("model bundle exceeds the size limit")
    bundle = args.model_bundle.read_bytes()
    model, metadata = load_model_bundle(bundle)
    job = metadata["training_job"]
    if (
        metadata.get("source_revision") != args.source_sha
        or metadata["model_type"] != "ridge"
        or job["dataset"]["provider"] != "synthetic"
        or job["model"]["type"] != "ridge"
    ):
        raise ValueError("bundle must be the synthetic Ridge model for --source-sha")
    signal_session = date(2024, 1, 2)
    market_symbol = job["strategy"]["market_symbol"]
    bundle_sha = hashlib.sha256(bundle).hexdigest()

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
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        process = _start_api(port, env)
        try:
            _wait_ready(process, base_url)
            imported = _request(
                base_url,
                "/api/models/import",
                body=bundle,
                content_type="application/octet-stream",
            )
            artifact_id = imported["artifact_id"]
            assert artifact_id == bundle_sha and imported["integrity_validated"] is True
            registered = _request(base_url, f"/api/models/{artifact_id}/register", body=b"")
            assert registered["artifact_id"] == artifact_id
            activated = _request(base_url, f"/api/models/{artifact_id}/activate", body=b"")
            assert activated["artifact_id"] == artifact_id
            sessions = xnys_sessions(date(2023, 1, 2), date(2024, 1, 3))
            bars = tuple(
                replace(
                    bar,
                    adjusted_open=bar.open,
                    adjusted_high=bar.high,
                    adjusted_low=bar.low,
                    adjusted_close=bar.close,
                    adjusted_volume=bar.volume,
                )
                for bar in synthetic_daily_bars({"QLSMOKE", "SPY"}, sessions, seed=2026)
            )
            with ParquetMarketDataStore(data_dir / "market-data" / "market.duckdb") as store:
                store.put(bars)
            history_start = xnys_sessions(
                signal_session - timedelta(days=365), signal_session
            )[-200]
            reference_bars = tuple(
                bar for bar in bars if history_start <= bar.session <= signal_session
            )
            reference_value = infer_five_session_returns(
                model, reference_bars, signal_session, ["QLSMOKE"], market_symbol
            ).row(0, named=True)["expected_absolute_return_5d"]
            assert math.isclose(reference_value, 0.05, rel_tol=0, abs_tol=1e-12)
            first_forecast = _forecast(base_url, artifact_id)
            first_value = _check_forecast(first_forecast, artifact_id, reference_value)
            assert _request(base_url, "/api/paper-trading/accounts") == []

            _stop(process)
            process = _start_api(port, env)
            _wait_ready(process, base_url)
            assert any(
                row["artifact_id"] == artifact_id for row in _request(base_url, "/api/models")
            )
            assert any(
                row["artifact_id"] == artifact_id
                for row in _request(base_url, "/api/models/active")
            )
            second_value = _check_forecast(
                _forecast(base_url, artifact_id), artifact_id, reference_value
            )
            assert second_value == first_value
            assert _request(base_url, "/api/paper-trading/accounts") == []
            with sqlite3.connect(data_dir / "quantlab.db") as db:
                assert db.execute("select count(*) from broker_order_intents").fetchone() == (0,)
                assert db.execute("select count(*) from simulated_accounts").fetchone() == (0,)
        finally:
            _stop(process)

    # The API has no forecast persistence endpoint/table; repeat inference after restart instead.
    print(
        "PASS: synthetic Ridge import/register/activate and forecast-only inference "
        f"APP_SOURCE_SHA={checkout_sha} BUNDLE_SOURCE_SHA={args.source_sha} "
        f"MODEL_SHA256={bundle_sha} "
        f"QLSMOKE_RETURN_5D={first_value:.12f} "
        f"REFERENCE_PARITY_ERROR={abs(first_value - reference_value):.12g} "
        "orders=0 targets=absent restart=stable"
    )


if __name__ == "__main__":
    main()
