from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import signal as process_signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import date, timedelta
from math import isclose, isfinite, sqrt
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = 8765
BASE_URL = f"http://{HOST}:{PORT}"
MODEL_BUNDLE_IMPORT_STATUS = (
    "Model bundle imported. Content integrity validated; provenance unverified."
)
SMOKE_HOLDOUT_START = date(2023, 1, 20)
SMOKE_HOLDOUT_END = date(2024, 12, 31)
SMOKE_BACKTEST_START = date(2024, 1, 2)
SMOKE_BACKTEST_END = date(2024, 2, 2)
VERTICAL_MODEL_SOURCE_SHA = "1e355441ee2f9c2c32a79dcd1dc3709234bcccbf"
VERTICAL_MODEL_BUNDLE_SHA256 = "41a1321b961eaf0134b9d0f56ca79949a7f0f656c067c4ce035e49c23a8df43f"
T061_NATIVE_EXPORT_SHA256 = "cb55c4b19eae00a31ec1078ca54dcee476e661e3ad0770983d5d9d272fb684fd"
SOURCE_BOUND_ARCHIVE_MAX_BYTES = 128 * 1024 * 1024
_MODEL_BUNDLE_FORMATS = ("quantlab-model-bundle-v1", "quantlab-model-bundle-v2")
_LEGACY_UNKNOWN_AVAILABILITY = {
    "status": "unknown",
    "basis": "legacy_manifest_without_declaration",
}
_SYNTHETIC_AVAILABILITY = {
    "status": "unavailable",
    "basis": "synthetic_data_has_no_provider_availability",
}
VERTICAL_MODEL_HOLDOUT_START = date(2023, 5, 9)
VERTICAL_MODEL_HOLDOUT_END = date(2023, 6, 26)
T048_BACKTEST_START = date(2020, 1, 2)
T048_BACKTEST_END = date(2023, 12, 29)
T048_FAILED_BACKTEST_START = date(2016, 1, 4)
T048_FAILED_BACKTEST_END = date(2016, 1, 8)
T048_SAFE_FAILURE = (
    "Add point-in-time eligibility snapshots for the run and required lookback sessions, "
    "then retry."
)
_PACKAGED_CREDENTIAL_ENV = (
    "TIINGO_API_TOKEN",
    "TIINGO_RIGHTS_REVIEW_JSON",
    "ALPACA_PAPER_API_KEY",
    "ALPACA_PAPER_SECRET_KEY",
    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
    "QUANTLAB_GITHUB_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
)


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
        if expected == _LEGACY_UNKNOWN_AVAILABILITY:
            return
        raise ValueError(f"{label} availability declaration is required")
    availability = payload["availability"]
    if availability not in (_LEGACY_UNKNOWN_AVAILABILITY, _SYNTHETIC_AVAILABILITY):
        raise ValueError(f"{label} availability declaration is invalid")
    if availability != expected:
        raise ValueError(f"{label} availability declaration does not match the dataset manifest")


def response_matches(response, path: str, method: str) -> bool:
    return urlsplit(response.url).path == path and response.request.method == method


def _backtest_source_history_request(
    start: date, end: date, strategy_config: object
) -> tuple[tuple[str, ...], date, date]:
    from quantlab_core import (
        next_xnys_session,
        previous_xnys_session,
        weekly_rebalance_sessions,
        xnys_sessions,
    )

    raw_membership = (
        strategy_config.get("eligible_symbols_by_session")
        if isinstance(strategy_config, dict)
        else None
    )
    if not isinstance(raw_membership, dict):
        raise RuntimeError("Persisted model strategy eligibility map is invalid.")
    sessions = xnys_sessions(start, end)
    if not sessions:
        raise RuntimeError("Synthetic model backtest range has no XNYS sessions.")
    previous_session = previous_xnys_session(start)
    warmup_sessions = xnys_sessions(
        previous_session - timedelta(days=365), start - timedelta(days=1)
    )[-200:]
    if not warmup_sessions:
        raise RuntimeError("Synthetic model feature warmup sessions are unavailable.")
    feature_sessions = (*warmup_sessions, *sessions)
    source_symbols = {"SPY"}
    for session in feature_sessions:
        symbols = raw_membership.get(session.isoformat())
        if (
            not isinstance(symbols, list)
            or not symbols
            or any(not isinstance(symbol, str) for symbol in symbols)
            or len(symbols) != len(set(symbols))
        ):
            raise RuntimeError("Persisted model strategy eligibility is incomplete.")
        source_symbols.update(symbols)
    needs_optimizer_history = (
        strategy_config.get("allocation_method") == "mean_variance"
        and bool(weekly_rebalance_sessions(start, end))
    )
    history_start = date(start.year - 7, 1, 1) if needs_optimizer_history else min(feature_sessions)
    return tuple(sorted(source_symbols)), history_start, next_xnys_session(end)


def fail_first_backtest_result_read(
    route, result_reads: dict[str, int], *, fallback: bool = False
) -> None:
    result_reads["count"] += 1
    if result_reads["count"] == 1:
        route.fulfill(
            status=503,
            content_type="application/json",
            body='{"detail":"Temporary result read failure."}',
        )
    else:
        (route.fallback if fallback else route.continue_)()


def wait_for_main_heading(page, expected: str) -> None:
    page.wait_for_function(
        "expected => document.querySelector('#main-content')?.textContent?.trim() === expected",
        arg=expected,
        timeout=10000,
    )


def _model_backtest_config(strategy: dict) -> dict:
    # Browser JSON drops integral decimals. The backtest hashes normalized floats.
    config = dict(strategy["config"])
    for key in ("threshold", "risk_aversion", "turnover_penalty"):
        config[key] = float(config[key])
    return config


def exercise_strategy_ui_lifecycle(page, strategy: dict) -> dict:
    strategy_id = strategy["id"]
    strategy_name = strategy["name"]
    initial_version = strategy["version"]
    strategy_list = page.get_by_role("region", name="Strategies list")
    strategy_row = strategy_list.get_by_role("listitem").filter(
        has_text=re.compile(rf"v\d+ · #{strategy_id}(?!\d)")
    )
    strategy_row.get_by_text(strategy_name, exact=True).wait_for(timeout=30000)

    persisted_response = page.request.get(f"{BASE_URL}/api/strategies/{strategy_id}", timeout=30000)
    persisted_created = persisted_response.json()
    if (
        persisted_response.status != 200
        or persisted_created.get("id") != strategy_id
        or persisted_created.get("version") != initial_version
        or persisted_created.get("config") != strategy.get("config")
    ):
        raise RuntimeError("Created strategy was not persisted by the Strategies UI.")

    edited_config = dict(strategy["config"])
    eligibility_source = edited_config.get("eligibility_source")
    if not isinstance(eligibility_source, str):
        raise RuntimeError("Synthetic strategy is missing its eligibility source.")
    edited_config["eligibility_source"] = f"{eligibility_source} browser smoke edit"
    strategy_row.get_by_role("button", name=f"Edit {strategy_name}").click()
    page.locator("#strategy-config").fill(json.dumps(edited_config, sort_keys=True))
    with page.expect_response(
        lambda response: response_matches(
            response, f"/api/strategies/{strategy_id}", "PATCH"
        ),
        timeout=30000,
    ) as edit_response:
        page.get_by_role("button", name="Save changes").click()
    edited = edit_response.value.json()
    if (
        edit_response.value.status != 200
        or edited.get("id") != strategy_id
        or edited.get("version") != initial_version + 1
        or edited.get("config") != edited_config
    ):
        raise RuntimeError("Editing the strategy did not persist a new config version.")
    persisted_edit_response = page.request.get(
        f"{BASE_URL}/api/strategies/{strategy_id}", timeout=30000
    )
    if persisted_edit_response.status != 200 or persisted_edit_response.json() != edited:
        raise RuntimeError("Edited strategy version was not persisted.")

    with page.expect_response(
        lambda response: response_matches(response, "/api/strategies", "POST"),
        timeout=30000,
    ) as duplicate_response:
        strategy_row.get_by_role("button", name=f"Duplicate {strategy_name}").click()
    duplicate = duplicate_response.value.json()
    if (
        duplicate_response.value.status != 201
        or duplicate.get("id") == strategy_id
        or duplicate.get("name") != f"{strategy_name} copy"
        or duplicate.get("version") != 1
        or duplicate.get("config") != edited_config
    ):
        raise RuntimeError(
            "Duplicated strategy did not persist a distinct copy of the edited config."
        )
    strategy_list.get_by_text(duplicate["name"], exact=True).wait_for(timeout=30000)

    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(
        lambda response: response_matches(
            response, f"/api/strategies/{strategy_id}/archive", "POST"
        ),
        timeout=30000,
    ) as archive_response:
        strategy_row.get_by_role("button", name=f"Archive {strategy_name}").click()
    archived = archive_response.value.json()
    if archive_response.value.status != 200 or archived.get("archived") is not True:
        raise RuntimeError("Archiving the strategy did not persist.")
    strategy_row.wait_for(state="detached", timeout=30000)
    active_response = page.request.get(f"{BASE_URL}/api/strategies", timeout=30000)
    active_strategies = active_response.json()
    persisted_duplicate = next(
        (row for row in active_strategies if row.get("id") == duplicate["id"]), None
    )
    if (
        active_response.status != 200
        or any(row.get("id") == strategy_id for row in active_strategies)
        or persisted_duplicate is None
        or persisted_duplicate.get("config") != edited_config
    ):
        raise RuntimeError("Archived strategy remained active or its duplicate was not persisted.")
    return duplicate


def wait_for_completed_status(page, job_id: int) -> None:
    status = page.locator(
        'section[aria-label="Backtest jobs and results"] .bt-status strong'
    )
    status.wait_for(timeout=30000)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status_text = status.inner_text(timeout=10000)
        normalized_status = status_text.casefold()
        if normalized_status == f"run #{job_id} · completed":
            return
        if normalized_status == f"run #{job_id} · failed":
            raise RuntimeError(f"Synthetic backtest #{job_id} failed in the UI.")
        time.sleep(1)
    api_status = "unavailable"
    try:
        response = page.request.get(f"{BASE_URL}/api/backtests/{job_id}", timeout=5000)
        api_status = json.dumps(response.json(), sort_keys=True)
    except Exception as error:
        api_status = f"unavailable ({type(error).__name__})"
    raise RuntimeError(
        f"Synthetic backtest #{job_id} did not complete in 120 seconds "
        f"(UI: {status_text!r}; API: {api_status})."
    )


def fill_market_demo_date_range(page, start_date: str, end_date: str) -> None:
    page.locator('input[aria-label="Start date"]').fill(start_date)
    page.locator('input[aria-label="End date"]').fill(end_date)


def wait_for_completed_run(page, job_id: int) -> None:
    wait_for_completed_status(page, job_id)
    page.get_by_role("heading", name="Performance").wait_for(timeout=30000)


def run_t042_packaged_command_with_deferred_signals(command):
    signals = (process_signal.SIGINT, process_signal.SIGTERM)
    previous_handlers = {signum: process_signal.getsignal(signum) for signum in signals}
    deferred_signals = []

    def defer_interrupt(signum, frame) -> None:
        if signum not in deferred_signals:
            deferred_signals.append(signum)

    def install(handlers) -> None:
        previous_mask = process_signal.pthread_sigmask(process_signal.SIG_BLOCK, signals)
        try:
            for signum in signals:
                process_signal.signal(signum, handlers[signum])
        finally:
            process_signal.pthread_sigmask(process_signal.SIG_SETMASK, previous_mask)

    install({signum: defer_interrupt for signum in signals})
    start_error = None
    try:
        # Defer cancellation only while the bounded, isolated CLI command runs;
        # the lifecycle then stops and verifies the service before cleanup.
        result = command()
    except BaseException as error:
        start_error = error
        result = None
    finally:
        install(previous_handlers)

    if deferred_signals:
        signal_names = ", ".join(str(signum) for signum in deferred_signals)
        interruption = KeyboardInterrupt(
            f"T042 packaged service command interrupted by signal(s) {signal_names}"
        )
        if start_error is not None:
            raise interruption from start_error
        raise interruption
    if start_error is not None:
        raise start_error
    return result


def restart_smoke_api(
    process,
    *,
    env: dict[str, str],
    log_path: Path,
    service_cli: str | None = None,
    managed_t042_packaged: bool = False,
):
    """Restart the isolated API or packaged service against the same data directory."""
    if process is None and service_cli is None:
        return None
    if process is None:
        if not env.get("QUANTLAB_DATA_DIR"):
            raise ValueError("packaged service restart requires QUANTLAB_DATA_DIR")
        service_env = {
            **env,
            "QUANTLAB_STATIC_DIR": str(
                Path(service_cli).resolve().parent.parent / "apps" / "web" / "out"
            ),
        }
        restarted = None
        for action in ("stop", "start"):
            command = [service_cli, action]
            if managed_t042_packaged:
                result = run_t042_packaged_command_with_deferred_signals(
                    lambda: run_packaged_service_cli(
                        service_cli,
                        action,
                        env=service_env,
                        log_path=log_path,
                        start_new_session=True,
                    )
                )
            else:
                with log_path.open("ab") as log:
                    log.write(f"$ {shlex.join(command)}\n".encode())
                    log.flush()
                    result = subprocess.run(
                        command,
                        cwd=ROOT,
                        env=service_env,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        check=False,
                    )
            if result.returncode != 0:
                raise RuntimeError(
                    f"Packaged QuantLab {action} command failed; see {log_path}."
                )
    else:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        with log_path.open("ab") as log:
            restarted = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    HOST,
                    "--port",
                    str(PORT),
                ],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
    deadline = time.monotonic() + 60
    try:
        while time.monotonic() < deadline:
            if restarted is not None and restarted.poll() is not None:
                raise RuntimeError(f"QuantLab API exited after restart; see {log_path}.")
            try:
                with urlopen(f"{BASE_URL}/api/health", timeout=1) as response:
                    if response.status == 200:
                        return restarted
            except (OSError, URLError):
                time.sleep(0.25)
        raise RuntimeError(f"QuantLab API did not recover after restart; see {log_path}.")
    except Exception:
        if restarted is not None and restarted.poll() is None:
            restarted.terminate()
            try:
                restarted.wait(timeout=10)
            except subprocess.TimeoutExpired:
                restarted.kill()
                restarted.wait(timeout=5)
        raise


def assert_synthetic_ohlcv_row(cells, bar) -> None:
    fields = (
        "open",
        "high",
        "low",
        "close",
        "volume",
        "adjusted_open",
        "adjusted_high",
        "adjusted_low",
        "adjusted_close",
        "adjusted_volume",
    )
    if (
        cells.count() != len(fields) + 1
        or cells.nth(0).inner_text().strip() != bar["session"]
        or not all(
            isclose(
                float(cells.nth(index + 1).inner_text()),
                float(bar[field]),
                rel_tol=1e-12,
            )
            for index, field in enumerate(fields)
        )
    ):
        raise RuntimeError("Market Data UI OHLCV row does not match the persisted API bar.")


def check_synthetic_market_data_after_restart(page, expected_bars, expected_fingerprint) -> None:
    market_data_path = "/api/market-data/QLSMOKE"
    market_data_range = {"start": "2019-10-01", "end": "2024-02-02"}
    bars_response = page.request.get(
        f"{BASE_URL}{market_data_path}", params=market_data_range, timeout=30000
    )
    if bars_response.status != 200 or bars_response.json() != expected_bars:
        raise RuntimeError("Synthetic market-data bars did not persist across API restart.")
    quality_response = page.request.get(
        f"{BASE_URL}{market_data_path}/quality", params=market_data_range, timeout=30000
    )
    if quality_response.status != 200:
        raise RuntimeError("Synthetic market-data quality did not persist across API restart.")
    quality = quality_response.json()
    if quality.get("snapshot_sha256") != expected_fingerprint:
        raise RuntimeError("Synthetic market-data fingerprint changed across API restart.")

    page.goto(f"{BASE_URL}/#market-data", wait_until="domcontentloaded", timeout=30000)
    wait_for_main_heading(page, "Market Data")
    market_panel = page.get_by_role("region", name="Market data lookup")
    market_panel.get_by_label("Instrument symbol", exact=True).fill("QLSMOKE")
    fill_market_demo_date_range(page, market_data_range["start"], market_data_range["end"])
    with page.expect_response(
        lambda response: response_matches(response, market_data_path, "GET"), timeout=30000
    ):
        market_panel.get_by_role("button", name="Retrieve history").click()
    market_panel.get_by_text("Synthetic / test data", exact=True).wait_for(timeout=30000)
    quality_panel = page.locator("#market-data .market-reports")
    fingerprint_label = (
        "SHA-256 fingerprint of bars currently stored in the requested range: "
        f"{expected_fingerprint}"
    )
    quality_panel.get_by_text(fingerprint_label, exact=True).wait_for(timeout=30000)
    market_panel.get_by_text("View daily OHLCV records", exact=True).click()
    rows = market_panel.get_by_role("table", name=re.compile("Persisted daily bars")).get_by_role(
        "row"
    )
    if rows.count() < 2:
        raise RuntimeError("Market Data did not render persisted OHLCV rows after API restart.")
    cells = rows.nth(1).locator("td")
    assert_synthetic_ohlcv_row(cells, expected_bars[0])


def check_synthetic_demo_strategy_after_restart(page, expected_snapshot: str) -> None:
    expected = json.loads(expected_snapshot)
    strategy_id = expected["id"]
    detail_response = page.request.get(f"{BASE_URL}/api/strategies/{strategy_id}", timeout=30000)
    list_response = page.request.get(f"{BASE_URL}/api/strategies", timeout=30000)
    if detail_response.status != 200 or list_response.status != 200:
        raise RuntimeError("Synthetic demo strategy did not load after API restart.")

    detail = detail_response.json()
    strategies = list_response.json()
    if not isinstance(strategies, list):
        raise RuntimeError("Synthetic demo strategy list was invalid after API restart.")
    listed = next(
        (
            strategy
            for strategy in strategies
            if isinstance(strategy, dict) and strategy.get("id") == strategy_id
        ),
        None,
    )
    if any(
        not isinstance(strategy, dict)
        or {key: strategy.get(key) for key in expected} != expected
        for strategy in (detail, listed)
    ):
        raise RuntimeError("Synthetic demo strategy identity or config changed after API restart.")

    page.goto(f"{BASE_URL}/#strategies", wait_until="domcontentloaded", timeout=30000)
    wait_for_main_heading(page, "Strategies")
    strategy_list = page.get_by_role("region", name="Strategies list")
    strategy_row = strategy_list.get_by_role("listitem").filter(
        has_text=re.compile(rf"v{expected['version']} · #{strategy_id}(?!\d)")
    )
    strategy_row.get_by_text(expected["name"], exact=True).wait_for(timeout=30000)


