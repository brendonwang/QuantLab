"""Focused API coverage for supervised local paper-session lifecycle."""

import os
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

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
            DailyOHLCV("AAA", day, 10, 10, 10, 10, 100000)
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
