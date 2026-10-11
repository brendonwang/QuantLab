import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import service
from app.config import Settings


class ServiceTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
