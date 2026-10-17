# Colab verification — `e6ecae221cf75cfccfda2408400308fd3e4f8b24`

- Run started: 2026-10-17 01:34:45 UTC
- Runtime: free Colab CPU; active runtime reused
- Base SHA: `e3d822cdcaeb1e6943afaa26505c8eb561379be1`
- Dependency manifests changed: none
- Python/Node dependencies and Chromium: reused
- Change tiers: docs, backend-core
- Changed paths: `TASKS.md`, `scripts/colab_browser_smoke.py`, `scripts/colab_verification_plan.py`, `tests/test_colab_verification_plan.py`

## Results

| Check | Result | Runner time |
| --- | --- | ---: |
| Focused pytest (`tests/test_colab_verification_plan.py tests/test_colab_browser_smoke.py`) | PASS, 22 tests | 0.56s |
| Focused Ruff | PASS | 0.26s |
| Static frontend build | PASS | 57.91s |
| Static export validation | PASS | 0.10s |
| Full browser smoke | PASS | 63.46s |
| Full Python suite (`pytest --durations=20`) | PASS, 457 passed, 1 warning; pytest summary 186.83s | 189.04s |
| Full Ruff | PASS | 0.06s |

## Slowest 20 Python tests

| Time | Test |
| ---: | --- |
| 9.91s | `apps/api/tests/test_api.py::ApiTest::test_registered_model_backtest_is_exact_and_out_of_sample` |
| 7.56s | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_rejects_modified_dataset_rights_and_holdout_observations` |
| 5.72s | `apps/api/tests/test_api.py::ApiTest::test_model_registry_versions_are_immutable_and_activation_is_audited` |
| 5.27s | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_colab_training_cell_validates_and_publishes_complete_output` |
| 5.26s | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_colab_hyperparameter_cell_saves_validated_search_report` |
| 4.85s | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_validates_linkage_and_is_idempotent` |
| 4.59s | `tests/test_quantlab_core_model_bundle.py::ModelBundleTests::test_source_revision_is_validated_and_embedded_in_bundle` |
| 4.57s | `tests/test_quantlab_core_model_bundle.py::ModelBundleTests::test_export_requires_matching_training_config_and_validation_score` |
| 3.95s | `apps/api/tests/test_api.py::ApiTest::test_model_importance_requires_matching_registered_artifact` |
| 3.64s | `apps/api/tests/test_api.py::ApiTest::test_local_inference_uses_exact_signal_bars_and_returns_forecasts_only` |
| 3.52s | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_rejects_hash_and_bundle_metadata_mismatches` |
| 3.46s | `apps/api/tests/test_api.py::ApiTest::test_mean_variance_backtest_uses_point_in_time_history_and_persists_targets` |
| 3.25s | `apps/api/tests/test_api.py::ApiTest::test_synthetic_demo_is_idempotent_and_returns_complete_pit_strategy` |
| 2.92s | `tests/test_quantlab_core_model_bundle.py::ModelBundleTests::test_model_store_imports_atomically_and_revalidates_content_address` |
| 2.84s | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_records_revision_from_hashed_model_bundle` |
| 2.41s | `tests/test_quantlab_core_training_job.py::TrainingJobBundleTests::test_round_trip_is_canonical` |
| 2.38s | `apps/api/tests/test_api.py::ApiTest::test_model_registry_rejects_unregistered_missing_and_corrupt_artifacts` |
| 2.36s | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_requires_registered_manifest_and_imported_bundle` |
| 2.35s | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_synthetic_smoke_job_cannot_run_through_training_pipeline` |
| 2.33s | `tests/test_quantlab_core_training_job.py::TrainingJobBundleTests::test_rejects_model_settings_outside_shared_core_bounds` |

The suite ran serially. A source review found process-based isolation structurally plausible, but parallel isolation has not been verified empirically; no parallelism was used. Thread-based parallelism is not considered safe because process globals and environment state are shared.

## Release gates still pending at this SHA

- Deterministic synthetic historical backtest
- Setup in a separate clean Colab runtime
- macOS ARM64 acceptance

These checks remain pending; the separate clean-runtime setup at the earlier `e3d822c` SHA does not satisfy the gate for this revision.

The full Colab log was `/content/quantlab-verification-e6ecae221cf75cfccfda2408400308fd3e4f8b24-20261017T013445Z.log` in the active runtime.
