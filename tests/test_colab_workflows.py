import hashlib
import importlib.util
import json
import subprocess
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from quantlab_core import (
    FEATURE_COLUMNS,
    LedgerEntry,
    OptimizerDiagnostics,
    RebalanceEvent,
    SimulatedOrderFill,
    average_daily_dollar_volume,
    make_synthetic_training_dataset_manifest,
    make_training_job_bundle,
    next_xnys_session,
    run_training_job,
    synthetic_daily_bars,
    xnys_sessions,
)
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL

SPEC = importlib.util.spec_from_file_location(
    "colab_workflows", Path(__file__).resolve().parents[1] / "scripts" / "colab_workflows.py"
)
WORKFLOWS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKFLOWS)


def _optimizer_fill_entry(quantity):
    fill = SimulatedOrderFill(
        "test-fill",
        "QL001",
        date(2024, 1, 8),
        "buy",
        1.0,
        quantity,
        1.0 - quantity,
        None if quantity == 0 else 10.0,
    )
    return LedgerEntry(fill, 0.0, 0.0)


def _v2_provider_rights_review(**updates):
    review = {
        "rights_review_version": 2,
        "provider_plan": "reviewed provider plan",
        "terms_url": "https://example.com/terms",
        "reviewed_on": "2026-01-01",
        "personal_research_allowed": True,
        "source_retention_allowed": True,
        "derived_artifacts_allowed": True,
        "cloud_processing_allowed": True,
        "local_visualization_allowed": False,
        "redistribution_allowed": False,
    }
    review.update(updates)
    return review


