import asyncio
import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Event
from unittest.mock import patch

from app import main, service
from app.config import Settings
from app.instance_lock import LockUnavailableError, advisory_lock
from app.main import app
from fastapi.testclient import TestClient


class ServiceTests(unittest.TestCase):
    def test_test_port_defaults_and_validates_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(service._configured_test_port(), 8765)
        with patch.dict(os.environ, {"QUANTLAB_TEST_PORT": "9011"}, clear=True):
            self.assertEqual(service._configured_test_port(), 9011)
        for value in ("", "abc", "0", "65536", "+9011", " 9011"):
            with self.subTest(value=value), patch.dict(
                os.environ, {"QUANTLAB_TEST_PORT": value}, clear=True
            ):
                with self.assertRaisesRegex(ValueError, "QUANTLAB_TEST_PORT"):
                    service._configured_test_port()

    def test_health_probe_uses_configured_test_port(self):
        with patch.object(service, "PORT", 9011), patch.object(service, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.status = 200
            self.assertTrue(service._healthy())
        urlopen.assert_called_once_with("http://127.0.0.1:9011/api/health", timeout=1)

    def test_health_probe_ignores_environment_proxy(self):
        with (
            patch.object(service, "PORT", 9011),
            patch.dict(
                os.environ,
                {"http_proxy": "http://proxy.invalid:8123", "no_proxy": "example.invalid"},
                clear=True,
            ),
            patch("urllib.request._opener", None),
            patch("socket.create_connection", side_effect=OSError) as connect,
        ):
            self.assertFalse(service._healthy())
        connect.assert_called_once()
        self.assertEqual(connect.call_args.args[0], ("127.0.0.1", 9011))

    def test_pid_read_propagates_permission_errors(self):
        with patch.object(service.os, "open", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(PermissionError, "denied"):
                service._pid(Path("/unreadable/service.pid"))

    def test_status_waits_for_lifecycle_operation_lock(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            entered = Event()
            checked_pid = Event()
            operation_lock = service._operation_lock

            def observed_operation_lock(candidate_settings):
                entered.set()
                return operation_lock(candidate_settings)

            with ThreadPoolExecutor(max_workers=1) as executor:
                with (
                    patch.object(service, "_operation_lock", side_effect=observed_operation_lock),
                    patch.object(service, "_pid", side_effect=lambda _: checked_pid.set() or None),
                    patch.object(service, "_healthy", return_value=False),
                ):
                    with advisory_lock(settings.config_dir / "service-operation.lock"):
                        future = executor.submit(service.status, settings)
                        self.assertTrue(entered.wait(timeout=2))
                        self.assertFalse(checked_pid.is_set())
                    self.assertFalse(future.result(timeout=2))
                    self.assertTrue(checked_pid.is_set())

    def test_status_cli_classifies_service_state_and_preserves_boolean_contract(self):
        cases = (
            ("owned healthy service", "123\n", True, True, True, "running", 0, True),
            (
                "owned draining service",
                "123\n",
                True,
                True,
                False,
                "running (unhealthy or shutting down)",
                1,
                False,
            ),
            ("missing pid with healthy listener", None, False, False, True, "unknown", 1, False),
            ("missing pid and unhealthy listener", None, False, False, False, "stopped", 1, False),
            ("malformed pid", "invalid\n", False, False, False, "unknown", 1, False),
            (
                "malformed pid with healthy listener",
                "invalid\n",
                False,
                False,
                True,
                "unknown",
                1,
                False,
            ),
            ("live unowned pid", "123\n", True, False, False, "unknown", 1, False),
        )
        for (
            label,
            pid_contents,
            alive,
            owns_service,
            healthy,
            expected,
            expected_exit,
            expected_bool,
        ) in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as data_dir:
                settings = Settings(Path(data_dir))
                settings.ensure_directories()
                if pid_contents is not None:
                    service._pid_path(settings).write_text(pid_contents)
                stdout = io.StringIO()
                with (
                    patch.object(service.sys, "argv", ["quantlab", "status"]),
                    patch.object(service.Settings, "from_env", return_value=settings),
                    patch.object(service, "_alive", return_value=alive),
                    patch.object(service, "_owns_service", return_value=owns_service),
                    patch.object(service, "_healthy", return_value=healthy),
                    redirect_stdout(stdout),
                ):
                    self.assertIs(service.status(settings), expected_bool)
                    with self.assertRaises(SystemExit) as exit_code:
                        service.main()
                self.assertEqual(exit_code.exception.code, expected_exit)
                self.assertEqual(stdout.getvalue(), f"{expected}\n")

    def test_backup_state_reports_owned_live_pid_running_when_unhealthy(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            service._pid_path(settings).write_text("123\n")
            with (
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=True),
                patch.object(service, "_healthy", return_value=False),
            ):
                self.assertEqual(service.backup_state(settings), "running")

    def test_backup_state_is_unknown_for_live_unowned_pid(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            service._pid_path(settings).write_text("123\n")
            with (
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=False),
                patch.object(service, "_healthy", return_value=False),
            ):
                self.assertEqual(service.backup_state(settings), "unknown")

    def test_backup_state_cli_reports_unknown_with_distinct_exit_code(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            service._pid_path(settings).write_text("123\n")
            stdout = io.StringIO()
            with (
                patch.object(service.sys, "argv", ["quantlab", "backup-state"]),
                patch.object(service.Settings, "from_env", return_value=settings),
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=False),
                patch.object(service, "_healthy", return_value=False),
                redirect_stdout(stdout),
            ):
                with self.assertRaises(SystemExit) as exit_code:
                    service.main()
            self.assertEqual(exit_code.exception.code, 2)
            self.assertEqual(stdout.getvalue(), "unknown\n")

    def test_backup_refuses_live_unhealthy_service_before_archiving(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            service._pid_path(settings).write_text("123\n")
            with (
                patch.object(service, "_alive", return_value=True),
                patch.object(service, "_owns_service", return_value=True),
                patch.object(service, "_healthy", return_value=False),
                patch("app.backup.backup") as create_backup,
            ):
                with self.assertRaisesRegex(RuntimeError, "service state is running"):
                    service._backup_when_stopped(settings, Path(data_dir) / "backup.zip")
            create_backup.assert_not_called()

    def test_backup_succeeds_when_service_is_stopped(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            archive = Path(data_dir).parent / f"{Path(data_dir).name}-backup.zip"
            try:
                with patch.object(service, "_healthy", return_value=False):
                    service._backup_when_stopped(settings, archive)
                self.assertTrue(archive.is_file())
            finally:
                archive.unlink(missing_ok=True)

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

        with patch.object(
            service.subprocess,
            "run",
            return_value=service.subprocess.CompletedProcess(
                [],
                0,
                "/usr/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload\n",
            ),
        ):
            self.assertFalse(service._owns_service(123))

    def test_owns_service_matches_the_configured_test_port(self):
        with patch.object(service, "PORT", 9011), patch.object(
            service.subprocess,
            "run",
            return_value=service.subprocess.CompletedProcess(
                [],
                0,
                "/Users/test/QuantLab/.venv/bin/python "
                "-m uvicorn app.main:app --host 127.0.0.1 --port 9011\n",
            ),
        ):
            self.assertTrue(service._owns_service(123))

        with patch.object(service, "PORT", 9011), patch.object(
            service.subprocess,
            "run",
            return_value=service.subprocess.CompletedProcess(
                [],
                0,
                "/Users/test/QuantLab/.venv/bin/python "
                "-m uvicorn app.main:app --host 127.0.0.1 --port 8765\n",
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

    def test_advisory_lock_rejects_symlink_without_opening_target(self):
        with tempfile.TemporaryDirectory() as data_dir:
            root = Path(data_dir)
            target = root / "target"
            target.write_text("keep me")
            lock_path = root / "instance.lock"
            lock_path.symlink_to(target)
            with self.assertRaises(OSError):
                with advisory_lock(lock_path, blocking=False):
                    self.fail("symlinked lock unexpectedly opened")
            self.assertEqual(target.read_text(), "keep me")

    def test_advisory_lock_rejects_hardlink_without_touching_target(self):
        with tempfile.TemporaryDirectory() as data_dir:
            root = Path(data_dir)
            target = root / "target"
            target.write_text("keep me")
            lock_path = root / "instance.lock"
            lock_path.hardlink_to(target)
            with self.assertRaisesRegex(RuntimeError, "unsafe lock file"):
                with advisory_lock(lock_path, blocking=False):
                    self.fail("hardlinked lock unexpectedly opened")
            self.assertEqual(target.read_text(), "keep me")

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

    def test_api_lifespan_stops_first_worker_if_second_worker_fails_to_start(self):
        with (
            tempfile.TemporaryDirectory() as data_dir,
            patch.dict(os.environ, {"QUANTLAB_DATA_DIR": data_dir}),
        ):
            stopped = Event()
            stop_events = []

            def first_worker(stop):
                stop_events.append(stop)

            starts = 0

            def thread_factory(*args, **kwargs):
                nonlocal starts
                starts += 1
                worker_number = starts

                class FakeWorker:
                    def start(self):
                        if worker_number == 2:
                            raise RuntimeError("worker start failed")
                        first_worker(*kwargs["args"])

                    def join(self):
                        stopped.set()

                return FakeWorker()

            async def fail_startup():
                with self.assertRaisesRegex(RuntimeError, "worker start failed"):
                    async with main.lifespan(app):
                        pass

            with patch("app.main.Thread", side_effect=thread_factory):
                asyncio.run(fail_startup())

            self.assertTrue(stopped.is_set())
            self.assertTrue(stop_events[0].is_set())
            lock_path = Settings(Path(data_dir)).config_dir / "instance.lock"
            with advisory_lock(lock_path, blocking=False):
                pass

    def test_service_rejects_symlinked_managed_data_directory(self):
        with tempfile.TemporaryDirectory() as root:
            data_dir = Path(root) / "data"
            external = Path(root) / "external"
            data_dir.mkdir()
            external.mkdir()
            (data_dir / "config").symlink_to(external, target_is_directory=True)

            with self.assertRaisesRegex(RuntimeError, "refusing symlinked data directory"):
                Settings(data_dir).ensure_directories()

            self.assertEqual(list(external.iterdir()), [])

    def test_service_rejects_symlinked_configured_data_directory(self):
        with tempfile.TemporaryDirectory() as root:
            external = Path(root) / "external"
            configured = Path(root) / "configured"
            external.mkdir()
            configured.symlink_to(external, target_is_directory=True)

            with (
                patch.dict(os.environ, {"QUANTLAB_DATA_DIR": str(configured)}),
                patch("app.config.get_credential", return_value=None),
            ):
                settings = Settings.from_env()
                with self.assertRaisesRegex(RuntimeError, "refusing symlinked data directory"):
                    settings.ensure_directories()

            self.assertEqual(list(external.iterdir()), [])

    def test_start_rejects_symlinked_pid_file_without_overwriting_target(self):
        with tempfile.TemporaryDirectory() as data_dir:
            root = Path(data_dir)
            settings = Settings(root / "data")
            settings.ensure_directories()
            external_pid = root / "external.pid"
            external_pid.write_text("not a service pid\n")
            service._pid_path(settings).symlink_to(external_pid)

            with patch.object(service.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(RuntimeError, "refusing symlinked service PID file"):
                    service.start(settings)

            popen.assert_not_called()
            self.assertEqual(external_pid.read_text(), "not a service pid\n")

    def test_start_rejects_hardlinked_pid_file_without_overwriting_target(self):
        with tempfile.TemporaryDirectory() as data_dir:
            root = Path(data_dir)
            settings = Settings(root / "data")
            settings.ensure_directories()
            external_pid = root / "external.pid"
            external_pid.write_text("not a service pid\n")
            service._pid_path(settings).hardlink_to(external_pid)

            with patch.object(service.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(RuntimeError, "unsafe service PID file"):
                    service.start(settings)

            popen.assert_not_called()
            self.assertEqual(external_pid.read_text(), "not a service pid\n")

    def test_write_pid_rejects_hardlink_without_overwriting_target(self):
        with tempfile.TemporaryDirectory() as root:
            external_pid = Path(root) / "external.pid"
            external_pid.write_text("preserve this file\n")
            pid_path = Path(root) / "service.pid"
            pid_path.hardlink_to(external_pid)

            with self.assertRaisesRegex(RuntimeError, "unsafe service PID file"):
                service._write_pid(pid_path, 4321)

            self.assertEqual(external_pid.read_text(), "preserve this file\n")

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

    def test_stop_clears_pid_if_process_exits_before_signal(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            pid_path = service._pid_path(settings)
            pid_path.write_text("123\n")
            with patch.object(service.os, "kill", side_effect=ProcessLookupError) as kill:
                with (
                    patch.object(service, "_alive", return_value=True),
                    patch.object(service, "_owns_service", return_value=True),
                    patch.object(service, "_healthy", return_value=False),
                ):
                    self.assertFalse(service.stop(settings))
            kill.assert_called_once_with(123, service.signal.SIGTERM)
            self.assertFalse(pid_path.exists())

    def test_stop_refuses_healthy_listener_if_process_exits_before_signal(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            pid_path = service._pid_path(settings)
            pid_path.write_text("123\n")
            with patch.object(service.os, "kill", side_effect=ProcessLookupError) as kill:
                with (
                    patch.object(service, "_alive", return_value=True),
                    patch.object(service, "_owns_service", return_value=True),
                    patch.object(service, "_healthy", return_value=True),
                ):
                    with self.assertRaisesRegex(RuntimeError, "service PID is not alive"):
                        service.stop(settings)
            kill.assert_called_once_with(123, service.signal.SIGTERM)
            self.assertFalse(pid_path.exists())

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

    def test_stop_refuses_healthy_listener_without_owned_pid(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            with (
                patch.object(service, "_healthy", return_value=True),
                patch.object(service.os, "kill") as kill,
            ):
                with self.assertRaisesRegex(RuntimeError, "no verifiable service PID"):
                    service.stop(settings)
            kill.assert_not_called()

    def test_stop_refuses_healthy_listener_after_removing_stale_pid(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            pid_path = service._pid_path(settings)
            pid_path.write_text("123\n")
            with (
                patch.object(service, "_alive", return_value=False),
                patch.object(service, "_healthy", return_value=True),
                patch.object(service.os, "kill") as kill,
            ):
                with self.assertRaisesRegex(RuntimeError, "service PID is not alive"):
                    service.stop(settings)
            kill.assert_not_called()
            self.assertFalse(pid_path.exists())

    def test_stop_cli_reports_unowned_healthy_service_as_error(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            settings.ensure_directories()
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                patch.object(service.sys, "argv", ["quantlab", "stop"]),
                patch.object(service.Settings, "from_env", return_value=settings),
                patch.object(service, "_healthy", return_value=True),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                with self.assertRaises(SystemExit) as exit_code:
                    service.main()
            self.assertEqual(exit_code.exception.code, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("no verifiable service PID", stderr.getvalue())

    def test_cli_applies_the_validated_test_port_before_start(self):
        settings = Settings(Path("/tmp/quantlab-test-data"))
        observed_ports = []
        with (
            patch.dict(os.environ, {"QUANTLAB_TEST_PORT": "9011"}, clear=True),
            patch.object(service, "PORT", 8765),
            patch.object(service.sys, "argv", ["quantlab", "start"]),
            patch.object(service.Settings, "from_env", return_value=settings),
            patch.object(
                service,
                "start",
                side_effect=lambda _: observed_ports.append(service.PORT) or True,
            ),
            redirect_stdout(io.StringIO()),
        ):
            service.main()
        self.assertEqual(observed_ports, [9011])

    def test_start_allows_a_cold_import_to_become_healthy_after_30_seconds(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            with (
                patch.object(service, "PORT", 9011),
                patch.object(service, "_healthy", side_effect=(False, False, True)),
                patch.object(service.subprocess, "Popen") as popen,
                patch.object(service.time, "monotonic", side_effect=(0, 44, 46)),
                patch.object(service.time, "sleep"),
            ):
                popen.return_value.pid = 123
                popen.return_value.poll.return_value = None
                self.assertTrue(service.start(settings))
            self.assertEqual(
                popen.call_args.args[0],
                [
                    service.sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "9011",
                ],
            )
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

    def test_start_reaps_child_when_pid_file_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as data_dir:
            settings = Settings(Path(data_dir))
            with (
                patch.object(service, "_healthy", return_value=False),
                patch.object(service.subprocess, "Popen") as popen,
                patch.object(service, "_write_pid", side_effect=OSError("read-only config")),
            ):
                popen.return_value.pid = 123
                with self.assertRaisesRegex(OSError, "read-only config"):
                    service.start(settings)
                popen.return_value.terminate.assert_called_once_with()
                popen.return_value.wait.assert_called_once_with(timeout=10)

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
