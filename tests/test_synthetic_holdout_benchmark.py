import contextlib
import hashlib
import importlib.util
import io
import json
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import polars as pl
from quantlab_core import xnys_sessions

SPEC = importlib.util.spec_from_file_location(
    "colab_workflows",
    Path(__file__).resolve().parents[1] / "scripts" / "colab_workflows.py",
)
WORKFLOWS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKFLOWS)


class SyntheticHoldoutBenchmarkTests(unittest.TestCase):
    def test_cli_publishes_sha_bound_holdout_and_preserves_training_prefix(self):
        revision = "a" * 40
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "synthetic-holdout"
            stdout = io.StringIO()
            with (
                patch.object(WORKFLOWS, "_require_clean_source_revision", return_value=revision),
                contextlib.redirect_stdout(stdout),
            ):
                result = WORKFLOWS.main(
                    [
                        "synthetic-holdout",
                        "--source-revision",
                        revision,
                        "--output-directory",
                        str(output),
                    ]
                )

            self.assertEqual(result, 0)
            response = json.loads(stdout.getvalue())
            training = output / "training"
            holdout = output / "holdout"
            training_manifest_path = training / "dataset-manifest.json"
            holdout_manifest_path = output / "holdout-dataset-manifest.json"
            snapshot_path = output / "holdout-snapshot.json"
            report_path = output / "holdout-report.json"
            for path in (
                training / "model.qmodel",
                training / "training-result.json",
                training_manifest_path,
                holdout / "bars.parquet",
                holdout_manifest_path,
                snapshot_path,
                report_path,
            ):
                self.assertTrue(path.is_file(), path)

            train_bars = pl.read_parquet(training / "dataset" / "bars.parquet").sort(
                ["session", "symbol"]
            )
            expanded_bars = pl.read_parquet(holdout / "bars.parquet").sort(
                ["session", "symbol"]
            )
            train_prefix = expanded_bars.filter(pl.col("session") <= sessions[337])
            self.assertEqual(train_bars.rows(), train_prefix.rows())
            self.assertEqual(train_bars.height, 338 * 3)
            self.assertEqual(expanded_bars.height, 377 * 3)

            training_manifest = json.loads(training_manifest_path.read_bytes())
            holdout_manifest = json.loads(holdout_manifest_path.read_bytes())
            training_job = json.loads((training / "training-job.json").read_bytes())
            self.assertEqual(training_job["seed"], 20261021)
            self.assertEqual(training_job["model"], {"type": "ridge", "alpha": 1.0})
            self.assertEqual(training_manifest["generator"]["seed"], 20261021)
            self.assertEqual(holdout_manifest["generator"]["seed"], 20261021)
            self.assertEqual(training_manifest["generator"]["symbols"], ["AAA", "BBB", "SPY"])
            self.assertEqual(holdout_manifest["generator"]["symbols"], ["AAA", "BBB", "SPY"])
            self.assertEqual(
                training_manifest["generator"]["sessions"],
                [session.isoformat() for session in sessions[:338]],
            )
            self.assertEqual(
                holdout_manifest["generator"]["sessions"],
                [session.isoformat() for session in sessions[:377]],
            )
            snapshot_bytes = snapshot_path.read_bytes()
            snapshot = json.loads(snapshot_bytes)
            report = json.loads(report_path.read_bytes())
            self.assertEqual(response["output_directory"], str(output))
            self.assertEqual(snapshot["source_revision"], revision)
            self.assertEqual(report["source_revision"], revision)
            self.assertEqual(
                snapshot["training_dataset_manifest_sha256"],
                hashlib.sha256(training_manifest_path.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                snapshot["holdout_dataset_manifest_sha256"],
                hashlib.sha256(holdout_manifest_path.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                report["holdout_snapshot_sha256"], hashlib.sha256(snapshot_bytes).hexdigest()
            )
            self.assertEqual(
                report["holdout_dataset_manifest_sha256"],
                hashlib.sha256(holdout_manifest_path.read_bytes()).hexdigest(),
            )
            for artifact, field in (
                (training / "training-job.json", "training_job_sha256"),
                (training / "training-result.json", "training_result_sha256"),
                (training / "model.qmodel", "model_bundle_sha256"),
                (training_manifest_path, "training_dataset_manifest_sha256"),
            ):
                self.assertEqual(
                    report[field], hashlib.sha256(artifact.read_bytes()).hexdigest()
                )
            self.assertEqual(training_manifest["provider"], "synthetic")
            self.assertEqual(holdout_manifest["provider"], "synthetic")
            self.assertEqual(report["signal_rows"], 66)
            self.assertEqual(report["holdout_start"], sessions[338].isoformat())
            self.assertEqual(report["holdout_end"], sessions[370].isoformat())
            self.assertEqual(report["evaluation_status"], "exploratory")
            self.assertEqual(report["verification_status"], "unverified")
            self.assertEqual(report["data_status"], "synthetic_only_not_market_evidence")
            self.assertFalse(report["one_shot_guarantee"])
            self.assertEqual(
                set(report["forecast_metrics"]),
                {
                    "target",
                    "metric_basis",
                    "model_mse",
                    "model_mae",
                    "momentum_baseline_mse",
                    "momentum_baseline_mae",
                },
            )
            metrics = report["forecast_metrics"]
            self.assertEqual(metrics["metric_basis"], "forecast_error_only_no_pnl_claim")
            for metric in (
                "model_mse",
                "model_mae",
                "momentum_baseline_mse",
                "momentum_baseline_mae",
            ):
                self.assertTrue(math.isfinite(metrics[metric]), metric)
                self.assertGreaterEqual(metrics[metric], 0, metric)

            before = {
                path.relative_to(output): path.read_bytes()
                for path in output.rglob("*")
                if path.is_file()
            }
            with patch.object(WORKFLOWS, "_require_clean_source_revision", return_value=revision):
                with self.assertRaises(FileExistsError):
                    WORKFLOWS.main(
                        [
                            "synthetic-holdout",
                            "--source-revision",
                            revision,
                            "--output-directory",
                            str(output),
                        ]
                    )
            after = {
                path.relative_to(output): path.read_bytes()
                for path in output.rglob("*")
                if path.is_file()
            }
            self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
