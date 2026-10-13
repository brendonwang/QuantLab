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
    def test_owns_service_requires_the_exact_launcher_argument_vector(self):
        with patch.object(
            service.subprocess,
            "run",
            return_value=service.subprocess.CompletedProcess(
                [],
                0,
                "/Users/test/Library/Application Support/QuantLab/.venv/bin/python "
                "-m uvicorn app.main:app --host 127.0.0.1 --port 8765\n",
            ),
        ):
            self.assertTrue(service._owns_service(123))

        with patch.object(
            service.subprocess,
            "run",
            return_value=service.subprocess.CompletedProcess(
                [],
                0,
                "/Users/test/Library/Application Support/QuantLab/.venv/bin/"
                "Python.app/Contents/MacOS/Python "
                "-m uvicorn app.main:app --host 127.0.0.1 --port 8765\n",
            ),
        ):
            self.assertTrue(service._owns_service(123))

        with patch.object(
            service.subprocess,
            "run",
            return_value=service.subprocess.CompletedProcess(
                [],
                0,
                "/usr/bin/python -c 'print(uvicorn app.main:app --host 127.0.0.1 --port 8765)'\n",
            ),
        ):
            self.assertFalse(service._owns_service(123))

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
            data_path = Path(data_dir)
            data_path.chmod(0o755)
            with TestClient(app):
                self.assertEqual(data_path.stat().st_mode & 0o777, 0o700)
                self.assertEqual((data_path / "config").stat().st_mode & 0o777, 0o700)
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

    def test_start_allows_a_cold_import_to_become_healthy_after_30_seconds(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            with (
                patch.object(service, "_healthy", side_effect=(False, False, True)),
                patch.object(service.subprocess, "Popen") as popen,
                patch.object(service.time, "monotonic", side_effect=(0, 44, 46)),
                patch.object(service.time, "sleep"),
            ):
                popen.return_value.pid = 123
                popen.return_value.poll.return_value = None
                self.assertTrue(service.start(settings))
            self.assertEqual(service._pid(service._pid_path(settings)), 123)

    def test_start_reaps_child_after_readiness_timeout(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            with (
                patch.object(service, "_healthy", return_value=False),
                patch.object(service.subprocess, "Popen") as popen,
                patch.object(service.time, "monotonic", side_effect=(0, 60)),
            ):
                popen.return_value.pid = 123
                with self.assertRaisesRegex(RuntimeError, "did not become healthy"):
                    service.start(settings)
                popen.return_value.terminate.assert_called_once_with()
                popen.return_value.wait.assert_called_once_with(timeout=10)
            self.assertIsNone(service._pid(service._pid_path(settings)))

    def test_start_kills_child_that_ignores_sigterm(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            with (
                patch.object(service, "_healthy", return_value=False),
                patch.object(service.subprocess, "Popen") as popen,
                patch.object(service.time, "monotonic", side_effect=(0, 60)),
            ):
                popen.return_value.pid = 123
                popen.return_value.wait.side_effect = [
                    service.subprocess.TimeoutExpired("uvicorn", 10),
                    123,
                ]
                with self.assertRaisesRegex(RuntimeError, "did not become healthy"):
                    service.start(settings)
                popen.return_value.terminate.assert_called_once_with()
                popen.return_value.kill.assert_called_once_with()
                self.assertEqual(popen.return_value.wait.call_count, 2)
            self.assertIsNone(service._pid(service._pid_path(settings)))


if __name__ == "__main__":
    unittest.main()
