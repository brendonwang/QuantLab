import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "colab_workflows", Path(__file__).resolve().parents[1] / "scripts" / "colab_workflows.py"
)
WORKFLOWS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKFLOWS)


class ColabWorkflowValidationTests(unittest.TestCase):
    def test_training_output_checks_provenance_and_model_source_revision(self):
        manifest = {
            "files": {"bars.parquet": "b" * 64},
            "license_review": {"cloud_processing_allowed": True},
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        bundle = b"model bytes"
        revision = "a" * 40
        mse = 0.25
        job = {
            "job_id": "run-1",
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {
                "required": [
                    "job_id",
                    "model_type",
                    "settings",
                    "validation_mse",
                    "model_bundle_sha256",
                    "dataset_manifest_sha256",
                    "input_files_sha256",
                ]
            },
        }
        result = {
            "job_id": "run-1",
            "model_type": "ridge",
            "settings": job["model"],
            "validation_mse": mse,
            "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
        }
        comparison = {
            "format": "quantlab-model-comparison-v2",
            "job_id": "run-1",
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "license_review": manifest["license_review"],
            "report": {"verification_status": "unverified"},
        }
        model_metadata = {
            "training_job": {"job_id": "run-1"},
            "validation_mse": mse,
            "source_revision": revision,
        }
        with patch.object(WORKFLOWS, "load_model_bundle", return_value=(None, model_metadata)):
            validated_result, validated_comparison = WORKFLOWS._validate_training_outputs(
                manifest_bytes,
                job,
                bundle,
                json.dumps(result).encode(),
                json.dumps(comparison).encode(),
                revision,
            )
            self.assertEqual(validated_result, result)
            self.assertEqual(validated_comparison, comparison)
            with self.assertRaisesRegex(ValueError, "model metadata"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    job,
                    bundle,
                    json.dumps(result).encode(),
                    json.dumps(comparison).encode(),
                    "c" * 40,
                )

    def test_search_output_checks_license_revision_inputs_and_candidate(self):
        manifest = {
            "files": {"bars.parquet": "b" * 64},
            "license_review": {"cloud_processing_allowed": True},
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        candidates = [{"alpha": 0.5}]
        candidate_bytes = json.dumps(candidates).encode()
        job = {"job_id": "run-1", "seed": 9}
        report = {
            "format": "quantlab-hyperparameter-search-v1",
            "job_id": "run-1",
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
            "license_review": manifest["license_review"],
            "seed": 9,
            "verification_status": "unverified",
            "trials": [{"settings": candidates[0]}],
            "best_settings": candidates[0],
            "best_validation_mse": 0.5,
        }
        WORKFLOWS._validate_search(report, candidates, candidate_bytes, job, manifest_bytes)
        report["license_review"] = {"cloud_processing_allowed": False}
        with self.assertRaisesRegex(ValueError, "provenance/status"):
            WORKFLOWS._validate_search(report, candidates, candidate_bytes, job, manifest_bytes)

    def test_output_directory_publish_does_not_replace_existing_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = root / "stage"
            destination = root / "run"
            stage.mkdir()
            destination.mkdir()
            (stage / "new.txt").write_text("new")
            (destination / "old.txt").write_text("old")

            with self.assertRaises(FileExistsError):
                WORKFLOWS._publish_directory(stage, destination)

            self.assertEqual((destination / "old.txt").read_text(), "old")
            self.assertFalse((destination / "new.txt").exists())


if __name__ == "__main__":
    unittest.main()
