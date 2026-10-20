"""Focused API coverage for supervised local paper-session lifecycle."""

import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from math import sin
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from zoneinfo import ZoneInfo

import app.main as main
from app.broker import MarketOrderRequest
from app.main import (
    BrokerOrderIntent,
    SupervisedPaperSession,
    _engines,
    _migrated_databases,
    app,
)
from fastapi.testclient import TestClient
from quantlab_core import DailyOHLCV, next_xnys_session, previous_xnys_session, xnys_sessions
from sqlalchemy import select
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
        session = self.start_session()
        with (
            patch(
                "app.main._build_supervised_session_orders",
                return_value=[self.request_for("session-order")],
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
        intents = self.account_intents()
        self.assertEqual([item.client_order_id for item in intents], ["session-order"])
        self.assertEqual(intents[0].snapshot["status"], "filled")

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
            saved.last_signal_order_ids = ["already-recorded-order"]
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
            self.assertEqual(result["last_risk_outcome"], "passed")
            self.assertEqual(result["last_signal_order_ids"], ["already-recorded-order"])
            self.assertIn("inspect account orders before retrying", result["last_error"])

            restart = self.client.post(
                "/api/paper-trading/sessions",
                json={
                    "account_id": self.account["id"],
                    "strategy_id": self.strategy["id"],
                },
            )
            self.assertEqual(restart.status_code, 503, restart.text)
            self.assertEqual(restart.json()["detail"], "supervised_session_worker_unavailable")
        self.assertEqual(self.account_intents(), [])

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
            Session(engine) as db,
        ):
            supervised = db.get(SupervisedPaperSession, supervised_payload["id"])
            self.assertIsNotNone(supervised)
            InMemoryMarketDataStore.rows = [*bars, future_bar]
            InMemoryMarketDataStore.calls = []
            with_future = main._build_supervised_session_orders(
                db, supervised, SIGNAL_SESSION, main.Settings.from_env()
            )
            future_queries = list(InMemoryMarketDataStore.calls)

            InMemoryMarketDataStore.rows = bars
            InMemoryMarketDataStore.calls = []
            without_future = main._build_supervised_session_orders(
                db, supervised, SIGNAL_SESSION, main.Settings.from_env()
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
        self.assertTrue(future_queries and historical_queries)
        self.assertTrue(all(end == SIGNAL_SESSION for _, _, end in future_queries))
        self.assertTrue(all(end == SIGNAL_SESSION for _, _, end in historical_queries))

    def test_stop_cancels_queued_signal_and_rejects_future_signals(self):
        session = self.start_session()
        entered, release = Event(), Event()

        def blocked_builder(db, record, signal_session, settings):
            entered.set()
            self.assertTrue(release.wait(5), "test did not release the session worker")
            return [self.request_for("stopped-session-order")]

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
        intents = self.account_intents()
        self.assertEqual(len(intents), 1)
        self.assertEqual(intents[0].snapshot["status"], "filled")

    def test_risk_blocked_signal_creates_no_accepted_order_intent(self):
        session = self.start_session()
        with (
            patch(
                "app.main._build_supervised_session_orders",
                return_value=[self.request_for("risk-blocked-order", quantity=1000)],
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
        self.assertEqual(self.account_intents(), [])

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
