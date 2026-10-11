import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import service
from app.config import Settings
from app.instance_lock import LockUnavailableError, advisory_lock
from app.main import app
from fastapi.testclient import TestClient


class ServiceTests(unittest.TestCase):
    def test_advisory_lock_excludes_a_second_process_handle(self):
        with tempfile.TemporaryDirectory() as data_dir:
            lock_path = Path(data_dir) / "instance.lock"
            with advisory_lock(lock_path, blocking=False):
                with self.assertRaises(LockUnavailableError):
                    with advisory_lock(lock_path, blocking=False):
                        pass

    def test_api_lifespan_allows_only_one_instance_and_releases_lock(self):
        with (
            tempfile.TemporaryDirectory() as data_dir,
            patch.dict(os.environ, {"QUANTLAB_DATA_DIR": data_dir}),
        ):
            with TestClient(app):
                with self.assertRaisesRegex(RuntimeError, "another QuantLab API process"):
                    with TestClient(app):
                        pass
            with TestClient(app):
                pass

    def test_start_is_idempotent_for_healthy_service_with_pid(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            service._pid_path(settings).write_text("123\n")
            with (
                patch.object(service, "_healthy", return_value=True),
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=True),
                patch.object(service.subprocess, "Popen") as popen,
            ):
                self.assertFalse(service.start(settings))
            popen.assert_not_called()

    def test_stop_refuses_unrelated_pid_without_signaling(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            service._pid_path(settings).write_text("123\n")
            with (
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=False),
                patch.object(service.os, "kill") as kill,
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing to signal"):
                    service.stop(settings)
            kill.assert_not_called()

    def test_stop_does_not_remove_live_unrelated_pid_file(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            pid_path = service._pid_path(settings)
            pid_path.write_text("123\n")
            with (
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=False),
                patch.object(service.os, "kill") as kill,
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing to signal"):
                    service.stop(settings)
            kill.assert_not_called()
            self.assertEqual(pid_path.read_text(), "123\n")


if __name__ == "__main__":
    unittest.main()
