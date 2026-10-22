import hashlib
import importlib.util
import json
import subprocess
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
    def test_synthetic_comparison_schema_is_separate_from_provider_review(self):
        manifest = {
            "format": "quantlab-synthetic-training-dataset-v1",
            "provider": "synthetic",
            "files": {"bars.parquet": "b" * 64},
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        bundle, revision = b"model bytes", "a" * 40
        job = {
            "job_id": "run-1",
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {"required": [
                "job_id", "model_type", "settings", "validation_mse", "model_bundle_sha256",
                "dataset_manifest_sha256", "input_files_sha256",
            ]},
        }
        result = {
            "job_id": "run-1", "model_type": "ridge", "settings": job["model"],
            "validation_mse": 0.25, "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
        }
        comparison = {
            "format": "quantlab-model-comparison-synthetic-v1",
            "data_status": "synthetic_only_not_market_evidence",
            "job_id": "run-1",
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "report": {"verification_status": "unverified"},
        }
        metadata = {
            "training_job": {"job_id": "run-1"},
            "validation_mse": result["validation_mse"],
            "source_revision": revision,
        }
        with patch.object(WORKFLOWS, "load_model_bundle", return_value=(None, metadata)):
            self.assertEqual(
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes, job, bundle, json.dumps(result).encode(),
                    json.dumps(comparison).encode(), revision,
                ),
                (result, comparison),
            )
            comparison["license_review"] = {"cloud_processing_allowed": True}
            with self.assertRaisesRegex(ValueError, "model comparison"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes, job, bundle, json.dumps(result).encode(),
                    json.dumps(comparison).encode(), revision,
                )

    def test_synthetic_model_comparison_command_binds_outputs_to_source_sha(self):
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=WORKFLOWS.ROOT, check=True,
            capture_output=True, text=True,
        ).stdout.strip()
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "synthetic-run"
            result = WORKFLOWS.synthetic_model_comparison(
                WORKFLOWS.argparse.Namespace(output_directory=output, source_revision=revision)
            )
            self.assertEqual(
                result["comparison"]["format"], "quantlab-model-comparison-synthetic-v1"
            )
            self.assertEqual((output / "source-revision.txt").read_text(), revision + "\n")
            model_bytes = (output / "model.qmodel").read_bytes()
            self.assertEqual(
                WORKFLOWS.load_model_bundle(model_bytes)[1]["source_revision"], revision
            )
            self.assertEqual(
                hashlib.sha256((output / "dataset-manifest.json").read_bytes()).hexdigest(),
                result["result"]["dataset_manifest_sha256"],
            )
            self.assertTrue((output / "training-job.json").is_file())
            target_spec = importlib.util.spec_from_file_location(
                "colab_browser_targeted",
                WORKFLOWS.ROOT / "scripts" / "colab_browser_targeted.py",
            )
            self.assertIsNotNone(target_spec)
            self.assertIsNotNone(target_spec.loader)
            targeted = importlib.util.module_from_spec(target_spec)
            target_spec.loader.exec_module(targeted)
            with patch.dict("sys.modules", {"colab_workflows": WORKFLOWS}):
                imported_bundle, imported_manifest, imported_comparison = (
                    targeted.load_synthetic_model_comparison(output, revision)
                )
            self.assertEqual(imported_bundle, model_bytes)
            self.assertEqual(
                json.loads(imported_manifest)["provider"], "synthetic"
            )
            self.assertEqual(
                json.loads(imported_comparison)["data_status"],
                "synthetic_only_not_market_evidence",
            )
            bars_path = output / "dataset" / "bars.parquet"
            bars_path.write_bytes(bars_path.read_bytes() + b"tampered")
            with patch.dict("sys.modules", {"colab_workflows": WORKFLOWS}):
                with self.assertRaisesRegex(ValueError, "hashes do not match"):
                    targeted.load_synthetic_model_comparison(output, revision)
            with self.assertRaises(FileExistsError):
                WORKFLOWS.synthetic_model_comparison(
                    WORKFLOWS.argparse.Namespace(output_directory=output, source_revision=revision)
                )
            with self.assertRaisesRegex(ValueError, "full Git SHA"):
                WORKFLOWS.synthetic_model_comparison(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=Path(temporary) / "bad", source_revision="bad"
                    )
                )
            mismatch = ("0" if revision != "0" * len(revision) else "1") * len(revision)
            with self.assertRaisesRegex(ValueError, "does not match the checked-out HEAD"):
                WORKFLOWS.synthetic_model_comparison(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=Path(temporary) / "wrong-sha", source_revision=mismatch
                    )
                )
            for invalid_path in (
                Path("relative-output"),
                Path(temporary) / "bad name",
            ):
                with self.assertRaisesRegex(ValueError, "output directory"):
                    WORKFLOWS.synthetic_model_comparison(
                        WORKFLOWS.argparse.Namespace(
                            output_directory=invalid_path, source_revision=revision
                        )
                    )
            with self.assertRaisesRegex(ValueError, "outside the source checkout"):
                WORKFLOWS.synthetic_model_comparison(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=WORKFLOWS.ROOT / "artifacts" / "inside-checkout",
                        source_revision=revision,
                    )
                )
            symlink_parent = Path(temporary) / "linked-parent"
            symlink_parent.symlink_to(temporary)
            with self.assertRaisesRegex(ValueError, "non-symlink directory"):
                WORKFLOWS.synthetic_model_comparison(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=symlink_parent / "run", source_revision=revision
                    )
                )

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
