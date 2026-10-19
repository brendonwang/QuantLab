from __future__ import annotations

import json
import os
import platform
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import numpy as np
import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    MAX_MODEL_BUNDLE_BYTES,
    CovarianceEstimate,
    DailyOHLCV,
    ExpectedReturns,
    LightGBMRegressor,
    ParquetMarketDataStore,
    PortfolioConstraints,
    TransactionCostModel,
    five_session_forward_return,
    load_model_bundle,
    optimize_portfolio,
)

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--model-bundle", type=Path)
    parser.add_argument("--source-sha")
    args = parser.parse_args()
    if (args.model_bundle is None) != (args.source_sha is None):
        parser.error("--model-bundle and --source-sha must be supplied together")
    if args.source_sha is not None and not re.fullmatch(
        r"(?:[0-9a-f]{40}|[0-9a-f]{64})", args.source_sha
    ):
        parser.error("--source-sha must be a full lowercase Git SHA")

    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This check must run on macOS ARM64.")

    bundle = None
    if args.model_bundle is not None:
        if args.model_bundle.is_symlink() or not args.model_bundle.is_file():
            raise ValueError("model bundle must be a regular non-symlink file")
        if args.model_bundle.stat().st_size > MAX_MODEL_BUNDLE_BYTES:
            raise ValueError("model bundle exceeds the size limit")
        bundle = args.model_bundle.read_bytes()
        _, metadata = load_model_bundle(bundle)
        if metadata.get("source_revision") != args.source_sha:
            raise ValueError("model bundle source revision does not match --source-sha")

    prices = five_session_forward_return([100, 101, 102, 103, 104, 105, 106])
    assert len(prices) == 1 and round(float(prices[0]), 8) == round(106 / 101 - 1, 8)
    signal_session = date(2024, 1, 3)
    targets = optimize_portfolio(
        ExpectedReturns(signal_session, {"SPY": 0.1}),
        CovarianceEstimate(signal_session, ("SPY",), ((0.01,),)),
        risk_aversion=1,
    )
    assert abs(targets.weights["SPY"] - 0.2) < 1e-6 and abs(targets.cash_weight - 0.8) < 1e-6
    constrained_targets = optimize_portfolio(
        ExpectedReturns(signal_session, {"SPY": 0.1}),
        CovarianceEstimate(signal_session, ("SPY",), ((0.01,),)),
        risk_aversion=1,
        constraints=PortfolioConstraints(
            signal_session=signal_session,
            current_weights={"SPY": 0.1},
            turnover_penalty=0,
            transaction_cost_model=TransactionCostModel(10, 5),
            min_cash_weight=0.8,
            symbol_max_weights={"SPY": 0.15},
        ),
    )
    assert abs(constrained_targets.weights["SPY"] - 0.15) < 1e-6
    assert constrained_targets.cash_weight >= 0.85 - 1e-12
    assert abs(constrained_targets.turnover_fraction - 0.05) < 1e-6
    assert abs(constrained_targets.estimated_cost_fraction - 0.000075) < 1e-8

    with tempfile.TemporaryDirectory(prefix="quantlab-arm64-") as data_dir:
        features = pl.DataFrame(
            [[float(row + column) for column in range(len(FEATURE_COLUMNS))] for row in range(30)],
            schema=FEATURE_COLUMNS,
            orient="row",
        )
        model = LightGBMRegressor().fit(features, np.linspace(-0.08, 0.01, features.height))
        model_path = Path(data_dir) / "portable-model.txt"
        model.save(model_path)
        loaded = LightGBMRegressor.load(model_path)
        np.testing.assert_allclose(
            loaded.predict(features), model.predict(features), rtol=0, atol=1e-12
        )

        static_dir = Path(data_dir) / "static"
        static_dir.mkdir()
        (static_dir / "index.html").write_text("<html><title>QuantLab</title></html>")
        db_path = Path(data_dir) / "compatibility.sqlite3"
        with sqlite3.connect(db_path) as db:
            db.execute("create table check_value (value integer not null)")
            db.execute("insert into check_value values (42)")
        with sqlite3.connect(db_path) as db:
            assert db.execute("select value from check_value").fetchone() == (42,)
            assert db.execute("pragma integrity_check").fetchone() == ("ok",)

        market_db = Path(data_dir) / "market-data" / "market.duckdb"
        bars = (
            DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "fixture", "test"),
            DailyOHLCV("SPY", date(2024, 1, 3), 101, 103, 100, 102, 60, "fixture", "test"),
        )
        with ParquetMarketDataStore(market_db) as store:
            store.put(bars)
            assert store.get_daily("SPY", bars[0].session, bars[-1].session) == bars
        assert market_db.with_suffix(".parquet").is_file()

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env["QUANTLAB_DATA_DIR"] = data_dir
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT / "apps" / "api"), str(ROOT / "packages" / "quantlab_core" / "src")]
        )
        Path(data_dir).chmod(0o755)
        process = subprocess.Popen(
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
        base_url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 15
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"API server exited early:\n{process.stdout.read()}")
                try:
                    with urlopen(f"{base_url}/api/health", timeout=1) as response:
                        assert response.status == 200
                        break
                except (URLError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("API server did not become healthy within 15 seconds.")
                    time.sleep(0.1)

            root_mode = Path(data_dir).stat().st_mode & 0o777
            config_mode = (Path(data_dir) / "config").stat().st_mode & 0o777
            assert root_mode == 0o700, f"data root mode is {root_mode:o}"
            assert config_mode == 0o700, f"config directory mode is {config_mode:o}"

            with urlopen(f"{base_url}/", timeout=3) as response:
                assert "QuantLab" in response.read().decode()

            with urlopen(f"{base_url}/api/market-data/search?q=SP", timeout=3) as response:
                assert json.load(response) == [
                    {
                        "symbol": "SPY",
                        "first_session": "2024-01-02",
                        "last_session": "2024-01-03",
                        "bar_count": 2,
                    }
                ]

            request = Request(
                f"{base_url}/api/strategies",
                data=json.dumps({"name": "ARM64 smoke"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=3) as response:
                assert response.status == 201
                created = json.load(response)
            with urlopen(f"{base_url}/api/strategies", timeout=3) as response:
                assert json.load(response)[0]["id"] == created["id"]

            if args.model_bundle is not None:
                request = Request(
                    f"{base_url}/api/models/import",
                    data=bundle,
                    headers={"Content-Type": "application/octet-stream"},
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    assert response.status == 201
                    artifact_id = json.load(response)["artifact_id"]
                request = Request(
                    f"{base_url}/api/models/{artifact_id}/register",
                    data=b"",
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    assert response.status == 201

                request = Request(
                    f"{base_url}/api/market-data/demo?symbol=QLSMOKE&start=2024-01-02&end=2024-01-02",
                    data=b"",
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    demo = json.load(response)
                    assert demo["symbol"] == "QLSMOKE" and demo["provider"] == "synthetic"
                request = Request(
                    f"{base_url}/api/models/{artifact_id}/predict",
                    data=json.dumps(
                        {
                            "as_of": "2024-01-02",
                            "eligible_symbols": ["QLSMOKE"],
                            "eligibility_source": "synthetic ARM64 verifier",
                        }
                    ).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    forecast = json.load(response)
                assert any(
                    prediction["symbol"] == "QLSMOKE"
                    for prediction in forecast["predictions"]
                )
                assert forecast["orders_created"] is False
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    print(
        "PASS: optimizer, model load/inference, shared core, SQLite, DuckDB/Parquet, "
        "stored-market search, API startup, persistence, and shutdown"
    )


if __name__ == "__main__":
    main()
