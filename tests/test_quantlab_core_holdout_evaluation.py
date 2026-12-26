"""Contract tests for a frozen model's separately manifested holdout score."""

import hashlib
import json
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    load_training_job_bundle,
    make_synthetic_training_dataset_manifest,
    make_training_dataset_manifest,
    make_training_job_bundle,
    run_training_job,
    synthetic_daily_bars,
    write_observation_history,
    xnys_sessions,
)
from quantlab_core.holdout_evaluation import (
    _assert_provider_match,
    _availability_verification_status,
    _require_matching_feature_availability,
    _require_training_derived_rights,
    _validate_artifacts,
    evaluate_frozen_holdout,
    make_holdout_snapshot_manifest,
)
from quantlab_core.storage import _bar_content_sha256
from quantlab_core.training_job import _RETRIEVAL as TIINGO_RETRIEVAL
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL
from quantlab_core.training_run import _xnys_close_cutoffs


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
    def test_holdout_requires_training_feature_mode_and_cutoff(self):
        training = {
            "mode": "observed_receipt",
            "history_sha256": "a" * 64,
            "signal_cutoff_minutes_after_close": 0,
        }
        with self.assertRaisesRegex(ValueError, "must match training mode"):
            _require_matching_feature_availability(
                training,
                {"mode": "reconstructed_snapshot", "signal_cutoff_minutes_after_close": 0},
            )
        with self.assertRaisesRegex(ValueError, "must match training mode"):
            _require_matching_feature_availability(
                training,
                {
                    "mode": "observed_receipt",
                    "history_sha256": "b" * 64,
                    "signal_cutoff_minutes_after_close": 1,
                },
            )

    def test_observed_holdout_uses_manifest_bound_receipts_and_cutoff(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2025, 12, 31))[:400]

        def write_fixture(
            root: Path,
            fixture_sessions: list[date],
            *,
            history: bool,
            correction_delta: timedelta | None = None,
        ) -> bytes:
            root.mkdir(parents=True, exist_ok=True)
            receipt_cutoffs = _xnys_close_cutoffs(set(fixture_sessions), minutes_after_close=60)
            bars = tuple(
                replace(
                    bar,
                    provider="Tiingo",
                    license="licensed test fixture",
                    data_origin="provider_api",
                    corporate_actions_status="verified",
                    retrieved_at=receipt_cutoffs[bar.session] - timedelta(minutes=30),
                )
                for bar in synthetic_daily_bars(("AAA", "SPY"), fixture_sessions, seed=912)
            )
            observations = list(bars)
            if correction_delta is not None:
                corrected_session = sessions[370]
                corrected = next(
                    bar for bar in bars if bar.symbol == "AAA" and bar.session == corrected_session
                )
                corrected_close = corrected.close * 4
                corrected = replace(
                    corrected,
                    high=corrected_close,
                    close=corrected_close,
                    adjusted_high=corrected_close,
                    adjusted_close=corrected_close,
                    retrieved_at=receipt_cutoffs[corrected_session] + correction_delta,
                )
                bars = tuple(
                    corrected if bar.symbol == "AAA" and bar.session == corrected_session else bar
                    for bar in bars
                )
                observations.append(corrected)
            pl.DataFrame(
                [
                    {
                        name: value
                        for name, value in asdict(bar).items()
                        if name
                        not in {
                            "corporate_action_events",
                            "synthetic_provenance_json",
                            "retrieved_at",
                        }
                    }
                    for bar in bars
                ]
            ).write_parquet(root / "bars.parquet")
            pl.DataFrame(
                {"session": fixture_sessions, "symbols": [["AAA"] for _ in fixture_sessions]},
                schema={"session": pl.Date, "symbols": pl.List(pl.String)},
            ).write_parquet(root / "eligibility.parquet")
            if history:
                write_observation_history(
                    root,
                    [
                        {
                            "symbol": bar.symbol,
                            "session": bar.session,
                            "received_at": bar.retrieved_at,
                            "content_sha256": _bar_content_sha256(bar),
                            "bar": bar,
                        }
                        for bar in observations
                    ],
                )
            return make_training_dataset_manifest(
                root,
                provider="Tiingo",
                provider_plan="eligible test plan",
                eligibility_source="point-in-time fixture membership",
                terms_url="https://app.tiingo.com/tos/",
                reviewed_on=date.today(),
                source_retention_allowed=True,
                derived_artifacts_allowed=True,
                cloud_processing_allowed=True,
                personal_research_allowed=True,
                local_visualization_allowed=True,
                redistribution_allowed=True,
            )

        with (
            tempfile.TemporaryDirectory() as training_dir,
            tempfile.TemporaryDirectory() as holdout_dir,
            tempfile.TemporaryDirectory() as historyless_holdout_dir,
            tempfile.TemporaryDirectory() as late_revision_dir,
            tempfile.TemporaryDirectory() as early_revision_dir,
        ):
            training_root = Path(training_dir)
            training_manifest = write_fixture(training_root, sessions[:337], history=True)
            job_object = json.loads(_job(training_manifest, sessions))
            job_object["dataset"].update(
                {
                    "provider": "tiingo",
                    "retrieval": TIINGO_RETRIEVAL,
                    "signal_cutoff_minutes_after_close": 60,
                }
            )
            job_object["dataset"]["manifest_sha256"] = hashlib.sha256(training_manifest).hexdigest()
            job = make_training_job_bundle(job_object)
            bundle, result = run_training_job(
                job, training_manifest, training_root, source_revision="d" * 40
            )

            holdout_root = Path(holdout_dir)
            holdout_manifest = write_fixture(holdout_root, sessions[120:377], history=True)
            snapshot = make_holdout_snapshot_manifest(
                job, training_manifest, result, bundle, holdout_manifest
            )
            report = json.loads(
                evaluate_frozen_holdout(
                    snapshot,
                    job,
                    training_manifest,
                    result,
                    bundle,
                    holdout_manifest,
                    holdout_root,
                )
            )
            expected_availability = {
                "mode": "observed_receipt",
                "history_sha256": json.loads(holdout_manifest)["files"][
                    "observation_history.parquet"
                ],
                "signal_cutoff_minutes_after_close": 60,
            }
            self.assertEqual(report["feature_availability"], expected_availability)
            self.assertEqual(report["signal_rows"], 33)
            snapshot_payload = json.loads(snapshot)
            self.assertEqual(snapshot_payload["feature_availability"], expected_availability)

            # A late close correction must be invisible to the as-of feature view;
            # moving the same unchanged-open correction before cutoff is the control.
            corrected_reports = []
            for correction_root, correction_delta in (
                (late_revision_dir, timedelta(minutes=1)),
                (early_revision_dir, -timedelta(minutes=1)),
            ):
                corrected_root = Path(correction_root)
                corrected_manifest = write_fixture(
                    corrected_root,
                    sessions[120:377],
                    history=True,
                    correction_delta=correction_delta,
                )
                corrected_snapshot = make_holdout_snapshot_manifest(
                    job, training_manifest, result, bundle, corrected_manifest
                )
                corrected_reports.append(
                    json.loads(
                        evaluate_frozen_holdout(
                            corrected_snapshot,
                            job,
                            training_manifest,
                            result,
                            bundle,
                            corrected_manifest,
                            corrected_root,
                        )
                    )
                )
            self.assertEqual(
                corrected_reports[0]["forecast_metrics"], report["forecast_metrics"]
            )
            self.assertNotEqual(
                corrected_reports[1]["forecast_metrics"], report["forecast_metrics"]
            )

            historyless_manifest = write_fixture(
                Path(historyless_holdout_dir), sessions[120:377], history=False
            )
            with self.assertRaisesRegex(ValueError, "must match training mode"):
                make_holdout_snapshot_manifest(
                    job, training_manifest, result, bundle, historyless_manifest
                )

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
            self.assertEqual(payload["format"], "quantlab-frozen-holdout-report-v2")
            self.assertEqual(
                payload["feature_availability"],
                {"mode": "synthetic", "signal_cutoff_minutes_after_close": 0},
            )
            self.assertEqual(
                payload["eligibility_availability"],
                {"mode": "synthetic", "basis": "synthetic_generated_eligibility"},
            )
            snapshot_payload = json.loads(snapshot)
            self.assertEqual(snapshot_payload["format"], "quantlab-frozen-holdout-snapshot-v2")
            self.assertEqual(
                snapshot_payload["feature_availability"], payload["feature_availability"]
            )
            self.assertEqual(
                snapshot_payload["eligibility_availability"], payload["eligibility_availability"]
            )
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

            for field, forged in (
                (
                    "feature_availability",
                    {"mode": "reconstructed_snapshot", "signal_cutoff_minutes_after_close": 0},
                ),
                (
                    "feature_availability",
                    {"mode": "synthetic", "signal_cutoff_minutes_after_close": False},
                ),
                (
                    "eligibility_availability",
                    {"mode": "reconstructed_snapshot", "basis": "forged"},
                ),
            ):
                tampered_result = json.loads(result)
                tampered_result[field] = forged
                tampered_bytes = (
                    json.dumps(tampered_result, sort_keys=True, separators=(",", ":")) + "\n"
                ).encode()
                with (
                    self.subTest(field=field),
                    self.assertRaisesRegex(ValueError, "training result does not bind"),
                ):
                    make_holdout_snapshot_manifest(
                        job, training_manifest, tampered_bytes, bundle, holdout_manifest
                    )

            # A pre-provenance v1 result remains readable only with its v1 job
            # declaration; current v3 declarations require both provenance objects.
            legacy_job = json.loads(job)
            legacy_job["dataset"].pop("signal_cutoff_minutes_after_close", None)
            legacy_job["output_schema"] = {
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
            }
            legacy_job_bytes = (
                json.dumps(legacy_job, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            legacy_job_normalized = load_training_job_bundle(legacy_job_bytes)
            legacy_result = json.loads(result)
            legacy_result.pop("feature_availability")
            legacy_result.pop("eligibility_availability")
            legacy_result_bytes = (
                json.dumps(legacy_result, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            legacy_metadata = {
                "training_job": legacy_job_normalized,
                "training_job_sha256": hashlib.sha256(legacy_job_bytes).hexdigest(),
                "model_type": legacy_result["model_type"],
                "validation_mse": legacy_result["validation_mse"],
                "source_revision": "c" * 40,
            }
            with patch(
                "quantlab_core.holdout_evaluation.load_model_bundle",
                return_value=(None, legacy_metadata),
            ):
                validated = _validate_artifacts(
                    legacy_job_bytes,
                    training_manifest,
                    legacy_result_bytes,
                    bundle,
                    holdout_manifest,
                )
                normalized_result_validated = _validate_artifacts(
                    legacy_job_bytes,
                    training_manifest,
                    result,
                    bundle,
                    holdout_manifest,
                )
                forged_normalized_result = json.loads(result)
                forged_normalized_result["feature_availability"]["mode"] = "reconstructed_snapshot"
                forged_normalized_result_bytes = (
                    json.dumps(forged_normalized_result, sort_keys=True, separators=(",", ":"))
                    + "\n"
                ).encode()
                with self.assertRaisesRegex(ValueError, "training result does not bind"):
                    _validate_artifacts(
                        legacy_job_bytes,
                        training_manifest,
                        forged_normalized_result_bytes,
                        bundle,
                        holdout_manifest,
                    )
            self.assertEqual(validated[0], legacy_job_normalized)
            self.assertEqual(normalized_result_validated[0], legacy_job_normalized)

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
        job_bytes = (
            json.dumps(
                {
                    "output_schema": {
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
                        ]
                    }
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode()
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
