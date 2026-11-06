from __future__ import annotations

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
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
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
SOURCE_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_API_SERVER_STARTUP = """\
import sys
import app.credentials as credentials

credentials._keychain_read = lambda _name: None

import uvicorn

uvicorn.run("app.main:app", host="127.0.0.1", port=int(sys.argv[1]))
"""


def _require_checkout_source_sha(source_sha: str, checkout_sha: str) -> None:
    if source_sha != checkout_sha:
        raise ValueError("--source-sha does not match checked-out HEAD")


def _bundle_source_sha(metadata: dict, expected_source_sha: str | None = None) -> str:
    source_sha = metadata.get("source_revision")
    if not isinstance(source_sha, str) or not SOURCE_SHA.fullmatch(source_sha):
        raise ValueError("model bundle source revision must be a full lowercase Git SHA")
    if expected_source_sha is not None and source_sha != expected_source_sha:
        raise ValueError("model bundle source revision does not match checked-out HEAD")
    return source_sha


def _synthetic_model_bundle(source_revision: str) -> bytes:
    from colab_browser_smoke import synthetic_model_bundle

    return synthetic_model_bundle(source_revision)


def _start_api_process(port: int, env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            _API_SERVER_STARTUP,
            str(port),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _stop_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _raise_api_health_timeout(
    process: subprocess.Popen[str], message: str, last_health_error: str
) -> None:
    _stop_process(process)
    output = process.stdout.read() if process.stdout is not None else ""
    raise RuntimeError(
        f"{message}\n"
        f"Last health check error: {last_health_error}\n"
        f"API server output:\n{output.rstrip()}"
    )


def _wait_for_api_recovery(
    process: subprocess.Popen[str],
    base_url: str,
    stage: str,
    timeout_message: str | None = None,
) -> None:
    deadline = time.monotonic() + 15
    last_health_error = "no health response"
    while True:
        if process.poll() is not None:
            raise RuntimeError(f"API server exited during {stage}:\n{process.stdout.read()}")
        try:
            with urlopen(f"{base_url}/api/health", timeout=1) as response:
                assert response.status == 200
                return
        except (URLError, TimeoutError) as error:
            last_health_error = (
                f"HTTP {error.code} {error.reason}"
                if isinstance(error, HTTPError)
                else f"{type(error).__name__}: {error}"
            )
            if isinstance(error, HTTPError):
                error.close()
            if time.monotonic() >= deadline:
                _raise_api_health_timeout(
                    process,
                    timeout_message or f"API server did not recover during {stage}.",
                    last_health_error,
                )
            time.sleep(0.1)


def _restart_api(
    process: subprocess.Popen[str], stage: str, base_url: str, port: int, env: dict[str, str]
) -> subprocess.Popen[str]:
    _stop_process(process)
    restarted = _start_api_process(port, env)
    try:
        _wait_for_api_recovery(restarted, base_url, stage)
    except BaseException:
        _stop_process(restarted)
        raise
    return restarted


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--model-bundle", type=Path, help="optional model bundle; requires --source-sha"
    )
    parser.add_argument(
        "--source-sha",
        help="full checkout SHA; without --model-bundle, build a synthetic model bound to it",
    )
    args = parser.parse_args()
    if args.model_bundle is not None and args.source_sha is None:
        parser.error("--model-bundle requires --source-sha")
    if args.source_sha is not None and not SOURCE_SHA.fullmatch(args.source_sha):
        parser.error("--source-sha must be a full lowercase Git SHA")

    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This check must run on macOS ARM64.")

    bundle = None
    bundle_source_sha = None
    if args.source_sha is not None:
        checkout_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
        _require_checkout_source_sha(args.source_sha, checkout_sha)
        if args.model_bundle is None:
            bundle = _synthetic_model_bundle(args.source_sha)
        else:
            if args.model_bundle.is_symlink() or not args.model_bundle.is_file():
                raise ValueError("model bundle must be a regular non-symlink file")
            if args.model_bundle.stat().st_size > MAX_MODEL_BUNDLE_BYTES:
                raise ValueError("model bundle exceeds the size limit")
            bundle = args.model_bundle.read_bytes()
        _, metadata = load_model_bundle(bundle)
        bundle_source_sha = _bundle_source_sha(
            metadata, expected_source_sha=checkout_sha if args.model_bundle is None else None
        )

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
            DailyOHLCV(
                "QLARM64",
                date(2024, 1, 2),
                100,
                102,
                99,
                101,
                100_000,
                "synthetic",
                "verifier",
                corporate_actions_status="verified",
            ),
            DailyOHLCV(
                "QLARM64",
                date(2024, 1, 3),
                110,
                121,
                109,
                120,
                100_000,
                "synthetic",
                "verifier",
                corporate_actions_status="verified",
            ),
        )
        with ParquetMarketDataStore(market_db) as store:
            store.put(bars)
            assert store.get_daily("QLARM64", bars[0].session, bars[1].session) == bars
        assert market_db.with_suffix(".parquet").is_file()

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        for key in (
            "TIINGO_API_TOKEN",
            "ALPACA_PAPER_API_KEY",
            "ALPACA_PAPER_SECRET_KEY",
            "TIINGO_RIGHTS_REVIEW_JSON",
            "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
        ):
            env.pop(key, None)
        env["QUANTLAB_DATA_DIR"] = data_dir
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT / "apps" / "api"), str(ROOT / "packages" / "quantlab_core" / "src")]
        )
        Path(data_dir).chmod(0o755)
        process = _start_api_process(port, env)
        base_url = f"http://127.0.0.1:{port}"

        try:
            _wait_for_api_recovery(
                process,
                base_url,
                "startup",
                timeout_message="API server did not become healthy within 15 seconds.",
            )

            root_mode = Path(data_dir).stat().st_mode & 0o777
            config_mode = (Path(data_dir) / "config").stat().st_mode & 0o777
            assert root_mode == 0o700, f"data root mode is {root_mode:o}"
            assert config_mode == 0o700, f"config directory mode is {config_mode:o}"

            with urlopen(f"{base_url}/", timeout=3) as response:
                assert "QuantLab" in response.read().decode()

            with urlopen(f"{base_url}/api/market-data/search?q=QLA", timeout=3) as response:
                assert json.load(response) == [
                    {
                        "symbol": "QLARM64",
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

            with urlopen(
                f"{base_url}/api/market-data/QLARM64?start=2024-01-02&end=2024-01-03"
            ) as response:
                synthetic_bars = json.load(response)
            assert [bar["session"] for bar in synthetic_bars] == ["2024-01-02", "2024-01-03"]
            execution_bar = synthetic_bars[-1]

            request = Request(
                f"{base_url}/api/paper-trading/accounts",
                data=json.dumps({"initial_cash_usd": 10000.0}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                account = json.load(response)
            assert account["mode"] == "local_simulated"
            account_id = account["id"]
            account_url = f"{base_url}/api/paper-trading/accounts/{account_id}"
            stop_url = f"{account_url}/emergency-stop"
            with urlopen(Request(stop_url, data=b"", method="POST"), timeout=5) as response:
                assert not json.load(response)["failures"]

            def stopped_order(order_id: str) -> None:
                payload = {
                    "client_order_id": order_id,
                    "symbol": "QLARM64",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": "2024-01-02",
                }
                request = Request(
                    f"{account_url}/orders",
                    data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    urlopen(request, timeout=5)
                except HTTPError as error:
                    assert error.code == 409
                else:
                    raise AssertionError("emergency stop accepted a local simulated order")

            stopped_order("arm64-stop-before-restart")
            with urlopen(account_url, timeout=5) as response:
                first_detail = json.load(response)
            assert (
                next(
                    o
                    for o in first_detail["orders"]
                    if o["client_order_id"] == "arm64-stop-before-restart"
                )["rejection_reason"]
                == "emergency_stop"
            )

            process = _restart_api(process, "restart", base_url, port, env)

            with urlopen(account_url, timeout=5) as response:
                restarted_detail = json.load(response)
            assert restarted_detail["emergency_stop"]
            assert any(
                o["client_order_id"] == "arm64-stop-before-restart"
                and o["rejection_reason"] == "emergency_stop"
                for o in restarted_detail["orders"]
            )
            stopped_order("arm64-stop-after-restart")
            with urlopen(account_url, timeout=5) as response:
                restarted_detail = json.load(response)
            assert {
                o["client_order_id"]
                for o in restarted_detail["orders"]
                if o["rejection_reason"] == "emergency_stop"
            } >= {"arm64-stop-before-restart", "arm64-stop-after-restart"}
            with urlopen(Request(stop_url, data=b"", method="DELETE"), timeout=5) as response:
                assert json.load(response)["emergency_stop"] is False

            accepted_payload = {
                "client_order_id": "arm64-accepted-next-session",
                "symbol": "QLARM64",
                "side": "buy",
                "quantity": 1.0,
                "signal_session": "2024-01-02",
            }
            request = Request(
                f"{account_url}/orders",
                data=json.dumps(accepted_payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                accepted = json.load(response)
            assert accepted["status"] == "accepted" and accepted["eligible_session"] == "2024-01-03"
            with urlopen(
                Request(f"{account_url}/process", data=b"", method="POST"), timeout=10
            ) as response:
                filled_detail = json.load(response)
            filled = next(
                o
                for o in filled_detail["orders"]
                if o["client_order_id"] == accepted_payload["client_order_id"]
            )
            fill_price = filled["average_fill_price_usd"]
            assert filled["status"] == "filled"
            assert math.isfinite(fill_price) and math.isclose(
                fill_price, execution_bar["open"], rel_tol=0, abs_tol=1e-9
            )
            position = next(
                p for p in filled_detail["account"]["positions"] if p["symbol"] == "QLARM64"
            )
            cash = filled_detail["account"]["cash_usd"]
            equity = filled_detail["account"]["equity_usd"]
            market_value = position["market_value_usd"]
            assert math.isfinite(position["quantity"]) and math.isclose(
                position["quantity"], 1.0, rel_tol=0, abs_tol=1e-9
            )
            assert math.isfinite(market_value) and math.isclose(
                market_value, execution_bar["close"], rel_tol=0, abs_tol=1e-9
            )
            assert math.isfinite(cash) and math.isclose(
                cash, 10000.0 - execution_bar["open"], rel_tol=0, abs_tol=1e-9
            )
            assert math.isfinite(equity) and math.isclose(
                equity, cash + execution_bar["close"], rel_tol=0, abs_tol=1e-9
            )
            assert filled_detail["data_session"] == "2024-01-03"
            assert filled_detail["execution_assumptions"]["commission_bps"] == 0
            assert filled_detail["execution_assumptions"]["slippage_bps"] == 0

            process = _restart_api(process, "final restart", base_url, port, env)
            with urlopen(account_url, timeout=5) as response:
                persisted_detail = json.load(response)
            assert not persisted_detail["emergency_stop"]
            assert persisted_detail["account"]["mode"] == "local_simulated"
            assert persisted_detail["account"] == filled_detail["account"]
            assert persisted_detail["orders"] == filled_detail["orders"]
            assert persisted_detail["data_session"] == "2024-01-03"
            assert persisted_detail["execution_assumptions"]["commission_bps"] == 0
            assert persisted_detail["execution_assumptions"]["slippage_bps"] == 0
            print(
                "PASS: local paper lifecycle "
                f"fixture=QLARM64 account={account_id} "
                "rejected=arm64-stop-before-restart,arm64-stop-after-restart "
                f"accepted={accepted_payload['client_order_id']} "
                f"signal={accepted['signal_session']} eligible={accepted['eligible_session']} "
                f"data={persisted_detail['data_session']} raw_open_fill={fill_price:.6f} "
                f"position_mark={market_value:.6f} cash={cash:.6f} equity={equity:.6f}"
            )

            if bundle is not None:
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
                    f"{base_url}/api/market-data/demo?symbol=QLSMOKE&start=2025-01-02&end=2025-01-02",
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
                            "as_of": "2025-01-02",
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
                    prediction["symbol"] == "QLSMOKE" for prediction in forecast["predictions"]
                )
                assert forecast["orders_created"] is False
        finally:
            _stop_process(process)

    print(
        "PASS: optimizer, model load/inference, shared core, SQLite, DuckDB/Parquet, "
        "stored-market search, API startup, persistence, and shutdown"
        + (
            f" APP_SOURCE_SHA={args.source_sha} BUNDLE_SOURCE_SHA={bundle_source_sha}"
            if bundle_source_sha is not None
            else ""
        )
    )


if __name__ == "__main__":
    main()
