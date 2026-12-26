import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from quantlab_core import (
    FEATURE_COLUMNS,
    make_synthetic_training_dataset_manifest,
    make_training_dataset_manifest,
    make_training_job_bundle,
    xnys_sessions,
)
from quantlab_core.training_job import _RETRIEVAL as TIINGO_RETRIEVAL
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.colab_training_inputs import stage_training_inputs

SHA = "a" * 40
CLI = ["colab", "--auth", "adc"]


def _job(manifest: bytes, sessions: list[date]) -> bytes:
    return make_training_job_bundle(
        {
            "format": "quantlab-training-job-v1",
            "job_id": "preflight-test",
            "strategy": {"name": "momentum_baseline", "market_symbol": "SPY"},
            "features": list(FEATURE_COLUMNS),
            "target": {
                "name": "absolute_five_session_open_to_open_return",
                "horizon_sessions": 5,
                "entry": "next_open",
                "exit": "open_after_five_sessions",
            },
            "dataset": {
                "provider": "synthetic",
                "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
                "retrieval": SYNTHETIC_RETRIEVAL,
                "development_start": sessions[0].isoformat(),
                "development_end": sessions[337].isoformat(),
                "holdout_start": sessions[338].isoformat(),
                "holdout_end": sessions[370].isoformat(),
            },
            "split": {
                "train_start": sessions[205].isoformat(),
                "train_end": sessions[270].isoformat(),
                "validation_start": sessions[282].isoformat(),
                "validation_end": sessions[330].isoformat(),
                "purge_sessions": 6,
            },
            "seed": 42,
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {
                "format": "quantlab-training-result-v3",
                "required": [
                    "job_id",
                    "model_type",
                    "settings",
                    "train_rows",
                    "validation_rows",
                    "validation_mse",
                    "model_bundle_sha256",
                    "dataset_manifest_sha256",
                    "input_files_sha256",
                    "feature_availability",
                    "eligibility_availability",
                ],
            },
        }
    )


def _completed(command, stdout=""):
    return subprocess.CompletedProcess(command, 0, stdout, "")


class TrainingInputStagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sessions = xnys_sessions(date(2022, 1, 3), date(2025, 12, 31))[:400]
        self.manifest = make_synthetic_training_dataset_manifest(
            self.root, symbols=("AAA", "SPY"), sessions=self.sessions[:337], seed=9
        )
        (self.root / "training-job.json").write_bytes(_job(self.manifest, self.sessions))
        (self.root / "dataset-manifest.json").write_bytes(self.manifest)

    def _git_ok(self):
        return [
            _completed(["git", "rev-parse", "HEAD"], SHA + "\n"),
            _completed(["git", "status", "--porcelain", "--untracked-files=no"]),
        ]

    def test_preflights_then_creates_unique_remote_dir_and_uploads_only_allowlist(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:2] == ["git", "rev-parse"]:
                return _completed(command, SHA + "\n")
            if command[:2] == ["git", "status"]:
                return _completed(command)
            if "exec" in command:
                code = kwargs["input"]
                self.assertIn("/content/QuantLab", code)
                self.assertIn(SHA, code)
                self.assertIn("exist_ok=False", code)
                remote_name = code.split("/content') / '", 1)[1].split("'", 1)[0]
                remote = "/content/" + remote_name
                return _completed(command, f"QUANTLAB_INPUT_DIR={remote}\n")
            return _completed(command)

        with patch("scripts.colab_training_inputs.subprocess.run", side_effect=run):
            remote = stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )

        self.assertRegex(remote, r"^/content/quantlab-inputs-[0-9a-f]{32}$")
        upload_calls = [command for command, _ in calls if "upload" in command]
        self.assertEqual(len(upload_calls), 4)
        self.assertEqual(
            {Path(command[-2]).name for command in upload_calls},
            {
                "training-job.json",
                "dataset-manifest.json",
                "bars.parquet",
                "eligibility.parquet",
            },
        )
        self.assertTrue(all(command[-1].startswith(remote + "/") for command in upload_calls))

    def test_search_uploads_candidates_only_when_requested(self):
        (self.root / "hyperparameter-candidates.json").write_text('[{"alpha":2.0}]')
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if command[:2] == ["git", "rev-parse"]:
                return _completed(command, SHA + "\n")
            if command[:2] == ["git", "status"]:
                return _completed(command)
            if "exec" in command:
                code = kwargs["input"]
                remote_name = code.split("/content') / '", 1)[1].split("'", 1)[0]
                return _completed(command, f"QUANTLAB_INPUT_DIR=/content/{remote_name}\n")
            return _completed(command)

        with patch("scripts.colab_training_inputs.subprocess.run", side_effect=run):
            remote = stage_training_inputs(
                self.root, sha=SHA, search=True, session="quantlab-test", cli=CLI
            )
        upload_calls = [command for command, _ in calls if "upload" in command]
        self.assertEqual(len(upload_calls), 5)
        self.assertEqual(
            {Path(command[-2]).name for command in upload_calls},
            {
                "training-job.json",
                "dataset-manifest.json",
                "bars.parquet",
                "eligibility.parquet",
                "hyperparameter-candidates.json",
            },
        )
        self.assertTrue(all(command[-1].startswith(remote + "/") for command in upload_calls))

    def test_bad_manifest_hash_fails_before_any_colab_activity(self):
        bars = self.root / "bars.parquet"
        bars.write_bytes(b"tampered")
        with (
            patch("scripts.colab_training_inputs._clean_source_sha"),
            patch("scripts.colab_training_inputs.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "hash mismatch"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )
        run.assert_not_called()

    def test_extra_file_and_symlink_are_rejected_before_colab_activity(self):
        extra = self.root / "unexpected.txt"
        extra.write_text("extra")
        with (
            patch("scripts.colab_training_inputs._clean_source_sha"),
            patch("scripts.colab_training_inputs.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "exact input allowlist"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )
        run.assert_not_called()
        extra.unlink()
        link = self.root / "hyperparameter-candidates.json"
        link.symlink_to(self.root / "training-job.json")
        with (
            patch("scripts.colab_training_inputs._clean_source_sha"),
            patch("scripts.colab_training_inputs.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "regular non-symlink"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )
        run.assert_not_called()

    def test_search_requires_and_validates_candidates_before_colab_activity(self):
        (self.root / "hyperparameter-candidates.json").write_text(
            '[{"model":"lightgbm","num_leaves":4}]'
        )
        with (
            patch("scripts.colab_training_inputs._clean_source_sha"),
            patch("scripts.colab_training_inputs.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "does not match registered model"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=True, session="quantlab-test", cli=CLI
            )
        run.assert_not_called()

    def test_provider_rights_and_job_manifest_binding_fail_closed(self):
        provider_manifest = make_training_dataset_manifest(
            self.root,
            provider="Tiingo",
            provider_plan="eligible test plan",
            eligibility_source="reviewed point-in-time source",
            terms_url="https://app.tiingo.com/tos/",
            reviewed_on=date.today(),
            source_retention_allowed=True,
            derived_artifacts_allowed=True,
            cloud_processing_allowed=False,
            personal_research_allowed=True,
            local_visualization_allowed=False,
            redistribution_allowed=False,
        )
        provider_job = json.loads(_job(provider_manifest, self.sessions))
        provider_job["dataset"].update(
            {
                "provider": "tiingo",
                "manifest_sha256": hashlib.sha256(provider_manifest).hexdigest(),
                "retrieval": TIINGO_RETRIEVAL,
            }
        )
        (self.root / "dataset-manifest.json").write_bytes(provider_manifest)
        (self.root / "training-job.json").write_bytes(
            make_training_job_bundle(provider_job)
        )
        with (
            patch("scripts.colab_training_inputs._clean_source_sha"),
            patch("scripts.colab_training_inputs.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "cloud processing permissions"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )
        run.assert_not_called()

    def test_unbound_manifest_fails_before_any_colab_activity(self):
        manifest_path = self.root / "dataset-manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["eligibility_source"] = "different declaration"
        manifest_path.write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
        with (
            patch("scripts.colab_training_inputs._clean_source_sha"),
            patch("scripts.colab_training_inputs.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "does not match the training job"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )
        run.assert_not_called()

    def test_clean_sha_mismatch_fails_before_any_colab_activity(self):
        with (
            patch(
                "scripts.colab_training_inputs.subprocess.run",
                side_effect=[_completed(["git", "rev-parse", "HEAD"], "c" * 40 + "\n")],
            ) as run,
            self.assertRaisesRegex(ValueError, "does not match requested SHA"),
        ):
            stage_training_inputs(
                self.root, sha=SHA, search=False, session="quantlab-test", cli=CLI
            )
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
