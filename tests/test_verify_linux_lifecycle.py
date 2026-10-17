import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import verify_linux_lifecycle as verifier


class LinuxLifecycleVerifierTests(unittest.TestCase):
    def test_environment_is_isolated_from_credentials_and_uses_temporary_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.dict(
                os.environ,
                {
                    "ALPACA_PAPER_API_KEY": "must-not-pass",
                    "ALPACA_PAPER_SECRET_KEY": "must-not-pass",
                    "TIINGO_API_TOKEN": "must-not-pass",
                },
            ):
                env = verifier.build_environment(root / "home", root / "data", root / "static")
        self.assertNotIn("ALPACA_PAPER_API_KEY", env)
        self.assertNotIn("ALPACA_PAPER_SECRET_KEY", env)
        self.assertNotIn("TIINGO_API_TOKEN", env)
        self.assertEqual(env["QUANTLAB_DATA_DIR"], str(root / "data"))

    def test_running_service_stops_after_body_failure(self):
        with patch.object(verifier, "run_cli") as run_cli:
            with self.assertRaisesRegex(ValueError, "body failed"):
                with verifier.running_service({}):
                    raise ValueError("body failed")
        self.assertEqual([call.args[0] for call in run_cli.call_args_list], ["start", "stop"])

    def test_cli_checks_expected_exit_status_and_reports_failure(self):
        result = subprocess.CompletedProcess([], 1, "stopped\n", "")
        with patch.object(verifier.subprocess, "run", return_value=result):
            self.assertEqual(verifier.run_cli("status", {}, expected=1), "stopped")
        with patch.object(verifier.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "expected 0"):
                verifier.run_cli("start", {})


if __name__ == "__main__":
    unittest.main()
