"""Contract tests for a frozen model's separately manifested holdout score."""

import hashlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from quantlab_core import (
    FEATURE_COLUMNS,
    make_synthetic_training_dataset_manifest,
    make_training_job_bundle,
    run_training_job,
    xnys_sessions,
)
from quantlab_core.holdout_evaluation import (
    _assert_provider_match,
    _availability_verification_status,
    _require_training_derived_rights,
    evaluate_frozen_holdout,
    make_holdout_snapshot_manifest,
)
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL


def _job(manifest: bytes, sessions: list[date]) -> bytes:
    job = {
        "format": "quantlab-training-job-v1",
        "job_id": "holdout-contract-test",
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
            "format": "quantlab-training-result-v1",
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
            ],
        },
    }
    return make_training_job_bundle(job)


class FrozenHoldoutTests(unittest.TestCase):
    def test_scores_saved_bundle_on_aligned_holdout_rows_and_binds_provenance(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2025, 12, 31))[:400]
        with (
            tempfile.TemporaryDirectory() as training_dir,
            tempfile.TemporaryDirectory() as holdout_dir,
        ):
            training_root, holdout_root = Path(training_dir), Path(holdout_dir)
            training_manifest = make_synthetic_training_dataset_manifest(
                training_root, symbols=("AAA", "SPY"), sessions=sessions[:337], seed=9
            )
            job = _job(training_manifest, sessions)
            bundle, result = run_training_job(
                job, training_manifest, training_root, source_revision="c" * 40
            )
            holdout_manifest = make_synthetic_training_dataset_manifest(
                holdout_root, symbols=("AAA", "SPY"), sessions=sessions[120:377], seed=9
            )
            snapshot = make_holdout_snapshot_manifest(
                job,
                training_manifest,
                result,
                bundle,
                holdout_manifest,
            )
            report = evaluate_frozen_holdout(
                snapshot,
                job,
                training_manifest,
                result,
                bundle,
                holdout_manifest,
                holdout_root,
            )
            payload = json.loads(report)
            self.assertEqual(payload["format"], "quantlab-frozen-holdout-report-v1")
            self.assertEqual(payload["signal_rows"], 33)
            self.assertEqual(payload["training_job_sha256"], hashlib.sha256(job).hexdigest())
            self.assertEqual(payload["model_bundle_sha256"], hashlib.sha256(bundle).hexdigest())
            self.assertEqual(
                payload["holdout_snapshot_sha256"], hashlib.sha256(snapshot).hexdigest()
            )
            self.assertEqual(payload["availability"]["status"], "unavailable")
            self.assertEqual(
                payload["availability_verification_status"], "not_applicable_synthetic"
            )
            self.assertEqual(payload["point_in_time_universe_verification_status"], "unverified")
            self.assertEqual(payload["verification_status"], "unverified")
            self.assertEqual(payload["evaluation_status"], "exploratory")
            self.assertEqual(payload["data_status"], "synthetic_only_not_market_evidence")
            self.assertFalse(payload["one_shot_guarantee"])
            self.assertEqual(
                report,
                evaluate_frozen_holdout(
                    snapshot, job, training_manifest, result, bundle, holdout_manifest, holdout_root
                ),
            )
            missing_availability = json.loads(holdout_manifest)
            missing_availability.pop("availability")
            missing_availability_bytes = (
                json.dumps(missing_availability, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            with self.assertRaisesRegex(ValueError, "availability must be explicitly declared"):
                make_holdout_snapshot_manifest(
                    job, training_manifest, result, bundle, missing_availability_bytes
                )
            with tempfile.TemporaryDirectory() as short_dir:
                short_root = Path(short_dir)
                short_manifest = make_synthetic_training_dataset_manifest(
                    short_root,
                    symbols=("AAA", "SPY"),
                    sessions=sessions[120:376],
                    seed=9,
                )
                short_snapshot = make_holdout_snapshot_manifest(
                    job, training_manifest, result, bundle, short_manifest
                )
                with self.assertRaisesRegex(ValueError, "missing the six-session label tail"):
                    evaluate_frozen_holdout(
                        short_snapshot,
                        job,
                        training_manifest,
                        result,
                        bundle,
                        short_manifest,
                        short_root,
                    )
            with (holdout_root / "bars.parquet").open("ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                evaluate_frozen_holdout(
                    snapshot, job, training_manifest, result, bundle, holdout_manifest, holdout_root
                )

    def test_rejects_holdout_artifact_from_another_frozen_bundle(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2025, 12, 31))[:400]
        with (
            tempfile.TemporaryDirectory() as training_dir,
            tempfile.TemporaryDirectory() as holdout_dir,
        ):
            training_root, holdout_root = Path(training_dir), Path(holdout_dir)
            training_manifest = make_synthetic_training_dataset_manifest(
                training_root, symbols=("AAA", "SPY"), sessions=sessions[:337], seed=9
            )
            job = _job(training_manifest, sessions)
            bundle, result = run_training_job(
                job, training_manifest, training_root, source_revision="c" * 40
            )
            holdout_manifest = make_synthetic_training_dataset_manifest(
                holdout_root, symbols=("AAA", "SPY"), sessions=sessions[120:377], seed=9
            )
            snapshot = make_holdout_snapshot_manifest(
                job, training_manifest, result, bundle, holdout_manifest
            )
            changed_result = json.loads(result)
            changed_result["validation_mse"] += 1e-6
            changed_result_bytes = (
                json.dumps(changed_result, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            with self.assertRaisesRegex(ValueError, "validation MSE does not match"):
                make_holdout_snapshot_manifest(
                    job, training_manifest, changed_result_bytes, bundle, holdout_manifest
                )
            with self.assertRaisesRegex(ValueError, "training result does not bind"):
                evaluate_frozen_holdout(
                    snapshot,
                    job,
                    training_manifest,
                    result,
                    bundle + b"x",
                    holdout_manifest,
                    holdout_root,
                )

    def test_availability_assumptions_are_not_reported_as_verified(self):
        self.assertEqual(
            _availability_verification_status(
                {"availability": {"status": "unknown", "basis": "provider_publication_unverified"}},
                "alpaca",
            ),
            "unknown",
        )
        self.assertEqual(
            _availability_verification_status(
                {
                    "availability": {
                        "status": "reconstructed_assumption",
                        "basis": "caller_supplied_assumption",
                        "assumption": "declared by data owner",
                    }
                },
                "tiingo",
            ),
            "assumed_not_independently_verified",
        )

    def test_training_rights_and_alpaca_feed_mismatch_fail_closed(self):
        required_permissions = {
            "rights_review_version": 2,
            "personal_research_allowed": True,
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
        }
        _require_training_derived_rights({"license_review": required_permissions}, "tiingo")
        for denied_permission in required_permissions.keys() - {"rights_review_version"}:
            denied = dict(required_permissions)
            denied[denied_permission] = False
            with self.subTest(permission=denied_permission):
                with self.assertRaisesRegex(ValueError, "requires affirmative"):
                    _require_training_derived_rights({"license_review": denied}, "tiingo")
        denied_holdout_manifest = {
            "license_review": {**required_permissions, "derived_artifacts_allowed": False}
        }
        with self.assertRaisesRegex(ValueError, "derived-artifact permission"):
            _require_training_derived_rights(denied_holdout_manifest, "tiingo")
        with self.assertRaisesRegex(ValueError, "complete version 2"):
            _require_training_derived_rights(
                {"license_review": {"rights_review_version": 1}}, "tiingo"
            )
        job = {
            "dataset": {
                "provider": "alpaca",
                "manifest_sha256": "a" * 64,
                "market_data": {"feed": "iex", "adjustment": "all"},
            }
        }
        holdout_job = {"dataset": dict(job["dataset"])}
        with self.assertRaisesRegex(ValueError, "feed or adjustment differs"):
            _assert_provider_match(
                job,
                holdout_job,
                {"provider": "alpaca", "market_data": {"feed": "sip", "adjustment": "all"}},
            )

    def test_public_snapshot_api_rejects_denied_holdout_rights(self):
        job_bytes = b"training-job"
        training_manifest_bytes = b"training-manifest"
        model_bundle = b"saved-model"
        file_hashes = {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64}
        allowed_review = {
            "rights_review_version": 2,
            "personal_research_allowed": True,
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
        }
        availability = {"status": "unknown", "basis": "provider_publication_unverified"}
        training_manifest = {
            "provider": "Tiingo",
            "files": file_hashes,
            "availability": availability,
            "license_review": allowed_review,
        }
        holdout_manifest = {
            **training_manifest,
            "eligibility_source": "unverified fixture universe",
            "license_review": {**allowed_review, "derived_artifacts_allowed": False},
        }
        job = {
            "job_id": "rights-test",
            "dataset": {
                "provider": "tiingo",
                "manifest_sha256": hashlib.sha256(training_manifest_bytes).hexdigest(),
                "holdout_start": "2024-01-02",
                "holdout_end": "2024-02-01",
            },
            "model": {"type": "ridge"},
        }
        result = {
            "job_id": job["job_id"],
            "model_type": "ridge",
            "settings": job["model"],
            "train_rows": 1,
            "validation_rows": 1,
            "validation_mse": 0.1,
            "model_bundle_sha256": hashlib.sha256(model_bundle).hexdigest(),
            "dataset_manifest_sha256": hashlib.sha256(training_manifest_bytes).hexdigest(),
            "input_files_sha256": file_hashes,
            "availability": availability,
        }
        result_bytes = (json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n").encode()
        holdout_manifest_bytes = (
            json.dumps(holdout_manifest, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        metadata = {
            "training_job": job,
            "training_job_sha256": hashlib.sha256(job_bytes).hexdigest(),
            "model_type": "ridge",
            "validation_mse": 0.1,
            "source_revision": "c" * 40,
        }
        with (
            patch(
                "quantlab_core.holdout_evaluation.load_training_job_bundle",
                return_value=job,
            ),
            patch(
                "quantlab_core.holdout_evaluation._load_dataset_manifest",
                side_effect=[training_manifest, holdout_manifest],
            ),
            patch(
                "quantlab_core.holdout_evaluation.load_model_bundle",
                return_value=(None, metadata),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "derived-artifact permission"):
                make_holdout_snapshot_manifest(
                    job_bytes,
                    training_manifest_bytes,
                    result_bytes,
                    model_bundle,
                    holdout_manifest_bytes,
                )


if __name__ == "__main__":
    unittest.main()