class ColabWorkflowValidationTests(unittest.TestCase):
    def test_validate_training_rejects_manifest_not_bound_to_job(self):
        job = {"dataset": {"provider": "synthetic", "manifest_sha256": "0" * 64}}
        with patch.object(WORKFLOWS, "_inputs", return_value=(b"job", b"{}", job)):
            with self.assertRaisesRegex(
                ValueError, "dataset manifest does not match the training job"
            ):
                WORKFLOWS.validate_training(WORKFLOWS.argparse.Namespace())

    def test_validate_training_rejects_unapproved_provider_rights(self):
        manifest = json.dumps(
            {"license_review": _v2_provider_rights_review(cloud_processing_allowed=False)}
        ).encode()
        job = {
            "dataset": {
                "provider": "tiingo",
                "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            }
        }
        with (
            patch.object(WORKFLOWS, "_inputs", return_value=(b"job", manifest, job)),
            patch.object(WORKFLOWS, "_load_dataset_manifest") as validate_manifest,
        ):
            with self.assertRaisesRegex(
                ValueError, "Colab training requires rights_review_version=2"
            ):
                WORKFLOWS.validate_training(WORKFLOWS.argparse.Namespace())
        validate_manifest.assert_called_once_with(manifest, job, allow_synthetic=True)

    def test_source_revision_requires_matching_clean_checkout(self):
        revision = "a" * 40

        def result(command, stdout):
            return subprocess.CompletedProcess(command, 0, stdout, "")

        with patch.object(
            WORKFLOWS.subprocess,
            "run",
            side_effect=[
                result(["git", "rev-parse", "HEAD"], revision),
                result(["git", "status", "--porcelain"], ""),
            ],
        ):
            self.assertEqual(WORKFLOWS._require_clean_source_revision(revision), revision)

        with patch.object(
            WORKFLOWS.subprocess,
            "run",
            return_value=result(["git", "rev-parse", "HEAD"], "b" * 40),
        ):
            with self.assertRaisesRegex(ValueError, "does not match the checked-out HEAD"):
                WORKFLOWS._require_clean_source_revision(revision)

        with patch.object(
            WORKFLOWS.subprocess,
            "run",
            side_effect=[
                result(["git", "rev-parse", "HEAD"], revision),
                result(["git", "status", "--porcelain"], " M scripts/file.py"),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "tracked or untracked changes"):
                WORKFLOWS._require_clean_source_revision(revision)

    def test_training_and_search_check_source_before_loading_inputs(self):
        revision = "a" * 40
        for workflow in (WORKFLOWS.train, WORKFLOWS.search):
            with self.subTest(workflow=workflow.__name__):
                with (
                    patch.object(
                        WORKFLOWS,
                        "_require_clean_source_revision",
                        side_effect=ValueError("stale checkout"),
                    ) as check_revision,
                    patch.object(WORKFLOWS, "_inputs") as load_inputs,
                ):
                    with self.assertRaisesRegex(ValueError, "stale checkout"):
                        workflow(WORKFLOWS.argparse.Namespace(source_revision=revision))
                check_revision.assert_called_once_with(revision)
                load_inputs.assert_not_called()

    def test_training_and_search_require_explicit_v2_colab_rights_before_work(self):
        revision = "c" * 40
        job = {"dataset": {"provider": "tiingo"}}
        valid_manifest = json.dumps(
            {"license_review": _v2_provider_rights_review()}
        ).encode()
        WORKFLOWS._require_colab_rights_review(job, valid_manifest, "training")

        legacy = {
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
        }
        invalid_reviews = [(legacy, "missing v2 marker")]
        invalid_reviews.append(
            (_v2_provider_rights_review(rights_review_version=True), "non-integer version")
        )
        invalid_reviews.append(
            (_v2_provider_rights_review(rights_review_version=1), "legacy version marker")
        )
        for field in WORKFLOWS._COLAB_REQUIRED_RIGHTS_REVIEW_FIELDS:
            invalid_reviews.extend(
                (
                    (_v2_provider_rights_review(**{field: False}), f"{field} false"),
                    (_v2_provider_rights_review(**{field: 1}), f"{field} non-boolean"),
                )
            )
        for field in ("local_visualization_allowed", "redistribution_allowed"):
            invalid_reviews.append(
                (_v2_provider_rights_review(**{field: 1}), f"{field} non-boolean")
            )
        WORKFLOWS._require_colab_rights_review(
            job,
            json.dumps(
                {"license_review": _v2_provider_rights_review(
                    local_visualization_allowed=False, redistribution_allowed=False
                )}
            ).encode(),
            "search",
        )
        for review, reason in invalid_reviews:
            with self.subTest(reason=reason):
                manifest_bytes = json.dumps({"license_review": review}).encode()
                with self.assertRaisesRegex(ValueError, "rights_review_version=2"):
                    WORKFLOWS._require_colab_rights_review(job, manifest_bytes, "training")

        synthetic_job = {"dataset": {"provider": "synthetic"}}
        WORKFLOWS._require_colab_rights_review(synthetic_job, b"{}", "training")
        WORKFLOWS._require_colab_rights_review(synthetic_job, b"{}", "search")

        legacy_manifest = json.dumps({"license_review": legacy}).encode()
        args = WORKFLOWS.argparse.Namespace(
            source_revision=revision,
            output_root=Path("/tmp/colab-workflow-test-output"),
            run_directory=Path("/tmp/colab-workflow-missing-run"),
        )
        for workflow, operation_name in (
            (WORKFLOWS.train, "run_training_job"),
            (WORKFLOWS.search, "run_hyperparameter_search"),
        ):
            with self.subTest(workflow=workflow.__name__):
                with (
                    patch.object(
                        WORKFLOWS, "_require_clean_source_revision", return_value=revision
                    ),
                    patch.object(WORKFLOWS, "_inputs", return_value=(b"job", legacy_manifest, job)),
                    patch.object(WORKFLOWS, operation_name) as operation,
                ):
                    with self.assertRaisesRegex(ValueError, "rights_review_version=2"):
                        workflow(args)
                operation.assert_not_called()

    def test_synthetic_backtest_rejects_unpinned_or_dirty_source_before_generation(self):
        revision = "a" * 40

        def result(command, stdout):
            return subprocess.CompletedProcess(command, 0, stdout, "")

        scenarios = (
            (
                [result(["git", "rev-parse", "HEAD"], "b" * 40)],
                "does not match the checked-out HEAD",
            ),
            (
                [
                    result(["git", "rev-parse", "HEAD"], revision),
                    result(["git", "status", "--porcelain"], " M scripts/file.py"),
                ],
                "tracked or untracked changes",
            ),
        )
        for git_results, message in scenarios:
            with self.subTest(message=message):
                with (
                    patch.object(WORKFLOWS.subprocess, "run", side_effect=git_results),
                    patch.object(WORKFLOWS, "synthetic_daily_bars") as generate_bars,
                ):
                    with self.assertRaisesRegex(ValueError, message):
                        WORKFLOWS.synthetic_backtest(
                            WORKFLOWS.argparse.Namespace(
                                source_revision=revision,
                                output=Path("synthetic-backtest.json"),
                            )
                        )
                    generate_bars.assert_not_called()

    def test_indexed_synthetic_liquidity_window_matches_full_history(self):
        signal = date(2024, 3, 28)
        sessions = xnys_sessions(date(2023, 1, 3), signal)
        bars = synthetic_daily_bars(("AAA", "BBB", "CCC"), sessions, seed=42)
        symbols = ("AAA", "CCC")
        bars_by_key = {(bar.symbol, bar.session): bar for bar in bars}

        expected = average_daily_dollar_volume(bars, symbols, signal)
        window = WORKFLOWS._synthetic_liquidity_window(bars_by_key, symbols, signal)
        self.assertEqual(len(window), len(symbols) * 20)
        self.assertEqual(average_daily_dollar_volume(window, symbols, signal), expected)

        missing_index = {
            key: bar for key, bar in bars_by_key.items() if key != ("AAA", signal)
        }
        missing_window = WORKFLOWS._synthetic_liquidity_window(
            missing_index, symbols, signal
        )
        with self.assertRaisesRegex(
            ValueError, "missing bars for signal-date liquidity estimates"
        ):
            average_daily_dollar_volume(missing_window, symbols, signal)

    def test_synthetic_optimizer_acceptance_allows_drifted_actual_weights(self):
        signal = date(2024, 1, 5)
        execution = next_xnys_session(signal)
        event = RebalanceEvent(
            signal,
            execution,
            (),
            {"QL001": 0.2, "QL002": 0.2},
            0.6,
            {"QL001": 0.8, "QL002": 0.1},
            0.1,
            OptimizerDiagnostics(-0.01, 0.02, 0.3, 0.001),
        )
        sessions = xnys_sessions(signal, execution)
        result = WORKFLOWS._validate_optimizer_events(
            (event,), 1, (_optimizer_fill_entry(1.0),), sessions
        )
        self.assertEqual(result[:2], (1, 1))

    def test_synthetic_optimizer_acceptance_uses_core_numeric_tolerances(self):
        signal = date(2024, 1, 5)
        execution = next_xnys_session(signal)
        event = RebalanceEvent(
            signal,
            execution,
            (),
            {f"QL00{index}": 0.1800000001 for index in range(1, 6)},
            0.0999999999995,
            {"QL001": 0.9},
            0.1,
            OptimizerDiagnostics(-0.01, 0.02, 0.3, 0.001),
        )
        self.assertEqual(
            WORKFLOWS._validate_optimizer_events(
                (event,), 1, (_optimizer_fill_entry(1.0),), xnys_sessions(signal, execution)
            )[0],
            1,
        )

    def test_synthetic_optimizer_acceptance_rejects_target_cap_violation(self):
        signal = date(2024, 1, 5)
        execution = next_xnys_session(signal)
        event = RebalanceEvent(
            signal,
            execution,
            (),
            {"QL001": 0.21},
            0.79,
            {},
            1.0,
            OptimizerDiagnostics(0.01, 0.02, 0.3, 0.001),
        )
        with self.assertRaisesRegex(ValueError, "allocation or diagnostics"):
            WORKFLOWS._validate_optimizer_events(
                (event,), 1, (_optimizer_fill_entry(1.0),), xnys_sessions(signal, execution)
            )

    def test_synthetic_optimizer_acceptance_rejects_missing_diagnostics(self):
        signal = date(2024, 1, 5)
        execution = next_xnys_session(signal)
        event = RebalanceEvent(signal, execution, (), {"QL001": 0.2}, 0.8, {}, 1.0)
        with self.assertRaisesRegex(ValueError, "missing diagnostics"):
            WORKFLOWS._validate_optimizer_events(
                (event,), 1, (_optimizer_fill_entry(1.0),), xnys_sessions(signal, execution)
            )

    def test_synthetic_optimizer_acceptance_rejects_invalid_actual_cash(self):
        signal = date(2024, 1, 5)
        execution = next_xnys_session(signal)
        event = RebalanceEvent(
            signal,
            execution,
            (),
            {"QL001": 0.2},
            0.8,
            {"QL001": 0.9},
            -0.1,
            OptimizerDiagnostics(-0.01, 0.02, 0.3, 0.001),
        )
        with self.assertRaisesRegex(ValueError, "allocation or diagnostics"):
            WORKFLOWS._validate_optimizer_events(
                (event,), 1, (_optimizer_fill_entry(1.0),), xnys_sessions(signal, execution)
            )

    def test_synthetic_optimizer_acceptance_requires_calls_and_fills(self):
        with self.assertRaisesRegex(ValueError, "no optimizer calls or fills"):
            WORKFLOWS._validate_optimizer_events((), 0, (), ())

    def test_synthetic_optimizer_acceptance_rejects_zero_quantity_fill(self):
        signal = date(2024, 1, 5)
        execution = next_xnys_session(signal)
        event = RebalanceEvent(
            signal,
            execution,
            (),
            {"QL001": 0.2},
            0.8,
            {},
            1.0,
            OptimizerDiagnostics(-0.01, 0.02, 0.3, 0.001),
        )
        with self.assertRaisesRegex(ValueError, "no optimizer calls or fills"):
            WORKFLOWS._validate_optimizer_events(
                (event,), 1, (_optimizer_fill_entry(0.0),), xnys_sessions(signal, execution)
            )

    def test_synthetic_comparison_schema_is_separate_from_provider_review(self):
        manifest = {
            "format": "quantlab-synthetic-training-dataset-v1",
            "provider": "synthetic",
            "files": {"bars.parquet": "b" * 64},
            "availability": WORKFLOWS._SYNTHETIC_AVAILABILITY,
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        bundle, revision = b"model bytes", "a" * 40
        job = {
            "job_id": "run-1",
            "dataset": {
                "provider": "synthetic",
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            },
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {"required": [
                "job_id", "model_type", "settings", "train_rows", "validation_rows",
                "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256",
                "input_files_sha256",
            ]},
        }
        result = {
            "job_id": "run-1", "model_type": "ridge", "settings": job["model"],
            "train_rows": 10, "validation_rows": 5,
            "validation_mse": 0.25, "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
            "availability": manifest["availability"],
        }
        comparison = {
            "format": "quantlab-model-comparison-synthetic-v1",
            "data_status": "synthetic_only_not_market_evidence",
            "job_id": "run-1",
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "report": {"verification_status": "unverified"},
            "availability": manifest["availability"],
        }
        metadata = {
            "training_job": job,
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
        real_run = subprocess.run

        def clean_worktree(command, *args, **kwargs):
            if command == ["git", "status", "--porcelain"]:
                return subprocess.CompletedProcess(command, 0, "", "")
            return real_run(command, *args, **kwargs)

        def run_synthetic(args):
            with patch.object(WORKFLOWS.subprocess, "run", side_effect=clean_worktree):
                return WORKFLOWS.synthetic_model_comparison(args)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "synthetic-run"
            result = run_synthetic(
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
                imported_bundle, imported_manifest, imported_result, imported_comparison = (
                    targeted.load_synthetic_model_comparison(output, revision)
                )
            self.assertEqual(imported_bundle, model_bytes)
            self.assertEqual(imported_result, (output / "training-result.json").read_bytes())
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
                run_synthetic(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=output, source_revision=revision
                    )
                )
            with self.assertRaisesRegex(ValueError, "full Git SHA"):
                run_synthetic(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=Path(temporary) / "bad", source_revision="bad"
                    )
                )
            mismatch = ("0" if revision != "0" * len(revision) else "1") * len(revision)
            with self.assertRaisesRegex(ValueError, "does not match the checked-out HEAD"):
                run_synthetic(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=Path(temporary) / "wrong-sha", source_revision=mismatch
                    )
                )
            for invalid_path in (
                Path("relative-output"),
                Path(temporary) / "bad name",
            ):
                with self.assertRaisesRegex(ValueError, "output directory"):
                    run_synthetic(
                        WORKFLOWS.argparse.Namespace(
                            output_directory=invalid_path, source_revision=revision
                        )
                    )
            with self.assertRaisesRegex(ValueError, "outside the source checkout"):
                run_synthetic(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=WORKFLOWS.ROOT / "artifacts" / "inside-checkout",
                        source_revision=revision,
                    )
                )
            symlink_parent = Path(temporary) / "linked-parent"
            symlink_parent.symlink_to(temporary)
            with self.assertRaisesRegex(ValueError, "non-symlink directory"):
                run_synthetic(
                    WORKFLOWS.argparse.Namespace(
                        output_directory=symlink_parent / "run", source_revision=revision
                    )
                )

    def test_synthetic_model_comparison_manifest_covers_declared_development_end(self):
        revision = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "synthetic-run"
            args = WORKFLOWS.argparse.Namespace(
                output_directory=output,
                source_revision=revision,
            )
            with (
                patch.object(
                    WORKFLOWS, "_require_clean_source_revision", return_value=revision
                ),
                patch.object(
                    WORKFLOWS, "run_training_job", return_value=(b"model", b"result")
                ) as train,
                patch.object(
                    WORKFLOWS,
                    "run_walk_forward_comparison",
                    return_value=b"comparison",
                ) as compare,
                patch.object(
                    WORKFLOWS,
                    "_validate_training_outputs",
                    return_value=({}, {}),
                ),
            ):
                WORKFLOWS.synthetic_model_comparison(args)

            manifest = WORKFLOWS._load_json((output / "dataset-manifest.json").read_bytes())
            job = WORKFLOWS.load_training_job_bundle(
                (output / "training-job.json").read_bytes()
            )
            self.assertEqual(
                manifest["generator"]["sessions"][0],
                job["dataset"]["development_start"],
            )
            self.assertEqual(
                manifest["generator"]["sessions"][-1],
                job["dataset"]["development_end"],
            )
            self.assertEqual(manifest["generator"]["seed"], job["seed"])
            self.assertLess(
                date.fromisoformat(manifest["generator"]["sessions"][-1]),
                date.fromisoformat(job["dataset"]["holdout_start"]),
            )
            train.assert_called_once()
            compare.assert_called_once()

    def test_training_output_checks_provenance_and_model_source_revision(self):
        manifest = {
            "files": {"bars.parquet": "b" * 64},
            "provider": "tiingo",
            "license_review": _v2_provider_rights_review(),
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        bundle = b"model bytes"
        revision = "a" * 40
        mse = 0.25
        job = {
            "job_id": "run-1",
            "dataset": {
                "provider": "tiingo",
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            },
            "model": {"type": "ridge", "alpha": 1.0},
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
            },
        }
        result = {
            "job_id": "run-1",
            "model_type": "ridge",
            "settings": job["model"],
            "train_rows": 1,
            "validation_rows": 2**31 - 1,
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
            "training_job": job,
            "validation_mse": mse,
            "source_revision": revision,
        }
        with patch.object(WORKFLOWS, "load_model_bundle", return_value=(None, model_metadata)):
            validated_result, validated_comparison = WORKFLOWS._validate_training_outputs(
                manifest_bytes,
                job,
                bundle,
                json.dumps(result, sort_keys=True).encode(),
                json.dumps(comparison).encode(),
                revision,
            )
            self.assertEqual(validated_result, result)
            self.assertEqual(validated_comparison, comparison)
            legacy_result = {**result, "availability": WORKFLOWS._LEGACY_UNKNOWN_AVAILABILITY}
            legacy_comparison = {
                **comparison,
                "availability": WORKFLOWS._LEGACY_UNKNOWN_AVAILABILITY,
            }
            self.assertEqual(
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    job,
                    bundle,
                    json.dumps(legacy_result).encode(),
                    json.dumps(legacy_comparison).encode(),
                    revision,
                ),
                (legacy_result, legacy_comparison),
            )
            for alpha in (True, 1):
                settings = {**job["model"], "alpha": alpha}
                with (
                    self.subTest(alpha=alpha),
                    self.assertRaisesRegex(ValueError, "training result failed provenance"),
                ):
                    WORKFLOWS._validate_training_outputs(
                        manifest_bytes,
                        job,
                        bundle,
                        json.dumps({**result, "settings": settings}).encode(),
                        json.dumps(comparison).encode(),
                        revision,
                    )
            for field in ("train_rows", "validation_rows"):
                for invalid_count in (0, True, 1.5, "1", 2**31):
                    with (
                        self.subTest(field=field, count=invalid_count),
                        self.assertRaisesRegex(ValueError, field),
                    ):
                        WORKFLOWS._validate_training_outputs(
                            manifest_bytes,
                            job,
                            bundle,
                            json.dumps({**result, field: invalid_count}).encode(),
                            json.dumps(comparison).encode(),
                            revision,
                        )
            malformed_comparison = {
                **comparison,
                "license_review": _v2_provider_rights_review(derived_artifacts_allowed=1),
            }
            with self.assertRaisesRegex(ValueError, "model comparison"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    job,
                    bundle,
                    json.dumps(result).encode(),
                    json.dumps(malformed_comparison).encode(),
                    revision,
                )
            duplicate_result_json = json.dumps(result).encode().replace(
                b'"job_id": "run-1"', b'"job_id": "ignored", "job_id": "run-1"', 1
            )
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    job,
                    bundle,
                    duplicate_result_json,
                    json.dumps(comparison).encode(),
                    revision,
                )
            duplicate_manifest_bytes = manifest_bytes.replace(
                b'"provider": "tiingo"', b'"provider": "tiingo", "provider": "tiingo"', 1
            )
            self.assertNotEqual(duplicate_manifest_bytes, manifest_bytes)
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                WORKFLOWS._validate_training_outputs(
                    duplicate_manifest_bytes,
                    job,
                    bundle,
                    json.dumps(result).encode(),
                    json.dumps(comparison).encode(),
                    revision,
                )
            nonstandard_comparison_json = json.dumps(comparison).encode().replace(
                b'"verification_status": "unverified"',
                b'"extra_metric": NaN, "verification_status": "unverified"',
                1,
            )
            self.assertNotEqual(nonstandard_comparison_json, json.dumps(comparison).encode())
            with self.assertRaisesRegex(ValueError, "invalid JSON constant: NaN"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    job,
                    bundle,
                    json.dumps(result).encode(),
                    nonstandard_comparison_json,
                    revision,
                )
            for job_changes in (
                {"seed": 99},
                {"model": {**job["model"], "alpha": 1}},
            ):
                model_metadata["training_job"] = {**job, **job_changes}
                with (
                    self.subTest(changes=job_changes),
                    self.assertRaisesRegex(ValueError, "model metadata"),
                ):
                    WORKFLOWS._validate_training_outputs(
                        manifest_bytes,
                        job,
                        bundle,
                        json.dumps(result).encode(),
                        json.dumps(comparison).encode(),
                        revision,
                    )
            model_metadata["training_job"] = job
            mismatched_provider_job = {
                **job,
                "dataset": {**job["dataset"], "provider": "alpaca"},
            }
            with self.assertRaisesRegex(ValueError, "training result failed provenance"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    mismatched_provider_job,
                    bundle,
                    json.dumps(result).encode(),
                    json.dumps(comparison).encode(),
                    revision,
                )
            mismatched_job = {
                **job,
                "dataset": {**job["dataset"], "manifest_sha256": "0" * 64},
            }
            with self.assertRaisesRegex(ValueError, "training result failed provenance"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    mismatched_job,
                    bundle,
                    json.dumps(result).encode(),
                    json.dumps(comparison).encode(),
                    revision,
                )
            with self.assertRaisesRegex(ValueError, "model metadata"):
                WORKFLOWS._validate_training_outputs(
                    manifest_bytes,
                    job,
                    bundle,
                    json.dumps(result).encode(),
                    json.dumps(comparison).encode(),
                    "c" * 40,
                )

    def test_training_outputs_require_declared_availability(self):
        availability = {
            "status": "reconstructed_assumption",
            "basis": "caller_supplied_assumption",
            "assumption": "caller asserts bars were available at each signal close",
        }
        manifest = {
            "files": {"bars.parquet": "b" * 64},
            "provider": "tiingo",
            "availability": availability,
            "license_review": _v2_provider_rights_review(),
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        bundle = b"model bytes"
        revision = "a" * 40
        job = {
            "job_id": "run-1",
            "dataset": {
                "provider": "tiingo",
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            },
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {"required": [
                "job_id", "model_type", "settings", "train_rows", "validation_rows",
                "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256",
                "input_files_sha256",
            ]},
        }
        result = {
            "job_id": "run-1", "model_type": "ridge", "settings": job["model"],
            "train_rows": 10, "validation_rows": 5, "validation_mse": 0.25,
            "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"], "availability": availability,
        }
        comparison = {
            "format": "quantlab-model-comparison-v2", "job_id": "run-1",
            "dataset_manifest_sha256": result["dataset_manifest_sha256"],
            "input_files_sha256": manifest["files"],
            "license_review": manifest["license_review"],
            "report": {"verification_status": "unverified"},
            "availability": availability,
        }
        metadata = {
            "training_job": job, "validation_mse": result["validation_mse"],
            "source_revision": revision,
        }

        def validate(result_payload=result, comparison_payload=comparison):
            return WORKFLOWS._validate_training_outputs(
                manifest_bytes,
                job,
                bundle,
                json.dumps(result_payload).encode(),
                json.dumps(comparison_payload).encode(),
                revision,
            )

        with patch.object(WORKFLOWS, "load_model_bundle", return_value=(None, metadata)):
            self.assertEqual(validate(), (result, comparison))
            result_without_availability = {
                key: value for key, value in result.items() if key != "availability"
            }
            comparison_without_availability = {
                key: value for key, value in comparison.items() if key != "availability"
            }
            with self.assertRaisesRegex(ValueError, "output schema/job"):
                validate(result_without_availability, comparison_without_availability)
            malformed = (
                {"status": "unknown", "basis": "provider_publication_unverified"},
                {**availability, "basis": "wrong_basis"},
                {**availability, "assumption": ""},
                {**availability, "assumption": "different assumption"},
            )
            for output_name in ("result", "comparison"):
                for declaration in malformed:
                    with (
                        self.subTest(output=output_name, declaration=declaration),
                        self.assertRaisesRegex(ValueError, "availability"),
                    ):
                        candidate_result = dict(result)
                        candidate_comparison = dict(comparison)
                        if output_name == "result":
                            candidate_result["availability"] = declaration
                        else:
                            candidate_comparison["availability"] = declaration
                        validate(candidate_result, candidate_comparison)

    def test_synthetic_training_output_archive_is_reproducible_and_binds_inputs(self):
        revision = "a" * 40
        job = {"job_id": "synthetic-run-1", "dataset": {"provider": "synthetic"}}
        bars = b"synthetic bars"
        eligibility = b"synthetic eligibility"
        manifest = {
            "provider": "synthetic",
            "files": {
                "bars.parquet": hashlib.sha256(bars).hexdigest(),
                "eligibility.parquet": hashlib.sha256(eligibility).hexdigest(),
            },
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            data = root / "dataset"
            data.mkdir()
            (data / "bars.parquet").write_bytes(bars)
            (data / "eligibility.parquet").write_bytes(eligibility)
            for name, content in {
                "model.qmodel": b"model",
                "training-result.json": b"result",
                "model-comparison.json": b"comparison",
                "dataset-manifest.json": manifest_bytes,
                "training-job.json": b"job bundle",
                "source-revision.txt": (revision + "\n").encode(),
            }.items():
                (output / name).write_bytes(content)

            with (
                patch.object(WORKFLOWS, "load_training_job_bundle", return_value=job),
                patch.object(WORKFLOWS, "_validate_training_outputs"),
            ):
                first = WORKFLOWS._create_training_output_archive(
                    output, root / "first.zip", revision, data_directory=data
                )
                second = WORKFLOWS._create_training_output_archive(
                    output, root / "second.zip", revision, data_directory=data
                )
                first_bytes = Path(first["archive_path"]).read_bytes()
                self.assertEqual(first_bytes, Path(second["archive_path"]).read_bytes())
                with zipfile.ZipFile(first["archive_path"]) as archive:
                    self.assertIn("dataset/bars.parquet", archive.namelist())
                    receipt = json.loads(archive.read("SHA256SUMS.json"))
                    self.assertEqual(receipt["source_sha"], revision)
                    self.assertTrue(receipt["data_included"])
                    self.assertEqual(
                        receipt["files"]["dataset/bars.parquet"],
                        hashlib.sha256(bars).hexdigest(),
                    )
                self.assertEqual(
                    first["archive_sha256"], hashlib.sha256(first_bytes).hexdigest()
                )

                (data / "bars.parquet").write_bytes(b"changed bars")
                with self.assertRaisesRegex(ValueError, "does not match its manifest"):
                    WORKFLOWS._create_training_output_archive(
                        output, root / "tampered.zip", revision, data_directory=data
                    )
                self.assertFalse((root / "tampered.zip").exists())

    def test_training_output_archive_rejects_output_inside_source_checkout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkout = root / "checkout"
            output = checkout / "output"
            output.mkdir(parents=True)
            with patch.object(WORKFLOWS, "ROOT", checkout):
                with self.assertRaisesRegex(ValueError, "outside the source checkout"):
                    WORKFLOWS._create_training_output_archive(
                        output, root / "archive.zip", "a" * 40
                    )
            self.assertFalse((root / "archive.zip").exists())

    def test_training_output_archive_does_not_include_provider_input_data(self):
        revision = "b" * 40
        job = {"job_id": "provider-run-1", "dataset": {"provider": "tiingo"}}
        manifest = {
            "provider": "Tiingo",
            "files": {"bars.parquet": hashlib.sha256(b"provider bars").hexdigest()},
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            data = root / "dataset"
            data.mkdir()
            (data / "bars.parquet").write_bytes(b"provider bars")
            for name, content in {
                "model.qmodel": b"model",
                "training-result.json": b"result",
                "model-comparison.json": b"comparison",
                "dataset-manifest.json": manifest_bytes,
                "training-job.json": b"job bundle",
                "source-revision.txt": (revision + "\n").encode(),
            }.items():
                (output / name).write_bytes(content)

            with (
                patch.object(WORKFLOWS, "load_training_job_bundle", return_value=job),
                patch.object(WORKFLOWS, "_validate_training_outputs"),
                patch.object(WORKFLOWS, "_require_colab_rights_review"),
                self.assertRaisesRegex(ValueError, "provider input data is not included"),
            ):
                WORKFLOWS._create_training_output_archive(
                    output, root / "provider.zip", revision, data_directory=data
                )
            self.assertFalse((root / "provider.zip").exists())

    def test_legacy_provider_comparison_remains_readable_without_inferred_scopes(self):
        legacy_review = {
            "provider_plan": "legacy provider plan",
            "terms_url": "https://example.com/terms",
            "reviewed_on": "2026-01-01",
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
        }
        manifest = {
            "files": {"bars.parquet": "b" * 64},
            "provider": "tiingo",
            "license_review": legacy_review,
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        bundle = b"legacy model bytes"
        revision = "a" * 40
        job = {
            "job_id": "legacy-run",
            "dataset": {"provider": "tiingo", "manifest_sha256": manifest_hash},
            "model": {"type": "ridge", "alpha": 1.0},
            "output_schema": {
                "required": [
                    "job_id", "model_type", "settings", "train_rows", "validation_rows",
                    "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256",
                    "input_files_sha256",
                ]
            },
        }
        result = {
            "job_id": job["job_id"],
            "model_type": "ridge",
            "settings": job["model"],
            "train_rows": 10,
            "validation_rows": 5,
            "validation_mse": 0.25,
            "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
            "dataset_manifest_sha256": manifest_hash,
            "input_files_sha256": manifest["files"],
        }
        comparison = {
            "format": "quantlab-model-comparison-v2",
            "job_id": job["job_id"],
            "dataset_manifest_sha256": manifest_hash,
            "input_files_sha256": manifest["files"],
            "license_review": legacy_review,
            "report": {"verification_status": "unverified"},
        }
        metadata = {
            "training_job": job,
            "validation_mse": result["validation_mse"],
            "source_revision": revision,
        }
        with patch.object(WORKFLOWS, "load_model_bundle", return_value=(None, metadata)):
            _, validated_comparison = WORKFLOWS._validate_training_outputs(
                manifest_bytes,
                job,
                bundle,
                json.dumps(result).encode(),
                json.dumps(comparison).encode(),
                revision,
            )

        self.assertEqual(validated_comparison["license_review"], legacy_review)
        self.assertNotIn("rights_review_version", validated_comparison["license_review"])
        self.assertNotIn("personal_research_allowed", validated_comparison["license_review"])

    def test_search_rejects_a_run_directory_with_different_job_or_manifest(self):
        revision = "c" * 40
        job_bundle = b"requested training job"
        dataset_manifest = b"requested dataset manifest"
        job = {
            "job_id": "run-1",
            "seed": 9,
            "model": {"type": "ridge"},
            "dataset": {"provider": "synthetic"},
        }

        with tempfile.TemporaryDirectory() as temporary:
            run_directory = Path(temporary) / "run-1"
            run_directory.mkdir()
            for filename in (
                "model.qmodel",
                "training-result.json",
                "model-comparison.json",
                "dataset-manifest.json",
                "source-revision.txt",
            ):
                (run_directory / filename).write_bytes(b"placeholder")
            (run_directory / "source-revision.txt").write_text(revision + "\n")
            job_path = run_directory / "training-job.json"
            job_path.write_bytes(b"previous training job")
            args = WORKFLOWS.argparse.Namespace(
                source_revision=revision,
                job_bundle=Path(temporary) / "requested-job.json",
                dataset_manifest=Path(temporary) / "requested-manifest.json",
                run_directory=run_directory,
                data_directory=Path(temporary),
                candidates=Path(temporary) / "candidates.json",
            )

            with (
                patch.object(WORKFLOWS, "_require_clean_source_revision", return_value=revision),
                patch.object(
                    WORKFLOWS,
                    "_inputs",
                    return_value=(job_bundle, dataset_manifest, job),
                ),
                patch.object(WORKFLOWS, "run_hyperparameter_search") as search_job,
            ):
                with self.assertRaisesRegex(ValueError, "different training job"):
                    WORKFLOWS.search(args)

                job_path.write_bytes(job_bundle)
                manifest_path = run_directory / "dataset-manifest.json"
                manifest_path.write_bytes(b"previous manifest")
                with self.assertRaisesRegex(ValueError, "different dataset manifest"):
                    WORKFLOWS.search(args)

                manifest_path.write_bytes(dataset_manifest)
                with patch.object(
                    WORKFLOWS,
                    "_validate_training_outputs",
                    side_effect=ValueError("invalid saved result"),
                ) as validate_outputs:
                    with self.assertRaisesRegex(ValueError, "invalid saved result"):
                        WORKFLOWS.search(args)
                validate_outputs.assert_called_once_with(
                    dataset_manifest,
                    job,
                    b"placeholder",
                    b"placeholder",
                    b"placeholder",
                    revision,
                )

            search_job.assert_not_called()

    def test_search_rejects_ambiguous_json_before_compute_or_publication(self):
        revision = "c" * 40
        job_bundle = b"training job"
        manifest = {"provider": "synthetic", "files": {"bars.parquet": "b" * 64}}
        manifest_bytes = json.dumps(manifest).encode()
        job = {
            "job_id": "run-1",
            "seed": 9,
            "model": {"type": "ridge"},
            "dataset": {"provider": "synthetic"},
        }
        report = {
            "format": "quantlab-hyperparameter-search-synthetic-v1",
            "data_status": "synthetic_only_not_market_evidence",
            "job_id": job["job_id"],
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
            "seed": job["seed"],
            "verification_status": "unverified",
            "trials": [{"settings": {"alpha": 0.5}}],
            "best_settings": {"alpha": 0.5},
            "best_validation_mse": 0.25,
        }
        report_bytes = json.dumps(report).encode()
        candidates_bytes = b'[{"alpha": 0.5}]'
        cases = (
            (candidates_bytes, report_bytes, None, True),
            (b'[{"alpha": 0.9, "alpha": 0.5}]', report_bytes, "duplicate JSON key", False),
            (b'[{"alpha": NaN}]', report_bytes, "invalid JSON constant: NaN", False),
            (
                candidates_bytes,
                report_bytes.replace(
                    b'"verification_status": "unverified"',
                    b'"verification_status": "verified", "verification_status": "unverified"',
                ),
                "duplicate JSON key",
                True,
            ),
            (
                candidates_bytes,
                report_bytes.replace(b'"best_validation_mse": 0.25', b'"extra": NaN'),
                "invalid JSON constant: NaN",
                True,
            ),
        )
        for candidates_json, output_json, error, runner_called in cases:
            with self.subTest(error=error, runner_called=runner_called):
                with tempfile.TemporaryDirectory() as temporary:
                    run_directory = Path(temporary)
                    saved = {
                        "model.qmodel": b"model",
                        "training-result.json": b"result",
                        "model-comparison.json": b"comparison",
                        "dataset-manifest.json": manifest_bytes,
                        "training-job.json": job_bundle,
                        "source-revision.txt": (revision + "\n").encode(),
                        "candidates.json": candidates_json,
                    }
                    for filename, contents in saved.items():
                        (run_directory / filename).write_bytes(contents)
                    args = WORKFLOWS.argparse.Namespace(
                        source_revision=revision,
                        run_directory=run_directory,
                        data_directory=run_directory,
                        candidates=run_directory / "candidates.json",
                    )
                    with (
                        patch.object(
                            WORKFLOWS, "_require_clean_source_revision", return_value=revision
                        ),
                        patch.object(
                            WORKFLOWS, "_inputs", return_value=(job_bundle, manifest_bytes, job)
                        ),
                        patch.object(WORKFLOWS, "_validate_training_outputs"),
                        patch.object(
                            WORKFLOWS, "make_training_job_bundle", return_value=job_bundle
                        ),
                        patch.object(
                            WORKFLOWS, "run_hyperparameter_search", return_value=output_json
                        ) as search_job,
                    ):
                        if error is None:
                            result = WORKFLOWS.search(args)
                            self.assertEqual(result["verification_status"], "unverified")
                        else:
                            with self.assertRaisesRegex(ValueError, error):
                                WORKFLOWS.search(args)
                        self.assertEqual(search_job.called, runner_called)
                    output_path = run_directory / "hyperparameter-search.json"
                    self.assertEqual(output_path.exists(), error is None)

    def test_search_output_checks_license_revision_inputs_and_candidate(self):
        manifest = {
            "files": {"bars.parquet": "b" * 64},
            "license_review": _v2_provider_rights_review(),
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode()
        candidate_bytes = b'[{"model": "ridge", "alpha": 0.5}]'
        candidates = json.loads(candidate_bytes)
        parameter_settings = {"alpha": 0.5}
        job = {
            "job_id": "run-1",
            "seed": 9,
            "model": {"type": "ridge"},
            "dataset": {"provider": "tiingo"},
        }
        source_revision = "c" * 40
        job_sha256 = "d" * 64
        report = {
            "format": "quantlab-hyperparameter-search-v1",
            "job_id": "run-1",
            "training_job_sha256": job_sha256,
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
            "license_review": manifest["license_review"],
            "seed": 9,
            "source_revision": source_revision,
            "shared_core_version": WORKFLOWS.version("quantlab-core"),
            "verification_status": "unverified",
            "trials": [{"settings": parameter_settings}],
            "best_settings": parameter_settings,
            "best_validation_mse": 0.5,
        }
        WORKFLOWS._validate_search(
            report,
            candidates,
            candidate_bytes,
            job,
            manifest_bytes,
            source_revision,
            job_sha256,
        )
        self.assertEqual(candidates, [{"model": "ridge", "alpha": 0.5}])

        for candidate, expected_error in (
            ({"model": "lightgbm", "alpha": 0.5}, "does not match registered model type"),
            ({"model": [], "alpha": 0.5}, "candidate model must be ridge or lightgbm"),
        ):
            with self.subTest(candidate=candidate):
                with self.assertRaisesRegex(ValueError, expected_error):
                    WORKFLOWS._validate_search(
                        report,
                        [candidate],
                        json.dumps([candidate]).encode(),
                        job,
                        manifest_bytes,
                        source_revision,
                        job_sha256,
                    )
        report["license_review"] = _v2_provider_rights_review(personal_research_allowed=1)
        with self.assertRaisesRegex(ValueError, "rights_review_version=2"):
            WORKFLOWS._validate_search(
                report,
                candidates,
                candidate_bytes,
                job,
                manifest_bytes,
                source_revision,
                job_sha256,
            )
        report["license_review"] = {"cloud_processing_allowed": False}
        with self.assertRaisesRegex(ValueError, "rights_review_version=2"):
            WORKFLOWS._validate_search(
                report,
                candidates,
                candidate_bytes,
                job,
                manifest_bytes,
                source_revision,
                job_sha256,
            )

    def test_synthetic_search_output_has_no_provider_rights_review(self):
        manifest = {
            "format": "quantlab-synthetic-training-dataset-v1",
            "provider": "synthetic",
            "eligibility_source": "all non-benchmark generated symbols per session",
            "generator": {
                "name": "quantlab_core.synthetic_daily_bars",
                "seed": 7,
                "symbols": ["SPY", "TEST"],
                "sessions": ["2024-01-02", "2024-01-03"],
                "eligibility_policy": "all_non_benchmark_symbols_each_session",
            },
            "files": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64},
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        candidates = [{"alpha": 0.5}]
        candidates_bytes = json.dumps(candidates).encode()
        job = {
            "job_id": "run-1",
            "seed": 9,
            "model": {"type": "ridge"},
            "dataset": {"provider": "synthetic"},
        }
        source_revision = "c" * 40
        job_sha256 = "d" * 64
        report = {
            "format": "quantlab-hyperparameter-search-synthetic-v1",
            "data_status": "synthetic_only_not_market_evidence",
            "job_id": "run-1",
            "training_job_sha256": job_sha256,
            "dataset_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "input_files_sha256": manifest["files"],
            "seed": 9,
            "source_revision": source_revision,
            "shared_core_version": WORKFLOWS.version("quantlab-core"),
            "verification_status": "unverified",
            "trials": [{"settings": candidates[0]}],
            "best_settings": candidates[0],
            "best_validation_mse": 0.5,
        }
        WORKFLOWS._validate_search(
            report,
            candidates,
            candidates_bytes,
            job,
            manifest_bytes,
            source_revision,
            job_sha256,
        )
        report["license_review"] = {}
        with self.assertRaisesRegex(ValueError, "cannot include provider rights review"):
            WORKFLOWS._validate_search(
                report,
                candidates,
                candidates_bytes,
                job,
                manifest_bytes,
                source_revision,
                job_sha256,
            )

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

            dangling = root / "dangling"
            dangling_target = root / "missing-target"
            dangling.symlink_to(dangling_target, target_is_directory=True)
            with self.assertRaises(FileExistsError):
                WORKFLOWS._publish_directory(stage, dangling)
            self.assertTrue(dangling.is_symlink())
            self.assertFalse(dangling_target.exists())

    def test_train_rejects_dangling_output_symlink_before_running(self):
        revision = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output_root = root / "training-output"
            output_root.mkdir()
            output_directory = output_root / "run-1"
            output_directory.symlink_to(root / "missing-target", target_is_directory=True)
            job = {"job_id": "run-1", "dataset": {"provider": "synthetic"}}
            args = WORKFLOWS.argparse.Namespace(
                source_revision=revision,
                output_root=output_root,
                data_directory=root / "data",
            )
            with (
                patch.object(WORKFLOWS, "_require_clean_source_revision", return_value=revision),
                patch.object(WORKFLOWS, "_inputs", return_value=(b"job", b"{}", job)),
                patch.object(WORKFLOWS, "_require_colab_rights_review"),
                patch.object(WORKFLOWS, "run_training_job") as run_training,
            ):
                with self.assertRaises(FileExistsError):
                    WORKFLOWS.train(args)
            run_training.assert_not_called()
            self.assertTrue(output_directory.is_symlink())

    def test_training_output_root_stays_outside_the_source_checkout(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            output_root = temporary_path / "training-output"
            self.assertEqual(
                WORKFLOWS._training_output_root(output_root), output_root.resolve()
            )
            self.assertTrue(output_root.is_dir())

            with self.assertRaisesRegex(ValueError, "absolute path"):
                WORKFLOWS._training_output_root(Path("relative-output"))
            with self.assertRaisesRegex(ValueError, "outside the source checkout"):
                WORKFLOWS._training_output_root(WORKFLOWS.ROOT / "artifacts")

            target = temporary_path / "target"
            target.mkdir()
            symlink = temporary_path / "linked-output"
            symlink.symlink_to(target, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "non-symlink directory"):
                WORKFLOWS._training_output_root(symlink)

    def test_rejected_training_output_root_does_not_create_source_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            alias = root / "source-alias"
            alias.symlink_to(source, target_is_directory=True)

            with patch.object(WORKFLOWS, "ROOT", source):
                for parent in (source, alias):
                    with (
                        self.subTest(parent=parent),
                        self.assertRaisesRegex(ValueError, "outside the source checkout"),
                    ):
                        WORKFLOWS._training_output_root(parent / "new" / "output")
                    self.assertEqual(list(source.iterdir()), [])

    def test_training_output_root_rejects_dangling_symlink_without_creating_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "missing-target"
            symlink = root / "linked-output"
            symlink.symlink_to(target, target_is_directory=True)

            with self.assertRaisesRegex(ValueError, "non-symlink directory"):
                WORKFLOWS._training_output_root(symlink)

            self.assertFalse(target.exists())
            self.assertTrue(symlink.is_symlink())


class HoldoutCliTests(unittest.TestCase):
    def test_cli_runs_synthetic_holdout_manifest_and_score_end_to_end(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2025, 12, 31))[:400]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            training_data = root / "training-data"
            holdout_data = root / "holdout-data"
            training_data.mkdir()
            holdout_data.mkdir()
            training_manifest = make_synthetic_training_dataset_manifest(
                training_data, symbols=("AAA", "SPY"), sessions=sessions[:337], seed=9
            )
            job = {
                "format": "quantlab-training-job-v1",
                "job_id": "holdout-cli-test",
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
                    "manifest_sha256": hashlib.sha256(training_manifest).hexdigest(),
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
                        "job_id", "model_type", "settings", "train_rows", "validation_rows",
                        "validation_mse", "model_bundle_sha256", "dataset_manifest_sha256",
                        "input_files_sha256",
                    ],
                },
            }
            job_bundle = make_training_job_bundle(job)
            model_bundle, training_result = run_training_job(
                job_bundle,
                training_manifest,
                training_data,
                source_revision="c" * 40,
            )
            holdout_manifest = make_synthetic_training_dataset_manifest(
                holdout_data, symbols=("AAA", "SPY"), sessions=sessions[120:377], seed=9
            )
            input_files = {
                "training-job.json": job_bundle,
                "training-manifest.json": training_manifest,
                "training-result.json": training_result,
                "model.qmodel": model_bundle,
                "holdout-manifest.json": holdout_manifest,
            }
            for name, content in input_files.items():
                (root / name).write_bytes(content)

            snapshot_path = root / "holdout-snapshot.json"
            created = WORKFLOWS.main(
                [
                    "create-holdout-snapshot",
                    "--training-job", str(root / "training-job.json"),
                    "--training-dataset-manifest", str(root / "training-manifest.json"),
                    "--training-result", str(root / "training-result.json"),
                    "--model-bundle", str(root / "model.qmodel"),
                    "--holdout-dataset-manifest", str(root / "holdout-manifest.json"),
                    "--output", str(snapshot_path),
                ]
            )
            self.assertEqual(created, 0)
            snapshot = snapshot_path.read_bytes()
            report_path = root / "holdout-report.json"
            scored = WORKFLOWS.main(
                [
                    "score-frozen-holdout",
                    "--training-job", str(root / "training-job.json"),
                    "--training-dataset-manifest", str(root / "training-manifest.json"),
                    "--training-result", str(root / "training-result.json"),
                    "--model-bundle", str(root / "model.qmodel"),
                    "--holdout-dataset-manifest", str(root / "holdout-manifest.json"),
                    "--snapshot-manifest", str(snapshot_path),
                    "--holdout-data-directory", str(holdout_data),
                    "--output", str(report_path),
                ]
            )
            self.assertEqual(scored, 0)
            report = json.loads(report_path.read_bytes())
            self.assertEqual(
                report["holdout_snapshot_sha256"], hashlib.sha256(snapshot).hexdigest()
            )
            self.assertEqual(report["data_status"], "synthetic_only_not_market_evidence")
            self.assertEqual(report["evaluation_status"], "exploratory")
            self.assertEqual(report["verification_status"], "unverified")
            self.assertFalse(report["one_shot_guarantee"])

    def test_create_snapshot_cli_binds_input_bytes_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            names = (
                "training-job.json",
                "training-manifest.json",
                "training-result.json",
                "model.qmodel",
                "holdout-manifest.json",
            )
            paths = [root / name for name in names]
            inputs = [f"input-{index}".encode() for index in range(len(paths))]
            for path, contents in zip(paths, inputs):
                path.write_bytes(contents)
            destination = root / "snapshot.json"
            args = WORKFLOWS._parser().parse_args(
                [
                    "create-holdout-snapshot",
                    "--training-job", str(paths[0]),
                    "--training-dataset-manifest", str(paths[1]),
                    "--training-result", str(paths[2]),
                    "--model-bundle", str(paths[3]),
                    "--holdout-dataset-manifest", str(paths[4]),
                    "--output", str(destination),
                ]
            )
            snapshot = b'{"verification_status":"unverified"}\n'
            with patch.object(
                WORKFLOWS, "make_holdout_snapshot_manifest", return_value=snapshot
            ) as make:
                result = WORKFLOWS.create_holdout_snapshot(args)
            make.assert_called_once_with(*inputs)
            self.assertEqual(destination.read_bytes(), snapshot)
            self.assertEqual(
                result["snapshot_manifest_sha256"], hashlib.sha256(snapshot).hexdigest()
            )
            self.assertEqual(result["evaluation_status"], "exploratory")
            self.assertEqual(result["verification_status"], "unverified")
            self.assertFalse(result["one_shot_guarantee"])
            with self.assertRaises(FileExistsError):
                WORKFLOWS.create_holdout_snapshot(args)
            self.assertEqual(destination.read_bytes(), snapshot)

    def test_failed_atomic_publish_leaves_no_partial_output_or_stage_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "snapshot.json"
            with patch.object(WORKFLOWS.os, "link", side_effect=OSError("publish interrupted")):
                with self.assertRaisesRegex(OSError, "publish interrupted"):
                    WORKFLOWS._write_new_artifact(destination, b"complete manifest")
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.iterdir()), [])

    def test_score_cli_requires_unverified_report_and_does_not_clobber(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            input_paths = [root / f"input-{index}.json" for index in range(7)]
            for index, path in enumerate(input_paths):
                path.write_bytes(f"input-{index}".encode())
            output = root / "report.json"
            args = WORKFLOWS._parser().parse_args(
                [
                    "score-frozen-holdout",
                    "--training-job", str(input_paths[0]),
                    "--training-dataset-manifest", str(input_paths[1]),
                    "--training-result", str(input_paths[2]),
                    "--model-bundle", str(input_paths[3]),
                    "--holdout-dataset-manifest", str(input_paths[4]),
                    "--snapshot-manifest", str(input_paths[5]),
                    "--holdout-data-directory", str(root),
                    "--output", str(output),
                ]
            )
            report = (
                b'{"evaluation_status":"exploratory",'
                b'"verification_status":"unverified","one_shot_guarantee":false}\n'
            )
            snapshot_bytes = input_paths[5].read_bytes()

            def score_and_change_snapshot(*args):
                input_paths[5].write_bytes(b"changed after scoring began")
                return report

            with patch.object(
                WORKFLOWS, "evaluate_frozen_holdout", side_effect=score_and_change_snapshot
            ) as score:
                result = WORKFLOWS.score_frozen_holdout(args)
            score.assert_called_once_with(
                snapshot_bytes,
                *[path.read_bytes() for path in input_paths[:5]],
                root,
            )
            self.assertEqual(output.read_bytes(), report)
            self.assertEqual(result["report_sha256"], hashlib.sha256(report).hexdigest())
            self.assertEqual(
                result["snapshot_manifest_sha256"], hashlib.sha256(snapshot_bytes).hexdigest()
            )
            self.assertFalse(result["one_shot_guarantee"])
            with self.assertRaises(FileExistsError):
                WORKFLOWS.score_frozen_holdout(args)
            self.assertEqual(output.read_bytes(), report)


class TestFeatureAvailabilityWorkflowContract(unittest.TestCase):
    def test_mode_hash_and_cutoff_are_derived_from_manifest_and_job(self):
        digest = "a" * 64
        manifest = {
            "files": {
                "bars.parquet": "b" * 64,
                "eligibility.parquet": "c" * 64,
                "observation_history.parquet": digest,
            },
            "observation_history": {
                "format": "quantlab-observation-history-v1",
                "file": "observation_history.parquet",
            },
        }
        job = {"dataset": {"provider": "alpaca", "signal_cutoff_minutes_after_close": 45}}
        expected = WORKFLOWS._expected_feature_availability(manifest, job)
        self.assertEqual(
            expected,
            {"mode": "observed_receipt", "history_sha256": digest,
             "signal_cutoff_minutes_after_close": 45},
        )
        WORKFLOWS._validate_output_feature_availability(
            {"feature_availability": expected}, expected, required=True, label="training result"
        )
        for forged in (
            {**expected, "history_sha256": "d" * 64},
            {**expected, "signal_cutoff_minutes_after_close": 0},
            {key: value for key, value in expected.items() if key != "history_sha256"},
        ):
            with self.subTest(forged=forged), self.assertRaisesRegex(
                ValueError, "feature availability"
            ):
                WORKFLOWS._validate_output_feature_availability(
                    {"feature_availability": forged},
                    expected,
                    required=True,
                    label="training result",
                )

    def test_legacy_schema_does_not_silently_accept_new_feature_metadata(self):
        expected = {"mode": "reconstructed_snapshot", "signal_cutoff_minutes_after_close": 0}
        with self.assertRaisesRegex(ValueError, "undeclared"):
            WORKFLOWS._validate_output_feature_availability(
                {"feature_availability": expected},
                expected,
                required=False,
                label="training result",
            )

    def test_eligibility_availability_is_always_labeled_as_unverified_snapshot(self):
        manifest = {"files": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64}}
        job = {"dataset": {"provider": "alpaca"}}
        expected = WORKFLOWS._expected_eligibility_availability(manifest, job)
        self.assertEqual(
            expected,
            {"mode": "reconstructed_snapshot", "basis": "current_manifest_snapshot_unverified"},
        )
        WORKFLOWS._validate_output_eligibility_availability(
            {"eligibility_availability": expected},
            expected,
            required=True,
            label="model comparison",
        )
        forged = {"mode": "observed_receipt", "basis": "current_manifest_snapshot_unverified"}
        with self.assertRaisesRegex(ValueError, "eligibility availability"):
            WORKFLOWS._validate_output_eligibility_availability(
                {"eligibility_availability": forged},
                expected,
                required=True,
                label="model comparison",
            )


if __name__ == "__main__":
    unittest.main()
