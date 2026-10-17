"""Focused worker-health status rules for supervised local paper sessions."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import app.main as main


class SupervisedSessionStatusTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 17, 12, tzinfo=timezone.utc)
        self.worker = SimpleNamespace(is_alive=lambda: True)

    def session(self, *, heartbeat_at=None, process_id=None, status="active"):
        return SimpleNamespace(
            status=status,
            process_id=os.getpid() if process_id is None else process_id,
            heartbeat_at=heartbeat_at or self.now,
        )

    def test_fresh_heartbeat_from_live_local_worker_is_connected(self):
        row = self.session(heartbeat_at=self.now - timedelta(seconds=5))
        with patch.object(main, "_supervised_session_worker", self.worker):
            state = main._supervised_session_connection_state(row, now=self.now)
        self.assertEqual(state, "connected")

    def test_stale_heartbeat_is_disconnected_even_when_worker_thread_is_alive(self):
        row = self.session(
            heartbeat_at=self.now
            - main._SUPERVISED_SESSION_HEARTBEAT_TIMEOUT
            - timedelta(seconds=1)
        )
        with patch.object(main, "_supervised_session_worker", self.worker):
            state = main._supervised_session_connection_state(row, now=self.now)
        self.assertEqual(state, "disconnected")

    def test_nonlocal_process_id_is_disconnected(self):
        row = self.session(process_id=os.getpid() + 1)
        with patch.object(main, "_supervised_session_worker", self.worker):
            state = main._supervised_session_connection_state(row, now=self.now)
        self.assertEqual(state, "disconnected")

    def test_dead_worker_thread_is_disconnected(self):
        worker = SimpleNamespace(is_alive=lambda: False)
        with patch.object(main, "_supervised_session_worker", worker):
            state = main._supervised_session_connection_state(self.session(), now=self.now)
        self.assertEqual(state, "disconnected")

    def test_naive_sqlite_heartbeat_is_interpreted_as_utc(self):
        row = self.session(heartbeat_at=self.now.replace(tzinfo=None))
        with patch.object(main, "_supervised_session_worker", self.worker):
            state = main._supervised_session_connection_state(row, now=self.now)
        self.assertEqual(state, "connected")
