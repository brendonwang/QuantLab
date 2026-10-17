# Colab verification record

- Source SHA: `56d74af0cf7ed9d3cb7a078603dab823ef91d673`
- Runtime: free Google Colab CPU, Linux, Python 3.12.10
- Full Python command: `uv run --python 3.12.10 pytest --durations=20`
- Full Python result: **582 passed**, 1 existing `exchange_calendars` `PerformanceWarning`, pytest elapsed 325.93s; manifest runner elapsed 328.72s.
- Ruff command: `uv run --python 3.12.10 ruff check .`
- Ruff result: passed, manifest elapsed 0.11s.
- Manifest: `/content/quantlab-verification-56d74af0cf7ed9d3cb7a078603dab823ef91d673-20261017T133440Z-b725f644.json`
- Log: `/content/quantlab-verification-56d74af0cf7ed9d3cb7a078603dab823ef91d673-20261017T133440Z-b725f644.log`

## Slowest 20 tests

| Seconds | Test |
|---:|---|
| 34.07 | `apps/api/tests/test_api.py::ApiTest::test_experiment_validation_rejects_leakage_and_unapproved_fields` |
| 18.10 | `apps/api/tests/test_api.py::ApiTest::test_model_registry_actions_reject_metadata_that_differs_from_bundle` |
| 10.73 | `apps/api/tests/test_api.py::ApiTest::test_registered_model_backtest_is_exact_and_out_of_sample` |
| 9.23 | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_rejects_modified_dataset_rights_and_holdout_observations` |
| 7.89 | `apps/api/tests/test_api.py::ApiTest::test_model_registry_versions_are_immutable_and_activation_is_audited` |
| 7.24 | `apps/api/tests/test_api.py::ApiTest::test_experiment_history_is_metadata_only_and_newest_first` |
| 6.11 | `apps/api/tests/test_api.py::ApiTest::test_training_job_registration_is_bounded_and_content_addressed` |
| 5.84 | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_colab_training_cell_validates_and_publishes_complete_output` |
| 5.70 | `apps/api/tests/test_api.py::ApiTest::test_experiment_requires_registered_job_and_exact_job_contract` |
| 5.20 | `tests/test_quantlab_core_training_run.py::TrainingRunTests::test_colab_hyperparameter_cell_saves_validated_search_report` |
| 5.16 | `tests/test_quantlab_core_model_bundle.py::ModelBundleTests::test_source_revision_is_validated_and_embedded_in_bundle` |
| 5.10 | `apps/api/tests/test_api.py::ApiTest::test_local_inference_uses_exact_signal_bars_and_returns_forecasts_only` |
| 4.85 | `tests/test_quantlab_core_model_bundle.py::ModelBundleTests::test_export_requires_matching_training_config_and_validation_score` |
| 4.78 | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_records_revision_from_hashed_model_bundle` |
| 4.78 | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_validates_linkage_and_is_idempotent` |
| 4.51 | `apps/api/tests/test_supervised_paper_sessions.py::SupervisedPaperSessionTest::test_signal_builder_uses_point_in_time_features_and_exact_membership` |
| 4.16 | `apps/api/tests/test_api.py::ApiTest::test_model_registry_rejects_unregistered_missing_and_corrupt_artifacts` |
| 3.95 | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_requires_registered_manifest_and_imported_bundle` |
| 3.91 | `apps/api/tests/test_api.py::ApiTest::test_training_result_import_rejects_hash_and_bundle_metadata_mismatches` |
| 3.74 | `apps/api/tests/test_api.py::ApiTest::test_mean_variance_backtest_uses_point_in_time_history_and_persists_targets` |

The profile does not establish test isolation. Keep pytest serial; do not enable parallel execution until isolation is verified. Full browser smoke, deterministic synthetic historical backtest, separate clean-runtime setup, and macOS ARM64 release acceptance remain pending.
