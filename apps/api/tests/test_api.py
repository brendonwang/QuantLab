import asyncio
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from datetime import time as datetime_time
from itertools import product
from pathlib import Path
from threading import Barrier, Event, Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from alembic.script import ScriptDirectory
from app.alpaca import AlpacaError
from app.broker import (
    AccountSnapshot,
    ExecutionMode,
    MarketOrderRequest,
    OrderSnapshot,
    PositionSnapshot,
)
from app.config import Settings
from fastapi.testclient import TestClient
from pydantic import ValidationError
from quantlab_core import (
    DEFAULT_ETF_INSTRUMENTS,
    DEFAULT_ETF_UNIVERSE_ID,
    FEATURE_COLUMNS,
    BacktestArtifactStore,
    CorporateActionEvent,
    CovarianceEstimate,
    DailyOHLCV,
    LightGBMRegressor,
    ParquetMarketDataStore,
    PreTradeRiskContext,
    RidgeRegressor,
    default_etf_universe_snapshot,
    export_model_bundle,
    input_bars_sha256,
    load_model_bundle,
    make_training_dataset_manifest,
    make_training_job_bundle,
    next_xnys_session,
    previous_xnys_session,
    run_training_job,
    synthetic_daily_bars,
    verifiable_synthetic_daily_bars,
    xnys_sessions,
)
from quantlab_core.market_data import _alpaca_provenance_label
from quantlab_core.training_job import ALPACA_RETRIEVAL
from sqlalchemy import select, text
from sqlalchemy.orm import Session

with patch("app.credentials._keychain_read", return_value=None):
    import app.main as main
    from app.main import (
        BacktestJob,
        BrokerEmergencyStop,
        BrokerOrderIntent,
        ExperimentOut,
        ExperimentRun,
        LocalPaperRiskSettings,
        MarketDataIngestionJob,
        ModelActivation,
        ModelRegistration,
        OrderIntentConflict,
        OrderOutcomeUnknown,
        SimulatedAccount,
        SimulatedAccountCreate,
        StrategyVersion,
        _alpaca_rights_review_is_current,
        _backtest_worker,
        _engines,
        _execute_backtest,
        _migrated_databases,
        _paper_ledger,
        _paper_orders,
        _tiingo_rights_review_is_current,
        app,
        clear_emergency_stop,
        emergency_stop,
        reconcile_broker_orders,
        submit_idempotent_order,
    )

TIINGO_REVIEW = json.dumps({
    "provider": "Tiingo", "plan_tier": "Professional", "terms_url": "https://app.tiingo.com/tos/",
    "reviewed_on": date.today().isoformat(), "local_retention_allowed": True,
    "derived_artifacts_allowed": True, "cloud_processing_allowed": True,
})
ALPACA_REVIEW = json.dumps({
    "provider": "Alpaca", "plan_tier": "Basic", "feed": "iex",
    "terms_url": "https://docs.alpaca.markets/us/docs/about-market-data-api",
    "reviewed_on": date.today().isoformat(), "local_retention_allowed": True,
    "derived_artifacts_allowed": False, "cloud_processing_allowed": False,
})


def _versioned_rights_review(
    review: dict,
    *,
    personal_research_allowed: bool = True,
    local_visualization_allowed: bool = True,
    redistribution_allowed: bool = True,
    source_retention_allowed: bool | None = None,
    derived_artifacts_allowed: bool | None = None,
    cloud_processing_allowed: bool | None = None,
) -> dict:
    versioned = {
        **review,
        "rights_review_version": 2,
        "personal_research_allowed": personal_research_allowed,
        "local_visualization_allowed": local_visualization_allowed,
        "redistribution_allowed": redistribution_allowed,
    }
    for field, value in (
        ("source_retention_allowed", source_retention_allowed),
        ("derived_artifacts_allowed", derived_artifacts_allowed),
        ("cloud_processing_allowed", cloud_processing_allowed),
    ):
        if value is not None:
            versioned[field] = value
    return versioned


TIINGO_REVIEW_V2 = json.dumps(_versioned_rights_review(json.loads(TIINGO_REVIEW)))


def _reviewed_tiingo_bar(
    symbol: str,
    session: date,
    open_: float = 10,
    high: float = 12,
    low: float = 9,
    close: float = 11,
    volume: float = 100,
    *,
    review: dict | None = None,
    **kwargs,
) -> DailyOHLCV:
    versioned_review = review or _versioned_rights_review(json.loads(TIINGO_REVIEW))
    return DailyOHLCV(
        symbol,
        session,
        open_,
        high,
        low,
        close,
        volume,
        "Tiingo",
        "fixture",
        rights_review_json=json.dumps(
            versioned_review, sort_keys=True, separators=(",", ":")
        ),
        data_origin="provider_api",
        **kwargs,
    )


ALPACA_REVIEW_V2 = json.dumps(_versioned_rights_review(json.loads(ALPACA_REVIEW)))


def _valid_model_bundle(
    dataset_manifest_sha256: str = "a" * 64,
    *,
    source_revision: str = "a" * 40,
    provider: str = "synthetic",
    model_type: str = "ridge",
    ridge_alpha: float = 0.5,
) -> bytes:
    features = pl.DataFrame(
        [[float(row + column) for column in range(len(FEATURE_COLUMNS))] for row in range(12)],
        schema=FEATURE_COLUMNS,
        orient="row",
    )
    model_settings = (
        {"type": "ridge", "alpha": ridge_alpha}
        if model_type == "ridge"
        else {
            "type": "lightgbm",
            "learning_rate": 0.05,
            "num_leaves": 4,
            "num_boost_round": 2,
        }
    )
    if model_type == "ridge":
        model = RidgeRegressor(alpha=ridge_alpha).fit(features, np.full(features.height, 0.05))
    elif model_type == "lightgbm":
        model = LightGBMRegressor(
            learning_rate=0.05, num_leaves=4, num_boost_round=2, seed=42
        ).fit(features, np.full(features.height, 0.05))
    else:
        raise ValueError("unsupported API test model type")
    purge = xnys_sessions(date(2024, 6, 28), date(2024, 7, 17))
    dataset = {
        "provider": provider,
        "manifest_sha256": dataset_manifest_sha256,
        "retrieval": (
            ALPACA_RETRIEVAL
            if provider == "alpaca"
            else (
                "Generated synthetic feature rows and targets for an ephemeral smoke artifact; "
                "no external data provider, market-data license, or provider credential."
                if provider == "synthetic"
                else "Tiingo adjusted daily OHLCV from immutable Parquet inputs; "
                "no live retrieval or provider credential."
            )
        ),
        "development_start": "2024-01-02",
        "development_end": "2024-12-31",
        "holdout_start": "2025-01-10",
        "holdout_end": "2025-06-30",
    }
    if provider == "alpaca":
        dataset["market_data"] = {"feed": "iex", "adjustment": "all"}
    job = make_training_job_bundle(
        {
            "format": "quantlab-training-job-v1",
            "job_id": "api-inference-test",
            "strategy": {"name": "momentum_baseline", "market_symbol": "SPY"},
            "features": list(FEATURE_COLUMNS),
            "target": {
                "name": "absolute_five_session_open_to_open_return",
                "horizon_sessions": 5,
                "entry": "next_open",
                "exit": "open_after_five_sessions",
            },
            "dataset": dataset,
            "split": {
                "train_start": "2024-01-02",
                "train_end": purge[0].isoformat(),
                "validation_start": purge[12].isoformat(),
                "validation_end": "2024-12-20",
                "purge_sessions": 6,
            },
            "seed": 42,
            "model": model_settings,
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
    return export_model_bundle(
        model,
        features.tail(3),
        training_job=job,
        validation_mse=0.0025,
        source_revision=source_revision,
    )


def _corrupt_model_bundle_deflate(bundle: bytes, member_name: str) -> bytes:
    raw = bytearray(bundle)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        member = archive.getinfo(member_name)
        offset = member.header_offset
        name_length = int.from_bytes(raw[offset + 26 : offset + 28], "little")
        extra_length = int.from_bytes(raw[offset + 28 : offset + 30], "little")
        raw[offset + 30 + name_length + extra_length] = 0x06
    return bytes(raw)


def _unsupported_model_bundle_compression(bundle: bytes, member_name: str) -> bytes:
    raw = bytearray(bundle)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        member = archive.getinfo(member_name)
        raw[member.header_offset + 8 : member.header_offset + 10] = (99).to_bytes(2, "little")
        central = raw.find(b"PK\x01\x02")
        while central >= 0:
            name_length = int.from_bytes(raw[central + 28 : central + 30], "little")
            name = bytes(raw[central + 46 : central + 46 + name_length]).decode()
            if name == member_name:
                raw[central + 10 : central + 12] = (99).to_bytes(2, "little")
                break
            central = raw.find(b"PK\x01\x02", central + 4)
    return bytes(raw)


def _deeply_nested_model_bundle_json(bundle: bytes, member_name: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(bundle)) as source:
        members = {name: source.read(name) for name in source.namelist()}
    members[member_name] = (
        b'{"format":"quantlab-model-bundle-v1","nested":'
        + b"[" * 10000
        + b"0"
        + b"]" * 10000
        + b"}"
    )
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in members.items():
            target.writestr(name, data)
    return output.getvalue()


def _model_comparison_payload():
    fold_dates = ("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08")

    def summary(model, delta):
        mse = 0.1 if model == "momentum_baseline" else 0.09
        return {
            "model": model,
            "sample_count": 5,
            "pooled_mse": mse,
            "pooled_mae": 0.2,
            "best_fold_mse": mse,
            "median_fold_mse": mse,
            "worst_fold_mse": mse,
            "fold_mse_range": 0.0,
            "pooled_mse_delta_vs_momentum_baseline": delta,
            "folds": [
                {
                    "fold": index,
                    "validation_start": fold_dates[index - 1],
                    "validation_end": fold_dates[index - 1],
                    "sample_count": 1,
                    "mse": mse,
                    "mae": 0.2,
                    "mse_delta_vs_momentum_baseline": delta,
                }
                for index in range(1, 6)
            ],
        }

    return {
        "format": "quantlab-model-comparison-v2",
        "job_id": "comparison-test",
        "dataset_manifest_sha256": "a" * 64,
        "input_files_sha256": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64},
        "license_review": {
            "provider_plan": "retention-permitted plan",
            "terms_url": "https://www.tiingo.com/terms",
            "reviewed_on": "2024-01-02",
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
        },
        "report": {
            "target": "absolute_five_session_open_to_open_return",
            "verification_status": "unverified",
            "baseline_model": "momentum_baseline",
            "models": [summary("momentum_baseline", 0.0), summary("ridge", -0.01)],
        },
    }


def _order_snapshot(
    request: MarketOrderRequest, mode: ExecutionMode = ExecutionMode.ALPACA_PAPER
) -> OrderSnapshot:
    return OrderSnapshot(
        mode=mode,
        client_order_id=request.client_order_id,
        broker_order_id="remote-1",
        symbol=request.symbol,
        side=request.side,
        quantity=request.quantity,
        signal_session=request.signal_session,
        eligible_session=request.eligible_session,
        status="accepted",
        filled_quantity=0,
        average_fill_price_usd=None,
    )


def _risk_context(
    request: MarketOrderRequest,
    *,
    mode: ExecutionMode = ExecutionMode.ALPACA_PAPER,
    account_id: str = "account-1",
    cash_usd: float = 100_000,
    equity_usd: float = 100_000,
):
    return PreTradeRiskContext(
        mode=mode.value,
        account_id=account_id,
        signal_session=request.signal_session,
        cash_usd=cash_usd,
        equity_usd=equity_usd,
        positions={},
        pending_orders=(),
        reference_bars=(
            DailyOHLCV(
                request.symbol,
                request.signal_session,
                100,
                101,
                99,
                100,
                100_000,
            ),
        ),
    )


class FakeBroker:
    def __init__(self, mode=ExecutionMode.ALPACA_PAPER):
        self.mode = mode
        self.submits = 0
        self.lookups = 0
        self.snapshot = None
        self.raise_submit = False
        self.orders = []
        self.positions = []
        self.now = datetime(2025, 1, 2, 19, 0, tzinfo=ZoneInfo("America/New_York"))
        self.cancel_error = False
        self.cancel_pending = False
        self.cancel_calls = []

    def submit_order(self, request):
        self.submits += 1
        if self.raise_submit:
            raise RuntimeError("ambiguous broker outcome")
        self.snapshot = _order_snapshot(request, self.mode)
        self.orders.append(self.snapshot)
        return self.snapshot

    def get_order(self, client_order_id):
        self.lookups += 1
        for order in self.orders:
            if order.client_order_id == client_order_id:
                return order
        if self.snapshot and self.snapshot.client_order_id == client_order_id:
            return self.snapshot
        return None

    def get_account(self):
        return AccountSnapshot(
            mode=self.mode, account_id="account-1", cash_usd=1000, equity_usd=1000
        )

    def list_positions(self):
        return list(self.positions)

    def list_orders(self):
        return list(self.orders)

    def _now(self):
        return self.now

    def cancel_order(self, client_order_id):
        self.cancel_calls.append(client_order_id)
        if self.cancel_error:
            raise RuntimeError("provider details must not escape")
        order = next(item for item in self.orders if item.client_order_id == client_order_id)
        if self.cancel_pending:
            return order
        canceled = order.model_copy(update={"status": "canceled"})
        self.orders = [
            canceled if item.client_order_id == client_order_id else item for item in self.orders
        ]
        return canceled


class CredentialLookupTest(unittest.TestCase):
    def test_credential_lookups_can_be_disabled_without_reading_provider_credentials(self):
        import app.credentials as credentials

        reads = []

        class TrackingEnvironment(dict):
            def get(self, name, default=None):
                reads.append(name)
                return super().get(name, default)

        environment = TrackingEnvironment(
            {
                "QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "1",
                "TIINGO_API_TOKEN": "fixture-token",
            }
        )
        with patch.object(credentials, "os", SimpleNamespace(environ=environment)), patch.object(
            credentials, "_keychain_read"
        ) as keychain_read:
            self.assertIsNone(credentials.get_credential("TIINGO_API_TOKEN"))
            self.assertEqual(
                credentials.credential_status("TIINGO_API_TOKEN"),
                {"configured": False, "environment_override": False},
            )

        self.assertEqual(
            reads,
            ["QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS"] * 2,
        )
        keychain_read.assert_not_called()


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_data_dir = os.environ.get("QUANTLAB_DATA_DIR")
        os.environ["QUANTLAB_DATA_DIR"] = self.temp_dir.name
        self.keychain_patcher = patch("app.credentials._keychain_read", return_value=None)
        self.keychain_patcher.start()
        self.addCleanup(self.keychain_patcher.stop)
        self.client = TestClient(app, client=("127.0.0.1", 12345))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        os.environ.pop("QUANTLAB_DATA_DIR", None)
        if self.old_data_dir is not None:
            os.environ["QUANTLAB_DATA_DIR"] = self.old_data_dir
        db_path = str((Path(self.temp_dir.name) / "quantlab.db").resolve())
        engine = _engines.pop(db_path, None)
        _migrated_databases.discard(db_path)
        if engine is not None:
            engine.dispose()
        self.temp_dir.cleanup()

    def test_code_revision_uses_valid_package_manifest_when_git_is_unavailable(self):
        package_root = Path(self.temp_dir.name)
        (package_root / "apps/api/app").mkdir(parents=True)
        fake_module = package_root / "apps/api/app/main.py"
        fake_module.touch()
        (package_root / "release-manifest.json").write_text(
            json.dumps({"format": "quantlab-macos-arm64-v1", "source_commit": "A" * 40})
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(main, "__file__", str(fake_module)),
            patch("app.main.subprocess.run", side_effect=FileNotFoundError),
        ):
            self.assertEqual(main._code_revision(), "a" * 40)

    def test_code_revision_prefers_package_manifest_to_environment_override(self):
        package_root = Path(self.temp_dir.name)
        (package_root / "apps/api/app").mkdir(parents=True)
        fake_module = package_root / "apps/api/app/main.py"
        fake_module.touch()
        (package_root / "release-manifest.json").write_text(
            json.dumps({"format": "quantlab-macos-arm64-v1", "source_commit": "a" * 40})
        )
        with patch.dict(os.environ, {"QUANTLAB_CODE_REVISION": "b" * 40}), patch.object(
            main, "__file__", str(fake_module)
        ):
            self.assertEqual(main._code_revision(), "a" * 40)

    def test_invalid_package_manifest_cannot_be_overridden_by_environment_revision(self):
        package_root = Path(self.temp_dir.name)
        (package_root / "apps/api/app").mkdir(parents=True)
        fake_module = package_root / "apps/api/app/main.py"
        fake_module.touch()
        (package_root / "release-manifest.json").write_text(
            json.dumps({"format": "other", "source_commit": "a" * 40})
        )
        with patch.dict(os.environ, {"QUANTLAB_CODE_REVISION": "b" * 40}), patch.object(
            main, "__file__", str(fake_module)
        ):
            with self.assertRaisesRegex(ValueError, "code revision unavailable"):
                main._code_revision()

    def test_code_revision_rejects_missing_or_invalid_package_manifest(self):
        package_root = Path(self.temp_dir.name)
        (package_root / "apps/api/app").mkdir(parents=True)
        fake_module = package_root / "apps/api/app/main.py"
        fake_module.touch()
        for manifest in (
            None,
            {"format": "other", "source_commit": "a" * 40},
            {"format": "quantlab-macos-arm64-v1", "source_commit": "not-a-revision"},
            {"format": "quantlab-macos-arm64-v1", "source_commit": 123},
        ):
            with self.subTest(manifest=manifest):
                manifest_path = package_root / "release-manifest.json"
                if manifest is None:
                    manifest_path.unlink(missing_ok=True)
                else:
                    manifest_path.write_text(json.dumps(manifest))
                with patch.dict(os.environ, {}, clear=True), patch.object(
                    main, "__file__", str(fake_module)
                ), patch("app.main.subprocess.run", side_effect=FileNotFoundError):
                    with self.assertRaisesRegex(ValueError, "code revision unavailable"):
                        main._code_revision()

    def test_local_frontend_origin_is_allowed_and_foreign_origin_is_rejected(self):
        allowed = self.client.get("/api/health", headers={"Origin": "http://127.0.0.1:8765"})
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(
            allowed.headers.get("access-control-allow-origin"), "http://127.0.0.1:8765"
        )

        rejected = self.client.post(
            "/api/strategies",
            headers={"Origin": "https://attacker.example"},
            json={"name": "Must not persist"},
        )
        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(rejected.json(), {"detail": "origin not allowed"})
        self.assertEqual(self.client.get("/api/strategies").json(), [])

    def test_backtest_worker_retries_transient_queue_poll_failure(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0

            def is_set(self):
                return self.waits >= 2

            def wait(self, _timeout):
                self.waits += 1

        class PollSession:
            calls = 0

            def __init__(self, _engine):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def scalar(self, _query):
                type(self).calls += 1
                if type(self).calls == 1:
                    raise RuntimeError("temporary database failure")
                return None

        stop = StopAfterIdle()
        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", PollSession),
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(PollSession.calls, 3)
        self.assertEqual(stop.waits, 2)
        self.assertIn("Background job polling failed with RuntimeError", logs.output[0])

    def test_backtest_worker_retries_transient_claim_commit_failure(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0

            def is_set(self):
                return self.waits >= 2

            def wait(self, _timeout):
                self.waits += 1

        job = SimpleNamespace(
            id=1,
            status="queued",
            phase="queued",
            started_at=None,
            finished_at=None,
            artifact_id=None,
            error=None,
            created_at=datetime.now(timezone.utc),
            snapshot={"parameters": {}},
        )

        class ClaimSession:
            commits = 0
            scalar_calls = 0
            failed_commit = False

            def __init__(self, _engine):
                self.backtest = None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if type(self).failed_commit:
                    job.status, job.phase, job.started_at = "queued", "queued", None
                    type(self).failed_commit = False
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                if type(self).scalar_calls in (1, 3):
                    return job if job.status == "queued" else None
                return None

            def commit(self):
                type(self).commits += 1
                if type(self).commits == 1:
                    type(self).failed_commit = True
                    raise RuntimeError("temporary database failure")

            def get(self, _model, _job_id):
                return job

        stop = StopAfterIdle()
        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", ClaimSession),
            patch("app.main._execute_backtest", return_value="a" * 64) as execute,
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(ClaimSession.commits, 3)
        self.assertEqual(stop.waits, 2)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(
            (job.status, job.phase, job.artifact_id), ("completed", "completed", "a" * 64)
        )
        self.assertIn("Background job claim failed with RuntimeError", logs.output[0])

    def test_backtest_worker_commits_artifact_id_before_finalization(self):
        main._worker_stop.set()
        main._worker.join()

        job = SimpleNamespace(
            id=1,
            status="queued",
            phase="queued",
            started_at=None,
            finished_at=None,
            artifact_id=None,
            error=None,
            created_at=datetime.now(timezone.utc),
            snapshot={"parameters": {}},
        )

        class JobSession:
            scalar_calls = 0
            commits = 0
            failed_commit = False

            def __init__(self, _engine):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if type(self).failed_commit:
                    job.artifact_id = None
                    type(self).failed_commit = False
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                return job if type(self).scalar_calls == 1 else None

            def get(self, _model, _job_id):
                return job

            def commit(self):
                type(self).commits += 1
                if type(self).commits == 2:
                    type(self).failed_commit = True
                    raise RuntimeError("temporary database failure")

        artifact_id = "a" * 64
        observed = []
        stop = Event()

        def execute(_snapshot, _settings, _progress, *, artifact_id_callback):
            artifact_id_callback(artifact_id)
            observed.append((job.status, job.artifact_id))
            stop.set()
            return artifact_id

        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", JobSession),
            patch("app.main._execute_backtest", side_effect=execute),
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(observed, [("running", artifact_id)])
        self.assertEqual(JobSession.commits, 4)
        self.assertEqual(
            (job.status, job.phase, job.artifact_id),
            ("completed", "completed", artifact_id),
        )
        self.assertIn("Backtest artifact ID persistence failed with RuntimeError", logs.output[0])

    def test_backtest_worker_fails_persistent_artifact_id_write_and_processes_next_job(self):
        main._worker_stop.set()
        main._worker.join()

        jobs = [
            SimpleNamespace(
                id=job_id,
                status="queued",
                phase="queued",
                started_at=None,
                finished_at=None,
                artifact_id=None,
                error=None,
                created_at=datetime.now(timezone.utc),
                snapshot={"worker_job_id": job_id, "parameters": {}},
            )
            for job_id in (1, 2, 3)
        ]
        artifact_ids = {1: "a" * 64, 2: "b" * 64, 3: "c" * 64}

        class WorkerStop:
            requested = False
            waits = 0

            def is_set(self):
                return self.requested

            def wait(self, _timeout):
                self.waits += 1
                return self.requested

            def set(self):
                self.requested = True

        class JobSession:
            commits = 0
            artifact_commit_failures = 0
            scalar_calls = 0

            def __init__(self, _engine):
                self.job = None
                self.failed_commit = False

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if self.failed_commit:
                    self.job.artifact_id = None
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                if type(self).scalar_calls % 2 == 1:
                    self.job = next((job for job in jobs if job.status == "queued"), None)
                    return self.job
                return None

            def get(self, _model, job_id):
                self.job = jobs[job_id - 1]
                return self.job

            def commit(self):
                type(self).commits += 1
                if (
                    self.job.id == 1
                    and self.job.status == "running"
                    and self.job.artifact_id == artifact_ids[1]
                ):
                    type(self).artifact_commit_failures += 1
                    self.failed_commit = True
                    raise RuntimeError("permanent artifact ID persistence failure")
                if (
                    self.job.id == 3
                    and self.job.status == "running"
                    and self.job.artifact_id == artifact_ids[3]
                ):
                    self.failed_commit = True
                    stop.set()
                    raise RuntimeError("artifact ID persistence interrupted by shutdown")

        stop = WorkerStop()
        published = []

        def execute(snapshot, _settings, _progress, *, artifact_id_callback):
            job_id = snapshot["worker_job_id"]
            artifact_id_callback(artifact_ids[job_id])
            published.append(job_id)
            return artifact_ids[job_id]

        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", JobSession),
            patch("app.main._execute_backtest", side_effect=execute) as execute_backtest,
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(JobSession.artifact_commit_failures, 3)
        self.assertEqual(JobSession.commits, 11)
        self.assertEqual(execute_backtest.call_count, 3)
        self.assertEqual(published, [2])
        self.assertEqual(stop.waits, 3)
        self.assertEqual(
            (jobs[0].status, jobs[0].phase, jobs[0].artifact_id),
            ("failed", "failed", None),
        )
        self.assertEqual(
            (jobs[1].status, jobs[1].phase, jobs[1].artifact_id),
            ("completed", "completed", artifact_ids[2]),
        )
        self.assertEqual(
            (jobs[2].status, jobs[2].phase, jobs[2].artifact_id),
            ("failed", "failed", None),
        )
        self.assertIn("Backtest job 1 failed with RuntimeError", "\n".join(logs.output))

    def test_backtest_worker_retries_transient_finalization_commit_failure(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0
            requested = False

            def is_set(self):
                return self.requested

            def wait(self, _timeout):
                self.waits += 1
                return self.is_set()

            def request(self):
                self.requested = True

        job = SimpleNamespace(
            id=1,
            status="queued",
            phase="queued",
            started_at=None,
            finished_at=None,
            artifact_id=None,
            error=None,
            created_at=datetime.now(timezone.utc),
            snapshot={"parameters": {}},
        )

        class FinalizationSession:
            commits = 0
            scalar_calls = 0
            failed_commit = False

            def __init__(self, _engine):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if type(self).failed_commit:
                    job.status, job.phase, job.finished_at, job.artifact_id, job.error = (
                        "running",
                        "preparing",
                        None,
                        None,
                        None,
                    )
                    type(self).failed_commit = False
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                if type(self).scalar_calls % 2 == 1 and job.status == "queued":
                    return job
                return None

            def get(self, _model, _job_id):
                return job

            def commit(self):
                type(self).commits += 1
                if type(self).commits == 2:
                    type(self).failed_commit = True
                    raise RuntimeError("temporary database failure")

        stop = StopAfterIdle()
        artifact_id = "a" * 64

        def complete_backtest(*_args, **_kwargs):
            stop.request()
            return artifact_id

        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", FinalizationSession),
            patch("app.main._execute_backtest", side_effect=complete_backtest) as execute,
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(FinalizationSession.commits, 3)
        self.assertEqual(stop.waits, 1)
        self.assertTrue(stop.is_set())
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(
            (job.status, job.phase, job.artifact_id, job.error),
            ("completed", "completed", artifact_id, None),
        )
        self.assertIn("Backtest job finalization failed with RuntimeError", logs.output[0])

    def test_backtest_worker_stops_after_finalization_retry_batch_on_shutdown(self):
        main._worker_stop.set()
        main._worker.join()

        class StopOnFirstRetry:
            waits = 0
            requested = False

            def is_set(self):
                return self.requested

            def wait(self, _timeout):
                self.waits += 1
                if self.waits > 2:
                    raise AssertionError("worker waited beyond the expected retry batch")
                self.requested = True
                return True

        job = SimpleNamespace(
            id=1,
            status="queued",
            phase="queued",
            started_at=None,
            finished_at=None,
            artifact_id=None,
            error=None,
            created_at=datetime.now(timezone.utc),
            snapshot={"parameters": {}},
        )

        class PersistentlyFailingSession:
            commits = 0
            scalar_calls = 0

            def __init__(self, _engine):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if type(self).commits >= 2:
                    job.status, job.phase, job.finished_at, job.artifact_id, job.error = (
                        "running",
                        "preparing",
                        None,
                        None,
                        None,
                    )
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                if type(self).scalar_calls % 2 == 1 and job.status == "queued":
                    return job
                return None

            def get(self, _model, _job_id):
                return job

            def commit(self):
                type(self).commits += 1
                if type(self).commits >= 2:
                    raise RuntimeError("persistent database failure")

        stop = StopOnFirstRetry()
        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", PersistentlyFailingSession),
            patch("app.main._execute_backtest", return_value="a" * 64),
            self.assertLogs("app.main", level="ERROR") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(PersistentlyFailingSession.commits, 4)
        self.assertEqual(stop.waits, 2)
        self.assertTrue(stop.is_set())
        self.assertEqual(
            (job.status, job.phase, job.finished_at, job.artifact_id, job.error),
            ("running", "preparing", None, None, None),
        )
        self.assertIn("terminal state remains unpersisted after shutdown retries", logs.output[-1])

    def test_backtest_worker_reconciles_transient_terminal_progress_commit_failure(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0

            def is_set(self):
                return self.waits >= 2

            def wait(self, _timeout):
                self.waits += 1

        job = SimpleNamespace(
            id=1,
            status="queued",
            phase="queued",
            started_at=None,
            finished_at=None,
            artifact_id=None,
            error=None,
            completed_sessions=0,
            total_sessions=None,
            created_at=datetime.now(timezone.utc),
            snapshot={"parameters": {}},
        )

        class ProgressSession:
            commits = 0
            scalar_calls = 0
            failed_commit = False
            terminal_progress_failures = 0

            def __init__(self, _engine):
                self.job = None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if type(self).failed_commit:
                    job.phase, job.completed_sessions, job.total_sessions = (
                        "preparing",
                        0,
                        None,
                    )
                    type(self).failed_commit = False
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                if type(self).scalar_calls % 2 == 1 and job.status == "queued":
                    return job
                return None

            def get(self, _model, _job_id):
                self.job = job
                return job

            def commit(self):
                type(self).commits += 1
                if (
                    self.job is not None
                    and self.job.phase == "simulating"
                    and self.job.completed_sessions == self.job.total_sessions
                ):
                    type(self).terminal_progress_failures += 1
                    type(self).failed_commit = True
                    raise RuntimeError("temporary database failure")

        def run_backtest(_snapshot, _settings, report_progress, *, artifact_id_callback):
            report_progress("simulating", 20, 20)
            artifact_id_callback("a" * 64)
            return "a" * 64

        stop = StopAfterIdle()
        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", ProgressSession),
            patch("app.main._execute_backtest", side_effect=run_backtest) as execute,
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(ProgressSession.commits, 4)
        self.assertEqual(ProgressSession.terminal_progress_failures, 1)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(
            (
                job.status,
                job.phase,
                job.completed_sessions,
                job.total_sessions,
                job.artifact_id,
                job.error,
            ),
            ("completed", "completed", 20, 20, "a" * 64, None),
        )
        self.assertIn("Backtest job progress persistence failed with RuntimeError", logs.output[0])

    def test_backtest_worker_persists_initial_simulation_progress(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0

            def is_set(self):
                return self.waits >= 2

            def wait(self, _timeout):
                self.waits += 1

        job = SimpleNamespace(
            id=1,
            status="queued",
            phase="queued",
            started_at=None,
            finished_at=None,
            artifact_id=None,
            error=None,
            completed_sessions=0,
            total_sessions=None,
            created_at=datetime.now(timezone.utc),
            snapshot={"parameters": {}},
        )

        class ProgressSession:
            scalar_calls = 0
            committed_states = []

            def __init__(self, _engine):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def scalar(self, _query):
                type(self).scalar_calls += 1
                if type(self).scalar_calls % 2 == 1 and job.status == "queued":
                    return job
                return None

            def get(self, _model, _job_id):
                return job

            def commit(self):
                type(self).committed_states.append(
                    (job.phase, job.completed_sessions, job.total_sessions)
                )

        progress_at_completion = []

        def run_backtest(_snapshot, _settings, report_progress, **_kwargs):
            report_progress("preparing", 0, None)
            report_progress("simulating", 0, None)
            report_progress("simulating", 0, 20)
            progress_at_completion.append(ProgressSession.committed_states[-1])
            return "a" * 64

        with (
            patch("app.main.Settings.from_env", return_value=object()),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", ProgressSession),
            patch("app.main._execute_backtest", side_effect=run_backtest),
        ):
            _backtest_worker(StopAfterIdle())

        self.assertEqual(progress_at_completion, [("simulating", 0, 20)])

    def test_local_rights_status_requires_retention_but_not_cloud_processing(self):
        review = _versioned_rights_review(
            {}, source_retention_allowed=True, derived_artifacts_allowed=True,
            cloud_processing_allowed=False,
        )
        self.assertEqual(main._rights_display_status(review), "affirmative")

        review["source_retention_allowed"] = False
        self.assertEqual(main._rights_display_status(review), "nonaffirmative")

    def test_market_data_worker_rejects_stale_reviews_before_credential_lookup(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0

            def is_set(self):
                return self.waits >= 1

            def wait(self, _timeout):
                self.waits += 1

        cases = (
            (
                "Tiingo",
                json.loads(TIINGO_REVIEW),
                "TIINGO_RIGHTS_REVIEW_JSON",
                "_tiingo_rights_review_is_current",
            ),
            (
                "Alpaca",
                json.loads(ALPACA_REVIEW),
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
                "_alpaca_rights_review_is_current",
            ),
        )
        for (provider, persisted_review, env_key, current_check), changes in product(
            cases,
            (
                {"plan_tier": "Reviewed updated plan"},
                {"local_retention_allowed": 1},
                {"derived_artifacts_allowed": 0},
            ),
        ):
            with self.subTest(provider=provider, changes=changes):
                current_review = {**persisted_review, **changes}
                job = SimpleNamespace(
                    id=1,
                    status="queued",
                    symbol="SPY",
                    start=date(2024, 1, 2),
                    end=date(2024, 1, 3),
                    refresh_existing=False,
                    rights_review=persisted_review,
                    created_at=datetime.now(timezone.utc),
                    started_at=None,
                    finished_at=None,
                    error=None,
                    row_count=None,
                )

                class IngestionSession:
                    scalar_calls = 0

                    def __init__(self, _engine):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *_args):
                        return None

                    def scalar(self, _query):
                        type(self).scalar_calls += 1
                        if type(self).scalar_calls == 2 and job.status == "queued":
                            return job
                        return None

                    def get(self, _model, _job_id):
                        return job

                    def commit(self):
                        return None

                settings = SimpleNamespace(market_data_dir=Path(self.temp_dir.name))
                with (
                    patch.dict(
                        os.environ,
                        {
                            "QUANTLAB_DATA_DIR": self.temp_dir.name,
                            env_key: json.dumps(current_review),
                        },
                        clear=True,
                    ),
                    patch("app.main.Settings.from_env", return_value=settings),
                    patch("app.main._ensure_database", return_value=object()),
                    patch("app.main.Session", IngestionSession),
                    patch("app.main.get_credential") as get_credential,
                    patch("app.main.TiingoMarketDataProvider") as tiingo_provider,
                    patch("app.main.AlpacaMarketDataProvider") as alpaca_provider,
                ):
                    self.assertFalse(getattr(main, current_check)(persisted_review))
                    _backtest_worker(StopAfterIdle())

                get_credential.assert_not_called()
                tiingo_provider.assert_not_called()
                alpaca_provider.assert_not_called()
                self.assertEqual(
                    (job.status, job.error, job.row_count),
                    ("failed", "market-data ingestion failed", None),
                )

    def test_backtest_worker_retries_transient_ingestion_finalization_failure(self):
        main._worker_stop.set()
        main._worker.join()

        class StopAfterIdle:
            waits = 0

            def is_set(self):
                return self.waits >= 3

            def wait(self, _timeout):
                self.waits += 1

        job = SimpleNamespace(
            id=1,
            status="queued",
            symbol="SPY",
            start=date(2024, 1, 2),
            end=date(2024, 1, 3),
            refresh_existing=False,
            rights_review={"provider": "Tiingo"},
            created_at=datetime.now(timezone.utc),
            started_at=None,
            finished_at=None,
            error=None,
            row_count=None,
        )

        class IngestionSession:
            scalar_calls = 0
            commits = 0
            rollback_pending = False

            def __init__(self, _engine):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                if type(self).rollback_pending:
                    job.status, job.finished_at, job.error, job.row_count = (
                        "running",
                        None,
                        None,
                        None,
                    )
                    type(self).rollback_pending = False

            def scalar(self, _query):
                type(self).scalar_calls += 1
                return job if type(self).scalar_calls == 2 and job.status == "queued" else None

            def get(self, _model, _job_id):
                return job

            def commit(self):
                type(self).commits += 1
                if type(self).commits == 2:
                    type(self).rollback_pending = True
                    raise RuntimeError("temporary database failure")

        class Store:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

        stop = StopAfterIdle()
        settings = SimpleNamespace(market_data_dir=Path(self.temp_dir.name))
        with (
            patch("app.main.Settings.from_env", return_value=settings),
            patch("app.main._ensure_database", return_value=object()),
            patch("app.main.Session", IngestionSession),
            patch("app.main._tiingo_rights_review_is_current", return_value=True),
            patch("app.main.get_credential", return_value="fixture-token"),
            patch("app.main.TiingoMarketDataProvider", return_value=object()),
            patch("app.main.ParquetMarketDataStore", return_value=Store()),
            patch("app.main.ingest_daily", return_value=(object(),)) as ingest,
            self.assertLogs("app.main", level="WARNING") as logs,
        ):
            _backtest_worker(stop)

        self.assertEqual(IngestionSession.commits, 3)
        self.assertEqual(ingest.call_count, 1)
        self.assertEqual((job.status, job.error, job.row_count), ("completed", None, 1))
        self.assertIn("Market-data ingestion finalization failed with RuntimeError", logs.output[0])

    @staticmethod
    def _dataset_manifest():
        return {
            "format": "quantlab-training-dataset-v2",
            "provider": "tiingo",
            "eligibility_source": "fixed universe",
            "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
            "license_review": {
                "provider_plan": "retention-permitted plan",
                "terms_url": "https://www.tiingo.com/terms",
                "reviewed_on": "2024-01-02",
                "source_retention_allowed": True,
                "derived_artifacts_allowed": True,
                "cloud_processing_allowed": True,
            },
        }

    @classmethod
    def _dataset_manifest_v2(cls):
        manifest = cls._dataset_manifest()
        manifest["license_review"] = _versioned_rights_review(
            manifest["license_review"],
            local_visualization_allowed=False,
            redistribution_allowed=False,
        )
        return manifest

    @classmethod
    def _alpaca_dataset_manifest(cls):
        manifest = cls._dataset_manifest()
        manifest["format"] = "quantlab-training-dataset-v3"
        manifest["provider"] = "Alpaca"
        manifest["market_data"] = {"feed": "iex", "adjustment": "all"}
        manifest["license_review"]["provider_plan"] = "Basic IEX reviewed plan"
        manifest["license_review"]["terms_url"] = (
            "https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf"
        )
        return manifest

    @staticmethod
    def _synthetic_dataset_manifest():
        return {
            "format": "quantlab-synthetic-training-dataset-v1",
            "provider": "synthetic",
            "eligibility_source": "all non-benchmark generated symbols per session",
            "generator": {
                "name": "quantlab_core.synthetic_daily_bars",
                "seed": 7,
                "symbols": ["SPY", "TEST"],
                "sessions": ["2024-01-02", "2024-01-03"],
                "eligibility_policy": "all_non_benchmark_symbols_each_session",
            },
            "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
        }

    def test_synthetic_manifest_comparison_import_requires_registered_exact_fixture(self):
        manifest = self._synthetic_dataset_manifest()
        registered = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(registered.status_code, 201, registered.text)
        payload = _model_comparison_payload()
        payload.update(
            format="quantlab-model-comparison-synthetic-v1",
            data_status="synthetic_only_not_market_evidence",
            dataset_manifest_sha256=registered.json()["sha256"],
            input_files_sha256=manifest["files"],
            availability={
                "status": "unknown",
                "basis": "legacy_manifest_without_declaration",
            },
        )
        del payload["license_review"]
        imported = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(
            imported.json()["report"]["data_status"], "synthetic_only_not_market_evidence"
        )
        self.assertEqual(imported.json()["report"]["availability"], payload["availability"])
        listed = self.client.get("/api/model-comparisons")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(
            listed.json()["reports"][0]["rights_status"],
            "synthetic_only_not_market_evidence",
        )
        self.assertEqual(
            listed.json()["reports"][0]["report"]["data_status"],
            "synthetic_only_not_market_evidence",
        )

        unregistered = dict(payload, dataset_manifest_sha256="0" * 64)
        self.assertEqual(
            self.client.post("/api/model-comparisons/import", json=unregistered).status_code, 409
        )
        mismatched = dict(
            payload, input_files_sha256={**manifest["files"], "bars.parquet": "c" * 64}
        )
        self.assertEqual(
            self.client.post("/api/model-comparisons/import", json=mismatched).status_code, 422
        )
        mismatched_availability = dict(
            payload,
            availability={
                "status": "unavailable",
                "basis": "synthetic_data_has_no_provider_availability",
            },
        )
        self.assertEqual(
            self.client.post(
                "/api/model-comparisons/import", json=mismatched_availability
            ).status_code,
            422,
        )
        null_availability = dict(payload, availability=None)
        self.assertEqual(
            self.client.post("/api/model-comparisons/import", json=null_availability).status_code,
            422,
        )
        legacy_payload = dict(payload)
        legacy_payload.pop("availability")
        legacy_import = self.client.post("/api/model-comparisons/import", json=legacy_payload)
        self.assertEqual(legacy_import.status_code, 201, legacy_import.text)
        expected_legacy_id = hashlib.sha256(
            json.dumps(
                legacy_payload, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        ).hexdigest()
        self.assertEqual(legacy_import.json()["artifact_id"], expected_legacy_id)
        self.assertNotIn("availability", legacy_import.json()["report"])
        duplicate_legacy = self.client.post(
            "/api/model-comparisons/import", json=legacy_payload
        )
        self.assertEqual(duplicate_legacy.status_code, 201, duplicate_legacy.text)
        self.assertEqual(duplicate_legacy.json(), legacy_import.json())
        legacy_list_item = next(
            item
            for item in self.client.get("/api/model-comparisons").json()["reports"]
            if item["artifact_id"] == expected_legacy_id
        )
        self.assertNotIn("availability", legacy_list_item["report"])
        legacy_path = (
            Path(self.temp_dir.name)
            / "reports"
            / f"model-comparison-{expected_legacy_id}.json"
        )
        self.assertNotIn("availability", json.loads(legacy_path.read_bytes())["report"])
        forged_rights = dict(payload, license_review=self._dataset_manifest()["license_review"])
        self.assertEqual(
            self.client.post("/api/model-comparisons/import", json=forged_rights).status_code, 422
        )
        provider_envelope = dict(
            payload,
            format="quantlab-model-comparison-v2",
            license_review=self._dataset_manifest()["license_review"],
        )
        provider_envelope.pop("data_status")
        self.assertEqual(
            self.client.post("/api/model-comparisons/import", json=provider_envelope).status_code,
            422,
        )
        provider_manifest = self.client.post(
            "/api/training-dataset-manifests", json=self._dataset_manifest()
        ).json()
        mismatched_provider = dict(payload, dataset_manifest_sha256=provider_manifest["sha256"])
        self.assertEqual(
            self.client.post("/api/model-comparisons/import", json=mismatched_provider).status_code,
            422,
        )

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        manifest_sha = registered.json()["sha256"]
        with Session(engine) as session:
            stored_manifest = session.get(main.TrainingDatasetManifest, manifest_sha)
            self.assertIsNotNone(stored_manifest)
            stored_manifest.manifest_json = json.dumps(
                {**manifest, "files": {**manifest["files"], "bars.parquet": "c" * 64}},
                sort_keys=True,
                separators=(",", ":"),
            ) + "\n"
            session.commit()

        tampered = self.client.get("/api/model-comparisons")
        self.assertEqual(tampered.status_code, 200, tampered.text)
        self.assertEqual(tampered.json()["reports"][0]["rights_status"], "incomplete")
        self.assertIsNone(tampered.json()["reports"][0]["report"])

        with Session(engine) as session:
            stored_manifest = session.get(main.TrainingDatasetManifest, manifest_sha)
            session.delete(stored_manifest)
            session.commit()

        missing = self.client.get("/api/model-comparisons")
        self.assertEqual(missing.status_code, 200, missing.text)
        self.assertEqual(missing.json()["reports"][0]["rights_status"], "incomplete")
        self.assertIsNone(missing.json()["reports"][0]["report"])

    def test_synthetic_comparison_requires_availability_declared_by_manifest(self):
        manifest = self._synthetic_dataset_manifest()
        manifest["availability"] = {
            "status": "unavailable",
            "basis": "synthetic_data_has_no_provider_availability",
        }
        registered = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(registered.status_code, 201, registered.text)
        payload = _model_comparison_payload()
        payload.update(
            format="quantlab-model-comparison-synthetic-v1",
            data_status="synthetic_only_not_market_evidence",
            dataset_manifest_sha256=registered.json()["sha256"],
            input_files_sha256=manifest["files"],
        )
        payload.pop("license_review")

        missing = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(missing.status_code, 422, missing.text)
        payload["availability"] = manifest["availability"]
        imported = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(
            imported.json()["report"]["availability"], manifest["availability"]
        )

    def test_synthetic_job_registration_requires_exact_registered_manifest(self):
        manifest = self._synthetic_dataset_manifest()
        manifest_sha = self.client.post(
            "/api/training-dataset-manifests", json=manifest
        ).json()["sha256"]
        job = load_model_bundle(_valid_model_bundle(manifest_sha, provider="synthetic"))[1][
            "training_job"
        ]
        registered = self.client.post("/api/training-jobs/register", json=job)
        self.assertEqual(registered.status_code, 201, registered.text)
        changed = dict(job, dataset=dict(job["dataset"], manifest_sha256="0" * 64))
        self.assertEqual(
            self.client.post("/api/training-jobs/register", json=changed).status_code, 409
        )

    def test_training_dataset_manifest_registry_is_content_addressed_and_immutable(self):
        manifest = self._dataset_manifest()
        manifest["eligibility_source"] = "éligibilité 🇫🇷"
        first = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(first.status_code, 201, first.text)
        digest = hashlib.sha256(
            (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        ).hexdigest()
        self.assertEqual(first.json()["sha256"], digest)
        self.assertEqual(first.json()["verification_status"], "unverified")
        duplicate = self.client.post(
            "/api/training-dataset-manifests", json=dict(reversed(list(manifest.items())))
        )
        self.assertEqual(duplicate.status_code, 201)
        self.assertEqual(duplicate.json(), first.json())
        changed = self._dataset_manifest()
        changed["files"]["bars.parquet"] = "c" * 64
        changed_response = self.client.post("/api/training-dataset-manifests", json=changed)
        self.assertEqual(changed_response.status_code, 201)
        self.assertNotEqual(changed_response.json()["sha256"], digest)

    def test_training_dataset_manifest_registry_rejects_missing_or_changed_fields(self):
        missing = self._dataset_manifest()
        del missing["files"]
        self.assertEqual(
            self.client.post("/api/training-dataset-manifests", json=missing).status_code, 422
        )
        invalid_hash = self._dataset_manifest()
        invalid_hash["files"]["bars.parquet"] = "not-a-digest"
        self.assertEqual(
            self.client.post("/api/training-dataset-manifests", json=invalid_hash).status_code,
            422,
        )
        for terms_url in (
            "https://app.tiingo.com:invalid/tos/",
            "https://app.tiingo.com/tos page",
        ):
            with self.subTest(terms_url=terms_url):
                invalid_review = self._dataset_manifest()
                invalid_review["license_review"]["terms_url"] = terms_url
                rejected = self.client.post(
                    "/api/training-dataset-manifests", json=invalid_review
                )
                self.assertEqual(rejected.status_code, 422, rejected.text)

    def test_alpaca_training_manifest_requires_versioned_all_adjusted_feed(self):
        manifest = self._alpaca_dataset_manifest()
        accepted = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(accepted.status_code, 201, accepted.text)
        self.assertEqual(accepted.json()["verification_status"], "unverified")

        invalid = self._alpaca_dataset_manifest()
        invalid["market_data"]["adjustment"] = "raw"
        rejected = self.client.post("/api/training-dataset-manifests", json=invalid)
        self.assertEqual(rejected.status_code, 422)

    def test_training_dataset_manifest_accepts_exact_v2_and_rejects_invalid_reviews(self):
        manifest = self._dataset_manifest_v2()
        accepted = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(accepted.status_code, 201, accepted.text)
        self.assertEqual(accepted.json()["verification_status"], "unverified")

        invalid_reviews = []
        unknown_version = dict(manifest["license_review"], rights_review_version=3)
        invalid_reviews.append(unknown_version)
        missing_scope = dict(manifest["license_review"])
        missing_scope.pop("redistribution_allowed")
        invalid_reviews.append(missing_scope)
        non_boolean_scope = dict(manifest["license_review"], local_visualization_allowed=1)
        invalid_reviews.append(non_boolean_scope)
        boolean_version = dict(manifest["license_review"], rights_review_version=True)
        invalid_reviews.append(boolean_version)

        for review in invalid_reviews:
            with self.subTest(review=review):
                invalid = dict(manifest, license_review=review)
                response = self.client.post("/api/training-dataset-manifests", json=invalid)
                self.assertEqual(response.status_code, 422, response.text)

        encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        needle = '"redistribution_allowed":false'
        duplicate_key = encoded.replace(
            needle, needle + ',"redistribution_allowed":false', 1
        )
        response = self.client.post(
            "/api/training-dataset-manifests",
            content=duplicate_key,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(response.status_code, 422)

    def test_alpaca_model_comparison_import_matches_registered_manifest(self):
        manifest = self._alpaca_dataset_manifest()
        manifest["license_review"] = _versioned_rights_review(
            manifest["license_review"], local_visualization_allowed=True
        )
        registered = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(registered.status_code, 201, registered.text)
        payload = _model_comparison_payload()
        payload["dataset_manifest_sha256"] = registered.json()["sha256"]
        payload["input_files_sha256"] = manifest["files"]
        payload["license_review"] = manifest["license_review"]

        imported = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(imported.status_code, 201, imported.text)

        mismatched_review = _model_comparison_payload()
        mismatched_review["dataset_manifest_sha256"] = registered.json()["sha256"]
        mismatched_review["input_files_sha256"] = manifest["files"]
        mismatched_review["license_review"] = {
            **manifest["license_review"],
            "provider_plan": "other",
        }
        rejected = self.client.post("/api/model-comparisons/import", json=mismatched_review)
        self.assertEqual(rejected.status_code, 422)

    def test_model_comparison_import_round_trips_v2_rights_review(self):
        manifest = self._dataset_manifest_v2()
        manifest["license_review"]["local_visualization_allowed"] = True
        registered = self.client.post("/api/training-dataset-manifests", json=manifest)
        self.assertEqual(registered.status_code, 201, registered.text)
        payload = _model_comparison_payload()
        payload["dataset_manifest_sha256"] = registered.json()["sha256"]
        payload["input_files_sha256"] = manifest["files"]
        payload["license_review"] = manifest["license_review"]

        imported = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(imported.json()["report"]["license_review"], manifest["license_review"])
        listed = self.client.get("/api/model-comparisons")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["reports"][0]["rights_status"], "affirmative")
        self.assertEqual(
            listed.json()["reports"][0]["report"]["license_review"],
            manifest["license_review"],
        )

    def test_model_comparison_import_requires_affirmative_v2_scopes_without_writing(self):
        reviews = [self._dataset_manifest()["license_review"]]
        for scope in (
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
            "local_visualization_allowed",
        ):
            reviews.append(
                _versioned_rights_review(
                    self._dataset_manifest()["license_review"], **{scope: False}
                )
            )
        reports_dir = Path(self.temp_dir.name) / "reports"
        for review in reviews:
            with self.subTest(review=review):
                manifest = self._dataset_manifest()
                manifest["license_review"] = review
                registered = self.client.post("/api/training-dataset-manifests", json=manifest)
                self.assertEqual(registered.status_code, 201, registered.text)
                payload = _model_comparison_payload()
                payload["dataset_manifest_sha256"] = registered.json()["sha256"]
                payload["input_files_sha256"] = manifest["files"]
                payload["license_review"] = review

                rejected = self.client.post("/api/model-comparisons/import", json=payload)

                self.assertEqual(rejected.status_code, 422, rejected.text)
                self.assertEqual(self.client.get("/api/model-comparisons").json(), {"reports": []})
                self.assertEqual(list(reports_dir.glob("model-comparison-*.json")), [])

    def test_stored_legacy_model_comparison_remains_unmodified_and_listable(self):
        payload = _model_comparison_payload()
        report = main.ModelComparisonEnvelope.model_validate(payload)
        artifact_id = main._model_comparison_artifact_id(report)
        stored = main.ImportedModelComparison(
            artifact_id=artifact_id,
            imported_at=datetime.now(timezone.utc),
            report=report,
        )
        report_path = Path(self.temp_dir.name) / "reports" / f"model-comparison-{artifact_id}.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(
                stored.model_dump(mode="json", exclude_unset=True),
                sort_keys=True,
                separators=(",", ":"),
            )
        )

        current_manifest = self._dataset_manifest_v2()
        current_manifest["license_review"]["local_visualization_allowed"] = True
        registered = self.client.post(
            "/api/training-dataset-manifests", json=current_manifest
        )
        self.assertEqual(registered.status_code, 201, registered.text)
        current_payload = _model_comparison_payload()
        current_payload["dataset_manifest_sha256"] = registered.json()["sha256"]
        current_payload["input_files_sha256"] = current_manifest["files"]
        current_payload["license_review"] = current_manifest["license_review"]
        imported_v2 = self.client.post("/api/model-comparisons/import", json=current_payload)
        self.assertEqual(imported_v2.status_code, 201, imported_v2.text)

        listed = self.client.get("/api/model-comparisons")
        self.assertEqual(listed.status_code, 200)
        legacy_record = next(
            record for record in listed.json()["reports"] if record["artifact_id"] == artifact_id
        )
        self.assertEqual(legacy_record["rights_status"], "incomplete")
        self.assertIsNone(legacy_record["report"])
        v2_record = next(
            record
            for record in listed.json()["reports"]
            if record["artifact_id"] == imported_v2.json()["artifact_id"]
        )
        self.assertEqual(v2_record["rights_status"], "affirmative")
        self.assertEqual(
            v2_record["report"]["report"]["models"], current_payload["report"]["models"]
        )
        self.assertNotIn("pooled_mse", json.dumps(legacy_record))
        self.assertEqual(
            listed.json()["reports"][0]["rights_status"],
            "affirmative",
        )
        self.assertEqual(
            json.loads(report_path.read_text())["report"]["license_review"],
            payload["license_review"],
        )

    def test_training_job_validation_uses_shared_xnys_calendar(self):
        _, metadata = load_model_bundle(_valid_model_bundle(provider="synthetic"))
        job = metadata["training_job"]
        valid = self.client.post("/api/training-jobs/validate", json=job)
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json(), {"valid": True})

        job["dataset"]["holdout_start"] = "2025-07-04"
        job["dataset"]["holdout_end"] = "2025-07-10"
        invalid = self.client.post("/api/training-jobs/validate", json=job)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json(), {"detail": "invalid training job"})

    def test_training_job_validation_enforces_content_type_and_size(self):
        wrong_type = self.client.post(
            "/api/training-jobs/validate", content=b"{}", headers={"Content-Type": "text/plain"}
        )
        self.assertEqual(wrong_type.status_code, 415)
        oversized = self.client.post(
            "/api/training-jobs/validate",
            content=b" " * (64 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(oversized.status_code, 413)

    def test_training_job_registration_is_bounded_and_content_addressed(self):
        wrong_type = self.client.post(
            "/api/training-jobs/register", content=b"{}", headers={"Content-Type": "text/plain"}
        )
        self.assertEqual(wrong_type.status_code, 415)
        oversized = self.client.post(
            "/api/training-jobs/register",
            content=b" " * (64 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(oversized.status_code, 413)
        manifest = self._dataset_manifest_v2()
        manifest_sha = self.client.post("/api/training-dataset-manifests", json=manifest).json()[
            "sha256"
        ]
        job = load_model_bundle(
            _valid_model_bundle(manifest_sha, provider="tiingo")
        )[1]["training_job"]
        first = self.client.post("/api/training-jobs/register", json=job)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(first.json()["verification_status"], "unverified")
        missing_manifest_job = dict(job)
        missing_manifest_job["dataset"] = dict(job["dataset"], manifest_sha256="0" * 64)
        missing_manifest = self.client.post(
            "/api/training-jobs/register", json=missing_manifest_job
        )
        self.assertEqual(missing_manifest.status_code, 409)
        provider_mismatch_job = dict(job)
        provider_mismatch_job["dataset"] = dict(
            job["dataset"],
            provider="synthetic",
            retrieval=(
                "Generated synthetic feature rows and targets for an ephemeral smoke artifact; "
                "no external data provider, market-data license, or provider credential."
            ),
        )
        provider_mismatch = self.client.post(
            "/api/training-jobs/register", json=provider_mismatch_job
        )
        self.assertEqual(provider_mismatch.status_code, 422)
        duplicate = self.client.post("/api/training-jobs/register", json=job)
        self.assertEqual(duplicate.status_code, 201)
        self.assertEqual(duplicate.json()["sha256"], first.json()["sha256"])

    def test_provider_training_registration_requires_all_four_v2_scopes_without_creating_job(self):
        cases = [("legacy v1", self._dataset_manifest())]
        for scope in (
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        ):
            manifest = self._dataset_manifest()
            manifest["license_review"] = _versioned_rights_review(
                manifest["license_review"], **{scope: False}
            )
            cases.append((f"v2 {scope} denied", manifest))

        for label, manifest in cases:
            with self.subTest(review=label):
                registered = self.client.post("/api/training-dataset-manifests", json=manifest)
                self.assertEqual(registered.status_code, 201, registered.text)
                manifest_sha = registered.json()["sha256"]
                job = load_model_bundle(
                    _valid_model_bundle(manifest_sha, provider="tiingo")
                )[1]["training_job"]

                rejected = self.client.post("/api/training-jobs/register", json=job)
                self.assertEqual(rejected.status_code, 422, rejected.text)

                engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
                with Session(engine) as session:
                    manifest_row = session.get(main.TrainingDatasetManifest, manifest_sha)
                    jobs = session.scalars(
                        select(main.TrainingJobBundle).where(
                            main.TrainingJobBundle.dataset_manifest_sha256 == manifest_sha
                        )
                    ).all()
                self.assertEqual(
                    json.loads(manifest_row.manifest_json)["license_review"],
                    manifest["license_review"],
                )
                self.assertEqual(jobs, [])

    def test_legacy_registered_job_cannot_create_provider_experiment(self):
        manifest = self._dataset_manifest()
        registered_manifest = self.client.post(
            "/api/training-dataset-manifests", json=manifest
        )
        self.assertEqual(registered_manifest.status_code, 201, registered_manifest.text)
        bundle = _valid_model_bundle(registered_manifest.json()["sha256"], provider="tiingo")
        job = load_model_bundle(bundle)[1]["training_job"]
        job_bytes = make_training_job_bundle(job)
        job_sha256 = hashlib.sha256(job_bytes).hexdigest()

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            session.add(
                main.TrainingJobBundle(
                    sha256=job_sha256,
                    job_json=job_bytes.decode("utf-8"),
                    dataset_manifest_sha256=registered_manifest.json()["sha256"],
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()

        settings = {key: value for key, value in job["model"].items() if key != "type"}
        payload = {
            "status": "completed",
            "model": job["model"]["type"],
            "target": job["target"]["name"],
            "train_start": job["split"]["train_start"],
            "train_end": job["split"]["train_end"],
            "validation_start": job["split"]["validation_start"],
            "validation_end": job["split"]["validation_end"],
            "seed": job["seed"],
            "model_settings": settings,
            "trials": [{"settings": settings, "validation_mse": 0.01}],
            "selected_validation_mse": 0.01,
            "code_revision": "a" * 40,
            "shared_core_version": "0.1.0",
            "artifact_id": "b" * 64,
            "training_job_sha256": job_sha256,
        }

        rejected = self.client.post("/api/experiments", json=payload)

        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.client.get("/api/experiments").json(), [])
        with Session(engine) as session:
            self.assertEqual(session.scalars(select(ExperimentRun)).all(), [])
            stored_job = session.get(main.TrainingJobBundle, job_sha256)
            self.assertIsNotNone(stored_job)
            self.assertEqual(
                stored_job.dataset_manifest_sha256, registered_manifest.json()["sha256"]
            )

    def _training_result_fixture(
        self,
        source_revision: str = "a" * 40,
        *,
        availability: dict[str, str] | None = None,
        provider: str = "tiingo",
        model_type: str = "ridge",
        ridge_alpha: float = 0.5,
        rights_review_v2: bool = True,
        personal_research_allowed: bool = True,
        local_visualization_allowed: bool = True,
        source_retention_allowed: bool = True,
        derived_artifacts_allowed: bool = True,
        cloud_processing_allowed: bool = True,
    ):
        manifest = (
            self._alpaca_dataset_manifest()
            if provider == "alpaca"
            else self._synthetic_dataset_manifest()
            if provider == "synthetic"
            else self._dataset_manifest()
        )
        if availability is not None:
            manifest["availability"] = availability
        if rights_review_v2 and provider != "synthetic":
            manifest["license_review"] = _versioned_rights_review(
                manifest["license_review"],
                personal_research_allowed=personal_research_allowed,
                local_visualization_allowed=local_visualization_allowed,
                source_retention_allowed=source_retention_allowed,
                derived_artifacts_allowed=derived_artifacts_allowed,
                cloud_processing_allowed=cloud_processing_allowed,
                redistribution_allowed=False,
            )
        registered = self.client.post("/api/training-dataset-manifests", json=manifest).json()
        bundle = _valid_model_bundle(
            registered["sha256"],
            source_revision=source_revision,
            provider=provider,
            model_type=model_type,
            ridge_alpha=ridge_alpha,
        )
        _, metadata = load_model_bundle(bundle)
        job = metadata["training_job"]
        result = {
            "job_id": job["job_id"],
            "model_type": job["model"]["type"],
            "settings": job["model"],
            "train_rows": 10,
            "validation_rows": 3,
            "validation_mse": metadata["validation_mse"],
            "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
            "dataset_manifest_sha256": registered["sha256"],
            "input_files_sha256": manifest["files"],
            "feature_availability": main._expected_feature_availability(manifest, job),
            "eligibility_availability": main._expected_eligibility_availability(manifest, job),
        }
        return manifest, bundle, result

    def test_training_result_import_requires_registered_manifest_and_imported_bundle(self):
        manifest, bundle, result = self._training_result_fixture()
        missing_bundle = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(missing_bundle.status_code, 409)
        self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM training_dataset_manifests WHERE sha256 = :sha"),
                {"sha": result["dataset_manifest_sha256"]},
            )
        missing_manifest = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(missing_manifest.status_code, 409)

    def test_training_result_import_validates_linkage_and_is_idempotent(self):
        availability = {
            "status": "unknown",
            "basis": "provider_publication_unverified",
        }
        manifest, bundle, result = self._training_result_fixture(
            availability=availability
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201)
        first = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(first.json()["verification_status"], "unverified")
        self.assertEqual(first.json()["data_provider"], "tiingo")
        self.assertEqual(first.json()["availability"], manifest["availability"])
        self.assertEqual(first.json()["feature_availability"], result["feature_availability"])
        self.assertEqual(
            first.json()["eligibility_availability"], result["eligibility_availability"]
        )
        self.assertEqual(first.json()["artifact_id"], imported_bundle.json()["artifact_id"])
        duplicate = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.json(), first.json())
        for forged in (
            {**result, "feature_availability": {
                **result["feature_availability"],
                "signal_cutoff_minutes_after_close": 1,
            }},
            {**result, "eligibility_availability": {
                "mode": "reconstructed_snapshot", "basis": "synthetic_generated_eligibility",
            }},
        ):
            self.assertEqual(
                self.client.post("/api/training-results/import", json=forged).status_code,
                422,
            )
        conflicting = self.client.post(
            "/api/training-results/import", json=dict(result, train_rows=11)
        )
        self.assertEqual(conflicting.status_code, 409)
        self.assertEqual(self.client.get("/api/training-results").json(), [first.json()])

    def test_synthetic_model_smoke_archive_import_is_complete_and_retryable(self):
        manifest, bundle, result = self._training_result_fixture(provider="synthetic")
        result["feature_availability"] = {
            "mode": "synthetic", "signal_cutoff_minutes_after_close": 0
        }
        result["eligibility_availability"] = {
            "mode": "synthetic", "basis": "synthetic_generated_eligibility"
        }
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM training_dataset_manifests WHERE sha256 = :sha"),
                {"sha": result["dataset_manifest_sha256"]},
            )
        manifest_bytes = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        result_bytes = json.dumps(
            result, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        _, metadata = load_model_bundle(bundle)
        receipt = {
            "format": "quantlab-synthetic-model-smoke-v1",
            "source_sha": metadata["source_revision"],
            "model_type": "ridge",
            "target": metadata["training_job"]["target"]["name"],
            "synthetic_only": True,
            "performance_claim": False,
            "training_result_import": "exported smoke result",
            "synthetic_fixture_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "training_result_sha256": hashlib.sha256(result_bytes).hexdigest(),
            "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        }
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("dataset-manifest.json", manifest_bytes)
            archive.writestr("model.qmodel", bundle)
            archive.writestr("smoke-result.json", json.dumps(receipt).encode("utf-8"))
            archive.writestr("training-result.json", result_bytes)

        first = self.client.post(
            "/api/models/import-synthetic-smoke",
            content=archive_buffer.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(
            first.json()["model"]["rights_status"], "synthetic_only_not_market_evidence"
        )
        self.assertEqual(first.json()["training_result"]["data_provider"], "synthetic")
        with Session(engine) as session:
            self.assertIsNotNone(
                session.get(main.TrainingDatasetManifest, result["dataset_manifest_sha256"])
            )
        duplicate = self.client.post(
            "/api/models/import-synthetic-smoke",
            content=archive_buffer.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json(), first.json())
        self.assertEqual(len(self.client.get("/api/training-results").json()), 1)

    def test_synthetic_model_smoke_archive_rejects_hash_mismatch_before_writes(self):
        manifest, bundle, result = self._training_result_fixture(provider="synthetic")
        result["feature_availability"] = {
            "mode": "synthetic", "signal_cutoff_minutes_after_close": 0
        }
        result["eligibility_availability"] = {
            "mode": "synthetic", "basis": "synthetic_generated_eligibility"
        }
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM training_dataset_manifests WHERE sha256 = :sha"),
                {"sha": result["dataset_manifest_sha256"]},
            )
        manifest_bytes = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        result_bytes = json.dumps(
            result, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
        _, metadata = load_model_bundle(bundle)
        receipt = {
            "format": "quantlab-synthetic-model-smoke-v1",
            "source_sha": metadata["source_revision"], "model_type": "ridge",
            "target": metadata["training_job"]["target"]["name"], "synthetic_only": True,
            "performance_claim": False, "training_result_import": "exported smoke result",
            "synthetic_fixture_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "training_result_sha256": "0" * 64,
            "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        }
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("dataset-manifest.json", manifest_bytes)
            archive.writestr("model.qmodel", bundle)
            archive.writestr("smoke-result.json", json.dumps(receipt).encode("utf-8"))
            archive.writestr("training-result.json", result_bytes)
        rejected = self.client.post(
            "/api/models/import-synthetic-smoke",
            content=archive_buffer.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(self.client.get("/api/training-results").json(), [])
        with Session(engine) as session:
            self.assertIsNone(
                session.get(main.TrainingDatasetManifest, result["dataset_manifest_sha256"])
            )

    def test_synthetic_model_smoke_archive_rejects_extreme_compression_ratio(self):
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("dataset-manifest.json", b"0" * (2 * 1024 * 1024))
            archive.writestr("model.qmodel", b"model")
            archive.writestr("smoke-result.json", b"{}")
            archive.writestr("training-result.json", b"{}")
        rejected = self.client.post(
            "/api/models/import-synthetic-smoke",
            content=archive_buffer.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(self.client.get("/api/training-results").json(), [])

    def test_synthetic_model_smoke_archive_bounds_central_directory_entry_count(self):
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
            for index in range(12_000):
                archive.writestr(f"extra-{index}.txt", b"")
        rejected = self.client.post(
            "/api/models/import-synthetic-smoke",
            content=archive_buffer.getvalue(),
            headers={"Content-Type": "application/zip"},
        )
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(self.client.get("/api/training-results").json(), [])

    def test_training_result_list_redacts_legacy_metrics_per_record(self):
        _, current_bundle, current_result = self._training_result_fixture()
        current_imported_bundle = self.client.post(
            "/api/models/import",
            content=current_bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(current_imported_bundle.status_code, 201)
        current_imported_result = self.client.post(
            "/api/training-results/import", json=current_result
        )
        self.assertEqual(current_imported_result.status_code, 201)

        _, legacy_bundle, legacy_result = self._training_result_fixture(
            rights_review_v2=False
        )
        artifact_id, legacy_manifest = main.ModelBundleStore(
            Settings.from_env().models_dir
        ).import_bundle(legacy_bundle)
        legacy_record = {
            "artifact_id": artifact_id,
            "job_id": legacy_manifest["training_job"]["job_id"],
            "model_type": legacy_result["model_type"],
            "validation_mse": legacy_result["validation_mse"],
            "dataset_manifest_sha256": legacy_result["dataset_manifest_sha256"],
        }
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        imported_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        with Session(engine) as session:
            session.add(
                main.ImportedTrainingResult(
                    artifact_id=artifact_id,
                    dataset_manifest_sha256=legacy_result["dataset_manifest_sha256"],
                    record_json=json.dumps(legacy_record, sort_keys=True),
                    imported_at=imported_at,
                )
            )
            session.commit()

        listed = self.client.get("/api/training-results")
        self.assertEqual(listed.status_code, 200, listed.text)
        by_artifact = {item["artifact_id"]: item for item in listed.json()}
        self.assertEqual(by_artifact[artifact_id]["rights_status"], "incomplete")
        self.assertIsNone(by_artifact[artifact_id]["validation_mse"])
        self.assertEqual(
            by_artifact[current_imported_bundle.json()["artifact_id"]]["rights_status"],
            "affirmative",
        )
        self.assertEqual(
            by_artifact[current_imported_bundle.json()["artifact_id"]]["validation_mse"],
            current_result["validation_mse"],
        )
        with Session(engine) as session:
            stored_legacy = session.get(main.ImportedTrainingResult, artifact_id)
        self.assertEqual(
            json.loads(stored_legacy.record_json)["validation_mse"],
            legacy_result["validation_mse"],
        )

    def test_training_result_list_skips_damaged_persisted_record(self):
        _, bundle, result = self._training_result_fixture()
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported.status_code, 201, imported.text)

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            stored = session.get(
                main.ImportedTrainingResult, imported_bundle.json()["artifact_id"]
            )
            self.assertIsNotNone(stored)
            stored.record_json = '{"artifact_id":"wrong","artifact_id":"wrong"}'
            session.commit()

        listed = self.client.get("/api/training-results")

        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json(), [])

    def test_training_result_list_skips_overflowing_persisted_float(self):
        _, bundle, result = self._training_result_fixture()
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported.status_code, 201, imported.text)

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            stored = session.get(
                main.ImportedTrainingResult, imported_bundle.json()["artifact_id"]
            )
            self.assertIsNotNone(stored)
            stored.record_json = '{"validation_mse":1e9999}'
            session.commit()

        with self.assertLogs(main.logger, "WARNING") as logs:
            listed = self.client.get("/api/training-results")

        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json(), [])
        self.assertIn(imported_bundle.json()["artifact_id"][:12], logs.output[0])
        self.assertNotIn(imported_bundle.json()["artifact_id"], logs.output[0])
        self.assertNotIn('"validation_mse"', logs.output[0])

    def test_training_result_list_skips_record_manifest_row_mismatch(self):
        _, bundle, result = self._training_result_fixture()
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported.status_code, 201, imported.text)

        other_manifest = self.client.post(
            "/api/training-dataset-manifests", json=self._synthetic_dataset_manifest()
        )
        self.assertEqual(other_manifest.status_code, 201, other_manifest.text)
        other_manifest_sha256 = other_manifest.json()["sha256"]
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            stored = session.get(
                main.ImportedTrainingResult, imported_bundle.json()["artifact_id"]
            )
            self.assertIsNotNone(stored)
            stored.dataset_manifest_sha256 = other_manifest_sha256
            session.commit()

        with self.assertLogs(main.logger, "WARNING") as logs:
            listed = self.client.get("/api/training-results")

        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json(), [])
        self.assertIn("dataset manifest does not match row", logs.output[0])

    def test_training_result_list_degrades_for_malformed_persisted_manifest(self):
        _, bundle, result = self._training_result_fixture()
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported.status_code, 201, imported.text)

        manifest_sha256 = result["dataset_manifest_sha256"]
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            stored_manifest = session.get(main.TrainingDatasetManifest, manifest_sha256)
            self.assertIsNotNone(stored_manifest)
            original_manifest_json = stored_manifest.manifest_json
        for malformed_manifest in ("[]", '{"provider":[]}'):
            with self.subTest(manifest=malformed_manifest):
                with Session(engine) as session:
                    stored_manifest = session.get(
                        main.TrainingDatasetManifest, manifest_sha256
                    )
                    self.assertIsNotNone(stored_manifest)
                    stored_manifest.manifest_json = malformed_manifest
                    session.commit()

                listed = self.client.get("/api/training-results")

                self.assertEqual(listed.status_code, 200, listed.text)
                self.assertEqual(len(listed.json()), 1)
                self.assertEqual(listed.json()[0]["rights_status"], "incomplete")

                with Session(engine) as session:
                    stored_manifest = session.get(
                        main.TrainingDatasetManifest, manifest_sha256
                    )
                    stored_manifest.manifest_json = original_manifest_json
                    session.commit()

    def test_provider_training_result_import_rejects_incomplete_rights_without_experiment(self):
        cases = [("legacy v1", {"rights_review_v2": False})]
        for scope in (
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        ):
            cases.append((f"v2 {scope} denied", {scope: False}))
        for label, fixture_options in cases:
            with self.subTest(review=label):
                _, bundle, result = self._training_result_fixture(**fixture_options)
                main.ModelBundleStore(Settings.from_env().models_dir).import_bundle(bundle)

                rejected = self.client.post("/api/training-results/import", json=result)

                self.assertEqual(rejected.status_code, 422, rejected.text)
                self.assertEqual(self.client.get("/api/training-results").json(), [])
                self.assertEqual(self.client.get("/api/experiments").json(), [])
                engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
                with Session(engine) as session:
                    self.assertEqual(session.scalars(select(main.TrainingJobBundle)).all(), [])
                    self.assertEqual(session.scalars(select(main.ImportedTrainingResult)).all(), [])
                    self.assertEqual(session.scalars(select(main.ExperimentRun)).all(), [])

    def test_concurrent_training_result_imports_register_job_once(self):
        _, bundle, result = self._training_result_fixture(source_revision="c" * 40)
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        barrier = Barrier(2)
        original_load = main.ModelBundleStore.load

        def synchronized_load(store, artifact_id):
            loaded = original_load(store, artifact_id)
            barrier.wait(timeout=10)
            return loaded

        class JsonRequest:
            headers = {"content-type": "application/json"}

            async def stream(self):
                yield json.dumps(result).encode()

        def import_result(_):
            with Session(engine) as session:
                response = main.Response(status_code=201)
                body = asyncio.run(
                    main.import_training_result(JsonRequest(), response, session)
                )
                return response.status_code, body

        with (
            patch.object(main.ModelBundleStore, "load", synchronized_load),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            imports = list(executor.map(import_result, range(2)))

        self.assertEqual(sorted(status for status, _ in imports), [200, 201])
        self.assertEqual(imports[0][1], imports[1][1])
        with Session(engine) as session:
            jobs = session.scalars(select(main.TrainingJobBundle)).all()
            results = session.scalars(select(main.ImportedTrainingResult)).all()
            experiments = session.scalars(select(main.ExperimentRun)).all()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(experiments), 1)
        self.assertEqual(jobs[0].sha256, experiments[0].training_job_sha256)
        self.assertEqual(experiments[0].artifact_id, results[0].artifact_id)
        self.assertEqual(results[0].artifact_id, imported_bundle.json()["artifact_id"])

    def test_synthetic_training_result_import_uses_registered_synthetic_manifest(self):
        _, bundle, result = self._training_result_fixture(provider="synthetic")
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)

        imported = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(imported.json()["artifact_id"], imported_bundle.json()["artifact_id"])
        self.assertEqual(
            imported.json()["dataset_manifest_sha256"], result["dataset_manifest_sha256"]
        )
        self.assertEqual(imported.json()["verification_status"], "unverified")
        self.assertEqual(imported.json()["data_provider"], "synthetic")

    def test_alpaca_training_result_import_uses_registered_v3_manifest(self):
        manifest, bundle, result = self._training_result_fixture(provider="alpaca")
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(imported.json()["data_provider"], "alpaca")
        listed = self.client.get("/api/training-results").json()
        self.assertEqual(listed[0]["data_provider"], "alpaca")
        self.assertEqual(imported.json()["artifact_id"], imported_bundle.json()["artifact_id"])
        self.assertEqual(
            imported.json()["dataset_manifest_sha256"], result["dataset_manifest_sha256"]
        )

    def test_generated_alpaca_fixture_trains_registers_and_imports_unverified(self):
        directory = Path(self.temp_dir.name) / "alpaca-training-fixture"
        directory.mkdir()
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
        fixture_sessions = sessions[:337]
        bars = [
            replace(
                bar,
                provider="Alpaca",
                license="Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
                data_origin="provider_api",
                corporate_actions_status="snapshot",
            )
            for bar in synthetic_daily_bars(("SPY", "AAA", "BBB"), fixture_sessions, seed=12)
        ]
        pl.DataFrame(
            [
                {
                    name: value
                    for name, value in asdict(bar).items()
                    if name not in {"corporate_action_events", "retrieved_at"}
                }
                for bar in bars
            ]
        ).write_parquet(directory / "bars.parquet")
        pl.DataFrame(
            {
                "session": fixture_sessions,
                "symbols": [["AAA", "BBB"] for _ in fixture_sessions],
            },
            schema={"session": pl.Date, "symbols": pl.List(pl.String)},
        ).write_parquet(directory / "eligibility.parquet")
        # Affirmative rights fields and Alpaca-shaped provenance below are test fixtures only.
        manifest = make_training_dataset_manifest(
            directory,
            provider="Alpaca",
            provider_plan="fixture-only test attestation",
            eligibility_source="deterministic generated integration-test fixture",
            terms_url="https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
            reviewed_on=date.today(),
            source_retention_allowed=True,
            derived_artifacts_allowed=True,
            cloud_processing_allowed=True,
            personal_research_allowed=True,
            local_visualization_allowed=True,
            redistribution_allowed=True,
            feed="iex",
        )
        job = load_model_bundle(
            _valid_model_bundle(hashlib.sha256(manifest).hexdigest(), provider="alpaca")
        )[1]["training_job"]
        job["dataset"].update(
            development_start=sessions[0].isoformat(),
            development_end=sessions[337].isoformat(),
            holdout_start=sessions[338].isoformat(),
            holdout_end=sessions[370].isoformat(),
        )
        job["split"].update(
            train_start=sessions[205].isoformat(),
            train_end=sessions[270].isoformat(),
            validation_start=sessions[282].isoformat(),
            validation_end=sessions[330].isoformat(),
        )
        job_bundle = make_training_job_bundle(job)
        bundle, result_bytes = run_training_job(
            job_bundle, manifest, directory, source_revision="d" * 40
        )

        registered_manifest = self.client.post(
            "/api/training-dataset-manifests", json=json.loads(manifest)
        )
        self.assertEqual(registered_manifest.status_code, 201, registered_manifest.text)
        self.assertEqual(
            json.loads(manifest)["format"], "quantlab-training-dataset-v3"
        )
        self.assertEqual(
            registered_manifest.json()["sha256"],
            json.loads(result_bytes)["dataset_manifest_sha256"],
        )
        registered_job = self.client.post(
            "/api/training-jobs/register", json=json.loads(job_bundle)
        )
        self.assertEqual(registered_job.status_code, 201, registered_job.text)
        self.assertEqual(
            registered_job.json()["sha256"], hashlib.sha256(job_bundle).hexdigest()
        )
        self.assertEqual(registered_job.json()["verification_status"], "unverified")

        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported_result = self.client.post(
            "/api/training-results/import", json=json.loads(result_bytes)
        )
        self.assertEqual(imported_result.status_code, 201, imported_result.text)
        self.assertEqual(imported_result.json()["data_provider"], "alpaca")
        self.assertEqual(imported_result.json()["verification_status"], "unverified")
        self.assertEqual(
            imported_result.json()["artifact_id"], imported_bundle.json()["artifact_id"]
        )
        artifact_id = imported_bundle.json()["artifact_id"]
        registered_model = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(registered_model.status_code, 201, registered_model.text)
        self.assertFalse(registered_model.json()["provenance_verified"])
        self.assertEqual(
            self.client.post(f"/api/models/{artifact_id}/activate").status_code, 200
        )

        # Keep inference inputs strictly after the training fixture's holdout.
        inference_session = sessions[700]
        self.assertGreater(inference_session, sessions[370])
        inference_bars = verifiable_synthetic_daily_bars(
            ("SPY", "AAA", "BBB"), sessions[371:701], seed=24
        )
        market_data = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(market_data) as store:
            store.put(inference_bars)
        inference = self.client.post(
            f"/api/models/{artifact_id}/predict",
            json={
                "as_of": inference_session.isoformat(),
                "eligible_symbols": ["AAA", "BBB"],
                "eligibility_source": "generated fixture unverified",
            },
        )
        self.assertEqual(inference.status_code, 200, inference.text)
        prediction = inference.json()
        self.assertEqual(prediction["artifact_id"], artifact_id)
        self.assertEqual(prediction["signal_session"], inference_session.isoformat())
        self.assertEqual(
            [row["symbol"] for row in prediction["predictions"]], ["AAA", "BBB"]
        )
        self.assertTrue(
            all(
                np.isfinite(row["expected_absolute_return_5d"])
                for row in prediction["predictions"]
            )
        )
        self.assertFalse(prediction["provenance_verified"])
        self.assertFalse(prediction["data_freshness_verified"])
        self.assertFalse(prediction["eligibility_source_verified"])
        self.assertTrue(prediction["forecast_only"])
        self.assertFalse(prediction["orders_created"])
        self.assertNotIn("weights", prediction)
        self.assertNotIn("targets", prediction)
        self.assertEqual(self.client.get("/api/strategies").json(), [])
        self.assertEqual(self.client.get("/api/backtests").json(), [])
        self.assertEqual(self.client.get("/api/paper-trading/accounts").json(), [])

    def test_training_result_import_records_revision_from_hashed_model_bundle(self):
        source_revision = "c" * 40
        _, bundle, result = self._training_result_fixture(source_revision)
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)

        imported_result = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported_result.status_code, 201, imported_result.text)
        self.assertEqual(imported_result.json()["source_revision"], source_revision)
        self.assertEqual(imported_result.json()["verification_status"], "unverified")
        experiments = self.client.get("/api/experiments").json()
        self.assertEqual(len(experiments), 1)
        self.assertEqual(experiments[0]["artifact_id"], imported_result.json()["artifact_id"])
        expected_job_hash = hashlib.sha256(
            make_training_job_bundle(load_model_bundle(bundle)[1]["training_job"])
        ).hexdigest()
        self.assertEqual(experiments[0]["training_job_sha256"], expected_job_hash)
        self.assertEqual(experiments[0]["code_revision"], source_revision)
        self.assertEqual(experiments[0]["selected_validation_mse"], result["validation_mse"])
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM experiment_runs WHERE artifact_id = :artifact_id"),
                {"artifact_id": imported_result.json()["artifact_id"]},
            )
        self.assertEqual(self.client.get("/api/experiments").json(), [])
        duplicate = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(len(self.client.get("/api/experiments").json()), 1)

    def test_synthetic_training_result_preserves_history_for_its_bundle_revision(self):
        revision = "c" * 40
        _, bundle, result = self._training_result_fixture(revision, provider="synthetic")
        _, metadata = load_model_bundle(bundle)
        job = metadata["training_job"]
        registered_job = self.client.post("/api/training-jobs/register", json=job)
        self.assertEqual(registered_job.status_code, 201, registered_job.text)
        job_sha = registered_job.json()["sha256"]
        imported_model = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_model.status_code, 201, imported_model.text)
        artifact_id = imported_model.json()["artifact_id"]
        settings = {"alpha": job["model"]["alpha"]}
        prior_revision = "a" * 40
        prior_experiment = self.client.post(
            "/api/experiments",
            json={
                "status": "completed",
                "model": "ridge",
                "target": job["target"]["name"],
                "train_start": job["split"]["train_start"],
                "train_end": job["split"]["train_end"],
                "validation_start": job["split"]["validation_start"],
                "validation_end": job["split"]["validation_end"],
                "seed": job["seed"],
                "model_settings": settings,
                "trials": [{"settings": settings, "validation_mse": result["validation_mse"]}],
                "selected_validation_mse": result["validation_mse"],
                "code_revision": prior_revision,
                "shared_core_version": metadata["software"]["quantlab-core"],
                "artifact_id": artifact_id,
                "training_job_sha256": job_sha,
            },
        )
        self.assertEqual(prior_experiment.status_code, 201, prior_experiment.text)

        for status in (201, 200):
            imported = self.client.post("/api/training-results/import", json=result)
            self.assertEqual(imported.status_code, status, imported.text)
            self.assertEqual(imported.json()["source_revision"], revision)
            history = self.client.get("/api/experiments").json()
            self.assertEqual([row["code_revision"] for row in history], [revision, prior_revision])
            self.assertEqual(history[0]["artifact_id"], artifact_id)
            self.assertEqual(history[0]["training_job_sha256"], job_sha)
            self.assertEqual(history[0]["verification_status"], "unverified")

    def test_training_result_import_rejects_hash_and_bundle_metadata_mismatches(self):
        manifest, bundle, result = self._training_result_fixture()
        self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        wrong_file_hashes = dict(
            result,
            input_files_sha256={**manifest["files"], "bars.parquet": "c" * 64},
        )
        wrong_bundle_hash = dict(result, model_bundle_sha256="d" * 64)
        wrong_job = dict(result, job_id="another-job")
        wrong_settings = dict(result, settings={"alpha": 9.0})
        wrong_metric = dict(result, validation_mse=result["validation_mse"] + 1.0)
        for payload, status in (
            (wrong_file_hashes, 422),
            (wrong_bundle_hash, 409),
            (wrong_job, 422),
            (wrong_settings, 422),
            (wrong_metric, 422),
        ):
            with self.subTest(payload=payload):
                response = self.client.post("/api/training-results/import", json=payload)
                self.assertEqual(response.status_code, status)

    def test_synthetic_training_result_settings_reject_boolean_numeric_alias(self):
        _, bundle, result = self._training_result_fixture(
            provider="synthetic", ridge_alpha=1.0
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)

        malformed = dict(result, settings={"type": "ridge", "alpha": True})
        imported_result = self.client.post("/api/training-results/import", json=malformed)
        self.assertEqual(imported_result.status_code, 422, imported_result.text)
        self.assertEqual(self.client.get("/api/training-results").json(), [])

    def test_model_comparison_import_is_content_addressed_and_listed(self):
        payload = _model_comparison_payload()
        manifest = self._dataset_manifest_v2()
        manifest["license_review"]["local_visualization_allowed"] = True
        manifest["availability"] = {
            "status": "unknown",
            "basis": "provider_publication_unverified",
        }
        registered = self.client.post("/api/training-dataset-manifests", json=manifest)
        payload["dataset_manifest_sha256"] = registered.json()["sha256"]
        payload["input_files_sha256"] = manifest["files"]
        payload["license_review"] = manifest["license_review"]
        payload["availability"] = manifest["availability"]
        missing_availability = dict(payload)
        missing_availability.pop("availability")
        missing = self.client.post(
            "/api/model-comparisons/import", json=missing_availability
        )
        self.assertEqual(missing.status_code, 422, missing.text)
        imported = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(imported.status_code, 201)
        result = imported.json()
        self.assertEqual(len(result["artifact_id"]), 64)
        self.assertEqual(result["report"]["report"]["verification_status"], "unverified")
        self.assertIs(result["report"]["license_review"]["cloud_processing_allowed"], True)
        self.assertEqual(result["report"]["license_review"], manifest["license_review"])
        self.assertEqual(result["report"]["availability"], manifest["availability"])
        report_path = (
            Path(self.temp_dir.name)
            / "reports"
            / f"model-comparison-{result['artifact_id']}.json"
        )
        self.assertTrue(report_path.is_file())

        duplicate = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(duplicate.status_code, 201)
        self.assertEqual(duplicate.json(), result)
        listed = self.client.get("/api/model-comparisons").json()["reports"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["artifact_id"], result["artifact_id"])
        self.assertEqual(listed[0]["rights_status"], "affirmative")
        self.assertEqual(listed[0]["report"], result["report"])

    def test_model_comparison_import_requires_registered_manifest(self):
        payload = _model_comparison_payload()
        response = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get("/api/model-comparisons").json(), {"reports": []})

    def test_current_model_comparison_binds_both_availability_contracts(self):
        manifest, bundle, result = self._training_result_fixture(provider="synthetic")
        job = load_model_bundle(bundle)[1]["training_job"]
        registered_job = self.client.post(
            "/api/training-jobs/register",
            content=make_training_job_bundle(job),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(registered_job.status_code, 201, registered_job.text)
        payload = _model_comparison_payload()
        payload.update(
            format="quantlab-model-comparison-synthetic-v2",
            data_status="synthetic_only_not_market_evidence",
            job_id=job["job_id"],
            dataset_manifest_sha256=result["dataset_manifest_sha256"],
            input_files_sha256=manifest["files"],
            feature_availability=main._expected_feature_availability(manifest, job),
            eligibility_availability=main._expected_eligibility_availability(manifest, job),
        )
        payload.pop("license_review")
        imported = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(imported.status_code, 201, imported.text)
        for forged in (
            {
                **payload,
                "feature_availability": {
                    **payload["feature_availability"],
                    "signal_cutoff_minutes_after_close": 1,
                },
            },
            {
                **payload,
                "eligibility_availability": {
                    "mode": "reconstructed_snapshot",
                    "basis": "current_manifest_snapshot_unverified",
                },
            },
        ):
            self.assertEqual(
                self.client.post("/api/model-comparisons/import", json=forged).status_code,
                422,
            )

    def test_model_comparison_import_rejects_mismatched_manifest_file_hashes(self):
        manifest = self._dataset_manifest()
        registered = self.client.post("/api/training-dataset-manifests", json=manifest)
        payload = _model_comparison_payload()
        payload["dataset_manifest_sha256"] = registered.json()["sha256"]
        payload["input_files_sha256"] = {**manifest["files"], "bars.parquet": "c" * 64}
        response = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/model-comparisons").json(), {"reports": []})

    def test_model_comparison_import_rejects_invalid_schema_and_oversized_body(self):
        payload = _model_comparison_payload()
        payload["report"]["models"][1]["pooled_mse"] = -1
        invalid = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(self.client.get("/api/model-comparisons").json(), {"reports": []})

        payload = _model_comparison_payload()
        payload["license_review"]["derived_artifacts_allowed"] = False
        invalid_license = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(invalid_license.status_code, 422)

        payload = _model_comparison_payload()
        payload["license_review"]["cloud_processing_allowed"] = False
        invalid_cloud_attestation = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(invalid_cloud_attestation.status_code, 422)

        versioned = _versioned_rights_review(_model_comparison_payload()["license_review"])
        for review in (
            dict(versioned, rights_review_version=3),
            {key: value for key, value in versioned.items() if key != "redistribution_allowed"},
            dict(versioned, personal_research_allowed=1),
            dict(versioned, rights_review_version=True),
        ):
            with self.subTest(review=review):
                malformed_review = _model_comparison_payload()
                malformed_review["license_review"] = review
                rejected = self.client.post("/api/model-comparisons/import", json=malformed_review)
                self.assertEqual(rejected.status_code, 422, rejected.text)

        duplicate_review = _model_comparison_payload()
        duplicate_review["license_review"] = versioned
        encoded = json.dumps(duplicate_review, sort_keys=True, separators=(",", ":"))
        needle = '"redistribution_allowed":true'
        duplicate_body = encoded.replace(needle, needle + ',"redistribution_allowed":true', 1)
        duplicate_response = self.client.post(
            "/api/model-comparisons/import",
            content=duplicate_body,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(duplicate_response.status_code, 422)

        oversized = self.client.post(
            "/api/model-comparisons/import",
            content=b" " * (128 * 1024 + 1),
            headers={"content-type": "application/json"},
        )
        self.assertEqual(oversized.status_code, 413)

    def test_model_comparison_import_rejects_mismatched_fold_dates(self):
        payload = _model_comparison_payload()
        payload["report"]["models"][1]["folds"][0]["validation_start"] = "2024-01-09"
        response = self.client.post("/api/model-comparisons/import", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/model-comparisons").json(), {"reports": []})

    def test_model_comparison_import_rejects_overlapping_or_reversed_folds(self):
        for fold_windows in (
            (("2024-01-02", "2024-01-03"), ("2024-01-03", "2024-01-04")),
            (("2024-01-03", "2024-01-03"), ("2024-01-02", "2024-01-02")),
        ):
            with self.subTest(fold_windows=fold_windows):
                payload = _model_comparison_payload()
                for model in payload["report"]["models"]:
                    first, second = model["folds"][:2]
                    first["validation_start"], first["validation_end"] = fold_windows[0]
                    second["validation_start"], second["validation_end"] = fold_windows[1]
                response = self.client.post("/api/model-comparisons/import", json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(
                    self.client.get("/api/model-comparisons").json(), {"reports": []}
                )

    def test_settings_diagnostics_report_local_storage_and_bounded_log_tail(self):
        settings = Settings(Path(self.temp_dir.name))
        log_path = settings.logs_dir / "service.log"
        log_path.write_text("".join(f"line {index}\n" for index in range(125)))

        response = self.client.get("/api/settings/diagnostics")

        self.assertEqual(response.status_code, 200)
        diagnostics = response.json()
        self.assertEqual(diagnostics["status"], "ok")
        self.assertEqual(
            diagnostics["workers"],
            {"backtest": "alive", "supervised_paper_sessions": "alive"},
        )
        self.assertEqual(diagnostics["app_version"], "0.1.0")
        self.assertEqual(diagnostics["code_revision"], main._code_revision())
        self.assertEqual(diagnostics["risk_limits"]["local_paper_max_symbol_weight"], 0.20)
        self.assertEqual(diagnostics["data_dir"], str(Path(self.temp_dir.name).resolve()))
        self.assertGreater(diagnostics["storage"]["total_bytes"], 0)
        self.assertIn("database", diagnostics["storage_paths"])
        self.assertTrue(diagnostics["storage_paths"]["imports"]["exists"])
        self.assertTrue(diagnostics["storage_paths"]["logs"]["exists"])
        self.assertEqual(diagnostics["log"]["size_bytes"], log_path.stat().st_size)
        self.assertEqual(len(diagnostics["log"]["lines"]), 100)
        self.assertEqual(diagnostics["log"]["lines"][0], "line 25")
        self.assertEqual(diagnostics["log"]["lines"][-1], "line 124")

    def test_settings_diagnostics_degrades_when_backtest_worker_is_unavailable(self):
        with patch.object(main, "_worker", SimpleNamespace(is_alive=lambda: False)):
            response = self.client.get("/api/settings/diagnostics")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "degraded")
        self.assertEqual(response.json()["workers"]["backtest"], "unavailable")
        self.assertEqual(
            response.json()["workers"]["supervised_paper_sessions"], "alive"
        )

    def test_settings_diagnostics_degrades_when_supervised_worker_is_unavailable(self):
        with patch.object(
            main,
            "_supervised_session_worker",
            SimpleNamespace(is_alive=lambda: False),
        ):
            response = self.client.get("/api/settings/diagnostics")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "degraded")
        self.assertEqual(response.json()["workers"]["backtest"], "alive")
        self.assertEqual(
            response.json()["workers"]["supervised_paper_sessions"], "unavailable"
        )

    def test_settings_diagnostics_does_not_follow_log_symlinks(self):
        settings = Settings(Path(self.temp_dir.name))
        private_log = Path(self.temp_dir.name) / "private.log"
        private_log.write_text("must not be exposed\n")
        log_path = settings.logs_dir / "service.log"
        log_path.symlink_to(private_log)

        response = self.client.get("/api/settings/diagnostics")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["log"]["lines"], [])
        self.assertEqual(response.json()["log"]["size_bytes"], 0)

        log_path.unlink()
        moved_logs = settings.logs_dir.with_name("logs-real")
        settings.logs_dir.rename(moved_logs)
        private_directory = Path(self.temp_dir.name) / "private-logs"
        private_directory.mkdir()
        (private_directory / "service.log").write_text("must not be exposed\n")
        settings.logs_dir.symlink_to(private_directory, target_is_directory=True)

        response = self.client.get("/api/settings/diagnostics")

        self.assertEqual(
            (response.status_code, response.json()["detail"]),
            (409, "managed_data_path_unsafe"),
        )

    def test_settings_diagnostics_does_not_read_hard_linked_log(self):
        settings = Settings(Path(self.temp_dir.name))
        settings.logs_dir.mkdir(parents=True, exist_ok=True)
        private_log = Path(self.temp_dir.name) / "private.log"
        private_log.write_text("must not be exposed\n")
        os.link(private_log, settings.logs_dir / "service.log")

        response = self.client.get("/api/settings/diagnostics")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["log"]["lines"], [])
        self.assertEqual(response.json()["log"]["size_bytes"], 0)
        self.assertEqual(private_log.read_text(), "must not be exposed\n")

    def test_local_paper_risk_limit_is_persisted_and_bounded(self):
        self.assertEqual(
            self.client.get("/api/settings/diagnostics").json()["risk_limits"][
                "local_paper_max_symbol_weight"
            ],
            0.20,
        )
        for invalid in (0.201, -0.001, True, "0.1"):
            response = self.client.put(
                "/api/settings/risk-limits",
                json={"local_paper_max_symbol_weight": invalid},
            )
            self.assertEqual(response.status_code, 422, response.text)
        non_finite = self.client.put(
            "/api/settings/risk-limits",
            content=b'{"local_paper_max_symbol_weight":NaN}',
            headers={"content-type": "application/json"},
        )
        self.assertEqual(non_finite.status_code, 422, non_finite.text)
        self.assertEqual(
            self.client.get("/api/settings/diagnostics").json()["risk_limits"][
                "local_paper_max_symbol_weight"
            ],
            0.20,
        )

        updated = self.client.put(
            "/api/settings/risk-limits",
            json={"local_paper_max_symbol_weight": 0.075},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json(), {"local_paper_max_symbol_weight": 0.075})
        self.assertEqual(
            self.client.get("/api/settings/diagnostics").json()["risk_limits"][
                "local_paper_max_symbol_weight"
            ],
            0.075,
        )
        zero = self.client.put(
            "/api/settings/risk-limits",
            json={"local_paper_max_symbol_weight": 0},
        )
        self.assertEqual(zero.status_code, 200, zero.text)
        self.assertEqual(zero.json(), {"local_paper_max_symbol_weight": 0.0})

    def test_local_paper_orders_enforce_the_persisted_symbol_limit(self):
        changed = self.client.put(
            "/api/settings/risk-limits",
            json={"local_paper_max_symbol_weight": 0.05},
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 10000}
        ).json()
        signal = DailyOHLCV("AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000)
        with patch("app.main._paper_market_bars", return_value=(signal,)):
            response = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders",
                json={
                    "client_order_id": "configured-cap",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 6.0,
                    "signal_session": "2025-01-02",
                },
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "symbol_exposure_limit")

    def test_missing_local_paper_risk_limit_fails_closed(self):
        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 10000}
        ).json()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            session.delete(session.get(LocalPaperRiskSettings, 1))
            session.commit()
        diagnostics = self.client.get("/api/settings/diagnostics")
        self.assertEqual(diagnostics.status_code, 200)
        self.assertIsNone(
            diagnostics.json()["risk_limits"]["local_paper_max_symbol_weight"]
        )
        self.assertIn("free_bytes", diagnostics.json()["storage"])
        self.assertIn("lines", diagnostics.json()["log"])
        signal = DailyOHLCV("AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000)
        with patch("app.main._paper_market_bars", return_value=(signal,)):
            response = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders",
                json={
                    "client_order_id": "missing-risk-config",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": "2025-01-02",
                },
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "local_risk_settings_unavailable")

    def test_settings_storage_usage_counts_regular_files_and_skips_symlinks(self):
        settings = Settings(Path(self.temp_dir.name) / "storage-usage-fixture")
        settings.ensure_directories()
        (settings.database_path).write_bytes(b"db")
        (settings.data_dir / "quantlab.db-wal").write_bytes(b"wal!")
        (settings.data_dir / "quantlab.db-shm").write_bytes(b"shm??")
        (settings.models_dir / "model.bin").write_bytes(b"1234567")
        outside = settings.data_dir / "outside.bin"
        outside.write_bytes(b"must not count")
        try:
            (settings.models_dir / "linked.bin").symlink_to(outside)
        except (NotImplementedError, OSError):
            pass

        with patch("app.main.Settings.from_env", return_value=settings):
            response = self.client.get("/api/settings/storage-usage")

        self.assertEqual(response.status_code, 200)
        usage = response.json()
        self.assertEqual(usage["areas"]["database"], 11)
        self.assertEqual(usage["areas"]["models"], 7)
        self.assertEqual(usage["total_bytes"], sum(usage["areas"].values()))

    def test_settings_storage_and_log_clear_reject_symlinked_configured_root(self):
        root = Path(self.temp_dir.name)
        target = root / "external-data"
        settings = Settings(target)
        settings.ensure_directories()
        log_path = settings.logs_dir / "service.log"
        log_path.write_text("preserve external data\n")
        configured_link = root / "linked-data"
        configured_link.symlink_to(target, target_is_directory=True)
        configured_settings = Settings(target, configured_data_dir=configured_link)

        with patch("app.main.Settings.from_env", return_value=configured_settings):
            diagnostics = self.client.get("/api/settings/diagnostics")
            storage = self.client.get("/api/settings/storage-usage")
            cleared = self.client.post("/api/settings/logs/clear")

        self.assertEqual(
            (diagnostics.status_code, diagnostics.json()["detail"]),
            (409, "managed_data_path_unsafe"),
        )
        self.assertNotIn("preserve external data", diagnostics.text)
        self.assertEqual(
            (storage.status_code, storage.json()["detail"]),
            (409, "managed_data_path_unsafe"),
        )
        self.assertEqual(
            (cleared.status_code, cleared.json()["detail"]),
            (409, "managed_data_path_unsafe"),
        )
        self.assertEqual(log_path.read_text(), "preserve external data\n")

    def test_settings_storage_and_log_clear_reject_symlinked_configured_ancestor(self):
        root = Path(self.temp_dir.name)
        home = root / "home"
        home.mkdir()
        target = root / "external-data"
        target.mkdir()
        (home / "Library").symlink_to(target, target_is_directory=True)
        configured = home / "Library/Application Support/QuantLab"
        resolved = configured.resolve()
        storage_settings = Settings(resolved)
        storage_settings.ensure_directories()
        log_path = storage_settings.logs_dir / "service.log"
        log_path.write_text("preserve external data\n")
        configured_settings = Settings(resolved, configured_data_dir=configured)

        with (
            patch("app.main.Settings.from_env", return_value=configured_settings),
            patch("app.config.Path.home", return_value=home),
        ):
            storage = self.client.get("/api/settings/storage-usage")
            cleared = self.client.post("/api/settings/logs/clear")

        self.assertEqual(
            (storage.status_code, storage.json()["detail"]),
            (409, "managed_data_path_unsafe"),
        )
        self.assertEqual(
            (cleared.status_code, cleared.json()["detail"]),
            (409, "managed_data_path_unsafe"),
        )
        self.assertEqual(log_path.read_text(), "preserve external data\n")

    def test_settings_clear_service_log_only_truncates_managed_regular_file(self):
        settings = Settings(Path(self.temp_dir.name))
        settings.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = settings.logs_dir / "service.log"
        log_path.write_text("old diagnostics\n")

        cleared = self.client.post("/api/settings/logs/clear")

        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json(), {"cleared": True})
        self.assertEqual(log_path.read_bytes(), b"")
        self.assertEqual(
            self.client.get("/api/settings/diagnostics").json()["log"]["size_bytes"], 0
        )

        private_log = Path(self.temp_dir.name) / "private.log"
        private_log.write_text("must remain intact\n")
        log_path.unlink()
        log_path.symlink_to(private_log)
        refused = self.client.post("/api/settings/logs/clear")
        self.assertEqual(
            (refused.status_code, refused.json()["detail"]),
            (409, "managed_log_path_unsafe"),
        )
        self.assertEqual(private_log.read_text(), "must remain intact\n")

        log_path.unlink()
        os.link(private_log, log_path)
        refused_hardlink = self.client.post("/api/settings/logs/clear")
        self.assertEqual(
            (refused_hardlink.status_code, refused_hardlink.json()["detail"]),
            (409, "managed_log_path_unsafe"),
        )
        self.assertEqual(private_log.read_text(), "must remain intact\n")

    def test_settings_diagnostics_report_tiingo_provider_without_exposing_token(self):
        with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": self.temp_dir.name}, clear=True):
            unconfigured = self.client.get("/api/settings/diagnostics")
        self.assertEqual(
            unconfigured.json()["market_data_provider"],
            {
                "provider": "Tiingo",
                "token_configured": False,
                "token_environment_override": False,
                "rights_review_configured": False,
                "rights_review": None,
            },
        )
        self.assertNotIn("TIINGO_API_TOKEN", unconfigured.text)

        token = "test-tiingo-secret-token"
        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "TIINGO_API_TOKEN": f"  {token}  ",
                "TIINGO_RIGHTS_REVIEW_JSON": TIINGO_REVIEW,
            },
            clear=True,
        ):
            configured = self.client.get("/api/settings/diagnostics")
        self.assertEqual(
            configured.json()["market_data_provider"],
            {
                "provider": "Tiingo",
                "token_configured": True,
                "token_environment_override": True,
                "rights_review_configured": True,
                "rights_review": json.loads(TIINGO_REVIEW),
            },
        )
        self.assertNotIn(token, configured.text)

    def test_provider_credentials_are_saved_without_returning_values(self):
        token = "private-tiingo-token"
        with patch("app.credentials.sys.platform", "darwin"), patch(
            "app.main.save_credential"
        ) as save:
            response = self.client.put(
                "/api/settings/provider-credentials", json={"provider": "tiingo", "token": token}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"saved": True, "provider": "tiingo"})
            self.assertNotIn(token, response.text)
            save.assert_called_once_with("TIINGO_API_TOKEN", token)
            api_key, secret_key = "paper-api-key", "paper-secret-key"
            response = self.client.put(
                "/api/settings/provider-credentials",
                json={"provider": "alpaca", "api_key": api_key, "secret_key": secret_key},
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(api_key, response.text)
        self.assertNotIn(secret_key, response.text)
        save.assert_any_call("ALPACA_PAPER_API_KEY", api_key)
        save.assert_any_call("ALPACA_PAPER_SECRET_KEY", secret_key)

    def test_provider_credential_validation_does_not_echo_secret(self):
        secret = "must-not-appear-in-422"
        response = self.client.put(
            "/api/settings/provider-credentials",
            json={"provider": "tiingo", "token": secret, "unexpected": "field"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(secret, response.text)

    def test_provider_credential_mutations_require_loopback_client(self):
        remote = TestClient(app, client=("192.0.2.1", 12345))
        response = remote.put(
            "/api/settings/provider-credentials",
            json={"provider": "tiingo", "token": "private-token"},
        )
        self.assertEqual(
            (response.status_code, response.json()["detail"]), (403, "local_request_required")
        )

    def test_provider_credentials_reject_non_macos_storage_and_environment_wins(self):
        with patch("app.credentials.sys", SimpleNamespace(platform="linux")):
            response = self.client.put(
                "/api/settings/provider-credentials",
                json={"provider": "alpaca", "api_key": "paper-key", "secret_key": "paper-secret"},
            )
        self.assertEqual(
            (response.status_code, response.json()["detail"]),
            (503, "macos_keychain_unavailable"),
        )
        with patch.dict(os.environ, {"TIINGO_API_TOKEN": "environment-token"}), patch(
            "app.credentials.sys", SimpleNamespace(platform="darwin")
        ), patch("app.credentials._keychain_read", return_value="keychain-token"):
            from app.credentials import get_credential

            self.assertEqual(get_credential("TIINGO_API_TOKEN"), "environment-token")
        with patch.dict(os.environ, {"TIINGO_API_TOKEN": "   "}), patch(
            "app.credentials.sys", SimpleNamespace(platform="darwin")
        ), patch("app.credentials._keychain_read", return_value="keychain-token"):
            self.assertEqual(get_credential("TIINGO_API_TOKEN"), "keychain-token")

    def test_alpaca_snapshot_reports_unconfigured_and_partial_credentials(self):
        with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": self.temp_dir.name}, clear=True):
            response = self.client.get("/api/paper-trading/alpaca/snapshot")
        self.assertEqual(
            response.json(),
            {
                "status": "not_configured",
                "snapshot": None,
                "intents": [],
                "emergency_stopped_account_ids": [],
            },
        )

        with (
            patch.dict(
                os.environ,
                {"QUANTLAB_DATA_DIR": self.temp_dir.name, "ALPACA_PAPER_API_KEY": "key"},
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker") as broker,
        ):
            response = self.client.get("/api/paper-trading/alpaca/snapshot")
        self.assertEqual(
            response.json(),
            {
                "status": "misconfigured",
                "snapshot": None,
                "intents": [],
                "emergency_stopped_account_ids": [],
            },
        )
        broker.assert_not_called()

        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "ALPACA_PAPER_API_KEY": " padded ",
                "ALPACA_PAPER_SECRET_KEY": "secret",
            },
        ):
            response = self.client.get("/api/paper-trading/alpaca/snapshot")
        self.assertEqual(
            response.json(),
            {
                "status": "misconfigured",
                "snapshot": None,
                "intents": [],
                "emergency_stopped_account_ids": [],
            },
        )

    def test_alpaca_snapshot_returns_read_only_normalized_data(self):
        account = AccountSnapshot(
            mode=ExecutionMode.ALPACA_PAPER,
            account_id="alpaca-account",
            cash_usd=900,
            equity_usd=1000,
        )
        position = PositionSnapshot(
            mode=ExecutionMode.ALPACA_PAPER,
            symbol="AAPL",
            quantity=1,
            market_value_usd=100,
        )
        order = OrderSnapshot(
            mode=ExecutionMode.ALPACA_PAPER,
            client_order_id="stable-id",
            broker_order_id="remote-id",
            symbol="AAPL",
            side="buy",
            quantity=1,
            signal_session=date(2024, 4, 1),
            eligible_session=date(2024, 4, 2),
            status="accepted",
            filled_quantity=0,
            average_fill_price_usd=None,
        )
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
            ),
            patch("app.main.AlpacaPaperBroker") as constructor,
        ):
            broker = constructor.return_value
            broker.get_account.return_value = account
            broker.list_positions.return_value = [position]
            broker.list_orders.return_value = [order]
            response = self.client.get("/api/paper-trading/alpaca/snapshot")
            self.assertNotIn("paper-secret", repr(Settings.from_env()))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "connected")
        self.assertEqual(response.json()["snapshot"]["account"]["mode"], "alpaca_paper")
        self.assertEqual(response.json()["snapshot"]["positions"][0]["symbol"], "AAPL")
        self.assertEqual(response.json()["snapshot"]["orders"][0]["broker_order_id"], "remote-id")
        broker.get_account.assert_called_once_with()
        broker.list_positions.assert_called_once_with()
        broker.list_orders.assert_called_once_with()
        broker.submit_order.assert_not_called()
        broker.cancel_order.assert_not_called()
        self.assertNotIn("paper-secret", response.text)

    def test_alpaca_snapshot_sanitizes_adapter_failure(self):
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
            ),
            patch("app.main.AlpacaPaperBroker") as constructor,
        ):
            constructor.return_value.get_account.side_effect = AlpacaError(
                "private provider detail"
            )
            response = self.client.get("/api/paper-trading/alpaca/snapshot")
        self.assertEqual(
            response.json(),
            {
                "status": "unavailable",
                "snapshot": None,
                "intents": [],
                "emergency_stopped_account_ids": [],
            },
        )
        self.assertNotIn("private provider detail", response.text)
        self.assertNotIn("paper-secret", response.text)

    def test_alpaca_order_submit_is_idempotent_and_uses_shared_risk_checks(self):
        broker = FakeBroker()
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000,
            provider="Alpaca", license="fixture", data_origin="provider_api",
            retrieved_at=datetime(2025, 1, 2, 19, tzinfo=ZoneInfo("America/New_York")),
        )
        payload = {
            "client_order_id": "alpaca-submit-once",
            "symbol": "AAA",
            "side": "buy",
            "quantity": 1.0,
            "signal_session": "2025-01-02",
        }
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
            patch("app.main._paper_market_bars", return_value=(signal,)),
        ):
            first = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
            )
            status = self.client.get("/api/paper-trading/alpaca/snapshot")
        with patch.dict(
            os.environ, {"QUANTLAB_DATA_DIR": self.temp_dir.name}, clear=True
        ):
            second = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
            )
            conflicting = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders",
                json={**payload, "quantity": 2.0},
            )
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual(first.json(), second.json())
        self.assertEqual(
            (conflicting.status_code, conflicting.json()["detail"]),
            (409, "client_order_id_conflict"),
        )
        self.assertEqual(broker.submits, 1)
        self.assertEqual(status.json()["intents"][0]["status"], "submitted")
        self.assertNotIn("paper-secret", status.text)

        too_large = {**payload, "client_order_id": "alpaca-risk-rejected", "quantity": 3.0}
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
            patch("app.main._paper_market_bars", return_value=(signal,)),
        ):
            rejected = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders", json=too_large
            )
        self.assertEqual(
            (rejected.status_code, rejected.json()["detail"]),
            (409, "symbol_exposure_limit"),
        )
        self.assertEqual(broker.submits, 1)

    def test_alpaca_submission_window_and_whole_share_rules_fail_closed(self):
        broker = FakeBroker()
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000,
            provider="Alpaca", license="fixture", data_origin="provider_api",
            retrieved_at=datetime(2025, 1, 2, 19, tzinfo=ZoneInfo("America/New_York")),
        )
        requests = [
            ({"client_order_id": "alpaca-too-early", "quantity": 1.0}, "outside_signal_window"),
            ({"client_order_id": "alpaca-fractional", "quantity": 1.5}, "whole_shares_required"),
        ]
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
            patch("app.main._paper_market_bars", return_value=(signal,)),
        ):
            for index, (override, expected) in enumerate(requests):
                broker.now = datetime(
                    2025,
                    1,
                    2,
                    18 if index == 0 else 19,
                    59 if index == 0 else 0,
                    tzinfo=ZoneInfo("America/New_York"),
                )
                payload = {
                    "client_order_id": override["client_order_id"],
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": override["quantity"],
                    "signal_session": "2025-01-02",
                }
                response = self.client.post(
                    "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
                )
                self.assertEqual((response.status_code, response.json()["detail"]), (409, expected))
        self.assertEqual(broker.submits, 0)

    def test_alpaca_order_rejects_missing_or_stale_reference_metadata_without_submit(self):
        broker = FakeBroker()
        et = ZoneInfo("America/New_York")

        def reference(**overrides):
            values = {
                "provider": "Alpaca",
                "license": "fixture",
                "data_origin": "provider_api",
                "retrieved_at": datetime(2025, 1, 2, 19, tzinfo=et),
            }
            values.update(overrides)
            return DailyOHLCV("AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000, **values)

        cases = (
            ("missing", reference(retrieved_at=None)),
            ("legacy", DailyOHLCV("AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000)),
            ("early", reference(retrieved_at=datetime(2025, 1, 2, 18, 59, tzinfo=et))),
            ("future", reference(retrieved_at=datetime(2025, 1, 2, 19, 0, 1, tzinfo=et))),
            ("wrong-provider", reference(provider="Tiingo")),
            ("wrong-origin", reference(data_origin="operator_csv")),
        )
        for suffix, signal in cases:
            with self.subTest(case=suffix):
                payload = {
                    "client_order_id": f"alpaca-stale-{suffix}",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": "2025-01-02",
                }
                with (
                    patch.dict(
                        os.environ,
                        {
                            "QUANTLAB_DATA_DIR": self.temp_dir.name,
                            "ALPACA_PAPER_API_KEY": "paper-key",
                            "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                        },
                        clear=True,
                    ),
                    patch("app.main.AlpacaPaperBroker", return_value=broker),
                    patch("app.main._paper_market_bars", return_value=(signal,)),
                ):
                    response = self.client.post(
                        "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
                    )
                self.assertEqual(
                    (response.status_code, response.json()["detail"]),
                    (409, "stale_signal_data"),
                )
        self.assertEqual(broker.submits, 0)

    def test_alpaca_order_accepts_a_refreshed_reference_bar(self):
        broker = FakeBroker()
        et = ZoneInfo("America/New_York")
        stale = DailyOHLCV(
            "AAA",
            date(2025, 1, 2),
            100,
            100,
            100,
            100,
            10000,
            provider="Alpaca",
            license="fixture",
            data_origin="provider_api",
            retrieved_at=datetime(2025, 1, 2, 18, 59, tzinfo=et),
        )
        refreshed = replace(stale, retrieved_at=datetime(2025, 1, 2, 19, tzinfo=et))
        payload = {
            "client_order_id": "alpaca-refreshed",
            "symbol": "AAA",
            "side": "buy",
            "quantity": 1.0,
            "signal_session": "2025-01-02",
        }
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
            patch("app.main._paper_market_bars", return_value=(stale,)),
        ):
            rejected = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
            )
        self.assertEqual(
            (rejected.status_code, rejected.json()["detail"]),
            (409, "stale_signal_data"),
        )
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
            patch("app.main._paper_market_bars", return_value=(refreshed,)),
        ):
            accepted = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders",
                json={**payload, "client_order_id": "alpaca-refreshed-ok"},
            )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(broker.submits, 1)

    def test_alpaca_unknown_order_outcome_is_never_blindly_resubmitted(self):
        broker = FakeBroker()
        broker.raise_submit = True
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000,
            provider="Alpaca", license="fixture", data_origin="provider_api",
            retrieved_at=datetime(2025, 1, 2, 19, tzinfo=ZoneInfo("America/New_York")),
        )
        payload = {
            "client_order_id": "alpaca-unknown",
            "symbol": "AAA",
            "side": "buy",
            "quantity": 1.0,
            "signal_session": "2025-01-02",
        }
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
            patch("app.main._paper_market_bars", return_value=(signal,)),
        ):
            first = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
            )
            second = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders", json=payload
            )
        self.assertEqual((first.status_code, second.status_code), (409, 409))
        self.assertEqual(first.json()["detail"], "order_outcome_unknown")
        self.assertEqual(broker.submits, 1)

    def test_alpaca_cancel_reconcile_and_stop_are_account_scoped(self):
        broker = FakeBroker()
        request = MarketOrderRequest(
            client_order_id="alpaca-cancel",
            symbol="AAA",
            side="buy",
            quantity=1,
            signal_session=date(2025, 1, 2),
        )
        snapshot = _order_snapshot(request)
        broker.snapshot = snapshot
        broker.orders = [snapshot]
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
        ):
            canceled = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders/alpaca-cancel/cancel"
            )
            reconciled = self.client.post(
                "/api/paper-trading/alpaca/accounts/wrong-account/reconcile"
            )
            stopped = self.client.get("/api/paper-trading/alpaca/snapshot")
        self.assertEqual(canceled.status_code, 200)
        self.assertEqual(canceled.json()["status"], "canceled")
        self.assertEqual(broker.cancel_calls, ["alpaca-cancel"])
        self.assertEqual(reconciled.json()["discrepancies"], ["account_validation_failed"])
        self.assertNotIn("wrong-account", stopped.json()["emergency_stopped_account_ids"])
        with Session(engine) as session:
            self.assertIsNotNone(
                session.get(BrokerEmergencyStop, ("alpaca_paper", "wrong-account"))
            )

    def test_alpaca_cancel_pending_response_latches_stop_and_stays_unresolved(self):
        broker = FakeBroker()
        request = MarketOrderRequest(
            client_order_id="alpaca-cancel-pending",
            symbol="AAA",
            side="buy",
            quantity=1,
            signal_session=date(2025, 1, 2),
        )
        snapshot = _order_snapshot(request)
        broker.snapshot = snapshot
        broker.orders = [snapshot]
        broker.cancel_pending = True
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": "paper-key",
                    "ALPACA_PAPER_SECRET_KEY": "paper-secret",
                },
                clear=True,
            ),
            patch("app.main.AlpacaPaperBroker", return_value=broker),
        ):
            canceled = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/orders/alpaca-cancel-pending/cancel"
            )
            state = self.client.get("/api/paper-trading/alpaca/snapshot")
        self.assertEqual(canceled.status_code, 502)
        self.assertIn("account-1", state.json()["emergency_stopped_account_ids"])
        self.assertEqual(state.json()["intents"][0]["status"], "unknown")

    def test_alpaca_emergency_stop_latches_without_credentials(self):
        with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": self.temp_dir.name}, clear=True):
            response = self.client.post(
                "/api/paper-trading/alpaca/accounts/account-1/emergency-stop"
            )
            state = self.client.get("/api/paper-trading/alpaca/snapshot")
            clear = self.client.delete(
                "/api/paper-trading/alpaca/accounts/account-1/emergency-stop"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["failures"][0]["code"], "credentials_unavailable")
        self.assertIn("account-1", state.json()["emergency_stopped_account_ids"])
        self.assertEqual(clear.status_code, 503)

    def test_strategy_lifecycle_and_initial_version(self):
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})
        created = self.client.post(
            "/api/strategies",
            json={"name": "Trend", "description": "Example", "config": {"window": 20}},
        )
        self.assertEqual(created.status_code, 201)
        strategy = created.json()
        self.assertEqual(strategy["name"], "Trend")
        self.assertEqual(strategy["version"], 1)
        self.assertFalse(strategy["archived"])
        self.assertEqual(self.client.get("/api/strategies").json(), [strategy])

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            version = session.scalar(select(StrategyVersion))
            self.assertEqual((version.version, version.config), (1, {"window": 20}))
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        migrations = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations"))
        self.assertEqual(revision, migrations.get_current_head())
        archived = self.client.post(f"/api/strategies/{strategy['id']}/archive")
        self.assertTrue(archived.json()["archived"])
        self.assertEqual(self.client.post("/api/strategies/999/archive").status_code, 404)

    def test_paper_trading_accounts_and_missing_signal_bar_fail_closed(self):
        created = self.client.post("/api/paper-trading/accounts", json={"initial_cash_usd": 10000})
        self.assertEqual(created.status_code, 201)
        account = created.json()
        self.assertEqual(account["mode"], "local_simulated")
        self.assertEqual(account["cash_usd"], 10000)
        self.assertEqual(self.client.get("/api/paper-trading/accounts").json(), [account])
        self.assertEqual(
            self.client.get(f"/api/paper-trading/accounts/{account['id']}").json()["account"],
            account,
        )
        response = self.client.post(
            f"/api/paper-trading/accounts/{account['id']}/orders",
            json={
                "client_order_id": "paper-1",
                "symbol": "SPY",
                "side": "buy",
                "quantity": 1.0,
                "signal_session": "2025-01-02",
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "missing_exact_signal_bar")
        duplicate = self.client.post(
            f"/api/paper-trading/accounts/{account['id']}/orders",
            json={
                "client_order_id": "paper-1",
                "symbol": "SPY",
                "side": "buy",
                "quantity": 1.0,
                "signal_session": "2025-01-02",
            },
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["detail"], "missing_exact_signal_bar")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            intent = session.scalar(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_account_id == account["id"],
                    BrokerOrderIntent.client_order_id == "paper-1",
                )
            )
            self.assertEqual(
                (intent.status, intent.snapshot["rejection_reason"]),
                ("rejected", "missing_exact_signal_bar"),
            )

    def test_local_paper_order_rejects_provider_bars_without_all_local_scopes(self):
        reviews = {
            "personal": _versioned_rights_review(
                json.loads(TIINGO_REVIEW), personal_research_allowed=False
            ),
            "source_retention": _versioned_rights_review(
                {
                    **json.loads(TIINGO_REVIEW),
                    "local_retention_allowed": False,
                }
            ),
            "derived": _versioned_rights_review(
                json.loads(TIINGO_REVIEW), derived_artifacts_allowed=False
            ),
            "local_visualization": _versioned_rights_review(
                json.loads(TIINGO_REVIEW), local_visualization_allowed=False
            ),
        }
        symbols = {
            "personal": "PERS",
            "source_retention": "SRCE",
            "derived": "DERI",
            "local_visualization": "VISI",
        }
        bars = tuple(
            _reviewed_tiingo_bar(
                symbol,
                date(2025, 1, 2),
                review=reviews[scope],
            )
            for scope, symbol in symbols.items()
        )
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            store.put(bars)
        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 10000}
        ).json()

        for scope, symbol in symbols.items():
            with self.subTest(scope=scope):
                response = self.client.post(
                    f"/api/paper-trading/accounts/{account['id']}/orders",
                    json={
                        "client_order_id": f"denied-{scope}",
                        "symbol": symbol,
                        "side": "buy",
                        "quantity": 1.0,
                        "signal_session": "2025-01-02",
                    },
                )
                self.assertEqual(response.status_code, 403, response.text)
                self.assertNotIn("close", response.text)

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            self.assertEqual(_paper_orders(session, account["id"]), [])

    def test_baseline_supervised_session_checks_market_rights_before_features(self):
        signal_session = next(
            day
            for day in xnys_sessions(date(2025, 1, 1), date(2025, 2, 1))
            if main.weekly_rebalance_sessions(day, day) == (day,)
        )
        feature_sessions = (
            *xnys_sessions(
                previous_xnys_session(signal_session) - timedelta(days=365),
                signal_session - timedelta(days=1),
            )[-200:],
            signal_session,
        )
        config = {
            "eligibility_source": "fixture",
            "eligible_symbols_by_session": {day.isoformat(): [] for day in feature_sessions},
            "allocation_method": "equal_weight",
        }
        bar = DailyOHLCV(
            "SPY", signal_session, 10, 12, 9, 11, 100, "Tiingo", "legacy",
            data_origin="provider_api",
        )
        settings = Settings(Path(self.temp_dir.name))
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            store.put((bar,))

        class FakeSession:
            def get(self, _model, account_id):
                return SimpleNamespace(id=account_id)

        supervised = SimpleNamespace(
            account_id="baseline-account",
            strategy_config=config,
            model_registration=None,
        )
        with (
            patch("app.main._paper_orders", return_value=[]),
            patch("app.main.build_point_in_time_features") as build_features,
            self.assertRaisesRegex(
                ValueError, "paper input market data rights are not affirmative"
            ),
        ):
            main._build_supervised_session_orders(
                FakeSession(), supervised, signal_session, settings
            )
        build_features.assert_not_called()

    def test_paper_risk_rejection_is_persisted_and_idempotent(self):
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 100, 100, 100, 100, 10000,
            corporate_actions_status="verified",
        )
        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 10000}
        ).json()
        payload = {
            "client_order_id": "over-cap",
            "symbol": "AAA",
            "side": "buy",
            "quantity": 21.0,
            "signal_session": "2025-01-02",
        }
        with patch("app.main._paper_market_bars", return_value=(signal,)):
            first = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=payload
            )
            second = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=payload
            )
        self.assertEqual((first.status_code, second.status_code), (409, 409))
        self.assertEqual(first.json()["detail"], "symbol_exposure_limit")
        self.assertEqual(second.json()["detail"], "symbol_exposure_limit")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            intent = session.scalar(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_account_id == account["id"],
                    BrokerOrderIntent.client_order_id == payload["client_order_id"],
                )
            )
            self.assertEqual(
                (intent.status, intent.snapshot["rejection_reason"]),
                ("rejected", "symbol_exposure_limit"),
            )
        sell_payload = {
            "client_order_id": "would-short",
            "symbol": "AAA",
            "side": "sell",
            "quantity": 1.0,
            "signal_session": "2025-01-02",
        }
        with patch("app.main._paper_market_bars", return_value=(signal,)):
            short = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=sell_payload
            )
        self.assertEqual(short.status_code, 409)
        self.assertEqual(short.json()["detail"], "sell_exceeds_position")
        with Session(engine) as session:
            short_intent = session.scalar(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_account_id == account["id"],
                    BrokerOrderIntent.client_order_id == sell_payload["client_order_id"],
                )
            )
            self.assertEqual(
                (short_intent.status, short_intent.snapshot["rejection_reason"]),
                ("rejected", "sell_exceeds_position"),
            )

    def test_paper_trading_stop_prevents_processing_and_can_clear(self):
        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 10000}
        ).json()
        stopped = self.client.post(f"/api/paper-trading/accounts/{account['id']}/emergency-stop")
        self.assertEqual(stopped.status_code, 200)
        self.assertTrue(
            self.client.get(f"/api/paper-trading/accounts/{account['id']}").json()["emergency_stop"]
        )
        self.assertEqual(
            self.client.post(f"/api/paper-trading/accounts/{account['id']}/process").status_code,
            409,
        )
        rejected_order = self.client.post(
            f"/api/paper-trading/accounts/{account['id']}/orders",
            json={
                "client_order_id": "stopped-paper-order",
                "symbol": "AAPL",
                "side": "buy",
                "quantity": 1,
                "signal_session": "2024-01-02",
            },
        )
        self.assertEqual(rejected_order.status_code, 409)
        self.assertEqual(rejected_order.json()["detail"], "emergency_stop")
        history = self.client.get(f"/api/paper-trading/accounts/{account['id']}").json()
        self.assertEqual(
            [order["status"] for order in history["orders"]],
            ["rejected"],
        )
        cleared = self.client.delete(f"/api/paper-trading/accounts/{account['id']}/emergency-stop")
        self.assertEqual(cleared.status_code, 200)
        self.assertFalse(
            self.client.get(f"/api/paper-trading/accounts/{account['id']}").json()["emergency_stop"]
        )

    def test_paper_orders_are_idempotent_and_open_gap_buys_scale_proportionally(self):
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 10, 10, 10, 10, 10000,
            corporate_actions_status="verified",
        )
        execution = DailyOHLCV(
            "AAA", date(2025, 1, 3), 80, 80, 80, 80, 10000,
            corporate_actions_status="verified",
        )
        signal_b = DailyOHLCV(
            "BBB", date(2025, 1, 2), 10, 10, 10, 10, 10000,
            corporate_actions_status="verified",
        )
        execution_b = DailyOHLCV(
            "BBB", date(2025, 1, 3), 80, 80, 80, 80, 10000,
            corporate_actions_status="verified",
        )
        fixture = {
            ("AAA", signal.session): signal,
            ("AAA", execution.session): execution,
            ("BBB", signal_b.session): signal_b,
            ("BBB", execution_b.session): execution_b,
        }

        def bars(symbol, start, end):
            return tuple(
                bar
                for (ticker, day), bar in fixture.items()
                if ticker == symbol and start <= day <= end
            )

        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        with patch("app.main._paper_market_bars", side_effect=bars):
            orders = [
                {
                    "client_order_id": symbol,
                    "symbol": symbol,
                    "side": "buy",
                    "quantity": 10.0,
                    "signal_session": "2025-01-02",
                }
                for symbol in ("AAA", "BBB")
            ]
            first = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=orders[0]
            )
            again = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=orders[0]
            )
            second = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=orders[1]
            )
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json(), again.json())
            self.assertEqual(second.status_code, 200)
            result = self.client.post(f"/api/paper-trading/accounts/{account['id']}/process")
        self.assertEqual(result.status_code, 200)
        fills = {order["symbol"]: order for order in result.json()["orders"]}
        self.assertEqual(fills["AAA"]["status"], "canceled")
        self.assertEqual(fills["BBB"]["status"], "canceled")
        self.assertAlmostEqual(fills["AAA"]["filled_quantity"], 6.25)
        self.assertAlmostEqual(fills["BBB"]["filled_quantity"], 6.25)
        self.assertAlmostEqual(result.json()["account"]["cash_usd"], 0)

    def test_local_paper_rejects_unverified_execution_bar_without_persisting_fill(self):
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 10, 10, 10, 10, 10000,
            corporate_actions_status="verified",
        )
        execution = DailyOHLCV("AAA", date(2025, 1, 3), 10, 10, 10, 10, 10000)
        fixture = {signal.session: signal, execution.session: execution}

        def bars(symbol, start, end):
            return tuple(
                bar for day, bar in fixture.items()
                if symbol == "AAA" and start <= day <= end
            )

        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        payload = {
            "client_order_id": "unverified-execution",
            "symbol": "AAA",
            "side": "buy",
            "quantity": 1.0,
            "signal_session": signal.session.isoformat(),
        }
        with patch("app.main._paper_market_bars", side_effect=bars):
            accepted = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders", json=payload
            )
            self.assertEqual(accepted.status_code, 200, accepted.text)
            rejected = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/process"
            )
            self.assertEqual(
                (rejected.status_code, rejected.json()["detail"]),
                (409, "unverified_corporate_actions"),
            )
            unchanged = self.client.get(
                f"/api/paper-trading/accounts/{account['id']}"
            ).json()
            self.assertEqual(unchanged["account"]["cash_usd"], 1000)
            self.assertEqual(unchanged["account"]["positions"], [])
            self.assertEqual(unchanged["orders"][0]["status"], "accepted")

            fixture[execution.session] = DailyOHLCV(
                "AAA", execution.session, 10, 10, 10, 10, 10000,
                corporate_actions_status="verified",
            )
            completed = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/process"
            )

        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertEqual(completed.json()["orders"][0]["status"], "filled")
        self.assertEqual(completed.json()["account"]["positions"][0]["quantity"], 1)

    def test_local_paper_replay_rejects_unverified_held_position_bar(self):
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 10, 10, 10, 10, 10000,
            corporate_actions_status="verified",
        )
        execution = DailyOHLCV(
            "AAA", date(2025, 1, 3), 10, 10, 10, 10, 10000,
            corporate_actions_status="verified",
        )
        held = DailyOHLCV("AAA", date(2025, 1, 6), 10, 10, 10, 10, 10000)
        fixture = {bar.session: bar for bar in (signal, execution, held)}

        def bars(symbol, start, end):
            return tuple(
                bar for day, bar in fixture.items()
                if symbol == "AAA" and start <= day <= end
            )

        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        with patch("app.main._paper_market_bars", side_effect=bars):
            accepted = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders",
                json={
                    "client_order_id": "held-unverified-action",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": signal.session.isoformat(),
                },
            )
            self.assertEqual(accepted.status_code, 200, accepted.text)
            with patch("app.main._paper_session_cutoff", return_value=execution.session):
                filled = self.client.post(
                    f"/api/paper-trading/accounts/{account['id']}/process"
                )
            self.assertEqual(filled.status_code, 200, filled.text)

            with patch("app.main._paper_session_cutoff", return_value=held.session):
                detail = self.client.get(
                    f"/api/paper-trading/accounts/{account['id']}"
                )
        self.assertEqual((detail.status_code, detail.json()["detail"]),
                         (409, "paper_ledger_data_unavailable"))
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            order = session.scalar(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_mode == "local_simulated",
                    BrokerOrderIntent.broker_account_id == account["id"],
                    BrokerOrderIntent.client_order_id == "held-unverified-action",
                )
            )
            self.assertEqual(order.snapshot["status"], "filled")

    def test_paper_buy_scaling_keeps_sequential_cash_nonnegative(self):
        signal_session = date(2025, 1, 2)
        execution_session = date(2025, 1, 3)
        opens = {"AAA": 636.8513677121638, "BBB": 86.96664131253505}
        fixture = {
            (symbol, day): DailyOHLCV(
                symbol, day, open_price, open_price, open_price, open_price, 10000,
                corporate_actions_status="verified",
            )
            for symbol, execution_open in opens.items()
            for day, open_price in (
                (signal_session, 10.0),
                (execution_session, execution_open),
            )
        }

        def bars(symbol, start, end):
            return tuple(
                bar
                for (ticker, day), bar in fixture.items()
                if ticker == symbol and start <= day <= end
            )

        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 102.85344467210284}
        ).json()
        with patch("app.main._paper_market_bars", side_effect=bars):
            for symbol in opens:
                accepted = self.client.post(
                    f"/api/paper-trading/accounts/{account['id']}/orders",
                    json={
                        "client_order_id": symbol,
                        "symbol": symbol,
                        "side": "buy",
                        "quantity": 1.0,
                        "signal_session": signal_session.isoformat(),
                    },
                )
                self.assertEqual(accepted.status_code, 200)
            result = self.client.post(f"/api/paper-trading/accounts/{account['id']}/process")

        self.assertEqual(result.status_code, 200)
        self.assertGreaterEqual(result.json()["account"]["cash_usd"], 0)

    def test_paper_volume_cap_is_aggregated_and_missing_execution_bar_can_retry(self):
        signal = DailyOHLCV(
            "AAA", date(2025, 1, 2), 10, 10, 10, 10, 10000,
            corporate_actions_status="verified",
        )
        execution = DailyOHLCV(
            "AAA", date(2025, 1, 3), 10, 10, 10, 10, 1000,
            corporate_actions_status="verified",
        )
        fixture = {signal.session: signal, execution.session: execution}

        def bars(symbol, start, end):
            return tuple(
                bar for day, bar in fixture.items() if symbol == "AAA" and start <= day <= end
            )

        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        payloads = [
            {
                "client_order_id": order_id,
                "symbol": "AAA",
                "side": "buy",
                "quantity": 10.0,
                "signal_session": "2025-01-02",
            }
            for order_id in ("a", "b")
        ]
        with patch("app.main._paper_market_bars", side_effect=bars):
            for payload in payloads:
                self.assertEqual(
                    self.client.post(
                        f"/api/paper-trading/accounts/{account['id']}/orders", json=payload
                    ).status_code,
                    200,
                )
            result = self.client.post(f"/api/paper-trading/accounts/{account['id']}/process")
        orders = result.json()["orders"]
        self.assertLessEqual(sum(order["filled_quantity"] for order in orders), 10)

        retry_account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        retry_bars = {signal.session: signal}
        with patch(
            "app.main._paper_market_bars",
            side_effect=lambda symbol, start, end: tuple(
                bar for day, bar in retry_bars.items() if symbol == "AAA" and start <= day <= end
            ),
        ):
            accepted = self.client.post(
                f"/api/paper-trading/accounts/{retry_account['id']}/orders", json=payloads[0]
            )
            self.assertEqual(accepted.status_code, 200)
            failed = self.client.post(f"/api/paper-trading/accounts/{retry_account['id']}/process")
            self.assertEqual(failed.status_code, 409)
            self.assertEqual(
                self.client.get(f"/api/paper-trading/accounts/{retry_account['id']}").json()[
                    "orders"
                ][0]["status"],
                "accepted",
            )
            retry_bars[execution.session] = execution
            succeeded = self.client.post(
                f"/api/paper-trading/accounts/{retry_account['id']}/process"
            )
        self.assertEqual(succeeded.status_code, 200)
        self.assertEqual(succeeded.json()["orders"][0]["filled_quantity"], 10)

    def test_paper_held_actions_replay_before_fill_and_cancel_stop_reconcile_clear(self):
        bars_by_symbol = {
            "AAA": [
                DailyOHLCV(
                    "AAA", date(2025, 1, 2), 10, 10, 10, 10, 10000,
                    corporate_actions_status="verified",
                ),
                DailyOHLCV(
                    "AAA", date(2025, 1, 3), 10, 10, 10, 10, 10000,
                    corporate_actions_status="verified",
                ),
                DailyOHLCV(
                    "AAA", date(2025, 1, 6), 5, 5, 5, 5, 10000, dividend_cash=1, split_factor=2,
                    corporate_actions_status="verified",
                ),
            ],
            "BBB": [
                DailyOHLCV(
                    "BBB", date(2025, 1, 3), 10, 10, 10, 10, 10000,
                    corporate_actions_status="verified",
                ),
                DailyOHLCV(
                    "BBB", date(2025, 1, 6), 10, 10, 10, 10, 10000,
                    corporate_actions_status="verified",
                ),
            ],
        }

        def bars(symbol, start, end):
            return tuple(
                bar for bar in bars_by_symbol.get(symbol, ()) if start <= bar.session <= end
            )

        account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        with patch("app.main._paper_market_bars", side_effect=bars):
            first = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders",
                json={
                    "client_order_id": "first",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 2.0,
                    "signal_session": "2025-01-02",
                },
            )
            self.assertEqual(first.status_code, 200)
            self.assertEqual(
                self.client.post(
                    f"/api/paper-trading/accounts/{account['id']}/process"
                ).status_code,
                200,
            )
            second = self.client.post(
                f"/api/paper-trading/accounts/{account['id']}/orders",
                json={
                    "client_order_id": "second",
                    "symbol": "BBB",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": "2025-01-03",
                },
            )
            self.assertEqual(second.status_code, 200)
            self.assertEqual(
                self.client.post(
                    f"/api/paper-trading/accounts/{account['id']}/process"
                ).status_code,
                200,
            )
            detail = self.client.get(f"/api/paper-trading/accounts/{account['id']}").json()
        self.assertEqual(detail["data_session"], "2025-01-06")
        self.assertEqual(detail["data_status"], "available")
        self.assertEqual(
            {p["symbol"]: p["quantity"] for p in detail["account"]["positions"]},
            {"AAA": 4, "BBB": 1},
        )
        self.assertAlmostEqual(detail["account"]["cash_usd"], 974)
        self.assertGreaterEqual(detail["account"]["cash_usd"], 0)
        self.assertTrue(
            all(position["quantity"] >= 0 for position in detail["account"]["positions"])
        )
        self.assertTrue(detail["equity_curve"])
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with patch("app.main._paper_market_bars", side_effect=bars), Session(engine) as session:
            persisted = session.get(SimulatedAccount, account["id"])
            ledger, _, _ = _paper_ledger(persisted, _paper_orders(session, account["id"]))
            self.assertEqual(ledger.positions, {"AAA": 4, "BBB": 1})
            self.assertAlmostEqual(ledger.cash, 974)
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()
        with patch("app.main._paper_market_bars", side_effect=bars):
            after_restart = self.client.get(f"/api/paper-trading/accounts/{account['id']}").json()
        self.assertAlmostEqual(after_restart["account"]["cash_usd"], 974)
        self.assertEqual(
            {p["symbol"]: p["quantity"] for p in after_restart["account"]["positions"]},
            {"AAA": 4, "BBB": 1},
        )

        cancel_account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 1000}
        ).json()
        with patch("app.main._paper_market_bars", side_effect=bars):
            order = self.client.post(
                f"/api/paper-trading/accounts/{cancel_account['id']}/orders",
                json={
                    "client_order_id": "cancel-me",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": "2025-01-02",
                },
            )
            self.assertEqual(order.status_code, 200)
            canceled = self.client.post(
                f"/api/paper-trading/accounts/{cancel_account['id']}/orders/cancel-me/cancel"
            )
            self.assertEqual(canceled.json()["status"], "canceled")
            self.assertEqual(
                self.client.post(
                    f"/api/paper-trading/accounts/{cancel_account['id']}/reconcile"
                ).status_code,
                200,
            )
            active = self.client.post(
                f"/api/paper-trading/accounts/{cancel_account['id']}/orders",
                json={
                    "client_order_id": "stop-me",
                    "symbol": "AAA",
                    "side": "buy",
                    "quantity": 1.0,
                    "signal_session": "2025-01-02",
                },
            )
            self.assertEqual(active.status_code, 200)
            self.assertEqual(
                self.client.post(
                    f"/api/paper-trading/accounts/{cancel_account['id']}/emergency-stop"
                ).status_code,
                200,
            )
            self.assertEqual(
                next(
                    order
                    for order in self.client.get(
                        f"/api/paper-trading/accounts/{cancel_account['id']}"
                    ).json()["orders"]
                    if order["client_order_id"] == "stop-me"
                )["status"],
                "canceled",
            )
            self.assertEqual(
                self.client.post(
                    f"/api/paper-trading/accounts/{cancel_account['id']}/process"
                ).status_code,
                409,
            )
            self.assertEqual(
                self.client.delete(
                    f"/api/paper-trading/accounts/{cancel_account['id']}/emergency-stop"
                ).status_code,
                200,
            )

    def test_local_simulated_accounts_persist_and_start_with_cash(self):
        first = self.client.post("/api/accounts", json={"initial_cash_usd": 12500.5})
        second = self.client.post("/api/accounts", json={"initial_cash_usd": 25000})
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        account = first.json()
        self.assertEqual(account["mode"], "local_simulated")
        self.assertEqual(account["currency"], "USD")
        self.assertEqual(account["cash_usd"], 12500.5)
        self.assertEqual(account["equity_usd"], 12500.5)
        self.assertEqual(account["positions"], [])
        self.assertNotEqual(account["id"], second.json()["id"])
        self.assertEqual(
            {item["id"] for item in self.client.get("/api/accounts").json()},
            {account["id"], second.json()["id"]},
        )
        self.assertEqual(self.client.get(f"/api/accounts/{account['id']}").json(), account)
        self.assertEqual(self.client.get("/api/accounts/missing").status_code, 404)
        for invalid_cash in (0, -1, True):
            self.assertEqual(
                self.client.post(
                    "/api/accounts", json={"initial_cash_usd": invalid_cash}
                ).status_code,
                422,
            )
        for invalid_cash in (float("nan"), float("inf")):
            with self.assertRaises(ValidationError):
                SimulatedAccountCreate(initial_cash_usd=invalid_cash)

        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()
        self.assertEqual(self.client.get(f"/api/accounts/{account['id']}").json(), account)

    def test_idempotent_order_intent_duplicate_conflict_and_restart_durability(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="intent-1",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            first = submit_idempotent_order(
                session, broker, "account-1", request, _risk_context(request)
            )
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()
        with Session(engine) as session:
            second = submit_idempotent_order(session, broker, "account-1", request, None)
        self.assertEqual(first, second)
        self.assertEqual(broker.submits, 1)
        self.assertEqual(broker.lookups, 0)

        changed = request.model_copy(update={"quantity": 3})
        with Session(engine) as session:
            with self.assertRaises(OrderIntentConflict):
                submit_idempotent_order(
                    session, broker, "account-1", changed, _risk_context(changed)
                )
        with Session(engine) as session:
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(intent.status, "submitted")
            self.assertEqual(intent.broker_mode, "alpaca_paper")
            self.assertNotIn("key", json.dumps(intent.request))

        other_mode_broker = FakeBroker(ExecutionMode.LOCAL_SIMULATED)
        with Session(engine) as session:
            local_snapshot = submit_idempotent_order(
                session,
                other_mode_broker,
                "account-1",
                request,
                _risk_context(request, mode=ExecutionMode.LOCAL_SIMULATED),
            )
        self.assertEqual(other_mode_broker.submits, 1)
        self.assertEqual(local_snapshot.mode, ExecutionMode.LOCAL_SIMULATED)

    def test_idempotent_order_rejects_invalid_broker_account_id(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="intent-invalid-account",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        for account_id in ("", " padded", "padded ", "a" * 129):
            with Session(engine) as session, self.subTest(account_id=account_id):
                with self.assertRaises(ValueError):
                    submit_idempotent_order(
                        session, broker, account_id, request, _risk_context(request)
                    )
        self.assertEqual(broker.submits, 0)

    def test_risk_rejection_is_persisted_and_never_submitted(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="intent-risk-rejected",
            symbol="AAPL",
            side="buy",
            quantity=300,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        risk = _risk_context(request)
        with Session(engine) as session:
            rejected = submit_idempotent_order(session, broker, "account-1", request, risk)
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(rejected.rejection_reason, "symbol_exposure_limit")
        self.assertIsNone(rejected.broker_order_id)
        self.assertEqual(broker.submits, 0)

        with Session(engine) as session:
            duplicate = submit_idempotent_order(session, broker, "account-1", request, None)
        self.assertEqual(duplicate, rejected)
        self.assertEqual(broker.submits, 0)

        changed = request.model_copy(update={"quantity": 2})
        with Session(engine) as session, self.assertRaises(OrderIntentConflict):
            submit_idempotent_order(session, broker, "account-1", changed, _risk_context(changed))

    def test_missing_and_mismatched_risk_contexts_are_durable_rejections(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        broker = FakeBroker()
        for request_id, risk, expected_reason in (
            ("missing-context", None, "missing_risk_context"),
            (
                "mismatched-context",
                _risk_context(
                    MarketOrderRequest(
                        client_order_id="mismatched-context",
                        symbol="AAPL",
                        side="buy",
                        quantity=2,
                        signal_session=date(2024, 4, 1),
                    ),
                    account_id="another-account",
                ),
                "risk_context_mismatch",
            ),
        ):
            request = MarketOrderRequest(
                client_order_id=request_id,
                symbol="AAPL",
                side="buy",
                quantity=2,
                signal_session=date(2024, 4, 1),
            )
            with Session(engine) as session:
                rejected = (
                    submit_idempotent_order(session, broker, "account-1", request)
                    if risk is None
                    else submit_idempotent_order(session, broker, "account-1", request, risk)
                )
            self.assertEqual(rejected.rejection_reason, expected_reason)
        self.assertEqual(broker.submits, 0)

    def test_unknown_submission_never_resubmits_and_lookup_recovers(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="intent-unknown",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        broker.raise_submit = True
        with Session(engine) as session:
            with self.assertRaises(OrderOutcomeUnknown):
                submit_idempotent_order(
                    session, broker, "account-1", request, _risk_context(request)
                )
        self.assertEqual(broker.submits, 1)
        with Session(engine) as session:
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(intent.status, "unknown")

        broker.snapshot = _order_snapshot(request)
        with Session(engine) as session:
            recovered = submit_idempotent_order(
                session, broker, "account-1", request, _risk_context(request)
            )
        self.assertEqual(recovered, broker.snapshot)
        self.assertEqual(broker.submits, 1)
        self.assertEqual(broker.lookups, 2)

    def test_unknown_intent_is_not_looked_up_while_emergency_stop_is_active(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="intent-unknown-stopped",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        broker.raise_submit = True
        with Session(engine) as session:
            with self.assertRaises(OrderOutcomeUnknown):
                submit_idempotent_order(
                    session, broker, "account-1", request, _risk_context(request)
                )
            emergency_stop(session, broker, "account-1")
            lookups = broker.lookups
            with self.assertRaisesRegex(OrderOutcomeUnknown, "emergency stop"):
                submit_idempotent_order(
                    session, broker, "account-1", request, _risk_context(request)
                )
        self.assertEqual(broker.lookups, lookups)
        self.assertEqual(broker.submits, 1)

    def test_emergency_stop_persists_blocks_fresh_orders_and_replays_results(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        broker = FakeBroker()
        first = MarketOrderRequest(
            client_order_id="stop-fresh",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        active = _order_snapshot(first)
        broker.orders = [active]
        with Session(engine) as session:
            result = emergency_stop(session, broker, "account-1")
            rejected = submit_idempotent_order(
                session, broker, "account-1", first, _risk_context(first)
            )
        self.assertEqual(result["canceled_order_ids"], ["remote-1"])
        self.assertEqual(result["failures"], [])
        self.assertEqual(broker.cancel_calls, ["stop-fresh"])
        self.assertEqual(
            (rejected.status, rejected.rejection_reason), ("rejected", "emergency_stop")
        )
        self.assertEqual(broker.submits, 0)
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()
        with Session(engine) as session:
            replay = submit_idempotent_order(session, broker, "account-1", first, None)
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))
        self.assertEqual(replay, rejected)
        self.assertEqual(broker.submits, 0)

    def test_rejected_alpaca_order_still_prevents_clearing_emergency_stop(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        broker = FakeBroker()
        request = MarketOrderRequest(
            client_order_id="alpaca-rejected-stop-clear",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        with Session(engine) as session:
            emergency_stop(session, broker, "account-1")
            rejected = submit_idempotent_order(
                session, broker, "account-1", request, _risk_context(request)
            )
            self.assertEqual(rejected.rejection_reason, "emergency_stop")
            broker.orders = [rejected]
            with self.assertRaisesRegex(ValueError, "order discrepancies"):
                clear_emergency_stop(session, broker, "account-1")
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))

    def test_emergency_stop_reports_sanitized_cancel_failures(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="stop-failure",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        broker.orders = [_order_snapshot(request)]
        broker.cancel_error = True
        with Session(engine) as session:
            result = emergency_stop(session, broker, "account-1")
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))
        self.assertEqual(result["failures"], [{"order_id": "remote-1", "code": "cancel_failed"}])
        self.assertNotIn("provider", json.dumps(result))

    def test_emergency_stop_latches_before_account_validation(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        broker = FakeBroker()
        with patch.object(broker, "get_account", side_effect=RuntimeError("provider detail")):
            with Session(engine) as session:
                result = emergency_stop(session, broker, "account-1")
                self.assertIsNotNone(
                    session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1"))
                )
        self.assertEqual(
            result["failures"], [{"order_id": "*", "code": "account_validation_failed"}]
        )
        self.assertNotIn("provider detail", json.dumps(result))

    def test_reconciliation_updates_matched_order_and_clear_requires_safe_state(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="reconcile-match",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        filled = _order_snapshot(request).model_copy(
            update={
                "status": "filled",
                "filled_quantity": 2,
                "average_fill_price_usd": 100,
            }
        )
        broker.orders = [filled]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(OrderSnapshot.model_validate(intent.snapshot), filled)
            emergency_stop(session, broker, "account-1")
            clear_emergency_stop(session, broker, "account-1")
            self.assertIsNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))
        self.assertEqual(result["updated_order_ids"], [request.client_order_id])
        self.assertEqual(result["discrepancies"], [])

    def test_reconciliation_rejects_fill_quantity_regression_and_preserves_snapshot(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="reconcile-fill-regression",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        partial = _order_snapshot(request).model_copy(
            update={
                "status": "partially_filled",
                "filled_quantity": 1,
                "average_fill_price_usd": 100,
            }
        )
        broker.orders = [partial]
        with Session(engine) as session:
            first = reconcile_broker_orders(session, broker, "account-1")
            self.assertEqual(first["discrepancies"], [])

        regressed = partial.model_copy(
            update={"filled_quantity": 0.5, "average_fill_price_usd": 99}
        )
        broker.orders = [regressed]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(result["discrepancies"], ["remote_order_mismatch"])
            self.assertEqual(OrderSnapshot.model_validate(intent.snapshot), partial)
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))

    def test_reconciliation_rejects_fill_price_rewrite_without_new_fills(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="reconcile-fill-price-rewrite",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        partial = _order_snapshot(request).model_copy(
            update={
                "status": "partially_filled",
                "filled_quantity": 1,
                "average_fill_price_usd": 100,
            }
        )
        broker.orders = [partial]
        with Session(engine) as session:
            reconcile_broker_orders(session, broker, "account-1")

        rewritten = partial.model_copy(update={"average_fill_price_usd": 101})
        broker.orders = [rewritten]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(result["discrepancies"], ["remote_order_mismatch"])
            self.assertEqual(OrderSnapshot.model_validate(intent.snapshot), partial)

    def test_reconciliation_rejects_terminal_order_mutation_and_stop_cannot_clear(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="reconcile-terminal-mutation",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        filled = _order_snapshot(request).model_copy(
            update={
                "status": "filled",
                "filled_quantity": 2,
                "average_fill_price_usd": 100,
            }
        )
        broker.orders = [filled]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            self.assertEqual(result["discrepancies"], [])

        regressed = filled.model_copy(
            update={
                "status": "canceled",
                "filled_quantity": 1,
            }
        )
        broker.orders = [regressed]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(result["discrepancies"], ["remote_order_mismatch"])
            self.assertEqual(OrderSnapshot.model_validate(intent.snapshot), filled)
            with self.assertRaisesRegex(ValueError, "order discrepancies"):
                clear_emergency_stop(session, broker, "account-1")
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))

    def test_reconciliation_rejects_additional_fills_after_terminal_cancel(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="reconcile-terminal-cancel-fill",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        canceled = _order_snapshot(request).model_copy(
            update={
                "status": "canceled",
                "filled_quantity": 1,
                "average_fill_price_usd": 100,
            }
        )
        broker.orders = [canceled]
        with Session(engine) as session:
            first = reconcile_broker_orders(session, broker, "account-1")
            self.assertEqual(first["discrepancies"], [])

        changed_terminal = canceled.model_copy(
            update={"filled_quantity": 1.5, "average_fill_price_usd": 101}
        )
        broker.orders = [changed_terminal]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            intent = session.scalar(select(BrokerOrderIntent))
            self.assertEqual(result["discrepancies"], ["remote_order_mismatch"])
            self.assertEqual(OrderSnapshot.model_validate(intent.snapshot), canceled)
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))

    def test_emergency_stop_rejects_cancel_response_with_fill_regression(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="stop-cancel-fill-regression",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        partial = _order_snapshot(request).model_copy(
            update={
                "status": "partially_filled",
                "filled_quantity": 1,
                "average_fill_price_usd": 100,
            }
        )
        broker.orders = [partial]
        canceled_with_regressed_fill = partial.model_copy(
            update={
                "status": "canceled",
                "filled_quantity": 0,
                "average_fill_price_usd": None,
            }
        )
        with (
            Session(engine) as session,
            patch.object(broker, "cancel_order", return_value=canceled_with_regressed_fill),
        ):
            result = emergency_stop(session, broker, "account-1")
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))
        self.assertEqual(
            result["failures"],
            [{"order_id": "remote-1", "code": "cancel_response_mismatch"}],
        )

    def test_emergency_stop_reports_fill_race_without_calling_it_a_cancel_mismatch(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="stop-cancel-fill-race",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        accepted = _order_snapshot(request)
        broker.orders = [accepted]
        filled = accepted.model_copy(
            update={
                "status": "filled",
                "filled_quantity": 2,
                "average_fill_price_usd": 100,
            }
        )
        with (
            Session(engine) as session,
            patch.object(broker, "cancel_order", return_value=filled),
        ):
            result = emergency_stop(session, broker, "account-1")
        self.assertEqual(result["canceled_order_ids"], [])
        self.assertEqual(
            result["failures"],
            [{"order_id": "remote-1", "code": "cancel_not_confirmed"}],
        )

    def test_reconciliation_stops_on_untracked_mismatched_duplicate_and_missing_orders(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        broker = FakeBroker()
        request = MarketOrderRequest(
            client_order_id="reconcile-risk",
            symbol="AAPL",
            side="buy",
            quantity=300,
            signal_session=date(2024, 4, 1),
        )
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
        remote = _order_snapshot(request)
        broker.orders = [remote]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
            self.assertIn("remote_order_mismatch", result["discrepancies"])
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))
        broker.orders = [remote, remote]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
        self.assertIn("duplicate_remote_orders", result["discrepancies"])

        broker.orders = [remote.model_copy(update={"client_order_id": "untracked"})]
        with Session(engine) as session:
            result = reconcile_broker_orders(session, broker, "account-1")
        self.assertIn("untracked_active_order", result["discrepancies"])

    def test_reconciliation_missing_remote_local_active_order_stops_and_clear_refuses(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="reconcile-missing",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            submit_idempotent_order(session, broker, "account-1", request, _risk_context(request))
            broker.orders.clear()
            result = reconcile_broker_orders(session, broker, "account-1")
            self.assertIn("local_order_missing_remotely", result["discrepancies"])
            with self.assertRaisesRegex(ValueError, "active or unresolved local orders"):
                clear_emergency_stop(session, broker, "account-1")

    def test_clear_emergency_stop_refuses_duplicate_remote_broker_ids(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        broker = FakeBroker()
        with Session(engine) as session:
            emergency_stop(session, broker, "account-1")
        first = MarketOrderRequest(
            client_order_id="terminal-duplicate-1",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        second = first.model_copy(update={"client_order_id": "terminal-duplicate-2"})
        broker.orders = [
            _order_snapshot(first).model_copy(update={"status": "canceled"}),
            _order_snapshot(second).model_copy(update={"status": "canceled"}),
        ]
        with (
            Session(engine) as session,
            self.assertRaisesRegex(ValueError, "duplicate remote order IDs"),
        ):
            clear_emergency_stop(session, broker, "account-1")

    def test_malformed_rejected_intent_keeps_emergency_stop_latched(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        request = MarketOrderRequest(
            client_order_id="malformed-rejected-intent",
            symbol="AAPL",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )
        broker = FakeBroker()
        with Session(engine) as session:
            session.add(
                BrokerOrderIntent(
                    broker_mode="alpaca_paper",
                    broker_account_id="account-1",
                    client_order_id=request.client_order_id,
                    request=request.model_dump(mode="json"),
                    status="rejected",
                    snapshot=None,
                )
            )
            session.commit()
            result = reconcile_broker_orders(session, broker, "account-1")
            self.assertIn("local_intent_invalid", result["discrepancies"])
            with self.assertRaisesRegex(ValueError, "unresolved local intents"):
                clear_emergency_stop(session, broker, "account-1")
            self.assertIsNotNone(session.get(BrokerEmergencyStop, ("alpaca_paper", "account-1")))

    def test_rejects_unknown_fields_and_blank_name(self):
        self.assertEqual(
            self.client.post("/api/strategies", json={"name": " ", "config": {}}).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/strategies", json={"name": "x", "config": {}, "secret": "x"}
            ).status_code,
            422,
        )

    def test_strategy_config_defaults_to_empty_object(self):
        created = self.client.post("/api/strategies", json={"name": "Baseline"})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["config"], {})

    def test_market_data_read_round_trip_and_validation(self):
        review = _versioned_rights_review(json.loads(TIINGO_REVIEW))
        action = CorporateActionEvent(
            "00000000-0000-0000-0000-000000000001",
            "cash_dividends",
            date(2024, 1, 1),
            date(2024, 1, 2),
            "a" * 64,
        )
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Tiingo",
            "fixture",
            9.5,
            11.5,
            8.5,
            10.5,
            95,
            0.25,
            2,
            corporate_actions_status="snapshot",
            corporate_action_events=(action,),
            rights_review_json=json.dumps(review, sort_keys=True, separators=(",", ":")),
            data_origin="provider_api",
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put((bar,))

        response = self.client.get("/api/market-data/spy?start=2024-01-01&end=2024-01-03")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {
                    "symbol": "SPY",
                    "session": "2024-01-02",
                    "open": 10,
                    "high": 12,
                    "low": 9,
                    "close": 11,
                    "volume": 100,
                    "provider": "Tiingo",
                    "license": "fixture",
                    "data_origin": "provider_api",
                    "adjusted_open": 9.5,
                    "adjusted_high": 11.5,
                    "adjusted_low": 8.5,
                    "adjusted_close": 10.5,
                    "adjusted_volume": 95,
                    "dividend_cash": 0.25,
                    "split_factor": 2,
                    "corporate_actions_status": "snapshot",
                    "corporate_action_events": [
                        {
                            "event_id": "00000000-0000-0000-0000-000000000001",
                            "action_type": "cash_dividends",
                            "process_date": "2024-01-01",
                            "effective_date": "2024-01-02",
                            "record_sha256": "a" * 64,
                        }
                    ],
                    "operator_rights_attestation": review,
                }
            ],
        )
        self.assertEqual(
            self.client.get(
                "/api/market-data/bad%20symbol?start=2024-01-01&end=2024-01-03"
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.get(
                f"/api/market-data/{'x' * 17}?start=2024-01-01&end=2024-01-03"
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.get("/api/market-data/SPY?start=2024-02-01&end=2024-01-01").status_code,
            422,
        )

    def test_market_data_csv_import_persists_labels_and_quality(self):
        review = _versioned_rights_review(json.loads(TIINGO_REVIEW))
        csv_body = (
            "session,symbol,open,high,low,close,volume,adjusted_open,adjusted_high,"
            "adjusted_low,adjusted_close,adjusted_volume,dividend_cash,split_factor\n"
            "2024-01-02,SPY,10,12,9,11,100,9.5,11.5,8.5,10.5,95,0.25,1\n"
            "2024-01-03,SPY,11,13,10,12,110,10.5,12.5,9.5,11.5,105,0,2\n"
        )
        with patch.dict(
            os.environ,
            {"TIINGO_RIGHTS_REVIEW_JSON": json.dumps(review)},
        ):
            response = self.client.post(
                "/api/market-data/spy/import-csv",
                params={
                    "start": "2024-01-02",
                    "end": "2024-01-03",
                    "provider": "Tiingo",
                    "license": "Professional",
                },
                content=csv_body.encode(),
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "symbol": "SPY",
                "start": "2024-01-02",
                "end": "2024-01-03",
                "row_count": 2,
                "provider": "Tiingo",
                "license": "Professional",
            },
        )
        displayed = self.client.get(
            "/api/market-data/SPY?start=2024-01-02&end=2024-01-03"
        )
        self.assertEqual(displayed.status_code, 200, displayed.text)
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            stored = store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3))
        self.assertEqual([bar.session for bar in stored], [date(2024, 1, 2), date(2024, 1, 3)])
        self.assertTrue(all(bar.provider == "Tiingo" for bar in stored))
        self.assertTrue(all(bar.data_origin == "operator_csv" for bar in stored))
        self.assertTrue(all(bar.license == "Professional" for bar in stored))
        self.assertEqual(stored[0].adjusted_close, 10.5)
        self.assertEqual(stored[0].dividend_cash, 0.25)
        self.assertEqual(stored[1].split_factor, 2)
        self.assertTrue(
            all(
                json.loads(bar.rights_review_json) == review
                and bar.data_origin == "operator_csv"
                for bar in stored
            )
        )
        quality = self.client.get(
            "/api/market-data/SPY/quality?start=2024-01-02&end=2024-01-03"
        )
        self.assertEqual(quality.status_code, 200, quality.text)
        quality = quality.json()
        self.assertTrue(quality["valid"])
        self.assertEqual(quality["observed_sessions"], 2)
        imports_dir = Path(self.temp_dir.name) / "imports"
        self.assertEqual(list(imports_dir.glob(".market-data-*.csv")), [])

    def test_market_data_csv_import_validates_before_writing(self):
        csv_body = (
            "session,symbol,open,high,low,close,volume\n"
            "2024-01-02,SPY,10,12,9,11,100\n"
            "2024-01-03,SPY,11,11,10,12,110\n"
        )
        response = self.client.post(
            "/api/market-data/SPY/import-csv",
            params={
                "start": "2024-01-02",
                "end": "2024-01-03",
                "provider": "Fixture",
                "license": "local only",
            },
            content=csv_body.encode(),
            headers={"content-type": "text/csv"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            self.client.get("/api/market-data/SPY?start=2024-01-02&end=2024-01-03").json(),
            [],
        )
        self.assertEqual(
            list((Path(self.temp_dir.name) / "imports").glob(".market-data-*.csv")), []
        )

        review = _versioned_rights_review(json.loads(TIINGO_REVIEW))
        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "TIINGO_RIGHTS_REVIEW_JSON": json.dumps(review),
            },
            clear=True,
        ):
            mismatched_label = self.client.post(
                "/api/market-data/SPY/import-csv",
                params={
                    "start": "2024-01-02",
                    "end": "2024-01-03",
                    "provider": "Tiingo",
                    "license": "Personal data",
                },
                content=csv_body.encode(),
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(mismatched_label.status_code, 422)
        self.assertEqual(
            list((Path(self.temp_dir.name) / "imports").glob(".market-data-*.csv")), []
        )
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            self.assertEqual(store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3)), ())

    def test_market_data_csv_import_reports_safe_line_and_reason(self):
        review = _versioned_rights_review(json.loads(TIINGO_REVIEW))
        private_value = "private-cell-value"
        csv_body = (
            "session,symbol,open,high,low,close,volume\n"
            f"2024-01-02,SPY,10,{private_value},9,11,100\n"
        )
        with patch.dict(
            os.environ,
            {"TIINGO_RIGHTS_REVIEW_JSON": json.dumps(review)},
        ):
            response = self.client.post(
                "/api/market-data/SPY/import-csv",
                params={
                    "start": "2024-01-02",
                    "end": "2024-01-02",
                    "provider": "Tiingo",
                    "license": "Professional",
                },
                content=csv_body.encode(),
                headers={"content-type": "text/csv"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            "invalid daily-bars CSV record ending at line 2: invalid numeric value",
        )
        self.assertNotIn(private_value, response.text)
        self.assertNotIn(self.temp_dir.name, response.text)

    def test_market_data_csv_import_requires_configured_v2_review_and_alpaca_feed(self):
        csv_body = b"session,symbol,open,high,low,close,volume\n2024-01-02,SPY,10,12,9,11,100\n"
        tiingo_params = {
            "start": "2024-01-02",
            "end": "2024-01-02",
            "provider": "Tiingo",
            "license": "Professional",
        }
        legacy_review = json.loads(TIINGO_REVIEW)
        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "TIINGO_RIGHTS_REVIEW_JSON": json.dumps(legacy_review),
            },
            clear=True,
        ):
            legacy = self.client.post(
                "/api/market-data/SPY/import-csv",
                params=tiingo_params,
                content=csv_body,
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(legacy.status_code, 503)
        imports_dir = Path(self.temp_dir.name) / "imports"
        self.assertEqual(list(imports_dir.glob(".market-data-*.csv")), [])
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            self.assertEqual(store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2)), ())

        alpaca_review = _versioned_rights_review(json.loads(ALPACA_REVIEW))
        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": json.dumps(alpaca_review),
            },
            clear=True,
        ):
            missing_feed = self.client.post(
                "/api/market-data/SPY/import-csv",
                params={**tiingo_params, "provider": "Alpaca", "license": "Basic"},
                content=csv_body,
                headers={"content-type": "text/csv"},
            )
            mismatched_feed = self.client.post(
                "/api/market-data/SPY/import-csv",
                params={
                    **tiingo_params,
                    "provider": "Alpaca",
                    "license": "Basic",
                    "feed": "sip",
                },
                content=csv_body,
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(missing_feed.status_code, 422)
        self.assertEqual(mismatched_feed.status_code, 422)
        self.assertEqual(list(imports_dir.glob(".market-data-*.csv")), [])
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            self.assertEqual(store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2)), ())

        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": json.dumps(alpaca_review),
            },
            clear=True,
        ):
            valid_feed = self.client.post(
                "/api/market-data/SPY/import-csv",
                params={
                    **tiingo_params,
                    "provider": "Alpaca",
                    "license": "Basic",
                    "feed": "iex",
                },
                content=csv_body,
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(valid_feed.status_code, 200, valid_feed.text)
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            imported = store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0].provider, "Alpaca")
        self.assertEqual(imported[0].data_origin, "operator_csv")
        self.assertEqual(imported[0].license, _alpaca_provenance_label("iex", "all"))
        self.assertEqual(json.loads(imported[0].rights_review_json), alpaca_review)
        self.assertEqual(list(imports_dir.glob(".market-data-*.csv")), [])

    def test_market_data_csv_import_rejects_conflicting_provenance(self):
        original = DailyOHLCV(
            "SPY", date(2024, 1, 2), 10, 12, 9, 11, 100, "Fixture", "local only"
        )
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            store.put((original,))
        with patch.dict(
            os.environ,
            {
                "TIINGO_RIGHTS_REVIEW_JSON": json.dumps(
                    _versioned_rights_review(json.loads(TIINGO_REVIEW))
                )
            },
        ):
            response = self.client.post(
                "/api/market-data/SPY/import-csv",
                params={
                    "start": "2024-01-02",
                    "end": "2024-01-02",
                    "provider": "Tiingo",
                    "license": "Professional",
                },
                content=b"session,symbol,open,high,low,close,volume\n2024-01-02,SPY,10,12,9,11,100\n",
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(response.status_code, 409)
        withheld = self.client.get(
            "/api/market-data/SPY?start=2024-01-02&end=2024-01-02"
        )
        self.assertEqual(withheld.status_code, 403)
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            preserved = store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))
        self.assertEqual(len(preserved), 1)
        self.assertEqual(preserved[0].provider, "Fixture")
        self.assertEqual(preserved[0].close, 11)
        self.assertEqual(
            list((Path(self.temp_dir.name) / "imports").glob(".market-data-*.csv")), []
        )

    def test_market_data_get_withholds_v2_bars_when_local_visualization_is_denied(self):
        review = _versioned_rights_review(
            json.loads(TIINGO_REVIEW), local_visualization_allowed=False
        )
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Tiingo",
            "fixture",
            rights_review_json=json.dumps(review, sort_keys=True, separators=(",", ":")),
            data_origin="provider_api",
        )
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            store.put((bar,))

        response = self.client.get(
            "/api/market-data/SPY?start=2024-01-02&end=2024-01-02"
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("close", response.text)

    def test_market_data_get_withholds_legacy_alpaca_bars_without_visualization_scope(self):
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Alpaca",
            "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
            rights_review_json=json.dumps(
                json.loads(ALPACA_REVIEW), sort_keys=True, separators=(",", ":")
            ),
            data_origin="provider_api",
        )
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            store.put((bar,))

        response = self.client.get(
            "/api/market-data/SPY?start=2024-01-02&end=2024-01-02"
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(
            response.json(),
            {"detail": "market-data review does not affirm local visualization"},
        )

    def test_fixture_only_v1_bars_stay_out_of_read_and_search_routes(self):
        rows = (
            (
                "FIXTUREA",
                "Alpaca",
                _alpaca_provenance_label("iex", "all"),
                ALPACA_REVIEW,
            ),
            ("FIXTURET", "Tiingo", "fixture", TIINGO_REVIEW),
        )
        bars = []
        for symbol, provider, license_, review_json in rows:
            review = json.loads(review_json)
            for field in (
                "local_retention_allowed",
                "derived_artifacts_allowed",
                "cloud_processing_allowed",
            ):
                review[field] = False
            bars.append(
                DailyOHLCV(
                    symbol,
                    date(2024, 1, 2),
                    10,
                    12,
                    9,
                    11,
                    100,
                    provider,
                    license_,
                    rights_review_json=json.dumps(
                        review, sort_keys=True, separators=(",", ":")
                    ),
                    data_origin="provider_api",
                )
            )
        bars = tuple(bars)
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        for bar in bars:
            with self.subTest(provider=bar.provider):
                history = self.client.get(
                    f"/api/market-data/{bar.symbol}?start=2024-01-02&end=2024-01-02"
                )
                quality = self.client.get(
                    f"/api/market-data/{bar.symbol}/quality?start=2024-01-02&end=2024-01-02"
                )
                self.assertEqual(history.status_code, 403, history.text)
                self.assertEqual(quality.status_code, 403, quality.text)
        self.assertEqual(self.client.get("/api/market-data/search?q=fixture").json(), [])
        with ParquetMarketDataStore(database) as store:
            for bar in bars:
                self.assertEqual(
                    store.get_daily(bar.symbol, date(2024, 1, 2), date(2024, 1, 2)),
                    (bar,),
                )
        engine = main._ensure_database(Settings(Path(self.temp_dir.name)))
        with Session(engine) as session:
            self.assertEqual(session.scalars(select(MarketDataIngestionJob)).all(), [])

    def test_market_data_get_withholds_legacy_unreviewed_and_misprovenanced_bars(self):
        legacy = DailyOHLCV(
            "AAA",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Tiingo",
            "fixture",
            rights_review_json=json.dumps(
                json.loads(TIINGO_REVIEW), sort_keys=True, separators=(",", ":")
            ),
            data_origin="provider_api",
        )
        unreviewed = DailyOHLCV(
            "BBB", date(2024, 1, 2), 10, 12, 9, 11, 100, "Tiingo", "fixture",
            data_origin="provider_api",
        )
        misprovenanced_synthetic = DailyOHLCV(
            "CCC", date(2024, 1, 2), 10, 12, 9, 11, 100, "synthetic", "generated",
            data_origin="provider_api",
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put((legacy, unreviewed, misprovenanced_synthetic))

        for symbol in ("AAA", "BBB", "CCC"):
            with self.subTest(symbol=symbol):
                response = self.client.get(
                    f"/api/market-data/{symbol}?start=2024-01-02&end=2024-01-02"
                )
                self.assertEqual(response.status_code, 403, response.text)
                self.assertNotIn("close", response.text)

        with ParquetMarketDataStore(database) as store:
            preserved = [
                store.get_daily(symbol, date(2024, 1, 2), date(2024, 1, 2))[0]
                for symbol in ("AAA", "BBB", "CCC")
            ]
        self.assertEqual(preserved, [legacy, unreviewed, misprovenanced_synthetic])

    def test_alpaca_bar_feed_label_must_match_attached_review_before_read(self):
        review = _versioned_rights_review(
            json.loads(ALPACA_REVIEW), derived_artifacts_allowed=True
        )
        mismatched = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Alpaca",
            _alpaca_provenance_label("sip", "all"),
            rights_review_json=json.dumps(review, sort_keys=True, separators=(",", ":")),
            data_origin="provider_api",
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put((mismatched,))

        response = self.client.get(
            "/api/market-data/SPY?start=2024-01-02&end=2024-01-02"
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("close", response.text)
        self.assertEqual(self.client.get("/api/market-data/search?q=sp").json(), [])
        with ParquetMarketDataStore(database) as store:
            self.assertEqual(
                store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2)),
                (mismatched,),
            )

    def test_market_data_csv_import_rejects_wrong_type_and_oversize(self):
        params = {
            "start": "2024-01-02",
            "end": "2024-01-02",
            "provider": "Fixture",
            "license": "local only",
        }
        wrong_type = self.client.post(
            "/api/market-data/SPY/import-csv",
            params=params,
            content=b"session,symbol,open,high,low,close,volume\n",
            headers={"content-type": "application/octet-stream"},
        )
        self.assertEqual(wrong_type.status_code, 415)
        with patch.object(main, "_MARKET_DATA_CSV_MAX_BYTES", 8):
            oversize = self.client.post(
                "/api/market-data/SPY/import-csv",
                params=params,
                content=b"x" * 9,
                headers={"content-type": "text/csv"},
            )
        self.assertEqual(oversize.status_code, 413)
        self.assertEqual(
            list((Path(self.temp_dir.name) / "imports").glob(".market-data-*.csv")), []
        )

    def test_market_data_search_returns_only_stored_symbol_coverage(self):
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        denied_review = _versioned_rights_review(
            json.loads(TIINGO_REVIEW), local_visualization_allowed=False
        )
        derived_denied_review = _versioned_rights_review(
            json.loads(TIINGO_REVIEW), derived_artifacts_allowed=False
        )
        bars = (
            _reviewed_tiingo_bar("SPY", date(2024, 1, 2)),
            _reviewed_tiingo_bar("SPY", date(2024, 1, 3)),
            _reviewed_tiingo_bar("SPY", date(2024, 1, 4), review=denied_review),
            _reviewed_tiingo_bar("SPY.A", date(2024, 1, 4)),
            _reviewed_tiingo_bar("SPN", date(2024, 1, 4), review=derived_denied_review),
            DailyOHLCV(
                "SPZ", date(2024, 1, 5), 10, 12, 9, 11, 100, "Tiingo", "legacy",
                data_origin="provider_api",
            ),
            _reviewed_tiingo_bar("QQQ", date(2024, 1, 5)),
        )
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        response = self.client.get("/api/market-data/search?q=sp")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {
                    "symbol": "SPY",
                    "first_session": "2024-01-02",
                    "last_session": "2024-01-03",
                    "bar_count": 2,
                },
                {
                    "symbol": "SPY.A",
                    "first_session": "2024-01-04",
                    "last_session": "2024-01-04",
                    "bar_count": 1,
                },
            ],
        )
        self.assertEqual(self.client.get("/api/market-data/search?q=").status_code, 422)
        self.assertEqual(self.client.get("/api/market-data/search?q=" + "x" * 17).status_code, 422)

    def test_market_data_search_pages_past_nonaffirmative_symbols(self):
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        denied_review = _versioned_rights_review(
            json.loads(TIINGO_REVIEW), local_visualization_allowed=False
        )
        bars = tuple(
            _reviewed_tiingo_bar(f"SP{index:02d}", date(2024, 1, 2), review=denied_review)
            for index in range(21)
        ) + (_reviewed_tiingo_bar("SPZZ", date(2024, 1, 2)),)
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        response = self.client.get("/api/market-data/search?q=sp")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {
                    "symbol": "SPZZ",
                    "first_session": "2024-01-02",
                    "last_session": "2024-01-02",
                    "bar_count": 1,
                }
            ],
        )

    def test_market_data_ingest_mocked_and_missing_token(self):
        token = "private-test-token"
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Tiingo",
            "Tiingo EOD API; rights depend on plan and remain unverified",
            data_origin="provider_api",
        )
        with patch.dict(os.environ, {"TIINGO_API_TOKEN": token}):
            os.environ.pop("TIINGO_RIGHTS_REVIEW_JSON", None)
            with (
                patch("app.main.TiingoMarketDataProvider") as blocked_provider,
                patch("app.main.get_credential") as get_credential,
            ):
                invalid_symbol = self.client.post(
                    f"/api/market-data/{'x' * 17}/ingest?start=2024-01-01&end=2024-01-03"
                    "&provider=tiingo"
                )
                self.assertEqual(invalid_symbol.status_code, 422)
                blocked = self.client.post(
                    "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
                )
                blocked_provider.assert_not_called()
                get_credential.assert_not_called()
                self.assertEqual(
                    self.client.get("/api/market-data/ingestions/1").status_code, 404
                )
            self.assertEqual(blocked.status_code, 503)
            self.assertIn("must permit persistent", blocked.text)

            starter_review = json.loads(TIINGO_REVIEW)
            starter_review["plan_tier"] = "Starter trial"
            os.environ["TIINGO_RIGHTS_REVIEW_JSON"] = json.dumps(starter_review)
            starter_blocked = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
            )
            self.assertEqual(starter_blocked.status_code, 503)

            local_retention_denied = json.loads(TIINGO_REVIEW)
            local_retention_denied["local_retention_allowed"] = False
            os.environ["TIINGO_RIGHTS_REVIEW_JSON"] = json.dumps(local_retention_denied)
            retention_blocked = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
            )
            self.assertEqual(retention_blocked.status_code, 503)

            valid_v2_review = _versioned_rights_review(json.loads(TIINGO_REVIEW))
            invalid_v2_reviews = (
                dict(valid_v2_review, rights_review_version=3),
                {
                    key: value
                    for key, value in valid_v2_review.items()
                    if key != "redistribution_allowed"
                },
                dict(valid_v2_review, personal_research_allowed=1),
                dict(valid_v2_review, rights_review_version=True),
            )
            for invalid_review in invalid_v2_reviews:
                with self.subTest(review=invalid_review):
                    os.environ["TIINGO_RIGHTS_REVIEW_JSON"] = json.dumps(invalid_review)
                    rejected = self.client.post(
                        "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
                    )
                    self.assertEqual(rejected.status_code, 503)

            duplicate_review = json.dumps(valid_v2_review, sort_keys=True, separators=(",", ":"))
            duplicate_review = duplicate_review.replace(
                '"redistribution_allowed":true',
                '"redistribution_allowed":true,"redistribution_allowed":true',
                1,
            )
            os.environ["TIINGO_RIGHTS_REVIEW_JSON"] = duplicate_review
            self.assertEqual(
                self.client.post(
                    "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
                ).status_code,
                503,
            )

            local_only_review = _versioned_rights_review(
                json.loads(TIINGO_REVIEW),
                personal_research_allowed=False,
                local_visualization_allowed=True,
                redistribution_allowed=False,
            )
            local_only_review["derived_artifacts_allowed"] = False
            local_only_review["cloud_processing_allowed"] = False
            os.environ["TIINGO_RIGHTS_REVIEW_JSON"] = json.dumps(local_only_review)
            with patch("app.main.TiingoMarketDataProvider") as provider_type:
                provider_type.return_value.requires_full_range_refresh = False
                provider_type.return_value.get_daily.return_value = (bar,)
                response = self.client.post(
                    "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
                )
                self.assertEqual(response.status_code, 202, response.text)
                payload = response.json()
                self.assertEqual(payload["status"], "queued")
                self.assertEqual(payload["symbol"], "SPY")
                self.assertEqual(payload["rights_review"], local_only_review)
                self.assertFalse(payload["refresh_existing"])
                self.assertNotIn(token, response.text)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    completed = self.client.get(f"/api/market-data/ingestions/{payload['id']}")
                    if completed.json()["status"] in {"completed", "failed"}:
                        break
                    time.sleep(0.02)
                self.assertEqual(completed.status_code, 200)
                self.assertEqual(completed.json()["status"], "completed", completed.text)
                self.assertEqual(completed.json()["row_count"], 1)
                self.assertFalse(completed.json()["refresh_existing"])
                self.assertNotIn(token, completed.text)
                bars_response = self.client.get(
                    "/api/market-data/SPY?start=2024-01-01&end=2024-01-03"
                )
                self.assertEqual(bars_response.status_code, 200)
                self.assertEqual(
                    bars_response.json()[0]["operator_rights_attestation"], local_only_review
                )
        provider_type.assert_called_once_with(token)

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TIINGO_API_TOKEN", None)
            os.environ["TIINGO_RIGHTS_REVIEW_JSON"] = TIINGO_REVIEW_V2
            with (
                patch("app.main.get_credential", return_value=None) as get_credential,
                patch("app.main.TiingoMarketDataProvider") as missing_provider,
            ):
                missing = self.client.post(
                    "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
                )
                get_credential.assert_called_once_with("TIINGO_API_TOKEN")
                missing_provider.assert_not_called()
                self.assertEqual(
                    self.client.get(
                        f"/api/market-data/ingestions/{payload['id'] + 1}"
                    ).status_code,
                    404,
                )
        self.assertEqual(missing.status_code, 503)
        self.assertNotIn(token, missing.text)

    def test_queued_tiingo_ingestion_requires_unchanged_rights_review(self):
        review = json.loads(TIINGO_REVIEW_V2)
        with patch.dict(os.environ, {"TIINGO_RIGHTS_REVIEW_JSON": TIINGO_REVIEW_V2}, clear=True):
            self.assertTrue(_tiingo_rights_review_is_current(review))

        updated_review = json.loads(TIINGO_REVIEW)
        updated_review["cloud_processing_allowed"] = False
        with patch.dict(
            os.environ,
            {"TIINGO_RIGHTS_REVIEW_JSON": json.dumps(updated_review)},
            clear=True,
        ):
            self.assertFalse(_tiingo_rights_review_is_current(review))

        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(_tiingo_rights_review_is_current(review))

    def test_legacy_provider_reviews_cannot_authorize_new_ingestion(self):
        cases = (
            (
                "tiingo",
                "TIINGO_RIGHTS_REVIEW_JSON",
                TIINGO_REVIEW,
                _tiingo_rights_review_is_current,
            ),
            (
                "alpaca",
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
                ALPACA_REVIEW,
                _alpaca_rights_review_is_current,
            ),
        )
        for provider, env_key, review_json, current_check in cases:
            with self.subTest(provider=provider):
                review = json.loads(review_json)
                with patch.dict(os.environ, {env_key: review_json}, clear=True):
                    self.assertFalse(current_check(review))

                with (
                    patch.dict(
                        os.environ,
                        {
                            "QUANTLAB_DATA_DIR": self.temp_dir.name,
                            env_key: review_json,
                        },
                        clear=True,
                    ),
                    patch("app.main.get_credential") as get_credential,
                    patch("app.main.TiingoMarketDataProvider") as tiingo_provider,
                    patch("app.main.AlpacaMarketDataProvider") as alpaca_provider,
                ):
                    response = self.client.post(
                        "/api/market-data/SPY/ingest"
                        "?start=2024-01-01&end=2024-01-03"
                        f"&provider={provider}"
                    )
                    ingestion_status = self.client.get("/api/market-data/ingestions/1")

                self.assertEqual(response.status_code, 503, response.text)
                self.assertIn("review must permit persistent", response.text)
                self.assertEqual(ingestion_status.status_code, 404)
                get_credential.assert_not_called()
                tiingo_provider.assert_not_called()
                alpaca_provider.assert_not_called()

    def test_tiingo_review_rejects_duplicate_json_keys(self):
        review = json.loads(TIINGO_REVIEW)
        duplicate_review = TIINGO_REVIEW.replace(
            '"local_retention_allowed": true',
            '"local_retention_allowed": false, "local_retention_allowed": true',
        )
        with patch.dict(
            os.environ,
            {"TIINGO_RIGHTS_REVIEW_JSON": duplicate_review},
            clear=True,
        ):
            self.assertFalse(_tiingo_rights_review_is_current(review))

    def test_provider_rights_reviews_reject_invalid_terms_urls(self):
        cases = (
            (
                json.loads(TIINGO_REVIEW),
                main._valid_tiingo_rights_review,
                "https://app.tiingo.com:invalid/tos/",
            ),
            (
                json.loads(TIINGO_REVIEW),
                main._valid_tiingo_rights_review,
                "https://app.tiingo.com/tos path",
            ),
            (
                json.loads(ALPACA_REVIEW),
                main._valid_alpaca_rights_review,
                "https://docs.alpaca.markets:invalid/terms",
            ),
        )
        for review, validate, terms_url in cases:
            with self.subTest(provider=review["provider"], terms_url=terms_url):
                self.assertFalse(validate({**review, "terms_url": terms_url}))

    def test_market_data_full_refresh_flag_is_persisted_and_passed_to_core(self):
        token = "private-test-token"
        bar = DailyOHLCV("SPY", date(2024, 1, 2), 10, 12, 9, 11, 100, "Mock", "local")
        with (
            patch.dict(
                os.environ,
                {
                    "TIINGO_API_TOKEN": token,
                    "TIINGO_RIGHTS_REVIEW_JSON": TIINGO_REVIEW_V2,
                },
            ),
            patch("app.main.ingest_daily", return_value=(bar,)) as ingest,
        ):
            response = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&refresh_existing=true&provider=tiingo"
            )
            self.assertEqual(response.status_code, 202, response.text)
            queued = response.json()
            self.assertTrue(queued["refresh_existing"])
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                completed = self.client.get(f"/api/market-data/ingestions/{queued['id']}")
                if completed.json()["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)
        self.assertEqual(completed.json()["status"], "completed", completed.text)
        self.assertTrue(completed.json()["refresh_existing"])
        self.assertTrue(ingest.call_args.kwargs["refresh_existing"])
        self.assertEqual(
            ingest.call_args.kwargs["rights_review_json"],
            json.dumps(
                json.loads(TIINGO_REVIEW_V2),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ),
        )
        self.assertNotIn(token, response.text + completed.text)

    def test_market_data_ingestion_failure_is_generic_and_status_route_is_safe(self):
        token = "secret-token-that-must-not-leak"
        with (
            patch.dict(
                os.environ,
                {
                    "TIINGO_API_TOKEN": token,
                    "TIINGO_RIGHTS_REVIEW_JSON": TIINGO_REVIEW_V2,
                },
            ),
            patch("app.main.TiingoMarketDataProvider", side_effect=RuntimeError(token)),
        ):
            response = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=tiingo"
            )
            job_id = response.json()["id"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = self.client.get(f"/api/market-data/ingestions/{job_id}")
                if status.json()["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)
        self.assertEqual(status.json()["status"], "failed")
        self.assertEqual(status.json()["error"], "market-data ingestion failed")
        self.assertNotIn(token, response.text + status.text)

    def test_alpaca_market_data_requires_review_credentials_and_has_no_tiingo_fallback(self):
        tiingo_token = "tiingo-token-must-not-be-used"
        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "TIINGO_API_TOKEN": tiingo_token,
                "TIINGO_RIGHTS_REVIEW_JSON": TIINGO_REVIEW,
            },
            clear=True,
        ), patch("app.main.AlpacaMarketDataProvider") as alpaca_provider, patch(
            "app.main.TiingoMarketDataProvider"
        ) as tiingo_provider:
            missing_review = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03"
            )
            self.assertEqual(missing_review.status_code, 503)
            self.assertIn("review must permit persistent", missing_review.text)
            self.assertEqual(
                self.client.get("/api/market-data/ingestions/1").status_code, 404
            )
            alpaca_provider.assert_not_called()
            tiingo_provider.assert_not_called()

        nonaffirmative_review = json.loads(ALPACA_REVIEW_V2)
        nonaffirmative_review["local_retention_allowed"] = False
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": json.dumps(
                        nonaffirmative_review,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                },
                clear=True,
            ),
            patch("app.main.get_credential") as denied_credential,
            patch("app.main.AlpacaMarketDataProvider") as denied_alpaca,
            patch("app.main.TiingoMarketDataProvider") as denied_tiingo,
        ):
            nonaffirmative = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03"
            )
            self.assertEqual(nonaffirmative.status_code, 503)
            denied_credential.assert_not_called()
            denied_alpaca.assert_not_called()
            denied_tiingo.assert_not_called()
            self.assertEqual(
                self.client.get("/api/market-data/ingestions/1").status_code, 404
            )

        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2,
                },
                clear=True,
            ),
            patch("app.main.get_credential", return_value=None) as missing_credential,
            patch("app.main.AlpacaMarketDataProvider") as missing_keys_alpaca,
            patch("app.main.TiingoMarketDataProvider") as missing_keys_tiingo,
        ):
            missing_keys = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03"
            )
            self.assertEqual(missing_credential.call_count, 2)
            self.assertEqual(
                self.client.get("/api/market-data/ingestions/1").status_code, 404
            )
            missing_keys_alpaca.assert_not_called()
            missing_keys_tiingo.assert_not_called()
        self.assertEqual(missing_keys.status_code, 503)
        self.assertIn("provider is not configured", missing_keys.text)

    def test_alpaca_recent_sip_range_is_rejected_before_credentials_or_queue(self):
        review = json.loads(ALPACA_REVIEW_V2)
        review["feed"] = "sip"
        review_json = json.dumps(review, sort_keys=True, separators=(",", ":"))
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": review_json,
                },
                clear=True,
            ),
            patch(
                "app.main.AlpacaMarketDataProvider.validate_request_window",
                side_effect=ValueError(
                    "Alpaca historical SIP range end must be at least 15 minutes old"
                ),
            ) as validate_window,
            patch("app.main.get_credential") as get_credential,
        ):
            response = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-02&end=2024-01-03&provider=alpaca"
            )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("at least 15 minutes old", response.text)
        validate_window.assert_called_once_with(date(2024, 1, 3), "sip")
        get_credential.assert_not_called()
        self.assertEqual(self.client.get("/api/market-data/ingestions/1").status_code, 404)

    def test_alpaca_ingestion_pins_feed_and_persists_raw_and_adjusted_bars(self):
        api_key, secret_key = "alpaca-data-test-key", "alpaca-data-test-secret"
        review = json.loads(ALPACA_REVIEW_V2)
        bar = DailyOHLCV(
            "SPY", date(2024, 1, 2), 10, 12, 9, 11, 100,
            "Alpaca", "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
            adjusted_open=9, adjusted_high=11, adjusted_low=8, adjusted_close=10,
            adjusted_volume=110,
            data_origin="provider_api",
            corporate_actions_status="snapshot",
        )
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": api_key,
                    "ALPACA_PAPER_SECRET_KEY": secret_key,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2,
                },
                clear=True,
            ),
            patch("app.main.AlpacaMarketDataProvider") as provider_type,
        ):
            provider_type.return_value.requires_full_range_refresh = True
            provider_type.return_value.get_daily.return_value = (bar,)
            response = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03&provider=alpaca"
            )
            self.assertEqual(response.status_code, 202, response.text)
            queued = response.json()
            self.assertEqual(queued["rights_review"], review)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                completed = self.client.get(f"/api/market-data/ingestions/{queued['id']}")
                if completed.json()["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)
        self.assertEqual(completed.json()["status"], "completed", completed.text)
        self.assertEqual(completed.json()["row_count"], 1)
        provider_type.assert_called_once_with(api_key, secret_key, feed="iex")
        bars = self.client.get("/api/market-data/SPY?start=2024-01-01&end=2024-01-03")
        self.assertEqual(bars.status_code, 200, bars.text)
        stored = bars.json()[0]
        self.assertEqual(stored["provider"], "Alpaca")
        self.assertEqual(stored["data_origin"], "provider_api")
        self.assertEqual(
            (stored["open"], stored["close"], stored["volume"]), (10.0, 11.0, 100.0)
        )
        self.assertEqual(
            (stored["adjusted_open"], stored["adjusted_close"], stored["adjusted_volume"]),
            (9.0, 10.0, 110.0),
        )
        self.assertEqual(
            stored["license"],
            "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
        )
        self.assertEqual(stored["dividend_cash"], 0)
        self.assertEqual(stored["split_factor"], 1)
        self.assertEqual(stored["corporate_actions_status"], "snapshot")
        self.assertEqual(stored["operator_rights_attestation"], review)
        self.assertNotIn(api_key, response.text + completed.text + bars.text)
        self.assertNotIn(secret_key, response.text + completed.text + bars.text)

    def test_queued_alpaca_ingestion_persists_provider_mapped_actions(self):
        api_key, secret_key = "alpaca-fixture-key", "alpaca-fixture-secret"
        session = date(2024, 1, 3)
        dividend = {
            "id": "00000000-0000-0000-0000-000000000021",
            "process_date": "2024-01-04", "symbol": "SPY",
            "cusip": "123456789", "rate": 0.3, "currency": "USD",
            "special": False, "foreign": False, "ex_date": session.isoformat(),
        }
        reverse_split = {
            "id": "00000000-0000-0000-0000-000000000022",
            "process_date": "2024-01-04", "symbol": "SPY",
            "old_cusip": "123456789", "new_cusip": "123456789",
            "new_rate": 1, "old_rate": 4, "ex_date": session.isoformat(),
        }

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        responses = [
            Response({
                "symbol": "SPY",
                "bars": [{
                    "t": "2024-01-03T05:00:00Z", "o": 100, "h": 102, "l": 99,
                    "c": 101, "v": 10, "n": 1, "vw": 101,
                }],
                "next_page_token": None,
            }),
            Response({
                "symbol": "SPY",
                "bars": [{
                    "t": "2024-01-03T05:00:00Z", "o": 99, "h": 101, "l": 98,
                    "c": 100, "v": 11, "n": 1, "vw": 100,
                }],
                "next_page_token": None,
            }),
            Response({
                "corporate_actions": {
                    "cash_dividends": [dividend],
                    "reverse_splits": [reverse_split],
                },
                "next_page_token": None,
            }),
        ]
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": api_key,
                    "ALPACA_PAPER_SECRET_KEY": secret_key,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2,
                },
                clear=True,
            ),
            patch("quantlab_core.market_data.urlopen", side_effect=responses) as fetch,
        ):
            response = self.client.post(
                f"/api/market-data/SPY/ingest?start={session}&end={session}&provider=alpaca"
            )
            self.assertEqual(response.status_code, 202, response.text)
            queued = response.json()
            self.assertEqual(queued["rights_review"], json.loads(ALPACA_REVIEW_V2))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                completed = self.client.get(f"/api/market-data/ingestions/{queued['id']}")
                if completed.json()["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)

        self.assertEqual(completed.json()["status"], "completed", completed.text)
        self.assertEqual(completed.json()["row_count"], 1)
        self.assertEqual(fetch.call_count, 3)
        raw_query = parse_qs(urlparse(fetch.call_args_list[0].args[0].full_url).query)
        adjusted_query = parse_qs(urlparse(fetch.call_args_list[1].args[0].full_url).query)
        for query in (raw_query, adjusted_query):
            self.assertEqual(query["feed"], ["iex"])
            self.assertEqual(query["start"], [f"{session.isoformat()}T00:00:00Z"])
            self.assertEqual(query["end"], [f"{session.isoformat()}T23:59:59Z"])
        self.assertEqual(raw_query["adjustment"], ["raw"])
        self.assertEqual(adjusted_query["adjustment"], ["all"])
        bars = self.client.get(f"/api/market-data/SPY?start={session}&end={session}")
        self.assertEqual(bars.status_code, 200, bars.text)
        stored = bars.json()[0]
        self.assertEqual(
            (stored["open"], stored["high"], stored["low"], stored["close"], stored["volume"]),
            (100.0, 102.0, 99.0, 101.0, 10.0),
        )
        self.assertEqual(stored["provider"], "Alpaca")
        self.assertEqual(stored["data_origin"], "provider_api")
        self.assertEqual(
            (stored["adjusted_open"], stored["adjusted_close"], stored["adjusted_volume"]),
            (99.0, 100.0, 11.0),
        )
        self.assertEqual(
            stored["license"],
            "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
        )
        self.assertEqual(stored["dividend_cash"], 0.3)
        self.assertEqual(stored["split_factor"], 0.25)
        self.assertEqual(stored["corporate_actions_status"], "snapshot")
        self.assertEqual(stored["operator_rights_attestation"], json.loads(ALPACA_REVIEW_V2))
        expected_action_events = [
            {
                "event_id": action["id"],
                "action_type": action_type,
                "process_date": action["process_date"],
                "effective_date": action["ex_date"],
                "record_sha256": hashlib.sha256(
                    json.dumps(
                        action, sort_keys=True, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8")
                ).hexdigest(),
            }
            for action_type, action in (
                ("cash_dividends", dividend),
                ("reverse_splits", reverse_split),
            )
        ]
        self.assertEqual(stored["corporate_action_events"], expected_action_events)
        database = Settings(Path(self.temp_dir.name)).market_data_dir / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            persisted = store.get_daily("SPY", session, session)[0]
        parquet = pl.read_parquet(database.with_suffix(".parquet")).row(0, named=True)
        self.assertEqual(persisted.dividend_cash, 0.3)
        self.assertEqual(persisted.split_factor, 0.25)
        self.assertEqual(persisted.corporate_actions_status, "snapshot")
        self.assertEqual(
            persisted.corporate_action_events,
            tuple(
                CorporateActionEvent(
                    event["event_id"],
                    event["action_type"],
                    date.fromisoformat(event["process_date"]),
                    date.fromisoformat(event["effective_date"]),
                    event["record_sha256"],
                )
                for event in expected_action_events
            ),
        )
        self.assertEqual(parquet["dividend_cash"], 0.3)
        self.assertEqual(parquet["split_factor"], 0.25)
        self.assertEqual(parquet["corporate_actions_status"], "snapshot")
        self.assertEqual(
            json.loads(parquet["corporate_action_events"]), expected_action_events
        )
        self.assertNotIn(api_key, response.text + completed.text + bars.text)
        self.assertNotIn(secret_key, response.text + completed.text + bars.text)

    def test_queued_alpaca_ingestion_reconciles_the_full_requested_range(self):
        api_key, secret_key = "alpaca-reconcile-key", "alpaca-reconcile-secret"
        start, end = date(2024, 1, 2), date(2024, 1, 4)
        sessions = (start, date(2024, 1, 3), end)
        database = Settings(Path(self.temp_dir.name)).market_data_dir / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(
                tuple(
                    DailyOHLCV(
                        "SPY", session, 90, 92, 89, 91, 10,
                        "Alpaca", "Alpaca historical bars feed=iex; rights unverified",
                        data_origin="provider_api",
                        corporate_actions_status="snapshot",
                    )
                    for session in sessions
                )
            )

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        responses = [
            Response({
                "symbol": "SPY",
                "bars": [
                    {
                        "t": f"{session.isoformat()}T05:00:00Z",
                        "o": 100 + index,
                        "h": 102 + index,
                        "l": 99 + index,
                        "c": 101 + index,
                        "v": 20,
                        "n": 1,
                        "vw": 101 + index,
                    }
                    for index, session in enumerate(sessions)
                ],
                "next_page_token": None,
            }),
            Response({
                "symbol": "SPY",
                "bars": [
                    {
                        "t": f"{session.isoformat()}T05:00:00Z",
                        "o": 99 + index,
                        "h": 101 + index,
                        "l": 98 + index,
                        "c": 100 + index,
                        "v": 18,
                        "n": 1,
                        "vw": 100 + index,
                    }
                    for index, session in enumerate(sessions)
                ],
                "next_page_token": None,
            }),
            Response({
                "corporate_actions": {
                    "cash_dividends": [{
                        "id": "00000000-0000-0000-0000-000000000031",
                        "process_date": "2024-01-04", "symbol": "SPY",
                        "cusip": "123456789", "rate": 0.4, "currency": "USD",
                        "special": False, "foreign": False, "ex_date": "2024-01-03",
                    }],
                    "reverse_splits": [],
                },
                "next_page_token": None,
            }),
        ]
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": api_key,
                    "ALPACA_PAPER_SECRET_KEY": secret_key,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2,
                },
                clear=True,
            ),
            patch("quantlab_core.market_data.urlopen", side_effect=responses) as fetch,
        ):
            response = self.client.post(
                f"/api/market-data/SPY/ingest?start={start}&end={end}&provider=alpaca"
            )
            self.assertEqual(response.status_code, 202, response.text)
            queued = response.json()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                completed = self.client.get(f"/api/market-data/ingestions/{queued['id']}")
                if completed.json()["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)

        self.assertEqual(completed.json()["status"], "completed", completed.text)
        self.assertEqual(completed.json()["row_count"], 3)
        self.assertEqual(fetch.call_count, 3)
        self.assertIn(
            f"start={start.isoformat()}T00%3A00%3A00Z",
            fetch.call_args_list[0].args[0].full_url,
        )
        self.assertIn(
            f"end={end.isoformat()}T23%3A59%3A59Z",
            fetch.call_args_list[0].args[0].full_url,
        )
        bars = self.client.get(f"/api/market-data/SPY?start={start}&end={end}")
        self.assertEqual(bars.status_code, 200, bars.text)
        stored = bars.json()
        self.assertEqual(len(stored), 3)
        self.assertEqual(stored[0]["close"], 101.0)
        self.assertEqual(stored[0]["adjusted_close"], 100.0)
        self.assertEqual(stored[1]["dividend_cash"], 0.4)
        self.assertEqual(stored[1]["corporate_actions_status"], "snapshot")
        self.assertTrue(
            all(
                bar["operator_rights_attestation"] == json.loads(ALPACA_REVIEW_V2)
                for bar in stored
            )
        )
        self.assertNotIn(api_key, response.text + completed.text + bars.text)
        self.assertNotIn(secret_key, response.text + completed.text + bars.text)

    def test_queued_alpaca_invalid_action_preserves_existing_snapshot(self):
        api_key, secret_key = "alpaca-atomic-key", "alpaca-atomic-secret"
        start, end = date(2024, 1, 2), date(2024, 1, 3)
        review_json = json.dumps(
            json.loads(ALPACA_REVIEW_V2), sort_keys=True, separators=(",", ":")
        )
        original = (
            DailyOHLCV(
                "SPY", start, 90, 92, 89, 91, 10, "Alpaca",
                "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                dividend_cash=0.25,
                split_factor=0.5,
                data_origin="provider_api",
                corporate_actions_status="snapshot",
                rights_review_json=review_json,
            ),
            DailyOHLCV(
                "SPY", end, 95, 97, 94, 96, 12, "Alpaca",
                "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                dividend_cash=0.1,
                split_factor=1,
                data_origin="provider_api",
                corporate_actions_status="snapshot",
                rights_review_json=review_json,
            ),
        )
        database = Settings(Path(self.temp_dir.name)).market_data_dir / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(original)
        parquet = database.with_suffix(".parquet")
        original_snapshot = parquet.read_bytes()

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        responses = [
            Response({
                "symbol": "SPY",
                "bars": [{
                    "t": "2024-01-02T05:00:00Z", "o": 100, "h": 102,
                    "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101,
                }],
                "next_page_token": None,
            }),
            Response({
                "symbol": "SPY",
                "bars": [{
                    "t": "2024-01-02T05:00:00Z", "o": 99, "h": 101, "l": 98,
                    "c": 100, "v": 11, "n": 1, "vw": 100,
                }],
                "next_page_token": None,
            }),
            Response({
                "corporate_actions": {"cash_dividends": [{
                    "id": "00000000-0000-0000-0000-000000000041",
                    "symbol": "SPY", "cusip": "123456789", "rate": 0.1,
                    "special": False, "foreign": False,
                    "process_date": "2024-01-04",
                    "currency": "USD",
                }]},
                "next_page_token": None,
            }),
        ]
        with (
            patch.dict(
                os.environ,
                {
                    "QUANTLAB_DATA_DIR": self.temp_dir.name,
                    "ALPACA_PAPER_API_KEY": api_key,
                    "ALPACA_PAPER_SECRET_KEY": secret_key,
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2,
                },
                clear=True,
            ),
            patch("quantlab_core.market_data.urlopen", side_effect=responses),
        ):
            response = self.client.post(
                f"/api/market-data/SPY/ingest?start={start}&end={end}&provider=alpaca"
            )
            self.assertEqual(response.status_code, 202, response.text)
            queued = response.json()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                completed = self.client.get(f"/api/market-data/ingestions/{queued['id']}")
                if completed.json()["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)

        self.assertEqual(completed.json()["status"], "failed", completed.text)
        self.assertEqual(completed.json()["error"], "market-data ingestion failed")
        bars = self.client.get(f"/api/market-data/SPY?start={start}&end={end}")
        self.assertEqual(bars.status_code, 200, bars.text)
        stored = bars.json()
        self.assertEqual(len(stored), 2)
        self.assertEqual(
            [(bar["session"], bar["close"], bar["dividend_cash"], bar["split_factor"])
             for bar in stored],
            [("2024-01-02", 91.0, 0.25, 0.5), ("2024-01-03", 96.0, 0.1, 1.0)],
        )
        self.assertEqual(parquet.read_bytes(), original_snapshot)
        self.assertNotIn(api_key, response.text + completed.text + bars.text)
        self.assertNotIn(secret_key, response.text + completed.text + bars.text)

    def test_queued_alpaca_ingestion_requires_the_same_provider_feed_review(self):
        review = json.loads(ALPACA_REVIEW_V2)
        with patch.dict(
            os.environ,
            {"ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2},
            clear=True,
        ):
            self.assertTrue(_alpaca_rights_review_is_current(review))

        duplicate_review = ALPACA_REVIEW.replace(
            '"local_retention_allowed": true',
            '"local_retention_allowed": false, "local_retention_allowed": true',
        )
        with patch.dict(
            os.environ,
            {"ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": duplicate_review},
            clear=True,
        ):
            self.assertFalse(_alpaca_rights_review_is_current(review))

        changed_review = json.loads(ALPACA_REVIEW_V2)
        changed_review["feed"] = "sip"
        with patch.dict(
            os.environ,
            {"ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": json.dumps(changed_review)},
            clear=True,
        ):
            self.assertFalse(_alpaca_rights_review_is_current(review))

        changed_review["feed"] = "unknown"
        self.assertFalse(main._valid_alpaca_rights_review(changed_review))
        changed_review = json.loads(ALPACA_REVIEW_V2)
        changed_review["local_retention_allowed"] = False
        self.assertFalse(main._valid_alpaca_rights_review(changed_review))
        changed_review = json.loads(ALPACA_REVIEW_V2)
        changed_review["terms_url"] = "https://example.invalid/terms"
        self.assertFalse(main._valid_alpaca_rights_review(changed_review))

    def test_queued_alpaca_ingestion_fails_if_review_feed_changes_before_worker(self):
        main._worker_stop.set()
        main._worker.join()

        review = json.loads(ALPACA_REVIEW_V2)
        changed_review = {**review, "feed": "sip"}
        session = date(2024, 1, 2)
        original = DailyOHLCV(
            "SPY", session, 90, 92, 89, 91, 10, "Alpaca",
            "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
            rights_review_json=json.dumps(
                review, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
            ),
            data_origin="provider_api",
            corporate_actions_status="snapshot",
        )
        database = Settings(Path(self.temp_dir.name)).market_data_dir / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put((original,))
        with ParquetMarketDataStore(database) as store:
            original_bars = store.get_daily("SPY", session, session)
        parquet = database.with_suffix(".parquet")
        original_snapshot = parquet.read_bytes()

        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "ALPACA_PAPER_API_KEY": "alpaca-review-test-key",
                "ALPACA_PAPER_SECRET_KEY": "alpaca-review-test-secret",
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": json.dumps(review),
            },
            clear=True,
        ):
            queued = self.client.post(
                f"/api/market-data/SPY/ingest?start={session}&end={session}"
                "&provider=alpaca&refresh_existing=true"
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            payload = queued.json()
            self.assertEqual(payload["status"], "queued")
            self.assertEqual(payload["rights_review"], review)
            os.environ["ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON"] = json.dumps(changed_review)

            stop = Event()
            worker = Thread(target=main._backtest_worker, args=(stop,), daemon=True)
            with (
                patch("app.main.AlpacaMarketDataProvider") as provider_type,
                patch(
                    "quantlab_core.market_data.urlopen",
                    side_effect=AssertionError(
                        "queued stale review must not fetch provider data"
                    ),
                ) as fetch,
            ):
                worker.start()
                try:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        status = self.client.get(
                            f"/api/market-data/ingestions/{payload['id']}"
                        )
                        if status.json()["status"] in {"completed", "failed"}:
                            break
                        time.sleep(0.02)
                finally:
                    stop.set()
                    worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
                provider_type.assert_not_called()
                fetch.assert_not_called()

        self.assertEqual(status.json()["status"], "failed", status.text)
        self.assertEqual(status.json()["error"], "market-data ingestion failed")
        with ParquetMarketDataStore(database) as store:
            self.assertEqual(store.get_daily("SPY", session, session), original_bars)
        self.assertEqual(parquet.read_bytes(), original_snapshot)

    def test_alpaca_ingestion_requires_valid_review_and_credentials_before_queueing(self):
        nonaffirmative_review = json.loads(ALPACA_REVIEW_V2)
        nonaffirmative_review["local_retention_allowed"] = False
        cases = (
            (
                "missing review",
                {
                    "ALPACA_PAPER_API_KEY": "fixture-key",
                    "ALPACA_PAPER_SECRET_KEY": "fixture-secret",
                },
                False,
            ),
            (
                "nonaffirmative retention review",
                {
                    "ALPACA_PAPER_API_KEY": "fixture-key",
                    "ALPACA_PAPER_SECRET_KEY": "fixture-secret",
                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": json.dumps(
                        nonaffirmative_review
                    ),
                },
                False,
            ),
            (
                "credentials",
                {"ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2},
                True,
            ),
        )
        engine = main._ensure_database(Settings(Path(self.temp_dir.name)))
        for case, env, needs_credential_lookup in cases:
            with self.subTest(case=case):
                with (
                    patch.dict(
                        os.environ,
                        {"QUANTLAB_DATA_DIR": self.temp_dir.name, **env},
                        clear=True,
                    ),
                    patch("app.main.get_credential", return_value=None) as get_credential,
                    patch("app.main.AlpacaMarketDataProvider") as alpaca_provider,
                    patch("app.main.TiingoMarketDataProvider") as tiingo_provider,
                ):
                    response = self.client.post(
                        "/api/market-data/SPY/ingest?start=2024-01-02&end=2024-01-03"
                        "&provider=alpaca"
                    )
                self.assertEqual(response.status_code, 503, response.text)
                if needs_credential_lookup:
                    self.assertEqual(get_credential.call_count, 2)
                else:
                    get_credential.assert_not_called()
                alpaca_provider.assert_not_called()
                tiingo_provider.assert_not_called()
                with Session(engine) as session:
                    jobs = session.scalars(select(MarketDataIngestionJob)).all()
                self.assertEqual(jobs, [])

    def test_alpaca_diagnostics_report_review_and_key_presence_without_secrets(self):
        api_key, secret_key = "alpaca-diagnostic-key", "alpaca-diagnostic-secret"
        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "ALPACA_PAPER_API_KEY": api_key,
                "ALPACA_PAPER_SECRET_KEY": secret_key,
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW,
            },
            clear=True,
        ):
            legacy = self.client.get("/api/settings/diagnostics")
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertFalse(legacy.json()["alpaca_market_data"]["rights_review_configured"])
        self.assertIsNone(legacy.json()["alpaca_market_data"]["rights_review"])

        with patch.dict(
            os.environ,
            {
                "QUANTLAB_DATA_DIR": self.temp_dir.name,
                "ALPACA_PAPER_API_KEY": api_key,
                "ALPACA_PAPER_SECRET_KEY": secret_key,
                "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": ALPACA_REVIEW_V2,
            },
            clear=True,
        ):
            response = self.client.get("/api/settings/diagnostics")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["alpaca_market_data"],
            {
                "api_key_configured": True,
                "secret_key_configured": True,
                "rights_review_configured": True,
                "rights_review": json.loads(ALPACA_REVIEW_V2),
            },
        )
        self.assertNotIn(api_key, response.text)
        self.assertNotIn(secret_key, response.text)

    def test_market_data_quality_reports_missing_sessions_and_snapshot_fingerprint(self):
        bars = (
            _reviewed_tiingo_bar(
                "SPY", date(2024, 1, 2),
                corporate_actions_status="snapshot",
                corporate_action_events=(CorporateActionEvent(
                    "00000000-0000-0000-0000-000000000001",
                    "cash_dividends",
                    date(2024, 1, 1),
                    date(2024, 1, 2),
                    "b" * 64,
                ),),
            ),
            _reviewed_tiingo_bar("SPY", date(2024, 1, 4), 11, 13, 10, 12, 110),
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        url = "/api/market-data/spy/quality?start=2024-01-02&end=2024-01-04"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["symbol"], "SPY")
        self.assertEqual(report["expected_sessions"], 3)
        self.assertEqual(report["observed_sessions"], 2)
        self.assertFalse(report["valid"])
        self.assertEqual(report["missing_sessions"], ["2024-01-03"])
        self.assertEqual(report["duplicate_sessions"], [])
        self.assertEqual(report["unexpected_sessions"], [])
        self.assertEqual(report["snapshot_sha256"], input_bars_sha256(bars))
        without_events = (
            _reviewed_tiingo_bar(
                "SPY", date(2024, 1, 2),
                corporate_actions_status="snapshot",
            ),
            bars[1],
        )
        self.assertNotEqual(report["snapshot_sha256"], input_bars_sha256(without_events))

        empty = self.client.get(
            "/api/market-data/QQQ/quality?start=2024-01-02&end=2024-01-04"
        ).json()
        self.assertFalse(empty["valid"])
        self.assertEqual(empty["expected_sessions"], 3)
        self.assertEqual(empty["observed_sessions"], 0)
        self.assertEqual(empty["missing_sessions"], ["2024-01-02", "2024-01-03", "2024-01-04"])
        self.assertIsNone(empty["snapshot_sha256"])

        added = _reviewed_tiingo_bar("SPY", date(2024, 1, 3), 10.5, 12.5, 9.5, 11.5, 105)
        with ParquetMarketDataStore(database) as store:
            store.put((added,))
        complete = self.client.get(url).json()
        self.assertTrue(complete["valid"])
        self.assertEqual(complete["observed_sessions"], 3)
        self.assertEqual(complete["missing_sessions"], [])
        self.assertNotEqual(complete["snapshot_sha256"], report["snapshot_sha256"])

        self.assertEqual(
            self.client.get(
                "/api/market-data/SPY/quality?start=2024-01-04&end=2024-01-02"
            ).status_code,
            422,
        )

    def test_market_data_quality_reports_non_session_bars(self):
        bars = (
            _reviewed_tiingo_bar("SPY", date(2024, 1, 2)),
            _reviewed_tiingo_bar("SPY", date(2024, 1, 6), 11, 13, 10, 12, 110),
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        response = self.client.get("/api/market-data/SPY/quality?start=2024-01-02&end=2024-01-06")
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertFalse(report["valid"])
        self.assertEqual(report["unexpected_sessions"], ["2024-01-06"])
        self.assertEqual(report["missing_sessions"], ["2024-01-03", "2024-01-04", "2024-01-05"])

    def test_market_data_quality_counts_corporate_action_statuses(self):
        bars = (
            _reviewed_tiingo_bar("SPY", date(2024, 1, 2)),
            _reviewed_tiingo_bar(
                "SPY", date(2024, 1, 3),
                corporate_actions_status="snapshot",
            ),
            _reviewed_tiingo_bar(
                "SPY", date(2024, 1, 4),
                corporate_actions_status="verified",
            ),
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        response = self.client.get(
            "/api/market-data/SPY/quality?start=2024-01-02&end=2024-01-04"
        )
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertTrue(report["valid"])
        self.assertEqual(
            report["corporate_actions_status_counts"],
            {"unknown": 1, "snapshot": 1, "verified": 1},
        )

    def test_market_data_quality_withholds_unapproved_local_diagnostics(self):
        reviews = (
            _versioned_rights_review(
                json.loads(TIINGO_REVIEW), local_visualization_allowed=False
            ),
            _versioned_rights_review(
                json.loads(TIINGO_REVIEW), derived_artifacts_allowed=False
            ),
        )
        bars = tuple(
            _reviewed_tiingo_bar(
                symbol,
                date(2024, 1, 2),
                review=review,
            )
            for symbol, review in zip(("AAA", "BBB"), reviews, strict=True)
        )
        with ParquetMarketDataStore(
            Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        ) as store:
            store.put(bars)

        for symbol in ("AAA", "BBB"):
            with self.subTest(symbol=symbol):
                response = self.client.get(
                    f"/api/market-data/{symbol}/quality?start=2024-01-02&end=2024-01-02"
                )
                self.assertEqual(response.status_code, 403, response.text)
                self.assertNotIn("snapshot_sha256", response.text)

    def test_synthetic_demo_is_idempotent_and_returns_complete_pit_strategy(self):
        url = "/api/market-data/demo?symbol=QQQ&start=2024-01-08&end=2024-01-12"
        first = self.client.post(url)
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(url)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()["strategy"]["id"], second.json()["strategy"]["id"])
        strategy = first.json()["strategy"]
        self.assertEqual(strategy["version"], 1)
        config = strategy["config"]
        self.assertEqual(config["max_weight"], 0.2)
        warmup = xnys_sessions(
            previous_xnys_session(date(2024, 1, 8)) - timedelta(days=365), date(2024, 1, 7)
        )[-200:]
        expected = xnys_sessions(warmup[0], next_xnys_session(date(2024, 1, 12)))
        self.assertEqual(
            set(config["eligible_symbols_by_session"]), {day.isoformat() for day in expected}
        )
        self.assertEqual(first.json()["row_count"], len(expected) * 2)
        bars = self.client.get("/api/market-data/QQQ?start=2024-01-08&end=2024-01-12").json()
        self.assertTrue(bars)
        self.assertTrue(
            all((bar["provider"], bar["license"]) == ("synthetic", "generated") for bar in bars)
        )
        self.assertTrue(all(bar["data_origin"] == "synthetic_generated" for bar in bars))
        benchmark_bars = self.client.get(
            "/api/market-data/SPY?start=2024-01-08&end=2024-01-12"
        ).json()
        self.assertTrue(all(bar["adjusted_close"] == bar["close"] for bar in benchmark_bars))
        expected_provenance_json = verifiable_synthetic_daily_bars(
            ("QQQ", "SPY"), expected, seed=2026
        )[0].synthetic_provenance_json
        self.assertTrue(
            all(
                bar["synthetic_provenance_json"] == expected_provenance_json
                for bar in (*bars, *benchmark_bars)
            )
        )

    def test_synthetic_demo_fails_closed_before_writing_on_market_data_collision(self):
        start, end = date(2024, 1, 8), date(2024, 1, 12)
        collision = DailyOHLCV("QQQ", start, 10, 12, 9, 11, 100, "Tiingo", "provider")
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put((collision,))
        response = self.client.post(
            "/api/market-data/demo?symbol=QQQ&start=2024-01-08&end=2024-01-12"
        )
        self.assertEqual(response.status_code, 409, response.text)
        with ParquetMarketDataStore(database) as store:
            self.assertEqual(store.get_daily("QQQ", start, end), (collision,))
            self.assertEqual(store.get_daily("SPY", start, end), ())
        self.assertEqual(self.client.get("/api/strategies").json(), [])

    def test_synthetic_demo_strategy_name_collision_preflights_market_data(self):
        self.client.post(
            "/api/strategies",
            json={"name": "Synthetic momentum demo QQQ 2024-01-08 to 2024-01-12"},
        )
        response = self.client.post(
            "/api/market-data/demo?symbol=QQQ&start=2024-01-08&end=2024-01-12"
        )
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            self.client.get("/api/market-data/QQQ?start=2024-01-08&end=2024-01-12").json(), []
        )
        self.assertEqual(
            self.client.get("/api/market-data/SPY?start=2024-01-08&end=2024-01-12").json(), []
        )

    def test_strategy_read_update_version_and_soft_delete(self):
        created = self.client.post(
            "/api/strategies", json={"name": "Trend", "config": {"window": 10}}
        )
        strategy_id = created.json()["id"]
        self.assertEqual(self.client.get(f"/api/strategies/{strategy_id}").status_code, 200)

        updated = self.client.patch(
            f"/api/strategies/{strategy_id}",
            json={"name": "Trend v2", "description": "Updated", "config": {"window": 20}},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["name"], "Trend v2")
        self.assertEqual(updated.json()["config"], {"window": 20})
        self.assertEqual(updated.json()["version"], 2)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            versions = session.scalars(
                select(StrategyVersion).order_by(StrategyVersion.version)
            ).all()
            self.assertEqual([version.version for version in versions], [1, 2])

        self.assertEqual(self.client.delete(f"/api/strategies/{strategy_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/strategies").json(), [])
        self.assertEqual(self.client.delete("/api/strategies/999").status_code, 404)
        self.assertEqual(
            self.client.patch(f"/api/strategies/{strategy_id}", json={"name": " "}).status_code,
            404,
        )

    def test_default_etf_universe_metadata_and_point_in_time_membership(self):
        metadata = self.client.get("/api/universes/default")
        self.assertEqual(metadata.status_code, 200, metadata.text)
        body = metadata.json()
        self.assertEqual(body, default_etf_universe_snapshot())
        self.assertEqual(body["universe_id"], DEFAULT_ETF_UNIVERSE_ID)
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["default_max_weight"], 0.20)
        self.assertIn("no claim", body["note"])
        self.assertEqual(
            [(item["symbol"], item["inception_date"]) for item in body["instruments"]],
            [
                ("SPY", "1993-01-22"),
                ("IWM", "2000-05-22"),
                ("EFA", "2001-08-14"),
                ("EEM", "2003-04-07"),
                ("TLT", "2002-07-22"),
                ("AGG", "2003-09-22"),
            ],
        )

        before = self.client.get(
            "/api/universes/default/eligibility", params={"as_of": "2002-07-19"}
        )
        after = self.client.get(
            "/api/universes/default/eligibility", params={"as_of": "2002-07-22"}
        )
        self.assertEqual(before.status_code, 200, before.text)
        self.assertEqual(after.status_code, 200, after.text)
        self.assertEqual(after.json()["version"], 1)
        self.assertEqual(before.json()["symbols"], ["EFA", "IWM", "SPY"])
        self.assertEqual(after.json()["symbols"], ["EFA", "IWM", "SPY", "TLT"])
        self.assertEqual(
            self.client.get(
                "/api/universes/default/eligibility", params={"as_of": "2002-07-20"}
            ).status_code,
            422,
        )

    def test_default_universe_strategy_config_preserves_manual_membership_contract(self):
        default = main._validated_strategy_config({"universe_id": "core-etfs-v1"})
        self.assertEqual(default["universe_id"], "core-etfs-v1")
        self.assertEqual(default["max_weight"], 0.20)
        self.assertEqual(default["availability_policy"], "reconstructed_assumption")
        self.assertEqual(default["signal_cutoff_time"], "19:00")
        self.assertNotIn("eligible_symbols_by_session", default)
        self.assertEqual(main._validated_strategy_config(default), default)
        for availability_config in (
            {"availability_policy": "unknown"},
            {"availability_policy": "observed_receipt", "signal_cutoff_time": "15:59"},
            {"signal_cutoff_time": "19:0"},
        ):
            with (
                self.subTest(availability_config=availability_config),
                self.assertRaises(ValueError),
            ):
                main._validated_strategy_config(
                    {"universe_id": "core-etfs-v1", **availability_config}
                )
        with self.assertRaises(ValueError):
            main._validated_strategy_config({"universe_id": "unknown"})
        with self.assertRaises(ValueError):
            main._validated_strategy_config(
                {
                    "universe_id": "core-etfs-v1",
                    "eligibility_source": "operator",
                    "eligible_symbols_by_session": {},
                }
            )
        for sector_config in (
            {"sector_exposures_by_session": {}, "max_sector_exposure": 0.8},
            {"max_sector_exposure": 0.8},
            {"sector_exposures_by_session": {}},
        ):
            with self.subTest(sector_config=sector_config), self.assertRaises(ValueError):
                main._validated_strategy_config(
                    {
                        "universe_id": "core-etfs-v1",
                        "allocation_method": "mean_variance",
                        "risk_aversion": 1,
                        "turnover_penalty": 0,
                        **sector_config,
                    }
                )

        manual = main._validated_strategy_config(
            {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {"2024-01-02": ["bbb", "AAA"]},
            }
        )
        self.assertEqual(
            manual["eligible_symbols_by_session"], {"2024-01-02": ["AAA", "BBB"]}
        )
        self.assertEqual(manual["eligibility_source"], "fixture")

    def test_default_etf_backtest_result_records_versioned_universe_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            start, end = date(2024, 4, 1), date(2024, 4, 11)
            feature_sessions = (
                *xnys_sessions(
                    previous_xnys_session(start) - timedelta(days=365), start - timedelta(days=1)
                )[-200:],
                *xnys_sessions(start, end),
            )
            all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
            symbols = tuple(instrument.symbol for instrument in DEFAULT_ETF_INSTRUMENTS)
            bars = tuple(
                replace(
                    bar,
                    adjusted_open=bar.open,
                    adjusted_high=bar.high,
                    adjusted_low=bar.low,
                    adjusted_close=bar.close,
                    adjusted_volume=bar.volume,
                )
                for bar in verifiable_synthetic_daily_bars(symbols, all_sessions, seed=12)
            )
            with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                store.put(bars)

            strategy_config = main._validated_strategy_config(
                {"universe_id": DEFAULT_ETF_UNIVERSE_ID, "threshold": -1}
            )
            artifact_id = _execute_backtest(
                {
                    "parameters": {
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "initial_cash": 10_000,
                        "participation_rate": 0.01,
                        "commission_bps": 0,
                        "slippage_bps": 0,
                    },
                    "strategy_config": strategy_config,
                },
                settings,
            )
            artifact = BacktestArtifactStore(settings.backtests_dir).read(artifact_id)

        self.assertEqual(artifact["run_id"], artifact_id)
        self.assertTrue(artifact["result"]["daily"])
        self.assertEqual(
            artifact["manifest"]["parameters"]["universe_snapshot"],
            default_etf_universe_snapshot(),
        )
        self.assertEqual(
            artifact["manifest"]["data_availability"]["status"],
            "synthetic_only_not_market_evidence",
        )

    def test_observed_backtest_sizes_from_receipt_before_late_correction(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            start, end = date(2024, 4, 1), date(2024, 4, 5)
            feature_sessions = (
                *xnys_sessions(
                    previous_xnys_session(start) - timedelta(days=365),
                    start - timedelta(days=1),
                )[-200:],
                *xnys_sessions(start, end),
            )
            all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
            config = main._validated_strategy_config(
                {
                    "eligibility_source": "receipt cutoff fixture",
                    "eligible_symbols_by_session": {
                        session.isoformat(): ["AAA"] for session in feature_sessions
                    },
                    "availability_policy": "observed_receipt",
                    "signal_cutoff_time": "19:00",
                    "threshold": -1,
                }
            )
            observed_bars = tuple(
                replace(
                    bar,
                    provider="Tiingo",
                    license="local fixture",
                    rights_review_json=json.dumps(
                        json.loads(TIINGO_REVIEW_V2), sort_keys=True, separators=(",", ":")
                    ),
                    data_origin="provider_api",
                    retrieved_at=datetime.combine(
                        bar.session, datetime_time(19), ZoneInfo("America/New_York")
                    ),
                )
                for bar in verifiable_synthetic_daily_bars(
                    ("AAA", "SPY"), all_sessions, seed=92
                )
            )
            original = next(
                bar
                for bar in observed_bars
                if bar.symbol == "AAA" and bar.session == end
            )
            corrected_close = original.close * 1.5
            corrected = replace(
                original,
                close=corrected_close,
                high=max(original.high, corrected_close),
                adjusted_close=corrected_close,
                adjusted_high=max(original.adjusted_high, corrected_close),
                retrieved_at=datetime.combine(
                    end, datetime_time(20), ZoneInfo("America/New_York")
                ),
            )
            with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                store.put(observed_bars)
                store.put((corrected,))
            snapshot = {
                "parameters": {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "initial_cash": 10_000,
                    "participation_rate": 0.01,
                    "commission_bps": 0,
                    "slippage_bps": 0,
                },
                "strategy_config": config,
            }
            with patch("app.main._stored_bar_allows_v2_scopes", return_value=True):
                artifact_id = _execute_backtest(snapshot, settings)
            artifact = BacktestArtifactStore(settings.backtests_dir).read(artifact_id)

        self.assertEqual(
            artifact["manifest"]["data_availability"]["status"], "observed_receipt"
        )
        self.assertEqual(
            artifact["manifest"]["data_availability"]["signal_cutoff"],
            "19:00 America/New_York",
        )
        self.assertAlmostEqual(
            artifact["result"]["final_ledger"]["positions"]["AAA"],
            2_000 / original.close,
        )

    def test_backtest_and_supervised_session_share_point_in_time_membership_resolver(self):
        default = main._validated_strategy_config({"universe_id": "core-etfs-v1"})
        sessions = (date(1993, 1, 21), date(1993, 1, 22), date(2000, 5, 22))
        membership = main._strategy_membership_by_session(default, sessions)
        self.assertEqual(membership[sessions[0]], ())
        self.assertEqual(membership[sessions[1]], ("SPY",))
        self.assertEqual(membership[sessions[2]], ("IWM", "SPY"))

        manual = main._validated_strategy_config(
            {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {session.isoformat(): [] for session in sessions},
            }
        )
        self.assertEqual(
            main._strategy_membership_by_session(
                manual, sessions, "missing_eligibility_session"
            ),
            {session: () for session in sessions},
        )

    def test_backtest_submission_snapshots_latest_version_and_hides_errors(self):
        created = self.client.post(
            "/api/strategies",
            json={
                "name": "Trend",
                "config": {
                    "eligibility_source": "fixture",
                    "eligible_symbols_by_session": {},
                    "threshold": 0.4,
                },
            },
        ).json()
        self.client.patch(
            f"/api/strategies/{created['id']}",
            json={
                "config": {
                    "eligibility_source": "monkey/point-in-time",
                    "eligible_symbols_by_session": {},
                    "allocation_method": "mean_variance",
                    "risk_aversion": 2,
                    "turnover_penalty": 0.01,
                }
            },
        )
        private_error = "secret=private-token path=/private/quantlab/data traceback"
        with patch("app.main._execute_backtest", side_effect=RuntimeError(private_error)):
            with self.assertLogs("app.main", level="ERROR") as captured_logs:
                response = self.client.post(
                    "/api/backtests",
                    json={
                        "strategy_id": created["id"],
                        "start": "2024-01-02",
                        "end": "2024-01-05",
                        "initial_cash": 10000,
                        "participation_rate": 0.01,
                        "commission_bps": 1,
                        "slippage_bps": 2,
                    },
                )
                self.assertEqual(response.status_code, 202)
                job_id = response.json()["id"]
                for _ in range(100):
                    status = self.client.get(f"/api/backtests/{job_id}").json()
                    if status["status"] in {"failed", "completed"}:
                        break
                    time.sleep(0.02)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            job = session.get(BacktestJob, job_id)
            self.assertEqual(job.snapshot["parameters"]["strategy_version"], 2)
            self.assertEqual(
                job.snapshot["strategy_config"],
                {
                    "eligibility_source": "monkey/point-in-time",
                    "eligible_symbols_by_session": {},
                    "threshold": 0.0,
                    "max_weight": 0.2,
                    "allocation_method": "mean_variance",
                    "availability_policy": "reconstructed_assumption",
                    "signal_cutoff_time": "19:00",
                    "risk_aversion": 2.0,
                    "turnover_penalty": 0.01,
                    "min_cash_weight": 0.0,
                },
            )
        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["error"], "backtest failed; check data and strategy configuration")
        self.assertNotIn(private_error, str(status))
        self.assertNotIn("RuntimeError", str(status))
        self.assertIn(f"Backtest job {job_id} failed", "\n".join(captured_logs.output))
        self.assertIn("Traceback:", "\n".join(captured_logs.output))
        self.assertNotIn("private-token", "\n".join(captured_logs.output))
        self.assertNotIn("/private/quantlab/data", "\n".join(captured_logs.output))
        self.assertEqual(status["artifact_id"], None)

    def test_backtest_submission_recovers_persisted_artifact_after_api_restart(self):
        start, end = date(2024, 4, 1), date(2024, 4, 11)
        feature_sessions = (
            *xnys_sessions(
                previous_xnys_session(start) - timedelta(days=365), start - timedelta(days=1)
            )[-200:],
            *xnys_sessions(start, end),
        )
        all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
        bars = tuple(
            replace(
                bar,
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
            )
            for bar in verifiable_synthetic_daily_bars(("AAA", "SPY"), all_sessions, seed=12)
        )
        with ParquetMarketDataStore(
            Settings(Path(self.temp_dir.name)).market_data_dir / "market.duckdb"
        ) as store:
            store.put(bars)

        strategy = self.client.post(
            "/api/strategies",
            json={
                "name": "Synthetic persisted backtest",
                "config": {
                    "eligibility_source": "synthetic fixture",
                    "eligible_symbols_by_session": {
                        session.isoformat(): ["AAA"] for session in feature_sessions
                    },
                    "threshold": -1,
                },
            },
        ).json()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        artifact_dir = Settings(Path(self.temp_dir.name)).backtests_dir
        repo_root = Path(__file__).resolve().parents[3]
        report_path = Path(self.temp_dir.name) / "t046-crash-report.json"
        script_path = Path(self.temp_dir.name) / "t046-crash-after-publish.py"
        log_path = Path(self.temp_dir.name) / "t046-crash-after-publish.log"
        request_payload = {
            "strategy_id": strategy["id"],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "initial_cash": 10_000,
            "participation_rate": 0.01,
            "commission_bps": 0,
            "slippage_bps": 0,
        }
        child_source = textwrap.dedent(
            """
            import json
            import os
            import threading
            import time
            from pathlib import Path

            import app.credentials as credentials
            credentials._keychain_read = lambda _name: None
            import app.main as main
            from fastapi.testclient import TestClient
            from quantlab_core import BacktestArtifactStore
            from sqlalchemy import select
            from sqlalchemy.orm import Session

            report_path = Path(__REPORT_PATH__)
            request_payload = __REQUEST_PAYLOAD__
            settings = main.Settings.from_env()
            engine = None
            provider_calls = []

            def blocked_provider(name):
                def record_call(*args, **kwargs):
                    provider_calls.append(name)
                    raise RuntimeError("provider call is forbidden in this fixture")
                return record_call

            main.TiingoMarketDataProvider = blocked_provider("tiingo")
            main.AlpacaMarketDataProvider = blocked_provider("alpaca")
            main.AlpacaPaperBroker = blocked_provider("broker")

            before_write = []
            after_write = []
            published = threading.Event()
            hold_worker = threading.Event()
            original_write = BacktestArtifactStore.write

            def pause_after_publish(store, *args, on_run_id=None, **kwargs):
                def observe_run_id(run_id):
                    if on_run_id is not None:
                        on_run_id(run_id)
                    with Session(engine) as session:
                        job = session.scalar(
                            select(main.BacktestJob).where(
                                main.BacktestJob.artifact_id == run_id
                            )
                        )
                        before_write.append(
                            (
                                job.status if job is not None else None,
                                job.artifact_id if job is not None else None,
                                (settings.backtests_dir / f"{run_id}.json").exists(),
                            )
                        )

                run_id = original_write(
                    store, *args, on_run_id=observe_run_id, **kwargs
                )
                after_write.append(
                    (run_id, (settings.backtests_dir / f"{run_id}.json").is_file())
                )
                published.set()
                hold_worker.wait()
                return run_id

            BacktestArtifactStore.write = pause_after_publish
            with TestClient(main.app, client=("127.0.0.1", 12345)) as client:
                engine = main._engines[str(settings.database_path.resolve())]
                response = client.post("/api/backtests", json=request_payload)
                if response.status_code != 202:
                    raise RuntimeError(f"backtest submit failed: {response.status_code}")
                job_id = response.json()["id"]
                if not published.wait(timeout=20):
                    raise RuntimeError("worker did not publish artifact")
                status = client.get(f"/api/backtests/{job_id}")
                result = client.get(f"/api/backtests/{job_id}/result")
                export = client.get(f"/api/backtests/{job_id}/export")
                report = {
                    "job_id": job_id,
                    "before_write": before_write,
                    "after_write": after_write,
                    "status": status.json(),
                    "result_status": result.status_code,
                    "export_status": export.status_code,
                    "provider_calls": provider_calls,
                }
                temporary_report = report_path.with_suffix(".tmp")
                temporary_report.write_text(json.dumps(report), encoding="utf-8")
                os.replace(temporary_report, report_path)
                time.sleep(60)
            """
        ).replace(
            "__REPORT_PATH__", repr(str(report_path))
        ).replace(
            "__REQUEST_PAYLOAD__", repr(request_payload)
        )
        script_path.write_text(child_source, encoding="utf-8")

        self.client.__exit__(None, None, None)
        process = None
        report = None
        pre_recovery_state = None
        child_env = os.environ.copy()
        child_env["QUANTLAB_DATA_DIR"] = self.temp_dir.name
        child_env["PYTHONPATH"] = os.pathsep.join(
            path
            for path in (
                str(repo_root / "apps" / "api"),
                str(repo_root / "packages" / "quantlab_core" / "src"),
                child_env.get("PYTHONPATH", ""),
            )
            if path
        )
        try:
            with log_path.open("wb") as log:
                process = subprocess.Popen(
                    [sys.executable, str(script_path)],
                    cwd=repo_root,
                    env=child_env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                deadline = time.monotonic() + 30
                while not report_path.is_file() and process.poll() is None:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
                if report_path.is_file():
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                else:
                    self.fail(
                        "crash subprocess failed to publish its report: "
                        + log_path.read_text(encoding="utf-8")
                    )
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
            if report is not None:
                with Session(engine) as session:
                    job = session.get(BacktestJob, report["job_id"])
                    pre_recovery_state = (job.status, job.artifact_id)
            self.client = TestClient(app, client=("127.0.0.1", 12345))
            self.client.__enter__()

        self.assertIsNotNone(report)
        job_id = report["job_id"]
        artifact_id = report["before_write"][0][1]
        self.assertRegex(artifact_id, r"^[0-9a-f]{64}$")
        self.assertEqual(report["before_write"], [["running", artifact_id, False]])
        self.assertEqual(report["after_write"], [[artifact_id, True]])
        self.assertEqual(
            (report["status"]["status"], report["status"]["artifact_id"]),
            ("running", None),
        )
        self.assertEqual(report["result_status"], 409)
        self.assertEqual(report["export_status"], 409)
        self.assertEqual(report["provider_calls"], [])
        self.assertEqual(pre_recovery_state, ("running", artifact_id))
        saved_artifact = BacktestArtifactStore(artifact_dir).read(artifact_id)
        self.assertEqual(saved_artifact["run_id"], artifact_id)
        self.assertEqual(saved_artifact["manifest"]["provider_labels"], ["synthetic"])
        self.assertEqual(saved_artifact["manifest"]["data_origins"], ["synthetic_generated"])
        self.assertTrue(saved_artifact["result"]["daily"])
        restarted_status = self.client.get(f"/api/backtests/{job_id}")
        self.assertEqual(restarted_status.status_code, 200, restarted_status.text)
        self.assertEqual(restarted_status.json()["status"], "completed")
        self.assertEqual(restarted_status.json()["artifact_id"], artifact_id)
        result = self.client.get(f"/api/backtests/{job_id}/result")
        export = self.client.get(f"/api/backtests/{job_id}/export")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(export.status_code, 200, export.text)
        self.assertEqual(result.json(), saved_artifact)
        self.assertEqual(export.json(), saved_artifact)
        self.assertEqual(result.json()["run_id"], artifact_id)

        with Session(engine) as session:
            self.assertEqual(session.scalars(select(BrokerOrderIntent)).all(), [])
            self.assertEqual(session.scalars(select(SimulatedAccount)).all(), [])
            self.assertEqual(session.scalars(select(MarketDataIngestionJob)).all(), [])
            portfolio_target_tables = [
                table
                for table in main.Base.metadata.tables.values()
                if "portfolio" in table.name.casefold() and "target" in table.name.casefold()
            ]
            self.assertEqual(
                [
                    row
                    for table in portfolio_target_tables
                    for row in session.execute(select(table))
                ],
                [],
            )

    def test_baseline_backtest_checks_market_rights_before_features_and_artifacts(self):
        start, end = date(2025, 1, 2), date(2025, 1, 3)
        feature_sessions = (
            *xnys_sessions(
                previous_xnys_session(start) - timedelta(days=365), start - timedelta(days=1)
            )[-200:],
            *xnys_sessions(start, end),
        )
        config = {
            "eligibility_source": "fixture",
            "eligible_symbols_by_session": {
                session.isoformat(): [] for session in feature_sessions
            },
            "allocation_method": "equal_weight",
        }
        settings = Settings(Path(self.temp_dir.name))
        unreviewed = DailyOHLCV(
            "SPY", start, 10, 12, 9, 11, 100, "Tiingo", "legacy",
            data_origin="provider_api",
        )
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            store.put((unreviewed,))
        artifacts_before = (
            set(settings.backtests_dir.glob("*"))
            if settings.backtests_dir.exists()
            else set()
        )

        snapshot = {
            "parameters": {"start": start.isoformat(), "end": end.isoformat()},
            "strategy_config": config,
        }
        with (
            patch("app.main.build_point_in_time_features") as build_features,
            self.assertRaisesRegex(
                ValueError, "backtest input data rights are not affirmative"
            ),
        ):
            _execute_backtest(snapshot, settings)

        build_features.assert_not_called()
        artifacts_after = (
            set(settings.backtests_dir.glob("*"))
            if settings.backtests_dir.exists()
            else set()
        )
        self.assertEqual(artifacts_after, artifacts_before)

    def test_backtest_api_rejects_incomplete_corporate_action_snapshot(self):
        start, end = date(2024, 4, 1), date(2024, 4, 11)
        feature_sessions = (
            *xnys_sessions(
                previous_xnys_session(start) - timedelta(days=365), start - timedelta(days=1)
            )[-200:],
            *xnys_sessions(start, end),
        )
        all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
        bars = [
            replace(
                bar,
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
                corporate_actions_status="snapshot",
            )
            for bar in verifiable_synthetic_daily_bars(("AAA", "SPY"), all_sessions, seed=12)
        ]
        settings = Settings(Path(self.temp_dir.name))
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            store.put(bars)

        strategy = self.client.post(
            "/api/strategies",
            json={
                "name": "Snapshot action guard",
                "config": {
                    "eligibility_source": "fixture",
                    "eligible_symbols_by_session": {
                        session.isoformat(): ["AAA"] for session in feature_sessions
                    },
                    "threshold": -1,
                },
            },
        ).json()
        response = self.client.post(
            "/api/backtests",
            json={
                "strategy_id": strategy["id"],
                "start": start.isoformat(),
                "end": end.isoformat(),
                "initial_cash": 10_000,
                "participation_rate": 0.01,
                "commission_bps": 0,
                "slippage_bps": 0,
            },
        )
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["id"]
        for _ in range(100):
            status = self.client.get(f"/api/backtests/{job_id}").json()
            if status["status"] in {"failed", "completed"}:
                break
            time.sleep(0.02)

        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["error"], "backtest failed; check data and strategy configuration")
        self.assertIsNone(status["artifact_id"])

    def test_backtest_rejects_unknown_and_malformed_strategy_config(self):
        configs = (
            {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {},
                "api_token": "must not be copied",
            },
            {"eligibility_source": "fixture", "eligible_symbols_by_session": {"2024-1-02": []}},
            {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {"2024-01-02": ["spy", "SPY"]},
            },
            {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {},
                "allocation_method": "mean_variance",
                "risk_aversion": 1.0,
            },
            {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {},
                "allocation_method": "mean_variance",
                "risk_aversion": 1.0,
                "turnover_penalty": 0.0,
                "max_sector_exposure": 0.8,
                "sector_exposures_by_session": {},
            },
        )
        for config in configs:
            with self.subTest(config=config):
                strategy = self.client.post(
                    "/api/strategies", json={"name": "Invalid input", "config": config}
                ).json()
                response = self.client.post(
                    "/api/backtests",
                    json={
                        "strategy_id": strategy["id"],
                        "start": "2024-01-02",
                        "end": "2024-01-05",
                        "initial_cash": 10000,
                        "participation_rate": 0.01,
                        "commission_bps": 1,
                        "slippage_bps": 2,
                    },
                )
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("must not be copied", response.text)

    def test_model_backtest_rechecks_v1_rights_and_keeps_local_scope_action_specific(self):
        def stored_model(manifest, registry_version, *, create_registration=True):
            registered_manifest = self.client.post(
                "/api/training-dataset-manifests", json=manifest
            )
            self.assertEqual(registered_manifest.status_code, 201, registered_manifest.text)
            bundle = _valid_model_bundle(registered_manifest.json()["sha256"], provider="tiingo")
            artifact_id, bundle_manifest = main.ModelBundleStore(
                Settings.from_env().models_dir
            ).import_bundle(bundle)
            engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
            if create_registration:
                with Session(engine) as session:
                    session.add(
                        ModelRegistration(
                            artifact_id=artifact_id,
                            target=bundle_manifest["target"],
                            model_type=bundle_manifest["model_type"],
                            bundle_version=bundle_manifest["model_version"],
                            feature_columns=bundle_manifest["feature_columns"],
                            validation_mse=bundle_manifest["validation_mse"],
                            registry_version=registry_version,
                            provenance_verified=False,
                            created_at=datetime.now(timezone.utc),
                        )
                    )
                    session.commit()
            return artifact_id, bundle_manifest

        def submit(artifact_id, name):
            strategy = self.client.post(
                "/api/strategies",
                json={
                    "name": name,
                    "config": {
                        "eligibility_source": "fixture",
                        "eligible_symbols_by_session": {},
                        "threshold": -1,
                        "model_artifact_id": artifact_id,
                    },
                },
            )
            self.assertEqual(strategy.status_code, 201, strategy.text)
            return self.client.post(
                "/api/backtests",
                json={
                    "strategy_id": strategy.json()["id"],
                    "start": "2025-07-01",
                    "end": "2025-07-07",
                    "initial_cash": 10000,
                    "participation_rate": 0.01,
                    "commission_bps": 0,
                    "slippage_bps": 0,
                },
            )

        legacy_id, legacy_manifest = stored_model(self._dataset_manifest(), 1)
        self.assertEqual(
            self.client.post(f"/api/models/{legacy_id}/register").status_code, 422
        )
        rejected = submit(legacy_id, "Legacy model backtest")
        self.assertEqual(rejected.status_code, 422, rejected.text)
        legacy_snapshot = {
            "parameters": {"start": "2025-07-01", "end": "2025-07-07"},
            "strategy_config": {
                "eligibility_source": "fixture",
                "eligible_symbols_by_session": {},
                "threshold": -1,
                "model_artifact_id": legacy_id,
            },
            "model_registration": {
                "artifact_id": legacy_id,
                "target": legacy_manifest["target"],
                "model_type": legacy_manifest["model_type"],
                "bundle_version": legacy_manifest["model_version"],
                "feature_columns": legacy_manifest["feature_columns"],
                "registry_version": 1,
                "dataset_provider": "tiingo",
                "dataset_manifest_sha256": legacy_manifest["training_job"]["dataset"][
                    "manifest_sha256"
                ],
                "dataset_license_review": legacy_manifest["training_job"]["dataset"].get(
                    "license_review"
                ),
            },
        }
        with self.assertRaises(main.HTTPException) as caught:
            _execute_backtest(legacy_snapshot, Settings(Path(self.temp_dir.name)))
        self.assertEqual(caught.exception.status_code, 422)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            self.assertEqual(session.query(BacktestJob).count(), 0)

        local_manifest = self._dataset_manifest_v2()
        local_manifest["license_review"]["local_visualization_allowed"] = True
        local_manifest["license_review"]["cloud_processing_allowed"] = False
        local_id, _ = stored_model(local_manifest, 2, create_registration=False)
        local_registration = self.client.post(f"/api/models/{local_id}/register")
        self.assertEqual(local_registration.status_code, 201, local_registration.text)
        self.assertEqual(local_registration.json()["registry_version"], 2)
        accepted = submit(local_id, "Local model backtest")
        self.assertEqual(accepted.status_code, 202, accepted.text)
        with Session(engine) as session:
            self.assertEqual(session.query(BacktestJob).count(), 1)

    def test_registered_model_backtest_is_exact_and_out_of_sample(self):
        training_manifest = self._dataset_manifest_v2()
        training_manifest["license_review"]["local_visualization_allowed"] = True
        dataset_manifest_sha256 = hashlib.sha256(
            (json.dumps(training_manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        ).hexdigest()
        bundle = _valid_model_bundle(dataset_manifest_sha256, provider="tiingo")
        artifact_id = hashlib.sha256(bundle).hexdigest()
        imported = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 409, imported.text)
        self.assertFalse((Path(self.temp_dir.name) / "models" / f"{artifact_id}.qmodel").exists())
        manifest_response = self.client.post(
            "/api/training-dataset-manifests", json=training_manifest
        )
        self.assertEqual(manifest_response.status_code, 201, manifest_response.text)
        self.assertEqual(manifest_response.json()["sha256"], dataset_manifest_sha256)
        imported = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201)
        self.assertEqual(imported.json()["artifact_id"], artifact_id)
        registered = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(registered.status_code, 201)

        def submit(config, start="2025-07-01"):
            strategy = self.client.post(
                "/api/strategies", json={"name": "Model selection", "config": config}
            ).json()
            return self.client.post(
                "/api/backtests",
                json={
                    "strategy_id": strategy["id"],
                    "start": start,
                    "end": "2025-07-07",
                    "initial_cash": 10000,
                    "participation_rate": 0.01,
                    "commission_bps": 0,
                    "slippage_bps": 0,
                },
            )

        base_config = {
            "eligibility_source": "fixture",
            "eligible_symbols_by_session": {},
            "threshold": -1,
        }
        self.assertEqual(submit({**base_config, "model_artifact_id": "f" * 64}).status_code, 422)
        config = {**base_config, "model_artifact_id": artifact_id}
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM training_dataset_manifests WHERE sha256 = :sha"),
                {"sha": dataset_manifest_sha256},
            )
        missing_manifest = submit(config)
        self.assertEqual(missing_manifest.status_code, 409, missing_manifest.text)
        with Session(engine) as session:
            self.assertEqual(session.query(BacktestJob).count(), 0)
        manifest_response = self.client.post(
            "/api/training-dataset-manifests", json=training_manifest
        )
        self.assertEqual(manifest_response.status_code, 201, manifest_response.text)
        self.assertEqual(manifest_response.json()["sha256"], dataset_manifest_sha256)
        with Session(engine) as session:
            registration = session.get(ModelRegistration, artifact_id)
            registration.target = "unsupported_target"
            session.commit()
        self.assertEqual(submit(config).status_code, 422)
        with Session(engine) as session:
            session.get(ModelRegistration, artifact_id).target = (
                "absolute_five_session_open_to_open_return"
            )
            session.commit()
        with Session(engine) as session:
            session.get(ModelRegistration, artifact_id).validation_mse = 0.003
            session.commit()
        self.assertEqual(submit(config).status_code, 422)
        with Session(engine) as session:
            session.get(ModelRegistration, artifact_id).validation_mse = 0.0025
            session.commit()
        for invalid_start in ("2025-01-09", "2025-01-13", "2025-01-10", "2025-06-30"):
            with self.subTest(start=invalid_start):
                self.assertEqual(submit(config, start=invalid_start).status_code, 422)
        with Session(engine) as session:
            self.assertEqual(session.query(BacktestJob).count(), 0)

        start, end = date(2025, 7, 1), date(2025, 7, 7)
        feature_sessions = (
            *xnys_sessions(
                previous_xnys_session(start) - timedelta(days=365), start - timedelta(days=1)
            )[-200:],
            *xnys_sessions(start, end),
        )
        membership = {session.isoformat(): ["AAA"] for session in feature_sessions}
        all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
        bars = tuple(
            replace(
                bar,
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
            )
            for bar in verifiable_synthetic_daily_bars(
                ("AAA", "SPY"), all_sessions, seed=12
            )
        )
        settings = Settings(Path(self.temp_dir.name))
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            store.put(bars)
        response = submit({**config, "eligible_symbols_by_session": membership})
        self.assertEqual(response.status_code, 202, response.text)
        with Session(engine) as session:
            snapshot = session.get(BacktestJob, response.json()["id"]).snapshot
        unreviewed_snapshot = {
            **snapshot,
            "model_registration": {
                **snapshot["model_registration"],
                "dataset_license_review": None,
            },
        }
        with self.assertRaisesRegex(ValueError, "dataset rights review"):
            _execute_backtest(unreviewed_snapshot, settings)
        self.assertEqual(snapshot["model_registration"]["holdout_end"], "2025-06-30")
        for invalid_start in ("2025-01-09", "2025-01-13", "2025-01-10", "2025-06-30"):
            with self.subTest(worker_start=invalid_start):
                invalid_snapshot = {
                    **snapshot,
                    "parameters": {**snapshot["parameters"], "start": invalid_start},
                }
                with self.assertRaisesRegex(ValueError, "strictly after model final holdout"):
                    _execute_backtest(invalid_snapshot, settings)
        mismatched_holdout = {
            **snapshot,
            "model_registration": {
                **snapshot["model_registration"],
                "holdout_end": "2025-06-29",
            },
        }
        with self.assertRaisesRegex(ValueError, "final holdout does not match"):
            _execute_backtest(mismatched_holdout, settings)
        legacy_snapshot = {
            **snapshot,
            "model_registration": {
                key: value
                for key, value in snapshot["model_registration"].items()
                if key != "holdout_end"
            },
        }
        legacy_in_holdout = {
            **legacy_snapshot,
            "parameters": {**legacy_snapshot["parameters"], "start": "2025-01-13"},
        }
        with self.assertRaisesRegex(ValueError, "strictly after model final holdout"):
            _execute_backtest(legacy_in_holdout, settings)
        legacy_artifact = BacktestArtifactStore(settings.backtests_dir).read(
            _execute_backtest(legacy_snapshot, settings)
        )
        self.assertEqual(legacy_artifact["result"]["daily"][0]["session"], "2025-07-01")
        self.assertTrue(legacy_artifact["result"]["daily"])
        artifact = _execute_backtest(snapshot, settings)
        saved_artifact = BacktestArtifactStore(settings.backtests_dir).read(artifact)
        manifest = saved_artifact["manifest"]
        params = manifest["parameters"]
        self.assertEqual(params["model_artifact_id"], artifact_id)
        self.assertEqual(params["model_target"], "absolute_five_session_open_to_open_return")
        self.assertEqual(params["model_type"], "ridge")
        self.assertEqual(params["model_registry_version"], 1)
        self.assertFalse(params["model_provenance_verified"])
        self.assertEqual(params["benchmark_forecast_model"], "momentum_baseline")
        self.assertEqual(params["model_dataset_provider"], "tiingo")
        self.assertEqual(params["model_dataset_manifest_sha256"], dataset_manifest_sha256)
        self.assertEqual(params["model_dataset_manifest"], training_manifest)
        self.assertEqual(
            params["model_dataset_license_review"], training_manifest["license_review"]
        )
        self.assertEqual(manifest["provider_labels"], ["synthetic"])
        self.assertEqual(manifest["data_origins"], ["synthetic_generated"])
        self.assertTrue(saved_artifact["result"]["daily"])
        signal = manifest["events"][0]["signals"][0]
        self.assertAlmostEqual(signal["expected_absolute_return_5d"], 0.05)
        self.assertAlmostEqual(
            signal["expected_excess_return_5d"],
            signal["expected_absolute_return_5d"] - signal["expected_benchmark_return_5d"],
        )

        alpaca_manifest = self._alpaca_dataset_manifest()
        alpaca_manifest["license_review"] = _versioned_rights_review(
            alpaca_manifest["license_review"], local_visualization_allowed=True
        )
        # Fixture-only provider labels exercise metadata propagation, not provenance claims.
        alpaca_manifest["license_review"]["provider_plan"] = "test fixture; no provenance claim"
        alpaca_manifest_sha256 = hashlib.sha256(
            (json.dumps(alpaca_manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        ).hexdigest()
        alpaca_registered_manifest = self.client.post(
            "/api/training-dataset-manifests", json=alpaca_manifest
        )
        self.assertEqual(
            alpaca_registered_manifest.status_code, 201, alpaca_registered_manifest.text
        )
        self.assertEqual(alpaca_registered_manifest.json()["sha256"], alpaca_manifest_sha256)
        alpaca_bundle = _valid_model_bundle(alpaca_manifest_sha256, provider="alpaca")
        alpaca_artifact_id = hashlib.sha256(alpaca_bundle).hexdigest()
        alpaca_imported = self.client.post(
            "/api/models/import",
            content=alpaca_bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(alpaca_imported.status_code, 201, alpaca_imported.text)
        self.assertEqual(
            self.client.post(f"/api/models/{alpaca_artifact_id}/register").status_code, 201
        )
        alpaca_config = {
            **config,
            "model_artifact_id": alpaca_artifact_id,
            "eligible_symbols_by_session": membership,
        }
        alpaca_response = submit(alpaca_config)
        self.assertEqual(alpaca_response.status_code, 202, alpaca_response.text)
        with Session(engine) as session:
            alpaca_snapshot = session.get(BacktestJob, alpaca_response.json()["id"]).snapshot
        unreviewed_alpaca_snapshot = {
            **alpaca_snapshot,
            "model_registration": {
                **alpaca_snapshot["model_registration"],
                "dataset_license_review": None,
            },
        }
        with self.assertRaisesRegex(ValueError, "dataset rights review"):
            _execute_backtest(unreviewed_alpaca_snapshot, settings)
        alpaca_backtest = _execute_backtest(alpaca_snapshot, settings)
        alpaca_artifact = BacktestArtifactStore(settings.backtests_dir).read(
            alpaca_backtest
        )
        alpaca_params = alpaca_artifact["manifest"]["parameters"]
        self.assertEqual(alpaca_params["model_dataset_provider"], "alpaca")
        self.assertEqual(alpaca_params["model_dataset_manifest_sha256"], alpaca_manifest_sha256)
        self.assertEqual(alpaca_params["model_dataset_manifest"], alpaca_manifest)
        self.assertEqual(
            alpaca_params["model_dataset_license_review"], alpaca_manifest["license_review"]
        )
        self.assertFalse(alpaca_params["model_provenance_verified"])

    def test_backtest_rejects_boolean_financial_inputs(self):
        strategy = self.client.post(
            "/api/strategies",
            json={
                "name": "Trend",
                "config": {"eligibility_source": "fixture", "eligible_symbols_by_session": {}},
            },
        ).json()
        response = self.client.post(
            "/api/backtests",
            json={
                "strategy_id": strategy["id"],
                "start": "2024-01-02",
                "end": "2024-01-05",
                "initial_cash": True,
                "participation_rate": 0.01,
                "commission_bps": 1,
                "slippage_bps": 2,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_mean_variance_backtest_uses_point_in_time_history_and_persists_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            start, end = date(2024, 4, 1), date(2024, 4, 11)
            feature_sessions = (
                *xnys_sessions(
                    previous_xnys_session(start) - timedelta(days=365),
                    start - timedelta(days=1),
                )[-200:],
                *xnys_sessions(start, end),
            )
            eligible = {session.isoformat(): ["AAA"] for session in feature_sessions}
            all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
            generated_sessions = tuple(
                sorted(set(all_sessions) | {date(2017, 1, 3), date(2017, 1, 4)})
            )
            bars = tuple(
                replace(
                    bar,
                    adjusted_open=bar.open,
                    adjusted_high=bar.high,
                    adjusted_low=bar.low,
                    adjusted_close=bar.close,
                    adjusted_volume=bar.volume,
                )
                for bar in verifiable_synthetic_daily_bars(
                    ("AAA", "SPY"), generated_sessions, seed=12
                )
            )
            by_symbol_session = {(bar.symbol, bar.session): bar for bar in bars}
            unused_history_bar = by_symbol_session[("AAA", date(2017, 1, 3))]
            used_history_bar = by_symbol_session[("AAA", date(2017, 1, 4))]
            with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                store.put(bars)
            snapshot = {
                "parameters": {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "initial_cash": 10_000,
                    "participation_rate": 0.01,
                    "commission_bps": 0,
                    "slippage_bps": 0,
                },
                "strategy_config": {
                    "eligibility_source": "fixture",
                    "eligible_symbols_by_session": eligible,
                    "threshold": -1,
                    "max_weight": 0.2,
                    "allocation_method": "mean_variance",
                    "risk_aversion": 1,
                    "turnover_penalty": 0,
                    "max_sector_exposure": 0.8,
                    "sector_exposures_by_session": {
                        "2024-04-05": {
                            "AAA": {"Technology": 1.0},
                            "ZZZ": {"Finance": 1.0},
                        }
                    },
                    "symbol_max_weights": {"AAA": 0.2, "ZZZ": 0.1},
                },
            }

            get_daily = ParquetMarketDataStore.get_daily
            requested_ranges = []

            def track_history(store, symbol, query_start, query_end):
                requested_ranges.append((symbol, query_start))
                return get_daily(store, symbol, query_start, query_end)

            def covariance_with_inputs(history_bars, expected):
                size = len(expected.values)
                matrix = [[0.00001 if i == j else 0 for j in range(size)] for i in range(size)]
                by_key = {(bar.symbol, bar.session): bar for bar in history_bars}
                return (
                    CovarianceEstimate(expected.signal_session, tuple(expected.values), matrix),
                    (by_key[("AAA", used_history_bar.session)],),
                )

            with (
                patch("app.main.ParquetMarketDataStore.get_daily", track_history),
                patch("app.main.estimate_5d_covariance_with_inputs", covariance_with_inputs),
            ):
                artifact_id = _execute_backtest(snapshot, settings)
            self.assertIn(("AAA", date(2017, 1, 1)), requested_ranges)
            artifact = BacktestArtifactStore(settings.backtests_dir).read(artifact_id)
            self.assertEqual(
                artifact["manifest"]["parameters"]["allocation_method"], "mean_variance"
            )
            self.assertAlmostEqual(artifact["manifest"]["events"][0]["weights"]["AAA"], 0.2)
            self.assertAlmostEqual(artifact["manifest"]["events"][0]["cash_weight"], 0.8)
            rebalance = artifact["manifest"]["events"][0]
            self.assertEqual(rebalance["actual_weights"], {})
            self.assertEqual(rebalance["actual_cash_weight"], 1.0)
            self.assertEqual(
                rebalance["optimizer_diagnostics"]["actual_sector_exposure"],
                {"Technology": 0.0},
            )
            self.assertEqual(
                rebalance["optimizer_diagnostics"]["sector_classifications"],
                {"AAA": {"Technology": 1.0}},
            )
            self.assertAlmostEqual(
                rebalance["optimizer_diagnostics"]["target_sector_exposure"]["Technology"],
                0.2,
                places=5,
            )
            self.assertAlmostEqual(
                rebalance["optimizer_diagnostics"]["turnover_fraction"], 0.2, places=5
            )
            self.assertGreaterEqual(rebalance["optimizer_diagnostics"]["expected_risk_5d"], 0)
            self.assertEqual(len(artifact["manifest"]["input_bars_sha256"]), 64)
            result_end = max(
                date.fromisoformat(event["execution_session"])
                for event in artifact["manifest"]["events"]
            )
            self.assertLess(result_end, end)
            expected_snapshot_bars = tuple(
                bar for bar in bars if min(feature_sessions) <= bar.session <= end
            )
            self.assertEqual(
                artifact["manifest"]["input_bars_sha256"],
                input_bars_sha256((*expected_snapshot_bars, used_history_bar)),
            )
            self.assertNotEqual(
                artifact["manifest"]["input_bars_sha256"],
                input_bars_sha256((*expected_snapshot_bars, used_history_bar, unused_history_bar)),
            )

    def test_recovery_completes_valid_artifact_and_fails_missing_artifacts(self):
        self.client.get("/api/health")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        artifact_dir = Settings(Path(self.temp_dir.name)).backtests_dir
        artifact_body = {"result": {}, "performance": {}}

        def canonical(value):
            return json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
            ).encode("utf-8")

        manifest = {
            "result_payload_sha256": hashlib.sha256(canonical(artifact_body)).hexdigest()
        }
        artifact_id = hashlib.sha256(canonical(manifest)).hexdigest()
        artifact = {"run_id": artifact_id, "manifest": manifest, **artifact_body}
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / f"{artifact_id}.json").write_bytes(canonical(artifact))
        invalid_manifest = {"result_payload_sha256": "0" * 64}
        invalid_id = hashlib.sha256(canonical(invalid_manifest)).hexdigest()
        invalid_artifact = {
            "run_id": invalid_id,
            "manifest": invalid_manifest,
            **artifact_body,
        }
        (artifact_dir / f"{invalid_id}.json").write_bytes(canonical(invalid_artifact))
        with Session(engine) as session:
            valid = BacktestJob(
                status="running",
                snapshot={},
                created_at=datetime.now(timezone.utc),
                artifact_id=artifact_id,
                completed_sessions=2,
                total_sessions=8,
            )
            missing = BacktestJob(
                status="running",
                snapshot={},
                created_at=datetime.now(timezone.utc),
                artifact_id="0" * 64,
            )
            invalid = BacktestJob(
                status="running",
                snapshot={},
                created_at=datetime.now(timezone.utc),
                artifact_id=invalid_id,
            )
            job = BacktestJob(status="running", snapshot={}, created_at=datetime.now(timezone.utc))
            ingestion = MarketDataIngestionJob(
                status="running",
                symbol="SPY",
                start=date(2024, 1, 1),
                end=date(2024, 1, 3),
                created_at=datetime.now(timezone.utc),
            )
            session.add_all([valid, missing, invalid, job, ingestion])
            session.commit()
            valid_id, missing_id, invalid_id, job_id, ingestion_id = (
                valid.id,
                missing.id,
                invalid.id,
                job.id,
                ingestion.id,
            )
        for pending_id in (valid_id, missing_id, invalid_id):
            running = self.client.get(f"/api/backtests/{pending_id}").json()
            self.assertEqual((running["status"], running["artifact_id"]), ("running", None))
            self.assertEqual(
                self.client.get(f"/api/backtests/{pending_id}/result").status_code, 409
            )
            self.assertEqual(
                self.client.get(f"/api/backtests/{pending_id}/export").status_code, 409
            )
        running_history = {
            row["id"]: row for row in self.client.get("/api/backtests?status=running").json()
        }
        self.assertIsNone(running_history[valid_id]["artifact_id"])
        self.client.__exit__(None, None, None)
        with TestClient(app) as restarted:
            recovered = restarted.get(f"/api/backtests/{valid_id}").json()
            self.assertEqual(
                (
                    recovered["status"],
                    recovered["phase"],
                    recovered["artifact_id"],
                    recovered["error"],
                    recovered["completed_sessions"],
                    recovered["total_sessions"],
                ),
                ("completed", "completed", artifact_id, None, 8, 8),
            )
            failed_missing = restarted.get(f"/api/backtests/{missing_id}").json()
            self.assertEqual(
                (
                    failed_missing["status"],
                    failed_missing["phase"],
                    failed_missing["artifact_id"],
                    failed_missing["error"],
                ),
                ("failed", "failed", None, "interrupted by restart"),
            )
            failed_invalid = restarted.get(f"/api/backtests/{invalid_id}").json()
            self.assertEqual(
                (
                    failed_invalid["status"],
                    failed_invalid["phase"],
                    failed_invalid["artifact_id"],
                    failed_invalid["error"],
                ),
                ("failed", "failed", None, "interrupted by restart"),
            )
            for failed_id in (missing_id, invalid_id):
                self.assertEqual(
                    restarted.get(f"/api/backtests/{failed_id}/result").status_code, 409
                )
                self.assertEqual(
                    restarted.get(f"/api/backtests/{failed_id}/export").status_code, 409
                )
            status = restarted.get(f"/api/backtests/{job_id}").json()
            self.assertEqual(status["status"], "failed")
            self.assertEqual(status["phase"], "failed")
            self.assertEqual(status["error"], "interrupted by restart")
            ingestion_status = restarted.get(f"/api/market-data/ingestions/{ingestion_id}").json()
            self.assertEqual(ingestion_status["status"], "failed")
            self.assertEqual(ingestion_status["error"], "interrupted by restart")
            self.client = restarted

    def test_backtest_history_keeps_active_jobs_visible_beyond_recent_limit(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
        with Session(engine) as session:
            active = BacktestJob(
                status="running",
                phase="simulating",
                snapshot={},
                created_at=created_at,
            )
            session.add(active)
            session.flush()
            active_id = active.id
            session.add_all(
                BacktestJob(
                    status="queued",
                    snapshot={},
                    created_at=created_at + timedelta(seconds=index + 1),
                )
                for index in range(55)
            )
            session.add_all(
                BacktestJob(
                    status="completed",
                    snapshot={},
                    created_at=created_at + timedelta(seconds=index + 56),
                )
                for index in range(55)
            )
            session.commit()

        jobs = self.client.get("/api/backtests").json()
        self.assertEqual(len(jobs), 100)
        active_job = next((job for job in jobs if job["id"] == active_id), None)
        self.assertIsNotNone(active_job)
        self.assertEqual(active_job["status"], "running")
        self.assertEqual(len(self.client.get("/api/backtests?limit=10").json()), 20)

    def test_completed_backtest_limit_keeps_latest_finish_visible(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        created_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
        with Session(engine) as session:
            long_running = BacktestJob(
                status="completed",
                snapshot={},
                created_at=created_at,
                finished_at=created_at + timedelta(days=2),
            )
            session.add(long_running)
            session.flush()
            long_running_id = long_running.id
            later_ids = []
            for index in range(51):
                job = BacktestJob(
                    status="completed",
                    snapshot={},
                    created_at=created_at + timedelta(seconds=index + 1),
                    finished_at=created_at + timedelta(days=1),
                )
                session.add(job)
                session.flush()
                later_ids.append(job.id)
            session.commit()

        latest_completed = self.client.get("/api/backtests?status=completed&limit=1").json()
        self.assertEqual([job["id"] for job in latest_completed], [long_running_id])
        recent_history = self.client.get("/api/backtests?limit=1").json()
        self.assertEqual([job["id"] for job in recent_history], [later_ids[-1]])

    def test_backtest_history_and_result_export_hide_strategy_snapshot(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        artifact = {
            "run_id": "a" * 64,
            "manifest": {
                "parameters": {"initial_cash": 1000},
                "provider_labels": ["synthetic"],
                "data_origins": ["synthetic_generated"],
                "operator_rights_attestations": [],
            },
            "result": {"daily": [], "final_ledger": {"fills": []}},
            "performance": {"strategy": {}, "benchmark": {}, "benchmark_equity": []},
        }
        with Session(engine) as session:
            completed = BacktestJob(
                status="completed",
                snapshot={
                    "parameters": {"strategy_id": 7, "strategy_version": 2},
                    "strategy_config": {"eligibility_source": "private-universe"},
                },
                created_at=datetime.now(timezone.utc),
                artifact_id=artifact["run_id"],
            )
            pending = BacktestJob(
                status="running",
                phase="simulating",
                completed_sessions=3,
                total_sessions=10,
                snapshot={"parameters": {"strategy_id": 8, "strategy_version": 1}},
                created_at=datetime.now(timezone.utc),
            )
            failed = BacktestJob(
                status="failed",
                snapshot={"parameters": {"strategy_id": 9, "strategy_version": 1}},
                created_at=datetime.now(timezone.utc),
                error="backtest failed; check data and strategy configuration",
            )
            session.add_all([completed, pending, failed])
            session.commit()
            completed_id, pending_id, failed_id = completed.id, pending.id, failed.id

        jobs = self.client.get("/api/backtests").json()
        self.assertEqual([job["id"] for job in jobs[:3]], [failed_id, pending_id, completed_id])
        completed_job = next(job for job in jobs if job["id"] == completed_id)
        self.assertEqual(completed_job["strategy_version"], 2)
        pending_job = next(job for job in jobs if job["id"] == pending_id)
        self.assertEqual(
            (
                pending_job["phase"],
                pending_job["completed_sessions"],
                pending_job["total_sessions"],
            ),
            ("simulating", 3, 10),
        )
        pending_detail = self.client.get(f"/api/backtests/{pending_id}").json()
        self.assertEqual(pending_detail["completed_sessions"], 3)
        completed_only = self.client.get("/api/backtests?status=completed&limit=1").json()
        self.assertEqual([job["id"] for job in completed_only], [completed_id])
        self.assertEqual(self.client.get("/api/backtests?status=unknown").status_code, 422)
        self.assertNotIn("strategy_config", str(jobs))
        self.assertEqual(self.client.get(f"/api/backtests/{pending_id}/result").status_code, 409)
        self.assertEqual(self.client.get(f"/api/backtests/{pending_id}/export").status_code, 409)
        self.assertEqual(self.client.get(f"/api/backtests/{failed_id}/result").status_code, 409)
        self.assertEqual(self.client.get(f"/api/backtests/{failed_id}/export").status_code, 409)

        with patch("app.main.BacktestArtifactStore.read", return_value=artifact):
            response = self.client.get(f"/api/backtests/{completed_id}/result")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), artifact)
            exported = self.client.get(f"/api/backtests/{completed_id}/export")
            self.assertEqual(exported.status_code, 200)
            disposition = exported.headers["content-disposition"]
            self.assertIn(f'filename="quantlab-backtest-{completed_id}.json"', disposition)
            self.assertEqual(exported.json(), artifact)

        with patch(
            "app.main.BacktestArtifactStore.read",
            side_effect=OSError("/Users/private/result.json"),
        ):
            unavailable = self.client.get(f"/api/backtests/{completed_id}/result")
            self.assertEqual(unavailable.status_code, 500)
            self.assertEqual(unavailable.json(), {"detail": "backtest result is unavailable"})
            self.assertNotIn("/Users/private", unavailable.text)

    def test_backtest_failure_codes_are_exact_and_user_safe(self):
        cases = (
            (
                "missing eligibility session",
                "backtest_missing_eligibility_session",
                "Add point-in-time eligibility snapshots for the run and required lookback "
                "sessions, then retry.",
            ),
            (
                "eligible symbol bars missing",
                "backtest_eligible_symbol_bars_missing",
                "Update OHLCV for all eligible symbols across the run and required lookback "
                "sessions, then retry.",
            ),
            (
                "SPY bars missing",
                "backtest_spy_bars_missing",
                "Update SPY benchmark OHLCV across the run and required lookback "
                "sessions, then retry.",
            ),
        )
        generic_error = "backtest failed; check data and strategy configuration"
        for internal_message, error_code, public_message in cases:
            with self.subTest(internal_message=internal_message):
                self.assertEqual(
                    main._backtest_failure_code(ValueError(internal_message)), error_code
                )
                self.assertEqual(main._backtest_error_message(error_code), public_message)
                self.assertEqual(
                    main._backtest_failure_code(ValueError(f"{internal_message}: token=private")),
                    generic_error,
                )

        private_error = "token=private-token path=/private/quantlab/data traceback"
        self.assertEqual(main._backtest_failure_code(RuntimeError(private_error)), generic_error)
        self.assertEqual(main._backtest_failure_code(ValueError(private_error)), generic_error)
        self.assertEqual(main._backtest_error_message(private_error), generic_error)

    def test_backtest_responses_sanitize_persisted_errors(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        private_error = "token=private-token path=/private/quantlab/data traceback"
        errors = (
            private_error,
            123,
            "backtest failed; check data and strategy configuration",
            "interrupted by restart",
            "backtest_missing_eligibility_session",
            "backtest_eligible_symbol_bars_missing",
            "backtest_spy_bars_missing",
            None,
        )
        with Session(engine) as session:
            jobs = [
                BacktestJob(
                    status="failed",
                    snapshot={},
                    created_at=datetime.now(timezone.utc),
                    error=error,
                )
                for error in errors
            ]
            session.add_all(jobs)
            session.commit()
            job_ids = [job.id for job in jobs]

        expected_errors = (
            "backtest failed; check data and strategy configuration",
            "backtest failed; check data and strategy configuration",
            "backtest failed; check data and strategy configuration",
            "interrupted by restart",
            (
                "Add point-in-time eligibility snapshots for the run and required lookback "
                "sessions, then retry."
            ),
            (
                "Update OHLCV for all eligible symbols across the run and required lookback "
                "sessions, then retry."
            ),
            (
                "Update SPY benchmark OHLCV across the run and required lookback "
                "sessions, then retry."
            ),
            None,
        )
        history = {job["id"]: job for job in self.client.get("/api/backtests").json()}
        for job_id, expected_error in zip(job_ids, expected_errors):
            self.assertEqual(history[job_id]["error"], expected_error)
            self.assertEqual(
                self.client.get(f"/api/backtests/{job_id}").json()["error"],
                expected_error,
            )
        self.assertNotIn(private_error, str(history))

    def test_backtest_progress_metadata_is_sanitized(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        valid_unknown_total = BacktestJob(
            status="running",
            phase="simulating",
            completed_sessions=0,
            total_sessions=None,
            snapshot={},
            created_at=datetime.now(timezone.utc),
        )
        invalid_progress = [
            BacktestJob(
                status="running",
                phase="simulating",
                completed_sessions=completed,
                total_sessions=total,
                snapshot={},
                created_at=datetime.now(timezone.utc),
            )
            for completed, total in ((-1, 10), (11, 10), (1, None), (0, 0))
        ]
        with Session(engine) as session:
            session.add_all([valid_unknown_total, *invalid_progress])
            session.commit()
            valid_id = valid_unknown_total.id
            invalid_ids = [job.id for job in invalid_progress]

        jobs_by_id = {job["id"]: job for job in self.client.get("/api/backtests").json()}
        valid_list_job = jobs_by_id[valid_id]
        self.assertEqual(
            (valid_list_job["completed_sessions"], valid_list_job["total_sessions"]),
            (0, None),
        )
        for job_id in invalid_ids:
            with self.subTest(job_id=job_id):
                list_job = jobs_by_id[job_id]
                detail_job = self.client.get(f"/api/backtests/{job_id}").json()
                self.assertEqual(
                    (list_job["completed_sessions"], list_job["total_sessions"]),
                    (None, None),
                )
                self.assertEqual(
                    (detail_job["completed_sessions"], detail_job["total_sessions"]),
                    (None, None),
                )

    def test_running_backtest_progress_is_visible_through_api(self):
        main._worker_stop.set()
        main._worker.join()

        start = end = date(2024, 4, 1)
        feature_sessions = (
            *xnys_sessions(
                previous_xnys_session(start) - timedelta(days=365), start - timedelta(days=1)
            )[-200:],
            start,
        )
        all_sessions = xnys_sessions(min(feature_sessions), next_xnys_session(end))
        bars = tuple(
            replace(
                bar,
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
            )
            for bar in verifiable_synthetic_daily_bars(("AAA", "SPY"), all_sessions, seed=12)
        )
        with ParquetMarketDataStore(
            Settings(Path(self.temp_dir.name)).market_data_dir / "market.duckdb"
        ) as store:
            store.put(bars)

        strategy = self.client.post(
            "/api/strategies",
            json={
                "name": "Progress API fixture",
                "config": {
                    "eligibility_source": "fixture",
                    "eligible_symbols_by_session": {
                        session.isoformat(): ["AAA"] for session in feature_sessions
                    },
                    "threshold": -1,
                },
            },
        ).json()
        queued = self.client.post(
            "/api/backtests",
            json={
                "strategy_id": strategy["id"],
                "start": start.isoformat(),
                "end": end.isoformat(),
                "initial_cash": 10_000,
                "participation_rate": 0.01,
                "commission_bps": 0,
                "slippage_bps": 0,
            },
        )
        self.assertEqual(queued.status_code, 202, queued.text)
        job_id = queued.json()["id"]

        stop, progress_reported, release_progress = Event(), Event(), Event()
        run_historical_backtest = main.run_historical_backtest
        measured_progress = []

        def pause_after_tenth_session(*args, **kwargs):
            def report_progress(completed, total):
                measured_progress.append((completed, total))
                args[6](completed, total)
                if completed == 10:
                    progress_reported.set()
                    if not release_progress.wait(timeout=10):
                        raise AssertionError("test did not release the paused backtest")

            return run_historical_backtest(*args[:6], report_progress, **kwargs)

        worker = Thread(target=_backtest_worker, args=(stop,), daemon=True)
        with patch("app.main.run_historical_backtest", side_effect=pause_after_tenth_session):
            worker.start()
            try:
                self.assertTrue(
                    progress_reported.wait(timeout=10), "backtest did not report measured progress"
                )
                detail = self.client.get(f"/api/backtests/{job_id}")
                self.assertEqual(detail.status_code, 200, detail.text)
                self.assertEqual(
                    (
                        detail.json()["status"],
                        detail.json()["phase"],
                        detail.json()["completed_sessions"],
                        detail.json()["total_sessions"],
                    ),
                    ("running", "simulating", *measured_progress[-1]),
                )
                listed = self.client.get("/api/backtests?status=running")
                self.assertEqual(listed.status_code, 200, listed.text)
                list_job = next(job for job in listed.json() if job["id"] == job_id)
                self.assertEqual(
                    (list_job["completed_sessions"], list_job["total_sessions"]),
                    measured_progress[-1],
                )
            finally:
                release_progress.set()
                stop.set()
                worker.join(timeout=15)

        self.assertFalse(worker.is_alive(), "backtest worker did not stop after release")
        completed = self.client.get(f"/api/backtests/{job_id}").json()
        self.assertEqual((completed["status"], completed["phase"]), ("completed", "completed"))

    def test_backtest_progress_metadata_rejects_malformed_values(self):
        for completed, total in ((True, 10), (1.5, 10), (1, True), (1, 10.5)):
            with self.subTest(completed=completed, total=total):
                job = SimpleNamespace(completed_sessions=completed, total_sessions=total)
                self.assertEqual(
                    main._backtest_progress_fields(job),
                    {"completed_sessions": None, "total_sessions": None},
                )

    def test_backtest_comparison_requires_matched_completed_runs(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        params = {
            "initial_cash": 1000.0,
            "participation_rate": 0.1,
            "commission_bps": 1.0,
            "slippage_bps": 2.0,
            "threshold": 0.01,
        }
        def artifact(run_id, **changes):
            manifest = {
                "input_bars_sha256": "a" * 64,
                "code_revision": "b" * 40,
                "shared_core_version": "1.0",
                "provider_labels": ["synthetic"],
                "data_origins": ["synthetic_generated"],
                "operator_rights_attestations": [],
                "parameters": params.copy(),
            }
            manifest.update(changes.pop("manifest", {}))
            return {
                "run_id": run_id,
                "manifest": manifest,
                "result": {"daily": [{"session": "2024-01-02"}]},
                "performance": {
                    "benchmark_equity": [{"session": "2024-01-02"}],
                    "strategy": {"total_return": 0.1},
                    "benchmark_relative_return": 0.02,
                    "tracking_error": 0.1,
                    "information_ratio": 0.2,
                },
                **changes,
            }
        records = {
            "a" * 64: artifact("a" * 64),
            "b" * 64: artifact(
                "b" * 64,
                manifest={"parameters": {**params, "threshold": 0.02}},
            ),
            "c" * 64: artifact(
                "c" * 64,
                manifest={"input_bars_sha256": "c" * 64},
            ),
            "d" * 64: artifact("d" * 64, manifest={"code_revision": "c" * 40}),
            "e" * 64: artifact("e" * 64, manifest={"shared_core_version": "2.0"}),
            "f" * 64: artifact("f" * 64, result={"daily": [{"session": "2024-01-03"}]}),
            "g" * 64: artifact(
                "g" * 64,
                performance={"benchmark_equity": [{"session": "2024-01-03"}]},
            ),
            "h" * 64: artifact(
                "h" * 64,
                manifest={"parameters": {**params, "commission_bps": 3.0}},
            ),
        }
        with Session(engine) as session:
            jobs = [
                BacktestJob(
                    status="completed",
                    snapshot={},
                    created_at=datetime.now(timezone.utc),
                    artifact_id=key,
                )
                for key in records
            ]
            pending = BacktestJob(
                status="running", snapshot={}, created_at=datetime.now(timezone.utc)
            )
            session.add_all([*jobs, pending])
            session.commit()
            ids = [job.id for job in jobs]
            pending_id = pending.id
        with patch("app.main.BacktestArtifactStore.read", side_effect=lambda key: records[key]):
            response = self.client.post("/api/backtests/compare", json={"run_ids": ids[:2]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["verification_status"], "descriptive")
            rows = response.json()["rows"]
            self.assertEqual([row["parameters"]["threshold"] for row in rows], [0.01, 0.02])
            for incompatible_id in ids[2:]:
                incompatible = self.client.post(
                    "/api/backtests/compare", json={"run_ids": [ids[0], incompatible_id]}
                )
                self.assertEqual(incompatible.status_code, 409)
            incomplete = self.client.post(
                "/api/backtests/compare", json={"run_ids": [ids[0], pending_id]}
            )
            self.assertEqual(incomplete.status_code, 409)
        missing = self.client.post(
            "/api/backtests/compare", json={"run_ids": [ids[0], 999999]}
        )
        self.assertEqual(missing.status_code, 404)
        too_few = self.client.post(
            "/api/backtests/compare", json={"run_ids": [ids[0]]}
        )
        self.assertEqual(too_few.status_code, 422)

    def test_backtest_reads_require_local_rights_and_export_redistribution(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        review = _versioned_rights_review(
            json.loads(TIINGO_REVIEW),
            cloud_processing_allowed=False,
            redistribution_allowed=False,
        )
        parameters = {
            "initial_cash": 1000.0,
            "participation_rate": 0.1,
            "commission_bps": 1.0,
            "slippage_bps": 2.0,
            "threshold": 0.01,
        }

        def artifact(run_id, rights_review):
            return {
                "run_id": run_id,
                "manifest": {
                    "input_bars_sha256": "a" * 64,
                    "code_revision": "b" * 40,
                    "shared_core_version": "1.0",
                    "provider_labels": ["Tiingo"],
                    "data_origins": ["provider_api"],
                    "operator_rights_attestations": [
                        {"status": "unverified", "review": rights_review}
                    ],
                    "parameters": parameters.copy(),
                },
                "result": {"daily": [{"session": "2024-01-02"}]},
                "performance": {
                    "benchmark_equity": [{"session": "2024-01-02"}],
                    "strategy": {"total_return": 0.1},
                    "benchmark_relative_return": 0.02,
                    "tracking_error": 0.1,
                    "information_ratio": 0.2,
                },
            }

        legacy = artifact("a" * 64, json.loads(TIINGO_REVIEW))
        cloud_denied = artifact("b" * 64, review)
        cloud_denied_second = artifact("c" * 64, review)
        artifacts = {
            artifact_value["run_id"]: artifact_value
            for artifact_value in (legacy, cloud_denied, cloud_denied_second)
        }
        with Session(engine) as session:
            jobs = [
                BacktestJob(
                    status="completed",
                    snapshot={},
                    created_at=datetime.now(timezone.utc),
                    artifact_id=artifact_id,
                )
                for artifact_id in artifacts
            ]
            session.add_all(jobs)
            session.commit()
            job_ids = {job.artifact_id: job.id for job in jobs}

        with patch(
            "app.main._completed_backtest_artifact",
            side_effect=lambda job: artifacts[job.artifact_id],
        ):
            withheld = self.client.get(
                f"/api/backtests/{job_ids[legacy['run_id']]}/result"
            )
            withheld_export = self.client.get(
                f"/api/backtests/{job_ids[legacy['run_id']]}/export"
            )
            visible = self.client.get(
                f"/api/backtests/{job_ids[cloud_denied['run_id']]}/result"
            )
            export = self.client.get(
                f"/api/backtests/{job_ids[cloud_denied['run_id']]}/export"
            )
            comparison = self.client.post(
                "/api/backtests/compare",
                json={
                    "run_ids": [
                        job_ids[cloud_denied["run_id"]],
                        job_ids[cloud_denied_second["run_id"]],
                    ]
                },
            )
            denied_comparison = self.client.post(
                "/api/backtests/compare",
                json={
                    "run_ids": [
                        job_ids[legacy["run_id"]],
                        job_ids[cloud_denied["run_id"]],
                    ]
                },
            )

        self.assertEqual(withheld.status_code, 403)
        self.assertNotIn("total_return", withheld.text)
        self.assertEqual(withheld_export.status_code, 403)
        self.assertEqual(visible.status_code, 200, visible.text)
        self.assertEqual(export.status_code, 403)
        self.assertEqual(comparison.status_code, 200, comparison.text)
        self.assertEqual(denied_comparison.status_code, 403)
        with Session(engine) as session:
            self.assertEqual(len(session.scalars(select(BacktestJob)).all()), 3)

    def test_synthetic_bar_model_backtest_reads_require_model_dataset_rights(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        base_parameters = {
            "initial_cash": 1000.0,
            "participation_rate": 0.1,
            "commission_bps": 1.0,
            "slippage_bps": 2.0,
        }

        def model_parameters(provider, dataset_manifest, review):
            canonical = json.dumps(
                dataset_manifest, sort_keys=True, separators=(",", ":")
            ) + "\n"
            return {
                **base_parameters,
                "prediction_model": "registered",
                "model_artifact_id": "d" * 64,
                "model_target": "absolute_five_session_open_to_open_return",
                "model_type": "ridge",
                "model_bundle_version": "1.0.0",
                "model_feature_columns": list(FEATURE_COLUMNS),
                "model_registry_version": 1,
                "model_provenance_verified": False,
                "benchmark_forecast_model": "momentum_baseline",
                "model_dataset_provider": provider,
                "model_dataset_manifest_sha256": hashlib.sha256(
                    canonical.encode("utf-8")
                ).hexdigest(),
                "model_dataset_manifest": dataset_manifest,
                "model_dataset_license_review": review,
            }

        legacy_manifest = self._dataset_manifest()
        legacy_review = legacy_manifest["license_review"]
        affirmative_manifest = self._dataset_manifest()
        affirmative_review = _versioned_rights_review(
            affirmative_manifest["license_review"],
            cloud_processing_allowed=False,
            redistribution_allowed=False,
        )
        affirmative_manifest["license_review"] = affirmative_review
        synthetic_manifest = self._synthetic_dataset_manifest()

        def artifact(run_id, parameters):
            return {
                "run_id": run_id,
                "manifest": {
                    "input_bars_sha256": "a" * 64,
                    "code_revision": "b" * 40,
                    "shared_core_version": "1.0",
                    "provider_labels": ["synthetic"],
                    "data_origins": ["synthetic_generated"],
                    "operator_rights_attestations": [],
                    "parameters": parameters,
                },
                "result": {"daily": []},
                "performance": {},
            }

        legacy_model = artifact(
            "a" * 64,
            model_parameters("tiingo", legacy_manifest, legacy_review),
        )
        provider_model = artifact(
            "b" * 64,
            model_parameters("tiingo", affirmative_manifest, affirmative_review),
        )
        synthetic_model = artifact(
            "c" * 64,
            model_parameters("synthetic", synthetic_manifest, None),
        )
        artifacts = {
            item["run_id"]: item for item in (legacy_model, provider_model, synthetic_model)
        }
        with Session(engine) as session:
            jobs = [
                BacktestJob(
                    status="completed",
                    snapshot={},
                    created_at=datetime.now(timezone.utc),
                    artifact_id=artifact_id,
                )
                for artifact_id in artifacts
            ]
            session.add_all(jobs)
            session.commit()
            job_ids = {job.artifact_id: job.id for job in jobs}

        with patch(
            "app.main._completed_backtest_artifact",
            side_effect=lambda job: artifacts[job.artifact_id],
        ):
            legacy_result = self.client.get(
                f"/api/backtests/{job_ids[legacy_model['run_id']]}/result"
            )
            legacy_export = self.client.get(
                f"/api/backtests/{job_ids[legacy_model['run_id']]}/export"
            )
            provider_result = self.client.get(
                f"/api/backtests/{job_ids[provider_model['run_id']]}/result"
            )
            provider_export = self.client.get(
                f"/api/backtests/{job_ids[provider_model['run_id']]}/export"
            )
            synthetic_result = self.client.get(
                f"/api/backtests/{job_ids[synthetic_model['run_id']]}/result"
            )
            synthetic_export = self.client.get(
                f"/api/backtests/{job_ids[synthetic_model['run_id']]}/export"
            )

        self.assertEqual(legacy_result.status_code, 403)
        self.assertEqual(legacy_export.status_code, 403)
        self.assertEqual(provider_result.status_code, 200, provider_result.text)
        self.assertEqual(provider_export.status_code, 403)
        self.assertEqual(synthetic_result.status_code, 200, synthetic_result.text)
        self.assertEqual(synthetic_export.status_code, 200, synthetic_export.text)

    def _experiment_payload(self, **changes):
        manifest = self._dataset_manifest_v2()
        local_visualization_allowed = changes.pop("local_visualization_allowed", True)
        manifest["license_review"]["local_visualization_allowed"] = (
            local_visualization_allowed
        )
        manifest_response = self.client.post("/api/training-dataset-manifests", json=manifest)
        job = load_model_bundle(
            _valid_model_bundle(manifest_response.json()["sha256"], provider="tiingo")
        )[1]["training_job"]
        job_response = self.client.post("/api/training-jobs/register", json=job)
        payload = {
            "status": "completed",
            "model": "ridge",
            "target": "absolute_five_session_open_to_open_return",
            "train_start": job["split"]["train_start"],
            "train_end": job["split"]["train_end"],
            "validation_start": job["split"]["validation_start"],
            "validation_end": job["split"]["validation_end"],
            "seed": 42,
            "model_settings": {
                key: value for key, value in job["model"].items() if key != "type"
            },
            "trials": [
                {
                    "settings": {
                        key: value for key, value in job["model"].items() if key != "type"
                    },
                    "validation_mse": 0.01,
                }
            ],
            "selected_validation_mse": 0.01,
            "code_revision": "a" * 40,
            "shared_core_version": "0.1.0",
            "artifact_id": "b" * 64,
            "training_job_sha256": job_response.json()["sha256"],
        }
        payload.update(changes)
        return payload

    def test_experiment_history_is_metadata_only_and_newest_first(self):
        first = self.client.post("/api/experiments", json=self._experiment_payload())
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(first.json()["verification_status"], "unverified")
        self.assertRegex(first.json()["training_job_sha256"], r"^[0-9a-f]{64}$")
        second = self.client.post(
            "/api/experiments",
            json=self._experiment_payload(
                status="failed",
                failure_code="training_error",
                trials=[],
                selected_validation_mse=None,
                artifact_id=None,
            ),
        )
        self.assertEqual(second.status_code, 201, second.text)
        history = self.client.get("/api/experiments?limit=1")
        self.assertEqual(history.status_code, 200)
        self.assertEqual([run["id"] for run in history.json()], [second.json()["id"]])
        self.assertEqual(second.json()["failure_code"], "training_error")
        self.assertEqual(second.json()["target"], "absolute_five_session_open_to_open_return")
        self.assertNotIn("path", str(first.json()).lower())
        self.assertNotIn("traceback", str(history.json()).lower())

    def test_experiment_create_redacts_metrics_when_local_visualization_is_denied(self):
        response = self.client.post(
            "/api/experiments",
            json=self._experiment_payload(local_visualization_allowed=False),
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["rights_status"], "nonaffirmative")
        self.assertEqual(response.json()["trials"], [])
        self.assertIsNone(response.json()["selected_validation_mse"])
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            stored = session.get(main.ExperimentRun, response.json()["id"])
        self.assertEqual(stored.selected_validation_mse, 0.01)
        self.assertEqual(len(stored.trials), 1)

    def test_experiment_list_redacts_legacy_metrics_per_record(self):
        _, current_bundle, current_result = self._training_result_fixture(
            source_revision="c" * 40
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=current_bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported_result = self.client.post(
            "/api/training-results/import", json=current_result
        )
        self.assertEqual(imported_result.status_code, 201, imported_result.text)

        _, legacy_bundle, legacy_result = self._training_result_fixture(
            source_revision="d" * 40, rights_review_v2=False
        )
        legacy_bundle_manifest = load_model_bundle(legacy_bundle)[1]
        legacy_job = legacy_bundle_manifest["training_job"]
        legacy_job_bytes = make_training_job_bundle(legacy_job)
        legacy_job_sha = hashlib.sha256(legacy_job_bytes).hexdigest()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            session.add(
                main.TrainingJobBundle(
                    sha256=legacy_job_sha,
                    job_json=legacy_job_bytes.decode("utf-8"),
                    dataset_manifest_sha256=legacy_result["dataset_manifest_sha256"],
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.add(
                main.ExperimentRun(
                    status="completed",
                    model=legacy_job["model"]["type"],
                    target=legacy_job["target"]["name"],
                    train_start=date.fromisoformat(legacy_job["split"]["train_start"]),
                    train_end=date.fromisoformat(legacy_job["split"]["train_end"]),
                    validation_start=date.fromisoformat(
                        legacy_job["split"]["validation_start"]
                    ),
                    validation_end=date.fromisoformat(
                        legacy_job["split"]["validation_end"]
                    ),
                    seed=legacy_job["seed"],
                    model_settings={
                        key: value
                        for key, value in legacy_job["model"].items()
                        if key != "type"
                    },
                    trials=[
                        {
                            "settings": {
                                key: value
                                for key, value in legacy_job["model"].items()
                                if key != "type"
                            },
                            "validation_mse": legacy_result["validation_mse"],
                        }
                    ],
                    selected_validation_mse=legacy_result["validation_mse"],
                    code_revision="d" * 40,
                    shared_core_version=legacy_bundle_manifest["software"]["quantlab-core"],
                    artifact_id=hashlib.sha256(legacy_bundle).hexdigest(),
                    training_job_sha256=legacy_job_sha,
                    failure_code=None,
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()

        listed = self.client.get("/api/experiments")
        self.assertEqual(listed.status_code, 200, listed.text)
        by_artifact = {run["artifact_id"]: run for run in listed.json()}
        legacy = by_artifact[hashlib.sha256(legacy_bundle).hexdigest()]
        current = by_artifact[imported_bundle.json()["artifact_id"]]
        self.assertEqual(legacy["rights_status"], "incomplete")
        self.assertEqual(legacy["trials"], [])
        self.assertIsNone(legacy["selected_validation_mse"])
        self.assertEqual(current["rights_status"], "affirmative")
        self.assertTrue(current["trials"])
        self.assertEqual(current["selected_validation_mse"], current_result["validation_mse"])

    def test_experiment_requires_registered_job_and_exact_job_contract(self):
        payload = self._experiment_payload()
        unknown = dict(payload, training_job_sha256="0" * 64)
        self.assertEqual(self.client.post("/api/experiments", json=unknown).status_code, 409)
        for change in (
            {"validation_end": "2024-12-19"},
            {"seed": 43},
            {
                "model": "lightgbm",
                "model_settings": {
                    "learning_rate": 0.1,
                    "num_leaves": 8,
                    "num_boost_round": 20,
                },
                "trials": [
                    {
                        "settings": {
                            "learning_rate": 0.1,
                            "num_leaves": 8,
                            "num_boost_round": 20,
                        },
                        "validation_mse": 0.01,
                    }
                ],
            },
        ):
            response = self.client.post("/api/experiments", json={**payload, **change})
            self.assertEqual(response.status_code, 422, response.text)
        hpo_metadata = {
            **payload,
            "model_settings": {"alpha": 0.6},
            "trials": [{"settings": {"alpha": 0.6}, "validation_mse": 0.01}],
        }
        accepted = self.client.post("/api/experiments", json=hpo_metadata)
        self.assertEqual(accepted.status_code, 201, accepted.text)

    def test_hyperparameter_search_import_checks_provenance_and_only_links_matching_model(self):
        manifest, bundle, result = self._training_result_fixture(source_revision="c" * 40)
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported_result = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported_result.status_code, 201, imported_result.text)
        source = self.client.get("/api/experiments").json()[0]
        job = load_model_bundle(bundle)[1]["training_job"]
        selected = {key: value for key, value in job["model"].items() if key != "type"}

        def report(trials, best_settings, best_validation_mse):
            return {
                "format": "quantlab-hyperparameter-search-v2",
                "job_id": job["job_id"],
                "training_job_sha256": source["training_job_sha256"],
                "dataset_manifest_sha256": result["dataset_manifest_sha256"],
                "input_files_sha256": manifest["files"],
                "feature_availability": main._expected_feature_availability(manifest, job),
                "eligibility_availability": main._expected_eligibility_availability(manifest, job),
                "license_review": manifest["license_review"],
                "seed": job["seed"],
                "source_revision": source["code_revision"],
                "shared_core_version": source["shared_core_version"],
                "best_settings": best_settings,
                "best_validation_mse": best_validation_mse,
                "trials": trials,
                "verification_status": "unverified",
            }

        slower = {"alpha": 0.75}
        matching = report(
            [
                {"settings": selected, "validation_mse": result["validation_mse"]},
                {"settings": slower, "validation_mse": 0.03},
            ],
            selected,
            result["validation_mse"],
        )
        forged_feature = {
            **matching,
            "feature_availability": {
                **matching["feature_availability"],
                "signal_cutoff_minutes_after_close": 1,
            },
        }
        self.assertEqual(
            self.client.post(
                f"/api/experiments/{source['id']}/hyperparameter-search/import",
                json=forged_feature,
            ).status_code,
            422,
        )
        forged_eligibility = {
            **matching,
            "eligibility_availability": {
                "mode": "reconstructed_snapshot",
                "basis": "synthetic_generated_eligibility",
            },
        }
        self.assertEqual(
            self.client.post(
                f"/api/experiments/{source['id']}/hyperparameter-search/import",
                json=forged_eligibility,
            ).status_code,
            422,
        )
        synthetic_on_provider = dict(
            matching,
            format="quantlab-hyperparameter-search-synthetic-v2",
            data_status="synthetic_only_not_market_evidence",
        )
        synthetic_on_provider.pop("license_review")
        self.assertEqual(
            self.client.post(
                f"/api/experiments/{source['id']}/hyperparameter-search/import",
                json=synthetic_on_provider,
            ).status_code,
            422,
        )

        def import_search(_):
            return self.client.post(
                f"/api/experiments/{source['id']}/hyperparameter-search/import",
                json=matching,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            concurrent_imports = list(executor.map(import_search, range(2)))
        self.assertEqual(
            sorted(response.status_code for response in concurrent_imports), [200, 201]
        )
        self.assertEqual(
            concurrent_imports[0].json()["id"], concurrent_imports[1].json()["id"]
        )
        imported_search = next(
            response for response in concurrent_imports if response.status_code == 201
        )
        self.assertEqual(
            imported_search.json()["artifact_id"], imported_bundle.json()["artifact_id"]
        )
        self.assertEqual(imported_search.json()["model_settings"], selected)
        self.assertEqual(imported_search.json()["verification_status"], "unverified")
        self.assertEqual(
            imported_search.json()["feature_availability"], matching["feature_availability"]
        )
        self.assertEqual(
            imported_search.json()["eligibility_availability"], matching["eligibility_availability"]
        )
        mismatched_metric = report(
            [{"settings": selected, "validation_mse": 0.02}], selected, 0.02
        )
        metric_result = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import",
            json=mismatched_metric,
        )
        self.assertEqual(metric_result.status_code, 201, metric_result.text)
        self.assertIsNone(metric_result.json()["artifact_id"])

        selected_other = {"alpha": 0.75}
        mismatch = report(
            [
                {"settings": selected, "validation_mse": 0.02},
                {"settings": selected_other, "validation_mse": 0.01},
            ],
            selected_other,
            0.01,
        )
        mismatch_result = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import", json=mismatch
        )
        self.assertEqual(mismatch_result.status_code, 201, mismatch_result.text)
        self.assertIsNone(mismatch_result.json()["artifact_id"])
        bundle_path = (
            Settings.from_env().models_dir
            / f"{imported_bundle.json()['artifact_id']}.qmodel"
        )
        bundle_path.unlink()
        duplicate_after_bundle_cleanup = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import", json=matching
        )
        self.assertEqual(duplicate_after_bundle_cleanup.status_code, 200)
        self.assertEqual(
            duplicate_after_bundle_cleanup.json()["id"], imported_search.json()["id"]
        )

        invalid_hash = report(
            [{"settings": selected, "validation_mse": 0.01}], selected, 0.01
        )
        invalid_hash["input_files_sha256"] = {**manifest["files"], "bars.parquet": "0" * 64}
        rejected = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import", json=invalid_hash
        )
        self.assertEqual(rejected.status_code, 422)

        for field, value in (
            ("training_job_sha256", "e" * 64),
            ("source_revision", "f" * 40),
        ):
            with self.subTest(field=field):
                invalid_provenance = report(
                    [{"settings": selected, "validation_mse": 0.01}], selected, 0.01
                )
                invalid_provenance[field] = value
                rejected = self.client.post(
                    f"/api/experiments/{source['id']}/hyperparameter-search/import",
                    json=invalid_provenance,
                )
                self.assertEqual(rejected.status_code, 422)

        invalid_selection = report(
            [{"settings": selected, "validation_mse": 0.01}], selected, 0.02
        )
        rejected = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import",
            json=invalid_selection,
        )
        self.assertEqual(rejected.status_code, 422)

    def test_hyperparameter_search_import_accepts_v2_review_without_normalizing_it(self):
        manifest, bundle, result = self._training_result_fixture(
            source_revision="c" * 40, rights_review_v2=True
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported_result = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported_result.status_code, 201, imported_result.text)
        source = self.client.get("/api/experiments").json()[0]
        job = load_model_bundle(bundle)[1]["training_job"]
        settings = {key: value for key, value in job["model"].items() if key != "type"}
        report = {
            "format": "quantlab-hyperparameter-search-v2",
            "job_id": job["job_id"],
            "training_job_sha256": source["training_job_sha256"],
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "feature_availability": main._expected_feature_availability(manifest, job),
            "eligibility_availability": main._expected_eligibility_availability(manifest, job),
            "license_review": manifest["license_review"],
            "seed": job["seed"],
            "source_revision": source["code_revision"],
            "shared_core_version": source["shared_core_version"],
            "best_settings": settings,
            "best_validation_mse": result["validation_mse"],
            "trials": [
                {"settings": settings, "validation_mse": result["validation_mse"]},
                {"settings": {"alpha": 1.0}, "validation_mse": result["validation_mse"] + 0.01},
            ],
            "verification_status": "unverified",
        }
        imported = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import", json=report
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(imported.json()["verification_status"], "unverified")

        mismatched_review = dict(
            report,
            license_review=dict(manifest["license_review"], redistribution_allowed=True),
        )
        rejected = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import",
            json=mismatched_review,
        )
        self.assertEqual(rejected.status_code, 422)

    def test_hyperparameter_search_import_rejects_local_visualization_denial_without_write(self):
        manifest, bundle, result = self._training_result_fixture(
            source_revision="d" * 40,
            rights_review_v2=True,
            local_visualization_allowed=False,
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        self.assertIsNone(imported_bundle.json()["validation_mse"])
        self.assertEqual(imported_bundle.json()["rights_status"], "nonaffirmative")
        imported_result = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported_result.status_code, 201, imported_result.text)
        self.assertIsNone(imported_result.json()["validation_mse"])
        self.assertEqual(imported_result.json()["rights_status"], "nonaffirmative")
        source = self.client.get("/api/experiments").json()[0]
        self.assertEqual(source["rights_status"], "nonaffirmative")
        self.assertEqual(source["trials"], [])
        self.assertIsNone(source["selected_validation_mse"])
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            stored_manifest = session.get(
                main.TrainingDatasetManifest, result["dataset_manifest_sha256"]
            )
            stored_result = session.get(
                main.ImportedTrainingResult, imported_result.json()["artifact_id"]
            )
        self.assertFalse(
            json.loads(stored_manifest.manifest_json)["license_review"][
                "local_visualization_allowed"
            ]
        )
        self.assertEqual(
            json.loads(stored_result.record_json)["validation_mse"], result["validation_mse"]
        )
        job = load_model_bundle(bundle)[1]["training_job"]
        settings = {key: value for key, value in job["model"].items() if key != "type"}
        report = {
            "format": "quantlab-hyperparameter-search-v2",
            "job_id": job["job_id"],
            "training_job_sha256": source["training_job_sha256"],
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "feature_availability": main._expected_feature_availability(manifest, job),
            "eligibility_availability": main._expected_eligibility_availability(manifest, job),
            "license_review": manifest["license_review"],
            "seed": job["seed"],
            "source_revision": source["code_revision"],
            "shared_core_version": source["shared_core_version"],
            "best_settings": settings,
            "best_validation_mse": result["validation_mse"],
            "trials": [{"settings": settings, "validation_mse": result["validation_mse"]}],
            "verification_status": "unverified",
        }

        rejected = self.client.post(
            f"/api/experiments/{source['id']}/hyperparameter-search/import", json=report
        )

        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(len(self.client.get("/api/experiments").json()), 1)

        denied_reviews = [self._dataset_manifest()["license_review"]]
        for scope in (
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        ):
            denied_reviews.append(
                _versioned_rights_review(
                    self._dataset_manifest()["license_review"],
                    local_visualization_allowed=True,
                    **{scope: False},
                )
            )
        for denied_review in denied_reviews:
            with self.subTest(review=denied_review):
                rejected = self.client.post(
                    f"/api/experiments/{source['id']}/hyperparameter-search/import",
                    json={**report, "license_review": denied_review},
                )
                self.assertEqual(rejected.status_code, 422, rejected.text)
                self.assertEqual(len(self.client.get("/api/experiments").json()), 1)

    def test_synthetic_hyperparameter_search_import_is_rights_free_and_manifest_bound(self):
        manifest, bundle, result = self._training_result_fixture(
            source_revision="c" * 40, provider="synthetic"
        )
        malformed_manifest = dict(
            manifest, license_review=self._dataset_manifest()["license_review"]
        )
        self.assertEqual(
            self.client.post(
                "/api/training-dataset-manifests", json=malformed_manifest
            ).status_code,
            422,
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported_result = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported_result.status_code, 201, imported_result.text)
        source = self.client.get("/api/experiments").json()[0]
        job = load_model_bundle(bundle)[1]["training_job"]
        search_settings = {"alpha": 0.75}
        report = {
            "format": "quantlab-hyperparameter-search-synthetic-v2",
            "data_status": "synthetic_only_not_market_evidence",
            "job_id": job["job_id"],
            "training_job_sha256": source["training_job_sha256"],
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "feature_availability": main._expected_feature_availability(manifest, job),
            "eligibility_availability": main._expected_eligibility_availability(manifest, job),
            "seed": job["seed"],
            "source_revision": source["code_revision"],
            "shared_core_version": source["shared_core_version"],
            "best_settings": search_settings,
            "best_validation_mse": 0.001,
            "trials": [{"settings": search_settings, "validation_mse": 0.001}],
            "verification_status": "unverified",
        }
        url = f"/api/experiments/{source['id']}/hyperparameter-search/import"
        imported = self.client.post(url, json=report)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(imported.json()["data_status"], "synthetic_only_not_market_evidence")
        self.assertIsNone(imported.json()["artifact_id"])
        listed = self.client.get("/api/experiments").json()
        synthetic_search = next(run for run in listed if run["id"] == imported.json()["id"])
        self.assertEqual(synthetic_search["data_status"], "synthetic_only_not_market_evidence")

        forged_rights = dict(report, license_review=self._dataset_manifest()["license_review"])
        self.assertEqual(self.client.post(url, json=forged_rights).status_code, 422)
        invalid_hashes = dict(
            report,
            input_files_sha256={**manifest["files"], "bars.parquet": "0" * 64},
        )
        self.assertEqual(self.client.post(url, json=invalid_hashes).status_code, 422)
        invalid_job = dict(report, training_job_sha256="e" * 64)
        self.assertEqual(self.client.post(url, json=invalid_job).status_code, 422)

    def test_synthetic_lightgbm_search_import_uses_parameter_only_settings(self):
        manifest, bundle, result = self._training_result_fixture(
            source_revision="d" * 40,
            provider="synthetic",
            model_type="lightgbm",
        )
        imported_bundle = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported_bundle.status_code, 201, imported_bundle.text)
        imported_result = self.client.post("/api/training-results/import", json=result)
        self.assertEqual(imported_result.status_code, 201, imported_result.text)

        source = self.client.get("/api/experiments").json()[0]
        job = load_model_bundle(bundle)[1]["training_job"]
        selected = {key: value for key, value in job["model"].items() if key != "type"}
        self.assertEqual(
            set(selected), {"learning_rate", "num_leaves", "num_boost_round"}
        )
        alternate = {**selected, "num_leaves": selected["num_leaves"] + 1}
        report = {
            "format": "quantlab-hyperparameter-search-synthetic-v2",
            "data_status": "synthetic_only_not_market_evidence",
            "job_id": job["job_id"],
            "training_job_sha256": source["training_job_sha256"],
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "feature_availability": main._expected_feature_availability(manifest, job),
            "eligibility_availability": main._expected_eligibility_availability(manifest, job),
            "seed": job["seed"],
            "source_revision": source["code_revision"],
            "shared_core_version": source["shared_core_version"],
            "best_settings": selected,
            "best_validation_mse": result["validation_mse"],
            "trials": [
                {"settings": selected, "validation_mse": result["validation_mse"]},
                {"settings": alternate, "validation_mse": result["validation_mse"] + 0.01},
            ],
            "verification_status": "unverified",
        }
        url = f"/api/experiments/{source['id']}/hyperparameter-search/import"
        imported = self.client.post(url, json=report)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertEqual(imported.json()["model_settings"], selected)
        self.assertEqual(
            imported.json()["trials"],
            [
                {"settings": selected, "validation_mse": result["validation_mse"]},
                {"settings": alternate, "validation_mse": result["validation_mse"] + 0.01},
            ],
        )
        self.assertEqual(imported.json()["verification_status"], "unverified")
        self.assertEqual(
            imported.json()["data_status"], "synthetic_only_not_market_evidence"
        )
        self.assertEqual(
            imported.json()["artifact_id"], imported_bundle.json()["artifact_id"]
        )

        discriminator_in_settings = {
            **report,
            "best_settings": {"model": "lightgbm", **selected},
            "trials": [
                {
                    "settings": {"model": "lightgbm", **selected},
                    "validation_mse": result["validation_mse"],
                }
            ],
        }
        self.assertEqual(self.client.post(url, json=discriminator_in_settings).status_code, 422)

    def test_experiment_response_rejects_impossible_persisted_status(self):
        row = SimpleNamespace(
            id=1,
            verification_status="unverified",
            status="pending",
            model="ridge",
            target="absolute_five_session_open_to_open_return",
            train_start=date(2024, 1, 2),
            train_end=date(2024, 1, 12),
            validation_start=date(2024, 1, 31),
            validation_end=date(2024, 2, 2),
            seed=42,
            model_settings={"alpha": 1.0},
            trials=[],
            selected_validation_mse=None,
            code_revision="a" * 40,
            shared_core_version="0.1.0",
            artifact_id=None,
            failure_code="training_error",
            created_at=datetime.now(timezone.utc),
        )
        with self.assertRaises(ValidationError):
            ExperimentOut.model_validate(row)

    def test_experiment_validation_rejects_leakage_and_unapproved_fields(self):
        invalid_payloads = (
            self._experiment_payload(validation_start="2024-01-18"),
            self._experiment_payload(validation_start="2024-01-30", validation_end="2024-02-02"),
            self._experiment_payload(validation_end="9999-01-01"),
            self._experiment_payload(final_holdout_mse=0.02),
            self._experiment_payload(model_settings={"api_key": "secret"}),
            self._experiment_payload(model_settings={}),
            self._experiment_payload(model_settings={"alpha": 10**400}),
            self._experiment_payload(trials=[{"settings": {}, "validation_mse": 0.01}]),
            self._experiment_payload(
                model_settings={"alpha": 2.0},
                trials=[
                    {"settings": {"alpha": 1.0}, "validation_mse": 0.01},
                    {"settings": {"alpha": 2.0}, "validation_mse": 0.02},
                ],
                selected_validation_mse=0.02,
            ),
            self._experiment_payload(
                trials=[{"settings": {"alpha": 1.0}, "validation_mse": 0.01}] * 17
            ),
            self._experiment_payload(artifact_id="B" * 64),
            self._experiment_payload(code_revision="short"),
            self._experiment_payload(selected_validation_mse=True),
            self._experiment_payload(trials=[{"settings": {"alpha": 1.0}, "validation_mse": True}]),
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                response = self.client.post("/api/experiments", json=payload)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("secret", response.text)

    def test_experiment_failure_code_is_an_enum(self):
        payload = self._experiment_payload(
            status="failed",
            failure_code="database traceback: /private/path",
            trials=[],
            selected_validation_mse=None,
            artifact_id=None,
        )
        response = self.client.post("/api/experiments", json=payload)
        self.assertEqual(response.status_code, 422)
        payload["failure_code"] = "training_error"
        payload["selected_validation_mse"] = 0.01
        response = self.client.post("/api/experiments", json=payload)
        self.assertEqual(response.status_code, 422)

    def test_model_import_returns_metadata_and_persists_content_addressed_artifact(self):
        bundle = _valid_model_bundle()
        imported = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        result = imported.json()
        self.assertEqual(result["model_type"], "ridge")
        self.assertEqual(result["feature_columns"], list(FEATURE_COLUMNS))
        self.assertTrue(result["integrity_validated"])
        self.assertFalse(result["provenance_verified"])
        artifact = Path(self.temp_dir.name) / "models" / f"{result['artifact_id']}.qmodel"
        self.assertEqual(artifact.read_bytes(), bundle)

    def test_provider_model_import_requires_matching_rights_manifest_before_persistence(self):
        def manifest_sha(manifest):
            canonical = json.dumps(
                manifest, sort_keys=True, separators=(",", ":")
            ) + "\n"
            return hashlib.sha256(canonical.encode()).hexdigest(), canonical

        def import_bundle(bundle):
            return self.client.post(
                "/api/models/import",
                content=bundle,
                headers={"Content-Type": "application/octet-stream"},
            )

        model_dir = Path(self.temp_dir.name) / "models"
        valid_manifest = self._dataset_manifest_v2()
        valid_sha, _ = manifest_sha(valid_manifest)
        valid_bundle = _valid_model_bundle(valid_sha, provider="tiingo")
        valid_artifact_id = hashlib.sha256(valid_bundle).hexdigest()
        missing = import_bundle(valid_bundle)
        self.assertEqual(missing.status_code, 409, missing.text)
        self.assertFalse((model_dir / f"{valid_artifact_id}.qmodel").exists())

        incomplete_cases = [("legacy v1", self._dataset_manifest())]
        for scope in (
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        ):
            incomplete_manifest = self._dataset_manifest_v2()
            incomplete_manifest["license_review"] = _versioned_rights_review(
                incomplete_manifest["license_review"],
                local_visualization_allowed=True,
                **{scope: False},
            )
            incomplete_cases.append((f"v2 {scope} denied", incomplete_manifest))

        for label, incomplete_manifest in incomplete_cases:
            with self.subTest(review=label):
                registered_incomplete = self.client.post(
                    "/api/training-dataset-manifests", json=incomplete_manifest
                )
                self.assertEqual(registered_incomplete.status_code, 201)
                incomplete_bundle = _valid_model_bundle(
                    registered_incomplete.json()["sha256"], provider="tiingo"
                )
                incomplete_artifact_id = hashlib.sha256(incomplete_bundle).hexdigest()
                rejected_incomplete = import_bundle(incomplete_bundle)
                self.assertEqual(rejected_incomplete.status_code, 422, rejected_incomplete.text)
                self.assertFalse((model_dir / f"{incomplete_artifact_id}.qmodel").exists())

        rejected_manifest = self._dataset_manifest_v2()
        rejected_manifest["license_review"]["derived_artifacts_allowed"] = False
        rejected_sha, rejected_json = manifest_sha(rejected_manifest)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            session.add(
                main.TrainingDatasetManifest(
                    sha256=rejected_sha,
                    manifest_json=rejected_json,
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
        rejected_bundle = _valid_model_bundle(rejected_sha, provider="tiingo")
        rejected_artifact_id = hashlib.sha256(rejected_bundle).hexdigest()
        rejected = import_bundle(rejected_bundle)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertFalse((model_dir / f"{rejected_artifact_id}.qmodel").exists())

        alpaca_manifest = self._alpaca_dataset_manifest()
        alpaca_manifest["license_review"] = _versioned_rights_review(
            alpaca_manifest["license_review"], local_visualization_allowed=True
        )
        alpaca_registered = self.client.post(
            "/api/training-dataset-manifests", json=alpaca_manifest
        )
        self.assertEqual(alpaca_registered.status_code, 201, alpaca_registered.text)
        mismatched_bundle = _valid_model_bundle(
            alpaca_registered.json()["sha256"], provider="tiingo"
        )
        mismatched_id = hashlib.sha256(mismatched_bundle).hexdigest()
        mismatch = import_bundle(mismatched_bundle)
        self.assertEqual(mismatch.status_code, 422, mismatch.text)
        self.assertFalse((model_dir / f"{mismatched_id}.qmodel").exists())

        registered = self.client.post("/api/training-dataset-manifests", json=valid_manifest)
        self.assertEqual(registered.status_code, 201, registered.text)
        self.assertEqual(registered.json()["sha256"], valid_sha)
        imported = import_bundle(valid_bundle)
        self.assertEqual(imported.status_code, 201, imported.text)
        self.assertIsNone(imported.json()["validation_mse"])
        self.assertEqual(imported.json()["rights_status"], "nonaffirmative")
        self.assertTrue((model_dir / f"{valid_artifact_id}.qmodel").is_file())

    def test_stored_legacy_provider_model_cannot_be_activated_or_predicted(self):
        manifest = self._dataset_manifest()
        registered_manifest = self.client.post(
            "/api/training-dataset-manifests", json=manifest
        )
        self.assertEqual(registered_manifest.status_code, 201, registered_manifest.text)
        model_dir = Path(self.temp_dir.name) / "models"
        bundle = _valid_model_bundle(
            registered_manifest.json()["sha256"], provider="tiingo"
        )
        artifact_id, _ = main.ModelBundleStore(Settings.from_env().models_dir).import_bundle(
            bundle
        )
        rejected_registration = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(rejected_registration.status_code, 422, rejected_registration.text)
        self.assertEqual(self.client.get("/api/models").json(), [])

        _, bundle_manifest = load_model_bundle(bundle)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            session.add(
                ModelRegistration(
                    artifact_id=artifact_id,
                    target=bundle_manifest["target"],
                    model_type=bundle_manifest["model_type"],
                    bundle_version=bundle_manifest["model_version"],
                    feature_columns=bundle_manifest["feature_columns"],
                    validation_mse=bundle_manifest["validation_mse"],
                    registry_version=1,
                    provenance_verified=False,
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()

        denied_duplicate = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(denied_duplicate.status_code, 422, denied_duplicate.text)
        _, affirmative_bundle, _ = self._training_result_fixture()
        affirmative_import = self.client.post(
            "/api/models/import",
            content=affirmative_bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(affirmative_import.status_code, 201, affirmative_import.text)
        affirmative_artifact_id = affirmative_import.json()["artifact_id"]
        affirmative_registration = self.client.post(
            f"/api/models/{affirmative_artifact_id}/register"
        )
        self.assertEqual(affirmative_registration.status_code, 201, affirmative_registration.text)

        with patch("app.main.infer_five_session_returns") as infer:
            with patch("app.main.model_feature_importance") as importance:
                activation = self.client.post(f"/api/models/{artifact_id}/activate")
                prediction = self.client.post(
                    f"/api/models/{artifact_id}/predict",
                    json={
                        "as_of": "2025-01-31",
                        "eligible_symbols": ["AAA"],
                        "eligibility_source": "legacy-model fixture",
                    },
                )
                importance_response = self.client.get(
                    f"/api/models/{artifact_id}/importance"
                )
        self.assertEqual(activation.status_code, 422, activation.text)
        self.assertEqual(prediction.status_code, 422, prediction.text)
        self.assertEqual(importance_response.status_code, 422, importance_response.text)
        infer.assert_not_called()
        importance.assert_not_called()
        self.assertEqual(self.client.get("/api/models/active").json(), [])
        listed = self.client.get("/api/models").json()
        self.assertEqual(listed[0]["artifact_id"], artifact_id)
        self.assertFalse(listed[0]["provenance_verified"])
        self.assertEqual(listed[0]["rights_status"], "incomplete")
        self.assertIsNone(listed[0]["validation_mse"])
        affirmative_record = next(
            record for record in listed if record["artifact_id"] == affirmative_artifact_id
        )
        self.assertEqual(affirmative_record["rights_status"], "affirmative")
        self.assertIsInstance(affirmative_record["validation_mse"], float)
        self.assertEqual((model_dir / f"{artifact_id}.qmodel").read_bytes(), bundle)
        with Session(engine) as session:
            self.assertEqual(session.scalars(select(ModelActivation)).all(), [])
            self.assertIsNotNone(session.get(ModelRegistration, artifact_id))
            stored_manifest = session.get(
                main.TrainingDatasetManifest, registered_manifest.json()["sha256"]
            )
            self.assertEqual(
                json.loads(stored_manifest.manifest_json)["license_review"],
                manifest["license_review"],
            )

    def test_model_import_rejects_corrupt_deflate_stream(self):
        malformed = _corrupt_model_bundle_deflate(_valid_model_bundle(), "manifest.json")
        response = self.client.post(
            "/api/models/import",
            content=malformed,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(response.status_code, 422)

    def test_model_import_rejects_unsupported_zip_compression(self):
        malformed = _unsupported_model_bundle_compression(
            _valid_model_bundle(), "manifest.json"
        )
        response = self.client.post(
            "/api/models/import",
            content=malformed,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(response.status_code, 422)

    def test_model_import_rejects_deeply_nested_json(self):
        malformed = _deeply_nested_model_bundle_json(_valid_model_bundle(), "manifest.json")
        response = self.client.post(
            "/api/models/import",
            content=malformed,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(response.status_code, 422)

    def test_model_registry_versions_are_immutable_and_activation_is_audited(self):
        artifact_ids = []
        registered = []
        for ridge_alpha in (0.5, 0.6):
            imported = self.client.post(
                "/api/models/import",
                content=_valid_model_bundle(ridge_alpha=ridge_alpha),
                headers={"Content-Type": "application/octet-stream"},
            )
            self.assertEqual(imported.status_code, 201, imported.text)
            artifact_ids.append(imported.json()["artifact_id"])
            response = self.client.post(f"/api/models/{artifact_ids[-1]}/register")
            self.assertEqual(response.status_code, 201, response.text)
            registered.append(response.json())

        self.assertNotEqual(artifact_ids[0], artifact_ids[1])
        self.assertEqual([item["registry_version"] for item in registered], [1, 2])
        self.assertEqual(registered[0]["target"], registered[1]["target"])
        self.assertFalse(registered[0]["provenance_verified"])
        duplicate = self.client.post(f"/api/models/{artifact_ids[0]}/register")
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.json(), registered[0])
        listed = self.client.get("/api/models").json()
        self.assertEqual([item["registry_version"] for item in listed], [1, 2])
        self.assertEqual([item["artifact_id"] for item in listed], artifact_ids)

        first_activation = self.client.post(f"/api/models/{artifact_ids[0]}/activate")
        self.assertEqual(first_activation.status_code, 200, first_activation.text)
        repeated = self.client.post(f"/api/models/{artifact_ids[0]}/activate")
        self.assertEqual(repeated.json(), first_activation.json())
        active = self.client.get("/api/models/active").json()
        self.assertEqual(active[0]["artifact_id"], artifact_ids[0])
        self.assertEqual(active[0]["registry_version"], 1)

        self.assertEqual(
            self.client.post(f"/api/models/{artifact_ids[1]}/activate").status_code, 200
        )
        self.assertEqual(
            self.client.post(f"/api/models/{artifact_ids[0]}/activate").status_code, 200
        )
        with Session(
            _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        ) as session:
            history = session.scalars(select(ModelActivation).order_by(ModelActivation.id)).all()
            models = session.scalars(
                select(ModelRegistration).order_by(ModelRegistration.registry_version)
            ).all()
        self.assertEqual(
            [row.artifact_id for row in history],
            [artifact_ids[0], artifact_ids[1], artifact_ids[0]],
        )
        self.assertEqual([row.registry_version for row in models], [1, 2])
        self.assertEqual(
            self.client.get("/api/models/active").json()[0]["artifact_id"], artifact_ids[0]
        )

    def test_model_registry_rejects_unregistered_missing_and_corrupt_artifacts(self):
        missing_id = "f" * 64
        self.assertEqual(self.client.post(f"/api/models/{missing_id}/register").status_code, 404)
        self.assertEqual(self.client.post(f"/api/models/{missing_id}/activate").status_code, 404)
        self.assertEqual(self.client.post("/api/models/not-a-sha/register").status_code, 422)

        bundle = _valid_model_bundle()
        imported = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        artifact_id = imported.json()["artifact_id"]
        self.assertEqual(self.client.post(f"/api/models/{artifact_id}/activate").status_code, 404)
        artifact = Path(self.temp_dir.name) / "models" / f"{artifact_id}.qmodel"
        artifact.write_bytes(b"corrupt")
        self.assertEqual(self.client.post(f"/api/models/{artifact_id}/register").status_code, 409)
        self.assertEqual(self.client.get("/api/models").json(), [])

        artifact.write_bytes(bundle)
        registered = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(registered.status_code, 201, registered.text)
        artifact.write_bytes(b"corrupt")
        self.assertEqual(self.client.post(f"/api/models/{artifact_id}/activate").status_code, 409)
        self.assertEqual(self.client.get("/api/models/active").json(), [])

    def test_model_registry_actions_reject_metadata_that_differs_from_bundle(self):
        imported = self.client.post(
            "/api/models/import",
            content=_valid_model_bundle(),
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        artifact_id = imported.json()["artifact_id"]
        self.assertEqual(self.client.post(f"/api/models/{artifact_id}/register").status_code, 201)
        self.assertEqual(self.client.post(f"/api/models/{artifact_id}/activate").status_code, 200)

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        mismatches = {
            "target": "unsupported_target",
            "model_type": "lightgbm",
            "bundle_version": "unexpected-version",
            "feature_columns": ["unexpected_feature"],
            "validation_mse": 0.003,
            "provenance_verified": True,
        }
        for field, invalid_value in mismatches.items():
            with self.subTest(field=field), Session(engine) as session:
                registration = session.get(ModelRegistration, artifact_id)
                original_value = getattr(registration, field)
                setattr(registration, field, invalid_value)
                session.commit()

            self.assertEqual(
                self.client.post(f"/api/models/{artifact_id}/register").status_code,
                409,
                field,
            )
            self.assertEqual(
                self.client.post(f"/api/models/{artifact_id}/activate").status_code,
                409,
                field,
            )
            self.assertEqual(
                self.client.get("/api/models/active").status_code,
                409,
                field,
            )
            self.assertEqual(self.client.get("/api/models").status_code, 409, field)
            self.assertEqual(
                self.client.get(f"/api/models/{artifact_id}/importance").status_code,
                409,
                field,
            )
            if field == "feature_columns":
                prediction = self.client.post(
                    f"/api/models/{artifact_id}/predict",
                    json={
                        "as_of": "2025-01-31",
                        "eligible_symbols": ["AAA"],
                        "eligibility_source": "schema-mismatch fixture",
                    },
                )
                self.assertEqual(prediction.status_code, 409, field)

            with Session(engine) as session:
                registration = session.get(ModelRegistration, artifact_id)
                setattr(registration, field, original_value)
                session.commit()

        self.assertEqual(self.client.get("/api/models").status_code, 200)
        self.assertEqual(self.client.get("/api/models/active").status_code, 200)

    def test_model_importance_requires_matching_registered_artifact(self):
        imported = self.client.post(
            "/api/models/import",
            content=_valid_model_bundle(),
            headers={"Content-Type": "application/octet-stream"},
        )
        artifact_id = imported.json()["artifact_id"]
        self.assertEqual(
            self.client.get(f"/api/models/{artifact_id}/importance").status_code, 404
        )
        self.assertEqual(
            self.client.post(f"/api/models/{artifact_id}/register").status_code, 201
        )

        response = self.client.get(f"/api/models/{artifact_id}/importance")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["artifact_id"], artifact_id)
        self.assertEqual(result["method"], "ridge_standardized_coefficient")
        self.assertFalse(result["provenance_verified"])
        self.assertEqual([row["feature"] for row in result["features"]], list(FEATURE_COLUMNS))
        self.assertTrue(all(np.isfinite(row["value"]) for row in result["features"]))

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            registration = session.get(ModelRegistration, artifact_id)
            registration.model_type = "lightgbm"
            session.commit()
        self.assertEqual(
            self.client.get(f"/api/models/{artifact_id}/importance").status_code, 409
        )

    def test_local_inference_uses_exact_signal_bars_and_returns_forecasts_only(self):
        imported = self.client.post(
            "/api/models/import",
            content=_valid_model_bundle(),
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        artifact_id = imported.json()["artifact_id"]
        inference_payload = {
            "as_of": "2025-01-31",
            "eligible_symbols": ["BBB", "AAA"],
            "eligibility_source": "PIT fixture",
        }
        unregistered = self.client.post(
            f"/api/models/{artifact_id}/predict", json=inference_payload
        )
        self.assertEqual(unregistered.status_code, 404, unregistered.text)
        registration = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(registration.status_code, 201, registration.text)

        sessions = xnys_sessions(date(2024, 1, 2), date(2025, 2, 1))[-220:]
        default_eligibility = self.client.get(
            "/api/universes/default/eligibility",
            params={"as_of": sessions[-1].isoformat()},
        ).json()
        bars = verifiable_synthetic_daily_bars(
            tuple(sorted({"SPY", "AAA", "BBB", *default_eligibility["symbols"]})),
            sessions,
            seed=12,
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        response = self.client.post(
            f"/api/models/{artifact_id}/predict",
            json={**inference_payload, "as_of": sessions[-1].isoformat()},
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["signal_session"], sessions[-1].isoformat())
        self.assertEqual(result["target"], "absolute_five_session_open_to_open_return")
        self.assertEqual([row["symbol"] for row in result["predictions"]], ["AAA", "BBB"])
        np.testing.assert_allclose(
            [row["expected_absolute_return_5d"] for row in result["predictions"]], [0.05, 0.05]
        )
        self.assertTrue(result["forecast_only"])
        self.assertFalse(result["orders_created"])
        self.assertFalse(result["data_freshness_verified"])
        self.assertEqual(
            result["data_availability"]["status"],
            "synthetic_only_not_market_evidence",
        )
        self.assertFalse(result["eligibility_source_verified"])
        self.assertNotIn("weights", result)
        self.assertNotIn("universe_snapshot", result)
        default_payload = {
            "as_of": sessions[-1].isoformat(),
            "universe_id": default_eligibility["universe_id"],
            "universe_version": default_eligibility["version"],
        }
        default_response = self.client.post(
            f"/api/models/{artifact_id}/predict", json=default_payload
        )
        self.assertEqual(default_response.status_code, 200, default_response.text)
        default_result = default_response.json()
        self.assertEqual(
            default_result["universe_snapshot"], default_etf_universe_snapshot()
        )
        self.assertEqual(
            default_result["eligibility_source"], default_eligibility["eligibility_source"]
        )
        self.assertEqual(
            [row["symbol"] for row in default_result["predictions"]],
            default_eligibility["symbols"],
        )
        self.assertFalse(default_result["eligibility_source_verified"])
        self.assertFalse(default_result["data_freshness_verified"])
        self.assertFalse(default_result["provenance_verified"])
        self.assertTrue(default_result["forecast_only"])
        self.assertFalse(default_result["orders_created"])
        for invalid_payload in (
            {**default_payload, "universe_version": 2},
            {**default_payload, "universe_id": "unknown-v1"},
            {**default_payload, "universe_version": True},
            {
                **default_payload,
                "eligible_symbols": default_eligibility["symbols"],
                "eligibility_source": default_eligibility["eligibility_source"],
            },
        ):
            invalid = self.client.post(
                f"/api/models/{artifact_id}/predict", json=invalid_payload
            )
            self.assertEqual(invalid.status_code, 422, invalid.text)

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            session.get(ModelRegistration, artifact_id).model_type = "lightgbm"
            session.commit()
        mismatch = self.client.post(
            f"/api/models/{artifact_id}/predict",
            json={**inference_payload, "as_of": sessions[-1].isoformat()},
        )
        self.assertEqual(mismatch.status_code, 409, mismatch.text)

    def test_observed_inference_ignores_corrections_received_after_cutoff(self):
        imported = self.client.post(
            "/api/models/import",
            content=_valid_model_bundle(),
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        artifact_id = imported.json()["artifact_id"]
        self.assertEqual(
            self.client.post(f"/api/models/{artifact_id}/register").status_code, 201
        )
        sessions = xnys_sessions(date(2024, 1, 2), date(2025, 2, 1))[-220:]
        signal_session = sessions[-1]
        universe = self.client.get(
            "/api/universes/default/eligibility",
            params={"as_of": signal_session.isoformat()},
        ).json()
        symbols = tuple(sorted({"SPY", "AAA", *universe["symbols"]}))
        base_bars = verifiable_synthetic_daily_bars(symbols, sessions, seed=54)
        observed_bars = tuple(
            replace(
                bar,
                provider="Fixture",
                license="local fixture",
                data_origin="provider_api",
                retrieved_at=datetime.combine(
                    bar.session, datetime_time(19), ZoneInfo("America/New_York")
                ),
            )
            for bar in base_bars
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put(observed_bars)
        original = next(
            bar
            for bar in observed_bars
            if bar.symbol == "AAA" and bar.session == signal_session
        )
        corrected_close = original.close * 1.5
        corrected = replace(
            original,
            close=corrected_close,
            high=max(original.high, corrected_close),
            adjusted_close=corrected_close,
            adjusted_high=max(original.adjusted_high, corrected_close),
            retrieved_at=datetime.combine(
                signal_session, datetime_time(20), ZoneInfo("America/New_York")
            ),
        )
        request = {
            "as_of": signal_session.isoformat(),
            "eligible_symbols": ["AAA"],
            "eligibility_source": "receipt cutoff fixture",
            "availability_policy": "observed_receipt",
            "signal_cutoff_time": "19:00",
        }

        with patch("app.main._stored_bar_allows_v2_scopes", return_value=True):
            response = self.client.post(
                f"/api/models/{artifact_id}/predict", json=request
            )
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result["data_availability"]["status"], "observed_receipt")
            self.assertEqual(
                result["data_availability"]["signal_cutoff"],
                datetime.combine(
                    signal_session, datetime_time(19), ZoneInfo("America/New_York")
                ).isoformat(),
            )
            self.assertRegex(
                result["data_availability"]["receipt_lineage_sha256"],
                r"^[0-9a-f]{64}$",
            )
            self.assertFalse(result["data_freshness_verified"])

        with ParquetMarketDataStore(database) as store:
            store.put((corrected,))
        with patch("app.main._stored_bar_allows_v2_scopes", return_value=True):
            repeated = self.client.post(
                f"/api/models/{artifact_id}/predict", json=request
            )
        self.assertEqual(repeated.status_code, 200, repeated.text)
        repeated_result = repeated.json()
        self.assertEqual(result["predictions"], repeated_result["predictions"])
        self.assertEqual(
            result["data_availability"]["receipt_lineage_sha256"],
            repeated_result["data_availability"]["receipt_lineage_sha256"],
        )

    def test_observed_availability_rejects_mixed_synthetic_receipts(self):
        previous_session, signal_session = xnys_sessions(
            date(2025, 1, 2), date(2025, 1, 8)
        )[-2:]
        synthetic_bars = verifiable_synthetic_daily_bars(
            ("AAA", "BBB"), (previous_session, signal_session), seed=91
        )
        synthetic = replace(
            next(
                bar
                for bar in synthetic_bars
                if bar.symbol == "AAA" and bar.session == previous_session
            ),
            retrieved_at=datetime.combine(
                previous_session, datetime_time(19), ZoneInfo("America/New_York")
            ),
        )
        provider = replace(
            next(
                bar
                for bar in synthetic_bars
                if bar.symbol == "BBB" and bar.session == signal_session
            ),
            provider="Fixture",
            license="local fixture",
            data_origin="provider_api",
            retrieved_at=datetime.combine(
                signal_session, datetime_time(19), ZoneInfo("America/New_York")
            ),
        )

        def observation(observation_id, bar):
            return {
                "observation_id": observation_id,
                "symbol": bar.symbol,
                "session": bar.session,
                "retrieved_at": bar.retrieved_at,
                "content_sha256": "0" * 64,
                "bar": bar,
            }

        with self.assertRaisesRegex(ValueError, "synthetic bars"):
            main._select_observed_signal_history(
                {
                    "AAA": (observation(1, synthetic),),
                    "BBB": (observation(2, provider),),
                },
                {"AAA", "BBB"},
                previous_session,
                signal_session,
                signal_session,
                "19:00",
            )

    def test_local_inference_with_empty_history_returns_clear_safe_error(self):
        imported = self.client.post(
            "/api/models/import",
            content=_valid_model_bundle(),
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        artifact_id = imported.json()["artifact_id"]
        self.assertEqual(
            self.client.post(f"/api/models/{artifact_id}/register").status_code, 201
        )

        response = self.client.post(
            f"/api/models/{artifact_id}/predict",
            json={
                "as_of": "2025-01-31",
                "eligible_symbols": ["AAA"],
                "eligibility_source": "empty-history fixture",
            },
        )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(
            response.json(),
            {"detail": "complete point-in-time data is unavailable for the requested universe"},
        )

    def test_provider_inference_rejects_consumed_bars_without_v2_local_scopes(self):
        manifest = self._dataset_manifest_v2()
        manifest["license_review"]["local_visualization_allowed"] = True
        registered_manifest = self.client.post(
            "/api/training-dataset-manifests", json=manifest
        )
        self.assertEqual(registered_manifest.status_code, 201, registered_manifest.text)
        bundle = _valid_model_bundle(registered_manifest.json()["sha256"], provider="tiingo")
        imported = self.client.post(
            "/api/models/import",
            content=bundle,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(imported.status_code, 201, imported.text)
        artifact_id = imported.json()["artifact_id"]
        registered = self.client.post(f"/api/models/{artifact_id}/register")
        self.assertEqual(registered.status_code, 201, registered.text)

        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        bars = []
        for symbol, personal, local, retention, derived in (
            ("AAA", False, True, True, True),
            ("BBB", True, False, True, True),
            ("CCC", True, True, False, True),
            ("DDD", True, True, True, False),
        ):
            review = _versioned_rights_review(
                json.loads(TIINGO_REVIEW),
                personal_research_allowed=personal,
                local_visualization_allowed=local,
                derived_artifacts_allowed=derived,
            )
            if not retention:
                review["local_retention_allowed"] = False
            bars.append(
                DailyOHLCV(
                    symbol,
                    date(2024, 6, 3),
                    10,
                    12,
                    9,
                    11,
                    100,
                    "Tiingo",
                    "fixture",
                    rights_review_json=json.dumps(
                        review, sort_keys=True, separators=(",", ":")
                    ),
                    data_origin="provider_api",
                )
            )
        with ParquetMarketDataStore(database) as store:
            store.put(bars)

        for symbol in ("AAA", "BBB", "CCC", "DDD"):
            with self.subTest(symbol=symbol), patch(
                "app.main.infer_five_session_returns"
            ) as infer:
                rejected = self.client.post(
                    f"/api/models/{artifact_id}/predict",
                    json={
                        "as_of": "2025-01-31",
                        "eligible_symbols": [symbol],
                        "eligibility_source": "provider-rights fixture",
                    },
                )
                self.assertEqual(rejected.status_code, 403, rejected.text)
                infer.assert_not_called()

        with ParquetMarketDataStore(database) as store:
            for index, symbol in enumerate(("AAA", "BBB", "CCC", "DDD")):
                self.assertEqual(
                    store.get_daily(symbol, date(2024, 6, 3), date(2024, 6, 3)),
                    (bars[index],),
                )

    def test_local_inference_rejects_invalid_dates_duplicates_and_missing_model(self):
        payload = {
            "as_of": "2025-02-01",
            "eligible_symbols": ["AAA"],
            "eligibility_source": "PIT fixture",
        }
        self.assertEqual(
            self.client.post(f"/api/models/{'a' * 64}/predict", json=payload).status_code, 422
        )
        payload["as_of"] = "2025-01-31"
        payload["eligible_symbols"] = ["AAA", "aaa"]
        self.assertEqual(
            self.client.post(f"/api/models/{'a' * 64}/predict", json=payload).status_code, 422
        )
        payload["eligible_symbols"] = ["AAA"]
        self.assertEqual(
            self.client.post(f"/api/models/{'a' * 64}/predict", json=payload).status_code, 404
        )

    def test_model_import_rejects_wrong_content_type_invalid_bundle_and_oversize_body(self):
        wrong_type = self.client.post("/api/models/import", json={"bundle": "no"})
        self.assertEqual(wrong_type.status_code, 415)
        self.assertEqual(
            self.client.post(
                "/api/models/import",
                content=b"not a model",
                headers={"Content-Type": "application/octet-stream"},
            ).status_code,
            422,
        )
        with patch("app.main.MAX_MODEL_BUNDLE_BYTES", 4):
            too_large = self.client.post(
                "/api/models/import",
                content=iter((b"12", b"345")),
                headers={"Content-Type": "application/octet-stream"},
            )
        self.assertEqual(too_large.status_code, 413)


class TestFeatureAvailabilityContract(unittest.TestCase):
    def test_feature_availability_binds_mode_history_hash_and_cutoff(self):
        history_sha256 = "a" * 64
        observed_manifest = {
            "files": {
                "bars.parquet": "b" * 64,
                "eligibility.parquet": "c" * 64,
                "observation_history.parquet": history_sha256,
            },
            "observation_history": {
                "format": "quantlab-observation-history-v1",
                "file": "observation_history.parquet",
            },
        }
        job = {"dataset": {"provider": "alpaca", "signal_cutoff_minutes_after_close": 30}}
        expected = main._expected_feature_availability(observed_manifest, job)
        self.assertEqual(
            expected,
            {
                "mode": "observed_receipt",
                "history_sha256": history_sha256,
                "signal_cutoff_minutes_after_close": 30,
            },
        )
        main._validate_feature_availability(
            main.FeatureAvailability.model_validate(expected), observed_manifest, job
        )
        for forged in (
            {**expected, "history_sha256": "d" * 64},
            {**expected, "signal_cutoff_minutes_after_close": 31},
            {key: value for key, value in expected.items() if key != "history_sha256"},
        ):
            with self.subTest(forged=forged), self.assertRaises(ValueError):
                main._validate_feature_availability(
                    main.FeatureAvailability.model_validate(forged), observed_manifest, job
                )

    def test_reconstructed_and_synthetic_modes_are_explicit(self):
        provider_job = {
            "dataset": {"provider": "tiingo", "signal_cutoff_minutes_after_close": 0}
        }
        reconstructed = {"files": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64}}
        self.assertEqual(
            main._expected_feature_availability(reconstructed, provider_job),
            {"mode": "reconstructed_snapshot", "signal_cutoff_minutes_after_close": 0},
        )
        synthetic_job = {
            "dataset": {"provider": "synthetic", "signal_cutoff_minutes_after_close": 0}
        }
        synthetic_manifest = {"files": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64}}
        self.assertEqual(
            main._expected_feature_availability(synthetic_manifest, synthetic_job),
            {"mode": "synthetic", "signal_cutoff_minutes_after_close": 0},
        )
        self.assertEqual(
            main._expected_eligibility_availability(reconstructed, provider_job),
            {"mode": "reconstructed_snapshot", "basis": "current_manifest_snapshot_unverified"},
        )
        self.assertEqual(
            main._expected_eligibility_availability(synthetic_manifest, synthetic_job),
            {"mode": "synthetic", "basis": "synthetic_generated_eligibility"},
        )
        with self.assertRaises(ValidationError):
            main.FeatureAvailability.model_validate(
                {"mode": "observed_receipt", "signal_cutoff_minutes_after_close": 0}
            )
        with self.assertRaises(ValidationError):
            main.FeatureAvailability.model_validate(
                {"mode": "synthetic", "signal_cutoff_minutes_after_close": 1}
            )
        with self.assertRaises(ValidationError):
            main.EligibilityAvailability.model_validate(
                {"mode": "reconstructed_snapshot", "basis": "synthetic_generated_eligibility"}
            )

    def test_hyperparameter_eligibility_claim_is_validated_without_feature_claim(self):
        manifest = {
            "files": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64}
        }
        job = {"dataset": {"provider": "alpaca"}}
        eligibility = main.EligibilityAvailability.model_validate(
            {"mode": "synthetic", "basis": "synthetic_generated_eligibility"}
        )
        with self.assertRaisesRegex(ValueError, "absent from its output schema"):
            main._validate_report_availability(
                None, eligibility, manifest, job, set(), label="hyperparameter search"
            )
        with self.assertRaisesRegex(ValueError, "eligibility availability"):
            main._validate_report_availability(
                None,
                eligibility,
                manifest,
                job,
                {"eligibility_availability"},
                label="hyperparameter search",
            )


if __name__ == "__main__":
    unittest.main()
