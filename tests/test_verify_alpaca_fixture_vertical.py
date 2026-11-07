import importlib.util
from pathlib import Path
import unittest


RUNNER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_alpaca_fixture_vertical.py"
SPEC = importlib.util.spec_from_file_location("alpaca_fixture_vertical", RUNNER_PATH)
assert SPEC is not None and SPEC.loader is not None
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class AlpacaFixtureVerticalTests(unittest.TestCase):
    def test_quality_report_expects_the_deliberately_omitted_start_session(self):
        fingerprint = "a" * 64
        quality = {
            "symbol": "SPY",
            "start": RUNNER.START.isoformat(),
            "end": RUNNER.END.isoformat(),
            "valid": False,
            "expected_sessions": 3,
            "observed_sessions": 2,
            "missing_sessions": ["2024-01-02"],
            "duplicate_sessions": [],
            "unexpected_sessions": [],
            "corporate_actions_status_counts": {
                "unknown": 0,
                "snapshot": 2,
                "verified": 0,
            },
            "snapshot_sha256": fingerprint,
        }

        self.assertEqual(
            RUNNER.assert_fixture_quality_report(quality, fingerprint), fingerprint
        )

    def test_quality_report_diagnostics_name_each_mismatched_field(self):
        quality = {
            "symbol": "QQQ",
            "start": RUNNER.SESSION.isoformat(),
            "end": RUNNER.SESSION.isoformat(),
            "valid": True,
            "expected_sessions": 3,
            "observed_sessions": 2,
            "missing_sessions": ["2024-01-02"],
            "duplicate_sessions": [],
            "unexpected_sessions": [],
            "corporate_actions_status_counts": {
                "unknown": 0,
                "snapshot": 1,
                "verified": 1,
            },
            "snapshot_sha256": "b" * 64,
        }

        with self.assertRaises(AssertionError) as raised:
            RUNNER.assert_fixture_quality_report(quality, "a" * 64)

        message = str(raised.exception)
        self.assertIn("'valid'", message)
        self.assertIn("'symbol'", message)
        self.assertIn("'start'", message)
        self.assertIn("'end'", message)
        self.assertIn("'corporate_actions_status_counts'", message)
        self.assertIn("'snapshot_sha256'", message)


if __name__ == "__main__":
    unittest.main()