def synthetic_model_bundle(source_revision: str) -> bytes:
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_revision):
        raise ValueError("synthetic model smoke requires a full lowercase source SHA")
    core_source = str(ROOT / "packages" / "quantlab_core" / "src")
    if core_source not in sys.path:
        sys.path.insert(0, core_source)
    import numpy as np
    import polars as pl
    from quantlab_core import (
        FEATURE_COLUMNS,
        RidgeRegressor,
        export_model_bundle,
        make_training_job_bundle,
        xnys_sessions,
    )
    from quantlab_core.training_job import SYNTHETIC_RETRIEVAL

    train_sessions = xnys_sessions(date(2020, 1, 2), date(2022, 12, 30))
    training_row_sessions = train_sessions[:12]
    train_end = training_row_sessions[-1]
    validation_start = xnys_sessions(train_end, date(2022, 12, 30))[12]
    validation_row_sessions = xnys_sessions(
        validation_start, date(2022, 12, 30)
    )[:3]
    validation_end = validation_row_sessions[-1]
    if not (
        SMOKE_HOLDOUT_START
        <= SMOKE_BACKTEST_START
        <= SMOKE_BACKTEST_END
        <= SMOKE_HOLDOUT_END
    ):
        raise ValueError("synthetic smoke backtest must stay inside its declared model holdout")
    feature_rows = [
        [float((row + 1) * (column + 2) % 17) for column in range(len(FEATURE_COLUMNS))]
        for row in range(12)
    ]
    target_values = [0.05] * len(feature_rows)
    validation_feature_rows = [
        [float((row + 1) * (column + 2) % 17) for column in range(len(FEATURE_COLUMNS))]
        for row in range(12, 15)
    ]
    validation_target_values = [0.05] * len(validation_feature_rows)
    synthetic_manifest = json.dumps(
        {
            "format": "quantlab-synthetic-smoke-inputs-v1",
            "generator": "integer feature grid modulo 17; constant return target 0.05",
            "feature_columns": list(FEATURE_COLUMNS),
            "train": {
                "sessions": [session.isoformat() for session in training_row_sessions],
                "features": feature_rows,
                "targets": target_values,
            },
            "validation": {
                "sessions": [session.isoformat() for session in validation_row_sessions],
                "features": validation_feature_rows,
                "targets": validation_target_values,
            },
            "seed": 42,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    dataset_manifest_sha256 = hashlib.sha256(synthetic_manifest).hexdigest()
    job = make_training_job_bundle(
        {
            "format": "quantlab-training-job-v1",
            "job_id": "colab-browser-smoke-synthetic",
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
                "manifest_sha256": dataset_manifest_sha256,
                "retrieval": SYNTHETIC_RETRIEVAL,
                "development_start": training_row_sessions[0].isoformat(),
                "development_end": validation_end.isoformat(),
                "holdout_start": SMOKE_HOLDOUT_START.isoformat(),
                "holdout_end": SMOKE_HOLDOUT_END.isoformat(),
            },
            "split": {
                "train_start": training_row_sessions[0].isoformat(),
                "train_end": train_end.isoformat(),
                "validation_start": validation_start.isoformat(),
                "validation_end": validation_end.isoformat(),
                "purge_sessions": 6,
            },
            "seed": 42,
            "model": {"type": "ridge", "alpha": 0.5},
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
    features = pl.DataFrame(
        feature_rows,
        schema=FEATURE_COLUMNS,
        orient="row",
    )
    model = RidgeRegressor(alpha=0.5).fit(features, np.asarray(target_values))
    validation_features = pl.DataFrame(
        validation_feature_rows,
        schema=FEATURE_COLUMNS,
        orient="row",
    )
    validation_predictions = model.predict(validation_features)
    validation_mse = float(
        np.mean((validation_predictions - np.asarray(validation_target_values)) ** 2)
    )
    return export_model_bundle(
        model,
        features.tail(3),
        training_job=job,
        validation_mse=validation_mse,
        source_revision=source_revision,
    )


def checked_out_source_revision() -> str:
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if status:
        raise ValueError(
            "Colab browser smoke requires a clean source checkout; "
            "git status --porcelain reported changes"
        )
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision):
        raise ValueError("Colab browser smoke requires a full lowercase source SHA")
    return revision


def validate_packaged_service_cli(path: str, source_revision: str) -> Path:
    cli_path = Path(path).expanduser()
    if cli_path.is_symlink() or not cli_path.is_file() or not os.access(cli_path, os.X_OK):
        raise ValueError("--service-cli must be a regular executable at .../scripts/quantlab")
    try:
        resolved_cli_path = cli_path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError(
            "--service-cli must be a regular executable at .../scripts/quantlab"
        ) from error
    if resolved_cli_path.name != "quantlab" or resolved_cli_path.parent.name != "scripts":
        raise ValueError("--service-cli must be a packaged .../scripts/quantlab")

    app_root = resolved_cli_path.parent.parent
    temporary_root = Path(tempfile.gettempdir()).resolve()
    if app_root == temporary_root or temporary_root not in app_root.parents:
        raise ValueError("--service-cli packaged app root must be under the OS temporary directory")

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from validate_macos_release_manifest import validate_release_manifest

    try:
        manifest = validate_release_manifest(app_root, installed_app=True)
    except (OSError, ValueError) as error:
        raise ValueError(
            f"--service-cli adjacent release manifest is invalid: {error}"
        ) from error
    if manifest["source_commit"] != source_revision:
        raise ValueError("--service-cli release manifest source SHA does not match checkout SHA")
    return resolved_cli_path


def model_bundle_from_evidence_archive(path: str) -> bytes:
    archive = Path(path)
    if archive.is_symlink() or not archive.is_file():
        raise ValueError("model evidence archive must be a regular non-symlink file")
    with zipfile.ZipFile(archive) as evidence:
        info = evidence.getinfo("model.qmodel")
        if info.file_size > 64 * 1024 * 1024:
            raise ValueError("model bundle exceeds the smoke import size limit")
        bundle = evidence.read(info)
    bundle_sha = hashlib.sha256(bundle).hexdigest()
    if bundle_sha != VERTICAL_MODEL_BUNDLE_SHA256:
        raise ValueError("evidence archive model bundle SHA-256 does not match the milestone")
    with zipfile.ZipFile(io.BytesIO(bundle)) as model_archive:
        manifest = json.loads(model_archive.read("manifest.json"))
        training = json.loads(model_archive.read("training.json"))["training_job"]
        dataset = training["dataset"]
    if (
        manifest.get("source_revision") != VERTICAL_MODEL_SOURCE_SHA
        or dataset.get("holdout_start") != VERTICAL_MODEL_HOLDOUT_START.isoformat()
        or dataset.get("holdout_end") != VERTICAL_MODEL_HOLDOUT_END.isoformat()
        or dataset.get("provider") != "synthetic"
    ):
        raise ValueError("evidence archive model provenance does not match the milestone")
    return bundle


def _unique_dataset_manifest_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("dataset manifest contains duplicate JSON keys")
        result[key] = value
    return result


def _canonical_dataset_manifest_bytes(manifest: object) -> bytes:
    return (
        json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _read_source_bound_archive_bytes(archive: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(archive, flags)
    except OSError as error:
        raise ValueError("model evidence archive must be a regular non-symlink file") from error
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("model evidence archive must be a regular non-symlink file")
        if metadata.st_size > SOURCE_BOUND_ARCHIVE_MAX_BYTES:
            raise ValueError("model evidence archive exceeds the compressed archive size limit")
        with os.fdopen(descriptor, "rb") as source:
            descriptor = -1
            archive_bytes = source.read(SOURCE_BOUND_ARCHIVE_MAX_BYTES + 1)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(archive_bytes) > SOURCE_BOUND_ARCHIVE_MAX_BYTES:
        raise ValueError("model evidence archive exceeds the compressed archive size limit")
    return archive_bytes


def _native_t061_model_evidence_from_archive(
    archive_bytes: bytes,
    expected_model_source_sha: str,
    expected_model_bundle_sha256: str,
) -> tuple[bytes, str, date, date, dict[str, object], str]:
    expected_members = {
        "SHA256SUMS.json",
        "dataset-manifest.json",
        "dataset/bars.parquet",
        "dataset/eligibility.parquet",
        "model-comparison.json",
        "model.qmodel",
        "source-revision.txt",
        "training-job.json",
        "training-result.json",
    }
    if (
        len(archive_bytes) > SOURCE_BOUND_ARCHIVE_MAX_BYTES
        or hashlib.sha256(archive_bytes).hexdigest() != T061_NATIVE_EXPORT_SHA256
    ):
        raise ValueError("native T061 training export SHA-256 does not match the pinned archive")
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as evidence:
        infos = evidence.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)) or set(names) != expected_members:
            raise ValueError(
                "native T061 training export members are missing, duplicated, or unexpected"
            )
        members = {info.filename: info for info in infos}
        if (
            members["model.qmodel"].file_size > 64 * 1024 * 1024
            or members["dataset-manifest.json"].file_size > 64 * 1024
            or members["training-job.json"].file_size > 1024 * 1024
            or members["training-result.json"].file_size > 1024 * 1024
            or members["SHA256SUMS.json"].file_size > 64 * 1024
            or sum(info.file_size for info in infos) > 128 * 1024 * 1024
        ):
            raise ValueError("native T061 training export exceeds the archive size limit")
        archive_files = {name: evidence.read(info) for name, info in members.items()}

    def parse_object(name: str) -> dict[str, object]:
        try:
            value = json.loads(
                archive_files[name], object_pairs_hook=_unique_dataset_manifest_object
            )
        except (RecursionError, TypeError, ValueError) as error:
            raise ValueError(f"native T061 {name} is invalid JSON") from error
        if not isinstance(value, dict):
            raise ValueError(f"native T061 {name} must be an object")
        return value

    checksums = parse_object("SHA256SUMS.json")
    expected_source_sha = VERTICAL_MODEL_SOURCE_SHA
    expected_bundle_sha = VERTICAL_MODEL_BUNDLE_SHA256
    checksum_files = checksums.get("files")
    if (
        set(checksums) != {"files", "source_sha"}
        or checksums.get("source_sha") != expected_source_sha
        or expected_model_source_sha != expected_source_sha
        or expected_model_bundle_sha256 != expected_bundle_sha
        or not isinstance(checksum_files, dict)
        or set(checksum_files) != expected_members - {"SHA256SUMS.json"}
    ):
        raise ValueError("native T061 checksum index or pinned source identity is invalid")
    for name, expected_sha in checksum_files.items():
        if (
            not isinstance(expected_sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_sha)
            or hashlib.sha256(archive_files[name]).hexdigest() != expected_sha
        ):
            raise ValueError("native T061 training export checksum validation failed")
    if archive_files["source-revision.txt"] != f"{expected_source_sha}\n".encode("ascii"):
        raise ValueError("native T061 source revision does not match the pinned source SHA")

    dataset_manifest = parse_object("dataset-manifest.json")
    try:
        canonical_manifest = _canonical_dataset_manifest_bytes(dataset_manifest)
    except (RecursionError, TypeError, ValueError) as error:
        raise ValueError("native T061 dataset manifest is invalid") from error
    dataset_manifest_sha256 = hashlib.sha256(canonical_manifest).hexdigest()
    dataset_files = {
        "bars.parquet": checksum_files["dataset/bars.parquet"],
        "eligibility.parquet": checksum_files["dataset/eligibility.parquet"],
    }
    if (
        archive_files["dataset-manifest.json"] != canonical_manifest
        or dataset_manifest.get("format") != "quantlab-synthetic-training-dataset-v1"
        or dataset_manifest.get("provider") != "synthetic"
        or dataset_manifest.get("files") != dataset_files
    ):
        raise ValueError("native T061 dataset manifest or dataset file hashes are invalid")
    expected_availability = _expected_synthetic_availability(dataset_manifest)

    training_job = parse_object("training-job.json")
    training_result = parse_object("training-result.json")
    comparison = parse_object("model-comparison.json")
    _validate_synthetic_output_availability(
        training_result, expected_availability, "native T061 training result"
    )
    _validate_synthetic_output_availability(
        comparison, expected_availability, "native T061 model comparison"
    )
    target = {
        "entry": "next_open",
        "exit": "open_after_five_sessions",
        "horizon_sessions": 5,
        "name": "absolute_five_session_open_to_open_return",
    }
    job_dataset = training_job.get("dataset")
    job_model = training_job.get("model")
    if (
        training_job.get("format") != "quantlab-training-job-v1"
        or not isinstance(job_dataset, dict)
        or job_dataset.get("provider") != "synthetic"
        or job_dataset.get("manifest_sha256") != dataset_manifest_sha256
        or job_dataset.get("holdout_start") != VERTICAL_MODEL_HOLDOUT_START.isoformat()
        or job_dataset.get("holdout_end") != VERTICAL_MODEL_HOLDOUT_END.isoformat()
        or training_job.get("target") != target
        or not isinstance(job_model, dict)
        or job_model.get("type") != "ridge"
    ):
        raise ValueError("native T061 training job model, target, provider, or holdout is invalid")
    if (
        training_result.get("job_id") != training_job.get("job_id")
        or training_result.get("model_type") != "ridge"
        or training_result.get("settings") != job_model
        or training_result.get("model_bundle_sha256") != expected_bundle_sha
        or training_result.get("dataset_manifest_sha256") != dataset_manifest_sha256
        or training_result.get("input_files_sha256") != dataset_files
    ):
        raise ValueError("native T061 training result linkage is invalid")

    bundle = archive_files["model.qmodel"]
    if hashlib.sha256(bundle).hexdigest() != expected_model_bundle_sha256:
        raise ValueError("native T061 model bundle SHA-256 does not match the pinned model")
    try:
        from quantlab_core import load_model_bundle, load_training_job_bundle

        _, model_metadata = load_model_bundle(bundle)
        # The loader upgrades legacy job defaults on both sides of the comparison.
        normalized_job = load_training_job_bundle(archive_files["training-job.json"])
    except (TypeError, ValueError) as error:
        raise ValueError("native T061 model bundle contents are invalid") from error
    if (
        model_metadata.get("format") not in _MODEL_BUNDLE_FORMATS
        or model_metadata.get("model_type") != "ridge"
        or model_metadata.get("target") != target["name"]
        or model_metadata.get("source_revision") != expected_source_sha
        or model_metadata.get("model_version") != training_job.get("job_id")
        or model_metadata.get("training_job") != normalized_job
        or model_metadata.get("validation_mse")
        != training_result.get("validation_mse")
    ):
        raise ValueError("native T061 model bundle provenance or training linkage is invalid")

    return (
        bundle,
        expected_source_sha,
        VERTICAL_MODEL_HOLDOUT_START,
        VERTICAL_MODEL_HOLDOUT_END,
        dataset_manifest,
        dataset_manifest_sha256,
    )


def source_bound_model_evidence_from_archive(
    path: str, expected_model_source_sha: str, expected_model_bundle_sha256: str
) -> tuple[bytes, str, date, date, dict[str, object], str]:
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", expected_model_source_sha):
        raise ValueError("expected model source SHA must be a full lowercase commit SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_model_bundle_sha256):
        raise ValueError("expected model bundle SHA-256 must be a full lowercase digest")
    archive = Path(path)
    if archive.is_symlink() or not archive.is_file():
        raise ValueError("model evidence archive must be a regular non-symlink file")
    archive_bytes = _read_source_bound_archive_bytes(archive)
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as evidence:
        if "SHA256SUMS.json" in {info.filename for info in evidence.infolist()}:
            return _native_t061_model_evidence_from_archive(
                archive_bytes, expected_model_source_sha, expected_model_bundle_sha256
            )
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as evidence:
        infos = evidence.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)) or not {
            "model.qmodel",
            "smoke-result.json",
            "dataset-manifest.json",
        }.issubset(names):
            raise ValueError("source-bound model archive is missing unique required members")
        members = {info.filename: info for info in infos}
        if members["model.qmodel"].file_size > 64 * 1024 * 1024:
            raise ValueError("model bundle exceeds the smoke import size limit")
        if members["smoke-result.json"].file_size > 1024 * 1024:
            raise ValueError("model smoke result exceeds the archive size limit")
        if members["dataset-manifest.json"].file_size > 64 * 1024:
            raise ValueError("dataset manifest exceeds the archive size limit")
        bundle = evidence.read(members["model.qmodel"])
        smoke_result = json.loads(evidence.read(members["smoke-result.json"]))
        dataset_manifest_bytes = evidence.read(members["dataset-manifest.json"])

    if not isinstance(smoke_result, dict):
        raise ValueError("source-bound model smoke result must be an object")
    try:
        expected_dataset_manifest = json.loads(
            dataset_manifest_bytes, object_pairs_hook=_unique_dataset_manifest_object
        )
        canonical_dataset_manifest = _canonical_dataset_manifest_bytes(
            expected_dataset_manifest
        )
    except (RecursionError, TypeError, ValueError) as error:
        raise ValueError("source-bound dataset manifest is invalid") from error
    if not isinstance(expected_dataset_manifest, dict):
        raise ValueError("source-bound dataset manifest must be an object")
    expected_dataset_manifest_sha256 = hashlib.sha256(
        canonical_dataset_manifest
    ).hexdigest()
    if (
        dataset_manifest_bytes != canonical_dataset_manifest
        or expected_dataset_manifest.get("provider") != "synthetic"
        or expected_dataset_manifest_sha256 != smoke_result.get(
            "synthetic_fixture_manifest_sha256"
        )
    ):
        raise ValueError("source-bound dataset manifest canonical hash or provider is invalid")
    _expected_synthetic_availability(expected_dataset_manifest)

    source_sha = smoke_result.get("source_sha")
    bundle_sha = smoke_result.get("model_bundle_sha256")
    fixture_sha = smoke_result.get("synthetic_fixture_manifest_sha256")
    if (
        smoke_result.get("format") != "quantlab-synthetic-model-smoke-v1"
        or not isinstance(source_sha, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_sha)
        or source_sha != expected_model_source_sha
        or smoke_result.get("model_type") != "ridge"
        or smoke_result.get("target") != "absolute_five_session_open_to_open_return"
        or smoke_result.get("synthetic_only") is not True
        or smoke_result.get("performance_claim") is not False
        or not isinstance(bundle_sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", bundle_sha)
        or bundle_sha != expected_model_bundle_sha256
        or not isinstance(fixture_sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", fixture_sha)
        or hashlib.sha256(bundle).hexdigest() != bundle_sha
    ):
        raise ValueError("source-bound model smoke result provenance or bundle hash is invalid")

    with zipfile.ZipFile(io.BytesIO(bundle)) as model_archive:
        model_infos = model_archive.infolist()
        model_names = [info.filename for info in model_infos]
        if (
            len(model_names) != len(set(model_names))
            or "manifest.json" not in model_names
            or "training.json" not in model_names
            or sum(info.file_size for info in model_infos) > 64 * 1024 * 1024
        ):
            raise ValueError("source-bound model bundle manifest is missing or duplicated")
        model_files = set(model_names) - {"manifest.json"}
        manifest = json.loads(model_archive.read("manifest.json"))
        if not isinstance(manifest, dict):
            raise ValueError("source-bound model bundle manifest must be an object")
        checksums = manifest.get("checksums")
        if not isinstance(checksums, dict) or set(checksums) != model_files:
            raise ValueError("source-bound model bundle checksums do not cover its files")
        for name, expected_sha in checksums.items():
            if (
                not isinstance(expected_sha, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_sha)
                or hashlib.sha256(model_archive.read(name)).hexdigest() != expected_sha
            ):
                raise ValueError("source-bound model bundle checksum validation failed")
        training = json.loads(model_archive.read("training.json"))
        if not isinstance(training, dict) or not isinstance(
            training.get("training_job"), dict
        ):
            raise ValueError("source-bound model training metadata is invalid")
        manifest_format = manifest.get("format")
        has_training_job_digest = "training_job_sha256" in manifest
        training_job_digest = manifest.get("training_job_sha256")
        if (
            manifest_format == "quantlab-model-bundle-v2"
            and not has_training_job_digest
        ) or (
            has_training_job_digest
            and (
                not isinstance(training_job_digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", training_job_digest)
            )
        ):
            raise ValueError("source-bound model training job digest is invalid")
        if has_training_job_digest:
            try:
                canonical_training_job = (
                    json.dumps(
                        training["training_job"],
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                    + "\n"
                ).encode("utf-8")
            except (RecursionError, TypeError, ValueError) as error:
                raise ValueError(
                    "source-bound model training job digest is invalid"
                ) from error
            if hashlib.sha256(canonical_training_job).hexdigest() != training_job_digest:
                raise ValueError(
                    "source-bound model training job digest does not match its metadata"
                )
        dataset = training["training_job"].get("dataset")
        if not isinstance(dataset, dict):
            raise ValueError("source-bound model dataset metadata is invalid")

    if (
        manifest.get("format") not in _MODEL_BUNDLE_FORMATS
        or manifest.get("model_type") != "ridge"
        or manifest.get("target") != "absolute_five_session_open_to_open_return"
        or manifest.get("source_revision") != source_sha
        or dataset.get("provider") != "synthetic"
        or dataset.get("manifest_sha256") != expected_dataset_manifest_sha256
    ):
        raise ValueError("source-bound model bundle provenance does not match its smoke result")
    try:
        holdout_start = date.fromisoformat(dataset["holdout_start"])
        holdout_end = date.fromisoformat(dataset["holdout_end"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("source-bound model holdout dates are invalid") from error
    if holdout_start > holdout_end:
        raise ValueError("source-bound model holdout dates are invalid")
    return (
        bundle,
        source_sha,
        holdout_start,
        holdout_end,
        expected_dataset_manifest,
        expected_dataset_manifest_sha256,
    )


def run_registered_ridge_backtest(
    page,
    *,
    source_revision: str,
    model_evidence: tuple[bytes, str, date, date, dict[str, object], str],
    process,
    env: dict[str, str],
    log_path: Path,
    service_cli: str | None = None,
):
    from quantlab_core import weekly_rebalance_sessions

    (
        model_bundle,
        model_source_sha,
        holdout_start,
        holdout_end,
        expected_dataset_manifest,
        expected_dataset_manifest_sha256,
    ) = model_evidence
    # Keep the initial all-cash weeks and include the March buy and sell signals.
    registered_end = date(2024, 3, 8)
    if not holdout_end < SMOKE_BACKTEST_START <= registered_end <= SMOKE_HOLDOUT_END:
        raise ValueError("registered Ridge smoke dates must run after the model holdout")
    first_rebalance_session = weekly_rebalance_sessions(
        SMOKE_BACKTEST_START, registered_end
    )[0]
    page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
    page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
    dataset_manifest_registration = page.request.post(
        f"{BASE_URL}/api/training-dataset-manifests",
        data=_canonical_dataset_manifest_bytes(expected_dataset_manifest),
        headers={"content-type": "application/json"},
        timeout=30000,
    )
    registration_body = (
        dataset_manifest_registration.json()
        if dataset_manifest_registration.status == 201
        else None
    )
    if (
        not isinstance(registration_body, dict)
        or registration_body.get("sha256") != expected_dataset_manifest_sha256
    ):
        raise RuntimeError("Source-bound synthetic dataset manifest registration failed.")
    demo_response = page.request.post(
        f"{BASE_URL}/api/market-data/demo",
        params={
            "symbol": "QLSMOKE",
            "start": "2019-10-01",
            "end": registered_end.isoformat(),
        },
        timeout=30000,
    )
    if demo_response.status != 200 or demo_response.json().get("provider") != "synthetic":
        raise RuntimeError("Could not create the synthetic Ridge backtest inputs.")
    demo_strategy = demo_response.json()["strategy"]

    page.get_by_role("link", name="Research / Models").click()
    wait_for_main_heading(page, "Research / Models")
    with tempfile.TemporaryDirectory(prefix="quantlab-model-bundle-") as temporary:
        model_path = Path(temporary) / "synthetic-smoke.qmodel"
        model_path.write_bytes(model_bundle)
        page.locator("#model-bundle").set_input_files(str(model_path))
        imported_model = page.locator('[aria-label="Model bundle import"]')
        imported_model.get_by_role("status").get_by_text(
            MODEL_BUNDLE_IMPORT_STATUS, exact=True
        ).wait_for(timeout=30000)
        imported_model.get_by_text("Model metadata", exact=True).wait_for(timeout=30000)
        model_id = imported_model.locator("code").inner_text()
        if model_id != hashlib.sha256(model_bundle).hexdigest():
            raise RuntimeError("Synthetic model import returned an invalid ID.")
        imported_model.get_by_text(f"Artifact ID: {model_id}", exact=True).wait_for(
            timeout=30000
        )
        with page.expect_response(
            lambda response: (
                response.url.endswith(f"/api/models/{model_id}/register")
                and response.request.method == "POST"
            ),
            timeout=30000,
        ) as registration_response:
            imported_model.get_by_role("button", name="Register this artifact").click()
        if registration_response.value.status != 201:
            raise RuntimeError(
                "Synthetic model registration failed: "
                f"HTTP {registration_response.value.status}."
            )
        expected_bundle_version = registration_response.value.json()["bundle_version"]
        registry_model = page.locator('[aria-label="Registered models"]').filter(
            has_text=model_id
        )
        registry_model.get_by_role("button", name="Activate explicitly").click()
        page.locator('[aria-label="Active models"]').filter(has_text=model_id).wait_for(
            timeout=30000
        )

    def run_local_forecast() -> float:
        inference = page.locator('[aria-label="Local model inference"]')
        inference.locator("#inference-model").select_option(model_id)
        inference.locator("#inference-date").fill(first_rebalance_session.isoformat())
        inference.locator("#inference-symbols").fill("QLSMOKE")
        inference.locator("#eligibility-source").fill("synthetic browser smoke")
        with page.expect_response(
            lambda response: response_matches(
                response, f"/api/models/{model_id}/predict", "POST"
            ),
            timeout=30000,
        ) as inference_response:
            inference.get_by_role("button", name="Run local forecast").click()
        if inference_response.value.status != 200:
            raise RuntimeError(
                "Registered Ridge inference failed: "
                f"HTTP {inference_response.value.status}."
            )
        forecast_result = inference_response.value.json()
        if not isinstance(forecast_result, dict):
            raise RuntimeError("Registered Ridge inference returned an invalid response.")
        predictions = forecast_result.get("predictions")
        if (
            "targets" in forecast_result
            or "weights" in forecast_result
            or not isinstance(predictions, list)
            or len(predictions) != 1
            or not isinstance(predictions[0], dict)
            or predictions[0].get("symbol") != "QLSMOKE"
        ):
            raise RuntimeError("Registered Ridge inference returned an invalid response.")
        prediction = predictions[0]
        forecast = prediction.get("expected_absolute_return_5d")
        if (
            forecast_result.get("artifact_id") != model_id
            or forecast_result.get("forecast_only") is not True
            or forecast_result.get("orders_created") is not False
            or not isinstance(forecast, (int, float))
            or isinstance(forecast, bool)
            or not isfinite(forecast)
        ):
            raise RuntimeError("Registered Ridge inference returned an invalid forecast.")
        return forecast

    forecast_before_restart = run_local_forecast()

    strategy_config = dict(demo_strategy["config"])
    strategy_config.update(
        {
            "availability_policy": "reconstructed_assumption",
            "signal_cutoff_time": "19:00",
            "threshold": -1.0,
            "allocation_method": "mean_variance",
            "max_weight": 0.20,
            "risk_aversion": 1.0,
            "turnover_penalty": 0.0,
            "min_cash_weight": 0.25,
            "symbol_max_weights": {"QLSMOKE": 0.1},
        }
    )
    page.get_by_role("navigation", name="Main navigation").get_by_role(
        "link", name="Strategies"
    ).click()
    wait_for_main_heading(page, "Strategies")
    page.get_by_label("NAME", exact=False).fill("Synthetic model optimized smoke")
    page.get_by_label("DESCRIPTION", exact=False).fill(
        "Generated inputs; not a performance claim."
    )
    page.locator("#strategy-config").fill(json.dumps(strategy_config, sort_keys=True))
    page.locator("#strategy-model").select_option(model_id)
    with page.expect_response(
        lambda response: response.url.endswith("/api/strategies")
        and response.request.method == "POST",
        timeout=30000,
    ) as strategy_response:
        page.get_by_role("button", name="Create strategy").click()
    if strategy_response.value.status != 201:
        raise RuntimeError(
            "UI model strategy selection failed: "
            f"HTTP {strategy_response.value.status}."
        )
    strategy = strategy_response.value.json()
    saved_config = strategy.get("config", {})
    if (
        strategy.get("name") != "Synthetic model optimized smoke"
        or saved_config.get("model_artifact_id") != model_id
        or saved_config.get("threshold") != -1.0
        or saved_config.get("allocation_method") != "mean_variance"
        or saved_config.get("max_weight") != 0.20
        or saved_config.get("risk_aversion") != 1.0
        or saved_config.get("turnover_penalty") != 0.0
        or saved_config.get("symbol_max_weights") != {"QLSMOKE": 0.1}
        or saved_config.get("min_cash_weight") != 0.25
    ):
        raise RuntimeError("UI model strategy selection did not persist the registered model.")
    if saved_config != {**strategy_config, "model_artifact_id": model_id}:
        raise RuntimeError("Persisted model strategy differs from the submitted configuration.")
    strategy = exercise_strategy_ui_lifecycle(page, strategy)
    # Backtesting uses the edited duplicate, including its changed eligibility source.
    saved_config = _model_backtest_config(strategy)
    strategy_config_sha256 = hashlib.sha256(
        json.dumps(
            saved_config, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()

    page.get_by_role("link", name="Backtesting").click()
    wait_for_main_heading(page, "Backtesting")
    page.locator("#bt-strategy").select_option(str(strategy["id"]))
    date_inputs = page.locator('.bt-fields input[type="date"]')
    date_inputs.nth(0).fill(SMOKE_BACKTEST_START.isoformat())
    date_inputs.nth(1).fill(registered_end.isoformat())
    result_reads = {"count": 0}
    result_route = "**/api/backtests/*/result"

    def retry_result_read(route) -> None:
        fail_first_backtest_result_read(route, result_reads)

    page.route(result_route, retry_result_read)
    backtest_submissions = []

    def count_backtest_submission(request) -> None:
        if request.method == "POST" and urlsplit(request.url).path == "/api/backtests":
            backtest_submissions.append(request)

    page.on("request", count_backtest_submission)
    with page.expect_response(
        lambda response: response.url.endswith("/api/backtests")
        and response.request.method == "POST",
        timeout=30000,
    ) as backtest_response:
        page.get_by_role("button", name="Run backtest").click()
    if backtest_response.value.status != 202:
        raise RuntimeError(
            "Model-backed backtest submission failed: "
            f"HTTP {backtest_response.value.status}."
        )
    job_id = backtest_response.value.json()["id"]
    payload = backtest_response.value.request.post_data_json
    if (
        not isinstance(payload, dict)
        or payload.get("strategy_id") != strategy["id"]
        or payload.get("start") != SMOKE_BACKTEST_START.isoformat()
        or payload.get("end") != registered_end.isoformat()
        or date.fromisoformat(payload["start"]) <= holdout_end
    ):
        raise RuntimeError("Model-backed backtest did not start after its synthetic holdout.")
    wait_for_completed_status(page, job_id)
    backtest_section = page.get_by_role("region", name="Backtest jobs and results")
    backtest_section.get_by_role("alert").filter(
        has_text="Temporary result read failure."
    ).wait_for(timeout=30000)
    backtest_section.get_by_role("button", name="Retry result", exact=True).click()
    backtest_section.get_by_role("heading", name="Performance").wait_for(timeout=30000)
    if result_reads["count"] < 2 or len(backtest_submissions) != 1:
        raise RuntimeError(
            "The first result-read retry must recover the submitted job without resubmission."
        )
    assert_completed_backtest_ui(page, job_id)
    page.unroute(result_route, retry_result_read)
    export = page.request.get(f"{BASE_URL}/api/backtests/{job_id}/export", timeout=30000)
    if export.status != 200:
        raise RuntimeError(f"Model-backed backtest export failed: HTTP {export.status}.")
    export_sha256 = hashlib.sha256(export.body()).hexdigest()
    artifact = export.json()
    manifest = artifact.get("manifest", {})
    source_symbols, history_start, data_end = _backtest_source_history_request(
        SMOKE_BACKTEST_START, registered_end, saved_config
    )
    bars = []
    for symbol in source_symbols:
        response = page.request.get(
            f"{BASE_URL}/api/market-data/{symbol}",
            params={"start": history_start.isoformat(), "end": data_end.isoformat()},
            timeout=30000,
        )
        if response.status != 200:
            raise RuntimeError(f"Could not fetch {symbol} source history: HTTP {response.status}.")
        symbol_bars = response.json()
        if not isinstance(symbol_bars, list) or any(
            not isinstance(row, dict) or row.get("symbol") != symbol for row in symbol_bars
        ):
            raise RuntimeError(f"API returned invalid {symbol} source history.")
        bars.extend(symbol_bars)
    validate_model_backtest_artifact(
        artifact,
        source_revision=source_revision,
        model_id=model_id,
        expected_bundle_version=expected_bundle_version,
        start=date.fromisoformat(payload["start"]),
        end=date.fromisoformat(payload["end"]),
        holdout_start=holdout_start,
        holdout_end=holdout_end,
        require_post_holdout=True,
        expected_dataset_manifest=expected_dataset_manifest,
        expected_dataset_manifest_sha256=expected_dataset_manifest_sha256,
        strategy_config=saved_config,
        eligible_symbols_by_session=saved_config.get("eligible_symbols_by_session", {}),
        bars=bars,
    )
    if manifest.get("parameters", {}).get("strategy_config_sha256") != strategy_config_sha256:
        raise RuntimeError("Model backtest is not bound to the persisted strategy snapshot.")
    provenance_table = page.get_by_role(
        "table", name=f"Persisted provenance and execution assumptions for run #{job_id}"
    )
    for synthetic_label in ("synthetic", "generated", "synthetic_generated"):
        provenance_table.get_by_text(synthetic_label, exact=True).wait_for(
            state="visible", timeout=30000
        )
    threshold = saved_config.get("threshold")
    parameters = manifest.get("parameters", {})
    if (
        not isinstance(threshold, (int, float))
        or isinstance(threshold, bool)
        or not isfinite(threshold)
        or not isinstance(parameters, dict)
        or parameters.get("threshold") != threshold
    ):
        raise RuntimeError("Persisted strategy and backtest thresholds do not match.")
    _validate_registered_model_event_forecasts(
        page,
        manifest.get("events", []),
        model_id=model_id,
        expected_bundle_version=expected_bundle_version,
        strategy_config=saved_config,
    )
    backtest_event = next(
        (
            event
            for event in manifest.get("events", [])
            if isinstance(event, dict)
            and event.get("signal_session") == first_rebalance_session.isoformat()
        ),
        None,
    )
    backtest_signal = next(
        (
            signal
            for signal in backtest_event.get("signals", [])
            if isinstance(signal, dict) and signal.get("symbol") == "QLSMOKE"
        ),
        None,
    ) if backtest_event else None
    backtest_forecast = (
        backtest_signal.get("expected_absolute_return_5d") if backtest_signal else None
    )
    if (
        not isinstance(backtest_forecast, (int, float))
        or isinstance(backtest_forecast, bool)
        or not isfinite(backtest_forecast)
        or not isclose(
            forecast_before_restart, backtest_forecast, rel_tol=1e-12, abs_tol=1e-12
        )
    ):
        raise RuntimeError(
            "Standalone Ridge forecast does not match the first model-backtest event."
        )
    result_response = page.request.get(
        f"{BASE_URL}/api/backtests/{job_id}/result", timeout=30000
    )
    job_response = page.request.get(f"{BASE_URL}/api/backtests/{job_id}", timeout=30000)
    result_sha256 = hashlib.sha256(result_response.body()).hexdigest()
    persisted_job = job_response.json()
    jobs_response = page.request.get(
        f"{BASE_URL}/api/backtests?limit=100&status=completed", timeout=30000
    )
    persisted_jobs = jobs_response.json() if jobs_response.status == 200 else []
    persisted_strategy_job = next(
        (
            row
            for row in persisted_jobs
            if isinstance(row, dict) and row.get("id") == job_id
        ),
        None,
    )
    if (
        result_response.status != 200
        or result_response.json() != artifact
        or result_sha256 != export_sha256
        or job_response.status != 200
        or persisted_job.get("id") != job_id
        or persisted_job.get("status") != "completed"
        or persisted_job.get("phase") != "completed"
        or type(persisted_job.get("total_sessions")) is not int
        or persisted_job["total_sessions"] < 1
        or persisted_job.get("completed_sessions") != persisted_job.get("total_sessions")
        or persisted_job.get("artifact_id") != artifact.get("run_id")
        or jobs_response.status != 200
        or persisted_strategy_job is None
        or persisted_strategy_job.get("strategy_id") != strategy["id"]
        or persisted_strategy_job.get("strategy_version") != strategy["version"]
    ):
        raise RuntimeError("Persisted result, export, and completed job are not tied together.")

    process = restart_smoke_api(
        process, env=env, log_path=log_path, service_cli=service_cli
    )
    page.reload(wait_until="domcontentloaded", timeout=30000)
    page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
    page.get_by_text(artifact["run_id"], exact=True).wait_for(timeout=30000)
    restarted_result = page.request.get(
        f"{BASE_URL}/api/backtests/{job_id}/result", timeout=30000
    )
    restarted_export = page.request.get(
        f"{BASE_URL}/api/backtests/{job_id}/export", timeout=30000
    )
    restarted_job = page.request.get(f"{BASE_URL}/api/backtests/{job_id}", timeout=30000)
    restarted_job_data = restarted_job.json()
    restarted_jobs = page.request.get(
        f"{BASE_URL}/api/backtests?limit=100&status=completed", timeout=30000
    )
    restarted_job_list = restarted_jobs.json() if restarted_jobs.status == 200 else []
    restarted_strategy_job = next(
        (
            row
            for row in restarted_job_list
            if isinstance(row, dict) and row.get("id") == job_id
        ),
        None,
    )
    if (
        restarted_result.status != 200
        or restarted_result.json() != artifact
        or hashlib.sha256(restarted_result.body()).hexdigest() != result_sha256
        or restarted_export.status != 200
        or restarted_export.json() != artifact
        or hashlib.sha256(restarted_export.body()).hexdigest() != export_sha256
        or restarted_job.status != 200
        or restarted_job_data.get("id") != job_id
        or restarted_job_data.get("status") != "completed"
        or restarted_job_data.get("artifact_id") != artifact.get("run_id")
        or restarted_jobs.status != 200
        or restarted_strategy_job is None
        or restarted_strategy_job.get("strategy_id") != strategy["id"]
        or restarted_strategy_job.get("strategy_version") != strategy["version"]
        or len(backtest_submissions) != 1
    ):
        raise RuntimeError(
            "Model backtest job, result, export, and run ID did not persist across restart."
        )
    page.remove_listener("request", count_backtest_submission)
    page.get_by_role("link", name="Backtesting").click()
    wait_for_main_heading(page, "Backtesting")
    backtest_section = page.get_by_role("region", name="Backtest jobs and results")
    run_select = backtest_section.locator(".bt-job-select select")
    run_select.wait_for(timeout=30000)
    run_select.select_option(str(job_id))
    backtest_section.get_by_role("heading", name="Performance").wait_for(timeout=30000)
    assert_completed_backtest_ui(page, job_id)
    restarted_provenance_table = backtest_section.get_by_role(
        "table", name=f"Persisted provenance and execution assumptions for run #{job_id}"
    )
    for synthetic_label in ("synthetic", "generated", "synthetic_generated"):
        restarted_provenance_table.get_by_text(synthetic_label, exact=True).wait_for(
            state="visible", timeout=30000
        )
    page.get_by_role("link", name="Research / Models").click()
    wait_for_main_heading(page, "Research / Models")
    page.locator('[aria-label="Active models"]').filter(has_text=model_id).wait_for(
        timeout=30000
    )
    forecast_after_restart = run_local_forecast()
    if not isclose(
        forecast_after_restart, forecast_before_restart, rel_tol=1e-12, abs_tol=1e-12
    ):
        raise RuntimeError("Registered Ridge forecast changed after API restart.")
    print(
        json.dumps(
            model_backtest_receipt(
                source_revision,
                model_id,
                job_id,
                artifact["run_id"],
                manifest["input_bars_sha256"],
                holdout_start,
                holdout_end,
                model_source_sha,
                dataset_manifest_sha256=expected_dataset_manifest_sha256,
            ),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    )
    print("Registered Ridge post-holdout synthetic backtest persisted across API restart.")
    return process


def assert_completed_backtest_ui(page, job_id: int) -> str:
    """Check accessible chart tables, pointer-selected samples, fills, and export."""
    equity_chart = page.locator(".bt-chart").filter(
        has=page.get_by_role("heading", name="Equity and SPY benchmark", exact=True)
    )
    equity_plot = equity_chart.locator("svg.backtest-chart")
    equity_plot.wait_for(state="visible", timeout=30000)
    drawdown_chart = page.locator(".bt-chart").filter(
        has=page.get_by_role("heading", name="Drawdown", exact=True)
    )
    drawdown_plot = drawdown_chart.locator("svg.backtest-chart")
    drawdown_plot.wait_for(state="visible", timeout=30000)
    equity_chart.get_by_text("View Equity and SPY benchmark data", exact=True).click()
    equity_data = equity_chart.get_by_role("table")
    equity_data.get_by_role("columnheader", name="Session").wait_for()
    equity_data.get_by_role("columnheader", name="Portfolio equity (USD)").wait_for()
    if equity_data.get_by_role("row").count() < 2:
        raise RuntimeError("Equity chart data table has no plotted sessions.")
    drawdown_chart.get_by_text(
        "View Portfolio drawdown from previous peak data", exact=True
    ).click()
    drawdown_data = drawdown_chart.get_by_role("table")
    drawdown_data.get_by_role("columnheader", name="Drawdown").wait_for()
    if drawdown_data.get_by_role("row").count() < 2:
        raise RuntimeError("Drawdown chart data table has no plotted sessions.")

    def check_hover_samples(chart_name, plot, rows, format_values) -> None:
        count = rows.count()
        if count < 3 or plot.locator(".chart-hit-area").count() != 1:
            raise RuntimeError(f"Completed backtest {chart_name} chart has no sampleable sessions.")
        if plot.bounding_box() is None:
            raise RuntimeError(f"Completed backtest {chart_name} chart has no visible bounds.")
        for sample, index in (("early", 0), ("middle", count // 2), ("late", count - 1)):
            row = rows.nth(index)
            session = row.locator('th[scope="row"]').inner_text().strip()
            expected = [session, format_values(row)]
            chart_x = 12 + index * 676 / (count - 1)
            position = plot.evaluate(
                """(svg, x) => {
                  const point = svg.createSVGPoint();
                  point.x = x;
                  point.y = 90;
                  const screen = point.matrixTransform(svg.getScreenCTM());
                  const bounds = svg.getBoundingClientRect();
                  return {x: screen.x - bounds.left, y: screen.y - bounds.top};
                }""",
                chart_x,
            )
            plot.hover(position=position)
            label = plot.locator(".chart-hover-label")
            label.wait_for(state="visible", timeout=5000)
            observed = [line.strip() for line in label.locator("tspan").all_text_contents()]
            if observed != expected:
                raise RuntimeError(
                    f"Completed backtest {chart_name} {sample} hover did not match its table row: "
                    f"{observed!r} != {expected!r}."
                )

    check_hover_samples(
        "equity",
        equity_plot,
        equity_data.locator("tbody tr"),
        lambda row: "Portfolio: "
        + row.locator("td").nth(0).inner_text().strip()
        + " · SPY: "
        + row.locator("td").nth(1).inner_text().strip(),
    )
    check_hover_samples(
        "drawdown",
        drawdown_plot,
        drawdown_data.locator("tbody tr"),
        lambda row: "Drawdown: " + row.locator("td").nth(0).inner_text().strip(),
    )
    backtest_section = page.get_by_role("region", name="Backtest jobs and results")
    page.get_by_text(
        "Historical simulation using the recorded inputs below; these results are not "
        "forecasts or evidence of future performance. Opening-price fills are simulated "
        "approximations.",
        exact=True,
    ).wait_for(state="visible", timeout=30000)
    provenance_summary = backtest_section.get_by_text(
        "Run provenance and execution assumptions", exact=True
    )
    provenance_summary.wait_for(state="visible", timeout=30000)
    provenance_summary.click()
    provenance_table = backtest_section.get_by_role(
        "table", name=f"Persisted provenance and execution assumptions for run #{job_id}"
    )
    for field in (
        "Strategy snapshot",
        "Code revision",
        "Shared core version",
        "Input bars SHA-256",
        "Provider labels",
        "License labels",
        "Data origins",
        "Corporate-action status",
        "Initial cash",
        "Volume participation",
        "Commission",
        "Slippage",
        "Model and strategy parameters",
    ):
        provenance_table.get_by_role("rowheader", name=field, exact=True).wait_for(
            state="visible", timeout=30000
        )
    fill_history = page.locator(".bt-chart").filter(
        has=page.get_by_role("heading", name="Order outcomes")
    )
    fill_history.get_by_role("heading", name="Order outcomes").wait_for(timeout=30000)
    if fill_history.locator("tbody tr").count():
        fill_history.get_by_role("region", name="Backtest order outcomes", exact=True).wait_for(
            timeout=30000
        )
    elif not fill_history.get_by_text("No fills in this run.", exact=True).is_visible():
        raise RuntimeError("Completed backtest showed neither fill rows nor its empty state.")
    export_path = page.get_by_role("link", name="Download JSON").get_attribute("href")
    if export_path is None or not export_path.endswith(f"/api/backtests/{job_id}/export"):
        raise RuntimeError("Completed backtest has no persisted export link.")
    return export_path


def should_fail_t042_dashboard_history(request, base_url: str) -> bool:
    parsed = urlsplit(request.url)
    expected = urlsplit(base_url)
    return (
        parsed.scheme == expected.scheme
        and parsed.netloc == expected.netloc
        and request.method == "GET"
        and parsed.path == "/api/backtests"
        and not parsed.query
    )


def t042_external_request_evidence(request) -> dict[str, str | None]:
    return {"method": request.method, "hostname": urlsplit(request.url).hostname}


def run_t048_backtest_job_lifecycle(
    page,
    *,
    source_revision: str,
    process,
    env: dict[str, str],
    log_path: Path,
    service_cli: str | None,
    t042_dashboard_persistence: bool = False,
    managed_t042_packaged: bool = False,
):
    """Exercise T048 jobs against an exact-SHA service and generated data only."""
    external_browser_requests = []
    broker_order_requests = []
    t042_network_guard = None
    if t042_dashboard_persistence:
        if env.get("QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS") != "1":
            raise RuntimeError("T042 requires provider credential lookups to be disabled.")

        def guard_t042_browser_request(route) -> None:
            request = route.request
            parsed = urlsplit(request.url)
            if (
                parsed.scheme in {"http", "https"}
                and parsed.netloc != urlsplit(BASE_URL).netloc
            ):
                external_browser_requests.append(t042_external_request_evidence(request))
                route.abort()
                return
            if (
                request.method == "POST"
                and parsed.path.startswith("/api/paper-trading/")
                and parsed.path.rsplit("/", 1)[-1] in {"orders", "cancel"}
            ):
                broker_order_requests.append(
                    {"method": request.method, "path": parsed.path}
                )
                route.abort()
                return
            route.continue_()

        t042_network_guard = guard_t042_browser_request
        page.route("**/*", t042_network_guard)

    demo = page.request.post(
        f"{BASE_URL}/api/market-data/demo",
        params={
            "symbol": "QLT048",
            "start": T048_BACKTEST_START.isoformat(),
            "end": T048_BACKTEST_END.isoformat(),
        },
        timeout=30000,
    )
    if (
        demo.status != 200
        or demo.json().get("provider") != "synthetic"
        or demo.json().get("license") != "generated"
    ):
        raise RuntimeError("T048 requires generated-only market data.")
    strategy = demo.json()["strategy"]
    page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
    page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
    page.get_by_role("link", name="Backtesting").click()
    wait_for_main_heading(page, "Backtesting")
    page.locator("#bt-strategy").select_option(str(strategy["id"]))
    dates = page.locator('.bt-fields input[type="date"]')

    submissions = []

    def count_submission(request) -> None:
        if request.method == "POST" and urlsplit(request.url).path == "/api/backtests":
            submissions.append(request)

    page.on("request", count_submission)
    result_reads = {"count": 0}

    def fail_first_result(route) -> None:
        fail_first_backtest_result_read(
            route, result_reads, fallback=t042_dashboard_persistence
        )

    result_route = "**/api/backtests/*/result"
    page.route(result_route, fail_first_result)

    dates.nth(0).fill(T048_BACKTEST_START.isoformat())
    dates.nth(1).fill(T048_BACKTEST_END.isoformat())
    with page.expect_response(
        lambda response: response_matches(response, "/api/backtests", "POST"),
        timeout=30000,
    ) as completed_response:
        page.get_by_role("button", name="Run backtest").click()
    completed_submission = completed_response.value.json()
    if completed_response.value.status != 202 or completed_submission.get("status") != "queued":
        raise RuntimeError("Generated backtest was not accepted as a queued job.")
    completed_id = completed_submission["id"]

    def observe_job(job_id: int, expected: str) -> tuple[dict, list[dict]]:
        deadline = time.monotonic() + 180
        observations = []
        while time.monotonic() < deadline:
            response = page.request.get(f"{BASE_URL}/api/backtests/{job_id}", timeout=10000)
            if response.status != 200:
                raise RuntimeError(f"T048 job {job_id} lookup failed: HTTP {response.status}.")
            job = response.json()
            completed = job.get("completed_sessions")
            total = job.get("total_sessions")
            if (
                type(completed) is int
                and type(total) is int
                and total > 0
                and 0 <= completed <= total
            ):
                observations.append({"completed": completed, "total": total})
            if job.get("status") in {"completed", "failed"}:
                if job["status"] != expected:
                    raise RuntimeError(
                        f"T048 job {job_id} ended {job['status']}; expected {expected}."
                    )
                return job, observations
            page.wait_for_timeout(100)
        raise RuntimeError(f"T048 job {job_id} did not reach {expected}.")

    completed_job, progress = observe_job(completed_id, "completed")
    wait_for_completed_status(page, completed_id)
    if (
        completed_job.get("phase") != "completed"
        or type(completed_job.get("total_sessions")) is not int
        or completed_job["total_sessions"] <= 0
        or completed_job.get("completed_sessions") != completed_job.get("total_sessions")
        or not progress
    ):
        raise RuntimeError("T048 completed job lacks measured session progress.")
    result_error = page.get_by_role("region", name="Backtest jobs and results").get_by_role(
        "alert"
    ).filter(has_text="Temporary result read failure.")
    result_error.wait_for(timeout=30000)
    page.get_by_role("region", name="Backtest jobs and results").get_by_role(
        "button", name="Retry result", exact=True
    ).click()
    page.get_by_role("heading", name="Performance").wait_for(timeout=30000)
    if result_reads["count"] < 2 or len(submissions) != 1:
        raise RuntimeError(
            "T048 result retry did not recover without resubmission."
        )
    page.unroute(result_route, fail_first_result)
    result_response = page.request.get(
        f"{BASE_URL}/api/backtests/{completed_id}/result", timeout=30000
    )
    export_response = page.request.get(
        f"{BASE_URL}/api/backtests/{completed_id}/export", timeout=30000
    )
    if result_response.status != 200 or export_response.status != 200:
        raise RuntimeError("T048 completed result or JSON export is unavailable.")
    result_bytes, export_bytes = result_response.body(), export_response.body()
    result_sha256 = hashlib.sha256(result_bytes).hexdigest()
    export_sha256 = hashlib.sha256(export_bytes).hexdigest()
    if result_sha256 != export_sha256:
        raise RuntimeError("T048 JSON export SHA-256 does not match the stored result.")
    artifact = result_response.json()
    manifest = artifact.get("manifest", {})
    if (
        artifact.get("run_id") != completed_job.get("artifact_id")
        or manifest.get("provider_labels") != ["synthetic"]
        or manifest.get("license_labels") != ["generated"]
        or manifest.get("data_origins") != ["synthetic_generated"]
    ):
        raise RuntimeError("T048 completed result is not tied to the generated-only job.")

    dates.nth(0).fill(T048_FAILED_BACKTEST_START.isoformat())
    dates.nth(1).fill(T048_FAILED_BACKTEST_END.isoformat())
    with page.expect_response(
        lambda response: response_matches(response, "/api/backtests", "POST"),
        timeout=30000,
    ) as failed_response:
        page.get_by_role("button", name="Run backtest").click()
    failed_submission = failed_response.value.json()
    if failed_response.value.status != 202 or failed_submission.get("status") != "queued":
        raise RuntimeError("Generated failure case was not accepted as a queued job.")
    failed_id = failed_submission["id"]
    failed_job, _ = observe_job(failed_id, "failed")
    history = page.get_by_role("region", name="Backtest jobs and results")
    history.get_by_text(f"Run #{failed_id} · failed", exact=True).wait_for(timeout=30000)
    history.get_by_role("alert").filter(has_text=T048_SAFE_FAILURE).wait_for(timeout=30000)
    if (
        failed_job.get("phase") != "failed"
        or failed_job.get("error") != T048_SAFE_FAILURE
        or len(submissions) != 2
    ):
        raise RuntimeError("T048 failed job did not expose only its allowlisted error.")

    process = restart_smoke_api(
        process,
        env=env,
        log_path=log_path,
        service_cli=service_cli,
        managed_t042_packaged=managed_t042_packaged,
    )
    page.reload(wait_until="domcontentloaded", timeout=30000)
    page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
    failed_detail = page.request.get(f"{BASE_URL}/api/backtests/{failed_id}", timeout=30000)
    completed_detail = page.request.get(
        f"{BASE_URL}/api/backtests/{completed_id}", timeout=30000
    )
    restarted_result = page.request.get(
        f"{BASE_URL}/api/backtests/{completed_id}/result", timeout=30000
    )
    restarted_export = page.request.get(
        f"{BASE_URL}/api/backtests/{completed_id}/export", timeout=30000
    )
    if (
        failed_detail.status != 200
        or failed_detail.json().get("status") != "failed"
        or failed_detail.json().get("error") != T048_SAFE_FAILURE
        or completed_detail.status != 200
        or completed_detail.json().get("status") != "completed"
        or completed_detail.json().get("artifact_id") != artifact.get("run_id")
        or restarted_result.status != 200
        or restarted_export.status != 200
        or hashlib.sha256(restarted_result.body()).hexdigest() != result_sha256
        or hashlib.sha256(restarted_export.body()).hexdigest() != export_sha256
        or len(submissions) != 2
    ):
        raise RuntimeError("T048 completed or failed job did not persist across restart.")
    run_select = history.locator(".bt-job-select select")
    run_select.wait_for(timeout=30000)
    run_select.select_option(str(failed_id))
    history.get_by_role("alert").filter(has_text=T048_SAFE_FAILURE).wait_for(timeout=30000)
    run_select.select_option(str(completed_id))
    history.get_by_role("heading", name="Performance").wait_for(timeout=30000)
    assert_completed_backtest_ui(page, completed_id)
    if t042_dashboard_persistence:
        run_t042_dashboard_persistence(
            page,
            source_revision=source_revision,
            completed_id=completed_id,
            failed_id=failed_id,
            artifact=artifact,
            result_sha256=result_sha256,
            safe_failure=T048_SAFE_FAILURE,
            backtest_submissions=len(submissions),
            external_browser_requests=external_browser_requests,
            broker_order_requests=broker_order_requests,
            network_guard=t042_network_guard,
        )
    page.remove_listener("request", count_submission)
    print(
        json.dumps(
            {
                "source_sha": source_revision,
                "synthetic_only": True,
                "completed_job_id": completed_id,
                "failed_job_id": failed_id,
                "completed_sessions": completed_job["completed_sessions"],
                "total_sessions": completed_job["total_sessions"],
                "safe_failure": T048_SAFE_FAILURE,
                "result_sha256": result_sha256,
                "export_sha256": export_sha256,
                "restart_persistence": True,
                "backtest_submissions": len(submissions),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return process


def run_t042_dashboard_persistence(
    page,
    *,
    source_revision: str,
    completed_id: int,
    failed_id: int,
    artifact: dict,
    result_sha256: str,
    safe_failure: str,
    backtest_submissions: int,
    external_browser_requests: list,
    broker_order_requests: list,
    network_guard,
) -> None:
    if __package__:
        from . import colab_browser_targeted as targeted
    else:
        import colab_browser_targeted as targeted

    history_failures = []

    def fail_unfiltered_history(route) -> None:
        if not should_fail_t042_dashboard_history(route.request, BASE_URL):
            route.fallback()
            return
        parsed = urlsplit(route.request.url)
        history_failures.append(
            {
                "method": route.request.method,
                "path": parsed.path,
                "query": parsed.query,
                "status": 503,
            }
        )
        route.fulfill(
            status=503,
            content_type="application/json",
            body=json.dumps({"detail": "T042 injected recent history failure."}),
        )

    network_events = []
    dashboard_checks = []
    persisted_summaries = []

    def verify_history_failure(phase: str) -> None:
        failures_before = len(history_failures)
        page.route("**/api/backtests*", fail_unfiltered_history)
        try:
            page.get_by_role("region", name="Latest persisted backtest performance").get_by_role(
                "button", name="Refresh", exact=True
            ).click()
            dashboard_checks.append(
                targeted.check_t042_dashboard_persistence(
                    page,
                    BASE_URL,
                    (completed_id, artifact),
                    failed_id,
                    safe_failure,
                    history_failures,
                    network_events,
                )
            )
            if len(history_failures) != failures_before + 1:
                raise RuntimeError(
                    f"T042 expected one unfiltered history failure {phase}; "
                    f"observed {len(history_failures) - failures_before}."
                )
        finally:
            page.unroute("**/api/backtests*", fail_unfiltered_history)

    try:
        page.goto(f"{BASE_URL}/#overview", wait_until="domcontentloaded", timeout=30000)
        page.reload(wait_until="domcontentloaded", timeout=30000)
        page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
        page.get_by_role("heading", name="Overview", exact=True, level=1).wait_for(
            timeout=10000
        )
        persisted_summaries.append(
            targeted.check_dashboard_completed_backtest(
                page, BASE_URL, (completed_id, artifact), network_events
            )
        )
        verify_history_failure("after_api_restart")

        page.reload(wait_until="domcontentloaded", timeout=30000)
        page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
        page.get_by_role("heading", name="Overview", exact=True, level=1).wait_for(
            timeout=10000
        )
        persisted_summaries.append(
            targeted.check_dashboard_completed_backtest(
                page, BASE_URL, (completed_id, artifact), network_events
            )
        )
        verify_history_failure("after_reload")
        if persisted_summaries[0] != persisted_summaries[1]:
            raise RuntimeError("T042 Dashboard summary changed after page reload.")
        keyboard_navigation = [
            targeted.check_t042_mobile_keyboard_navigation(page, BASE_URL, width)
            for width in (320, 390)
        ]
        if external_browser_requests or broker_order_requests:
            raise RuntimeError(
                "T042 attempted an external browser request or broker order: "
                f"{external_browser_requests!r} {broker_order_requests!r}"
            )
        record = {
            "format": "quantlab-t042-dashboard-acceptance-v1",
            "source_sha": source_revision,
            "synthetic_only": True,
            "credential_lookups_disabled": True,
            "completed_backtest": {
                "job_id": completed_id,
                "run_id": artifact["run_id"],
                "result_sha256": result_sha256,
                "dashboard": dashboard_checks[1]["completed_run"],
                "api_restart_persistence": True,
                "page_reload_persistence": True,
            },
            "newer_failed_backtest": dashboard_checks[1]["newer_failed_run"],
            "recent_backtest_history_failure": {
                "requests": history_failures,
                "summary_preserved": True,
            },
            "keyboard_navigation": keyboard_navigation,
            "external_browser_requests": len(external_browser_requests),
            "broker_order_requests": len(broker_order_requests),
            "backtest_submissions": backtest_submissions,
        }
        print(json.dumps(record, sort_keys=True, separators=(",", ":")))
    finally:
        page.unroute("**/api/backtests*", fail_unfiltered_history)
        if network_guard is not None:
            page.unroute("**/*", network_guard)


def model_backtest_receipt(
    source_revision: str,
    bundle_sha256: str,
    backtest_job_id: int,
    run_id: str,
    input_bars_sha256: str,
    holdout_start: date = SMOKE_HOLDOUT_START,
    holdout_end: date = SMOKE_HOLDOUT_END,
    bundle_source_sha: str | None = None,
    dataset_manifest_sha256: str | None = None,
) -> dict[str, object]:
    receipt = {
        "source_sha": source_revision,
        "bundle_source_sha": (
            source_revision if bundle_source_sha is None else bundle_source_sha
        ),
        "bundle_sha256": bundle_sha256,
        "synthetic_holdout_start": holdout_start.isoformat(),
        "synthetic_holdout_end": holdout_end.isoformat(),
        "backtest_job_id": backtest_job_id,
        "run_id": run_id,
        "input_bars_sha256": input_bars_sha256,
        "synthetic_only": True,
        "performance_claim": False,
    }
    if dataset_manifest_sha256 is not None:
        receipt["dataset_manifest_sha256"] = dataset_manifest_sha256
    return receipt


def _selected_signal_symbols(
    api_forecasts: dict[str, float], threshold: float, actual_weights: dict[str, float]
) -> set[str]:
    if (
        not isinstance(api_forecasts, dict)
        or not isinstance(threshold, (int, float))
        or isinstance(threshold, bool)
        or not isfinite(threshold)
        or not isinstance(actual_weights, dict)
    ):
        raise RuntimeError("Persisted signal-selection inputs are invalid.")
    for symbol, forecast in api_forecasts.items():
        if (
            not isinstance(symbol, str)
            or not symbol
            or not isinstance(forecast, (int, float))
            or isinstance(forecast, bool)
            or not isfinite(forecast)
        ):
            raise RuntimeError("API forecasts must have unique symbols and finite values.")
    for symbol, weight in actual_weights.items():
        if (
            not isinstance(symbol, str)
            or not symbol
            or not isinstance(weight, (int, float))
            or isinstance(weight, bool)
            or not isfinite(weight)
            or not 0 <= weight <= 1
        ):
            raise RuntimeError("Persisted pre-event actual weights are invalid.")
    if set(actual_weights) - set(api_forecasts):
        raise RuntimeError("Held positions lack API forecasts for the event session.")
    return {
        symbol
        for symbol, forecast in api_forecasts.items()
        if forecast > threshold or symbol in actual_weights
    }


def _validate_event_signal_selection(
    api_forecasts: dict[str, float], event: dict, threshold: float
) -> None:
    if not isinstance(event, dict):
        raise RuntimeError("Persisted model event is invalid.")
    actual_weights = event.get("actual_weights")
    selected_symbols = _selected_signal_symbols(api_forecasts, threshold, actual_weights)
    signals = event.get("signals")
    if not isinstance(signals, list) or any(not isinstance(row, dict) for row in signals):
        raise RuntimeError("Persisted model event signal rows are invalid.")
    if any(not isinstance(row.get("symbol"), str) for row in signals):
        raise RuntimeError("Persisted model event signal symbols are invalid.")
    signal_by_symbol = {row.get("symbol"): row for row in signals}
    if (
        len(signal_by_symbol) != len(signals)
        or set(signal_by_symbol) != selected_symbols
        or any(
            not isinstance(row.get("expected_absolute_return_5d"), (int, float))
            or isinstance(row.get("expected_absolute_return_5d"), bool)
            or not isfinite(row["expected_absolute_return_5d"])
            or not isclose(
                api_forecasts[symbol],
                row["expected_absolute_return_5d"],
                rel_tol=1e-12,
                abs_tol=1e-12,
            )
            for symbol, row in signal_by_symbol.items()
        )
    ):
        raise RuntimeError(
            "Persisted event signals do not match threshold and held-position selection."
        )


def _validate_registered_model_event_forecasts(
    page,
    events: object,
    *,
    model_id: str,
    expected_bundle_version: str,
    strategy_config: dict,
) -> None:
    eligible_by_session = strategy_config.get("eligible_symbols_by_session")
    threshold = strategy_config.get("threshold")
    if (
        not isinstance(events, list)
        or not isinstance(eligible_by_session, dict)
        or not isinstance(threshold, (int, float))
        or isinstance(threshold, bool)
        or not isfinite(threshold)
    ):
        raise RuntimeError("Persisted model event inference inputs are invalid.")
    for event in events:
        if not isinstance(event, dict):
            raise RuntimeError("Persisted model event eligibility is invalid.")
        signal_session = event.get("signal_session")
        if not isinstance(signal_session, str):
            raise RuntimeError("Persisted model event eligibility is invalid.")
        eligible_symbols = eligible_by_session.get(signal_session)
        if (
            not isinstance(eligible_symbols, list)
            or not eligible_symbols
            or any(not isinstance(symbol, str) for symbol in eligible_symbols)
            or len(eligible_symbols) != len(set(eligible_symbols))
        ):
            raise RuntimeError("Persisted model event eligibility is invalid.")
        prediction_response = page.request.post(
            f"{BASE_URL}/api/models/{model_id}/predict",
            data={
                "as_of": signal_session,
                "eligible_symbols": eligible_symbols,
                "eligibility_source": "synthetic browser smoke",
            },
            timeout=30000,
        )
        if prediction_response.status != 200:
            raise RuntimeError(
                "Registered Ridge event inference failed: "
                f"HTTP {prediction_response.status}."
            )
        inference = prediction_response.json()
        if (
            not isinstance(inference, dict)
            or inference.get("artifact_id") != model_id
            or inference.get("model_type") != "ridge"
            or inference.get("model_version") != expected_bundle_version
            or inference.get("target") != "absolute_five_session_open_to_open_return"
            or inference.get("signal_session") != signal_session
            or inference.get("forecast_only") is not True
            or inference.get("orders_created") is not False
        ):
            raise RuntimeError("Registered Ridge inference response metadata is invalid.")
        prediction_rows = inference.get("predictions")
        if not isinstance(prediction_rows, list) or any(
            not isinstance(row, dict) for row in prediction_rows
        ):
            raise RuntimeError("Registered Ridge inference forecast rows are invalid.")
        api_forecasts = {}
        for row in prediction_rows:
            symbol = row.get("symbol")
            forecast = row.get("expected_absolute_return_5d")
            if (
                not isinstance(symbol, str)
                or not symbol
                or symbol in api_forecasts
                or not isinstance(forecast, (int, float))
                or isinstance(forecast, bool)
                or not isfinite(forecast)
            ):
                raise RuntimeError(
                    "Registered Ridge inference forecasts are duplicated or non-finite."
                )
            api_forecasts[symbol] = forecast
        if set(api_forecasts) != set(eligible_symbols):
            raise RuntimeError(
                "Registered Ridge inference does not cover the full eligible universe."
            )
        _validate_event_signal_selection(api_forecasts, event, threshold)


def _daily_ohlcv_from_payload(row: dict):
    from quantlab_core import CorporateActionEvent, DailyOHLCV

    if not isinstance(row, dict) or not isinstance(row.get("symbol"), str):
        raise ValueError("market-data payload must contain a symbol")
    session_text = row.get("session")
    if not isinstance(session_text, str):
        raise ValueError("market-data payload must contain an ISO session")
    session = date.fromisoformat(session_text)
    if session.isoformat() != session_text:
        raise ValueError("market-data payload session is not canonical")
    numeric_fields = (
        "open",
        "high",
        "low",
        "close",
        "volume",
        "adjusted_open",
        "adjusted_high",
        "adjusted_low",
        "adjusted_close",
        "adjusted_volume",
        "dividend_cash",
        "split_factor",
    )
    required_numeric_fields = {
        "open",
        "high",
        "low",
        "close",
        "volume",
        "dividend_cash",
        "split_factor",
    }
    values = {}
    for field in numeric_fields:
        value = row.get(field)
        if value is None and field not in required_numeric_fields:
            values[field] = None
            continue
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not isfinite(value)
        ):
            raise ValueError(f"market-data payload field {field} is not finite numeric data")
        values[field] = float(value)
    provenance_fields = ("provider", "license", "data_origin", "corporate_actions_status")
    if any(field not in row for field in provenance_fields):
        raise ValueError("market-data payload is missing bar provenance labels")
    for field in provenance_fields:
        if not isinstance(row[field], str):
            raise ValueError(f"market-data payload field {field} must be text")
    raw_events = row.get("corporate_action_events", [])
    if not isinstance(raw_events, list) or any(not isinstance(event, dict) for event in raw_events):
        raise ValueError("market-data payload corporate-action events are invalid")
    events = tuple(
        CorporateActionEvent(
            event["event_id"],
            event["action_type"],
            date.fromisoformat(event["process_date"]),
            date.fromisoformat(event["effective_date"]),
            event["record_sha256"],
        )
        for event in raw_events
    )
    attestation = row.get("operator_rights_attestation")
    if attestation is not None and not isinstance(attestation, dict):
        raise ValueError("market-data payload rights attestation is invalid")
    rights_review_json = (
        json.dumps(
            attestation,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        if attestation is not None
        else None
    )
    synthetic_provenance_json = row.get("synthetic_provenance_json")
    if synthetic_provenance_json is not None and not isinstance(synthetic_provenance_json, str):
        raise ValueError("market-data payload synthetic provenance is invalid")
    return DailyOHLCV(
        symbol=row["symbol"],
        session=session,
        **values,
        provider=row["provider"],
        license=row["license"],
        rights_review_json=rights_review_json,
        data_origin=row["data_origin"],
        corporate_actions_status=row["corporate_actions_status"],
        corporate_action_events=events,
        synthetic_provenance_json=synthetic_provenance_json,
    )


def validate_model_dataset_lineage(
    parameters: dict,
    *,
    expected_manifest: dict[str, object],
    expected_manifest_sha256: str,
) -> None:
    if not isinstance(parameters, dict) or not isinstance(expected_manifest, dict):
        raise RuntimeError("Registered model dataset lineage is invalid.")
    try:
        expected_bytes = _canonical_dataset_manifest_bytes(expected_manifest)
        actual_manifest = parameters.get("model_dataset_manifest")
        actual_bytes = (
            _canonical_dataset_manifest_bytes(actual_manifest)
            if isinstance(actual_manifest, dict)
            else None
        )
        expected_review_bytes = _canonical_dataset_manifest_bytes(
            expected_manifest.get("license_review")
        )
        actual_review_bytes = _canonical_dataset_manifest_bytes(
            parameters.get("model_dataset_license_review")
        )
    except (RecursionError, TypeError, ValueError) as error:
        raise RuntimeError("Registered model dataset lineage is invalid.") from error
    expected_digest = hashlib.sha256(expected_bytes).hexdigest()
    if (
        expected_manifest.get("provider") != "synthetic"
        or expected_digest != expected_manifest_sha256
        or parameters.get("model_dataset_provider") != "synthetic"
        or parameters.get("model_dataset_provider") != expected_manifest.get("provider")
        or parameters.get("model_dataset_manifest_sha256") != expected_digest
        or actual_bytes != expected_bytes
        or "model_dataset_license_review" not in parameters
        or actual_review_bytes != expected_review_bytes
        or parameters.get("model_provenance_verified") is not False
    ):
        raise RuntimeError("Registered model dataset lineage is invalid.")


def validate_model_backtest_artifact(
    artifact: dict,
    *,
    source_revision: str,
    model_id: str,
    expected_bundle_version: str,
    start: date,
    end: date,
    holdout_start: date = SMOKE_HOLDOUT_START,
    holdout_end: date = SMOKE_HOLDOUT_END,
    require_post_holdout: bool = False,
    expected_dataset_manifest: dict[str, object] | None = None,
    expected_dataset_manifest_sha256: str | None = None,
    strategy_config: dict,
    eligible_symbols_by_session: dict[str, list[str]],
    bars: list[dict],
) -> None:
    """Check the registered-model synthetic vertical against its persisted inputs."""
    from dataclasses import asdict

    from quantlab_core import (
        DailyBacktestSnapshot,
        DailyOHLCV,
        ExpectedReturns,
        HistoricalBacktestResult,
        PortfolioConstraints,
        PortfolioLedger,
        RebalanceEvent,
        SimulatedOrderFill,
        SymbolSignal,
        TransactionCostModel,
        analyze_backtest,
        average_daily_dollar_volume,
        build_point_in_time_features,
        estimate_5d_covariance_with_inputs,
        input_bars_sha256,
        momentum_baseline_predictions,
        next_xnys_session,
        optimize_portfolio,
        previous_xnys_session,
        run_historical_backtest,
        weekly_rebalance_sessions,
        xnys_sessions,
    )

    manifest = artifact.get("manifest", {})
    parameters = manifest.get("parameters", {})
    result = artifact.get("result", {})
    performance = artifact.get("performance", {})
    try:
        result_payload_sha256 = hashlib.sha256(
            json.dumps(
                {"result": result, "performance": performance},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        manifest_sha256 = hashlib.sha256(
            json.dumps(
                manifest,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
    except (TypeError, ValueError) as error:
        raise RuntimeError(
            "Model backtest manifest or result payload is not canonical JSON."
        ) from error
    if (
        manifest.get("result_payload_sha256") != result_payload_sha256
        or artifact.get("run_id") != manifest_sha256
    ):
        raise RuntimeError("Model backtest manifest or result payload hash is invalid.")
    valid_window = (
        holdout_end < start <= end <= SMOKE_HOLDOUT_END
        if require_post_holdout
        else holdout_start <= start <= end <= holdout_end
    )
    if not valid_window:
        raise RuntimeError("Model backtest request is outside its declared holdout.")
    expected_metadata = {
        "manifest.code_revision": source_revision,
        "parameters.prediction_model": "registered",
        "parameters.model_artifact_id": model_id,
        "parameters.model_type": "ridge",
        "parameters.model_target": "absolute_five_session_open_to_open_return",
        "parameters.model_registry_version": 1,
        "parameters.model_bundle_version": expected_bundle_version,
        "parameters.benchmark_forecast_model": "momentum_baseline",
    }
    actual_metadata = {
        "manifest.code_revision": manifest.get("code_revision"),
        **{f"parameters.{key}": parameters.get(key) for key in (
            "prediction_model",
            "model_artifact_id",
            "model_type",
            "model_target",
            "model_registry_version",
            "model_bundle_version",
            "benchmark_forecast_model",
        )},
    }
    metadata_mismatches = {
        key: {"expected": expected, "actual": actual_metadata[key]}
        for key, expected in expected_metadata.items()
        if actual_metadata[key] != expected
    }
    if metadata_mismatches:
        raise RuntimeError(
            "Model backtest source or registered-model metadata is invalid: "
            f"{json.dumps(metadata_mismatches, sort_keys=True)}"
        )
    if not isinstance(strategy_config, dict):
        raise RuntimeError("Persisted model strategy configuration is invalid.")
    try:
        strategy_config_sha256 = hashlib.sha256(
            json.dumps(
                strategy_config,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        ).hexdigest()
    except (TypeError, ValueError) as error:
        raise RuntimeError(
            "Persisted model strategy configuration is not canonical JSON."
        ) from error
    expected_config_parameters = {
        "allocation_method": strategy_config.get("allocation_method"),
        "threshold": strategy_config.get("threshold"),
        "max_weight": strategy_config.get("max_weight"),
        "risk_aversion": strategy_config.get("risk_aversion"),
        "turnover_penalty": strategy_config.get("turnover_penalty"),
        "min_cash_weight": strategy_config.get("min_cash_weight"),
    }
    if "symbol_max_weights" in strategy_config:
        expected_config_parameters["symbol_max_weights"] = strategy_config["symbol_max_weights"]
    if "max_sector_exposure" in strategy_config:
        expected_config_parameters["max_sector_exposure"] = strategy_config[
            "max_sector_exposure"
        ]
    if (
        strategy_config_sha256 != parameters.get("strategy_config_sha256")
        or strategy_config.get("allocation_method") != "mean_variance"
        or any(parameters.get(key) != value for key, value in expected_config_parameters.items())
    ):
        raise RuntimeError(
            "Model backtest strategy snapshot does not match the persisted strategy."
        )
    configured_eligibility = strategy_config.get("eligible_symbols_by_session")
    if (
        not isinstance(configured_eligibility, dict)
        or eligible_symbols_by_session != configured_eligibility
    ):
        raise RuntimeError(
            "Model backtest eligibility does not match the persisted strategy snapshot."
        )
    if (expected_dataset_manifest is None) != (
        expected_dataset_manifest_sha256 is None
    ):
        raise RuntimeError("Expected registered model dataset lineage is incomplete.")
    if expected_dataset_manifest is not None:
        validate_model_dataset_lineage(
            parameters,
            expected_manifest=expected_dataset_manifest,
            expected_manifest_sha256=expected_dataset_manifest_sha256,
        )
    if (
        manifest.get("provider_labels") != ["synthetic"]
        or manifest.get("license_labels") != ["generated"]
        or not isinstance(manifest.get("data_origins"), list)
        or "synthetic_generated" not in manifest.get("data_origins", [])
        or manifest.get("operator_rights_attestations")
        or not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get("input_bars_sha256", "")))
    ):
        raise RuntimeError("Model backtest input provenance or fingerprint is invalid.")
    daily = result.get("daily", [])
    ledger = result.get("final_ledger", {})
    fills = ledger.get("fills", []) if isinstance(ledger, dict) else None
    events = manifest.get("events", [])
    if (
        not isinstance(daily, list)
        or not daily
        or any(not isinstance(row, dict) for row in daily)
        or not isinstance(ledger, dict)
        or not isinstance(fills, list)
        or not isinstance(events, list)
        or not events
    ):
        raise RuntimeError("Model backtest lacks valid daily results, events, or ledger.")
    sessions = [row.get("session") for row in daily]
    if (
        not all(isinstance(session, str) for session in sessions)
        or len(sessions) != len(set(sessions))
        or not fills
    ):
        raise RuntimeError("Model backtest lacks daily results, target forecasts, or fills.")
    if not isinstance(eligible_symbols_by_session, dict):
        raise RuntimeError("Model backtest eligibility map is invalid.")
    expected_rebalances = [
        session.isoformat() for session in weekly_rebalance_sessions(start, end)
    ]
    actual_rebalances = [
        event.get("signal_session") if isinstance(event, dict) else None for event in events
    ]
    if actual_rebalances != expected_rebalances:
        raise RuntimeError(
            "Model backtest does not include exactly one event for "
            "every scheduled weekly rebalance."
        )
    eligible_symbols_by_execution_session: dict[str, set[str]] = {}
    rebalance_events: list[RebalanceEvent] = []
    for event in events:
        if not isinstance(event, dict):
            raise RuntimeError("Model backtest event record is invalid.")
        signal_session = event.get("signal_session")
        eligible_symbols = (
            eligible_symbols_by_session.get(signal_session)
            if isinstance(signal_session, str)
            else None
        )
        execution_session = event.get("execution_session")
        signals = event.get("signals")
        if not isinstance(signals, list) or any(
            not isinstance(signal, dict) for signal in signals
        ):
            raise RuntimeError("Model backtest forecast rows are invalid.")
        signal_symbols = [signal.get("symbol") for signal in signals]
        if (
            not isinstance(signal_session, str)
            or not isinstance(eligible_symbols, list)
            or not eligible_symbols
            or any(not isinstance(symbol, str) for symbol in eligible_symbols)
            or len(eligible_symbols) != len(set(eligible_symbols))
            or not isinstance(signals, list)
            or any(not isinstance(symbol, str) for symbol in signal_symbols)
            or len(signal_symbols) != len(set(signal_symbols))
            or not set(signal_symbols) <= set(eligible_symbols)
            or not isinstance(execution_session, str)
        ):
            raise RuntimeError(
                "Model backtest selected signal rows are invalid for the saved eligible universe."
            )
        try:
            if date.fromisoformat(execution_session).isoformat() != execution_session:
                raise ValueError
        except ValueError as error:
            raise RuntimeError(
                "Model backtest execution session is not a canonical date."
            ) from error
        eligible_symbols_by_execution_session[execution_session] = set(eligible_symbols)
        forecast_fields = (
            "expected_absolute_return_5d",
            "expected_benchmark_return_5d",
            "expected_excess_return_5d",
        )
        if any(
            not isinstance(signal.get(field), (int, float))
            or isinstance(signal.get(field), bool)
            or not isfinite(signal[field])
            for signal in signals
            for field in forecast_fields
        ):
            raise RuntimeError("Model backtest forecast is missing or non-finite.")
        if any(
            not isclose(
                signal["expected_excess_return_5d"],
                signal["expected_absolute_return_5d"]
                - signal["expected_benchmark_return_5d"],
                rel_tol=1e-9,
                abs_tol=1e-12,
            )
            for signal in signals
        ):
            raise RuntimeError("Model backtest excess forecasts do not reconcile to components.")
        raw_weights = event.get("weights")
        cash_weight = event.get("cash_weight")
        if (
            not isinstance(raw_weights, dict)
            or not isinstance(cash_weight, (int, float))
            or isinstance(cash_weight, bool)
            or not isfinite(cash_weight)
            or set(raw_weights) - set(signal_symbols)
        ):
            raise RuntimeError("Model backtest target weights do not match saved forecasts.")
        try:
            rebalance_events.append(
                RebalanceEvent(
                    date.fromisoformat(signal_session),
                    date.fromisoformat(execution_session),
                    tuple(
                        SymbolSignal(
                            signal["symbol"],
                            signal["expected_absolute_return_5d"],
                            signal["expected_benchmark_return_5d"],
                            signal["expected_excess_return_5d"],
                        )
                        for signal in signals
                    ),
                    raw_weights,
                    cash_weight,
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("Model backtest target event is invalid.") from error
    if any(
        event.get("execution_session")
        != next_xnys_session(date.fromisoformat(event["signal_session"])).isoformat()
        for event in events
    ):
        raise RuntimeError("Model backtest does not execute on the next XNYS session.")
    execution_sessions = {event["execution_session"] for event in events}
    last_execution_session = max(date.fromisoformat(session) for session in execution_sessions)
    expected_daily_sessions = [
        session.isoformat() for session in xnys_sessions(start, last_execution_session)
    ]
    if sessions != expected_daily_sessions:
        raise RuntimeError(
            "Model backtest daily snapshots do not cover every consecutive XNYS session."
        )
    if not isinstance(bars, list) or any(not isinstance(row, dict) for row in bars):
        raise RuntimeError("Model backtest verification bars are invalid.")
    try:
        source_bars = tuple(_daily_ohlcv_from_payload(row) for row in bars)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise RuntimeError(
            "Model backtest source history cannot be reconstructed exactly."
        ) from error
    if any(
        bar.provider != "synthetic"
        or bar.license != "generated"
        or bar.data_origin != "synthetic_generated"
        or bar.synthetic_provenance_json is None
        for bar in source_bars
    ):
        raise RuntimeError("Model backtest source history lacks synthetic provenance.")
    bars_by_key = {(row.get("symbol"), row.get("session")): row for row in bars}
    if len(bars_by_key) != len(bars):
        raise RuntimeError("Model backtest verification bars contain duplicate symbol sessions.")
    if not bars_by_key or not any(symbol == "SPY" for symbol, _ in bars_by_key):
        raise RuntimeError("Model backtest verification bars lack the SPY benchmark.")
    try:
        backtest_sessions = xnys_sessions(start, end)
        previous_session = previous_xnys_session(start)
        warmup_sessions = xnys_sessions(
            previous_session - timedelta(days=365), start - timedelta(days=1)
        )[-200:]
        feature_sessions = (*warmup_sessions, *backtest_sessions)
        if not backtest_sessions or not warmup_sessions:
            raise ValueError("feature sessions are incomplete")
        membership = {}
        for session in feature_sessions:
            values = eligible_symbols_by_session.get(session.isoformat())
            if (
                not isinstance(values, list)
                or not values
                or any(not isinstance(symbol, str) for symbol in values)
                or len(values) != len(set(values))
            ):
                raise ValueError("eligible symbols are incomplete")
            membership[session] = tuple(values)
        source_symbols = {symbol for values in membership.values() for symbol in values} | {"SPY"}
        needs_optimizer_history = parameters.get("allocation_method") == "mean_variance" and bool(
            weekly_rebalance_sessions(start, end)
        )
        history_start = (
            date(start.year - 7, 1, 1) if needs_optimizer_history else min(feature_sessions)
        )
        data_end = next_xnys_session(end)
        if any(
            bar.symbol not in source_symbols or not history_start <= bar.session <= data_end
            for bar in source_bars
        ):
            raise ValueError("source bars fall outside the API writer request")
        feature_start = min(feature_sessions)
        feature_bars = tuple(
            bar for bar in source_bars if feature_start <= bar.session <= end
        )
        selected_bars = tuple(
            bar for bar in source_bars if feature_start <= bar.session <= last_execution_session
        )
        optimizer_symbols = {
            symbol
            for event in events
            for symbol in membership[date.fromisoformat(event["signal_session"])]
        }
        optimizer_bars = tuple(
            bar for bar in source_bars if bar.symbol in optimizer_symbols and bar.session <= end
        )
        covariance_input_bars = {}
        covariance_estimates = {}
        for event in events:
            if not event["signals"]:
                continue
            expected = ExpectedReturns(
                date.fromisoformat(event["signal_session"]),
                {
                    signal["symbol"]: signal["expected_absolute_return_5d"]
                    for signal in event["signals"]
                },
            )
            covariance, used_bars = estimate_5d_covariance_with_inputs(optimizer_bars, expected)
            covariance_estimates[expected.signal_session] = covariance
            covariance_input_bars.update(
                {(bar.symbol, bar.session): bar for bar in used_bars}
            )
        writer_bars = {
            (bar.symbol, bar.session): bar
            for bar in (*feature_bars, *selected_bars, *covariance_input_bars.values())
        }
        actual_input_digest = input_bars_sha256(writer_bars.values())
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise RuntimeError(
            "Model backtest writer input bars cannot be reconstructed from source history."
        ) from error
    if actual_input_digest != manifest.get("input_bars_sha256"):
        raise RuntimeError(
            "Model backtest input-bar fingerprint does not match the writer's exact source set."
        )
    try:
        features = build_point_in_time_features(feature_bars, membership)
        benchmark_forecasts = {
            (row["session"].isoformat(), row["symbol"]): row["expected_benchmark_return_5d"]
            for row in momentum_baseline_predictions(features).iter_rows(named=True)
        }
    except (TypeError, ValueError, OverflowError) as error:
        raise RuntimeError(
            "Model backtest momentum benchmark forecasts cannot be recomputed from source history."
        ) from error
    for event in events:
        for signal in event["signals"]:
            benchmark = benchmark_forecasts.get(
                (event["signal_session"], signal["symbol"])
            )
            saved_benchmark = signal["expected_benchmark_return_5d"]
            if (
                not isinstance(benchmark, (int, float))
                or isinstance(benchmark, bool)
                or not isfinite(benchmark)
                or not isclose(benchmark, saved_benchmark, rel_tol=1e-12, abs_tol=1e-12)
            ):
                raise RuntimeError(
                    "Model backtest event benchmark forecast does not match the momentum baseline."
                )
    for snapshot in daily:
        values = [snapshot.get("cash"), snapshot.get("equity")]
        positions = snapshot.get("positions", {})
        if any(
            not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value)
            for value in values
        ) or not isinstance(positions, dict):
            raise RuntimeError("Model backtest ledger contains non-finite or invalid values.")
        marked_equity = snapshot["cash"]
        for symbol, quantity in positions.items():
            bar = bars_by_key.get((symbol, snapshot["session"]))
            if (
                bar is None
                or not isinstance(quantity, (int, float))
                or isinstance(quantity, bool)
                or not isfinite(quantity)
                or not isinstance(bar.get("close"), (int, float))
                or isinstance(bar.get("close"), bool)
                or not isfinite(bar["close"])
            ):
                raise RuntimeError("Model backtest ledger cannot be marked to raw closes.")
            marked_equity += quantity * bar["close"]
        if not isclose(marked_equity, snapshot["equity"], rel_tol=1e-9, abs_tol=1e-6):
            raise RuntimeError(
                "Model backtest cash and positions do not reconcile to close equity."
            )
    if not isinstance(performance, dict):
        raise RuntimeError("Model backtest performance report is invalid.")
    benchmark_equity = performance.get("benchmark_equity", [])
    if (
        not isinstance(benchmark_equity, list)
        or not benchmark_equity
        or not performance.get("benchmark")
        or any(not isinstance(row, dict) for row in benchmark_equity)
        or [row.get("session") for row in benchmark_equity] != sessions
        or any(
            not isinstance(row.get("equity"), (int, float))
            or isinstance(row.get("equity"), bool)
            or not isfinite(row["equity"])
            for row in benchmark_equity
        )
    ):
        raise RuntimeError("Model backtest does not contain a finite, aligned SPY benchmark.")
    initial_cash = parameters.get("initial_cash")
    if (
        not isinstance(initial_cash, (int, float))
        or isinstance(initial_cash, bool)
        or not isfinite(initial_cash)
        or initial_cash <= 0
    ):
        raise RuntimeError("Model backtest initial cash is invalid for SPY benchmark checks.")
    first_spy_bar = bars_by_key.get(("SPY", sessions[0]))
    first_spy_close = first_spy_bar.get("adjusted_close") if first_spy_bar else None
    if (
        not isinstance(first_spy_close, (int, float))
        or isinstance(first_spy_close, bool)
        or not isfinite(first_spy_close)
        or first_spy_close <= 0
    ):
        raise RuntimeError("Model backtest is missing a valid first-session SPY adjusted close.")
    for point in benchmark_equity:
        session = point["session"]
        bar = bars_by_key.get(("SPY", session))
        adjusted_close = bar.get("adjusted_close") if bar else None
        if (
            not isinstance(adjusted_close, (int, float))
            or isinstance(adjusted_close, bool)
            or not isfinite(adjusted_close)
            or adjusted_close <= 0
            or not isclose(
                point["equity"],
                initial_cash * adjusted_close / first_spy_close,
                rel_tol=1e-9,
                abs_tol=1e-6,
            )
        ):
            raise RuntimeError(
                "Model backtest benchmark curve does not match SPY adjusted-close bars."
            )
    commission_bps = parameters.get("commission_bps")
    slippage_bps = parameters.get("slippage_bps")
    participation = parameters.get("participation_rate")
    if any(
        not isinstance(value, (int, float)) or isinstance(value, bool) or not isfinite(value)
        for value in (commission_bps, slippage_bps, participation)
    ):
        raise RuntimeError("Model backtest cost or participation parameters are invalid.")
    if not 0 <= participation <= 1:
        raise RuntimeError("Model backtest participation must be between zero and one.")
    try:
        cost_model = TransactionCostModel(commission_bps, slippage_bps)
    except (TypeError, ValueError) as error:
        raise RuntimeError(
            "Model backtest cost or participation parameters are invalid."
        ) from error

    corporate_actions = ledger.get("corporate_actions")
    if not isinstance(corporate_actions, list) or corporate_actions:
        raise RuntimeError("Synthetic model backtest unexpectedly contains corporate actions.")
    parsed_fills: list[tuple[SimulatedOrderFill, float, float]] = []
    order_ids: set[str] = set()
    previous_fill_session: date | None = None
    for entry in fills:
        if not isinstance(entry, dict) or not isinstance(entry.get("fill"), dict):
            raise RuntimeError("Model backtest fill record is invalid.")
        fill = entry["fill"]
        fill_session_text = fill.get("session")
        fill_symbol = fill.get("symbol")
        fill_order_id = fill.get("order_id")
        if (
            not isinstance(fill_session_text, str)
            or not isinstance(fill_symbol, str)
            or not isinstance(fill_order_id, str)
            or fill_order_id in order_ids
        ):
            raise RuntimeError("Model backtest fill record has invalid identity fields.")
        try:
            fill_session = date.fromisoformat(fill_session_text)
        except ValueError as error:
            raise RuntimeError("Model backtest fill session is invalid.") from error
        if (
            fill_session.isoformat() != fill_session_text
            or (previous_fill_session is not None and fill_session < previous_fill_session)
        ):
            raise RuntimeError("Model backtest fills are not in chronological session order.")
        order_ids.add(fill_order_id)
        previous_fill_session = fill_session
        bar = bars_by_key.get((fill_symbol, fill_session_text))
        quantity = fill.get("filled_quantity")
        requested = fill.get("requested_quantity")
        unfilled = fill.get("unfilled_quantity")
        price = fill.get("fill_price")
        if (
            bar is None
            or fill_session_text not in execution_sessions
            or fill_symbol
            not in eligible_symbols_by_execution_session.get(fill_session_text, set())
            or not isinstance(quantity, (int, float))
            or not isinstance(requested, (int, float))
            or not isinstance(unfilled, (int, float))
            or any(isinstance(value, bool) for value in (quantity, requested, unfilled))
            or not all(isfinite(value) for value in (quantity, requested, unfilled))
            or (quantity == 0 and price is not None)
            or (
                quantity > 0
                and (
                    not isinstance(price, (int, float))
                    or isinstance(price, bool)
                    or not isfinite(price)
                    or price <= 0
                )
            )
            or fill.get("session") not in execution_sessions
            or not isinstance(bar.get("volume"), (int, float))
            or isinstance(bar.get("volume"), bool)
            or not isfinite(bar["volume"])
            or bar["volume"] < 0
            or not isinstance(bar.get("open"), (int, float))
            or isinstance(bar.get("open"), bool)
            or not isfinite(bar["open"])
            or requested <= 0
            or quantity < 0
            or quantity > requested + 1e-9
            or not isclose(unfilled, requested - quantity, rel_tol=1e-9, abs_tol=1e-8)
            or quantity > bar["volume"] * participation + 1e-8
            or (
                quantity > 0
                and not isclose(price, bar["open"], rel_tol=1e-9, abs_tol=1e-8)
            )
            or fill.get("side") not in {"buy", "sell"}
        ):
            raise RuntimeError("Model backtest fill violates next-open or participation limits.")
        notional = quantity * price if quantity else 0.0
        typed_fill = SimulatedOrderFill(
            fill_order_id,
            fill_symbol,
            fill_session,
            fill["side"],
            requested,
            quantity,
            unfilled,
            price,
        )
        expected_fee = cost_model.estimate(typed_fill).total
        fee = entry.get("fee")
        cash_change = entry.get("cash_change")
        if (
            not isinstance(fee, (int, float))
            or isinstance(fee, bool)
            or not isfinite(fee)
            or not isclose(fee, expected_fee, rel_tol=1e-9, abs_tol=1e-8)
        ):
            raise RuntimeError("Model backtest fill commission and slippage do not reconcile.")
        expected_cash_change = (
            -(notional + expected_fee) if fill.get("side") == "buy" else notional - expected_fee
        )
        if (
            not isinstance(cash_change, (int, float))
            or isinstance(cash_change, bool)
            or not isfinite(cash_change)
            or not isclose(cash_change, expected_cash_change, rel_tol=1e-9, abs_tol=1e-8)
        ):
            raise RuntimeError("Model backtest fill cash change does not reconcile.")
        parsed_fills.append((typed_fill, fee, cash_change))

    def positions_match(serialized: object, expected: dict[str, float]) -> bool:
        if not isinstance(serialized, dict) or set(serialized) != set(expected):
            return False
        return all(
            isinstance(serialized[symbol], (int, float))
            and not isinstance(serialized[symbol], bool)
            and isfinite(serialized[symbol])
            and isclose(serialized[symbol], quantity, rel_tol=1e-9, abs_tol=1e-8)
            for symbol, quantity in expected.items()
        )

    def serialized_value_matches(actual: object, expected: float | None) -> bool:
        if expected is None:
            return actual is None
        return (
            isinstance(actual, (int, float))
            and not isinstance(actual, bool)
            and isfinite(actual)
            and isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-8)
        )

    reconstructed_ledger = PortfolioLedger(initial_cash)
    reconstructed_daily = []
    fill_index = 0
    for snapshot in daily:
        snapshot_session = date.fromisoformat(snapshot["session"])
        while (
            fill_index < len(parsed_fills)
            and parsed_fills[fill_index][0].session <= snapshot_session
        ):
            fill, fee, _ = parsed_fills[fill_index]
            try:
                reconstructed_ledger = reconstructed_ledger.apply_fill(fill, fee)
            except (TypeError, ValueError) as error:
                raise RuntimeError(
                    "Model backtest fills do not form a valid long-only ledger."
                ) from error
            fill_index += 1
        if (
            not isclose(
                snapshot["cash"], reconstructed_ledger.cash, rel_tol=1e-9, abs_tol=1e-8
            )
            or not positions_match(snapshot.get("positions"), dict(reconstructed_ledger.positions))
        ):
            raise RuntimeError("Model backtest daily cash and positions do not reconcile to fills.")
        reconstructed_daily.append(
            DailyBacktestSnapshot(
                snapshot_session,
                snapshot["equity"],
                snapshot["cash"],
                snapshot["positions"],
            )
        )
    if fill_index != len(parsed_fills):
        raise RuntimeError("Model backtest contains fills outside the daily result window.")
    final_cash = ledger.get("cash")
    if (
        not isinstance(final_cash, (int, float))
        or isinstance(final_cash, bool)
        or not isfinite(final_cash)
        or not isclose(final_cash, reconstructed_ledger.cash, rel_tol=1e-9, abs_tol=1e-8)
        or not positions_match(ledger.get("positions"), dict(reconstructed_ledger.positions))
    ):
        raise RuntimeError("Model backtest final ledger does not reconcile to its ordered fills.")

    try:
        replay_result = run_historical_backtest(
            selected_bars,
            rebalance_events,
            initial_cash,
            cost_model,
            participation,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError("Saved target weights cannot reproduce the backtest.") from error
    replayed_daily = tuple(
        snapshot
        for snapshot in replay_result.daily
        if start <= snapshot.session <= last_execution_session
    )
    if len(replayed_daily) != len(daily):
        raise RuntimeError("Saved target weights do not reproduce daily backtest coverage.")
    for saved, replayed in zip(daily, replayed_daily, strict=True):
        if (
            saved["session"] != replayed.session.isoformat()
            or not isclose(saved["cash"], replayed.cash, rel_tol=1e-9, abs_tol=1e-8)
            or not isclose(saved["equity"], replayed.equity, rel_tol=1e-9, abs_tol=1e-6)
            or not positions_match(saved.get("positions"), dict(replayed.positions))
        ):
            raise RuntimeError("Saved target weights do not reproduce daily backtest results.")
    replayed_fills = replay_result.final_ledger.entries
    if len(replayed_fills) != len(parsed_fills) or any(
        replayed.fill != stored_fill
        or not isclose(replayed.fee, stored_fee, rel_tol=1e-9, abs_tol=1e-8)
        or not isclose(replayed.cash_change, stored_cash_change, rel_tol=1e-9, abs_tol=1e-8)
        for replayed, (stored_fill, stored_fee, stored_cash_change) in zip(
            replayed_fills, parsed_fills, strict=True
        )
    ):
        raise RuntimeError("Saved target weights do not reproduce the persisted fills.")
    if len(replay_result.events) != len(events):
        raise RuntimeError("Saved target weights do not reproduce rebalance coverage.")
    for saved_event, replayed_event in zip(events, replay_result.events, strict=True):
        if (
            not positions_match(saved_event.get("weights"), replayed_event.weights)
            or not serialized_value_matches(
                saved_event.get("cash_weight"), replayed_event.cash_weight
            )
            or not positions_match(
                saved_event.get("actual_weights"), dict(replayed_event.actual_weights or {})
            )
            or not serialized_value_matches(
                saved_event.get("actual_cash_weight"), replayed_event.actual_cash_weight
            )
        ):
            raise RuntimeError("Saved target weights do not reproduce rebalance state.")

    def optimizer_value_matches(actual: object, expected: object) -> bool:
        if expected is None:
            return actual is None
        if isinstance(expected, dict):
            return isinstance(actual, dict) and set(actual) == set(expected) and all(
                optimizer_value_matches(actual[key], value) for key, value in expected.items()
            )
        if isinstance(expected, (int, float)) and not isinstance(expected, bool):
            return (
                isinstance(actual, (int, float))
                and not isinstance(actual, bool)
                and isfinite(actual)
                and isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-8)
            )
        return actual == expected

    replayed_equity_by_session = {
        snapshot.session: snapshot.equity for snapshot in replay_result.daily
    }
    for event, replayed_event in zip(events, replay_result.events, strict=True):
        signals = event["signals"]
        target_weights = event["weights"]
        cash_weight = event["cash_weight"]
        diagnostics = event.get("optimizer_diagnostics")
        if not signals:
            if (
                target_weights
                or not isclose(cash_weight, 1.0, rel_tol=0.0, abs_tol=1e-12)
                or diagnostics is not None
            ):
                raise RuntimeError(
                    "Model backtest optimizer weights do not match the saved strategy."
                )
            continue
        signal_session_text = event["signal_session"]
        signal_session = date.fromisoformat(signal_session_text)
        expected = ExpectedReturns(
            signal_session,
            {signal["symbol"]: signal["expected_absolute_return_5d"] for signal in signals},
        )
        actual_weights = (
            None
            if replayed_event.actual_weights is None
            else dict(replayed_event.actual_weights)
        )
        actual_cash_weight = replayed_event.actual_cash_weight
        signal_equity = replayed_equity_by_session.get(signal_session)
        if (
            not isinstance(actual_weights, dict)
            or not isinstance(actual_cash_weight, (int, float))
            or isinstance(actual_cash_weight, bool)
            or not isfinite(actual_cash_weight)
            or set(actual_weights) - set(expected.values)
            or any(
                not isinstance(weight, (int, float))
                or isinstance(weight, bool)
                or not isfinite(weight)
                or not 0 <= weight <= 1
                for weight in actual_weights.values()
            )
            or not isclose(
                sum(actual_weights.values()) + actual_cash_weight,
                1.0,
                rel_tol=1e-9,
                abs_tol=1e-8,
            )
            or not isinstance(signal_equity, (int, float))
            or isinstance(signal_equity, bool)
            or not isfinite(signal_equity)
            or signal_equity <= 0
        ):
            raise RuntimeError("Model backtest pre-event optimizer inputs are invalid.")
        sector_exposures_by_session = strategy_config.get("sector_exposures_by_session", {})
        if not isinstance(sector_exposures_by_session, dict):
            raise RuntimeError("Model backtest point-in-time sector exposures are invalid.")
        sector_exposures = sector_exposures_by_session.get(signal_session_text)
        if strategy_config.get("max_sector_exposure") is not None:
            if not isinstance(sector_exposures, dict) or not set(expected.values) <= set(
                sector_exposures
            ):
                raise RuntimeError("Model backtest point-in-time sector exposures are incomplete.")
            sector_exposures = {
                symbol: sector_exposures[symbol] for symbol in expected.values
            }
        raw_caps = strategy_config.get("symbol_max_weights")
        symbol_max_weights = (
            None
            if raw_caps is None
            else {symbol: raw_caps[symbol] for symbol in expected.values if symbol in raw_caps}
        )
        if strategy_config["max_weight"] > 0.20 and set(symbol_max_weights or {}) != set(
            expected.values
        ):
            raise RuntimeError(
                "Model backtest per-symbol caps do not cover the optimizer universe."
            )
        try:
            constraints = PortfolioConstraints(
                signal_session=signal_session,
                current_weights={
                    symbol: actual_weights.get(symbol, 0.0) for symbol in expected.values
                },
                turnover_penalty=strategy_config["turnover_penalty"],
                transaction_cost_model=cost_model,
                min_cash_weight=strategy_config["min_cash_weight"],
                symbol_max_weights=symbol_max_weights,
                average_daily_dollar_volume=average_daily_dollar_volume(
                    feature_bars, tuple(expected.values), signal_session
                ),
                portfolio_equity=signal_equity,
                participation_rate=participation,
                sector_exposures=sector_exposures,
                max_sector_exposure=strategy_config.get("max_sector_exposure"),
            )
            targets = optimize_portfolio(
                expected,
                covariance_estimates[signal_session],
                risk_aversion=strategy_config["risk_aversion"],
                max_weight=strategy_config["max_weight"],
                constraints=constraints,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError(
                "Model backtest optimizer outputs cannot be recomputed from saved inputs."
            ) from error
        if (
            not optimizer_value_matches(target_weights, dict(targets.weights))
            or not optimizer_value_matches(cash_weight, targets.cash_weight)
        ):
            raise RuntimeError(
                "Model backtest optimizer weights do not match the saved strategy."
            )
        expected_diagnostics = {
            "expected_return_5d": targets.expected_return,
            "expected_risk_5d": sqrt(max(0.0, targets.variance)),
            "turnover_fraction": targets.turnover_fraction,
            "estimated_cost_fraction": targets.estimated_cost_fraction,
            "actual_sector_exposure": (
                None
                if targets.actual_sector_exposure is None
                else dict(targets.actual_sector_exposure)
            ),
            "target_sector_exposure": (
                None
                if targets.target_sector_exposure is None
                else dict(targets.target_sector_exposure)
            ),
            "sector_classifications": (
                None
                if sector_exposures is None
                else {symbol: dict(sectors) for symbol, sectors in sector_exposures.items()}
            ),
        }
        if not optimizer_value_matches(diagnostics, expected_diagnostics):
            raise RuntimeError(
                "Model backtest optimizer diagnostics do not match the saved strategy."
            )

    def metrics_match(actual: object, expected: object) -> bool:
        if not isinstance(actual, dict):
            return False
        expected_values = asdict(expected)
        if set(actual) != set(expected_values):
            return False
        return all(
            serialized_value_matches(actual[field], value)
            for field, value in expected_values.items()
        )

    try:
        spy_bars = [
            DailyOHLCV(
                symbol="SPY",
                session=date.fromisoformat(session),
                open=bars_by_key[("SPY", session)]["open"],
                high=bars_by_key[("SPY", session)]["high"],
                low=bars_by_key[("SPY", session)]["low"],
                close=bars_by_key[("SPY", session)]["close"],
                volume=bars_by_key[("SPY", session)]["volume"],
                adjusted_open=bars_by_key[("SPY", session)]["adjusted_open"],
                adjusted_high=bars_by_key[("SPY", session)]["adjusted_high"],
                adjusted_low=bars_by_key[("SPY", session)]["adjusted_low"],
                adjusted_close=bars_by_key[("SPY", session)]["adjusted_close"],
                adjusted_volume=bars_by_key[("SPY", session)].get("adjusted_volume"),
            )
            for session in sessions
        ]
        recomputed = analyze_backtest(
            HistoricalBacktestResult(tuple(reconstructed_daily), reconstructed_ledger), spy_bars
        )
    except (KeyError, TypeError, ValueError) as error:
        raise RuntimeError(
            "Model backtest performance cannot be recomputed from saved inputs."
        ) from error
    expected_benchmark_curve = [
        (point.session.isoformat(), point.equity) for point in recomputed.benchmark_equity
    ]
    if (
        not metrics_match(performance.get("strategy"), recomputed.strategy)
        or not metrics_match(performance.get("benchmark"), recomputed.benchmark)
        or not serialized_value_matches(
            performance.get("benchmark_relative_return"), recomputed.benchmark_relative_return
        )
        or not serialized_value_matches(
            performance.get("tracking_error"), recomputed.tracking_error
        )
        or not serialized_value_matches(
            performance.get("information_ratio"), recomputed.information_ratio
        )
        or len(benchmark_equity) != len(expected_benchmark_curve)
        or any(
            row.get("session") != expected_session
            or not serialized_value_matches(row.get("equity"), expected_equity)
            for row, (expected_session, expected_equity) in zip(
                benchmark_equity, expected_benchmark_curve
            )
        )
    ):
        raise RuntimeError("Model backtest performance metrics do not match recomputed results.")


def parse_args(
    argv: list[str] | None = None, *, source_revision: str | None = None
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "T042 packaged mode (`--t042-packaged-only`) runs only on macOS ARM64 and owns\n"
            "  a new temporary data directory and HOME. It validates the staged package SHA,\n"
            "  removes credentials, starts the package, and stops/verifies it before return.\n"
            "T042 packaged-service contract (--base-url):\n"
            "  Use a fresh empty --data-dir under OS temp. Before the first request, start the\n"
            "  matching package with QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS=1 and these unset:\n"
            "  TIINGO_API_TOKEN, TIINGO_RIGHTS_REVIEW_JSON, ALPACA_PAPER_API_KEY,\n"
            "  ALPACA_PAPER_SECRET_KEY, ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON,\n"
            "  QUANTLAB_GITHUB_TOKEN, GITHUB_TOKEN, GH_TOKEN. The runner restarts the service\n"
            "  but leaves caller-owned services running; stop it in a shell finally/trap and\n"
            "  save `service-cli status` output `stopped` as cleanup evidence."
        ),
    )
    parser.add_argument("--model-backtest-bundle-archive")
    parser.add_argument("--model-source-sha")
    parser.add_argument("--model-bundle-sha256")
    parser.add_argument(
        "--registered-ridge-backtest-only",
        action="store_true",
        help="Run only the source-bound registered Ridge backtest acceptance path.",
    )
    parser.add_argument(
        "--t048-backtest-job-lifecycle-only",
        action="store_true",
        help="Run only generated-only Backtesting job acceptance.",
    )
    parser.add_argument(
        "--t042-dashboard-persistence-only",
        action="store_true",
        help="Run T042 on generated T048 jobs; see packaged-service contract below.",
    )
    parser.add_argument(
        "--t042-packaged-only",
        action="store_true",
        help="Run T042 in a managed, isolated packaged service on macOS ARM64.",
    )
    parser.add_argument(
        "--t068-packaged-portfolio-only",
        action="store_true",
        help="Run T068 against an installed package service and disposable data directory.",
    )
    parser.add_argument("--base-url", help="Use an already running loopback QuantLab service.")
    parser.add_argument("--data-dir", help="Required disposable data directory for --base-url.")
    parser.add_argument(
        "--service-cli",
        help="Packaged service CLI used to restart focused external acceptance.",
    )
    args = parser.parse_args(argv)
    if bool(args.base_url) != bool(args.data_dir):
        parser.error("--base-url and --data-dir must be supplied together")
    if sum((
        args.registered_ridge_backtest_only,
        args.t048_backtest_job_lifecycle_only,
        args.t042_dashboard_persistence_only,
        args.t042_packaged_only,
        args.t068_packaged_portfolio_only,
    )) > 1:
        parser.error("choose only one focused acceptance mode")
    if args.t068_packaged_portfolio_only and (not args.base_url or not args.service_cli):
        parser.error(
            "--t068-packaged-portfolio-only requires --base-url, --data-dir, and --service-cli"
        )
    if args.t042_packaged_only and (args.base_url or args.data_dir):
        parser.error("--t042-packaged-only creates its own --data-dir and base URL")
    if args.t042_packaged_only and not args.service_cli:
        parser.error("--t042-packaged-only requires --service-cli")
    if args.base_url:
        parsed = urlsplit(args.base_url)
        try:
            valid_port = parsed.port is not None
        except ValueError:
            valid_port = False
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or not valid_port
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            parser.error("--base-url must be an http loopback URL with an explicit port")
        args.base_url = f"http://{parsed.netloc}"
        data_dir = Path(args.data_dir).expanduser().resolve()
        temporary_root = Path(tempfile.gettempdir()).resolve()
        if data_dir == temporary_root or temporary_root not in data_dir.parents:
            parser.error("--data-dir must be a child of the OS temporary directory")
        args.data_dir = str(data_dir)
    if args.service_cli is not None:
        if not args.t042_packaged_only:
            service_url = urlsplit(args.base_url) if args.base_url else None
            if (
                service_url is None
                or service_url.hostname != HOST
                or service_url.port != PORT
            ):
                parser.error(f"--service-cli requires --base-url http://{HOST}:{PORT}")
        try:
            args.service_cli = str(
                validate_packaged_service_cli(
                    args.service_cli, source_revision or checked_out_source_revision()
                )
            )
        except ValueError as error:
            parser.error(str(error))
    if args.registered_ridge_backtest_only:
        if not args.model_backtest_bundle_archive:
            parser.error(
                "--registered-ridge-backtest-only requires --model-backtest-bundle-archive"
            )
        if not args.model_source_sha or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", args.model_source_sha
        ):
            parser.error(
                "--registered-ridge-backtest-only requires a full lowercase --model-source-sha"
            )
        if not args.model_bundle_sha256 or not re.fullmatch(
            r"[0-9a-f]{64}", args.model_bundle_sha256
        ):
            parser.error(
                "--registered-ridge-backtest-only requires a full lowercase --model-bundle-sha256"
            )
        if args.base_url and not args.service_cli:
            parser.error(
                "--registered-ridge-backtest-only with --base-url requires --service-cli"
            )
    if args.t048_backtest_job_lifecycle_only and args.base_url and not args.service_cli:
        parser.error(
            "--t048-backtest-job-lifecycle-only with --base-url requires --service-cli"
        )
    if args.t042_dashboard_persistence_only and args.base_url and not args.service_cli:
        parser.error(
            "--t042-dashboard-persistence-only with --base-url requires --service-cli"
        )
    return args


def validate_external_diagnostics(
    diagnostics: dict, expected: Path, source_revision: str
) -> None:
    expected = expected.resolve()
    if diagnostics.get("code_revision") != source_revision:
        raise SystemExit(
            "External service code_revision does not match the smoke checkout; "
            "refusing exact-SHA acceptance."
        )
    reported = diagnostics.get("data_dir")
    if not isinstance(reported, str) or Path(reported).resolve() != expected:
        raise SystemExit(
            "External service data_dir does not match the explicit disposable "
            "--data-dir; refusing to write smoke fixtures."
        )


def validate_external_service(
    base_url: str, data_dir: Path, source_revision: str
) -> None:
    with urlopen(f"{base_url}/api/settings/diagnostics", timeout=5) as response:
        diagnostics = json.load(response)
    validate_external_diagnostics(diagnostics, data_dir, source_revision)


T042_SERVICE_COMMAND_TIMEOUT_SECONDS = 30
T042_SERVICE_COMMAND_TERM_GRACE_SECONDS = 3
T042_SERVICE_COMMAND_REAP_TIMEOUT_SECONDS = 3


def _terminate_t042_service_command(process) -> None:
    """Stop only the isolated CLI process group after a bounded T042 timeout."""
    try:
        os.killpg(process.pid, process_signal.SIGTERM)
    except ProcessLookupError:
        pass

    deadline = time.monotonic() + T042_SERVICE_COMMAND_TERM_GRACE_SECONDS
    while time.monotonic() < deadline:
        try:
            process.wait(timeout=0)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))

    # The group ID is the new-session PID created for this CLI invocation, so
    # escalation cannot target the user's shell, browser, or another process.
    group_signalled = False
    try:
        os.killpg(process.pid, process_signal.SIGKILL)
        group_signalled = True
    except ProcessLookupError:
        pass
    try:
        if getattr(process, "stdout", None) is not None:
            process.communicate(timeout=T042_SERVICE_COMMAND_REAP_TIMEOUT_SECONDS)
        else:
            process.wait(timeout=T042_SERVICE_COMMAND_REAP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "Timed out while reaping the isolated T042 service command."
        ) from error
    if group_signalled:
        deadline = time.monotonic() + T042_SERVICE_COMMAND_REAP_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                pass
            time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        else:
            raise RuntimeError(
                "Timed out while waiting for the isolated T042 process group to exit."
            )


def run_packaged_service_cli(
    service_cli: str,
    action: str,
    *,
    env: dict[str, str],
    log_path: Path,
    start_new_session: bool = False,
    capture_output: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess:
    command = [service_cli, action]
    with log_path.open("ab") as log:
        log.write(f"$ {shlex.join(command)}\n".encode())
        log.flush()
        if start_new_session:
            capture = tempfile.TemporaryFile() if capture_output else None
            try:
                process = subprocess.Popen(
                    command,
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=capture if capture_output else log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                try:
                    returncode = process.wait(timeout=T042_SERVICE_COMMAND_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired as timeout_error:
                    try:
                        _terminate_t042_service_command(process)
                    except BaseException as cleanup_error:
                        raise RuntimeError(
                            f"Packaged QuantLab {action} command timed out and could not be "
                            f"fully reaped; see {log_path}."
                        ) from cleanup_error
                    raise subprocess.TimeoutExpired(
                        command, T042_SERVICE_COMMAND_TIMEOUT_SECONDS
                    ) from timeout_error
                stdout = None
                if capture is not None:
                    capture.seek(0)
                    stdout = capture.read().decode("utf-8", errors="replace")
                    log.write(stdout.encode())
                result = subprocess.CompletedProcess(command, returncode, stdout=stdout)
            finally:
                if capture is not None:
                    capture.close()
        else:
            result = subprocess.run(
                command,
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
            )
    if check and result.returncode != 0:
        raise RuntimeError(f"Packaged QuantLab {action} command failed; see {log_path}.")
    return result


def run_t042_packaged_status(service_cli: str, *, env: dict[str, str], log_path: Path):
    return run_packaged_service_cli(
        service_cli,
        "status",
        env=env,
        log_path=log_path,
        start_new_session=True,
        capture_output=True,
        check=False,
    )


def prepare_t042_packaged_directories(run_directory: Path, app_root: Path) -> tuple[Path, Path]:
    if run_directory.is_symlink():
        raise ValueError("T042 run directory must not be a symlink")
    run_directory = run_directory.resolve()
    app_root = app_root.resolve()
    temporary_root = Path(tempfile.gettempdir()).resolve()
    if (
        run_directory.is_symlink()
        or temporary_root not in run_directory.parents
        or app_root == run_directory
        or app_root in run_directory.parents
        or run_directory in app_root.parents
    ):
        raise ValueError(
            "T042 packaged data and HOME must be isolated under OS temp and outside the app"
        )
    data_dir, home_dir = run_directory / "data", run_directory / "home"
    data_dir.mkdir(mode=0o700)
    home_dir.mkdir(mode=0o700)
    return data_dir, home_dir


def t042_packaged_environment(
    *,
    source_revision: str,
    base_url: str,
    data_dir: Path,
    home_dir: Path,
    static_dir: Path,
) -> dict[str, str]:
    env = os.environ.copy()
    for name in _PACKAGED_CREDENTIAL_ENV:
        env.pop(name, None)
    env.update(
        {
            "HOME": str(home_dir),
            "QUANTLAB_CODE_REVISION": source_revision,
            "QUANTLAB_DATA_DIR": str(data_dir),
            "QUANTLAB_DEV_FRONTEND_ORIGIN": base_url,
            "QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "1",
            "QUANTLAB_STATIC_DIR": str(static_dir),
            "QUANTLAB_TEST_PORT": str(PORT),
        }
    )
    return env


def run_t042_packaged_service_lifecycle(
    service_cli: str,
    *,
    source_revision: str,
    base_url: str,
    data_dir: Path,
    run_directory: Path,
    env: dict[str, str],
    log_path: Path,
    acceptance,
):
    signals = (process_signal.SIGINT, process_signal.SIGTERM)
    previous_handlers = {signum: process_signal.getsignal(signum) for signum in signals}

    def interrupt(signum, frame) -> None:
        raise KeyboardInterrupt(f"T042 packaged acceptance interrupted by signal {signum}")

    def interrupt_during_cleanup(signum, frame) -> None:
        raise KeyboardInterrupt(
            f"T042 packaged cleanup interrupted by signal {signum}; "
            f"run directory may be partially removed: {run_directory}"
        )

    deferred_signals = []

    def defer_interrupt(signum, frame) -> None:
        if signum not in deferred_signals:
            deferred_signals.append(signum)

    installed = []
    primary_error = None
    cleanup_errors = []
    result = None
    stop_required = False
    stopped = False
    try:
        for signum in signals:
            installed.append(signum)
            process_signal.signal(signum, interrupt)
        try:
            stop_required = True
            run_t042_packaged_command_with_deferred_signals(
                lambda: run_packaged_service_cli(
                    service_cli,
                    "start",
                    env=env,
                    log_path=log_path,
                    start_new_session=True,
                )
            )
            validate_external_service(base_url, data_dir, source_revision)
            result = acceptance()
        except BaseException as error:
            primary_error = error

        if stop_required:
            for signum in installed:
                try:
                    process_signal.signal(signum, defer_interrupt)
                except BaseException as error:
                    if primary_error is None:
                        primary_error = error
                    else:
                        cleanup_errors.append(error)
            try:
                run_packaged_service_cli(
                    service_cli,
                    "stop",
                    env=env,
                    log_path=log_path,
                    start_new_session=True,
                )
            except BaseException as error:
                cleanup_errors.append(error)
            try:
                status = run_t042_packaged_status(
                    service_cli,
                    env=env,
                    log_path=log_path,
                )
                if status.returncode != 1 or status.stdout.strip() != "stopped":
                    raise RuntimeError("Packaged QuantLab service did not report stopped status.")
                stopped = True
                print("T042 packaged service status: stopped")
            except BaseException as error:
                cleanup_errors.append(error)

        if deferred_signals:
            signal_names = ", ".join(str(signum) for signum in deferred_signals)
            interruption = KeyboardInterrupt(
                f"T042 packaged acceptance interrupted during cleanup by signal(s) {signal_names}"
            )
            if primary_error is None:
                primary_error = interruption
            else:
                cleanup_errors.append(interruption)

        if primary_error is not None and cleanup_errors:
            details = "; ".join(str(error) for error in cleanup_errors)
            raise RuntimeError(
                f"T042 primary failure: {primary_error}; cleanup failed: {details}; "
                f"run directory preserved: {run_directory}"
            ) from primary_error
        if primary_error is not None:
            print(f"T042 packaged run directory preserved: {run_directory}")
            raise primary_error
        if cleanup_errors:
            details = "; ".join(str(error) for error in cleanup_errors)
            raise RuntimeError(
                f"T042 cleanup failed: {details}; run directory preserved: {run_directory}"
            ) from cleanup_errors[0]
        if not stopped:
            raise RuntimeError(
                f"T042 service stop was not verified; run directory preserved: {run_directory}"
            )
        for signum in installed:
            process_signal.signal(signum, interrupt_during_cleanup)
        if deferred_signals:
            signal_names = ", ".join(str(signum) for signum in deferred_signals)
            raise KeyboardInterrupt(
                f"T042 packaged cleanup interrupted during signal handling by signal(s) "
                f"{signal_names}; run directory preserved: {run_directory}"
            )
        try:
            shutil.rmtree(run_directory)
        except OSError as error:
            raise RuntimeError(
                f"T042 service stopped, but could not remove run directory {run_directory}"
            ) from error
        return result
    finally:
        for signum in installed:
            process_signal.signal(signum, previous_handlers[signum])


def run_t042_packaged_dashboard_mode(
    source_revision: str, service_cli: str, *, sync_playwright
):
    run_directory = Path(tempfile.mkdtemp(prefix="quantlab-t042-packaged-"))
    lifecycle_started = False
    try:
        cli_path = Path(service_cli).resolve(strict=True)
        app_root = cli_path.parent.parent
        data_dir, home_dir = prepare_t042_packaged_directories(run_directory, app_root)
        base_url = BASE_URL
        static_dir = app_root / "apps" / "web" / "out"
        env = t042_packaged_environment(
            source_revision=source_revision,
            base_url=base_url,
            data_dir=data_dir,
            home_dir=home_dir,
            static_dir=static_dir,
        )
        log_path = run_directory / "packaged-service.log"

        def acceptance():
            with patch.dict(os.environ, env, clear=True):
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, env=env)
                    try:
                        page = browser.new_page(viewport={"width": 1280, "height": 900})
                        return run_t048_backtest_job_lifecycle(
                            page,
                            source_revision=source_revision,
                            process=None,
                            env=env,
                            log_path=log_path,
                            service_cli=service_cli,
                            t042_dashboard_persistence=True,
                            managed_t042_packaged=True,
                        )
                    finally:
                        browser.close()

        lifecycle_started = True
        return run_t042_packaged_service_lifecycle(
            service_cli,
            source_revision=source_revision,
            base_url=base_url,
            data_dir=data_dir,
            run_directory=run_directory,
            env=env,
            log_path=log_path,
            acceptance=acceptance,
        )
    except BaseException as error:
        if not lifecycle_started and run_directory.exists():
            raise RuntimeError(
                f"T042 packaged preflight failed; run directory preserved: {run_directory}"
            ) from error
        raise


def prepare_isolated_t068_data_dir(data_dir: Path) -> None:
    if data_dir.exists():
        if not data_dir.is_dir() or any(data_dir.iterdir()):
            raise ValueError("T068 --data-dir must be a new or empty directory under OS temp.")
    else:
        data_dir.mkdir(parents=True)


def run_t068_packaged_portfolio(
    page,
    *,
    source_revision: str,
    base_url: str,
    data_dir: Path,
    service_cli: str,
    log_path: Path,
) -> None:
    if __package__:
        from . import colab_browser_targeted as targeted
    else:
        import colab_browser_targeted as targeted

    cli_path = Path(service_cli).resolve(strict=True)
    app_root = cli_path.parent.parent
    if app_root.parts[-4:] != ("Library", "Application Support", "QuantLab", "app"):
        raise ValueError("T068 packaged acceptance requires the isolated installed app path")
    if app_root == data_dir or app_root in data_dir.parents or data_dir in app_root.parents:
        raise ValueError("T068 data directory must be separate from the installed app")
    home = app_root.parents[3]
    env = os.environ.copy()
    for name in _PACKAGED_CREDENTIAL_ENV:
        env.pop(name, None)
    env.update(
        {
            "HOME": str(home),
            "QUANTLAB_CODE_REVISION": source_revision,
            "QUANTLAB_DATA_DIR": str(data_dir),
            "QUANTLAB_DEV_FRONTEND_ORIGIN": base_url,
            "QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "1",
            "QUANTLAB_STATIC_DIR": str(app_root / "apps" / "web" / "out"),
            "QUANTLAB_TEST_PORT": str(PORT),
        }
    )
    prepare_isolated_t068_data_dir(data_dir)
    service_started = True
    try:
        run_packaged_service_cli(service_cli, "start", env=env, log_path=log_path)
        validate_external_service(base_url, data_dir, source_revision)

        run_packaged_service_cli(service_cli, "stop", env=env, log_path=log_path)
        targeted.seed_targeted_paper_data(data_dir)
        restart_smoke_api(None, env=env, log_path=log_path, service_cli=service_cli)
        validate_external_service(base_url, data_dir, source_revision)

        page.goto(f"{base_url}/#paper-trading", wait_until="domcontentloaded")
        targeted.check_navigation(page, "paper-trading", "Paper Trading", mobile=False)
        targeted.check_paper_account_feedback_scope(page)
        snapshot = targeted.check_supervised_paper_lifecycle(page, base_url, log_path)

        restart_smoke_api(None, env=env, log_path=log_path, service_cli=service_cli)
        validate_external_service(base_url, data_dir, source_revision)
        account_id = snapshot.get("account_id")
        target = snapshot.get("target")
        session_id = target.get("session_id") if isinstance(target, dict) else None
        if not isinstance(account_id, str) or not account_id or not isinstance(session_id, str):
            raise RuntimeError(
                "T068 packaged portfolio snapshot is missing its account or session."
            )
        sessions_response = page.request.get(
            f"{base_url}/api/paper-trading/sessions",
            params={"account_id": account_id},
        )
        sessions = sessions_response.json() if sessions_response.status == 200 else None
        if (
            not isinstance(sessions, list)
            or not any(row.get("id") == session_id for row in sessions if isinstance(row, dict))
            or any(row.get("status") == "active" for row in sessions if isinstance(row, dict))
        ):
            raise RuntimeError("T068 supervised session resumed after package restart.")

        page.reload(wait_until="domcontentloaded", timeout=30000)
        portfolio = page.locator("#portfolio")
        portfolio.get_by_role("heading", name="Portfolio", exact=True).wait_for(timeout=10000)
        account_select = portfolio.locator("#portfolio-paper-account")
        account_select.locator(f'option[value="{account_id}"]').wait_for(
            state="attached", timeout=10000
        )
        if account_select.input_value() != account_id:
            raise RuntimeError(
                "Selected T068 account did not persist through package restart and reload."
            )
        targeted.check_persisted_paper_portfolio_snapshot(page, base_url, snapshot)
        print(
            "T068 packaged browser check passed: account, supervised target, portfolio values, "
            "and interrupted session persisted across installed-service restart."
        )
    finally:
        if service_started:
            run_packaged_service_cli(service_cli, "stop", env=env, log_path=log_path)
            status = subprocess.run(
                [service_cli, "status"],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            if status.returncode == 0 or status.stdout.strip() != "stopped":
                raise RuntimeError("Packaged QuantLab service did not stop cleanly after T068.")


def assert_browser_port_available(host: str, port: int) -> None:
    with socket.socket() as check:
        check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            check.bind((host, port))
        except OSError as error:
            raise SystemExit(
                f"{host}:{port} is already in use; refusing to start another service."
            ) from error


def main() -> None:
    source_revision = checked_out_source_revision()
    args = parse_args(source_revision=source_revision)
    external = args.base_url is not None
    global BASE_URL
    if external:
        BASE_URL = args.base_url
    if args.t042_packaged_only and (
        platform.system() != "Darwin" or platform.machine() != "arm64"
    ):
        raise SystemExit("T042 packaged browser acceptance requires macOS ARM64.")
    if not external and not args.t042_packaged_only and platform.system() != "Linux":
        raise SystemExit(
            "This browser smoke is restricted to Linux/Colab; "
            "refusing to inspect local credentials."
        )
    if args.t068_packaged_portfolio_only and (
        platform.system() != "Darwin" or platform.machine() != "arm64"
    ):
        raise SystemExit("T068 packaged browser acceptance requires macOS ARM64.")

    from quantlab_core import next_xnys_session

    model_evidence = (
        source_bound_model_evidence_from_archive(
            args.model_backtest_bundle_archive,
            args.model_source_sha,
            args.model_bundle_sha256,
        )
        if args.registered_ridge_backtest_only
        else None
    )

    from playwright.sync_api import expect, sync_playwright

    if args.t042_packaged_only:
        run_t042_packaged_dashboard_mode(
            source_revision, args.service_cli, sync_playwright=sync_playwright
        )
        return

    if args.t068_packaged_portfolio_only:
        with tempfile.TemporaryDirectory(prefix="quantlab-t068-packaged-browser-") as temporary:
            log_path = Path(temporary) / "packaged-service.log"
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    run_t068_packaged_portfolio(
                        browser.new_page(viewport={"width": 1280, "height": 900}),
                        source_revision=source_revision,
                        base_url=BASE_URL,
                        data_dir=Path(args.data_dir),
                        service_cli=args.service_cli,
                        log_path=log_path,
                    )
                finally:
                    browser.close()
        return

    static_dir = ROOT / "apps" / "web" / "out"
    if not external and not (static_dir / "index.html").is_file():
        raise SystemExit("Build the static frontend first; apps/web/out/index.html is missing.")

    if not external:
        assert_browser_port_available(HOST, PORT)

    with tempfile.TemporaryDirectory(prefix="quantlab-browser-smoke-") as temporary:
        data_dir = Path(args.data_dir) if external else Path(temporary) / "data"
        log_path = Path(temporary) / "uvicorn.log"
        env = os.environ.copy()
        env["QUANTLAB_CODE_REVISION"] = source_revision
        for name in ("TIINGO_API_TOKEN", "ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY"):
            env.pop(name, None)
        if args.t042_dashboard_persistence_only:
            for name in (
                "TIINGO_RIGHTS_REVIEW_JSON",
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
                "QUANTLAB_GITHUB_TOKEN",
                "GITHUB_TOKEN",
                "GH_TOKEN",
            ):
                env.pop(name, None)
            env["QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS"] = "1"
        env["QUANTLAB_DATA_DIR"] = str(data_dir)
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            (str(ROOT / "apps" / "api"), str(ROOT / "packages" / "quantlab_core" / "src"))
        )
        with log_path.open("wb") as log:
            process = None
            if not external:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "app.main:app",
                        "--host",
                        HOST,
                        "--port",
                        str(PORT),
                    ],
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            try:
                if external:
                    with urlopen(f"{BASE_URL}/api/settings/diagnostics", timeout=5) as response:
                        diagnostics = json.load(response)
                    validate_external_diagnostics(diagnostics, data_dir, source_revision)
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if process is not None and process.poll() is not None:
                        raise RuntimeError(f"QuantLab API exited during startup; see {log_path}.")
                    try:
                        with urlopen(f"{BASE_URL}/api/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except (OSError, URLError):
                        time.sleep(0.25)
                else:
                    raise RuntimeError(f"QuantLab API did not become healthy; see {log_path}.")

                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    try:
                        page = browser.new_page()
                        if (
                            args.t048_backtest_job_lifecycle_only
                            or args.t042_dashboard_persistence_only
                        ):
                            process = run_t048_backtest_job_lifecycle(
                                page,
                                source_revision=source_revision,
                                process=process,
                                env=env,
                                log_path=log_path,
                                service_cli=args.service_cli,
                                t042_dashboard_persistence=(
                                    args.t042_dashboard_persistence_only
                                ),
                            )
                            return
                        if args.registered_ridge_backtest_only:
                            process = run_registered_ridge_backtest(
                                page,
                                source_revision=source_revision,
                                model_evidence=model_evidence,
                                process=process,
                                env=env,
                                log_path=log_path,
                                service_cli=args.service_cli,
                            )
                            return
                        alpaca_snapshot_response = {
                            "status": "connected",
                            "snapshot": {
                                "account": {
                                    "mode": "alpaca_paper",
                                    "account_id": "synthetic-paper-account",
                                    "currency": "USD",
                                    "cash_usd": 10000,
                                    "equity_usd": 10000,
                                },
                                "positions": [],
                                "orders": [],
                            },
                            "intents": [
                                {
                                    "broker_account_id": "synthetic-paper-account",
                                    "client_order_id": "synthetic-paper-intent",
                                    "status": "intent",
                                    "request": {
                                        "client_order_id": "synthetic-paper-intent",
                                        "symbol": "QLSMOKE",
                                        "side": "buy",
                                        "quantity": 1,
                                        "signal_session": "2024-01-02",
                                    },
                                    "snapshot": None,
                                }
                            ],
                            "emergency_stopped_account_ids": ["synthetic-paper-account"],
                        }
                        alpaca_snapshot_gate = {"hold_next": False, "route": None}

                        def mock_alpaca_snapshot(route) -> None:
                            if alpaca_snapshot_gate["hold_next"]:
                                alpaca_snapshot_gate["hold_next"] = False
                                alpaca_snapshot_gate["route"] = route
                                return
                            route.fulfill(
                                status=200,
                                content_type="application/json",
                                body=json.dumps(alpaca_snapshot_response),
                            )

                        page.route("**/api/paper-trading/alpaca/snapshot", mock_alpaca_snapshot)
                        page.add_init_script("""
                            (() => {
                              const gate = {
                                target: null,
                                holdNext: false,
                                started: false,
                                release: null
                              };
                              Object.defineProperty(
                                window,
                                "__quantlabPaperDetailGate",
                                { value: gate }
                              );
                              const nativeFetch = window.fetch.bind(window);
                              window.fetch = async (...args) => {
                                const [input, init] = args;
                                const url = typeof input === "string" ? input : input.url;
                                const method = (
                                  init?.method ?? input?.method ?? "GET"
                                ).toUpperCase();
                                if (
                                  gate.holdNext &&
                                  method === "GET" &&
                                  new URL(url, location.href).pathname === gate.target
                                ) {
                                  gate.holdNext = false;
                                  gate.started = true;
                                  await new Promise(resolve => { gate.release = resolve; });
                                }
                                return nativeFetch(...args);
                              };
                            })();
                        """)
                        diagnostics_requests = {"count": 0}
                        diagnostics_retry_allowed = {"value": False}

                        def fail_initial_diagnostics(route) -> None:
                            diagnostics_requests["count"] += 1
                            if not diagnostics_retry_allowed["value"]:
                                route.fulfill(
                                    status=503,
                                    content_type="application/json",
                                    body='{"detail":"temporary diagnostics failure"}',
                                )
                            else:
                                route.continue_()

                        page.route("**/api/settings/diagnostics", fail_initial_diagnostics)
                        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
                        page.get_by_text("Connected", exact=True).wait_for(timeout=10000)
                        page.get_by_role("heading", name="Overview").wait_for()

                        page.get_by_role("link", name="Research / Models").click()
                        wait_for_main_heading(page, "Research / Models")
                        page.get_by_text("Train with the Colab CLI", exact=True).click()
                        page.get_by_text("--training-inputs /path/to/job train").wait_for()
                        colab_link = page.get_by_role(
                            "link", name="Colab CLI setup and verification"
                        )
                        colab_link.wait_for(state="visible")
                        if (
                            colab_link.get_attribute("href")
                            != (
                                "https://github.com/brendonwang/QuantLab/blob/codex/"
                                "quantlab-corrected-allocation/colab/README.md"
                                "#run-from-the-command-line"
                            )
                            or colab_link.get_attribute("target") != "_blank"
                            or colab_link.get_attribute("rel") != "noopener noreferrer"
                        ):
                            raise RuntimeError("Research / Models has no safe QuantLab Colab link.")

                        manifest = {
                            "format": "quantlab-training-dataset-v2",
                            "provider": "tiingo",
                            "eligibility_source": "synthetic browser smoke fixture",
                            "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
                            "license_review": {
                                "rights_review_version": 2,
                                "provider_plan": "smoke fixture",
                                "terms_url": "https://example.com/terms",
                                "reviewed_on": "2024-01-02",
                                "personal_research_allowed": True,
                                "local_visualization_allowed": True,
                                "redistribution_allowed": False,
                                "source_retention_allowed": True,
                                "derived_artifacts_allowed": True,
                                "cloud_processing_allowed": True,
                            },
                        }
                        page.get_by_label("DATASET MANIFEST (.json)").set_input_files(
                            {
                                "name": "smoke-manifest.json",
                                "mimeType": "application/json",
                                "buffer": json.dumps(manifest).encode(),
                            }
                        )
                        for label, value in (
                            ("Development start", "2024-01-02"),
                            ("Development end", "2024-06-28"),
                            ("Final holdout start", "2024-07-01"),
                            ("Final holdout end", "2024-08-30"),
                            ("Train start", "2024-01-02"),
                            ("Train end", "2024-03-29"),
                            ("Validation start", "2024-04-08"),
                            ("Validation end", "2024-06-28"),
                        ):
                            page.get_by_label(label).fill(value)

                        validation_requests = []
                        manifest_registration_requests = []
                        page.on(
                            "request",
                            lambda request: (
                                manifest_registration_requests.append(request)
                                if request.url.endswith("/api/training-dataset-manifests")
                                else None
                            ),
                        )

                        def reject_holiday_contract(route) -> None:
                            job = route.request.post_data_json
                            if not isinstance(job, dict):
                                raise RuntimeError("Training-job validation did not send JSON.")
                            job["dataset"]["development_start"] = "2024-01-15"
                            validation_requests.append(job)
                            route.continue_(post_data=json.dumps(job))

                        page.route("**/api/training-jobs/validate", reject_holiday_contract)
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith("/api/training-jobs/validate")
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as validation_response:
                            page.get_by_role("button", name="Download training job JSON").click()
                        if validation_response.value.status != 422 or not validation_requests:
                            raise RuntimeError(
                                "Training-job validation did not reject the injected XNYS holiday."
                            )
                        if validation_requests[0]["dataset"]["development_start"] != "2024-01-15":
                            raise RuntimeError("Browser smoke did not submit the injected holiday.")
                        page.get_by_role("alert").get_by_text("invalid training job").wait_for()
                        if manifest_registration_requests:
                            raise RuntimeError(
                                "Invalid training-job validation unexpectedly registered "
                                "a manifest."
                            )
                        page.unroute("**/api/training-jobs/validate", reject_holiday_contract)

                        page.get_by_role("link", name="Market Data").click()
                        wait_for_main_heading(page, "Market Data")
                        page.locator("#market-data").get_by_role(
                            "heading", name="Market Data", exact=True
                        ).wait_for()
                        page.get_by_label("Instrument symbol", exact=True).fill("QLSMOKE")
                        fill_market_demo_date_range(
                            page,
                            "2019-10-01",
                            SMOKE_BACKTEST_END.isoformat(),
                        )
                        with page.expect_response(
                            lambda response: response_matches(
                                response, "/api/market-data/demo", "POST"
                            ),
                            timeout=30000,
                        ) as demo_response:
                            page.get_by_role("button", name="Create synthetic demo").click()
                        if not demo_response.value.ok:
                            raise RuntimeError(
                                f"Synthetic demo failed: HTTP {demo_response.value.status}."
                            )
                        demo_strategy = demo_response.value.json()["strategy"]
                        demo_strategy_snapshot = json.dumps(
                            {
                                key: demo_strategy[key]
                                for key in ("id", "name", "version", "config")
                            },
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                        page.get_by_text(
                            re.compile(
                                r"Generated \d+ synthetic bars\. This is not real market history\."
                            )
                        ).wait_for(timeout=30000)
                        page.get_by_text("Synthetic / test data", exact=True).wait_for(
                            timeout=30000
                        )
                        quality_response = page.request.get(
                            f"{BASE_URL}/api/market-data/QLSMOKE/quality"
                            "?start=2019-10-01&end=2024-02-02",
                            timeout=30000,
                        )
                        if quality_response.status != 200:
                            raise RuntimeError(
                                "Synthetic market-data quality report failed: "
                                f"HTTP {quality_response.status}."
                            )
                        quality = quality_response.json()
                        fingerprint = quality.get("snapshot_sha256", "")
                        if (
                            not quality.get("valid")
                            or quality.get("missing_sessions")
                            or quality.get("duplicate_sessions")
                            or quality.get("unexpected_sessions")
                            or quality.get("observed_sessions") != quality.get("expected_sessions")
                            or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)
                        ):
                            raise RuntimeError(
                                "Synthetic market-data quality report or fingerprint is invalid: "
                                f"{json.dumps(quality, sort_keys=True)}"
                            )
                        quality_panel = page.locator("#market-data .market-reports")
                        quality_panel.get_by_text(
                            "Valid · 0 duplicate · 0 unexpected", exact=True
                        ).wait_for(timeout=30000)
                        quality_panel.get_by_text(
                            f"0 missing · {quality['observed_sessions']} observed / "
                            f"{quality['expected_sessions']} expected",
                            exact=True,
                        ).wait_for(timeout=30000)
                        fingerprint_label = (
                            "SHA-256 fingerprint of bars currently stored in the requested range: "
                            f"{fingerprint}"
                        )
                        quality_panel.get_by_text(fingerprint_label, exact=True).wait_for(
                            timeout=30000
                        )
                        market_panel = page.get_by_role("region", name="Market data lookup")
                        market_panel.get_by_text("View daily OHLCV records", exact=True).click()
                        ohlcv_table = market_panel.get_by_role(
                            "table", name=re.compile("Persisted daily bars")
                        )
                        ohlcv_rows = ohlcv_table.get_by_role("row")
                        if ohlcv_rows.count() < 2:
                            raise RuntimeError("Market Data did not render persisted OHLCV rows.")
                        market_response = page.request.get(
                            f"{BASE_URL}/api/market-data/QLSMOKE?start=2019-10-01&end=2024-02-02",
                            timeout=30000,
                        )
                        if market_response.status != 200:
                            raise RuntimeError(
                                "Stored-market read failed while checking the OHLCV table: "
                                f"HTTP {market_response.status}."
                            )
                        market_bars = market_response.json()
                        first_bar_cells = ohlcv_rows.nth(1).locator("td")
                        assert_synthetic_ohlcv_row(first_bar_cells, market_bars[0])
                        page.get_by_role("region", name="Strategies list").get_by_text(
                            "Synthetic momentum demo QLSMOKE 2019-10-01 to 2024-02-02"
                        ).wait_for(timeout=30000)
                        page.get_by_role("textbox", name="Search stored symbols").fill("QL")
                        with page.expect_response(
                            lambda response: response_matches(
                                response, "/api/market-data/search", "GET"
                            ),
                            timeout=30000,
                        ) as stored_search_response:
                            page.get_by_role("button", name="Search locally stored").click()
                        if not stored_search_response.value.ok:
                            raise RuntimeError(
                                "Stored-symbol search failed: "
                                f"HTTP {stored_search_response.value.status}."
                            )
                        stored_search = stored_search_response.value.json()
                        if not any(
                            instrument.get("symbol") == "QLSMOKE" for instrument in stored_search
                        ):
                            raise RuntimeError(
                                "Stored-symbol API omitted QLSMOKE after the synthetic demo: "
                                f"{json.dumps(stored_search, sort_keys=True)}"
                            )
                        page.get_by_role("status").get_by_text(
                            "1 locally stored symbol matched.", exact=True
                        ).wait_for(timeout=10000)
                        stored_symbol = (
                            page.get_by_role("region", name="Market data lookup")
                            .get_by_role("row")
                            .filter(has_text="QLSMOKE")
                        )
                        stored_symbol.wait_for(timeout=10000)
                        market_panel.locator("svg.ohlcv-chart").wait_for(timeout=10000)

                        page.get_by_role("textbox", name="Search stored symbols").fill("SP")
                        with page.expect_response(
                            lambda response: response_matches(
                                response, "/api/market-data/search", "GET"
                            ),
                            timeout=30000,
                        ) as benchmark_search_response:
                            page.get_by_role("button", name="Search locally stored").click()
                        if not benchmark_search_response.value.ok or not any(
                            instrument.get("symbol") == "SPY"
                            for instrument in benchmark_search_response.value.json()
                        ):
                            raise RuntimeError(
                                "Synthetic SPY benchmark was not available to stored-symbol search."
                            )
                        benchmark_symbol = market_panel.get_by_role("row").filter(has_text="SPY")
                        benchmark_symbol.wait_for(timeout=10000)
                        benchmark_symbol.get_by_role(
                            "button", name="Use SPY as instrument symbol"
                        ).click()
                        if (
                            page.get_by_label(
                                "Instrument symbol", exact=True
                            ).input_value()
                            != "SPY"
                        ):
                            raise RuntimeError(
                                "Stored-instrument search did not select the symbol."
                            )
                        market_panel.locator("svg.ohlcv-chart").wait_for(
                            state="detached", timeout=10000
                        )
                        expect(market_panel.locator(".market-facts strong")).to_have_text(
                            ["Not loaded"] * 3, timeout=10000
                        )
                        expect(market_panel.locator(".market-reports strong")).to_have_text(
                            ["Not loaded"] * 4
                            + [
                                "Unavailable — the API exposes a content fingerprint, "
                                "not a dataset-version identifier."
                            ],
                            timeout=10000,
                        )

                        page.get_by_role("textbox", name="Search stored symbols").fill("QL")
                        with page.expect_response(
                            lambda response: response_matches(
                                response, "/api/market-data/search", "GET"
                            ),
                            timeout=30000,
                        ) as restored_search_response:
                            page.get_by_role("button", name="Search locally stored").click()
                        if not restored_search_response.value.ok:
                            raise RuntimeError("Could not restore the synthetic symbol search.")
                        smoke_symbol = market_panel.get_by_role("row").filter(has_text="QLSMOKE")
                        smoke_symbol.wait_for(timeout=10000)
                        smoke_symbol.get_by_role(
                            "button", name="Use QLSMOKE as instrument symbol"
                        ).click()
                        if (
                            page.get_by_label(
                                "Instrument symbol", exact=True
                            ).input_value()
                            != "QLSMOKE"
                        ):
                            raise RuntimeError("Stored-instrument search did not restore QLSMOKE.")
                        if market_panel.locator("svg.ohlcv-chart").count():
                            raise RuntimeError(
                                "Selecting QLSMOKE displayed data before history was retrieved."
                            )
                        with page.expect_response(
                            lambda response: response_matches(
                                response, "/api/market-data/QLSMOKE", "GET"
                            ),
                            timeout=30000,
                        ) as restored_market_response:
                            market_panel.get_by_role("button", name="Retrieve history").click()
                        if not restored_market_response.value.ok:
                            raise RuntimeError("Could not retrieve QLSMOKE after selecting it.")
                        market_panel.get_by_role(
                            "img", name="Daily OHLC and volume for QLSMOKE"
                        ).wait_for(timeout=10000)

                        page.get_by_role("link", name="Backtesting").click()
                        wait_for_main_heading(page, "Backtesting")
                        page.locator("#backtesting").get_by_role(
                            "heading", name="Backtesting", exact=True
                        ).wait_for()
                        if page.locator("#bt-strategy").input_value() != str(demo_strategy["id"]):
                            raise RuntimeError(
                                "Synthetic demo did not select its strategy for backtesting."
                            )
                        date_inputs = page.locator('.bt-fields input[type="date"]')
                        date_inputs.nth(0).fill("2024-01-02")
                        date_inputs.nth(1).fill("2024-02-02")
                        number_inputs = page.locator('.bt-fields input[type="number"]')
                        for index, value in enumerate(("100000", "0.01", "1", "5")):
                            number_inputs.nth(index).fill(value)
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith("/api/backtests")
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as backtest_response:
                            page.get_by_role("button", name="Run backtest").click()
                        if backtest_response.value.status != 202:
                            raise RuntimeError(
                                "Backtest submission failed: "
                                f"HTTP {backtest_response.value.status}."
                            )
                        job = backtest_response.value.json()
                        job_id = job["id"]
                        result_route = f"**/api/backtests/{job_id}/result"
                        result_requests = {"count": 0, "after_manual_refresh": 0}
                        manual_refresh_started = {"value": False}

                        def fail_first_result_read(route) -> None:
                            result_requests["count"] += 1
                            if manual_refresh_started["value"]:
                                result_requests["after_manual_refresh"] += 1
                            if result_requests["count"] == 1:
                                route.fulfill(
                                    status=503,
                                    content_type="application/json",
                                    body='{"detail":"Temporary result read failure."}',
                                )
                            else:
                                route.continue_()

                        page.route(result_route, fail_first_result_read)
                        wait_for_completed_status(page, job_id)
                        result_error = (
                            page.locator(".bt-results")
                            .get_by_role("alert")
                            .filter(has_text="Temporary result read failure.")
                        )
                        result_error.wait_for(timeout=30000)
                        manual_refresh_started["value"] = True
                        page.get_by_role("region", name="Backtest jobs and results").get_by_role(
                            "button", name="Refresh", exact=True
                        ).click()
                        page.get_by_role("heading", name="Performance").wait_for(timeout=30000)
                        result_error.wait_for(state="hidden", timeout=30000)
                        if result_requests["after_manual_refresh"] < 1:
                            raise RuntimeError(
                                "Manual history refresh did not issue a follow-up result request "
                                f"(observed {result_requests['after_manual_refresh']} after "
                                "refresh; "
                                f"{result_requests['count']} total)."
                            )
                        page.unroute(result_route, fail_first_result_read)
                        export_path = assert_completed_backtest_ui(page, job_id)
                        export_url = (
                            export_path
                            if export_path.startswith("http")
                            else BASE_URL + export_path
                        )
                        exported = page.request.get(export_url, timeout=30000)
                        if exported.status != 200:
                            raise RuntimeError(f"Backtest export failed: HTTP {exported.status}.")
                        artifact = exported.json()
                        if not isinstance(artifact, dict) or not {
                            "result",
                            "performance",
                            "manifest",
                        }.issubset(artifact):
                            raise RuntimeError(
                                "Backtest export did not contain the persisted result."
                            )
                        listed_jobs = page.request.get(
                            f"{BASE_URL}/api/backtests?limit=100", timeout=30000
                        ).json()
                        listed_job = next(row for row in listed_jobs if row["id"] == job_id)
                        if listed_job["strategy_id"] != demo_strategy["id"]:
                            raise RuntimeError("Backtest did not use the synthetic demo strategy.")

                        second_config = dict(demo_strategy["config"])
                        second_config["threshold"] = 0.0001
                        second_strategy_response = page.request.post(
                            f"{BASE_URL}/api/strategies",
                            data={
                                "name": f"{demo_strategy['name']} comparison variant",
                                "description": "Synthetic browser comparison variant.",
                                "config": second_config,
                            },
                            timeout=30000,
                        )
                        if second_strategy_response.status != 201:
                            raise RuntimeError(
                                "Comparison strategy creation failed: "
                                f"HTTP {second_strategy_response.status}."
                            )
                        second_strategy = second_strategy_response.json()
                        page.reload(wait_until="domcontentloaded", timeout=30000)
                        page.get_by_text("Connected", exact=True).wait_for(timeout=10000)
                        page.get_by_role("link", name="Backtesting").click()
                        page.locator("#backtesting").get_by_role(
                            "heading", name="Backtesting", exact=True
                        ).wait_for()
                        page.locator("#bt-strategy").locator(
                            f'option[value="{second_strategy["id"]}"]'
                        ).wait_for(state="attached", timeout=30000)
                        page.locator("#bt-strategy").select_option(str(second_strategy["id"]))
                        date_inputs = page.locator('.bt-fields input[type="date"]')
                        date_inputs.nth(0).fill("2024-01-02")
                        date_inputs.nth(1).fill("2024-02-02")
                        number_inputs = page.locator('.bt-fields input[type="number"]')
                        for index, value in enumerate(("100000", "0.01", "1", "5")):
                            number_inputs.nth(index).fill(value)
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith("/api/backtests")
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as second_backtest_response:
                            page.get_by_role("button", name="Run backtest").click()
                        if second_backtest_response.value.status != 202:
                            raise RuntimeError(
                                "Comparison backtest submission failed: "
                                f"HTTP {second_backtest_response.value.status}."
                            )
                        second_job_id = second_backtest_response.value.json()["id"]
                        wait_for_completed_run(page, second_job_id)
                        second_export = page.request.get(
                            f"{BASE_URL}/api/backtests/{second_job_id}/export",
                            timeout=30000,
                        )
                        if second_export.status != 200:
                            raise RuntimeError(
                                f"Second backtest export failed: HTTP {second_export.status}."
                            )
                        second_artifact = second_export.json()
                        listed_jobs = page.request.get(
                            f"{BASE_URL}/api/backtests?limit=100", timeout=30000
                        ).json()
                        listed_job = next(row for row in listed_jobs if row["id"] == second_job_id)
                        if listed_job["strategy_id"] != second_strategy["id"]:
                            raise RuntimeError(
                                "Comparison backtest did not use its selected strategy."
                            )
                        final_equity = second_artifact["result"]["daily"][-1]["equity"]
                        formatted_equity = f"${final_equity:,.2f}"
                        page.get_by_text(
                            f"Latest completed backtest · run {second_artifact['run_id'][:10]}",
                            exact=True,
                        ).wait_for(timeout=30000)
                        page.get_by_text("FINAL SIMULATED TOTAL EQUITY", exact=True).locator(
                            "xpath=.."
                        ).get_by_text(formatted_equity, exact=True).wait_for(timeout=30000)

                        compare_labels = page.locator(".bt-compare label")
                        compare_labels.filter(has_text=f"Run #{job_id}").locator("input").check()
                        compare_labels.filter(has_text=f"Run #{second_job_id}").locator(
                            "input"
                        ).check()
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith("/api/backtests/compare")
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as comparison_response:
                            page.get_by_role("button", name="Compare runs").click()
                        if comparison_response.value.status != 200:
                            raise RuntimeError(
                                "Backtest comparison failed: "
                                f"HTTP {comparison_response.value.status}."
                            )
                        comparison = comparison_response.value.json()
                        comparison_ids = {row["job_id"] for row in comparison["rows"]}
                        if comparison_ids != {job_id, second_job_id}:
                            raise RuntimeError(
                                "Comparison response did not contain both selected runs."
                            )
                        page.get_by_role("heading", name="Descriptive comparison").wait_for(
                            timeout=30000
                        )
                        comparison_rows = (
                            page.locator(".bt-chart")
                            .filter(has_text="Descriptive comparison")
                            .locator("tbody tr")
                        )
                        if comparison_rows.count() != 2:
                            raise RuntimeError(
                                "Comparison table did not render both selected runs."
                            )
                        expected_thresholds = {
                            job_id: 0.0,
                            second_job_id: 0.0001,
                        }
                        for row in comparison_rows.all():
                            row_text = row.inner_text()
                            matched_id = next(
                                (
                                    run_id
                                    for run_id in expected_thresholds
                                    if f"#{run_id}" in row_text
                                ),
                                None,
                            )
                            if matched_id is None:
                                raise RuntimeError(
                                    "Comparison table is missing a selected run row."
                                )
                            row.locator("summary").click()
                            settings = json.loads(row.locator("code").inner_text())
                            if settings.get("threshold") != expected_thresholds[matched_id]:
                                raise RuntimeError(
                                    "Comparison table did not show each strategy setting."
                                )

                        page.get_by_role("link", name="Research / Models").click()
                        page.locator("#research-models").get_by_role(
                            "heading", name="Research / Models", exact=True
                        ).wait_for()
                        with tempfile.TemporaryDirectory(
                            prefix="quantlab-model-bundle-"
                        ) as model_temporary:
                            model_path = Path(model_temporary) / "synthetic-smoke.qmodel"
                            uses_t061_model = bool(args.model_backtest_bundle_archive)
                            model_holdout_start = (
                                VERTICAL_MODEL_HOLDOUT_START
                                if uses_t061_model
                                else SMOKE_HOLDOUT_START
                            )
                            model_holdout_end = (
                                VERTICAL_MODEL_HOLDOUT_END
                                if uses_t061_model
                                else SMOKE_HOLDOUT_END
                            )
                            model_source_sha = (
                                VERTICAL_MODEL_SOURCE_SHA if uses_t061_model else source_revision
                            )
                            model_bundle = (
                                model_bundle_from_evidence_archive(
                                    args.model_backtest_bundle_archive
                                )
                                if args.model_backtest_bundle_archive
                                else synthetic_model_bundle(source_revision)
                            )
                            model_path.write_bytes(model_bundle)
                            page.locator("#model-bundle").set_input_files(str(model_path))
                            imported_model = page.locator('[aria-label="Model bundle import"]')
                            imported_model.get_by_role("status").get_by_text(
                                MODEL_BUNDLE_IMPORT_STATUS, exact=True
                            ).wait_for(timeout=30000)
                            imported_model.get_by_text(
                                "Model metadata", exact=True
                            ).wait_for(timeout=30000)
                            model_id_text = imported_model.locator("code").inner_text()
                            if model_id_text != hashlib.sha256(model_bundle).hexdigest():
                                raise RuntimeError("Synthetic model import returned an invalid ID.")
                            imported_model.get_by_text(
                                f"Artifact ID: {model_id_text}", exact=True
                            ).wait_for(timeout=30000)
                            with page.expect_response(
                                lambda response: (
                                    response.url.endswith(f"/api/models/{model_id_text}/register")
                                    and response.request.method == "POST"
                                ),
                                timeout=30000,
                            ) as registration_response:
                                imported_model.get_by_role(
                                    "button", name="Register this artifact"
                                ).click()
                            if registration_response.value.status != 201:
                                raise RuntimeError(
                                    "Synthetic model registration failed: "
                                    f"HTTP {registration_response.value.status}."
                                )
                            expected_bundle_version = registration_response.value.json()[
                                "bundle_version"
                            ]
                            registry_model = page.locator(
                                '[aria-label="Registered models"]'
                            ).filter(has_text=model_id_text)
                            registry_model.get_by_text(
                                "unverified diagnostic; not evidence of profitability or "
                                "live performance"
                            ).wait_for(timeout=30000)
                            registry_model.get_by_role("button", name="Activate explicitly").click()
                            active_model = page.locator('[aria-label="Active models"]').filter(
                                has_text=model_id_text
                            )
                            active_model.wait_for(timeout=30000)
                            inference = page.locator('[aria-label="Local model inference"]')
                            inference.locator("#inference-model").select_option(model_id_text)
                            inference.locator("#inference-date").fill(
                                SMOKE_BACKTEST_START.isoformat()
                            )
                            inference.locator("#inference-symbols").fill("QLSMOKE")
                            inference.locator("#eligibility-source").fill("synthetic browser smoke")
                            with page.expect_response(
                                lambda response: (
                                    response.url.endswith(f"/api/models/{model_id_text}/predict")
                                    and response.request.method == "POST"
                                ),
                                timeout=30000,
                            ) as inference_response:
                                inference.get_by_role("button", name="Run local forecast").click()
                            if inference_response.value.status != 200:
                                raise RuntimeError(
                                    "Synthetic local inference failed: "
                                    f"HTTP {inference_response.value.status}."
                                )
                            predictions = inference_response.value.json()["predictions"]
                            if not predictions or predictions[0]["symbol"] != "QLSMOKE":
                                raise RuntimeError(
                                    "Synthetic inference did not return the eligible symbol."
                                )

                            strategy_config = dict(demo_strategy["config"])
                            strategy_config.update(
                                {
                                    "availability_policy": "reconstructed_assumption",
                                    "signal_cutoff_time": "19:00",
                                    "threshold": -1.0,
                                    "allocation_method": "mean_variance",
                                    "max_weight": 0.20,
                                    "risk_aversion": 1.0,
                                    "turnover_penalty": 0.0,
                                    "min_cash_weight": 0.25,
                                    "symbol_max_weights": {"QLSMOKE": 0.1},
                                }
                            )
                            page.get_by_role("navigation", name="Main navigation").get_by_role(
                                "link", name="Strategies"
                            ).click()
                            wait_for_main_heading(page, "Strategies")
                            page.locator("#strategies").get_by_role(
                                "heading", name="Strategies", exact=True
                            ).wait_for()
                            page.get_by_label("NAME", exact=False).fill(
                                "Synthetic model optimized smoke"
                            )
                            page.get_by_label("DESCRIPTION", exact=False).fill(
                                "Generated inputs; not a performance claim."
                            )
                            page.locator("#strategy-config").fill(
                                json.dumps(strategy_config, sort_keys=True)
                            )
                            page.locator("#strategy-model").locator(
                                f'option[value="{model_id_text}"]'
                            ).wait_for(state="attached", timeout=30000)
                            page.locator("#strategy-model").select_option(model_id_text)
                            with page.expect_response(
                                lambda response: (
                                    response.url.endswith("/api/strategies")
                                    and response.request.method == "POST"
                                ),
                                timeout=30000,
                            ) as strategy_update_response:
                                page.get_by_role("button", name="Create strategy").click()
                            strategy_response = strategy_update_response.value
                            strategy = strategy_response.json()
                            saved_config = strategy.get("config", {})
                            if (
                                strategy_response.status != 201
                                or strategy.get("name") != "Synthetic model optimized smoke"
                                or saved_config.get("model_artifact_id") != model_id_text
                                or saved_config.get("threshold") != -1.0
                                or saved_config.get("allocation_method") != "mean_variance"
                                or saved_config.get("max_weight") != 0.20
                                or saved_config.get("risk_aversion") != 1.0
                                or saved_config.get("turnover_penalty") != 0.0
                                or saved_config.get("min_cash_weight") != 0.25
                                or saved_config.get("symbol_max_weights") != {"QLSMOKE": 0.1}
                            ):
                                raise RuntimeError(
                                    "UI model strategy selection failed: "
                                    f"HTTP {strategy_update_response.value.status}."
                                )
                            strategy = exercise_strategy_ui_lifecycle(page, strategy)
                            saved_config = strategy.get("config")
                            if not isinstance(saved_config, dict):
                                raise RuntimeError(
                                    "Persisted model strategy configuration is invalid."
                                )
                            if (
                                saved_config.get("threshold") != -1.0
                                or saved_config.get("max_weight") != 0.20
                            ):
                                raise RuntimeError(
                                    "Persisted model strategy lost its submitted threshold or "
                                    "max weight."
                                )
                            saved_config = _model_backtest_config(strategy)
                            page.get_by_role("link", name="Backtesting").click()
                            wait_for_main_heading(page, "Backtesting")
                            page.locator("#backtesting").get_by_role(
                                "heading", name="Backtesting", exact=True
                            ).wait_for()
                            page.locator("#bt-strategy").select_option(str(strategy["id"]))
                            date_inputs = page.locator('.bt-fields input[type="date"]')
                            date_inputs.nth(0).fill(SMOKE_BACKTEST_START.isoformat())
                            date_inputs.nth(1).fill(SMOKE_BACKTEST_END.isoformat())
                            with page.expect_response(
                                lambda response: (
                                    response.url.endswith("/api/backtests")
                                    and response.request.method == "POST"
                                ),
                                timeout=30000,
                            ) as optimized_backtest_response:
                                page.get_by_role("button", name="Run backtest").click()
                            if optimized_backtest_response.value.status != 202:
                                raise RuntimeError(
                                    "Model-backed optimized backtest submission failed: "
                                    f"HTTP {optimized_backtest_response.value.status}: "
                                    f"{optimized_backtest_response.value.text()[:500]}"
                                )
                            optimized_job_id = optimized_backtest_response.value.json()["id"]
                            submitted_payload = (
                                optimized_backtest_response.value.request.post_data_json
                            )
                            submitted_start = (
                                date.fromisoformat(submitted_payload["start"])
                                if isinstance(submitted_payload, dict)
                                and submitted_payload.get("start")
                                == SMOKE_BACKTEST_START.isoformat()
                                else None
                            )
                            outside_declared_window = (
                                submitted_start is None
                                or (
                                    submitted_start <= model_holdout_end
                                    if uses_t061_model
                                    else submitted_start < model_holdout_start
                                )
                            )
                            if (
                                not isinstance(submitted_payload, dict)
                                or submitted_payload.get("start")
                                != SMOKE_BACKTEST_START.isoformat()
                                or submitted_payload.get("end") != SMOKE_BACKTEST_END.isoformat()
                                or outside_declared_window
                            ):
                                raise RuntimeError(
                                    "Model-backed backtest did not start after its "
                                    "synthetic holdout."
                                    if uses_t061_model
                                    else "Model-backed backtest did not start inside its "
                                    "synthetic holdout."
                                )
                            wait_for_completed_run(page, optimized_job_id)
                            optimized_export = page.request.get(
                                f"{BASE_URL}/api/backtests/{optimized_job_id}/export",
                                timeout=30000,
                            )
                            if optimized_export.status != 200:
                                raise RuntimeError(
                                    "Model-backed optimized backtest export failed: "
                                    f"HTTP {optimized_export.status}."
                                )
                            optimized_artifact = optimized_export.json()
                            optimized_manifest = optimized_artifact.get("manifest", {})
                            target_rows = optimized_manifest.get("events", [])
                            source_symbols, history_start, data_end = (
                                _backtest_source_history_request(
                                    SMOKE_BACKTEST_START, SMOKE_BACKTEST_END, saved_config
                                )
                            )
                            verification_bars = []
                            for symbol in source_symbols:
                                bars_response = page.request.get(
                                    f"{BASE_URL}/api/market-data/{symbol}",
                                    params={
                                        "start": history_start.isoformat(),
                                        "end": data_end.isoformat(),
                                    },
                                    timeout=30000,
                                )
                                if bars_response.status != 200:
                                    raise RuntimeError(
                                        f"Could not fetch {symbol} source history: "
                                        f"HTTP {bars_response.status}."
                                    )
                                symbol_bars = bars_response.json()
                                if not isinstance(symbol_bars, list) or any(
                                    not isinstance(row, dict) or row.get("symbol") != symbol
                                    for row in symbol_bars
                                ):
                                    raise RuntimeError(
                                        f"API returned invalid {symbol} source history."
                                    )
                                verification_bars.extend(symbol_bars)
                            validate_model_backtest_artifact(
                                optimized_artifact,
                                source_revision=source_revision,
                                model_id=model_id_text,
                                expected_bundle_version=expected_bundle_version,
                                start=date.fromisoformat(submitted_payload["start"]),
                                end=date.fromisoformat(submitted_payload["end"]),
                                holdout_start=model_holdout_start,
                                holdout_end=model_holdout_end,
                                require_post_holdout=uses_t061_model,
                                strategy_config=saved_config,
                                eligible_symbols_by_session=saved_config.get(
                                    "eligible_symbols_by_session", {}
                                ),
                                bars=verification_bars,
                            )
                            _validate_registered_model_event_forecasts(
                                page,
                                target_rows,
                                model_id=model_id_text,
                                expected_bundle_version=expected_bundle_version,
                                strategy_config=saved_config,
                            )
                            optimized_result_response = page.request.get(
                                f"{BASE_URL}/api/backtests/{optimized_job_id}/result",
                                timeout=30000,
                            )
                            job_response = page.request.get(
                                f"{BASE_URL}/api/backtests/{optimized_job_id}", timeout=30000
                            )
                            completed_jobs_response = page.request.get(
                                f"{BASE_URL}/api/backtests?limit=100&status=completed",
                                timeout=30000,
                            )
                            completed_jobs = (
                                completed_jobs_response.json()
                                if completed_jobs_response.status == 200
                                else []
                            )
                            completed_job_response = next(
                                (
                                    row
                                    for row in completed_jobs
                                    if isinstance(row, dict)
                                    and row.get("id") == optimized_job_id
                                ),
                                None,
                            )
                            if (
                                optimized_result_response.status != 200
                                or optimized_result_response.json() != optimized_artifact
                                or job_response.status != 200
                                or job_response.json().get("artifact_id")
                                != optimized_artifact.get("run_id")
                                or completed_jobs_response.status != 200
                                or completed_job_response is None
                                or completed_job_response.get("strategy_id") != strategy["id"]
                                or completed_job_response.get("strategy_version")
                                != strategy["version"]
                            ):
                                raise RuntimeError(
                                    "Persisted result, export, and completed job are not "
                                    "tied together."
                                )
                            if (
                                optimized_manifest.get("parameters", {}).get("allocation_method")
                                != "mean_variance"
                                or optimized_manifest.get("parameters", {}).get("model_artifact_id")
                                != model_id_text
                                or not target_rows
                            ):
                                raise RuntimeError(
                                    "Optimized backtest did not persist its model and allocation."
                                )
                            if optimized_manifest.get("code_revision") != source_revision:
                                raise RuntimeError(
                                    "Model-backed backtest artifact source SHA did not "
                                    "match checkout."
                                )
                            if not target_rows or any(
                                not event.get("signals")
                                or event.get("execution_session")
                                != next_xnys_session(
                                    date.fromisoformat(event["signal_session"])
                                ).isoformat()
                                or any(
                                    isinstance(signal.get(key), bool)
                                    or not isinstance(signal.get(key), (int, float))
                                    or not isfinite(signal[key])
                                    for signal in event["signals"]
                                    for key in (
                                        "expected_absolute_return_5d",
                                        "expected_benchmark_return_5d",
                                        "expected_excess_return_5d",
                                    )
                                )
                                for event in target_rows
                            ):
                                raise RuntimeError(
                                    "Model backtest forecasts or XNYS execution schedule "
                                    "are invalid."
                                )
                            for target in target_rows:
                                weights = target.get("weights")
                                cash_weight = target.get("cash_weight")
                                if (
                                    not isinstance(weights, dict)
                                    or any(
                                        not isinstance(weight, (int, float))
                                        or not 0 <= weight <= 0.1 + 1e-7
                                        for weight in weights.values()
                                    )
                                    or not isinstance(cash_weight, (int, float))
                                    or cash_weight + 1e-7 < 0.25
                                    or abs(sum(weights.values()) + cash_weight - 1.0) > 1e-6
                                ):
                                    raise RuntimeError(
                                        "Persisted optimizer targets violate the configured "
                                        "symbol cap, cash floor, or full-investment accounting."
                                    )
                            if not any(
                                target["weights"].get("QLSMOKE", 0.0) > 0 for target in target_rows
                            ):
                                raise RuntimeError(
                                    "Optimized backtest did not persist a positive target "
                                    "weight for its selected synthetic symbol."
                                )
                            process = restart_smoke_api(process, env=env, log_path=log_path)
                            page.reload(wait_until="domcontentloaded", timeout=30000)
                            page.get_by_text("Connected", exact=True).wait_for(timeout=30000)
                            page.get_by_text(optimized_artifact["run_id"], exact=True).wait_for(
                                timeout=30000
                            )
                            restarted_result = page.request.get(
                                f"{BASE_URL}/api/backtests/{optimized_job_id}/result",
                                timeout=30000,
                            )
                            restarted_export = page.request.get(
                                f"{BASE_URL}/api/backtests/{optimized_job_id}/export",
                                timeout=30000,
                            )
                            restarted_job = page.request.get(
                                f"{BASE_URL}/api/backtests/{optimized_job_id}",
                                timeout=30000,
                            )
                            restarted_completed_jobs_response = page.request.get(
                                f"{BASE_URL}/api/backtests?limit=100&status=completed",
                                timeout=30000,
                            )
                            restarted_completed_jobs = (
                                restarted_completed_jobs_response.json()
                                if restarted_completed_jobs_response.status == 200
                                else []
                            )
                            restarted_completed_job_response = next(
                                (
                                    row
                                    for row in restarted_completed_jobs
                                    if isinstance(row, dict)
                                    and row.get("id") == optimized_job_id
                                ),
                                None,
                            )
                            if (
                                restarted_result.status != 200
                                or restarted_result.json() != optimized_artifact
                                or restarted_export.status != 200
                                or restarted_export.json() != optimized_artifact
                                or restarted_job.status != 200
                                or restarted_job.json().get("status") != "completed"
                                or restarted_completed_jobs_response.status != 200
                                or restarted_completed_job_response is None
                                or restarted_completed_job_response.get("strategy_id")
                                != strategy["id"]
                                or restarted_completed_job_response.get("strategy_version")
                                != strategy["version"]
                                or restarted_job.json().get("artifact_id")
                                != optimized_artifact.get("run_id")
                            ):
                                raise RuntimeError(
                                    "Model backtest result, export, and run ID did not persist "
                                    "across API restart."
                                )
                            print(
                                json.dumps(
                                    model_backtest_receipt(
                                        source_revision,
                                        model_id_text,
                                        optimized_job_id,
                                        optimized_artifact["run_id"],
                                        optimized_manifest["input_bars_sha256"],
                                        model_holdout_start,
                                        model_holdout_end,
                                        model_source_sha,
                                    ),
                                    sort_keys=True,
                                    separators=(",", ":"),
                                    allow_nan=False,
                                )
                            )

                        page.get_by_role("link", name="Portfolio").click()
                        wait_for_main_heading(page, "Portfolio")
                        page.locator("#portfolio").get_by_role(
                            "heading", name="Portfolio", exact=True
                        ).wait_for(timeout=30000)
                        page.get_by_role("heading", name="Allocation history").wait_for(
                            timeout=30000
                        )
                        allocation_region = page.get_by_role(
                            "region", name="Allocation history table", exact=True
                        )
                        if (
                            allocation_region.count() != 1
                            or allocation_region.get_attribute("tabindex") != "0"
                        ):
                            raise RuntimeError(
                                "Portfolio allocation history is not a named, "
                                "keyboard-focusable region."
                            )
                        allocation_rows = page.locator(
                            '[aria-label="Historical allocation history"] tbody tr'
                        )
                        if allocation_rows.count() < 1:
                            raise RuntimeError(
                                "Portfolio allocation history did not render any rebalance rows."
                            )
                        ending_region = page.get_by_role(
                            "region",
                            name="Ending simulated share quantities table",
                            exact=True,
                        )
                        if (
                            ending_region.count() > 0
                            and ending_region.get_attribute("tabindex") != "0"
                        ):
                            raise RuntimeError(
                                "Portfolio ending quantities are not keyboard-focusable."
                            )

                        page.get_by_role("navigation", name="Main navigation").get_by_role(
                            "link", name="Paper Trading"
                        ).click()
                        wait_for_main_heading(page, "Paper Trading")
                        page.locator("#paper-trading").get_by_role(
                            "heading", name="Paper Trading", exact=True
                        ).wait_for(timeout=30000)
                        alpaca_box = page.locator(
                            '#paper-trading section[aria-labelledby="alpaca-paper-title"]'
                        )
                        alpaca_box.get_by_text("synthetic-paper-intent", exact=True).wait_for(
                            timeout=10000
                        )
                        alpaca_box.get_by_text(
                            "Emergency stop · active for synthetic-paper-account", exact=True
                        ).wait_for(timeout=10000)
                        alpaca_snapshot_gate["hold_next"] = True
                        alpaca_box.get_by_role("button", name="Refresh account").click()
                        deadline = time.monotonic() + 10
                        while alpaca_snapshot_gate["route"] is None and time.monotonic() < deadline:
                            page.wait_for_timeout(50)
                        if alpaca_snapshot_gate["route"] is None:
                            raise RuntimeError(
                                "Alpaca snapshot refresh was not held by the smoke gate."
                            )
                        alpaca_box.get_by_text(
                            "Loading Alpaca paper snapshot…", exact=True
                        ).wait_for(timeout=10000)
                        alpaca_box.get_by_text("synthetic-paper-intent", exact=True).wait_for(
                            state="hidden", timeout=10000
                        )
                        alpaca_box.get_by_text("No persisted order intents.", exact=True).wait_for(
                            timeout=10000
                        )
                        alpaca_box.get_by_text(
                            "Emergency stop · state unavailable", exact=True
                        ).wait_for(timeout=10000)
                        alpaca_snapshot_gate["route"].fulfill(
                            status=503,
                            content_type="application/json",
                            body='{"detail":"synthetic snapshot failure"}',
                        )
                        alpaca_box.get_by_text(
                            "Alpaca paper snapshot is unavailable. Refresh to try again.",
                            exact=True,
                        ).wait_for(timeout=10000)
                        alpaca_box.get_by_text("No persisted order intents.", exact=True).wait_for(
                            timeout=10000
                        )
                        alpaca_box.get_by_text(
                            "Emergency stop · state unavailable", exact=True
                        ).wait_for(timeout=10000)
                        page.locator("#paper-initial-cash").fill("10000")
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith("/api/paper-trading/accounts")
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as account_response:
                            page.get_by_role("button", name="Create account").click()
                        if account_response.value.status != 201:
                            raise RuntimeError(
                                "Local simulated account creation failed: "
                                f"HTTP {account_response.value.status}."
                            )
                        created_account = account_response.value.json()
                        account_id = created_account["id"]
                        if (
                            created_account["mode"] != "local_simulated"
                            or not isclose(created_account["cash_usd"], 10000.0, abs_tol=1e-9)
                            or not isclose(created_account["equity_usd"], 10000.0, abs_tol=1e-9)
                            or created_account["positions"]
                        ):
                            raise RuntimeError(
                                "The local simulated account did not start with the explicit "
                                "$10,000 cash balance and no positions."
                            )
                        order_box = page.locator(".paper-layout .paper-box").filter(
                            has=page.get_by_role("heading", name="Submit market order")
                        )
                        order_inputs = order_box.locator("input")
                        signal_session = date(2024, 1, 2)
                        execution_session = next_xnys_session(signal_session).isoformat()
                        order_inputs.nth(0).fill("QLSMOKE")
                        order_box.locator("select").select_option("buy")
                        order_inputs.nth(1).fill("1")
                        order_inputs.nth(2).fill(signal_session.isoformat())
                        account_url = f"{BASE_URL}/api/paper-trading/accounts/{account_id}"
                        emergency_stop_url = f"{account_url}/emergency-stop"
                        stop_response = page.request.post(emergency_stop_url)
                        if stop_response.status != 200:
                            raise RuntimeError("Could not activate the local paper emergency stop.")
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith(
                                    f"/api/paper-trading/accounts/{account_id}/orders"
                                )
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as rejected_response:
                            order_box.get_by_role("button", name="Submit order").click()
                        if rejected_response.value.status != 409:
                            raise RuntimeError(
                                "The emergency-stop order attempt was not rejected as expected."
                            )
                        rejected_order_id = rejected_response.value.request.post_data_json[
                            "client_order_id"
                        ]
                        rejected_detail_response = page.request.get(account_url)
                        if rejected_detail_response.status != 200:
                            raise RuntimeError(
                                "Could not verify the rejected order in account history."
                            )
                        rejected_detail = rejected_detail_response.json()
                        rejected_order = next(
                            (
                                order
                                for order in rejected_detail["orders"]
                                if order["client_order_id"] == rejected_order_id
                            ),
                            None,
                        )
                        rejected_request = rejected_response.value.request.post_data_json
                        if (
                            rejected_order is None
                            or rejected_order["status"] != "rejected"
                            or rejected_order["rejection_reason"] != "emergency_stop"
                            or rejected_order["symbol"] != rejected_request["symbol"]
                            or rejected_order["side"] != rejected_request["side"]
                            or rejected_order["quantity"] != rejected_request["quantity"]
                            or rejected_order["signal_session"]
                            != rejected_request["signal_session"]
                        ):
                            raise RuntimeError(
                                "Emergency-stop rejection was not persisted in account history."
                            )
                        page.get_by_text("EMERGENCY STOP ACTIVE", exact=True).wait_for(
                            timeout=30000
                        )
                        process = restart_smoke_api(process, env=env, log_path=log_path)
                        page.reload(wait_until="domcontentloaded", timeout=30000)
                        wait_for_main_heading(page, "Paper Trading")
                        page.get_by_text("EMERGENCY STOP ACTIVE", exact=True).wait_for(
                            timeout=30000
                        )
                        if not order_box.get_by_role("button", name="Submit order").is_disabled():
                            raise RuntimeError(
                                "The Paper Trading UI enabled order submission after the active "
                                "emergency stop survived an API restart."
                            )
                        stopped_detail_response = page.request.get(account_url, timeout=10000)
                        if stopped_detail_response.status != 200:
                            raise RuntimeError(
                                "The stopped local account did not load after API restart: "
                                f"HTTP {stopped_detail_response.status}."
                            )
                        stopped_detail = stopped_detail_response.json()
                        stopped_account = stopped_detail["account"]
                        stopped_rejection = next(
                            (
                                row
                                for row in stopped_detail["orders"]
                                if row["client_order_id"] == rejected_order_id
                            ),
                            None,
                        )
                        if (
                            stopped_account["id"] != account_id
                            or stopped_account["mode"] != "local_simulated"
                            or not stopped_detail["emergency_stop"]
                            or stopped_rejection is None
                            or stopped_rejection["status"] != "rejected"
                            or stopped_rejection["rejection_reason"] != "emergency_stop"
                        ):
                            raise RuntimeError(
                                "The active emergency stop or its original rejection did not "
                                "persist across API restart."
                            )
                        stop_restart_rejection_id = f"smoke-stop-restart-{account_id}"
                        stop_restart_request = {
                            "client_order_id": stop_restart_rejection_id,
                            "symbol": "QLSMOKE",
                            "side": "buy",
                            "quantity": 1,
                            "signal_session": signal_session.isoformat(),
                        }
                        stopped_order_response = page.request.post(
                            f"{account_url}/orders", data=stop_restart_request, timeout=10000
                        )
                        if stopped_order_response.status != 409:
                            raise RuntimeError(
                                "The server accepted an order while the persisted emergency "
                                "stop was active after restart."
                            )
                        stopped_order_detail_response = page.request.get(account_url, timeout=10000)
                        if stopped_order_detail_response.status != 200:
                            raise RuntimeError(
                                "Could not verify the post-restart emergency-stop rejection."
                            )
                        stopped_order_detail = stopped_order_detail_response.json()
                        stop_restart_rejection = next(
                            (
                                row
                                for row in stopped_order_detail["orders"]
                                if row["client_order_id"] == stop_restart_rejection_id
                            ),
                            None,
                        )
                        if (
                            not stopped_order_detail["emergency_stop"]
                            or stop_restart_rejection is None
                            or stop_restart_rejection["status"] != "rejected"
                            or stop_restart_rejection["rejection_reason"] != "emergency_stop"
                            or stop_restart_rejection["symbol"] != stop_restart_request["symbol"]
                            or stop_restart_rejection["side"] != stop_restart_request["side"]
                            or stop_restart_rejection["quantity"]
                            != stop_restart_request["quantity"]
                            or stop_restart_rejection["signal_session"]
                            != stop_restart_request["signal_session"]
                        ):
                            raise RuntimeError(
                                "The post-restart stopped order rejection was not persisted "
                                "with its original request."
                            )
                        clear_stop_response = page.request.delete(emergency_stop_url)
                        if clear_stop_response.status != 200:
                            raise RuntimeError("Could not clear the local paper emergency stop.")
                        order_inputs.nth(0).fill("QLSMOKE")
                        order_box.locator("select").select_option("buy")
                        order_inputs.nth(1).fill("1")
                        order_inputs.nth(2).fill(signal_session.isoformat())
                        page.evaluate(
                            """accountPath => {
                              const gate = window.__quantlabPaperDetailGate;
                              gate.target = accountPath;
                              gate.started = false;
                              gate.release = null;
                              gate.holdNext = true;
                            }""",
                            f"/api/paper-trading/accounts/{account_id}",
                        )
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith(f"/api/paper-trading/accounts/{account_id}")
                                and response.request.method == "GET"
                            ),
                            timeout=30000,
                        ) as refresh_response:
                            page.locator("#paper-trading .paper-controls").get_by_role(
                                "button", name="Refresh account"
                            ).click()
                            page.wait_for_function(
                                "window.__quantlabPaperDetailGate.started", timeout=10000
                            )
                            page.get_by_text("Loading account details…", exact=True).wait_for(
                                timeout=10000
                            )
                            if page.get_by_text(
                                "Account details are unavailable. Reload to try again.",
                                exact=True,
                            ).is_visible():
                                raise RuntimeError(
                                    "Paper-account refresh showed unavailable while the detail "
                                    "request was still pending."
                                )
                            page.evaluate("window.__quantlabPaperDetailGate.release()")
                        if (
                            refresh_response.value.status != 200
                            or refresh_response.value.json()["emergency_stop"]
                        ):
                            raise RuntimeError(
                                "The local account refresh did not clear the displayed stop."
                            )
                        page.get_by_text("ORDERS ENABLED", exact=True).wait_for(timeout=30000)
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith(
                                    f"/api/paper-trading/accounts/{account_id}/orders"
                                )
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as order_response:
                            order_box.get_by_role("button", name="Submit order").click()
                        if order_response.value.status != 200:
                            raise RuntimeError(
                                "Local simulated order submission failed: "
                                f"HTTP {order_response.value.status}."
                            )
                        submitted_order = order_response.value.json()
                        if submitted_order["client_order_id"] == rejected_order_id:
                            raise RuntimeError(
                                "Retry after a confirmed persisted rejection reused the old order "
                                "ID."
                            )
                        if (
                            submitted_order["status"] != "accepted"
                            or submitted_order["eligible_session"] != execution_session
                        ):
                            raise RuntimeError(
                                "Local simulated order was not accepted for the next session."
                            )
                        with page.expect_response(
                            lambda response: (
                                response.url.endswith(
                                    f"/api/paper-trading/accounts/{account_id}/process"
                                )
                                and response.request.method == "POST"
                            ),
                            timeout=30000,
                        ) as process_response:
                            page.get_by_role("button", name="Process due orders").click()
                        if process_response.value.status != 200:
                            raise RuntimeError(
                                "Local simulated order processing failed: "
                                f"HTTP {process_response.value.status}."
                            )
                        processed = process_response.value.json()
                        execution_bars_response = page.request.get(
                            f"{BASE_URL}/api/market-data/QLSMOKE",
                            params={"start": execution_session, "end": execution_session},
                            timeout=10000,
                        )
                        if execution_bars_response.status != 200:
                            raise RuntimeError(
                                "Could not load the exact synthetic next-session execution bar: "
                                f"HTTP {execution_bars_response.status}."
                            )
                        execution_bars = execution_bars_response.json()
                        if (
                            len(execution_bars) != 1
                            or execution_bars[0]["session"] != execution_session
                        ):
                            raise RuntimeError(
                                "Could not verify the exact synthetic next-session execution bar."
                            )
                        raw_open = float(execution_bars[0]["open"])
                        execution_close = float(execution_bars[0]["close"])
                        filled_order = next(
                            row
                            for row in processed["orders"]
                            if row["client_order_id"] == submitted_order["client_order_id"]
                        )
                        position = next(
                            row
                            for row in processed["account"]["positions"]
                            if row["symbol"] == "QLSMOKE"
                        )
                        if (
                            filled_order["status"] != "filled"
                            or filled_order["filled_quantity"] != 1
                            or not isfinite(raw_open)
                            or not isfinite(execution_close)
                            or not isclose(
                                float(filled_order["average_fill_price_usd"]),
                                raw_open,
                                abs_tol=1e-9,
                            )
                            or position["quantity"] != 1
                        ):
                            raise RuntimeError(
                                "Local simulated order did not produce the expected fill "
                                "and position."
                            )
                        page.get_by_role("heading", name="Recorded fills").wait_for(timeout=30000)
                        fill_row = (
                            page.locator(".paper-orders")
                            .filter(has=page.get_by_role("heading", name="Recorded fills"))
                            .get_by_role("row")
                            .filter(has_text="QLSMOKE")
                        )
                        fill_row.wait_for(timeout=30000)
                        if fill_row.locator("td").nth(3).inner_text().strip() != "1":
                            raise RuntimeError("Paper Trading did not render the completed fill.")
                        position_box = page.locator(".paper-layout .paper-box").filter(
                            has=page.get_by_role("heading", name="Current positions")
                        )
                        position_box.get_by_role("row").filter(has_text="QLSMOKE").wait_for(
                            timeout=30000
                        )
                        order_history = page.locator(".paper-orders").filter(
                            has=page.get_by_role("heading", name="Orders and history")
                        )
                        order_row = order_history.get_by_role("row").filter(
                            has_text=submitted_order["client_order_id"]
                        )
                        order_row.wait_for(timeout=30000)
                        order_cells = order_row.locator("td")
                        rendered_fill_price = re.sub(
                            r"[^0-9.-]", "", order_cells.nth(6).inner_text()
                        )
                        if (
                            order_cells.nth(3).inner_text().strip() != "1"
                            or order_cells.nth(4).inner_text().strip() != "1"
                            or order_cells.nth(5).inner_text().strip() != "0"
                            or not rendered_fill_price
                            or not isclose(
                                float(rendered_fill_price),
                                float(filled_order["average_fill_price_usd"]),
                                abs_tol=0.005,
                            )
                        ):
                            raise RuntimeError(
                                "Paper Trading order history did not render requested, filled, "
                                "remaining, and average-fill values accurately."
                            )

                        process = restart_smoke_api(process, env=env, log_path=log_path)
                        page.reload(wait_until="domcontentloaded", timeout=30000)
                        wait_for_main_heading(page, "Paper Trading")
                        persisted_detail_response = page.request.get(account_url, timeout=10000)
                        if persisted_detail_response.status != 200:
                            raise RuntimeError(
                                "The local simulated account did not load after API restart: "
                                f"HTTP {persisted_detail_response.status}."
                            )
                        persisted_detail = persisted_detail_response.json()
                        persisted_account = persisted_detail["account"]
                        persisted_order = next(
                            (
                                row
                                for row in persisted_detail["orders"]
                                if row["client_order_id"] == submitted_order["client_order_id"]
                            ),
                            None,
                        )
                        persisted_rejection = next(
                            (
                                row
                                for row in persisted_detail["orders"]
                                if row["client_order_id"] == rejected_order_id
                            ),
                            None,
                        )
                        persisted_stop_restart_rejection = next(
                            (
                                row
                                for row in persisted_detail["orders"]
                                if row["client_order_id"] == stop_restart_rejection_id
                            ),
                            None,
                        )
                        persisted_position = next(
                            (
                                row
                                for row in persisted_account["positions"]
                                if row["symbol"] == "QLSMOKE"
                            ),
                            None,
                        )
                        cash_usd = float(persisted_account["cash_usd"])
                        equity_usd = float(persisted_account["equity_usd"])
                        persisted_data_session = persisted_detail["data_session"]
                        mark_bars_response = page.request.get(
                            f"{BASE_URL}/api/market-data/QLSMOKE",
                            params={"start": persisted_data_session, "end": persisted_data_session},
                            timeout=10000,
                        )
                        if mark_bars_response.status != 200:
                            raise RuntimeError(
                                "Could not load the exact synthetic account-mark bar after restart."
                            )
                        mark_bars = mark_bars_response.json()
                        if len(mark_bars) != 1 or mark_bars[0]["session"] != persisted_data_session:
                            raise RuntimeError(
                                "Could not verify the exact synthetic account-mark bar "
                                "after restart."
                            )
                        expected_cash_usd = 10000.0 - raw_open
                        expected_position_value_usd = float(mark_bars[0]["close"])
                        position_value_usd = sum(
                            float(row["market_value_usd"]) for row in persisted_account["positions"]
                        )
                        if (
                            persisted_account["id"] != account_id
                            or persisted_account["mode"] != "local_simulated"
                            or not isfinite(cash_usd)
                            or not isfinite(equity_usd)
                            or not isclose(cash_usd, expected_cash_usd, abs_tol=0.01)
                            or not isclose(
                                float(persisted_position["market_value_usd"])
                                if persisted_position is not None
                                else float("nan"),
                                expected_position_value_usd,
                                abs_tol=0.01,
                            )
                            or not isclose(
                                position_value_usd, expected_position_value_usd, abs_tol=0.01
                            )
                            or not isclose(cash_usd + position_value_usd, equity_usd, abs_tol=0.01)
                            or persisted_detail["execution_assumptions"]["commission_bps"] != 0
                            or persisted_detail["execution_assumptions"]["slippage_bps"] != 0
                            or persisted_detail["emergency_stop"]
                            or persisted_order is None
                            or persisted_order["status"] != "filled"
                            or persisted_order["quantity"] != 1
                            or persisted_order["filled_quantity"] != 1
                            or (
                                persisted_order["quantity"]
                                - persisted_order["filled_quantity"]
                            )
                            != 0
                            or persisted_order["eligible_session"] != execution_session
                            or not isclose(
                                float(persisted_order["average_fill_price_usd"]),
                                float(filled_order["average_fill_price_usd"]),
                                abs_tol=1e-9,
                            )
                            or persisted_rejection is None
                            or persisted_rejection["status"] != "rejected"
                            or persisted_rejection["rejection_reason"] != "emergency_stop"
                            or persisted_stop_restart_rejection is None
                            or persisted_stop_restart_rejection["status"] != "rejected"
                            or persisted_stop_restart_rejection["rejection_reason"]
                            != "emergency_stop"
                            or len(persisted_account["positions"]) != 1
                            or persisted_position is None
                            or persisted_position["quantity"] != 1
                        ):
                            raise RuntimeError(
                                "Local simulated account, rejected order, fill, position, or "
                                "cleared emergency-stop state did not persist across API restart."
                            )
                        page.get_by_role("heading", name="Recorded fills").wait_for(timeout=30000)
                        persisted_fill_row = (
                            page.locator(".paper-orders")
                            .filter(has=page.get_by_role("heading", name="Recorded fills"))
                            .get_by_role("row")
                            .filter(has_text="QLSMOKE")
                        )
                        persisted_fill_row.wait_for(timeout=30000)
                        if persisted_fill_row.locator("td").nth(3).inner_text().strip() != "1":
                            raise RuntimeError(
                                "Paper Trading did not render the persisted fill after API restart."
                            )
                        persisted_position_box = page.locator(".paper-layout .paper-box").filter(
                            has=page.get_by_role("heading", name="Current positions")
                        )
                        persisted_position_box.get_by_role("row").filter(
                            has_text="QLSMOKE"
                        ).wait_for(timeout=30000)
                        persisted_order_row = (
                            page.locator(".paper-orders")
                            .filter(has=page.get_by_role("heading", name="Orders and history"))
                            .get_by_role("row")
                            .filter(has_text=submitted_order["client_order_id"])
                        )
                        persisted_order_row.wait_for(timeout=30000)
                        persisted_order_cells = persisted_order_row.locator("td")
                        persisted_fill_price = re.sub(
                            r"[^0-9.-]", "", persisted_order_cells.nth(6).inner_text()
                        )
                        if (
                            persisted_order_cells.nth(3).inner_text().strip() != "1"
                            or persisted_order_cells.nth(4).inner_text().strip() != "1"
                            or persisted_order_cells.nth(5).inner_text().strip() != "0"
                            or not persisted_fill_price
                            or not isclose(float(persisted_fill_price), raw_open, abs_tol=0.005)
                        ):
                            raise RuntimeError(
                                "Paper Trading order and raw-open fill details did not persist "
                                "accurately across API restart."
                            )

                        check_synthetic_market_data_after_restart(page, market_bars, fingerprint)
                        check_synthetic_demo_strategy_after_restart(
                            page, demo_strategy_snapshot
                        )

                        paper_bars = [execution_bars[0], mark_bars[0]]
                        paper_bars_sha256 = hashlib.sha256(
                            json.dumps(
                                paper_bars, sort_keys=True, separators=(",", ":")
                            ).encode("utf-8")
                        ).hexdigest()
                        paper_result = {
                            "source_sha": source_revision,
                            "runtime": {
                                "platform": platform.platform(),
                                "python": platform.python_version(),
                            },
                            "synthetic_input": {
                                "symbol": "QLSMOKE",
                                "signal_session": signal_session.isoformat(),
                                "execution_session": execution_session,
                                "mark_session": persisted_data_session,
                                "bars_sha256": paper_bars_sha256,
                                "execution_bar": execution_bars[0],
                                "mark_bar": mark_bars[0],
                            },
                            "account_id": account_id,
                            "orders": {
                                "rejected_with_stop_active": rejected_order_id,
                                "rejected_after_restart": stop_restart_rejection_id,
                                "filled": submitted_order["client_order_id"],
                            },
                            "fill": {
                                "status": persisted_order["status"],
                                "quantity": persisted_order["filled_quantity"],
                                "raw_open_price_usd": persisted_order[
                                    "average_fill_price_usd"
                                ],
                            },
                            "account_after_restart": {
                                "cash_usd": cash_usd,
                                "positions": persisted_account["positions"],
                                "equity_usd": equity_usd,
                                "commission_bps": persisted_detail[
                                    "execution_assumptions"
                                ]["commission_bps"],
                                "slippage_bps": persisted_detail[
                                    "execution_assumptions"
                                ]["slippage_bps"],
                            },
                        }
                        print(
                            "PAPER_LIFECYCLE_RESULT="
                            + json.dumps(paper_result, sort_keys=True),
                            flush=True,
                        )

                        page.get_by_role("link", name="Settings").click()
                        wait_for_main_heading(page, "Settings")
                        page.get_by_role("heading", name="Settings", exact=True).wait_for()
                        diagnostics_error = page.get_by_role("alert").filter(
                            has_text="temporary diagnostics failure"
                        )
                        diagnostics_error.wait_for(timeout=15000)
                        if diagnostics_requests["count"] < 1:
                            raise RuntimeError(
                                "Settings smoke did not intercept the initial diagnostics request."
                            )
                        diagnostics_retry_allowed["value"] = True
                        page.get_by_role("button", name="Retry diagnostics").click()
                        page.get_by_text(str(data_dir), exact=True).wait_for(timeout=15000)
                        page.get_by_text("API TOKEN", exact=True).wait_for()
                        if not external:
                            page.locator("dt:has-text('API TOKEN') + dd").get_by_text(
                                "Not configured", exact=True
                            ).wait_for()
                        page.evaluate(
                            """() => {
                                const fetch = window.fetch.bind(window);
                                window.fetch = (input, init) =>
                                    String(input).endsWith("/api/settings/logs/clear")
                                        ? new Promise(resolve => {
                                            window.quantlabReleaseLogClear = () =>
                                                resolve(
                                                    new Response(
                                                        JSON.stringify({cleared: true}),
                                                        {
                                                            status: 200,
                                                            headers: {
                                                                "Content-Type": "application/json",
                                                            },
                                                        },
                                                    ),
                                                );
                                        })
                                        : fetch(input, init);
                            }"""
                        )
                        page.once("dialog", lambda dialog: dialog.accept())
                        page.get_by_role("button", name="Clear service log").click()
                        page.get_by_role("button", name="Clearing…").wait_for()
                        if not page.get_by_role(
                            "button", name="Calculate storage use"
                        ).is_disabled():
                            raise RuntimeError(
                                "Storage scan stayed enabled during service-log clearing."
                            )
                        page.evaluate("window.quantlabReleaseLogClear()")
                        page.get_by_role("button", name="Clear service log").wait_for()
                        page.evaluate(
                            "Object.defineProperty(navigator, 'clipboard', {configurable: true, "
                            "value: {writeText: async text => {window.quantlabClipboard = text}}})"
                        )
                        backup_box = page.locator(".settings-box").filter(
                            has=page.get_by_role("heading", name="Backup and restore")
                        )
                        backup_commands = backup_box.locator("pre").nth(0).text_content().strip()
                        page.get_by_role("button", name="Copy backup commands").click()
                        app_command = (
                            'APP="$HOME/Library/Application Support/QuantLab/app/scripts/quantlab"'
                        )
                        active_data_dir = "'" + str(data_dir).replace("'", "'\\''") + "'"
                        required_backup_steps = (
                            app_command,
                            "backup-state",
                            f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" stop',
                            f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" backup '
                            '"$HOME/QuantLab-backup.zip"',
                            f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" start',
                        )
                        backup_step_positions = [
                            backup_commands.find(step) for step in required_backup_steps
                        ]
                        if (
                            any(position < 0 for position in backup_step_positions)
                            or backup_step_positions != sorted(backup_step_positions)
                        ):
                            raise RuntimeError(
                                "Displayed backup commands omitted or reordered required CLI "
                                "safeguards."
                            )
                        if page.evaluate("window.quantlabClipboard") != backup_commands:
                            raise RuntimeError(
                                "Backup command copy did not match the displayed CLI sequence."
                            )

                        restore_commands = backup_box.locator("pre").nth(1).text_content().strip()
                        required_restore_steps = (
                            app_command,
                            f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" stop',
                            f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" restore '
                            '"$HOME/QuantLab-backup.zip" '
                            '"$HOME/Library/Application Support/QuantLab-restored"',
                            'QUANTLAB_DATA_DIR="$HOME/Library/Application Support/'
                            'QuantLab-restored" "$APP" start',
                        )
                        restore_step_positions = [
                            restore_commands.find(step) for step in required_restore_steps
                        ]
                        if (
                            any(position < 0 for position in restore_step_positions)
                            or restore_step_positions != sorted(restore_step_positions)
                        ):
                            raise RuntimeError(
                                "Displayed restore commands omitted or reordered the new-directory "
                                "restore sequence."
                            )

                        restore_button = page.get_by_role("button", name="Copy restore commands…")
                        dialog_messages = []

                        def dismiss_restore_confirmation(dialog) -> None:
                            dialog_messages.append(dialog.message)
                            dialog.dismiss()

                        page.once("dialog", dismiss_restore_confirmation)
                        restore_button.click()
                        if (
                            not dialog_messages
                            or "Copy restore commands" not in dialog_messages[0]
                            or page.evaluate("window.quantlabClipboard") != backup_commands
                        ):
                            raise RuntimeError(
                                "Dismissing restore confirmation changed the clipboard."
                            )

                        page.once("dialog", lambda dialog: dialog.accept())
                        restore_button.click()
                        page.get_by_role("status").filter(
                            has_text="Restore commands copied"
                        ).wait_for()
                        if page.evaluate("window.quantlabClipboard") != restore_commands:
                            raise RuntimeError(
                                "Restore command copy did not target a new data directory."
                            )

                        reset_button = page.get_by_role("button", name="Copy reset commands…")
                        dialog_messages = []

                        def dismiss_reset_confirmation(dialog) -> None:
                            dialog_messages.append(dialog.message)
                            dialog.dismiss()

                        page.once("dialog", dismiss_reset_confirmation)
                        reset_button.click()
                        if (
                            not dialog_messages
                            or "irreversibly delete" not in dialog_messages[0]
                            or page.evaluate("window.quantlabClipboard") != restore_commands
                        ):
                            raise RuntimeError(
                                "Dismissing reset confirmation changed the clipboard."
                            )

                        page.once("dialog", lambda dialog: dialog.accept())
                        reset_button.click()
                        reset_commands = "\n".join(
                            (
                                app_command,
                                f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" stop && '
                                f'QUANTLAB_DATA_DIR={active_data_dir} "$APP" reset-data',
                            )
                        )
                        if page.evaluate("window.quantlabClipboard") != reset_commands:
                            raise RuntimeError("Reset command copy did not match the CLI sequence.")
                        page.set_viewport_size({"width": 390, "height": 844})
                        mobile_navigation = page.get_by_role("navigation", name="Mobile navigation")
                        mobile_navigation.wait_for(state="visible")
                        if page.get_by_role("navigation", name="Main navigation").is_visible():
                            raise RuntimeError(
                                "Desktop navigation remained visible at mobile width."
                            )
                        mobile_navigation.get_by_role("link", name="Backtest", exact=True).click()
                        wait_for_main_heading(page, "Backtesting")
                        active_mobile_link = mobile_navigation.locator('[aria-current="location"]')
                        if (
                            active_mobile_link.count() != 1
                            or active_mobile_link.get_attribute("href") != "#backtesting"
                        ):
                            raise RuntimeError(
                                "Mobile navigation did not track the selected section."
                            )
                        # shortcut: external mode checks page reload only; use the default run for
                        # persistence across an API restart.
                        persistence_check = "page reload" if external else "API restart"
                        smoke_label = (
                            "External-service browser smoke"
                            if external
                            else "Colab browser smoke"
                        )
                        print(
                            f"{smoke_label} passed: health, synthetic demo, model bundle "
                            "import/register/activation/inference, model-selected mean-variance "
                            f"backtest with result/export/run ID persisted across "
                            f"{persistence_check}, "
                            "backtest, three completed backtests, descriptive comparison table, "
                            "historical allocation rows, local simulated paper fill and account "
                            f"history persisted across {persistence_check}, persisted export, "
                            "isolated "
                            "Settings data directory, backup/restore/reset "
                            "command copying, and mobile navigation state."
                        )
                    finally:
                        browser.close()
            finally:
                if process is not None and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


if __name__ == "__main__":
    main()
