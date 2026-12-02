"""Focused API coverage for supervised local paper-session lifecycle."""

import os
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from math import fsum, sin
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import app.main as main
from alembic import command
from alembic.config import Config
from app.broker import ExecutionMode, MarketOrderRequest, OrderSnapshot
from app.main import (
    BrokerOrderIntent,
    SupervisedPaperSession,
    _engines,
    _migrated_databases,
    app,
)
from fastapi.testclient import TestClient
from quantlab_core import (
    CovarianceEstimate,
    DailyOHLCV,
    OptimizerDiagnostics,
    PreTradeRiskContext,
    RebalanceEvent,
    next_xnys_session,
    previous_xnys_session,
    xnys_sessions,
)
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

SIGNAL_SESSION = date(2025, 1, 3)


class SupervisedPaperSessionTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_data_dir = os.environ.get("QUANTLAB_DATA_DIR")
        os.environ["QUANTLAB_DATA_DIR"] = self.temp_dir.name
        self.client = TestClient(app)
        self.client.__enter__()
        self.account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 10000}
        ).json()
        self.strategy = self.client.post(
            "/api/strategies",
            json={
                "name": "Session strategy",
                "config": {
                    "eligibility_source": "fixed test universe",
                    "eligible_symbols_by_session": {SIGNAL_SESSION.isoformat(): ["AAA"]},
                },
            },
        ).json()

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

    def start_session(self):
        response = self.client.post(
            "/api/paper-trading/sessions",
            json={"account_id": self.account["id"], "strategy_id": self.strategy["id"]},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def wait_for_session(self, session_id, expected):
        deadline = time.monotonic() + 5
        last = None
        while time.monotonic() < deadline:
            response = self.client.get(
                "/api/paper-trading/sessions", params={"account_id": self.account["id"]}
            )
            self.assertEqual(response.status_code, 200, response.text)
            last = next(row for row in response.json() if row["id"] == session_id)
            if last["last_signal_status"] in expected:
                return last
            time.sleep(0.01)
        self.fail(f"session signal did not reach {expected}: {last}")

    def request_for(self, client_order_id, quantity=1.0):
        return MarketOrderRequest(
            client_order_id=client_order_id,
            symbol="AAA",
            side="buy",
            quantity=quantity,
            signal_session=SIGNAL_SESSION,
        )

    def target_event(
        self,
        weights=None,
        cash_weight=1.0,
        signal_session=SIGNAL_SESSION,
        optimizer_diagnostics=None,
    ):
        return RebalanceEvent(
            signal_session,
            next_xnys_session(signal_session),
            (),
            {} if weights is None else weights,
            cash_weight,
            optimizer_diagnostics=optimizer_diagnostics,
        )

    def optimizer_inputs(self):
        return {
            "method": "mean_variance",
            "scope": "effective_optimizer_settings_only",
            "signal_session": SIGNAL_SESSION.isoformat(),
            "horizon_sessions": 5,
            "risk_aversion": 1.0,
            "max_weight": 0.2,
            "constraints": {
                "current_weights": {"AAA": 0.0},
                "turnover_penalty": 0.5,
                "transaction_cost_model": {
                    "commission_bps": 0.0,
                    "slippage_bps": 0.0,
                    "cost_basis": "modeled_not_observed",
                },
                "min_cash_weight": 0.0,
                "symbol_max_weights": None,
                "average_daily_dollar_volume": {"AAA": 100_000.0},
                "portfolio_equity": 10_000.0,
                "participation_rate": 0.01,
                "sector_exposures": {"AAA": {"Technology": 1.0}},
                "max_sector_exposure": 0.8,
            },
        }

    def configure_mean_variance_strategy(self):
        response = self.client.patch(
            f"/api/strategies/{self.strategy['id']}",
            json={
                "config": {
                    "eligibility_source": "optimizer test universe",
                    "eligible_symbols_by_session": {
                        SIGNAL_SESSION.isoformat(): ["AAA", "BBB"]
                    },
                    "allocation_method": "mean_variance",
                    "risk_aversion": 1.0,
                    "turnover_penalty": 0.5,
                    "min_cash_weight": 0.0,
                    "max_weight": 0.2,
                    "sector_exposures_by_session": {
                        SIGNAL_SESSION.isoformat(): {
                            "AAA": {"Technology": 1.0},
                            "BBB": {"Finance": 1.0},
                        }
                    },
                    "max_sector_exposure": 0.8,
                }
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.strategy = response.json()

    def target_lineage(self):
        entries = []
        return {
            "provider_labels": ["synthetic"],
            "data_origins": ["synthetic_generated"],
            "operator_rights_attestations": [],
            "parameters": {},
            "account_ledger_bar_inputs": entries,
            "account_ledger_bar_count": 0,
            "account_ledger_bar_inputs_sha256": main._paper_target_ledger_lineage_digest(
                entries
            ),
        }

    def test_optimizer_migration_preserves_legacy_target_as_null(self):
        data_dir = Path(self.temp_dir.name) / "legacy"
        data_dir.mkdir()
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        db_path = data_dir / "quantlab.db"
        with patch.dict(os.environ, {"QUANTLAB_DATA_DIR": str(data_dir)}):
            command.upgrade(config, "0017_supervised_target_order_requests")
            engine = create_engine(f"sqlite:///{db_path}")
            try:
                with engine.begin() as connection:
                    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                    connection.exec_driver_sql(
                        """INSERT INTO supervised_paper_target_snapshots
                            (id, session_id, signal_session, strategy_id, strategy_version,
                             strategy_name, status, weights, cash_weight, rights_lineage,
                             planned_order_ids, planned_order_requests,
                             durable_order_intent_ids, error, created_at, updated_at)
                            VALUES ('legacy', 'session', '2025-01-03', 1, 1, 'legacy',
                                    'generated', '{"AAA":0.1}', 0.9, '{}', '[]', NULL,
                                    '[]', NULL, '2025-01-03', '2025-01-03')"""
                    )
            finally:
                engine.dispose()
            command.upgrade(config, "head")
            engine = create_engine(f"sqlite:///{db_path}")
            try:
                with engine.connect() as connection:
                    row = connection.execute(
                        text(
                            "SELECT optimizer_diagnostics, optimizer_inputs "
                            "FROM supervised_paper_target_snapshots WHERE id = 'legacy'"
                        )
                    ).one()
                self.assertEqual(row, (None, None))
            finally:
                engine.dispose()

    def bars(self, symbol, start, end):
        from quantlab_core import DailyOHLCV

        if symbol != "AAA":
            return ()
        rows = tuple(
            DailyOHLCV(
                "AAA", day, 10, 10, 10, 10, 100000,
                corporate_actions_status="verified",
            )
            for day in (SIGNAL_SESSION, date(2025, 1, 6))
        )
        return tuple(row for row in rows if start <= row.session <= end)

    def test_paper_account_view_collects_every_history_and_mark_bar(self):
        signal_day = date(2024, 12, 31)
        fill_day = date(2025, 1, 2)
        mark_day = SIGNAL_SESSION
        history = [
            DailyOHLCV(
                "AAA",
                day,
                10,
                10,
                10,
                10,
                100_000,
                "Fixture",
                "test only",
                dividend_cash=0.5 if day == mark_day else 0.0,
                corporate_actions_status="verified",
            )
            for day in (signal_day, fill_day, mark_day)
        ]
        request = MarketOrderRequest(
            client_order_id="ledger-history-order",
            symbol="AAA",
            side="buy",
            quantity=1.0,
            signal_session=signal_day,
        )
        filled = OrderSnapshot(
            mode=ExecutionMode.LOCAL_SIMULATED,
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            side=request.side,
            quantity=request.quantity,
            signal_session=request.signal_session,
            eligible_session=request.eligible_session,
            status="filled",
            filled_quantity=1.0,
            average_fill_price_usd=10.0,
        )
        intent = BrokerOrderIntent(
            broker_mode=ExecutionMode.LOCAL_SIMULATED.value,
            broker_account_id=self.account["id"],
            client_order_id=request.client_order_id,
            request=request.model_dump(mode="json"),
            status="filled",
            snapshot=filled.model_dump(mode="json"),
        )
        account = main.SimulatedAccount(
            id=self.account["id"], initial_cash_usd=10_000
        )
        used_bars = {}

        def market_bars(symbol, start, end):
            return tuple(
                bar
                for bar in history
                if bar.symbol == symbol and start <= bar.session <= end
            )

        with patch("app.main._paper_market_bars", side_effect=market_bars):
            view, _, data_session = main._paper_account_view(
                account, [intent], through=mark_day, used_bars=used_bars
            )

        self.assertEqual(data_session, mark_day)
        self.assertEqual(
            view["positions"],
            [{"symbol": "AAA", "quantity": 1.0, "market_value_usd": 10.0}],
        )
        self.assertEqual(
            set(used_bars),
            {("AAA", signal_day), ("AAA", fill_day), ("AAA", mark_day)},
        )

    def account_intents(self):
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as db:
            return db.scalars(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_account_id == self.account["id"]
                )
            ).all()

    def test_paper_session_cutoff_uses_exchange_date_before_pacific_midnight(self):
        now = datetime(2025, 1, 4, 5, 30, tzinfo=timezone.utc)
        self.assertEqual(
            now.astimezone(ZoneInfo("America/Los_Angeles")).date(), date(2025, 1, 3)
        )
        self.assertEqual(
            now.astimezone(ZoneInfo("America/New_York")).date(), date(2025, 1, 4)
        )
        self.assertEqual(main._paper_session_cutoff(now), date(2025, 1, 3))

    def test_start_snapshots_strategy_version_and_configuration(self):
        created = self.start_session()
        changed = self.client.patch(
            f"/api/strategies/{self.strategy['id']}",
            json={"name": "Changed strategy", "config": {"market_symbol": "BBB"}},
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        sessions = self.client.get(
            "/api/paper-trading/sessions", params={"account_id": self.account["id"]}
        ).json()
        self.assertEqual(len(sessions), 1)
        saved = sessions[0]
        self.assertEqual(saved["id"], created["id"])
        self.assertNotIn("strategy_config", saved)
        self.assertNotIn("model_registration", saved)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as db:
            snapshot = db.get(SupervisedPaperSession, created["id"])
            self.assertEqual(snapshot.strategy_version, self.strategy["version"])
            self.assertEqual(snapshot.strategy_name, self.strategy["name"])
            self.assertEqual(
                snapshot.strategy_config,
                main._validated_strategy_config(self.strategy["config"]),
            )
            self.assertIsNone(snapshot.model_registration)
        self.assertEqual(saved["mode"], "local_simulated")
        self.assertEqual(saved["data_source"], "replayed_bars")
        self.assertIsInstance(saved["process_id"], int)
        self.assertIsNone(saved["last_reconciliation_at"])

    def test_account_reconciliation_records_timestamp_for_active_session(self):
        supervised = self.start_session()
        response = self.client.post(
            f"/api/paper-trading/accounts/{self.account['id']}/reconcile"
        )
        self.assertEqual(response.status_code, 200, response.text)
        sessions = self.client.get(
            "/api/paper-trading/sessions", params={"account_id": self.account["id"]}
        ).json()
        saved = next(row for row in sessions if row["id"] == supervised["id"])
        self.assertIsNotNone(saved["last_reconciliation_at"])

    def test_failed_account_lookup_does_not_record_reconciliation_timestamp(self):
        supervised = self.start_session()
        failure = {
            "updated_order_ids": [],
            "discrepancies": ["order_list_failed"],
            "canceled_order_ids": [],
            "failures": [{"order_id": "*", "code": "order_list_failed"}],
        }
        with patch("app.main.reconcile_broker_orders", return_value=failure):
            response = self.client.post(
                f"/api/paper-trading/accounts/{self.account['id']}/reconcile"
            )
        self.assertEqual(response.status_code, 200, response.text)
        sessions = self.client.get(
            "/api/paper-trading/sessions", params={"account_id": self.account["id"]}
        ).json()
        saved = next(row for row in sessions if row["id"] == supervised["id"])
        self.assertIsNone(saved["last_reconciliation_at"])

    def test_generated_signal_uses_local_paper_risk_and_order_path(self):
        self.configure_mean_variance_strategy()
        session = self.start_session()
        with (
            patch(
                "app.main._build_supervised_session_orders",
                return_value=(
                    [self.request_for("session-order")],
                    self.target_event(
                        {"AAA": 0.001},
                        0.999,
                        optimizer_diagnostics=OptimizerDiagnostics(
                            expected_return_5d=0.01,
                            expected_risk_5d=0.02,
                            turnover_fraction=0.001,
                            estimated_cost_fraction=0.0,
                            actual_sector_exposure={"Technology": 0.0},
                            target_sector_exposure={"Technology": 0.001},
                            sector_classifications={"AAA": {"Technology": 1.0}},
                        ),
                    ),
                    self.target_lineage(),
                    self.optimizer_inputs(),
                ),
            ),
            patch("app.main._paper_market_bars", side_effect=self.bars),
        ):
            request = self.client.post(
                f"/api/paper-trading/sessions/{session['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(request.status_code, 202, request.text)
            saved = self.wait_for_session(session["id"], {"generated", "blocked", "failed"})
        self.assertEqual(saved["last_signal_status"], "generated")
        self.assertEqual(saved["last_signal_order_ids"], ["session-order"])
        self.assertEqual(saved["last_risk_outcome"], "passed")
        self.assertIsNone(saved["last_reconciliation_at"])
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["account_id"], self.account["id"])
        self.assertEqual(target["session_id"], session["id"])
        self.assertEqual(target["signal_session"], SIGNAL_SESSION.isoformat())
        self.assertEqual(target["strategy_id"], self.strategy["id"])
        self.assertEqual(target["strategy_version"], self.strategy["version"])
        self.assertEqual(target["status"], "generated")
        self.assertEqual(target["weights"], {"AAA": 0.001})
        self.assertAlmostEqual(target["cash_weight"], 0.999)
        self.assertEqual(
            target["optimizer_diagnostics"],
            {
                "expected_return_5d": 0.01,
                "expected_risk_5d": 0.02,
                "turnover_fraction": 0.001,
                "estimated_cost_fraction": 0.0,
                "actual_sector_exposure": {"Technology": 0.0},
                "target_sector_exposure": {"Technology": 0.001},
                "sector_classifications": {"AAA": {"Technology": 1.0}},
            },
        )
        self.assertEqual(target["optimizer_inputs"], self.optimizer_inputs())
        self.assertEqual(target["durable_order_intent_ids"], ["session-order"])
        intents = self.account_intents()
        self.assertEqual([item.client_order_id for item in intents], ["session-order"])
        self.assertEqual(intents[0].snapshot["status"], "filled")

        target_url = f"/api/paper-trading/accounts/{self.account['id']}/target"
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()
        self.assertEqual(self.client.get(target_url).json(), target)
        sessions = self.client.get(
            "/api/paper-trading/sessions", params={"account_id": self.account["id"]}
        ).json()
        self.assertEqual(sessions[0]["status"], "interrupted")

    def test_disconnected_worker_rejects_signal_without_queue_or_order_intent(self):
        supervised = self.start_session()
        with patch("app.main._supervised_session_worker", None):
            response = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "supervised session worker is disconnected")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as db:
            saved = db.get(SupervisedPaperSession, supervised["id"])
            self.assertIsNone(saved.pending_signal_session)
            self.assertEqual(saved.last_signal_status, "idle")
        self.assertEqual(self.account_intents(), [])

    def test_dead_worker_interrupts_queued_signal_and_preserves_recorded_order_ids(self):
        supervised = self.start_session()
        worker = main._supervised_session_worker
        stop = main._supervised_session_worker_stop
        self.assertIsNotNone(worker)
        self.assertIsNotNone(stop)
        stop.set()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as db:
            saved = db.get(SupervisedPaperSession, supervised["id"])
            saved.pending_signal_session = SIGNAL_SESSION
            saved.last_signal_session = SIGNAL_SESSION
            saved.last_signal_status = "queued"
            saved.last_signal_order_ids = []
            now = datetime.now(timezone.utc)
            request = self.request_for("already-recorded-order")
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="calculated",
                    weights={"AAA": 0.1},
                    cash_weight=0.9,
                    rights_lineage=self.target_lineage(),
                    planned_order_ids=["already-recorded-order"],
                    planned_order_requests=[request.model_dump(mode="json")],
                    durable_order_intent_ids=[],
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            intent_snapshot = OrderSnapshot(
                mode=ExecutionMode.LOCAL_SIMULATED,
                client_order_id=request.client_order_id,
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
                signal_session=request.signal_session,
                eligible_session=request.eligible_session,
                status="accepted",
                filled_quantity=0,
                average_fill_price_usd=None,
            )
            db.add(
                BrokerOrderIntent(
                    broker_mode=ExecutionMode.LOCAL_SIMULATED.value,
                    broker_account_id=self.account["id"],
                    client_order_id=request.client_order_id,
                    request=request.model_dump(mode="json"),
                    status="submitted",
                    snapshot=intent_snapshot.model_dump(mode="json"),
                )
            )
            db.commit()

        with (
            patch.object(main, "_supervised_session_worker", worker),
            patch.object(main, "_supervised_session_worker_stop", Event()),
            patch(
                "app.main._process_supervised_signal",
                side_effect=AssertionError("dead-worker cleanup must not replay work"),
            ),
        ):
            response = self.client.get(
                "/api/paper-trading/sessions",
                params={"account_id": self.account["id"]},
            )
            self.assertEqual(response.status_code, 200, response.text)
            result = next(row for row in response.json() if row["id"] == supervised["id"])
            self.assertEqual(result["status"], "interrupted")
            self.assertEqual(result["connection_state"], "disconnected")
            self.assertIsNone(result["pending_signal_session"])
            self.assertEqual(result["last_signal_status"], "failed")
            self.assertEqual(result["last_risk_outcome"], "not_applicable")
            self.assertEqual(result["last_signal_order_ids"], [])
            self.assertIn("inspect account orders before retrying", result["last_error"])
            target = self.client.get(
                f"/api/paper-trading/accounts/{self.account['id']}/target"
            ).json()
            self.assertEqual(target["status"], "failed")
            self.assertEqual(target["weights"], {"AAA": 0.1})
            self.assertEqual(
                target["durable_order_intent_ids"], ["already-recorded-order"]
            )
            self.assertEqual(target["planned_order_ids"], ["already-recorded-order"])
            self.assertTrue(target["error"])

            restart = self.client.post(
                "/api/paper-trading/sessions",
                json={
                    "account_id": self.account["id"],
                    "strategy_id": self.strategy["id"],
                },
            )
            self.assertEqual(restart.status_code, 503, restart.text)
            self.assertEqual(restart.json()["detail"], "supervised_session_worker_unavailable")
        intents = self.account_intents()
        self.assertEqual([item.client_order_id for item in intents], ["already-recorded-order"])

    def test_signal_builder_uses_point_in_time_features_and_exact_membership(self):
        prior_session = previous_xnys_session(SIGNAL_SESSION)
        warmup_sessions = xnys_sessions(
            prior_session - timedelta(days=365), SIGNAL_SESSION - timedelta(days=1)
        )[-200:]
        feature_sessions = (*warmup_sessions, SIGNAL_SESSION)
        membership = {
            day.isoformat(): (["AAA"] if day == SIGNAL_SESSION else ["AAA", "BBB"])
            for day in feature_sessions
        }
        config = {
            "eligibility_source": "fixed point-in-time test universe",
            "eligible_symbols_by_session": membership,
            "threshold": 0.0,
            "max_weight": 0.2,
            "allocation_method": "mean_variance",
            "risk_aversion": 1.0,
            "turnover_penalty": 0.0,
        }
        updated = self.client.patch(
            f"/api/strategies/{self.strategy['id']}", json={"config": config}
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        supervised_payload = self.start_session()

        history_sessions = xnys_sessions(
            date(SIGNAL_SESSION.year - 7, 1, 1), next_xnys_session(SIGNAL_SESSION)
        )
        bars = []
        for symbol, slope, phase in (("AAA", 0.25, 0.1), ("BBB", 0.75, 0.7), ("SPY", 0.1, 1.2)):
            for index, day in enumerate(history_sessions[:-1]):
                close = 40.0 + slope * index + 0.2 * sin(index * 0.13 + phase)
                open_price = close * (1 + 0.001 * sin(index * 0.17 + phase))
                bars.append(
                    DailyOHLCV(
                        symbol,
                        day,
                        open_price,
                        max(open_price, close) * 1.01,
                        min(open_price, close) * 0.99,
                        close,
                        100_000,
                        "Fixture",
                        "local only",
                        open_price,
                        max(open_price, close) * 1.01,
                        min(open_price, close) * 0.99,
                        close,
                        corporate_actions_status="verified",
                    )
                )
        future_close = 1_000_000_000.0
        future_bar = DailyOHLCV(
            "AAA",
            next_xnys_session(SIGNAL_SESSION),
            future_close,
            future_close,
            future_close,
            future_close,
            100_000,
            "Fixture",
            "local only",
            future_close,
            future_close,
            future_close,
            future_close,
            corporate_actions_status="verified",
        )

        class InMemoryMarketDataStore:
            rows = []
            calls = []

            def __init__(self, _path):
                pass

            def __enter__(self):
                return self

            def __exit__(self, _exc_type, _exc, _traceback):
                return False

            def get_daily(self, symbol, start, end):
                self.calls.append((symbol, start, end))
                # Deliberately return an overinclusive row to prove downstream
                # signal features and covariance remain bounded to the signal date.
                return tuple(
                    row for row in self.rows if row.symbol == symbol and row.session >= start
                )

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with (
            patch("app.main.ParquetMarketDataStore", InMemoryMarketDataStore),
            patch(
                "app.main._paper_market_bars",
                side_effect=lambda symbol, start, end: tuple(
                    row
                    for row in InMemoryMarketDataStore.rows
                    if row.symbol == symbol and start <= row.session <= end
                ),
            ),
            patch(
                "app.main.build_point_in_time_features",
                wraps=main.build_point_in_time_features,
            ) as feature_builder,
            patch(
                "app.main.momentum_baseline_predictions",
                wraps=main.momentum_baseline_predictions,
            ) as baseline,
            patch(
                "app.main.build_rebalance_events",
                wraps=main.build_rebalance_events,
            ) as rebalance_builder,
            patch(
                "app.main.estimate_5d_covariance_with_inputs",
                wraps=main.estimate_5d_covariance_with_inputs,
            ) as covariance_estimator,
            patch(
                "app.main.optimize_portfolio",
                wraps=main.optimize_portfolio,
            ) as optimizer,
            patch("app.main._stored_bar_allows_v2_scopes", return_value=True),
            patch("app.main._paper_target_rights_status", return_value="affirmative"),
            Session(engine) as db,
        ):
            supervised = db.get(SupervisedPaperSession, supervised_payload["id"])
            self.assertIsNotNone(supervised)
            prior_signal = previous_xnys_session(SIGNAL_SESSION)
            prior_request = MarketOrderRequest(
                client_order_id="previous-filled-order",
                symbol="AAA",
                side="buy",
                quantity=1.0,
                signal_session=prior_signal,
            )
            prior_fill = OrderSnapshot(
                mode=ExecutionMode.LOCAL_SIMULATED,
                client_order_id=prior_request.client_order_id,
                symbol=prior_request.symbol,
                side=prior_request.side,
                quantity=prior_request.quantity,
                signal_session=prior_request.signal_session,
                eligible_session=prior_request.eligible_session,
                status="filled",
                filled_quantity=1.0,
                average_fill_price_usd=10.0,
            )
            db.add(
                BrokerOrderIntent(
                    broker_mode=ExecutionMode.LOCAL_SIMULATED.value,
                    broker_account_id=supervised.account_id,
                    client_order_id=prior_request.client_order_id,
                    request=prior_request.model_dump(mode="json"),
                    status="filled",
                    snapshot=prior_fill.model_dump(mode="json"),
                )
            )
            db.commit()
            InMemoryMarketDataStore.rows = [*bars, future_bar]
            InMemoryMarketDataStore.calls = []
            with_future, with_future_target, with_future_lineage, with_future_optimizer = (
                main._build_supervised_session_orders(
                    db, supervised, SIGNAL_SESSION, main.Settings.from_env()
                )
            )
            future_queries = list(InMemoryMarketDataStore.calls)

            InMemoryMarketDataStore.rows = bars
            InMemoryMarketDataStore.calls = []
            (
                without_future,
                without_future_target,
                without_future_lineage,
                without_future_optimizer,
            ) = (
                main._build_supervised_session_orders(
                    db, supervised, SIGNAL_SESSION, main.Settings.from_env()
                )
            )
            historical_queries = list(InMemoryMarketDataStore.calls)

        for stage in (
            feature_builder,
            baseline,
            rebalance_builder,
            covariance_estimator,
            optimizer,
        ):
            self.assertEqual(stage.call_count, 2, f"{stage._mock_name} was bypassed")
        for call in covariance_estimator.call_args_list:
            expected = call.args[1]
            self.assertEqual(expected.signal_session, SIGNAL_SESSION)
            self.assertEqual(tuple(expected.values), ("AAA",))
            self.assertGreater(expected.values["AAA"], 0)
        for call in optimizer.call_args_list:
            expected, covariance = call.args[:2]
            self.assertEqual(expected.signal_session, SIGNAL_SESSION)
            self.assertEqual(covariance.signal_session, SIGNAL_SESSION)
            self.assertEqual(tuple(expected.values), ("AAA",))

        self.assertEqual(with_future, without_future)
        self.assertEqual([request.symbol for request in with_future], ["AAA"])
        self.assertTrue(with_future)
        self.assertTrue(all(request.side == "buy" for request in with_future))
        self.assertTrue(all(request.signal_session == SIGNAL_SESSION for request in with_future))
        self.assertTrue(
            all(
                request.eligible_session == next_xnys_session(SIGNAL_SESSION)
                for request in with_future
            )
        )
        signal_close = next(
            bar.close for bar in bars if bar.symbol == "AAA" and bar.session == SIGNAL_SESSION
        )
        self.assertLessEqual(
            sum(request.quantity * signal_close for request in with_future), 10_000 * 0.2 + 1e-6
        )
        self.assertEqual(
            [request.client_order_id for request in with_future],
            [request.client_order_id for request in without_future],
        )
        self.assertEqual(with_future_target.weights, without_future_target.weights)
        self.assertEqual(with_future_target.cash_weight, without_future_target.cash_weight)
        self.assertIsNotNone(with_future_target.optimizer_diagnostics)
        self.assertGreaterEqual(with_future_target.optimizer_diagnostics.expected_risk_5d, 0)
        self.assertIsNotNone(with_future_optimizer)
        self.assertEqual(with_future_optimizer, without_future_optimizer)
        self.assertEqual(with_future_optimizer["horizon_sessions"], 5)
        self.assertEqual(
            with_future_optimizer["constraints"]["transaction_cost_model"],
            {
                "commission_bps": 0.0,
                "slippage_bps": 0.0,
                "cost_basis": "modeled_not_observed",
            },
        )
        self.assertIsNone(with_future_target.optimizer_diagnostics.actual_sector_exposure)
        self.assertIsNone(with_future_target.optimizer_diagnostics.target_sector_exposure)
        self.assertIsNone(with_future_target.optimizer_diagnostics.sector_classifications)
        self.assertEqual(with_future_lineage, without_future_lineage)
        self.assertEqual(
            [
                entry["session"]
                for entry in with_future_lineage["account_ledger_bar_inputs"]
            ],
            [previous_xnys_session(SIGNAL_SESSION).isoformat(), SIGNAL_SESSION.isoformat()],
        )
        self.assertTrue(future_queries and historical_queries)
        self.assertTrue(all(end == SIGNAL_SESSION for _, _, end in future_queries))
        self.assertTrue(all(end == SIGNAL_SESSION for _, _, end in historical_queries))

    def test_observed_receipt_session_ignores_late_correction_and_keeps_lineage_stable(self):
        prior_session = previous_xnys_session(SIGNAL_SESSION)
        warmup_sessions = xnys_sessions(
            prior_session - timedelta(days=365), SIGNAL_SESSION - timedelta(days=1)
        )[-200:]
        feature_sessions = (*warmup_sessions, SIGNAL_SESSION)
        updated = self.client.patch(
            f"/api/strategies/{self.strategy['id']}",
            json={
                "config": {
                    "eligibility_source": "observed receipt cutoff fixture",
                    "eligible_symbols_by_session": {
                        day.isoformat(): ["AAA"] for day in feature_sessions
                    },
                    "availability_policy": "observed_receipt",
                    "signal_cutoff_time": "19:00",
                }
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        supervised_payload = self.start_session()

        eastern = ZoneInfo("America/New_York")
        bars = []
        for symbol, base, slope in (("AAA", 10.0, 0.01), ("SPY", 100.0, 0.05)):
            for index, day in enumerate(feature_sessions):
                close = base + index * slope
                bars.append(
                    DailyOHLCV(
                        symbol,
                        day,
                        close,
                        close,
                        close,
                        close,
                        100_000,
                        "Fixture",
                        "local fixture",
                        adjusted_open=close,
                        adjusted_high=close,
                        adjusted_low=close,
                        adjusted_close=close,
                        data_origin="provider_api",
                        corporate_actions_status="verified",
                        retrieved_at=datetime(day.year, day.month, day.day, 19, tzinfo=eastern),
                    )
                )
        original = next(
            bar for bar in bars if bar.symbol == "AAA" and bar.session == SIGNAL_SESSION
        )
        settings = main.Settings.from_env()
        with main.ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            store.put(bars)

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        target_event = self.target_event({"AAA": 0.1}, 0.9)
        with (
            patch(
                "app.main.build_point_in_time_features",
                wraps=main.build_point_in_time_features,
            ) as feature_builder,
            patch("app.main.build_rebalance_events", return_value=[target_event]),
            patch("app.main._stored_bar_allows_v2_scopes", return_value=True),
            patch("app.main._paper_target_rights_status", return_value="affirmative"),
            Session(engine) as db,
        ):
            supervised = db.get(SupervisedPaperSession, supervised_payload["id"])
            before = main._build_supervised_session_orders(
                db, supervised, SIGNAL_SESSION, settings
            )

            cutoff = datetime(
                SIGNAL_SESSION.year,
                SIGNAL_SESSION.month,
                SIGNAL_SESSION.day,
                19,
                tzinfo=eastern,
            )
            corrected_close = original.close * 2
            correction = replace(
                original,
                high=corrected_close,
                close=corrected_close,
                adjusted_high=corrected_close,
                adjusted_close=corrected_close,
                retrieved_at=cutoff + timedelta(hours=1),
            )
            with main.ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                store.put((correction,))
                self.assertEqual(
                    store.get_daily("AAA", SIGNAL_SESSION, SIGNAL_SESSION)[0].close,
                    corrected_close,
                )
                observations = store.get_daily_observations(
                    "AAA", SIGNAL_SESSION, SIGNAL_SESSION
                )
                self.assertEqual(len(observations), 2)
                self.assertEqual(observations[-1]["retrieved_at"], cutoff + timedelta(hours=1))

            after = main._build_supervised_session_orders(
                db, supervised, SIGNAL_SESSION, settings
            )
            repeated = main._build_supervised_session_orders(
                db, supervised, SIGNAL_SESSION, settings
            )

        self.assertEqual([request.symbol for request in before[0]], ["AAA"])
        expected_quantity = int(1000 / original.close * 1_000_000) / 1_000_000
        self.assertEqual(before[0][0].quantity, expected_quantity)
        self.assertEqual(before[0], after[0])
        self.assertEqual(after[0], repeated[0])
        self.assertEqual(before[2], after[2])
        self.assertEqual(after[2], repeated[2])
        availability = after[2]["data_availability"]
        self.assertEqual(availability["status"], "observed_receipt")
        self.assertEqual(availability["signal_cutoff"], cutoff.isoformat())
        self.assertRegex(availability["receipt_lineage_sha256"], r"^[0-9a-f]{64}$")
        selected_signal_closes = [
            next(
                bar.close
                for bar in call.args[0]
                if bar.symbol == "AAA" and bar.session == SIGNAL_SESSION
            )
            for call in feature_builder.call_args_list
        ]
        self.assertEqual(selected_signal_closes, [original.close] * 3)

    def test_infeasible_optimizer_fails_closed_before_paper_broker_submission(self):
        prior_session = previous_xnys_session(SIGNAL_SESSION)
        warmup_sessions = xnys_sessions(
            prior_session - timedelta(days=365), SIGNAL_SESSION - timedelta(days=1)
        )[-200:]
        membership = {
            day.isoformat(): ["AAA"] for day in (*warmup_sessions, SIGNAL_SESSION)
        }
        response = self.client.patch(
            f"/api/strategies/{self.strategy['id']}",
            json={
                "config": {
                    "eligibility_source": "infeasible optimizer test universe",
                    "eligible_symbols_by_session": membership,
                    "threshold": 0.0,
                    "max_weight": 0.2,
                    "allocation_method": "mean_variance",
                    "risk_aversion": 1.0,
                    "turnover_penalty": 0.0,
                }
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        supervised = self.start_session()
        bar = DailyOHLCV(
            "AAA",
            SIGNAL_SESSION,
            10,
            10,
            10,
            10,
            100_000,
            "Fixture",
            "local only",
            corporate_actions_status="verified",
        )

        class InMemoryMarketDataStore:
            def __init__(self, _path):
                pass

            def __enter__(self):
                return self

            def __exit__(self, _exc_type, _exc, _traceback):
                return False

            def get_daily(self, symbol, start, end):
                return (bar,) if symbol == "AAA" and start <= SIGNAL_SESSION <= end else ()

        features = main.pl.DataFrame([{"session": SIGNAL_SESSION, "symbol": "AAA"}])
        predictions = main.pl.DataFrame(
            [
                {
                    "session": SIGNAL_SESSION,
                    "symbol": "AAA",
                    "expected_absolute_return_5d": 0.1,
                    "expected_benchmark_return_5d": 0.01,
                    "expected_excess_return_5d": 0.09,
                }
            ]
        )
        event = RebalanceEvent(
            SIGNAL_SESSION,
            next_xnys_session(SIGNAL_SESSION),
            ("AAA",),
            {"AAA": 0.2},
            0.8,
        )

        with (
            patch("app.main.ParquetMarketDataStore", InMemoryMarketDataStore),
            patch("app.main.build_point_in_time_features", return_value=features),
            patch("app.main.momentum_baseline_predictions", return_value=predictions),
            patch("app.main.build_rebalance_events", return_value=[event]),
            patch(
                "app.main.estimate_5d_covariance_with_inputs",
                return_value=(
                    CovarianceEstimate(SIGNAL_SESSION, ("AAA",), ((0.01,),)),
                    (),
                ),
            ),
            patch("app.main.average_daily_dollar_volume", return_value={"AAA": 100_000.0}),
            patch("app.main._stored_bar_allows_v2_scopes", return_value=True),
            patch(
                "app.main.optimize_portfolio",
                side_effect=RuntimeError(
                    "portfolio optimization did not reach optimal status: infeasible"
                ),
            ) as optimizer,
            patch("app.main.submit_idempotent_order") as submit_order,
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            saved = self.wait_for_session(supervised["id"], {"failed"})

        self.assertEqual(optimizer.call_count, 1)
        submit_order.assert_not_called()
        self.assertEqual(saved["last_signal_order_ids"], [])
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["status"], "failed")
        self.assertIsNone(target["weights"])
        self.assertIsNone(target["cash_weight"])
        self.assertEqual(target["planned_order_ids"], [])
        self.assertEqual(target["durable_order_intent_ids"], [])
        detail = self.client.get(f"/api/paper-trading/accounts/{self.account['id']}").json()
        self.assertEqual(detail["orders"], [])

    def test_stop_cancels_queued_signal_and_rejects_future_signals(self):
        session = self.start_session()
        entered, release = Event(), Event()

        def blocked_builder(db, record, signal_session, settings):
            entered.set()
            self.assertTrue(release.wait(5), "test did not release the session worker")
            return (
                [self.request_for("stopped-session-order")],
                self.target_event({"AAA": 0.001}, 0.999),
                self.target_lineage(),
                None,
            )

        with (
            patch("app.main._build_supervised_session_orders", side_effect=blocked_builder),
            patch("app.main._paper_market_bars", side_effect=self.bars),
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{session['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            self.assertTrue(entered.wait(5), "session worker did not begin signal generation")
            stopped = []

            def stop_session():
                stopped.append(
                    self.client.post(f"/api/paper-trading/sessions/{session['id']}/stop")
                )

            stop_thread = Thread(target=stop_session)
            stop_thread.start()
            time.sleep(0.05)
            self.assertTrue(
                stop_thread.is_alive(), "stop should serialize behind worker processing"
            )
            release.set()
            stop_thread.join(5)
            self.assertFalse(stop_thread.is_alive(), "stop did not complete after worker release")
            self.assertEqual(stopped[0].status_code, 200, stopped[0].text)
            final = stopped[0].json()
            rejected = self.client.post(
                f"/api/paper-trading/sessions/{session['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
        self.assertEqual(final["status"], "stopped")
        self.assertIsNone(final["pending_signal_session"])
        self.assertEqual(rejected.status_code, 409)
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["status"], "generated")
        self.assertEqual(target["durable_order_intent_ids"], ["stopped-session-order"])
        intents = self.account_intents()
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0].snapshot["status"], "filled")

    def test_risk_blocked_signal_creates_no_accepted_order_intent(self):
        session = self.start_session()
        with (
            patch(
                "app.main._build_supervised_session_orders",
                return_value=(
                    [self.request_for("risk-blocked-order", quantity=1000)],
                    self.target_event({"AAA": 0.2}, 0.8),
                    self.target_lineage(),
                    None,
                ),
            ),
            patch("app.main._paper_market_bars", side_effect=self.bars),
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{session['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            saved = self.wait_for_session(session["id"], {"blocked", "failed", "generated"})
        self.assertEqual(saved["last_signal_status"], "blocked")
        self.assertEqual(saved["last_risk_outcome"], "blocked")
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["status"], "blocked")
        self.assertEqual(target["weights"], {"AAA": 0.2})
        self.assertAlmostEqual(target["cash_weight"], 0.8)
        self.assertEqual(target["durable_order_intent_ids"], [])
        self.assertIsNotNone(target["error"])
        self.assertEqual(self.account_intents(), [])

    def test_partial_submission_keeps_target_and_only_attempted_order_ids(self):
        supervised = self.start_session()
        requests = [
            self.request_for("partial-first-order"),
            MarketOrderRequest(
                client_order_id="partial-second-order",
                symbol="BBB",
                side="buy",
                quantity=1.0,
                signal_session=SIGNAL_SESSION,
            ),
        ]
        original_submit = main.submit_idempotent_order

        def fail_second_order(db, broker, account_id, request, **kwargs):
            if request.symbol == "BBB":
                raise ValueError("second order submission failed")
            return original_submit(db, broker, account_id, request, **kwargs)

        with (
            patch(
                "app.main._build_supervised_session_orders",
                return_value=(
                    requests,
                    self.target_event({"AAA": 0.1, "BBB": 0.1}, 0.8),
                    self.target_lineage(),
                    None,
                ),
            ),
            patch(
                "app.main._local_paper_risk_context",
                return_value=(
                    PreTradeRiskContext(
                        "local_simulated",
                        self.account["id"],
                        SIGNAL_SESSION,
                        10000,
                        10000,
                        {},
                        (),
                        (),
                    ),
                    None,
                ),
            ),
            patch("app.main.evaluate_pretrade_risk", return_value=None),
            patch("app.main.submit_idempotent_order", side_effect=fail_second_order),
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            saved = self.wait_for_session(supervised["id"], {"blocked"})

        self.assertEqual(saved["last_signal_order_ids"], ["partial-first-order"])
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["status"], "blocked")
        self.assertEqual(target["weights"], {"AAA": 0.1, "BBB": 0.1})
        self.assertEqual(target["durable_order_intent_ids"], ["partial-first-order"])
        detail = self.client.get(f"/api/paper-trading/accounts/{self.account['id']}").json()
        self.assertEqual(detail["account"]["positions"], [])
        self.assertEqual(detail["orders"][0]["status"], "accepted")

    def test_no_order_signal_persists_cash_only_target(self):
        supervised = self.start_session()
        with patch(
            "app.main._build_supervised_session_orders",
            return_value=([], self.target_event({}, 1.0), self.target_lineage(), None),
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            saved = self.wait_for_session(supervised["id"], {"generated"})
        self.assertEqual(saved["last_risk_outcome"], "not_applicable")
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["status"], "generated")
        self.assertEqual(target["weights"], {})
        self.assertEqual(target["cash_weight"], 1.0)
        self.assertIsNone(target["optimizer_diagnostics"])
        self.assertIsNone(target["optimizer_inputs"])
        self.assertEqual(target["durable_order_intent_ids"], [])

    def test_target_snapshot_corrects_only_optimizer_roundoff(self):
        raw_weights = {"AAA": 0.6, "BBB": 0.4000000000005}
        snapshot_weights, cash_weight = main._validated_paper_target(raw_weights, -5e-13)
        self.assertEqual(raw_weights, {"AAA": 0.6, "BBB": 0.4000000000005})
        self.assertLessEqual(fsum(snapshot_weights.values()), 1.0)
        self.assertGreaterEqual(cash_weight, 0.0)
        self.assertAlmostEqual(fsum(snapshot_weights.values()) + cash_weight, 1.0)
        with self.assertRaisesRegex(ValueError, "invalid_paper_target_cash_weight"):
            main._validated_paper_target({"AAA": 0.8, "BBB": 0.3}, 0.0)

    def test_failed_new_signal_does_not_fall_back_to_prior_target(self):
        supervised = self.start_session()
        with patch(
            "app.main._build_supervised_session_orders",
            return_value=(
                [],
                self.target_event({"AAA": 0.1}, 0.9),
                self.target_lineage(),
                None,
            ),
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            self.wait_for_session(supervised["id"], {"generated"})

        failed_session = date(2025, 1, 10)
        with patch(
            "app.main._build_supervised_session_orders",
            side_effect=RuntimeError("unexpected generation error"),
        ):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": failed_session.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            saved = self.wait_for_session(supervised["id"], {"failed"})
        self.assertEqual(saved["last_signal_session"], failed_session.isoformat())
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["signal_session"], failed_session.isoformat())
        self.assertEqual(target["status"], "failed")
        self.assertIsNone(target["weights"])
        self.assertIsNone(target["cash_weight"])

    def test_rights_failure_leaves_only_metadata_attempt(self):
        prior_session = previous_xnys_session(SIGNAL_SESSION)
        warmup_sessions = xnys_sessions(
            prior_session - timedelta(days=365), SIGNAL_SESSION - timedelta(days=1)
        )[-200:]
        config = {
            **self.strategy["config"],
            "eligible_symbols_by_session": {
                day.isoformat(): ["AAA"] for day in (*warmup_sessions, SIGNAL_SESSION)
            },
        }
        updated = self.client.patch(
            f"/api/strategies/{self.strategy['id']}", json={"config": config}
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        supervised = self.start_session()

        class RightsDeniedMarketDataStore:
            def __init__(self, _path):
                pass

            def __enter__(self):
                return self

            def __exit__(self, _exc_type, _exc, _traceback):
                return False

            def get_daily(self, symbol, start, end):
                if not start <= SIGNAL_SESSION <= end:
                    return ()
                return (
                    DailyOHLCV(
                        symbol,
                        SIGNAL_SESSION,
                        10,
                        10,
                        10,
                        10,
                        100_000,
                        "UnreviewedFixture",
                        "test only",
                        corporate_actions_status="verified",
                    ),
                )

        with patch("app.main.ParquetMarketDataStore", RightsDeniedMarketDataStore):
            queued = self.client.post(
                f"/api/paper-trading/sessions/{supervised['id']}/signals",
                json={"signal_session": SIGNAL_SESSION.isoformat()},
            )
            self.assertEqual(queued.status_code, 202, queued.text)
            saved = self.wait_for_session(supervised["id"], {"blocked"})

        self.assertEqual(saved["last_signal_status"], "blocked")
        target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(target["status"], "blocked")
        self.assertIsNone(target["weights"])
        self.assertIsNone(target["cash_weight"])
        self.assertEqual(target["planned_order_ids"], [])
        self.assertEqual(target["durable_order_intent_ids"], [])
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as db:
            snapshot = main._latest_supervised_target_snapshot(
                db, supervised["id"], SIGNAL_SESSION
            )
            self.assertIsNotNone(snapshot)
            self.assertIsNone(snapshot.weights)
            self.assertIsNone(snapshot.cash_weight)
            self.assertIsNone(snapshot.rights_lineage)

    def test_target_endpoint_withholds_candidate_with_missing_rights_lineage(self):
        supervised = self.start_session()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="calculated",
                    weights={"AAA": 0.1},
                    cash_weight=0.9,
                    rights_lineage=None,
                    planned_order_ids=[],
                    optimizer_diagnostics={
                        "expected_return_5d": 0.01,
                        "expected_risk_5d": 0.02,
                        "turnover_fraction": 0.1,
                        "estimated_cost_fraction": 0.0,
                        "actual_sector_exposure": None,
                        "target_sector_exposure": None,
                        "sector_classifications": None,
                    },
                    optimizer_inputs=self.optimizer_inputs(),
                    durable_order_intent_ids=[],
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.commit()

        response = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertNotIn("weights", response.text)
        self.assertNotIn("optimizer_diagnostics", response.text)
        self.assertNotIn("optimizer_inputs", response.text)

    def test_target_endpoint_rejects_malformed_optimizer_details(self):
        self.configure_mean_variance_strategy()
        supervised = self.start_session()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        inputs = self.optimizer_inputs()
        inputs["horizon_sessions"] = 6
        with Session(engine) as db:
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="calculated",
                    weights={"AAA": 0.1},
                    cash_weight=0.9,
                    rights_lineage=self.target_lineage(),
                    planned_order_ids=[],
                    optimizer_diagnostics={
                        "expected_return_5d": 0.01,
                        "expected_risk_5d": 0.02,
                        "turnover_fraction": 0.1,
                        "estimated_cost_fraction": 0.0,
                        "actual_sector_exposure": None,
                        "target_sector_exposure": None,
                        "sector_classifications": None,
                    },
                    optimizer_inputs=inputs,
                    durable_order_intent_ids=[],
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.commit()

        response = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"], "paper target snapshot is unavailable")

    def test_target_endpoint_binds_optimizer_details_to_saved_strategy(self):
        self.configure_mean_variance_strategy()
        supervised = self.start_session()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        snapshot_id = str(uuid4())
        snapshot = main.SupervisedPaperTargetSnapshot(
            id=snapshot_id,
            session_id=supervised["id"],
            signal_session=SIGNAL_SESSION,
            strategy_id=self.strategy["id"],
            strategy_version=self.strategy["version"],
            strategy_name=self.strategy["name"],
            status="calculated",
            weights={"AAA": 0.1},
            cash_weight=0.9,
            rights_lineage=self.target_lineage(),
            planned_order_ids=[],
            optimizer_diagnostics={
                "expected_return_5d": 0.01,
                "expected_risk_5d": 0.02,
                "turnover_fraction": 0.1,
                "estimated_cost_fraction": 0.0,
                "actual_sector_exposure": {"Technology": 0.0},
                "target_sector_exposure": {"Technology": 0.1},
                "sector_classifications": {"AAA": {"Technology": 1.0}},
            },
            optimizer_inputs=self.optimizer_inputs(),
            durable_order_intent_ids=[],
            error=None,
            created_at=now,
            updated_at=now,
        )
        with Session(engine) as db:
            db.add(snapshot)
            db.commit()

        endpoint = f"/api/paper-trading/accounts/{self.account['id']}/target"
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["optimizer_inputs"], self.optimizer_inputs())

        tampered_inputs = self.optimizer_inputs()
        tampered_inputs["constraints"]["turnover_penalty"] = 0.75
        with Session(engine) as db:
            saved = db.get(main.SupervisedPaperTargetSnapshot, snapshot_id)
            saved.optimizer_inputs = tampered_inputs
            db.commit()
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 403, response.text)

        with Session(engine) as db:
            saved = db.get(main.SupervisedPaperTargetSnapshot, snapshot_id)
            saved.optimizer_inputs = self.optimizer_inputs()
            saved.strategy_version += 1
            db.commit()
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 403, response.text)

        with Session(engine) as db:
            saved = db.get(main.SupervisedPaperTargetSnapshot, snapshot_id)
            saved.optimizer_diagnostics = None
            saved.optimizer_inputs = None
            saved.strategy_version = self.strategy["version"]
            saved.strategy_name = "Different strategy"
            db.commit()
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 403, response.text)

        with Session(engine) as db:
            saved_session = db.get(main.SupervisedPaperSession, supervised["id"])
            saved_session.strategy_config = {"invalid": "legacy settings"}
            db.commit()
        response = self.client.get(endpoint)
        self.assertEqual(response.status_code, 403, response.text)

    def test_target_endpoint_rejects_inconsistent_optimizer_snapshot(self):
        self.configure_mean_variance_strategy()
        supervised = self.start_session()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)

        def invalid_risk_aversion(inputs, diagnostics):
            inputs["risk_aversion"] = 0.0

        def invalid_max_weight(inputs, diagnostics):
            inputs["max_weight"] = 0.0

        def overweight_current_position(inputs, diagnostics):
            inputs["constraints"]["current_weights"] = {"AAA": 1.01}

        def unknown_symbol_cap(inputs, diagnostics):
            inputs["constraints"]["symbol_max_weights"] = {"ZZZ": 0.1}

        def incomplete_adv_universe(inputs, diagnostics):
            inputs["constraints"]["average_daily_dollar_volume"] = {}

        def incomplete_sector_universe(inputs, diagnostics):
            inputs["constraints"]["sector_exposures"] = {}

        def unpaired_adv_and_equity(inputs, diagnostics):
            inputs["constraints"]["average_daily_dollar_volume"] = None

        def unpaired_sector_limit(inputs, diagnostics):
            inputs["constraints"]["max_sector_exposure"] = None

        def incomplete_caps_above_twenty_percent(inputs, diagnostics):
            inputs["max_weight"] = 0.25

        def inaccurate_turnover(inputs, diagnostics):
            diagnostics["turnover_fraction"] = 0.2

        def inaccurate_cost(inputs, diagnostics):
            inputs["constraints"]["transaction_cost_model"]["commission_bps"] = 10.0

        def inaccurate_sector_diagnostic(inputs, diagnostics):
            diagnostics["target_sector_exposure"] = {"Technology": 0.2}

        def missing_turnover(inputs, diagnostics):
            diagnostics["turnover_fraction"] = None

        def below_cash_reserve(inputs, diagnostics):
            inputs["constraints"]["min_cash_weight"] = 0.95

        def over_position_cap(inputs, diagnostics):
            pass

        def over_liquidity_limit(inputs, diagnostics):
            pass

        def over_sector_limit(inputs, diagnostics):
            inputs["constraints"]["participation_rate"] = 1.0
            inputs["constraints"]["max_sector_exposure"] = 0.1

        cases = [
            ("nonpositive risk aversion", invalid_risk_aversion, {"AAA": 0.1}, 0.9),
            ("zero max weight", invalid_max_weight, {"AAA": 0.1}, 0.9),
            ("current weight budget", overweight_current_position, {"AAA": 0.1}, 0.9),
            ("unknown symbol cap", unknown_symbol_cap, {"AAA": 0.1}, 0.9),
            ("incomplete ADV universe", incomplete_adv_universe, {"AAA": 0.1}, 0.9),
            ("incomplete sector universe", incomplete_sector_universe, {"AAA": 0.1}, 0.9),
            ("unpaired ADV and equity", unpaired_adv_and_equity, {"AAA": 0.1}, 0.9),
            ("unpaired sector limit", unpaired_sector_limit, {"AAA": 0.1}, 0.9),
            (
                "caps required above twenty percent",
                incomplete_caps_above_twenty_percent,
                {"AAA": 0.1},
                0.9,
            ),
            ("turnover mismatch", inaccurate_turnover, {"AAA": 0.1}, 0.9),
            ("modeled cost mismatch", inaccurate_cost, {"AAA": 0.1}, 0.9),
            ("sector diagnostic mismatch", inaccurate_sector_diagnostic, {"AAA": 0.1}, 0.9),
            ("missing computed turnover", missing_turnover, {"AAA": 0.1}, 0.9),
            ("cash reserve", below_cash_reserve, {"AAA": 0.1}, 0.9),
            ("position cap", over_position_cap, {"AAA": 0.3}, 0.7),
            ("liquidity limit", over_liquidity_limit, {"AAA": 0.15}, 0.85),
            ("sector limit", over_sector_limit, {"AAA": 0.15}, 0.85),
            (
                "target universe mismatch",
                lambda inputs, diagnostics: None,
                {"AAA": 0.1, "BBB": 0.0},
                0.9,
            ),
        ]

        with Session(engine) as db:
            for index, (label, mutate, weights, cash_weight) in enumerate(cases):
                with self.subTest(case=label):
                    inputs = self.optimizer_inputs()
                    diagnostics = {
                        "expected_return_5d": 0.01,
                        "expected_risk_5d": 0.02,
                        "turnover_fraction": abs(weights.get("AAA", 0.0) - 0.0),
                        "estimated_cost_fraction": 0.0,
                        "actual_sector_exposure": {"Technology": 0.0},
                        "target_sector_exposure": {"Technology": weights.get("AAA", 0.0)},
                        "sector_classifications": {"AAA": {"Technology": 1.0}},
                    }
                    mutate(inputs, diagnostics)
                    db.add(
                        main.SupervisedPaperTargetSnapshot(
                            id=str(uuid4()),
                            session_id=supervised["id"],
                            signal_session=SIGNAL_SESSION,
                            strategy_id=self.strategy["id"],
                            strategy_version=self.strategy["version"],
                            strategy_name=self.strategy["name"],
                            status="calculated",
                            weights=weights,
                            cash_weight=cash_weight,
                            rights_lineage=self.target_lineage(),
                            planned_order_ids=[],
                            optimizer_diagnostics=diagnostics,
                            optimizer_inputs=inputs,
                            durable_order_intent_ids=[],
                            error=None,
                            created_at=now + timedelta(seconds=index),
                            updated_at=now + timedelta(seconds=index),
                        )
                    )
                    db.commit()
                    response = self.client.get(
                        f"/api/paper-trading/accounts/{self.account['id']}/target"
                    )
                    self.assertEqual(response.status_code, 403, response.text)

    def test_target_endpoint_accepts_core_optimizer_rounding_tolerances(self):
        self.configure_mean_variance_strategy()
        supervised = self.start_session()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        inputs = self.optimizer_inputs()
        constraints = inputs["constraints"]
        constraints["current_weights"] = {"AAA": 0.5000000005, "BBB": 0.5}
        constraints["average_daily_dollar_volume"] = {
            "AAA": 10_000_000.0,
            "BBB": 10_000_000.0,
        }
        constraints["participation_rate"] = 1.0
        constraints["sector_exposures"] = {
            "AAA": {"Technology": 1.0},
            "BBB": {"Finance": 1.0},
        }
        diagnostics = {
            "expected_return_5d": 0.01,
            "expected_risk_5d": 0.02,
            "turnover_fraction": 0.8000000005,
            "estimated_cost_fraction": 0.0,
            "actual_sector_exposure": {
                "Technology": 0.5000000005,
                "Finance": 0.5,
            },
            "target_sector_exposure": {"Technology": 0.1, "Finance": 0.1},
            "sector_classifications": constraints["sector_exposures"],
        }
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="calculated",
                    weights={"AAA": 0.1, "BBB": 0.1},
                    cash_weight=0.8,
                    rights_lineage=self.target_lineage(),
                    planned_order_ids=[],
                    optimizer_diagnostics=diagnostics,
                    optimizer_inputs=inputs,
                    durable_order_intent_ids=[],
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.commit()

        response = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["weights"], {"AAA": 0.1, "BBB": 0.1})

    def test_target_endpoint_revalidates_persisted_long_only_weights(self):
        supervised = self.start_session()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="calculated",
                    weights={"AAA": 1.1},
                    cash_weight=0.0,
                    rights_lineage=self.target_lineage(),
                    planned_order_ids=[],
                    durable_order_intent_ids=[],
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.commit()

        response = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertNotIn("weights", response.text)

    def test_account_target_endpoint_isolates_accounts_and_marks_old_session_stale(self):
        first_session = self.start_session()
        second_account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 5000}
        ).json()
        second_session_response = self.client.post(
            "/api/paper-trading/sessions",
            json={"account_id": second_account["id"], "strategy_id": self.strategy["id"]},
        )
        self.assertEqual(second_session_response.status_code, 201, second_session_response.text)
        second_session = second_session_response.json()
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            for account_session, weights in (
                (first_session, {"AAA": 0.1}),
                (second_session, {"BBB": 0.2}),
            ):
                db.add(
                    main.SupervisedPaperTargetSnapshot(
                        id=str(uuid4()),
                        session_id=account_session["id"],
                        signal_session=SIGNAL_SESSION,
                        strategy_id=self.strategy["id"],
                        strategy_version=self.strategy["version"],
                        strategy_name=self.strategy["name"],
                        status="generated",
                        weights=weights,
                        cash_weight=1 - sum(weights.values()),
                        rights_lineage=self.target_lineage(),
                        planned_order_ids=[],
                        durable_order_intent_ids=[],
                        error=None,
                        created_at=now,
                        updated_at=now,
                    )
                )
            db.commit()

        first_target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        second_target = self.client.get(
            f"/api/paper-trading/accounts/{second_account['id']}/target"
        ).json()
        self.assertEqual(first_target["weights"], {"AAA": 0.1})
        self.assertEqual(first_target["account_id"], self.account["id"])
        self.assertEqual(second_target["weights"], {"BBB": 0.2})
        self.assertEqual(second_target["account_id"], second_account["id"])
        self.assertFalse(first_target["is_stale"])
        self.assertFalse(second_target["is_stale"])

        self.client.post(f"/api/paper-trading/sessions/{first_session['id']}/stop")
        restarted = self.client.post(
            "/api/paper-trading/sessions",
            json={"account_id": self.account["id"], "strategy_id": self.strategy["id"]},
        )
        self.assertEqual(restarted.status_code, 201, restarted.text)
        stale_target = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        ).json()
        self.assertEqual(stale_target["session_id"], first_session["id"])
        self.assertTrue(stale_target["is_stale"])

    def test_account_target_is_empty_without_supervised_signal(self):
        response = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json())

    def test_target_durable_intents_match_request_and_account(self):
        supervised = self.start_session()
        other_account = self.client.post(
            "/api/paper-trading/accounts", json={"initial_cash_usd": 5000}
        ).json()
        request = self.request_for("shared-client-id")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="calculated",
                    weights={"AAA": 0.1},
                    cash_weight=0.9,
                    rights_lineage=self.target_lineage(),
                    planned_order_ids=[request.client_order_id],
                    planned_order_requests=[request.model_dump(mode="json")],
                    durable_order_intent_ids=[],
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.add(
                BrokerOrderIntent(
                    broker_mode=ExecutionMode.LOCAL_SIMULATED.value,
                    broker_account_id=other_account["id"],
                    client_order_id=request.client_order_id,
                    request=request.model_dump(mode="json"),
                    status="intent",
                    snapshot=None,
                )
            )
            db.commit()

        target_url = f"/api/paper-trading/accounts/{self.account['id']}/target"
        self.assertEqual(self.client.get(target_url).json()["durable_order_intent_ids"], [])

        wrong_request = request.model_copy(update={"quantity": 2.0})
        with Session(engine) as db:
            db.add(
                BrokerOrderIntent(
                    broker_mode=ExecutionMode.LOCAL_SIMULATED.value,
                    broker_account_id=self.account["id"],
                    client_order_id=request.client_order_id,
                    request=wrong_request.model_dump(mode="json"),
                    status="rejected",
                    snapshot=None,
                )
            )
            db.commit()

        self.assertEqual(self.client.get(target_url).json()["durable_order_intent_ids"], [])
        with Session(engine) as db:
            intent = db.scalar(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_account_id == self.account["id"],
                    BrokerOrderIntent.client_order_id == request.client_order_id,
                )
            )
            intent.request = request.model_dump(mode="json")
            db.commit()

        self.assertEqual(
            self.client.get(target_url).json()["durable_order_intent_ids"],
            [request.client_order_id],
        )

    def test_legacy_target_does_not_infer_intents_from_ids(self):
        supervised = self.start_session()
        request = self.request_for("legacy-client-id")
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            db.add(
                main.SupervisedPaperTargetSnapshot(
                    id=str(uuid4()),
                    session_id=supervised["id"],
                    signal_session=SIGNAL_SESSION,
                    strategy_id=self.strategy["id"],
                    strategy_version=self.strategy["version"],
                    strategy_name=self.strategy["name"],
                    status="failed",
                    weights={"AAA": 0.1},
                    cash_weight=0.9,
                    rights_lineage=self.target_lineage(),
                    planned_order_ids=[request.client_order_id],
                    planned_order_requests=None,
                    durable_order_intent_ids=[request.client_order_id],
                    error="recovered from old snapshot",
                    created_at=now,
                    updated_at=now,
                )
            )
            db.add(
                BrokerOrderIntent(
                    broker_mode=ExecutionMode.LOCAL_SIMULATED.value,
                    broker_account_id=self.account["id"],
                    client_order_id=request.client_order_id,
                    request=request.model_dump(mode="json"),
                    status="submitted",
                    snapshot=None,
                )
            )
            db.commit()

        response = self.client.get(
            f"/api/paper-trading/accounts/{self.account['id']}/target"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["planned_order_ids"], [request.client_order_id])
        self.assertEqual(response.json()["durable_order_intent_ids"], [])

    def test_restart_marks_active_session_interrupted_without_resuming(self):
        session = self.start_session()
        session_id = session["id"]
        self.client.__exit__(None, None, None)
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as db:
            persisted = db.get(SupervisedPaperSession, session_id)
            persisted.status = "active"
            persisted.process_id = 999999
            persisted.connection_state = "connected"
            db.commit()
        self.client = TestClient(app)
        self.client.__enter__()
        sessions = self.client.get(
            "/api/paper-trading/sessions", params={"account_id": self.account["id"]}
        ).json()
        saved = next(row for row in sessions if row["id"] == session_id)
        self.assertEqual(saved["status"], "interrupted")
        rejected = self.client.post(
            f"/api/paper-trading/sessions/{session_id}/signals",
            json={"signal_session": SIGNAL_SESSION.isoformat()},
        )
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(self.account_intents(), [])
