import fcntl
import hashlib
import importlib.util
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from dataclasses import asdict, replace
from datetime import date, timedelta
from math import sqrt
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import quantlab_core
from quantlab_core import (
    FEATURE_COLUMNS,
    DailyOHLCV,
    ExpectedReturns,
    HistoricalBacktestResult,
    OptimizerDiagnostics,
    PortfolioConstraints,
    RebalanceEvent,
    SymbolSignal,
    TransactionCostModel,
    analyze_backtest,
    average_daily_dollar_volume,
    build_point_in_time_features,
    estimate_5d_covariance_with_inputs,
    input_bars_sha256,
    make_training_job_bundle,
    momentum_baseline_predictions,
    next_xnys_session,
    optimize_portfolio,
    previous_xnys_session,
    run_historical_backtest,
    synthetic_daily_bars,
    verifiable_synthetic_daily_bars,
    weekly_rebalance_sessions,
    xnys_sessions,
)
from quantlab_core.training_job import SYNTHETIC_RETRIEVAL

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "colab_browser_smoke.py"
SPEC = importlib.util.spec_from_file_location("colab_browser_smoke", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
SMOKE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SMOKE)
TARGETED_SCRIPT = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
TARGETED_SPEC = importlib.util.spec_from_file_location("colab_browser_targeted", TARGETED_SCRIPT)
assert TARGETED_SPEC is not None and TARGETED_SPEC.loader is not None
TARGETED = importlib.util.module_from_spec(TARGETED_SPEC)
TARGETED_SPEC.loader.exec_module(TARGETED)


def make_packaged_service_cli(root: Path, source_revision: str) -> tuple[Path, Path]:
    app_root = root / "QuantLab"
    service_cli = app_root / "scripts" / "quantlab"
    service_cli.parent.mkdir(parents=True)
    service_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    service_cli.chmod(0o755)
    static_dir = app_root / "apps" / "web" / "out"
    static_dir.mkdir(parents=True)
    (static_dir / "quantlab-source-revision.txt").write_text(
        source_revision + "\n", encoding="ascii"
    )
    (static_dir / "index.html").write_text("packaged app", encoding="utf-8")
    digest = hashlib.sha256()
    for path in sorted(static_dir.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(static_dir).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    manifest = {
        "format": "quantlab-macos-arm64-v1",
        "source_commit": source_revision,
        "static_export_sha256": digest.hexdigest(),
        "uv_version": "0.11.14",
    }
    (app_root / "release-manifest.json").write_text(
        json.dumps(manifest) + "\n", encoding="utf-8"
    )
    return service_cli, static_dir


def make_synthetic_model_smoke_archive(
    root: Path,
    source_revision: str,
    *,
    receipt_source_sha: str | None = None,
    metadata_source_sha: str | None = None,
    archive_result_bytes: bytes | None = None,
    extra_member: tuple[str, bytes] | None = None,
):
    files = {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64}
    manifest = {
        "format": "quantlab-synthetic-training-dataset-v1",
        "provider": "synthetic",
        "eligibility_source": "all non-benchmark generated symbols per session",
        "generator": {
            "name": "quantlab_core.synthetic_daily_bars",
            "seed": 42,
            "symbols": ["AAA", "SPY"],
            "sessions": ["2022-01-03"],
            "eligibility_policy": "all_non_benchmark_symbols_each_session",
        },
        "files": files,
    }
    manifest_bytes = (
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    bundle = b"synthetic Ridge bundle fixture"
    bundle_sha = hashlib.sha256(bundle).hexdigest()
    job = {
        "job_id": "quantlab-ridge-synthetic-smoke",
        "model": {"type": "ridge", "alpha": 1.0},
        "target": {"name": "absolute_five_session_open_to_open_return"},
        "dataset": {"provider": "synthetic", "manifest_sha256": manifest_sha},
    }
    metadata = {
        "source_revision": metadata_source_sha or source_revision,
        "model_type": "ridge",
        "training_job": job,
        "validation_mse": 0.0,
    }
    result = {
        "job_id": job["job_id"],
        "model_type": "ridge",
        "settings": job["model"],
        "train_rows": 132,
        "validation_rows": 98,
        "validation_mse": 0.0,
        "model_bundle_sha256": bundle_sha,
        "dataset_manifest_sha256": manifest_sha,
        "input_files_sha256": files,
    }
    result_bytes = (
        json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()
    receipt = {
        "format": "quantlab-synthetic-model-smoke-v1",
        "source_sha": receipt_source_sha or source_revision,
        "model_type": "ridge",
        "target": job["target"]["name"],
        "synthetic_only": True,
        "performance_claim": False,
        "training_result_import": (
            "not attempted by exporter; synthetic import remains unverified; "
            "provider-backed import remains rights-gated"
        ),
        "synthetic_fixture_manifest_sha256": manifest_sha,
        "training_result_sha256": hashlib.sha256(result_bytes).hexdigest(),
        "model_bundle_sha256": bundle_sha,
    }
    receipt_bytes = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    archive_path = root / "model-smoke.zip"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("model.qmodel", bundle)
        archive.writestr("training-result.json", archive_result_bytes or result_bytes)
        archive.writestr("dataset-manifest.json", manifest_bytes)
        archive.writestr("smoke-result.json", receipt_bytes)
        if extra_member is not None:
            archive.writestr(*extra_member)
    return archive_path, metadata, (bundle, manifest_bytes, result_bytes)


class FakeStatus:
    def __init__(self, texts):
        self.texts = iter(texts)

    def wait_for(self, *, timeout):
        self.wait_timeout = timeout

    def inner_text(self, *, timeout):
        return next(self.texts)


class FakePage:
    def __init__(self, texts):
        self.status = FakeStatus(texts)

    def locator(self, selector):
        if (
            selector
            != 'section[aria-label="Backtest jobs and results"] .bt-status strong'
        ):
            raise AssertionError(f"Unexpected status selector: {selector}")
        return self.status


class FakeDateInput:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    def fill(self, value):
        self.page.filled_dates[self.selector] = value


class FakeDatePage:
    def __init__(self):
        self.filled_dates = {}

    def locator(self, selector):
        return FakeDateInput(self, selector)


def _synthetic_ridge_job_bundle():
    purge = xnys_sessions(date(2024, 6, 28), date(2024, 8, 31))
    return make_training_job_bundle(
        {
            "format": "quantlab-training-job-v1",
            "job_id": "browser-smoke-synthetic-ridge",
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
                "manifest_sha256": "a" * 64,
                "retrieval": SYNTHETIC_RETRIEVAL,
                "development_start": "2024-01-02",
                "development_end": "2024-12-31",
                "holdout_start": "2025-01-10",
                "holdout_end": "2025-06-30",
            },
            "split": {
                "train_start": "2024-01-02",
                "train_end": purge[0].isoformat(),
                "validation_start": purge[12].isoformat(),
                "validation_end": "2024-12-20",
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
    )


class ColabBrowserSmokeTests(unittest.TestCase):
    def test_browser_port_preflight_refuses_an_active_listener(self):
        with socket.socket() as listener:
            listener.bind((SMOKE.HOST, 0))
            listener.listen()
            with self.assertRaisesRegex(SystemExit, "already in use"):
                SMOKE.assert_browser_port_available(SMOKE.HOST, listener.getsockname()[1])

    def test_browser_port_preflight_allows_rebind_after_connection_close(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((SMOKE.HOST, 0))
            listener.listen()
            port = listener.getsockname()[1]
            with socket.socket() as client:
                client.settimeout(1)
                client.connect((SMOKE.HOST, port))
                accepted, _ = listener.accept()
                with accepted:
                    accepted.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(1), b"")
                    client.shutdown(socket.SHUT_WR)
                    self.assertEqual(accepted.recv(1), b"")
            listener.close()
            SMOKE.assert_browser_port_available(SMOKE.HOST, port)

    def _t042_lifecycle_paths(self, root: Path):
        run_directory = root / "t042-run"
        run_directory.mkdir()
        app_root = root / "installed" / "QuantLab"
        app_root.mkdir(parents=True)
        data_dir, home_dir = SMOKE.prepare_t042_packaged_directories(
            run_directory, app_root
        )
        return run_directory, app_root, data_dir, home_dir

    def test_checked_out_source_revision_requires_a_clean_checkout(self):
        with patch.object(SMOKE.subprocess, "run") as run:
            run.return_value = SimpleNamespace(stdout=" M tracked.py\n")
            with self.assertRaisesRegex(ValueError, "clean source checkout"):
                SMOKE.checked_out_source_revision()
            run.assert_called_once_with(
                ["git", "status", "--porcelain"],
                cwd=SMOKE.ROOT,
                check=True,
                capture_output=True,
                text=True,
            )

            run.reset_mock()
            run.side_effect = [
                SimpleNamespace(stdout=""),
                SimpleNamespace(stdout="a" * 40 + "\n"),
            ]
            self.assertEqual(SMOKE.checked_out_source_revision(), "a" * 40)
            self.assertEqual(
                [call.args[0] for call in run.call_args_list],
                [["git", "status", "--porcelain"], ["git", "rev-parse", "HEAD"]],
            )

    def test_targeted_browser_uses_installed_chrome_only_on_macos(self):
        with patch.object(TARGETED.platform, "system", return_value="Darwin"):
            self.assertEqual(TARGETED.browser_launch_options(), {"channel": "chrome"})
        with patch.object(TARGETED.platform, "system", return_value="Linux"):
            self.assertEqual(TARGETED.browser_launch_options(), {})

    def test_research_models_fixture_uses_verified_synthetic_history(self):
        from quantlab_core import (
            ParquetMarketDataStore,
            build_point_in_time_features,
        )

        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            signal_date = TARGETED.seed_targeted_model_data(data_dir)
            with ParquetMarketDataStore(
                data_dir / "market-data" / "market.duckdb"
            ) as store:
                signal_session = date.fromisoformat(signal_date)
                target = store.get_daily("QLTARGET", date(2024, 1, 2), signal_session)
                spy = store.get_daily("SPY", date(2024, 1, 2), signal_session)

            self.assertEqual(len(target), len(spy))
            self.assertGreaterEqual(len(target), 200)
            self.assertTrue(all(bar.corporate_actions_status == "verified" for bar in target + spy))
            self.assertTrue(all(bar.data_origin == "synthetic_generated" for bar in target + spy))
            self.assertTrue(
                all(bar.dividend_cash == 0 and bar.split_factor == 1 for bar in target + spy)
            )
            features = build_point_in_time_features(
                target + spy,
                {bar.session: ("QLTARGET",) for bar in target},
            )
            self.assertGreater(features.height, 0)

    def test_targeted_research_models_script_asserts_synthetic_persistence_contract(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        flow = source.split("def check_research_models(", 1)[1].split("\ndef main(", 1)[0]
        for expected in (
            "source_revision = checked_out_source_revision()",
            "synthetic_model_bundle(source_revision)",
            'get_by_role("status").get_by_text(',
            "Model bundle imported. Content integrity validated; provenance unverified.",
            'get_by_text("Model metadata", exact=True)',
            'get_by_text(f"Artifact ID: {artifact_id}", exact=True)',
            'name="Register this artifact"',
            'name="Activate explicitly"',
            'name="Run local forecast"',
            'page.reload(wait_until="domcontentloaded")',
            'name="Active models"',
            "/api/health",
            "process.terminate()",
            'payload.get("forecast_only") is not True',
            'payload.get("orders_created") is not False',
            'or payload.get("provenance_verified") is not False',
            'or payload.get("data_freshness_verified") is not False',
            'or payload.get("eligibility_source_verified") is not False',
            'len(payload.get("predictions", [])) != 1',
            'payload["predictions"][0].get("symbol") != "QLTARGET"',
            "isfinite(value)",
            'status_text = inference.get_by_role("status").inner_text()',
            'status_text.startswith("Forecast ready ·")',
            'details = inference.locator(".bt-status")',
            '"Forecast only · provenance, eligibility, and freshness unverified"',
            "infer_five_session_returns(",
            "isclose(value, expected, rel_tol=1e-12, abs_tol=1e-12)",
            (
                'inference.get_by_label("ELIGIBILITY SOURCE").fill('
                '"changed synthetic browser fixture")'
            ),
            "restarted_prediction = run_forecast()",
            "Forecast changed after API restart",
        ):
            self.assertIn(expected, flow)
        self.assertLess(
            flow.index('filter(has_text="Forecast ready ·").wait_for('),
            flow.index('status_text = inference.get_by_role("status").inner_text()'),
        )
        cleared_forecast = flow.split('fill("changed synthetic browser fixture")', 1)[1].split(
            'fill("synthetic browser fixture")', 1
        )[0]
        for expected in (
            'locator(".bt-status").wait_for(state="detached", timeout=30000)',
            'get_by_role("status").count() != 1',
            'get_by_role("status").inner_text().strip()',
            'get_by_role("row").count()',
        ):
            self.assertIn(expected, cleared_forecast)
        self.assertNotIn("page.route(", flow)

    def test_targeted_research_models_imports_the_synthetic_comparison_after_restart(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        flow = source.split("def check_research_models(", 1)[1].split("\ndef main(", 1)[0]
        zip_upload = flow.index('section.locator("#synthetic-model-smoke-archive")')
        self.assertLess(flow.index("assert_hyperparameter_search_eligibility()"), zip_upload)
        self.assertLess(
            zip_upload, flow.index("assert_hyperparameter_search_eligibility(artifact_id)")
        )
        for expected in (
            "load_synthetic_model_comparison(",
            "allow_hyperparameter_search=includes_search_report",
            'response.url.endswith("/api/models/import-synthetic-smoke")',
            'section.locator("#synthetic-model-smoke-archive").set_input_files(',
            'smoke_import_payload["training_result"]',
            'section.get_by_label("MODEL BUNDLE (.zip or .qmodel)").set_input_files(',
            'registry.get_by_role("button", name="Activate explicitly").click()',
            '"hyperparameter-search.json"',
            '"hyperparameter-candidates.json"',
            "hpo_layouts",
            '"/api/training-results/import"',
            '"/api/model-comparisons/import"',
            'name="Training result import"',
            'locator("#training-result")',
            '"Experiment · unverified"',
            '"source provenance unverified"',
            '"verification_status") != "unverified"',
            '"dataset_manifest_sha256")',
            '"input_files_sha256")',
            'f"Dataset manifest: {manifest_sha256}", exact=True',
            "assert_training_result_visible()",
            '"synthetic_only_not_market_evidence"',
            '"Generated synthetic report · diagnostics only · not market evidence"',
            'name="Model comparison reports"',
            "comparison_artifact_id",
            "def load_synthetic_model_comparison(",
            '"training-job.json"',
            '"bars.parquet", "eligibility.parquet"',
            "manifest.get(\"files\") != expected_hashes",
            "_validate_training_outputs(",
            "return model_bundle, manifest_bytes, result_bytes, comparison_bytes",
            "def assert_hyperparameter_search_eligibility(",
            "expected_source_experiment_id=None",
            '"region", name="Provider-backed hyperparameter search import"',
            '"region", name="Synthetic hyperparameter search import"',
            'page.request.get(f"{base_url}/api/training-results")',
            'result.get("data_provider") in {"tiingo", "alpaca"}',
            '"#search-source-experiment option"',
            '"Choose a provider-backed completed run"',
            '"#hyperparameter-search-report"',
            'provider_search.locator("#hyperparameter-search-report").is_disabled()',
            '"#synthetic-search-source-experiment"',
            "synthetic_source_options.nth(1).wait_for(",
            'state="attached", timeout=30000',
            '"Choose a generated synthetic completed run"',
            '"#synthetic-hyperparameter-search-report"',
            'option_ids != [str(run["id"]) for run in source_runs]',
            'page.request.get(f"{base_url}/api/experiments")',
            'run.get("data_status") == "synthetic_only_not_market_evidence"',
            "synthetic_source.select_option(source_id)",
            'not synthetic_report.is_disabled()',
            'synthetic_source.select_option("")',
            'synthetic_report.is_disabled()',
            'assert_hyperparameter_search_eligibility()',
            "assert_hyperparameter_search_eligibility(",
            'training_result_payload.get("data_provider") != "synthetic"',
            'synthetic_search_payload.get("format")',
            '"quantlab-hyperparameter-search-synthetic-v2"',
            '"quantlab-model-comparison-synthetic-v2"',
            'synthetic_search_payload.get("data_status")',
            "normalize_hyperparameter_candidates(",
            '"license_review" in synthetic_search_payload',
            '"synthetic HPO candidates do not match the report trials"',
            'synthetic_search_payload.get(key) != value',
            '"/hyperparameter-search/import"',
            'locator("#synthetic-hyperparameter-search-report").set_input_files',
            '"Generated synthetic diagnostic · not market evidence"',
            '"Synthetic HPO result appeared in provider-backed experiment history"',
            "arg=synthetic_count + 1",
            "assert_synthetic_search_visible()",
            "synthetic_source_experiment_id",
        ):
            self.assertIn(expected, flow)
        self.assertIn("--synthetic-hyperparameter-search-report", source)
        self.assertIn("args.synthetic_hyperparameter_search_report", source)
        self.assertIn("--synthetic-model-comparison-directory", source)

    def test_colab_browser_smoke_model_import_asserts_accessible_status_and_metadata(self):
        smoke_source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn(
            'MODEL_BUNDLE_IMPORT_STATUS = (\n    "Model bundle imported. Content integrity '
            'validated; provenance unverified."\n)',
            smoke_source,
        )
        self.assertEqual(smoke_source.count("MODEL_BUNDLE_IMPORT_STATUS"), 3)
        self.assertEqual(
            smoke_source.count('imported_model.get_by_role("status").get_by_text('), 2
        )
        self.assertEqual(smoke_source.count('"Model metadata", exact=True'), 2)
        self.assertIn('get_by_text(f"Artifact ID: {model_id}", exact=True)', smoke_source)
        self.assertIn('f"Artifact ID: {model_id_text}", exact=True', smoke_source)
        self.assertEqual(smoke_source.count("hashlib.sha256(model_bundle).hexdigest()"), 2)

    def test_targeted_research_models_accepts_the_single_model_smoke_archive(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        flow = source.split("def check_research_models(", 1)[1].split(
            "\ndef load_synthetic_model_smoke_archive(", 1
        )[0]
        for expected in (
            "load_synthetic_model_smoke_archive(",
            "if comparison_manifest is not None and training_result_bytes is not None:",
            "if comparison_report is not None:",
            "Imported synthetic training result changed after persistence",
            '"targets" in payload',
            '"weights" in payload',
            "/api/paper-trading/accounts",
            "simulated_accounts",
            "broker_order_intents",
            "supervised_paper_target_snapshots",
        ):
            with self.subTest(browser_contract=expected):
                self.assertIn(expected, flow)
        self.assertEqual(flow.count("assert_no_orders_or_targets()"), 3)
        self.assertIn("--synthetic-model-smoke-archive", source)
        self.assertIn("args.synthetic_model_smoke_archive", source)

    def test_synthetic_model_smoke_archive_loader_checks_receipt_hashes_and_provenance(self):
        source_revision = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            archive_path, metadata, expected = make_synthetic_model_smoke_archive(
                Path(temporary), source_revision
            )
            with patch("quantlab_core.load_model_bundle", return_value=(None, metadata)):
                self.assertEqual(
                    TARGETED.load_synthetic_model_smoke_archive(
                        archive_path, source_revision
                    ),
                    expected,
                )

    def test_synthetic_output_availability_tracks_manifest_generation(self):
        for module in (SMOKE, TARGETED):
            with self.subTest(module=module.__name__):
                current = module._expected_synthetic_availability(
                    {"availability": module._SYNTHETIC_AVAILABILITY}
                )
                module._validate_synthetic_output_availability(
                    {"availability": current}, current, "synthetic training result"
                )
                with self.assertRaisesRegex(
                    ValueError, "availability declaration is required"
                ):
                    module._validate_synthetic_output_availability(
                        {}, current, "synthetic training result"
                    )

                legacy = module._expected_synthetic_availability({})
                module._validate_synthetic_output_availability(
                    {}, legacy, "legacy training result"
                )
                module._validate_synthetic_output_availability(
                    {"availability": legacy}, legacy, "legacy training result"
                )

    def test_synthetic_model_smoke_archive_loader_rejects_mismatches_and_malformed_members(self):
        source_revision = "b" * 40
        cases = (
            (
                {"receipt_source_sha": "c" * 40},
                "receipt provenance is invalid",
            ),
            (
                {"metadata_source_sha": "c" * 40},
                "bundle provenance does not match",
            ),
            (
                {"archive_result_bytes": b"tampered result"},
                "archive digest mismatch",
            ),
            (
                {"extra_member": ("unexpected.txt", b"unexpected")},
                "archive members are invalid",
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for index, (changes, error) in enumerate(cases):
                with self.subTest(error=error):
                    case_directory = root / str(index)
                    case_directory.mkdir()
                    archive_path, metadata, _ = make_synthetic_model_smoke_archive(
                        case_directory, source_revision, **changes
                    )
                    with patch(
                        "quantlab_core.load_model_bundle", return_value=(None, metadata)
                    ):
                        with self.assertRaisesRegex(ValueError, error):
                            TARGETED.load_synthetic_model_smoke_archive(
                                archive_path, source_revision
                            )

            malformed_archive = root / "malformed.zip"
            malformed_archive.write_bytes(b"not a zip")
            with self.assertRaisesRegex(ValueError, "archive is invalid"):
                TARGETED.load_synthetic_model_smoke_archive(
                    malformed_archive, source_revision
                )

    def test_targeted_manifest_registration_uses_the_ui(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        flow = source.split("def check_research_models(", 1)[1].split("\ndef main(", 1)[0]
        registration_end = (
            'with page.expect_response(\n'
            '                lambda response: response.url.endswith("/api/training-results/import")'
        )
        registration = flow.split(
            "manifest_sha256 = hashlib.sha256(comparison_manifest).hexdigest()", 1
        )[1].split(registration_end, 1)[0]
        for expected in (
            '"/api/training-dataset-manifests"',
            '"region", name="Training manifest registration"',
            '"#training-result-manifest"',
            'set_input_files(str(manifest_path))',
            'name="Register matching manifest"',
            'registered_manifest.value.status != 201',
            'registered_manifest.value.json().get("sha256") != manifest_sha256',
        ):
            self.assertIn(expected, registration)
        self.assertNotIn("page.request.post(", registration)

    def test_synthetic_model_comparison_allows_only_selected_hpo_sidecars(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "comparison"
            dataset = output / "dataset"
            dataset.mkdir(parents=True)
            bars = b"bars"
            eligibility = b"eligibility"
            (dataset / "bars.parquet").write_bytes(bars)
            (dataset / "eligibility.parquet").write_bytes(eligibility)
            manifest = {
                "files": {
                    "bars.parquet": hashlib.sha256(bars).hexdigest(),
                    "eligibility.parquet": hashlib.sha256(eligibility).hexdigest(),
                }
            }
            (output / "dataset-manifest.json").write_text(json.dumps(manifest))
            source_revision = "a" * 40
            (output / "source-revision.txt").write_text(source_revision + "\n")
            candidate_settings = {"alpha": 0.5}
            candidate_bytes = b'[{"model": "ridge", "alpha": 0.5}]'
            search_report = {
                "trials": [{"settings": candidate_settings}],
                "best_settings": candidate_settings,
            }
            for name, content in (
                ("training-job.json", _synthetic_ridge_job_bundle()),
                ("model.qmodel", b"model"),
                ("training-result.json", b"{}"),
                ("model-comparison.json", b"{}"),
                ("hyperparameter-search.json", json.dumps(search_report).encode()),
                ("hyperparameter-candidates.json", candidate_bytes),
            ):
                (output / name).write_bytes(content)

            workflows = ModuleType("colab_workflows")
            workflows._validate_training_outputs = lambda *args: None
            with patch.dict("sys.modules", {"colab_workflows": workflows}):
                loaded = TARGETED.load_synthetic_model_comparison(
                    output, source_revision, allow_hyperparameter_search=True
                )
                self.assertEqual(loaded[0], b"model")
                candidates_path = output / "hyperparameter-candidates.json"
                self.assertEqual(candidates_path.read_bytes(), candidate_bytes)
                candidates_path.write_text('[{"model":"lightgbm","alpha":0.5}]')
                with self.assertRaisesRegex(ValueError, "does not match registered model type"):
                    TARGETED.load_synthetic_model_comparison(
                        output, source_revision, allow_hyperparameter_search=True
                    )
                candidates_path.write_text('[{"model":[],"alpha":0.5}]')
                with self.assertRaisesRegex(
                    ValueError, "candidate model must be ridge or lightgbm"
                ):
                    TARGETED.load_synthetic_model_comparison(
                        output, source_revision, allow_hyperparameter_search=True
                    )
                candidates_path.write_bytes(candidate_bytes)
                with self.assertRaisesRegex(ValueError, "unexpected files"):
                    TARGETED.load_synthetic_model_comparison(output, source_revision)
                candidates_path.unlink()
                TARGETED.load_synthetic_model_comparison(
                    output, source_revision, allow_hyperparameter_search=True
                )

                (output / "unexpected.txt").write_text("extra")
                with self.assertRaisesRegex(ValueError, "unexpected files"):
                    TARGETED.load_synthetic_model_comparison(
                        output, source_revision, allow_hyperparameter_search=True
                    )
                (output / "unexpected.txt").unlink()
                (output / "training-result.json").unlink()
                with self.assertRaisesRegex(ValueError, "unexpected files"):
                    TARGETED.load_synthetic_model_comparison(
                        output, source_revision, allow_hyperparameter_search=True
                    )

    def test_model_bundle_output_option_and_receipt_fields(self):
        args = SMOKE.parse_args(["--model-backtest-bundle-archive", "/tmp/quantlab-evidence.zip"])
        self.assertEqual(args.model_backtest_bundle_archive, "/tmp/quantlab-evidence.zip")
        source_sha = "a" * 40
        bundle_sha = hashlib.sha256(b"bundle").hexdigest()
        receipt = SMOKE.model_backtest_receipt(source_sha, bundle_sha, 23, "b" * 64, "c" * 64)
        self.assertEqual(
            receipt,
            {
                "source_sha": source_sha,
                "bundle_source_sha": source_sha,
                "bundle_sha256": bundle_sha,
                "synthetic_holdout_start": SMOKE.SMOKE_HOLDOUT_START.isoformat(),
                "synthetic_holdout_end": SMOKE.SMOKE_HOLDOUT_END.isoformat(),
                "backtest_job_id": 23,
                "run_id": "b" * 64,
                "input_bars_sha256": "c" * 64,
                "synthetic_only": True,
                "performance_claim": False,
            },
        )
        self.assertEqual(json.loads(json.dumps(receipt)), receipt)

    def test_external_service_mode_requires_loopback_and_temporary_data_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary) / "quantlab-disposable"
            args = SMOKE.parse_args(
                ["--base-url", "http://127.0.0.1:9010/", "--data-dir", str(data_dir)]
            )
            self.assertEqual(args.base_url, "http://127.0.0.1:9010")
            self.assertEqual(args.data_dir, str(data_dir.resolve()))
            for invalid in (
                ["--base-url", "http://example.com:9010", "--data-dir", str(data_dir)],
                ["--base-url", "http://127.0.0.1:9010/api", "--data-dir", str(data_dir)],
                ["--base-url", "http://127.0.0.1:99999", "--data-dir", str(data_dir)],
                ["--base-url", "http://127.0.0.1:9010"],
                ["--data-dir", str(data_dir)],
                [
                    "--base-url",
                    "http://127.0.0.1:9010",
                    "--data-dir",
                    str(Path.cwd() / "application-support"),
                ],
            ):
                with self.subTest(args=invalid), self.assertRaises(SystemExit):
                    SMOKE.parse_args(invalid)

    def test_external_service_restart_remains_a_noop_without_focused_cli(self):
        with patch.object(SMOKE.subprocess, "run") as run:
            self.assertIsNone(
                SMOKE.restart_smoke_api(None, env={}, log_path=Path("unused.log"))
            )
        run.assert_not_called()
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("if not external:\n                process = subprocess.Popen(", source)
        self.assertIn("if process is not None and process.poll() is None:", source)

    def test_packaged_service_restart_uses_cli_with_disposable_data_dir_and_waits_for_health(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log_path = root / "browser-smoke.log"
            env = {
                "QUANTLAB_DATA_DIR": str(root / "data"),
                "QUANTLAB_STATIC_DIR": str(root / "checkout-export"),
            }
            service_cli_path, packaged_static_dir = make_packaged_service_cli(
                root / "package", "a" * 40
            )
            service_cli = str(service_cli_path)
            with (
                patch.object(SMOKE, "BASE_URL", f"http://{SMOKE.HOST}:{SMOKE.PORT}"),
                patch.object(SMOKE.subprocess, "run") as run,
                patch.object(SMOKE, "urlopen") as urlopen,
            ):
                run.return_value.returncode = 0
                urlopen.return_value.__enter__.return_value.status = 200
                self.assertIsNone(
                    SMOKE.restart_smoke_api(
                        None,
                        env=env,
                        log_path=log_path,
                        service_cli=service_cli,
                    )
                )

            self.assertEqual(
                [call.args[0] for call in run.call_args_list],
                [[service_cli, "stop"], [service_cli, "start"]],
            )
            for call in run.call_args_list:
                self.assertEqual(call.kwargs["cwd"], SMOKE.ROOT)
                self.assertEqual(
                    call.kwargs["env"]["QUANTLAB_DATA_DIR"], env["QUANTLAB_DATA_DIR"]
                )
                self.assertEqual(
                    call.kwargs["env"]["QUANTLAB_STATIC_DIR"],
                    str(packaged_static_dir.resolve()),
                )
                self.assertNotIn("start_new_session", call.kwargs)
            urlopen.assert_called_once_with(
                f"http://{SMOKE.HOST}:{SMOKE.PORT}/api/health", timeout=1
            )
            log = log_path.read_text(encoding="utf-8")
            self.assertIn(f"$ {service_cli} stop\n", log)
            self.assertIn(f"$ {service_cli} start\n", log)

    def test_external_service_requires_matching_revision_and_data_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            expected = Path(temporary) / "quantlab-disposable"
            revision = "a" * 40
            diagnostics = {"code_revision": revision, "data_dir": str(expected)}
            SMOKE.validate_external_diagnostics(diagnostics, expected, revision)
            with self.assertRaisesRegex(SystemExit, "does not match the smoke checkout"):
                SMOKE.validate_external_diagnostics(
                    {**diagnostics, "code_revision": "b" * 40}, expected, revision
                )
            with self.assertRaises(SystemExit):
                SMOKE.validate_external_diagnostics(
                    {"data_dir": str(expected)}, expected, revision
                )
            other = Path(temporary) / "other"
            with self.assertRaisesRegex(SystemExit, "refusing to write smoke fixtures"):
                SMOKE.validate_external_diagnostics(
                    {"code_revision": revision, "data_dir": str(other)}, expected, revision
                )
            with self.assertRaises(SystemExit):
                SMOKE.validate_external_diagnostics(
                    {"code_revision": revision, "data_dir": None}, expected, revision
                )

    def test_external_service_settings_accept_saved_token_and_label_mode(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('page.get_by_text("API TOKEN", exact=True).wait_for()', source)
        self.assertIn(
            "if not external:\n                            page.locator("
            '"dt:has-text(\'API TOKEN\') + dd").get_by_text(',
            source,
        )
        self.assertIn('"External-service browser smoke"', source)
        self.assertIn('"Colab browser smoke"', source)

    def test_evidence_archive_bundle_validation_reads_exact_bytes_without_extraction(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = Path(temporary) / "evidence.zip"
            self.assertEqual(
                SMOKE.VERTICAL_MODEL_SOURCE_SHA,
                "1e355441ee2f9c2c32a79dcd1dc3709234bcccbf",
            )
            self.assertEqual(
                SMOKE.VERTICAL_MODEL_BUNDLE_SHA256,
                "41a1321b961eaf0134b9d0f56ca79949a7f0f656c067c4ce035e49c23a8df43f",
            )
            self.assertEqual(SMOKE.VERTICAL_MODEL_HOLDOUT_START, date(2023, 5, 9))
            self.assertEqual(SMOKE.VERTICAL_MODEL_HOLDOUT_END, date(2023, 6, 26))
            model_bytes = io.BytesIO()
            with SMOKE.zipfile.ZipFile(model_bytes, "w") as model_zip:
                model_zip.writestr(
                    "manifest.json",
                    json.dumps({"source_revision": SMOKE.VERTICAL_MODEL_SOURCE_SHA}),
                )
                model_zip.writestr(
                    "training.json",
                    json.dumps(
                        {
                            "training_job": {
                                "dataset": {
                                    "holdout_start": SMOKE.VERTICAL_MODEL_HOLDOUT_START.isoformat(),
                                    "holdout_end": SMOKE.VERTICAL_MODEL_HOLDOUT_END.isoformat(),
                                    "provider": "synthetic",
                                }
                            }
                        }
                    ),
                )
            bundle = model_bytes.getvalue()
            with SMOKE.zipfile.ZipFile(archive_path, "w") as evidence:
                evidence.writestr("model.qmodel", bundle)
            with (
                patch.object(
                    SMOKE, "VERTICAL_MODEL_BUNDLE_SHA256", hashlib.sha256(bundle).hexdigest()
                ),
            ):
                self.assertEqual(
                    SMOKE.model_bundle_from_evidence_archive(str(archive_path)), bundle
                )
                with self.assertRaisesRegex(ValueError, "provenance"):
                    with patch.object(SMOKE, "VERTICAL_MODEL_SOURCE_SHA", "d" * 40):
                        SMOKE.model_bundle_from_evidence_archive(str(archive_path))
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    with patch.object(SMOKE, "VERTICAL_MODEL_BUNDLE_SHA256", "d" * 64):
                        SMOKE.model_bundle_from_evidence_archive(str(archive_path))
            self.assertEqual(list(Path(temporary).iterdir()), [archive_path])
            receipt = SMOKE.model_backtest_receipt(
                "f" * 40,
                SMOKE.VERTICAL_MODEL_BUNDLE_SHA256,
                23,
                "b" * 64,
                "c" * 64,
                SMOKE.VERTICAL_MODEL_HOLDOUT_START,
                SMOKE.VERTICAL_MODEL_HOLDOUT_END,
                SMOKE.VERTICAL_MODEL_SOURCE_SHA,
            )
            self.assertEqual(receipt["bundle_source_sha"], SMOKE.VERTICAL_MODEL_SOURCE_SHA)
            self.assertEqual(
                (
                    receipt["synthetic_holdout_start"],
                    receipt["synthetic_holdout_end"],
                ),
                ("2023-05-09", "2023-06-26"),
            )
            link_path = Path(temporary) / "linked.zip"
            link_path.symlink_to(archive_path)
            with self.assertRaisesRegex(ValueError, "non-symlink"):
                SMOKE.model_bundle_from_evidence_archive(str(link_path))

    def test_source_bound_ridge_archive_accepts_matching_provenance_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive_path = Path(temporary) / "source-bound-ridge.zip"
            source_sha = "a" * 40
            dataset_manifest = {
                "format": "quantlab-synthetic-training-dataset-v1",
                "provider": "synthetic",
                "eligibility_source": "all non-benchmark generated symbols per session",
                "generator": {
                    "name": "quantlab_core.synthetic_daily_bars",
                    "seed": 42,
                    "symbols": ["SPY", "XLF"],
                    "sessions": ["2023-05-09", "2023-06-26"],
                    "eligibility_policy": "all_non_benchmark_symbols_each_session",
                },
                "files": {"bars.parquet": "c" * 64, "eligibility.parquet": "d" * 64},
            }
            dataset_manifest_bytes = (
                json.dumps(
                    dataset_manifest, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                + "\n"
            ).encode("utf-8")
            fixture_sha = hashlib.sha256(dataset_manifest_bytes).hexdigest()

            def write_archive(
                *,
                result_changes=None,
                corrupt_model_file=False,
                archived_dataset_manifest=None,
                omit_dataset_manifest=False,
                training_manifest_sha=None,
                omit_training_job_digest=False,
                training_job_digest=None,
                model_bundle_format="quantlab-model-bundle-v2",
                created_at=None,
            ):
                archived_dataset_manifest = (
                    dataset_manifest_bytes
                    if archived_dataset_manifest is None
                    else archived_dataset_manifest
                )
                training_job = {
                    "dataset": {
                        "provider": "synthetic",
                        "manifest_sha256": training_manifest_sha or fixture_sha,
                        "holdout_start": "2023-05-09",
                        "holdout_end": "2023-06-26",
                    }
                }
                model_files = {
                    "training.json": json.dumps(
                        {"training_job": training_job}
                    ).encode(),
                    "ridge.json": b'{"alpha":1.0}',
                    "references.json": b'{"rows":[],"predictions":[]}',
                }
                manifest = {
                    "format": model_bundle_format,
                    "model_type": "ridge",
                    "target": "absolute_five_session_open_to_open_return",
                    "source_revision": source_sha,
                    "checksums": {
                        name: hashlib.sha256(content).hexdigest()
                        for name, content in model_files.items()
                    },
                }
                if created_at is not None:
                    manifest["created_at"] = created_at
                if not omit_training_job_digest:
                    canonical_training_job = (
                        json.dumps(
                            training_job,
                            sort_keys=True,
                            separators=(",", ":"),
                            allow_nan=False,
                        )
                        + "\n"
                    ).encode("utf-8")
                    manifest["training_job_sha256"] = (
                        hashlib.sha256(canonical_training_job).hexdigest()
                        if training_job_digest is None
                        else training_job_digest
                    )
                model_bytes = io.BytesIO()
                with SMOKE.zipfile.ZipFile(model_bytes, "w") as model_zip:
                    model_zip.writestr("manifest.json", json.dumps(manifest))
                    for name, content in model_files.items():
                        model_zip.writestr(
                            name,
                            b'{"alpha":2.0}'
                            if corrupt_model_file and name == "ridge.json"
                            else content,
                        )
                bundle = model_bytes.getvalue()
                result = {
                    "format": "quantlab-synthetic-model-smoke-v1",
                    "source_sha": source_sha,
                    "model_bundle_sha256": hashlib.sha256(bundle).hexdigest(),
                    "model_type": "ridge",
                    "target": "absolute_five_session_open_to_open_return",
                    "synthetic_fixture_manifest_sha256": fixture_sha,
                    "synthetic_only": True,
                    "performance_claim": False,
                }
                result.update(result_changes or {})
                with SMOKE.zipfile.ZipFile(archive_path, "w") as evidence:
                    evidence.writestr("model.qmodel", bundle)
                    evidence.writestr("smoke-result.json", json.dumps(result))
                    if not omit_dataset_manifest:
                        evidence.writestr(
                            "dataset-manifest.json", archived_dataset_manifest
                        )
                return result["model_bundle_sha256"]

            expected_bundle_sha256 = write_archive()
            (
                bundle,
                actual_source,
                holdout_start,
                holdout_end,
                actual_dataset_manifest,
                actual_fixture_sha,
            ) = (
                SMOKE.source_bound_model_evidence_from_archive(
                    str(archive_path), source_sha, expected_bundle_sha256
                )
            )
            self.assertEqual(len(hashlib.sha256(bundle).hexdigest()), 64)
            self.assertEqual(actual_source, source_sha)
            self.assertEqual((holdout_start, holdout_end), (date(2023, 5, 9), date(2023, 6, 26)))
            self.assertEqual(actual_dataset_manifest, dataset_manifest)
            self.assertEqual(actual_fixture_sha, fixture_sha)
            legacy_bundle_sha256 = write_archive(
                omit_training_job_digest=True,
                model_bundle_format="quantlab-model-bundle-v1",
                created_at="2024-01-02T00:00:00+00:00",
            )
            (
                legacy_bundle,
                legacy_source,
                legacy_holdout_start,
                legacy_holdout_end,
                legacy_dataset_manifest,
                legacy_fixture_sha,
            ) = SMOKE.source_bound_model_evidence_from_archive(
                str(archive_path), source_sha, legacy_bundle_sha256
            )
            self.assertEqual(
                hashlib.sha256(legacy_bundle).hexdigest(), legacy_bundle_sha256
            )
            self.assertEqual(legacy_source, source_sha)
            self.assertEqual(
                (legacy_holdout_start, legacy_holdout_end),
                (date(2023, 5, 9), date(2023, 6, 26)),
            )
            self.assertEqual(legacy_dataset_manifest, dataset_manifest)
            self.assertEqual(legacy_fixture_sha, fixture_sha)
            receipt = SMOKE.model_backtest_receipt(
                "c" * 40,
                expected_bundle_sha256,
                17,
                "run-id",
                "d" * 64,
                bundle_source_sha=actual_source,
                dataset_manifest_sha256=actual_fixture_sha,
            )
            self.assertEqual(receipt["source_sha"], "c" * 40)
            self.assertEqual(receipt["bundle_source_sha"], source_sha)
            self.assertEqual(receipt["dataset_manifest_sha256"], fixture_sha)

            for digest_options, expected_error in (
                ({"omit_training_job_digest": True}, "training job digest is invalid"),
                (
                    {"training_job_digest": "0" * 64},
                    "training job digest does not match",
                ),
                (
                    {"training_job_digest": "A" * 64},
                    "training job digest is invalid",
                ),
            ):
                with self.subTest(digest_options=digest_options):
                    actual_bundle_sha256 = write_archive(**digest_options)
                    with self.assertRaisesRegex(ValueError, expected_error):
                        SMOKE.source_bound_model_evidence_from_archive(
                            str(archive_path), source_sha, actual_bundle_sha256
                        )

            for changes, corrupt, expected_error in (
                ({"source_sha": "c" * 40}, False, "provenance or bundle hash"),
                ({"model_bundle_sha256": "d" * 64}, False, "provenance or bundle hash"),
                ({"synthetic_only": False}, False, "provenance or bundle hash"),
                ({"performance_claim": True}, False, "provenance or bundle hash"),
                ({}, True, "checksum validation failed"),
            ):
                with self.subTest(changes=changes, corrupt=corrupt):
                    actual_bundle_sha256 = write_archive(
                        result_changes=changes, corrupt_model_file=corrupt
                    )
                    with self.assertRaisesRegex(ValueError, expected_error):
                        SMOKE.source_bound_model_evidence_from_archive(
                            str(archive_path),
                            source_sha,
                            actual_bundle_sha256 if corrupt else expected_bundle_sha256,
                        )

            modified_dataset_manifest = {
                **dataset_manifest,
                "generator": {**dataset_manifest["generator"], "seed": 43},
            }
            modified_dataset_manifest_bytes = (
                json.dumps(
                    modified_dataset_manifest,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
            for case, archive_changes in (
                ("missing dataset manifest", {"omit_dataset_manifest": True}),
                (
                    "duplicate JSON key",
                    {"archived_dataset_manifest": b'{"provider":"synthetic","provider":"other"}\n'},
                ),
                (
                    "noncanonical JSON",
                    {"archived_dataset_manifest": json.dumps(dataset_manifest).encode("utf-8")},
                ),
                (
                    "modified manifest",
                    {"archived_dataset_manifest": modified_dataset_manifest_bytes},
                ),
                ("training manifest SHA mismatch", {"training_manifest_sha": "e" * 64}),
            ):
                with self.subTest(case=case):
                    actual_bundle_sha256 = write_archive(**archive_changes)
                    with self.assertRaises(ValueError):
                        SMOKE.source_bound_model_evidence_from_archive(
                            str(archive_path), source_sha, actual_bundle_sha256
                        )
            write_archive()
            with self.assertRaisesRegex(ValueError, "provenance or bundle hash"):
                SMOKE.source_bound_model_evidence_from_archive(
                    str(archive_path), source_sha, "c" * 64
                )
            with self.assertRaisesRegex(ValueError, "expected model source SHA"):
                SMOKE.source_bound_model_evidence_from_archive(
                    str(archive_path), "not-a-full-sha", expected_bundle_sha256
                )

    def test_pinned_native_t061_training_export_parses_without_smoke_receipt(self):
        archive_path = (
            SCRIPT.parents[1]
            / "artifacts/colab/verification"
            / "t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf-20261027T010712Z-2f5b7276"
            / "quantlab-t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf.zip"
        )
        with SMOKE.zipfile.ZipFile(archive_path) as evidence:
            self.assertNotIn("smoke-result.json", evidence.namelist())
        (
            bundle,
            source_sha,
            holdout_start,
            holdout_end,
            dataset_manifest,
            dataset_manifest_sha256,
        ) = SMOKE.source_bound_model_evidence_from_archive(
            str(archive_path),
            SMOKE.VERTICAL_MODEL_SOURCE_SHA,
            SMOKE.VERTICAL_MODEL_BUNDLE_SHA256,
        )

        self.assertEqual(hashlib.sha256(bundle).hexdigest(), SMOKE.VERTICAL_MODEL_BUNDLE_SHA256)
        self.assertEqual(source_sha, SMOKE.VERTICAL_MODEL_SOURCE_SHA)
        self.assertEqual(
            (holdout_start, holdout_end),
            (SMOKE.VERTICAL_MODEL_HOLDOUT_START, SMOKE.VERTICAL_MODEL_HOLDOUT_END),
        )
        self.assertEqual(dataset_manifest["provider"], "synthetic")
        self.assertEqual(
            dataset_manifest_sha256,
            "cc382d01ffd6015ff10f3f0d481f1da230de691ca0b5fb6f2efb0152155c97de",
        )

    def test_native_t061_archive_is_parsed_from_the_hashed_bytes(self):
        source_archive = (
            SCRIPT.parents[1]
            / "artifacts/colab/verification"
            / "t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf-20261027T010712Z-2f5b7276"
            / "quantlab-t061-1e355441ee2f9c2c32a79dcd1dc3709234bcccbf.zip"
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_path = Path(temporary_directory) / "native.zip"
            archive_path.write_bytes(source_archive.read_bytes())
            original_zipfile = SMOKE.zipfile.ZipFile
            replaced = False

            def replace_archive_after_parsing(file, *args, **kwargs):
                nonlocal replaced
                evidence = original_zipfile(file, *args, **kwargs)
                if not replaced:
                    archive_path.write_bytes(b"replacement archive")
                    replaced = True
                return evidence

            with patch.object(SMOKE.zipfile, "ZipFile", side_effect=replace_archive_after_parsing):
                bundle, *_ = SMOKE.source_bound_model_evidence_from_archive(
                    str(archive_path),
                    SMOKE.VERTICAL_MODEL_SOURCE_SHA,
                    SMOKE.VERTICAL_MODEL_BUNDLE_SHA256,
                )
            self.assertTrue(replaced)
            self.assertEqual(archive_path.read_bytes(), b"replacement archive")
            self.assertEqual(
                hashlib.sha256(bundle).hexdigest(), SMOKE.VERTICAL_MODEL_BUNDLE_SHA256
            )

    def test_registered_ridge_mode_routes_separately_from_legacy_full_smoke(self):
        model_source_sha = "a" * 40
        model_bundle_sha256 = "b" * 64
        focused = SMOKE.parse_args(
            [
                "--registered-ridge-backtest-only",
                "--model-backtest-bundle-archive",
                "/tmp/ridge-smoke.zip",
                "--model-source-sha",
                model_source_sha,
                "--model-bundle-sha256",
                model_bundle_sha256,
            ]
        )
        self.assertTrue(focused.registered_ridge_backtest_only)
        self.assertEqual(focused.model_source_sha, model_source_sha)
        self.assertEqual(focused.model_bundle_sha256, model_bundle_sha256)
        legacy = SMOKE.parse_args(
            ["--model-backtest-bundle-archive", "/tmp/t061-evidence.zip"]
        )
        self.assertFalse(legacy.registered_ridge_backtest_only)
        with self.assertRaises(SystemExit):
            SMOKE.parse_args(["--registered-ridge-backtest-only"])
        with self.assertRaises(SystemExit):
            SMOKE.parse_args(
                [
                    "--registered-ridge-backtest-only",
                    "--model-backtest-bundle-archive",
                    "/tmp/ridge-smoke.zip",
                    "--model-source-sha",
                    model_source_sha,
                ]
            )
        with tempfile.TemporaryDirectory() as temporary:
            app_source_sha = "c" * 40
            service_cli, _ = make_packaged_service_cli(Path(temporary), app_source_sha)
            external_args = [
                "--registered-ridge-backtest-only",
                "--model-backtest-bundle-archive",
                "/tmp/ridge-smoke.zip",
                "--model-source-sha",
                model_source_sha,
                "--model-bundle-sha256",
                model_bundle_sha256,
                "--base-url",
                f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                "--data-dir",
                str(Path(temporary) / "quantlab-disposable"),
            ]
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(external_args, source_revision=app_source_sha)
            packaged = SMOKE.parse_args(
                external_args
                + ["--service-cli", str(service_cli)],
                source_revision=app_source_sha,
            )
            self.assertTrue(packaged.registered_ridge_backtest_only)
            self.assertEqual(Path(packaged.service_cli), service_cli.resolve())
        main = SCRIPT.read_text(encoding="utf-8").split("def main()", 1)[1]
        focused_route = main.split("if args.registered_ridge_backtest_only:", 1)[1].split(
            "alpaca_snapshot_response", 1
        )[0]
        self.assertIn("run_registered_ridge_backtest(", focused_route)
        self.assertIn("return", focused_route)

    def test_t048_mode_requires_a_current_packaged_service_and_isolated_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            app_source_sha = "e" * 40
            internal = SMOKE.parse_args(
                ["--t048-backtest-job-lifecycle-only"],
                source_revision=app_source_sha,
            )
            self.assertTrue(internal.t048_backtest_job_lifecycle_only)
            self.assertIsNone(internal.base_url)
            self.assertIsNone(internal.data_dir)
            self.assertIsNone(internal.service_cli)

            service_cli, _ = make_packaged_service_cli(Path(temporary) / "package", app_source_sha)
            base_args = [
                "--t048-backtest-job-lifecycle-only",
                "--base-url",
                f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                "--data-dir",
                str(Path(temporary) / "quantlab-disposable"),
            ]
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(base_args, source_revision=app_source_sha)
            packaged = SMOKE.parse_args(
                base_args + ["--service-cli", str(service_cli)],
                source_revision=app_source_sha,
            )
            self.assertTrue(packaged.t048_backtest_job_lifecycle_only)
            self.assertEqual(Path(packaged.service_cli), service_cli.resolve())
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(
                    base_args
                    + [
                        "--service-cli",
                        str(service_cli),
                        "--registered-ridge-backtest-only",
                    ],
                    source_revision=app_source_sha,
                )

        main = SCRIPT.read_text(encoding="utf-8").split("def main()", 1)[1]
        focused_route = main.split(
            "if (\n                            args.t048_backtest_job_lifecycle_only", 1
        )[1].split("if args.registered_ridge_backtest_only:", 1)[0]
        self.assertIn("run_t048_backtest_job_lifecycle(", focused_route)
        self.assertIn("return", focused_route)

    def test_service_cli_requires_the_exact_regular_executable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app_source_sha = "d" * 40
            valid_cli, _ = make_packaged_service_cli(root / "package", app_source_sha)
            data_dir = root / "quantlab-disposable"
            arguments = [
                "--base-url",
                f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                "--data-dir",
                str(data_dir),
                "--service-cli",
            ]
            wrong_cli = root / "quantlab"
            wrong_cli.write_text("#!/bin/sh\n", encoding="utf-8")
            wrong_cli.chmod(0o755)
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(
                    arguments + [str(wrong_cli)], source_revision=app_source_sha
                )

            symlink_cli = root / "quantlab-link"
            symlink_cli.symlink_to(valid_cli)
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(
                    arguments + [str(symlink_cli)], source_revision=app_source_sha
                )

            with patch.object(SMOKE.os, "access", return_value=False):
                with self.assertRaises(SystemExit):
                    SMOKE.parse_args(
                        arguments + [str(valid_cli)], source_revision=app_source_sha
                    )
            wrong_port = list(arguments)
            wrong_port[1] = "http://127.0.0.1:9010"
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(
                    wrong_port + [str(valid_cli)], source_revision=app_source_sha
                )

    def test_service_cli_requires_valid_installed_manifest_matching_checkout_sha(self):
        with tempfile.TemporaryDirectory() as temporary:
            app_source_sha = "e" * 40
            service_cli, static_dir = make_packaged_service_cli(Path(temporary), app_source_sha)
            arguments = [
                "--base-url",
                f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                "--data-dir",
                str(Path(temporary) / "data"),
                "--service-cli",
                str(service_cli),
            ]
            parsed = SMOKE.parse_args(arguments, source_revision=app_source_sha)
            self.assertEqual(parsed.service_cli, str(service_cli.resolve()))

            checkout_cli_args = list(arguments)
            checkout_cli_args[-1] = str(SMOKE.ROOT / "scripts" / "quantlab")
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(checkout_cli_args, source_revision=app_source_sha)

            with self.assertRaises(SystemExit):
                SMOKE.parse_args(arguments, source_revision="f" * 40)

            (static_dir / "index.html").write_text("modified export", encoding="utf-8")
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(arguments, source_revision=app_source_sha)

    def test_service_cli_package_root_must_be_under_os_temporary_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            service_cli, _ = make_packaged_service_cli(
                Path(temporary) / "package", "a" * 40
            )
            with (
                patch.object(
                    SMOKE.tempfile,
                    "gettempdir",
                    return_value=str(Path(temporary) / "unrelated-temp-root"),
                ),
                self.assertRaisesRegex(ValueError, "under the OS temporary directory"),
            ):
                SMOKE.validate_packaged_service_cli(str(service_cli), "a" * 40)

    def test_t042_packaged_mode_requires_a_valid_package_and_owns_its_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            source_sha = "b" * 40
            service_cli, _ = make_packaged_service_cli(Path(temporary) / "package", source_sha)
            parsed = SMOKE.parse_args(
                ["--t042-packaged-only", "--service-cli", str(service_cli)],
                source_revision=source_sha,
            )
            self.assertTrue(parsed.t042_packaged_only)
            self.assertIsNone(parsed.base_url)
            self.assertIsNone(parsed.data_dir)
            self.assertEqual(Path(parsed.service_cli), service_cli.resolve())
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(["--t042-packaged-only"], source_revision=source_sha)
            with self.assertRaises(SystemExit):
                SMOKE.parse_args(
                    [
                        "--t042-packaged-only",
                        "--service-cli",
                        str(service_cli),
                        "--base-url",
                        f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                        "--data-dir",
                        str(Path(temporary) / "data"),
                    ],
                    source_revision=source_sha,
                )

            run_directory = Path(temporary) / "owned-run"
            run_directory.mkdir()
            data_dir, home_dir = SMOKE.prepare_t042_packaged_directories(
                run_directory, service_cli.parent.parent
            )
            self.assertEqual(data_dir, run_directory.resolve() / "data")
            self.assertEqual(home_dir, run_directory.resolve() / "home")
            self.assertEqual(list(data_dir.iterdir()), [])
            self.assertTrue(data_dir.is_relative_to(Path(temporary).resolve()))
            self.assertTrue(home_dir.is_relative_to(Path(temporary).resolve()))
            self.assertFalse(data_dir.is_relative_to(service_cli.parent.parent.resolve()))
            self.assertFalse(home_dir.is_relative_to(service_cli.parent.parent.resolve()))

    def test_t042_service_cli_timeout_terminates_and_reaps_only_its_session(self):
        with tempfile.TemporaryDirectory() as temporary:
            log_path = Path(temporary) / "service.log"
            process = SimpleNamespace(pid=4321)
            process.wait = unittest.mock.Mock(
                side_effect=[
                    subprocess.TimeoutExpired(["quantlab", "stop"], 1),
                    None,
                    None,
                ]
            )
            kill_calls = []

            def killpg(pgid, signum):
                kill_calls.append((pgid, signum))
                raise ProcessLookupError

            with (
                patch.object(SMOKE.subprocess, "Popen", return_value=process) as popen,
                patch.object(SMOKE.os, "killpg", side_effect=killpg),
                patch.object(SMOKE, "T042_SERVICE_COMMAND_TIMEOUT_SECONDS", 1),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                SMOKE.run_packaged_service_cli(
                    "/temporary/QuantLab/scripts/quantlab",
                    "stop",
                    env={},
                    log_path=log_path,
                    start_new_session=True,
                )

            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            self.assertEqual(
                kill_calls,
                [
                    (4321, SMOKE.process_signal.SIGTERM),
                    (4321, 0),
                    (4321, SMOKE.process_signal.SIGKILL),
                ],
            )
            self.assertEqual(process.wait.call_args.kwargs["timeout"], 3)

    def test_t042_status_timeout_kills_disposable_child_process_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            service_cli = root / "quantlab"
            child_lock_file = root / "child.lock"
            service_pid_file = root / "service.pid"
            child_group_file = root / "child.pgrp"
            child_code = (
                "import fcntl, os, signal, time; "
                f"lock = open({str(child_lock_file)!r}, 'w'); "
                "fcntl.flock(lock.fileno(), fcntl.LOCK_EX); "
                f"open({str(child_group_file)!r}, 'w').write(str(os.getpgrp())); "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "time.sleep(60)"
            )
            service_cli.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys, time\n"
                f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
                f"open({str(service_pid_file)!r}, 'w').write(str(__import__('os').getpid()))\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )
            service_cli.chmod(0o755)
            original_killpg = os.killpg
            kill_calls = []

            def killpg(pgid, signum):
                kill_calls.append((pgid, signum))
                return original_killpg(pgid, signum)

            parent_lock = child_lock_file.open("w")
            with (
                patch.object(SMOKE, "T042_SERVICE_COMMAND_TIMEOUT_SECONDS", 1.5),
                patch.object(SMOKE, "T042_SERVICE_COMMAND_TERM_GRACE_SECONDS", 0.1),
                patch.object(SMOKE, "T042_SERVICE_COMMAND_REAP_TIMEOUT_SECONDS", 1),
                patch.object(SMOKE.os, "killpg", side_effect=killpg),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                SMOKE.run_t042_packaged_status(
                    str(service_cli), env=os.environ.copy(), log_path=root / "log"
                )

            service_pid = int(service_pid_file.read_text(encoding="ascii"))
            self.assertEqual(child_group_file.read_text(encoding="ascii"), str(service_pid))
            self.assertEqual(kill_calls[0], (service_pid, SMOKE.process_signal.SIGTERM))
            self.assertIn((service_pid, SMOKE.process_signal.SIGKILL), kill_calls)
            self.assertEqual(kill_calls[-1], (service_pid, 0))
            try:
                fcntl.flock(parent_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.fail("child still holds its lock after process-group cleanup")
            finally:
                parent_lock.close()

    def test_t042_status_preserves_stopped_output_and_nonzero_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            service_cli = Path(temporary) / "quantlab"
            service_cli.write_text(
                "#!/bin/sh\nprintf 'stopped\\n'\nexit 1\n", encoding="utf-8"
            )
            service_cli.chmod(0o755)

            result = SMOKE.run_t042_packaged_status(
                str(service_cli),
                env=os.environ.copy(),
                log_path=Path(temporary) / "log",
            )

            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout.strip(), "stopped")

    def test_t042_packaged_environment_and_lifecycle_are_sanitized_and_ordered(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_directory, app_root, data_dir, home_dir = self._t042_lifecycle_paths(root)
            source_sha = "c" * 40
            base_url = f"http://{SMOKE.HOST}:{SMOKE.PORT}"
            log_path = run_directory / "service.log"
            credential_values = {
                name: "synthetic-secret" for name in SMOKE._PACKAGED_CREDENTIAL_ENV
            }
            events = []
            service_envs = []
            with patch.dict(SMOKE.os.environ, credential_values, clear=True):
                env = SMOKE.t042_packaged_environment(
                    source_revision=source_sha,
                    base_url=base_url,
                    data_dir=data_dir,
                    home_dir=home_dir,
                    static_dir=app_root / "apps" / "web" / "out",
                )
            for name in SMOKE._PACKAGED_CREDENTIAL_ENV:
                self.assertNotIn(name, env)
            self.assertEqual(env["QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS"], "1")
            self.assertEqual(env["HOME"], str(home_dir))
            self.assertEqual(env["QUANTLAB_DATA_DIR"], str(data_dir))
            self.assertEqual(
                env["QUANTLAB_STATIC_DIR"], str(app_root / "apps" / "web" / "out")
            )

            def run_cli(
                _service_cli,
                action,
                *,
                env: dict[str, str],
                log_path: Path,
                start_new_session: bool = False,
            ):
                events.append(action)
                service_envs.append(env)

            def validate(_base_url, _data_dir, _source_revision):
                events.append("diagnostics")

            def acceptance():
                events.append("acceptance")
                return "accepted"

            def status(*_args, **_kwargs):
                events.append("status")
                return SimpleNamespace(returncode=1, stdout="stopped\n")

            with (
                patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                patch.object(SMOKE, "validate_external_service", side_effect=validate),
                patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
            ):
                result = SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision=source_sha,
                    base_url=base_url,
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env=env,
                    log_path=log_path,
                    acceptance=acceptance,
                )

            self.assertEqual(result, "accepted")
            self.assertEqual(
                events, ["start", "diagnostics", "acceptance", "stop", "status"]
            )
            self.assertTrue(all(service_env is env for service_env in service_envs))
            self.assertFalse(run_directory.exists())

    def test_t042_packaged_dashboard_passes_same_environment_into_generated_flow(self):
        with tempfile.TemporaryDirectory() as temporary:
            source_sha = "d" * 40
            service_cli, _ = make_packaged_service_cli(Path(temporary) / "package", source_sha)
            run_directory = Path(temporary) / "owned-run"
            run_directory.mkdir()
            captured = {}
            page = object()
            browser = SimpleNamespace(
                new_page=lambda **_kwargs: page,
                close=lambda: None,
            )
            def launch_browser(**kwargs):
                captured["browser_env"] = kwargs["env"]
                return browser

            playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch_browser))

            class FakePlaywrightContext:
                def __enter__(_context):
                    self.assertNotIn("TIINGO_API_TOKEN", SMOKE.os.environ)
                    self.assertNotIn("GITHUB_TOKEN", SMOKE.os.environ)
                    self.assertEqual(SMOKE.os.environ["HOME"], captured["env"]["HOME"])
                    return playwright

                def __exit__(_context, *_args):
                    return False

            def lifecycle(_service_cli, **kwargs):
                captured.update(kwargs)
                return kwargs["acceptance"]()

            def generated_flow(actual_page, **kwargs):
                self.assertIs(actual_page, page)
                self.assertIs(kwargs["env"], captured["env"])
                self.assertIsNone(kwargs["process"])
                self.assertTrue(kwargs["t042_dashboard_persistence"])
                return "generated flow passed"

            with (
                patch.dict(
                    SMOKE.os.environ,
                    {
                        "TIINGO_API_TOKEN": "synthetic-secret",
                        "GITHUB_TOKEN": "synthetic-secret",
                    },
                ),
                patch.object(SMOKE, "BASE_URL", f"http://{SMOKE.HOST}:{SMOKE.PORT}"),
                patch.object(SMOKE.tempfile, "mkdtemp", return_value=str(run_directory)),
                patch.object(
                    SMOKE, "run_t042_packaged_service_lifecycle", side_effect=lifecycle
                ),
                patch.object(
                    SMOKE, "run_t048_backtest_job_lifecycle", side_effect=generated_flow
                ),
            ):
                result = SMOKE.run_t042_packaged_dashboard_mode(
                    source_sha,
                    str(service_cli),
                    sync_playwright=FakePlaywrightContext,
                )

            self.assertEqual(result, "generated flow passed")
            env = captured["env"]
            self.assertEqual(env["QUANTLAB_CODE_REVISION"], source_sha)
            self.assertEqual(env["QUANTLAB_DATA_DIR"], str(run_directory.resolve() / "data"))
            self.assertEqual(env["HOME"], str(run_directory.resolve() / "home"))
            self.assertIs(captured["browser_env"], env)

    def test_t042_packaged_startup_and_browser_failures_still_stop_and_preserve_data(self):
        source_sha = "e" * 40
        base_url = f"http://{SMOKE.HOST}:{SMOKE.PORT}"
        for failure_point in ("startup", "browser"):
            with (
                self.subTest(failure_point=failure_point),
                tempfile.TemporaryDirectory() as temporary,
            ):
                run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                    Path(temporary)
                )
                events = []
                primary = RuntimeError(f"synthetic {failure_point} failure")
                callback_calls = []

                def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                    events.append(action)
                    if failure_point == "startup" and action == "start":
                        raise primary

                def validate(_base_url, _data_dir, _source_revision):
                    events.append("diagnostics")

                def acceptance():
                    events.append("acceptance")
                    callback_calls.append(True)
                    raise primary

                def status(*_args, **_kwargs):
                    events.append("status")
                    return SimpleNamespace(returncode=1, stdout="stopped\n")

                with (
                    patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                    patch.object(SMOKE, "validate_external_service", side_effect=validate),
                    patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                    self.assertRaises(RuntimeError) as caught,
                ):
                    SMOKE.run_t042_packaged_service_lifecycle(
                        "/temporary/QuantLab/scripts/quantlab",
                        source_revision=source_sha,
                        base_url=base_url,
                        data_dir=data_dir,
                        run_directory=run_directory,
                        env={},
                        log_path=run_directory / "service.log",
                        acceptance=acceptance,
                    )

                self.assertIs(caught.exception, primary)
                self.assertEqual(events[-2:], ["stop", "status"])
                self.assertEqual(bool(callback_calls), failure_point == "browser")
                self.assertTrue(run_directory.exists())
                self.assertTrue(data_dir.exists())

    def test_t042_packaged_initial_start_defers_signal_until_starter_exits(self):
        signum = SMOKE.process_signal.SIGTERM
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            previous_handler = SMOKE.process_signal.getsignal(signum)
            events = []
            start_calls = []
            service_calls = []

            def run(command, **kwargs):
                action = command[-1]
                service_calls.append((action, kwargs))
                if action == "start":
                    events.append("start")
                    start_calls.append(kwargs)
                    SMOKE.process_signal.getsignal(signum)(signum, None)
                    events.append("start-terminal")
                    return SimpleNamespace(returncode=0)
                if action == "stop":
                    events.append("stop")
                    return SimpleNamespace(returncode=0)
                events.append("status")
                return SimpleNamespace(returncode=1, stdout="stopped\n")

            def popen(command, **kwargs):
                result = run(command, **kwargs)
                return SimpleNamespace(pid=4321, wait=lambda timeout: result.returncode)

            with (
                patch.object(SMOKE.subprocess, "Popen", side_effect=popen),
                patch.object(
                    SMOKE,
                    "run_t042_packaged_status",
                    side_effect=lambda service_cli, **kwargs: run(
                        [service_cli, "status"], start_new_session=True, **kwargs
                    ),
                ),
                patch.object(SMOKE, "validate_external_service") as validate,
                self.assertRaises(KeyboardInterrupt),
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision="3" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env={},
                    log_path=run_directory / "service.log",
                    acceptance=lambda: self.fail("acceptance must not run after SIGTERM"),
                )

            self.assertEqual(events, ["start", "start-terminal", "stop", "status"])
            self.assertEqual(len(start_calls), 1)
            self.assertIs(start_calls[0]["start_new_session"], True)
            self.assertEqual(
                [action for action, _kwargs in service_calls], ["start", "stop", "status"]
            )
            self.assertTrue(
                all(kwargs.get("start_new_session") is True for _, kwargs in service_calls)
            )
            validate.assert_not_called()
            self.assertIs(SMOKE.process_signal.getsignal(signum), previous_handler)
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_t042_managed_sigterm_waits_for_starter_then_stops_and_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            events = root / "events"
            release = root / "release"
            starter_pid = root / "starter.pid"
            service_cli = root / "quantlab"
            service_cli.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib, sys, time\n"
                f"events = pathlib.Path({str(events)!r})\n"
                f"release = pathlib.Path({str(release)!r})\n"
                "action = sys.argv[1]\n"
                "if action == 'start':\n"
                f" pathlib.Path({str(starter_pid)!r}).write_text(str(os.getpid()))\n"
                " events.write_text('start-running\\n')\n"
                " deadline = time.monotonic() + 10\n"
                " while not release.exists() and time.monotonic() < deadline: time.sleep(0.01)\n"
                " if not release.exists(): sys.exit(2)\n"
                " with events.open('a') as f: f.write('start-terminal\\n')\n"
                "elif action == 'stop':\n"
                " with events.open('a') as f: f.write('stop\\n')\n"
                "else:\n"
                " with events.open('a') as f: f.write('status\\n')\n"
                " print('stopped')\n"
                " sys.exit(1)\n",
                encoding="utf-8",
            )
            service_cli.chmod(0o755)
            harness = root / "harness.py"
            harness.write_text(
                "import importlib.util, pathlib, sys\n"
                f"script = pathlib.Path({str(SCRIPT)!r})\n"
                "spec = importlib.util.spec_from_file_location('smoke', script)\n"
                "smoke = importlib.util.module_from_spec(spec); spec.loader.exec_module(smoke)\n"
                "smoke.validate_external_service = lambda *args: None\n"
                "try:\n"
                " smoke.run_t042_packaged_service_lifecycle(\n"
                f"  {str(service_cli)!r}, source_revision='3'*40, base_url='http://127.0.0.1:8765',\n"
                f"  data_dir=pathlib.Path({str(root / 'data')!r}),\n"
                f"  run_directory=pathlib.Path({str(root / 'run')!r}), env={{}},\n"
                f"  log_path=pathlib.Path({str(root / 'service.log')!r}),\n"
                "  acceptance=lambda: None)\n"
                "except KeyboardInterrupt:\n"
                " sys.exit(23)\n"
                "sys.exit(0)\n",
                encoding="utf-8",
            )
            proc = subprocess.Popen(
                [sys.executable, str(harness)],
                cwd=SCRIPT.parents[1],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                self.assertEqual(os.getpgid(proc.pid), proc.pid)
                deadline = time.monotonic() + 5
                while not events.exists() and time.monotonic() < deadline:
                    if proc.poll() is not None:
                        self.fail(f"lifecycle exited before starter began: {proc.stderr.read()}")
                    time.sleep(0.01)
                self.assertTrue(events.exists(), "fake starter did not begin")
                starter = int(starter_pid.read_text(encoding="ascii"))
                self.assertNotEqual(os.getpgid(starter), proc.pid)
                os.killpg(proc.pid, signal.SIGTERM)
                release.touch()
                self.assertEqual(proc.wait(timeout=5), 23, proc.stderr.read())
                self.assertEqual(
                    events.read_text(encoding="utf-8").splitlines(),
                    ["start-running", "start-terminal", "stop", "status"],
                )
                with self.assertRaises(ProcessLookupError):
                    os.kill(starter, 0)
            finally:
                release.touch(exist_ok=True)
                if proc.poll() is None:
                    self.assertEqual(os.getpgid(proc.pid), proc.pid)
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.assertEqual(os.getpgid(proc.pid), proc.pid)
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait(timeout=5)
                proc.stderr.close()

    def test_t042_packaged_restart_defers_signal_until_starter_exits(self):
        signum = SMOKE.process_signal.SIGINT
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            previous_handler = SMOKE.process_signal.getsignal(signum)
            events = []
            start_calls = []
            service_calls = []
            start_count = 0
            stop_count = 0
            env = {"QUANTLAB_DATA_DIR": str(data_dir)}
            service_cli = "/temporary/QuantLab/scripts/quantlab"

            def run(command, **kwargs):
                nonlocal start_count, stop_count
                action = command[-1]
                service_calls.append((action, kwargs))
                if action == "start":
                    start_count += 1
                    events.append(f"start-{start_count}")
                    start_calls.append(kwargs)
                    if start_count == 2:
                        SMOKE.process_signal.getsignal(signum)(signum, None)
                    events.append(f"start-terminal-{start_count}")
                    return SimpleNamespace(returncode=0)
                if action == "stop":
                    stop_count += 1
                    events.append(f"stop-{stop_count}")
                    return SimpleNamespace(returncode=0)
                events.append("status")
                return SimpleNamespace(returncode=1, stdout="stopped\n")

            def popen(command, **kwargs):
                result = run(command, **kwargs)
                return SimpleNamespace(pid=4321, wait=lambda timeout: result.returncode)

            def acceptance():
                events.append("acceptance")
                return SMOKE.restart_smoke_api(
                    None,
                    env=env,
                    log_path=run_directory / "service.log",
                    service_cli=service_cli,
                    managed_t042_packaged=True,
                )

            with (
                patch.object(SMOKE.subprocess, "Popen", side_effect=popen),
                patch.object(
                    SMOKE,
                    "run_t042_packaged_status",
                    side_effect=lambda service_cli, **kwargs: run(
                        [service_cli, "status"], start_new_session=True, **kwargs
                    ),
                ),
                patch.object(SMOKE, "validate_external_service") as validate,
                patch.object(SMOKE, "urlopen") as urlopen,
                self.assertRaises(KeyboardInterrupt),
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    service_cli,
                    source_revision="4" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env=env,
                    log_path=run_directory / "service.log",
                    acceptance=acceptance,
                )

            self.assertEqual(
                events,
                [
                    "start-1",
                    "start-terminal-1",
                    "acceptance",
                    "stop-1",
                    "start-2",
                    "start-terminal-2",
                    "stop-2",
                    "status",
                ],
            )
            self.assertEqual(len(start_calls), 2)
            self.assertTrue(all(call.get("start_new_session") is True for call in start_calls))
            self.assertTrue(
                all(kwargs.get("start_new_session") is True for _, kwargs in service_calls)
            )
            validate.assert_called_once()
            urlopen.assert_not_called()
            self.assertIs(SMOKE.process_signal.getsignal(signum), previous_handler)
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    def test_t042_packaged_restart_stop_defers_signal_and_uses_new_session(self):
        signum = SMOKE.process_signal.SIGTERM
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            events = []
            service_calls = []
            restart_stop_count = 0
            env = {"QUANTLAB_DATA_DIR": str(data_dir)}
            service_cli = "/temporary/QuantLab/scripts/quantlab"

            def run(command, **kwargs):
                nonlocal restart_stop_count
                action = command[-1]
                service_calls.append((action, kwargs))
                if action == "start":
                    events.extend(("start", "start-terminal"))
                    return SimpleNamespace(returncode=0)
                if action == "stop":
                    restart_stop_count += 1
                    if restart_stop_count == 1:
                        events.append("restart-stop")
                        SMOKE.process_signal.getsignal(signum)(signum, None)
                        events.append("restart-stop-terminal")
                    else:
                        events.append("final-stop")
                    return SimpleNamespace(returncode=0)
                events.append("status")
                return SimpleNamespace(returncode=1, stdout="stopped\n")

            def popen(command, **kwargs):
                result = run(command, **kwargs)
                return SimpleNamespace(pid=4321, wait=lambda timeout: result.returncode)

            def acceptance():
                events.append("acceptance")
                return SMOKE.restart_smoke_api(
                    None,
                    env=env,
                    log_path=run_directory / "service.log",
                    service_cli=service_cli,
                    managed_t042_packaged=True,
                )

            with (
                patch.object(SMOKE.subprocess, "Popen", side_effect=popen),
                patch.object(
                    SMOKE,
                    "run_t042_packaged_status",
                    side_effect=lambda service_cli, **kwargs: run(
                        [service_cli, "status"], start_new_session=True, **kwargs
                    ),
                ),
                patch.object(SMOKE, "validate_external_service") as validate,
                patch.object(SMOKE, "urlopen") as urlopen,
                self.assertRaises(KeyboardInterrupt),
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    service_cli,
                    source_revision="2" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env=env,
                    log_path=run_directory / "service.log",
                    acceptance=acceptance,
                )

            self.assertEqual(
                events,
                [
                    "start",
                    "start-terminal",
                    "acceptance",
                    "restart-stop",
                    "restart-stop-terminal",
                    "final-stop",
                    "status",
                ],
            )
            self.assertEqual([action for action, _kwargs in service_calls], [
                "start", "stop", "stop", "status"
            ])
            self.assertTrue(
                all(kwargs.get("start_new_session") is True for _, kwargs in service_calls)
            )
            validate.assert_called_once()
            urlopen.assert_not_called()
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    def test_t042_packaged_primary_and_cleanup_failures_preserve_data_and_errors(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            primary_error = RuntimeError("synthetic browser failure")
            stop_error = RuntimeError("synthetic stop failure")
            events = []

            def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                events.append(action)
                if action == "stop":
                    raise stop_error

            def status(*_args, **_kwargs):
                events.append("status")
                return SimpleNamespace(returncode=0, stdout="running\n")

            def acceptance():
                events.append("acceptance")
                raise primary_error

            with (
                patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                patch.object(
                    SMOKE,
                    "validate_external_service",
                    return_value=None,
                ),
                patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                self.assertRaises(RuntimeError) as caught,
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision="f" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env={},
                    log_path=run_directory / "service.log",
                    acceptance=acceptance,
                )

            self.assertIs(caught.exception.__cause__, primary_error)
            self.assertIn("synthetic browser failure", str(caught.exception))
            self.assertIn("synthetic stop failure", str(caught.exception))
            self.assertIn("did not report stopped", str(caught.exception))
            self.assertIn(str(run_directory), str(caught.exception))
            self.assertEqual(events, ["start", "acceptance", "stop", "status"])
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    def test_t042_packaged_status_requires_exact_stopped_return_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            events = []

            def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                events.append(action)

            def status(*_args, **_kwargs):
                events.append("status")
                return SimpleNamespace(returncode=2, stdout="stopped\n")

            with (
                patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                patch.object(SMOKE, "validate_external_service", return_value=None),
                patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                self.assertRaisesRegex(RuntimeError, "did not report stopped") as caught,
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision="9" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env={},
                    log_path=run_directory / "service.log",
                    acceptance=lambda: "passed",
                )

            self.assertIn(str(run_directory), str(caught.exception))
            self.assertEqual(events, ["start", "stop", "status"])
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    def test_t042_packaged_sigint_and_sigterm_interrupts_run_cleanup(self):
        for signum in (SMOKE.process_signal.SIGINT, SMOKE.process_signal.SIGTERM):
            with self.subTest(signal=signum), tempfile.TemporaryDirectory() as temporary:
                run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                    Path(temporary)
                )
                previous_handler = SMOKE.process_signal.getsignal(signum)
                events = []

                def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                    events.append(action)

                def acceptance():
                    events.append("acceptance")
                    SMOKE.process_signal.getsignal(signum)(signum, None)

                def status(*_args, **_kwargs):
                    events.append("status")
                    return SimpleNamespace(returncode=1, stdout="stopped\n")

                with (
                    patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                    patch.object(SMOKE, "validate_external_service", return_value=None),
                    patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                    self.assertRaisesRegex(KeyboardInterrupt, str(signum)),
                ):
                    SMOKE.run_t042_packaged_service_lifecycle(
                        "/temporary/QuantLab/scripts/quantlab",
                        source_revision="a" * 40,
                        base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                        data_dir=data_dir,
                        run_directory=run_directory,
                        env={},
                        log_path=run_directory / "service.log",
                        acceptance=acceptance,
                    )

                self.assertEqual(events, ["start", "acceptance", "stop", "status"])
                self.assertIs(SMOKE.process_signal.getsignal(signum), previous_handler)
                self.assertTrue(run_directory.exists())

    def test_t042_packaged_signals_during_stop_or_status_are_deferred_and_propagated(self):
        signum = SMOKE.process_signal.SIGTERM
        for signal_phase in ("stop", "status"):
            with (
                self.subTest(signal_phase=signal_phase),
                tempfile.TemporaryDirectory() as temporary,
            ):
                run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                    Path(temporary)
                )
                previous_handler = SMOKE.process_signal.getsignal(signum)
                events = []

                def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                    events.append(action)
                    if action == signal_phase:
                        SMOKE.process_signal.getsignal(signum)(signum, None)

                def status(*_args, **_kwargs):
                    events.append("status")
                    if signal_phase == "status":
                        SMOKE.process_signal.getsignal(signum)(signum, None)
                    return SimpleNamespace(returncode=1, stdout="stopped\n")

                with (
                    patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                    patch.object(SMOKE, "validate_external_service", return_value=None),
                    patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                    self.assertRaisesRegex(KeyboardInterrupt, str(signum)),
                ):
                    SMOKE.run_t042_packaged_service_lifecycle(
                        "/temporary/QuantLab/scripts/quantlab",
                        source_revision="8" * 40,
                        base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                        data_dir=data_dir,
                        run_directory=run_directory,
                        env={},
                        log_path=run_directory / "service.log",
                        acceptance=lambda: "passed",
                    )

                self.assertEqual(events, ["start", "stop", "status"])
                self.assertIs(SMOKE.process_signal.getsignal(signum), previous_handler)
                self.assertTrue(run_directory.exists())
                self.assertTrue(data_dir.exists())

    def test_t042_packaged_signal_during_handler_transition_still_stops_service(self):
        signum = SMOKE.process_signal.SIGTERM
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            real_signal = SMOKE.process_signal.signal
            previous_handler = SMOKE.process_signal.getsignal(signum)
            active_handlers = {}
            injected = []
            events = []
            acceptance_finished = []

            def signal(signum_to_set, handler):
                active_handler = active_handlers.get(signum_to_set)
                if (
                    signum_to_set == signum
                    and getattr(handler, "__name__", "") == "defer_interrupt"
                    and acceptance_finished
                    and not injected
                ):
                    injected.append(signum_to_set)
                    active_handler(signum_to_set, None)
                previous = real_signal(signum_to_set, handler)
                active_handlers[signum_to_set] = handler
                return previous

            def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                events.append(action)

            def acceptance():
                acceptance_finished.append(True)
                return "passed"

            def status(*_args, **_kwargs):
                events.append("status")
                return SimpleNamespace(returncode=1, stdout="stopped\n")

            with (
                patch.object(SMOKE.process_signal, "signal", side_effect=signal),
                patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                patch.object(SMOKE, "validate_external_service", return_value=None),
                patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                self.assertRaisesRegex(KeyboardInterrupt, str(signum)),
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision="7" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env={},
                    log_path=run_directory / "service.log",
                    acceptance=acceptance,
                )

            self.assertEqual(events, ["start", "stop", "status"])
            self.assertEqual(injected, [signum])
            self.assertIs(SMOKE.process_signal.getsignal(signum), previous_handler)
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    def test_t042_packaged_signal_during_handler_install_restores_previous_handlers(self):
        signum = SMOKE.process_signal.SIGINT
        previous_handler = SMOKE.process_signal.getsignal(signum)
        real_signal = SMOKE.process_signal.signal

        def signal(signum_to_set, handler):
            previous = real_signal(signum_to_set, handler)
            if (
                signum_to_set == signum
                and getattr(handler, "__name__", "") == "interrupt"
            ):
                handler(signum_to_set, None)
            return previous

        observed_handler = None
        try:
            with (
                patch.object(SMOKE.process_signal, "signal", side_effect=signal),
                self.assertRaisesRegex(KeyboardInterrupt, str(signum)),
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision="5" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=Path("/unused/data"),
                    run_directory=Path("/unused/run"),
                    env={},
                    log_path=Path("/unused/log"),
                    acceptance=lambda: "passed",
                )
            observed_handler = SMOKE.process_signal.getsignal(signum)
        finally:
            real_signal(signum, previous_handler)

        self.assertIs(observed_handler, previous_handler)

    def test_t042_packaged_signal_during_run_directory_removal_is_propagated(self):
        signum = SMOKE.process_signal.SIGINT
        with tempfile.TemporaryDirectory() as temporary:
            run_directory, _app_root, data_dir, _home_dir = self._t042_lifecycle_paths(
                Path(temporary)
            )
            previous_handler = SMOKE.process_signal.getsignal(signum)
            events = []

            def run_cli(_service_cli, action, *, env, log_path, start_new_session=False):
                events.append(action)

            def status(*_args, **_kwargs):
                events.append("status")
                return SimpleNamespace(returncode=1, stdout="stopped\n")

            def rmtree(_path):
                events.append("rmtree")
                SMOKE.process_signal.getsignal(signum)(signum, None)

            with (
                patch.object(SMOKE, "run_packaged_service_cli", side_effect=run_cli),
                patch.object(SMOKE, "validate_external_service", return_value=None),
                patch.object(SMOKE, "run_t042_packaged_status", side_effect=status),
                patch.object(SMOKE.shutil, "rmtree", side_effect=rmtree),
                self.assertRaisesRegex(KeyboardInterrupt, str(signum)) as caught,
            ):
                SMOKE.run_t042_packaged_service_lifecycle(
                    "/temporary/QuantLab/scripts/quantlab",
                    source_revision="6" * 40,
                    base_url=f"http://{SMOKE.HOST}:{SMOKE.PORT}",
                    data_dir=data_dir,
                    run_directory=run_directory,
                    env={},
                    log_path=run_directory / "service.log",
                    acceptance=lambda: "passed",
                )

            self.assertEqual(events, ["start", "stop", "status", "rmtree"])
            self.assertIn(str(run_directory), str(caught.exception))
            self.assertIn("may be partially removed", str(caught.exception))
            self.assertIs(SMOKE.process_signal.getsignal(signum), previous_handler)
            self.assertTrue(run_directory.exists())
            self.assertTrue(data_dir.exists())

    def test_registered_ridge_forecast_matches_backtest_and_stays_stable_after_restart(self):
        source = SCRIPT.read_text(encoding="utf-8")
        focused_flow = source.split("def run_registered_ridge_backtest(", 1)[1].split(
            "def run_t048_backtest_job_lifecycle(", 1
        )[0]
        self.assertIn(
            "from quantlab_core import weekly_rebalance_sessions",
            focused_flow,
        )
        manifest_registration = focused_flow.index(
            'f"{BASE_URL}/api/training-dataset-manifests"'
        )
        model_bundle_import = focused_flow.index('page.locator("#model-bundle")')
        self.assertLess(manifest_registration, model_bundle_import)
        self.assertIn("expected_dataset_manifest_sha256", focused_flow)
        self.assertIn("validate_model_dataset_lineage(", source)
        self.assertIn('"availability_policy": "reconstructed_assumption"', focused_flow)
        self.assertIn('"signal_cutoff_time": "19:00"', focused_flow)
        self.assertLess(
            focused_flow.index("strategy = exercise_strategy_ui_lifecycle(page, strategy)"),
            focused_flow.index("saved_config = _model_backtest_config(strategy)"),
        )
        self.assertIn("registered_end = date(2024, 3, 8)", focused_flow)
        self.assertIn(
            "inference.locator(\"#inference-date\").fill(first_rebalance_session.isoformat())",
            focused_flow,
        )
        self.assertIn(
            'event.get("signal_session") == first_rebalance_session.isoformat()',
            focused_flow,
        )
        self.assertIn(
            'backtest_signal.get("expected_absolute_return_5d")', focused_flow
        )
        self.assertIn("forecast_before_restart, backtest_forecast", focused_flow)
        self.assertIn("page.locator('[aria-label=\"Local model inference\"]')", focused_flow)
        self.assertIn('f"/api/models/{model_id}/predict"', focused_flow)
        self.assertIn('"targets" in forecast_result', focused_flow)
        self.assertIn('"weights" in forecast_result', focused_flow)
        self.assertIn("not isinstance(predictions, list)", focused_flow)
        self.assertIn("len(predictions) != 1", focused_flow)
        self.assertIn('predictions[0].get("symbol") != "QLSMOKE"', focused_flow)
        self.assertIn('forecast_result.get("orders_created") is not False', focused_flow)
        self.assertIn("not isfinite(forecast)", focused_flow)
        self.assertIn("forecast_before_restart = run_local_forecast()", focused_flow)
        self.assertIn("forecast_after_restart = run_local_forecast()", focused_flow)
        self.assertIn("if not isclose(", focused_flow)
        self.assertIn("forecast_after_restart, forecast_before_restart", focused_flow)

    def test_model_backtest_smoke_checks_out_of_sample_persistence_and_schedule(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("optimized_backtest_response.value.request.post_data_json", source)
        self.assertIn("optimized_backtest_response.value.text()[:500]", source)
        self.assertIn("SMOKE_BACKTEST_START.isoformat()", source)
        self.assertIn('optimized_manifest.get("code_revision") != source_revision', source)
        self.assertIn("optimized_result_response.json() != optimized_artifact", source)
        self.assertIn('job_response.json().get("artifact_id")', source)
        self.assertIn("restart_smoke_api(", source)
        self.assertIn(
            "expected_bundle_version = registration_response.value.json()[", source
        )
        self.assertIn("expected_bundle_version=expected_bundle_version", source)
        self.assertIn("restarted_result.json() != optimized_artifact", source)
        self.assertIn("restarted_export.json() != optimized_artifact", source)
        self.assertIn("next_xnys_session(", source)
        self.assertIn('"expected_absolute_return_5d"', source)
        self.assertIn('"input_bars_sha256"', source)
        self.assertIn('"cash_weight"', source)
        self.assertIn("model_bundle_from_evidence_archive", source)

    def test_simulated_paper_smoke_checks_account_history_after_api_restart(self):
        source = SCRIPT.read_text(encoding="utf-8")

        fill_processing = source.index("processed = process_response.value.json()")
        restart_validation = source.index(
            "persisted_detail_response = page.request.get(account_url, timeout=10000)"
        )
        settings_navigation = source.index('page.get_by_role("link", name="Settings").click()')
        self.assertLess(fill_processing, restart_validation)
        self.assertLess(restart_validation, settings_navigation)
        self.assertIn("process = restart_smoke_api(process, env=env, log_path=log_path)", source)
        stop_restart_validation = source.index(
            "stopped_detail_response = page.request.get(account_url, timeout=10000)"
        )
        stop_activation = source.index("stop_response = page.request.post(emergency_stop_url)")
        active_stop_restart = source.index(
            "process = restart_smoke_api(process, env=env, log_path=log_path)",
            stop_activation,
        )
        stop_restart_order_attempt = source.index("stopped_order_response = page.request.post(")
        stop_clear = source.index("clear_stop_response = page.request.delete(emergency_stop_url)")
        self.assertLess(stop_activation, active_stop_restart)
        self.assertLess(active_stop_restart, stop_restart_validation)
        self.assertLess(stop_restart_validation, stop_restart_order_attempt)
        self.assertLess(stop_restart_order_attempt, stop_clear)
        self.assertIn("stopped_order_response.status != 409", source)
        self.assertIn('not stopped_detail["emergency_stop"]', source)
        self.assertIn('stop_restart_rejection["rejection_reason"] != "emergency_stop"', source)
        self.assertIn('persisted_account["mode"] != "local_simulated"', source)
        self.assertIn('persisted_detail["emergency_stop"]', source)
        self.assertIn('persisted_order["status"] != "filled"', source)
        self.assertIn('persisted_rejection["rejection_reason"] != "emergency_stop"', source)
        self.assertIn('persisted_stop_restart_rejection["rejection_reason"]', source)
        self.assertIn('if row["symbol"] == "QLSMOKE"', source)
        self.assertIn('created_account["mode"] != "local_simulated"', source)
        self.assertIn("execution_session = next_xnys_session(signal_session).isoformat()", source)
        self.assertIn('execution_bars[0]["open"]', source)
        self.assertIn("expected_cash_usd = 10000.0 - raw_open", source)
        self.assertIn('persisted_detail["data_session"]', source)
        self.assertIn('mark_bars[0]["close"]', source)
        self.assertIn('persisted_detail["execution_assumptions"]["commission_bps"] != 0', source)
        self.assertIn('persisted_detail["execution_assumptions"]["slippage_bps"] != 0', source)
        self.assertIn('persisted_account["equity_usd"]', source)
        self.assertIn('name="Recorded fills"', source)

    def test_settings_backup_smoke_checks_displayed_guarded_command_copy(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('backup_box = page.locator(".settings-box").filter(', source)
        self.assertIn(
            'backup_commands = backup_box.locator("pre").nth(0).text_content().strip()',
            source,
        )
        self.assertIn('"backup-state"', source)
        self.assertIn('"$HOME/QuantLab-backup.zip"', source)
        self.assertIn(
            'f\'QUANTLAB_DATA_DIR={active_data_dir} "$APP" start\'',
            source,
        )
        self.assertIn('backup_step_positions != sorted(backup_step_positions)', source)
        self.assertIn(
            'page.evaluate("window.quantlabClipboard") != backup_commands', source
        )
        self.assertIn(
            'restore_commands = backup_box.locator("pre").nth(1).text_content().strip()',
            source,
        )
        self.assertIn('"$APP" restore ', source)
        self.assertIn('"$HOME/Library/Application Support/QuantLab-restored"', source)
        self.assertIn('"$APP" start', source)
        self.assertIn('restore_step_positions != sorted(restore_step_positions)', source)
        restore_copy_section = source[
            source.index('restore_button = page.get_by_role(') : source.index(
                'reset_button = page.get_by_role('
            )
        ]
        self.assertLess(
            restore_copy_section.index('page.get_by_role("status").filter('),
            restore_copy_section.index(
                'page.evaluate("window.quantlabClipboard") != restore_commands'
            ),
        )
        self.assertIn(
            'page.evaluate("window.quantlabClipboard") != restore_commands', source
        )
        self.assertIn(
            'page.evaluate("window.quantlabClipboard") != restore_commands',
            source[source.index("reset_button = page.get_by_role("):],
        )

    def test_registered_model_backtest_acceptance_reconciles_provenance_ledger_and_costs(self):
        source_revision = "a" * 40
        model_id = "b" * 64
        dataset_manifest = {
            "format": "quantlab-synthetic-training-dataset-v1",
            "provider": "synthetic",
            "eligibility_source": "all non-benchmark generated symbols per session",
            "generator": {
                "name": "quantlab_core.synthetic_daily_bars",
                "seed": 9,
                "symbols": ["SPY", "TEST"],
                "sessions": ["2024-01-02", "2024-01-03"],
                "eligibility_policy": "all_non_benchmark_symbols_each_session",
            },
            "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
        }
        dataset_manifest_sha256 = hashlib.sha256(
            SMOKE._canonical_dataset_manifest_bytes(dataset_manifest)
        ).hexdigest()
        rebalance_sessions = weekly_rebalance_sessions(
            SMOKE.SMOKE_BACKTEST_START, SMOKE.SMOKE_BACKTEST_END
        )
        first_signal = rebalance_sessions[0]
        first_execution = next_xnys_session(first_signal)
        final_execution = next_xnys_session(rebalance_sessions[-1])
        feature_warmup = xnys_sessions(
            previous_xnys_session(SMOKE.SMOKE_BACKTEST_START) - timedelta(days=365),
            SMOKE.SMOKE_BACKTEST_START - timedelta(days=1),
        )[-200:]
        feature_start = feature_warmup[0]
        full_history_sessions = xnys_sessions(
            date(SMOKE.SMOKE_BACKTEST_START.year - 7, 1, 1), final_execution
        )
        demo_start = date(2019, 10, 1)
        demo_warmup = xnys_sessions(
            previous_xnys_session(demo_start) - timedelta(days=365),
            demo_start - timedelta(days=1),
        )[-200:]
        demo_generated_sessions = xnys_sessions(demo_warmup[0], final_execution)
        demo_eligible_symbols_by_session = {
            session.isoformat(): ["QLSMOKE"] for session in demo_generated_sessions
        }
        strategy_config = {
            "eligibility_source": "synthetic demo universe",
            "eligible_symbols_by_session": demo_eligible_symbols_by_session,
            "threshold": -1.0,
            "max_weight": 0.2,
            "allocation_method": "mean_variance",
            "risk_aversion": 1.0,
            "turnover_penalty": 0.0,
            "min_cash_weight": 0.25,
            "symbol_max_weights": {"QLSMOKE": 0.1},
        }
        strategy_config_sha256 = hashlib.sha256(
            json.dumps(
                strategy_config,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        full_history_bars = tuple(
            replace(
                bar,
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
            )
            for bar in verifiable_synthetic_daily_bars(
                ("QLSMOKE", "SPY"), full_history_sessions, seed=2026
            )
        )
        expected_provenance_json = json.dumps(
            {
                "generator_id": "quantlab_core.verifiable_synthetic_daily_bars",
                "generator_version": 4,
                "seed": 2026,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        self.assertLess(full_history_bars[0].session, feature_start)
        self.assertEqual(
            {bar.synthetic_provenance_json for bar in full_history_bars},
            {expected_provenance_json},
        )
        def serialize_bars(source_bars):
            return [
                {
                    "symbol": bar.symbol,
                    "session": bar.session.isoformat(),
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "adjusted_open": bar.adjusted_open,
                    "adjusted_high": bar.adjusted_high,
                    "adjusted_low": bar.adjusted_low,
                    "adjusted_close": bar.adjusted_close,
                    "volume": bar.volume,
                    "adjusted_volume": bar.adjusted_volume,
                    "provider": bar.provider,
                    "license": bar.license,
                    "dividend_cash": bar.dividend_cash,
                    "split_factor": bar.split_factor,
                    "data_origin": bar.data_origin,
                    "corporate_actions_status": bar.corporate_actions_status,
                    "synthetic_provenance_json": bar.synthetic_provenance_json,
                }
                for bar in source_bars
            ]
        initial_cash = 100.0
        commission_bps, slippage_bps, participation_rate = 1.0, 5.0, 0.01

        def refresh_artifact_hashes(candidate):
            result_payload = json.dumps(
                {"result": candidate["result"], "performance": candidate["performance"]},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
            candidate["manifest"]["result_payload_sha256"] = hashlib.sha256(
                result_payload
            ).hexdigest()
            manifest_bytes = json.dumps(
                candidate["manifest"],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
            candidate["run_id"] = hashlib.sha256(manifest_bytes).hexdigest()

        def make_artifact(
            fill_participation_rate=participation_rate, *, zero_volume_execution=False
        ):
            zero_volume_sessions = (
                {next_xnys_session(session) for session in rebalance_sessions}
                if zero_volume_execution
                else set()
            )
            source_history_bars = tuple(
                replace(bar, volume=0.0, adjusted_volume=0.0)
                if bar.symbol == "QLSMOKE" and bar.session in zero_volume_sessions
                else bar
                for bar in full_history_bars
            )
            feature_bars = tuple(
                bar
                for bar in source_history_bars
                if feature_start <= bar.session <= SMOKE.SMOKE_BACKTEST_END
            )
            simulation_bars = tuple(
                bar
                for bar in source_history_bars
                if feature_start <= bar.session <= final_execution
            )
            covariance_input_bars = {}
            optimizer_bars = tuple(
                bar
                for bar in source_history_bars
                if bar.symbol == "QLSMOKE" and bar.session <= SMOKE.SMOKE_BACKTEST_END
            )
            for session in rebalance_sessions:
                _, used_bars = estimate_5d_covariance_with_inputs(
                    optimizer_bars, ExpectedReturns(session, {"QLSMOKE": 0.01})
                )
                covariance_input_bars.update(
                    {(bar.symbol, bar.session): bar for bar in used_bars}
                )
            writer_input_bars = tuple(
                {
                    (bar.symbol, bar.session): bar
                    for bar in (*feature_bars, *simulation_bars, *covariance_input_bars.values())
                }.values()
            )
            benchmark_bars = tuple(bar for bar in simulation_bars if bar.symbol == "SPY")
            membership = {
                session: tuple(demo_eligible_symbols_by_session[session.isoformat()])
                for session in (
                    *feature_warmup,
                    *xnys_sessions(SMOKE.SMOKE_BACKTEST_START, SMOKE.SMOKE_BACKTEST_END),
                )
            }
            benchmark_forecasts = {
                (row["session"], row["symbol"]): row["expected_benchmark_return_5d"]
                for row in momentum_baseline_predictions(
                    build_point_in_time_features(feature_bars, membership)
                ).iter_rows(named=True)
            }
            cost_model = TransactionCostModel(commission_bps, slippage_bps)

            events = tuple(
                RebalanceEvent(
                    signal_session=session,
                    execution_session=next_xnys_session(session),
                    signals=(
                        SymbolSignal(
                            "QLSMOKE",
                            0.01,
                            benchmark_forecasts[(session, "QLSMOKE")],
                            0.01 - benchmark_forecasts[(session, "QLSMOKE")],
                        ),
                    ),
                    weights={"QLSMOKE": 0.1},
                    cash_weight=0.9,
                )
                for session in rebalance_sessions
            )

            def allocate_targets(event, current_weights, signal_bars, equity):
                del signal_bars
                expected = ExpectedReturns(
                    event.signal_session,
                    {
                        signal.symbol: signal.expected_absolute_return_5d
                        for signal in event.signals
                    },
                )
                covariance, _ = estimate_5d_covariance_with_inputs(
                    optimizer_bars, expected
                )
                symbol_max_weights = {
                    symbol: strategy_config["symbol_max_weights"][symbol]
                    for symbol in expected.values
                    if symbol in strategy_config["symbol_max_weights"]
                }
                constraints = PortfolioConstraints(
                    signal_session=event.signal_session,
                    current_weights={
                        symbol: current_weights.get(symbol, 0.0)
                        for symbol in expected.values
                    },
                    turnover_penalty=strategy_config["turnover_penalty"],
                    transaction_cost_model=cost_model,
                    min_cash_weight=strategy_config["min_cash_weight"],
                    symbol_max_weights=symbol_max_weights,
                    average_daily_dollar_volume=average_daily_dollar_volume(
                        feature_bars, tuple(expected.values), event.signal_session
                    ),
                    portfolio_equity=equity,
                    participation_rate=fill_participation_rate,
                )
                targets = optimize_portfolio(
                    expected,
                    covariance,
                    risk_aversion=strategy_config["risk_aversion"],
                    max_weight=strategy_config["max_weight"],
                    constraints=constraints,
                )
                diagnostics = OptimizerDiagnostics(
                    expected_return_5d=targets.expected_return,
                    expected_risk_5d=sqrt(max(0.0, targets.variance)),
                    turnover_fraction=targets.turnover_fraction,
                    estimated_cost_fraction=targets.estimated_cost_fraction,
                    actual_sector_exposure=targets.actual_sector_exposure,
                    target_sector_exposure=targets.target_sector_exposure,
                    sector_classifications=None,
                )
                return RebalanceEvent(
                    event.signal_session,
                    event.execution_session,
                    event.signals,
                    dict(targets.weights),
                    targets.cash_weight,
                    optimizer_diagnostics=diagnostics,
                )

            backtest = run_historical_backtest(
                simulation_bars,
                events,
                initial_cash,
                cost_model,
                fill_participation_rate,
                allocate_targets,
            )
            backtest = HistoricalBacktestResult(
                tuple(
                    snapshot
                    for snapshot in backtest.daily
                    if SMOKE.SMOKE_BACKTEST_START <= snapshot.session <= final_execution
                ),
                backtest.final_ledger,
                backtest.events,
            )
            analysis = analyze_backtest(backtest, benchmark_bars)
            serialized_events = [
                {
                    "signal_session": event.signal_session.isoformat(),
                    "execution_session": event.execution_session.isoformat(),
                    "signals": [asdict(signal) for signal in event.signals],
                    "weights": dict(event.weights),
                    "cash_weight": event.cash_weight,
                    "actual_weights": dict(event.actual_weights or {}),
                    "actual_cash_weight": event.actual_cash_weight,
                    "optimizer_diagnostics": {
                        "expected_return_5d": event.optimizer_diagnostics.expected_return_5d,
                        "expected_risk_5d": event.optimizer_diagnostics.expected_risk_5d,
                        "turnover_fraction": event.optimizer_diagnostics.turnover_fraction,
                        "estimated_cost_fraction": (
                            event.optimizer_diagnostics.estimated_cost_fraction
                        ),
                        "actual_sector_exposure": (
                            None
                            if event.optimizer_diagnostics.actual_sector_exposure is None
                            else dict(event.optimizer_diagnostics.actual_sector_exposure)
                        ),
                        "target_sector_exposure": (
                            None
                            if event.optimizer_diagnostics.target_sector_exposure is None
                            else dict(event.optimizer_diagnostics.target_sector_exposure)
                        ),
                        "sector_classifications": (
                            None
                            if event.optimizer_diagnostics.sector_classifications is None
                            else {
                                symbol: dict(sectors)
                                for symbol, sectors in (
                                    event.optimizer_diagnostics.sector_classifications.items()
                                )
                            }
                        ),
                    },
                }
                for event in backtest.events
            ]
            serialized_entries = []
            for entry in backtest.final_ledger.entries:
                serialized_fill = asdict(entry.fill)
                serialized_fill["session"] = entry.fill.session.isoformat()
                serialized_entries.append(
                    {
                        "fill": serialized_fill,
                        "fee": entry.fee,
                        "cash_change": entry.cash_change,
                    }
                )
            artifact = {
                "run_id": "",
                "manifest": {
                    "code_revision": source_revision,
                    "parameters": {
                        "initial_cash": initial_cash,
                        "prediction_model": "registered",
                        "model_artifact_id": model_id,
                        "model_type": "ridge",
                        "model_target": "absolute_five_session_open_to_open_return",
                        "model_registry_version": 1,
                        "model_bundle_version": "synthetic-ridge-comparison-20261021",
                        "benchmark_forecast_model": "momentum_baseline",
                        "model_dataset_provider": "synthetic",
                        "model_dataset_manifest_sha256": dataset_manifest_sha256,
                        "model_dataset_manifest": dataset_manifest,
                        "model_dataset_license_review": None,
                        "model_provenance_verified": False,
                        "allocation_method": "mean_variance",
                        "threshold": -1.0,
                        "max_weight": 0.2,
                        "strategy_config_sha256": strategy_config_sha256,
                        "risk_aversion": 1.0,
                        "turnover_penalty": 0.0,
                        "min_cash_weight": 0.25,
                        "symbol_max_weights": {"QLSMOKE": 0.1},
                        "commission_bps": commission_bps,
                        "slippage_bps": slippage_bps,
                        "participation_rate": fill_participation_rate,
                    },
                    "provider_labels": ["synthetic"],
                    "license_labels": ["generated"],
                    "data_origins": ["synthetic_generated"],
                    "operator_rights_attestations": [],
                    "input_bars_sha256": input_bars_sha256(writer_input_bars),
                    "events": serialized_events,
                },
                "result": {
                    "daily": [
                        {
                            "session": snapshot.session.isoformat(),
                            "cash": snapshot.cash,
                            "positions": dict(snapshot.positions),
                            "equity": snapshot.equity,
                        }
                        for snapshot in backtest.daily
                    ],
                    "final_ledger": {
                        "fills": serialized_entries,
                        "cash": backtest.final_ledger.cash,
                        "positions": dict(backtest.final_ledger.positions),
                        "corporate_actions": [],
                    },
                },
                "performance": {
                    "strategy": asdict(analysis.strategy),
                    "benchmark": asdict(analysis.benchmark),
                    "benchmark_equity": [
                        {"session": point.session.isoformat(), "equity": point.equity}
                        for point in analysis.benchmark_equity
                    ],
                    "benchmark_relative_return": analysis.benchmark_relative_return,
                    "tracking_error": analysis.tracking_error,
                    "information_ratio": analysis.information_ratio,
                },
            }
            refresh_artifact_hashes(artifact)
            return artifact, serialize_bars(source_history_bars)

        artifact, bars = make_artifact()
        source = SCRIPT.read_text(encoding="utf-8")
        t049_flow = source.split("def run_registered_ridge_backtest(", 1)[1].split(
            "def run_t048_backtest_job_lifecycle(", 1
        )[0]
        event_forecast_validator = source.split(
            "def _validate_registered_model_event_forecasts(", 1
        )[1].split("\ndef ", 1)[0]
        self.assertIn(
            'page.get_by_role("navigation", name="Main navigation").get_by_role(\n'
            '        "link", name="Strategies"\n'
            "    ).click()",
            t049_flow,
        )
        for response_metadata_guard in (
            'inference.get("artifact_id") != model_id',
            'inference.get("model_type") != "ridge"',
            'inference.get("model_version") != expected_bundle_version',
            'inference.get("target") != "absolute_five_session_open_to_open_return"',
            'inference.get("signal_session") != signal_session',
            'inference.get("forecast_only") is not True',
            'inference.get("orders_created") is not False',
            "set(api_forecasts) != set(eligible_symbols)",
            "_validate_event_signal_selection(api_forecasts, event, threshold)",
        ):
            with self.subTest(response_metadata_guard=response_metadata_guard):
                self.assertIn(response_metadata_guard, event_forecast_validator)
        self.assertIn("_validate_registered_model_event_forecasts(", t049_flow)
        self.assertIn("_backtest_source_history_request(", t049_flow)
        source_history_helper = source.split(
            "def _backtest_source_history_request(", 1
        )[1].split("\ndef ", 1)[0]
        self.assertIn("date(start.year - 7, 1, 1)", source_history_helper)
        self.assertIn(
            "return tuple(sorted(source_symbols)), history_start, next_xnys_session(end)",
            source_history_helper,
        )
        self.assertIn(
            'params={"start": history_start.isoformat(), "end": data_end.isoformat()}',
            t049_flow,
        )
        restarted_provenance_check = t049_flow.split(
            "restarted_provenance_table =", 1
        )[1].split('page.get_by_role("link", name="Research / Models")', 1)[0]
        self.assertIn(
            'for synthetic_label in ("synthetic", "generated", "synthetic_generated")',
            restarted_provenance_check,
        )
        self.assertIn(
            "restarted_provenance_table.get_by_text(synthetic_label, exact=True)",
            restarted_provenance_check,
        )
        kwargs = {
            "source_revision": source_revision,
            "model_id": model_id,
            "expected_bundle_version": "synthetic-ridge-comparison-20261021",
            "start": SMOKE.SMOKE_BACKTEST_START,
            "end": SMOKE.SMOKE_BACKTEST_END,
            "expected_dataset_manifest": dataset_manifest,
            "expected_dataset_manifest_sha256": dataset_manifest_sha256,
            "strategy_config": strategy_config,
            "eligible_symbols_by_session": demo_eligible_symbols_by_session,
            "bars": bars,
        }
        SMOKE.validate_model_backtest_artifact(artifact, **kwargs)

        false_input_digest = json.loads(json.dumps(artifact))
        false_input_digest["manifest"]["input_bars_sha256"] = "0" * 64
        refresh_artifact_hashes(false_input_digest)
        with self.assertRaisesRegex(RuntimeError, "input-bar fingerprint does not match"):
            SMOKE.validate_model_backtest_artifact(false_input_digest, **kwargs)

        tampered_weights = json.loads(json.dumps(artifact))
        tampered_weights["manifest"]["events"][0]["weights"]["QLSMOKE"] = 0.2
        tampered_weights["manifest"]["events"][0]["cash_weight"] = 0.8
        refresh_artifact_hashes(tampered_weights)
        with self.assertRaisesRegex(RuntimeError, "Saved target weights do not reproduce"):
            SMOKE.validate_model_backtest_artifact(tampered_weights, **kwargs)

        tampered_diagnostics = json.loads(json.dumps(artifact))
        tampered_diagnostics["manifest"]["events"][0]["optimizer_diagnostics"][
            "expected_risk_5d"
        ] += 0.01
        refresh_artifact_hashes(tampered_diagnostics)
        with self.assertRaisesRegex(
            RuntimeError, "optimizer diagnostics do not match the saved strategy"
        ):
            SMOKE.validate_model_backtest_artifact(tampered_diagnostics, **kwargs)

        zero_fill_artifact, zero_fill_bars = make_artifact(zero_volume_execution=True)
        SMOKE.validate_model_backtest_artifact(
            zero_fill_artifact, **{**kwargs, "bars": zero_fill_bars}
        )
        zero_fills = zero_fill_artifact["result"]["final_ledger"]["fills"]
        self.assertTrue(zero_fills)
        self.assertTrue(
            all(entry["fill"]["filled_quantity"] == 0 for entry in zero_fills)
        )

        missing_daily_session = json.loads(json.dumps(artifact))
        missing_daily_session["result"]["daily"].pop(2)
        missing_daily_session["performance"]["benchmark_equity"].pop(2)
        refresh_artifact_hashes(missing_daily_session)
        with self.assertRaises(RuntimeError):
            SMOKE.validate_model_backtest_artifact(missing_daily_session, **kwargs)

        for field, bad_value in (("cash", 90.0), ("positions", {"QLSMOKE": 2.0})):
            inconsistent_ledger = json.loads(json.dumps(artifact))
            inconsistent_ledger["result"]["final_ledger"][field] = bad_value
            refresh_artifact_hashes(inconsistent_ledger)
            with self.subTest(final_ledger_field=field), self.assertRaises(RuntimeError):
                SMOKE.validate_model_backtest_artifact(inconsistent_ledger, **kwargs)
        corporate_action_ledger = json.loads(json.dumps(artifact))
        corporate_action_ledger["result"]["final_ledger"]["corporate_actions"] = [
            {"symbol": "QLSMOKE", "split_factor": 2.0}
        ]
        refresh_artifact_hashes(corporate_action_ledger)
        with self.assertRaises(RuntimeError):
            SMOKE.validate_model_backtest_artifact(corporate_action_ledger, **kwargs)

        ineligible_fill = json.loads(json.dumps(artifact))
        ineligible_fill_record = ineligible_fill["result"]["final_ledger"]["fills"][0][
            "fill"
        ]
        ineligible_fill_record["symbol"] = "SPY"
        ineligible_fill_record["order_id"] = f"backtest:{first_signal.isoformat()}:SPY"
        refresh_artifact_hashes(ineligible_fill)
        with self.assertRaises(RuntimeError):
            SMOKE.validate_model_backtest_artifact(ineligible_fill, **kwargs)

        for parameter, bad_value in (
            ("commission_bps", -1.0),
            ("slippage_bps", -1.0),
            ("participation_rate", -0.1),
            ("participation_rate", 1.1),
        ):
            invalid_costs = json.loads(json.dumps(artifact))
            invalid_costs["manifest"]["parameters"][parameter] = bad_value
            if parameter in {"commission_bps", "slippage_bps"}:
                invalid_costs["manifest"]["parameters"][
                    "commission_bps" if parameter == "slippage_bps" else "slippage_bps"
                ] = 7.0
            refresh_artifact_hashes(invalid_costs)
            with self.subTest(parameter=parameter, bad_value=bad_value), self.assertRaises(
                RuntimeError
            ):
                SMOKE.validate_model_backtest_artifact(invalid_costs, **kwargs)

        for section in ("strategy", "benchmark"):
            invalid_metrics = json.loads(json.dumps(artifact))
            invalid_metrics["performance"][section]["total_return"] += 0.25
            refresh_artifact_hashes(invalid_metrics)
            with self.subTest(metrics_section=section), self.assertRaises(RuntimeError):
                SMOKE.validate_model_backtest_artifact(invalid_metrics, **kwargs)

        for lineage_field in (
            "model_dataset_manifest_sha256",
            "model_dataset_manifest",
            "model_dataset_license_review",
        ):
            corrupted = json.loads(json.dumps(artifact))
            corrupted["manifest"]["parameters"].pop(lineage_field)
            refresh_artifact_hashes(corrupted)
            with self.subTest(missing_lineage_field=lineage_field):
                with self.assertRaisesRegex(RuntimeError, "Registered model dataset lineage"):
                    SMOKE.validate_model_backtest_artifact(corrupted, **kwargs)
        corrupted_lineage = json.loads(json.dumps(artifact))
        corrupted_lineage["manifest"]["parameters"][
            "model_dataset_manifest_sha256"
        ] = "0" * 64
        refresh_artifact_hashes(corrupted_lineage)
        with self.assertRaisesRegex(RuntimeError, "Registered model dataset lineage"):
            SMOKE.validate_model_backtest_artifact(corrupted_lineage, **kwargs)
        forecast_fields = (
            "expected_absolute_return_5d",
            "expected_benchmark_return_5d",
            "expected_excess_return_5d",
        )
        valid_signal = artifact["manifest"]["events"][0]["signals"][0]
        for field in forecast_fields:
            for invalid_kind, invalid_value in (("missing", None), ("boolean", True)):
                corrupted = json.loads(json.dumps(artifact))
                signal = dict(valid_signal)
                if invalid_kind == "missing":
                    signal.pop(field)
                else:
                    signal[field] = invalid_value
                corrupted["manifest"]["events"][0]["signals"][0] = signal
                refresh_artifact_hashes(corrupted)
                with self.subTest(field=field, invalid_kind=invalid_kind):
                    with self.assertRaisesRegex(
                        RuntimeError, "forecast is missing or non-finite"
                    ):
                        SMOKE.validate_model_backtest_artifact(corrupted, **kwargs)
            for invalid_kind, invalid_value in (
                ("nan", float("nan")),
                ("infinity", float("inf")),
            ):
                corrupted = json.loads(json.dumps(artifact))
                corrupted["manifest"]["events"][0]["signals"][0][field] = invalid_value
                with self.subTest(field=field, invalid_kind=invalid_kind):
                    with self.assertRaisesRegex(RuntimeError, "not canonical JSON"):
                        SMOKE.validate_model_backtest_artifact(corrupted, **kwargs)

        mismatched_benchmark = json.loads(json.dumps(artifact))
        mismatched_benchmark["performance"]["benchmark_equity"][1]["equity"] = 102.0
        refresh_artifact_hashes(mismatched_benchmark)
        with self.assertRaisesRegex(RuntimeError, "SPY adjusted-close bars"):
            SMOKE.validate_model_backtest_artifact(mismatched_benchmark, **kwargs)

        wrong_benchmark_forecast = json.loads(json.dumps(artifact))
        wrong_signal = wrong_benchmark_forecast["manifest"]["events"][0]["signals"][0]
        wrong_signal["expected_benchmark_return_5d"] += 0.01
        wrong_signal["expected_excess_return_5d"] = (
            wrong_signal["expected_absolute_return_5d"]
            - wrong_signal["expected_benchmark_return_5d"]
        )
        refresh_artifact_hashes(wrong_benchmark_forecast)
        with self.assertRaisesRegex(
            RuntimeError, "event benchmark forecast does not match the momentum baseline"
        ):
            SMOKE.validate_model_backtest_artifact(wrong_benchmark_forecast, **kwargs)

        missing_spy_bar = [
            row
            for row in bars
            if not (
                row["symbol"] == "SPY"
                and row["session"] == first_execution.isoformat()
            )
        ]
        with self.assertRaisesRegex(RuntimeError, "input-bar fingerprint"):
            SMOKE.validate_model_backtest_artifact(
                artifact, **{**kwargs, "bars": missing_spy_bar}
            )
        t061_kwargs = {
            **kwargs,
            "holdout_start": SMOKE.VERTICAL_MODEL_HOLDOUT_START,
            "holdout_end": SMOKE.VERTICAL_MODEL_HOLDOUT_END,
            "require_post_holdout": True,
        }
        SMOKE.validate_model_backtest_artifact(artifact, **t061_kwargs)
        with self.assertRaisesRegex(RuntimeError, "outside its declared holdout"):
            SMOKE.validate_model_backtest_artifact(
                artifact,
                **{
                    **t061_kwargs,
                    "start": SMOKE.VERTICAL_MODEL_HOLDOUT_END,
                    "end": SMOKE.VERTICAL_MODEL_HOLDOUT_END,
                },
            )
        for path, bad_value in (
            (("result", "daily", 1, "equity"), 99.0),
            (("result", "final_ledger", "fills", 0, "fee"), 0.0),
            (("manifest", "code_revision"), "e" * 40),
            (("manifest", "parameters", "model_bundle_version"), "1"),
        ):
            corrupted = json.loads(json.dumps(artifact))
            target = corrupted
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = bad_value
            refresh_artifact_hashes(corrupted)
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                SMOKE.validate_model_backtest_artifact(corrupted, **kwargs)
        missing_forecast = json.loads(json.dumps(artifact))
        missing_forecast["manifest"]["events"][0]["signals"] = []
        refresh_artifact_hashes(missing_forecast)
        with self.assertRaisesRegex(RuntimeError, "target weights do not match saved forecasts"):
            SMOKE.validate_model_backtest_artifact(missing_forecast, **kwargs)
        missing_rebalance = json.loads(json.dumps(artifact))
        missing_rebalance["manifest"]["events"].pop()
        refresh_artifact_hashes(missing_rebalance)
        with self.assertRaisesRegex(RuntimeError, "every scheduled weekly rebalance"):
            SMOKE.validate_model_backtest_artifact(missing_rebalance, **kwargs)
        over_limit = json.loads(json.dumps(artifact))
        over_limit_fill = over_limit["result"]["final_ledger"]["fills"][0]["fill"]
        over_limit_bar = next(
            row
            for row in bars
            if row["symbol"] == over_limit_fill["symbol"]
            and row["session"] == over_limit_fill["session"]
        )
        quantity_above_participation = (
            over_limit_bar["volume"]
            * over_limit["manifest"]["parameters"]["participation_rate"]
            + 1.0
        )
        over_limit_fill.update(
            requested_quantity=quantity_above_participation,
            filled_quantity=quantity_above_participation,
            unfilled_quantity=0.0,
        )
        refresh_artifact_hashes(over_limit)
        with self.assertRaisesRegex(RuntimeError, "participation limits"):
            SMOKE.validate_model_backtest_artifact(over_limit, **kwargs)
        with self.assertRaisesRegex(RuntimeError, "outside its declared holdout"):
            SMOKE.validate_model_backtest_artifact(
                artifact, **{**kwargs, "end": SMOKE.SMOKE_HOLDOUT_END.replace(year=2025)}
            )

    def test_registered_model_event_allows_partial_signals_for_threshold_and_held_symbols(self):
        api_forecasts = {"QLSMOKE": -0.02, "QLOMIT": -0.04, "QLHIGH": 0.03}
        event = {
            "actual_weights": {"QLSMOKE": 0.1},
            "signals": [
                {
                    "symbol": "QLSMOKE",
                    "expected_absolute_return_5d": -0.02,
                    "expected_benchmark_return_5d": 0.01,
                    "expected_excess_return_5d": -0.03,
                },
                {
                    "symbol": "QLHIGH",
                    "expected_absolute_return_5d": 0.03,
                    "expected_benchmark_return_5d": 0.01,
                    "expected_excess_return_5d": 0.02,
                },
            ],
        }

        SMOKE._validate_event_signal_selection(api_forecasts, event, threshold=-0.01)
        missing_above_threshold = {
            **event,
            "signals": [event["signals"][0]],
        }
        with self.assertRaisesRegex(RuntimeError, "threshold and held-position selection"):
            SMOKE._validate_event_signal_selection(
                api_forecasts, missing_above_threshold, threshold=-0.01
            )
        included_below_threshold = {
            **event,
            "signals": [
                *event["signals"],
                {
                    "symbol": "QLOMIT",
                    "expected_absolute_return_5d": -0.04,
                    "expected_benchmark_return_5d": 0.01,
                    "expected_excess_return_5d": -0.05,
                },
            ],
        }
        with self.assertRaisesRegex(RuntimeError, "threshold and held-position selection"):
            SMOKE._validate_event_signal_selection(
                api_forecasts, included_below_threshold, threshold=-0.01
            )

    def test_general_registered_model_backtest_binds_forecasts_and_strategy_identity(self):
        source = SCRIPT.read_text(encoding="utf-8")
        main_flow = source.split("def main()", 1)[1]
        forecast_validator = source.split(
            "def _validate_registered_model_event_forecasts(", 1
        )[1].split("\ndef ", 1)[0]

        for contract in (
            'page.request.post(\n            f"{BASE_URL}/api/models/{model_id}/predict"',
            '"as_of": signal_session',
            '"eligible_symbols": eligible_symbols',
            'inference.get("artifact_id") != model_id',
            'inference.get("model_type") != "ridge"',
            'inference.get("model_version") != expected_bundle_version',
            'inference.get("target") != "absolute_five_session_open_to_open_return"',
            'inference.get("signal_session") != signal_session',
            'inference.get("forecast_only") is not True',
            'inference.get("orders_created") is not False',
            "set(api_forecasts) != set(eligible_symbols)",
            "_validate_event_signal_selection(api_forecasts, event, threshold)",
        ):
            with self.subTest(forecast_contract=contract):
                self.assertIn(contract, forecast_validator)

        self.assertEqual(
            main_flow.count("_validate_registered_model_event_forecasts("), 1
        )
        self.assertIn('"threshold": -1.0', main_flow)
        self.assertIn('"max_weight": 0.20', main_flow)
        self.assertIn('saved_config.get("threshold") != -1.0', main_flow)
        self.assertIn('saved_config.get("max_weight") != 0.20', main_flow)
        self.assertIn(
            'f"{BASE_URL}/api/backtests?limit=100&status=completed"', main_flow
        )
        for completed_job_identity_guard in (
            r'completed_job_response\.get\("strategy_id"\)\s*!=\s*strategy\["id"\]',
            r'completed_job_response\.get\("strategy_version"\)\s*!=\s*strategy\["version"\]',
            r'restarted_completed_job_response\.get\("strategy_id"\)\s*!=\s*strategy\["id"\]',
            r'restarted_completed_job_response\.get\("strategy_version"\)\s*!=\s*strategy\["version"\]',
        ):
            with self.subTest(completed_job_identity_guard=completed_job_identity_guard):
                self.assertRegex(main_flow, completed_job_identity_guard)

    def test_synthetic_model_bundle_is_pinned_to_the_checked_out_sha(self):
        source = SCRIPT.read_text(encoding="utf-8")
        exporter = (SCRIPT.parent / "export_synthetic_model_smoke.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("def synthetic_model_bundle(source_revision: str)", source)
        self.assertIn("source_revision=source_revision", source)
        self.assertIn("checked_out_source_revision()", source)
        self.assertIn('env["QUANTLAB_CODE_REVISION"] = source_revision', source)
        self.assertIn(
            "make_synthetic_training_dataset_manifest(\n            training_directory,",
            exporter,
        )
        self.assertIn("run_training_job(", exporter)
        self.assertIn("checked_out_source_revision()", exporter)
        self.assertIn('(stage / "dataset-manifest.json").write_bytes(dataset_manifest)', exporter)
        self.assertIn("metadata.get(\"source_revision\") != source_revision", exporter)
        self.assertIn("\"synthetic_only\": True", exporter)
        self.assertIn("\"performance_claim\": False", exporter)
        self.assertIn("synthetic import remains unverified", exporter)
        self.assertIn("\"training_result_sha256\"", exporter)

    def test_synthetic_model_export_includes_declared_development_end(self):
        spec = importlib.util.spec_from_file_location(
            "export_synthetic_model_smoke", SCRIPT.parent / "export_synthetic_model_smoke.py"
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        exporter = importlib.util.module_from_spec(spec)
        with patch.dict("sys.modules", {"colab_browser_smoke": SMOKE}):
            spec.loader.exec_module(exporter)

        revision = "a" * 40
        class StopBeforeTraining(Exception):
            pass

        def inspect_training_handoff(job_bundle, dataset_manifest, _directory, *, source_revision):
            job = json.loads(job_bundle)
            sessions = json.loads(dataset_manifest)["generator"]["sessions"]
            self.assertEqual(sessions[-1], job["dataset"]["development_end"])
            self.assertLess(sessions[-1], job["dataset"]["holdout_start"])
            self.assertEqual(source_revision, revision)
            raise StopBeforeTraining

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "synthetic-smoke"
            with (
                patch.object(exporter, "checked_out_source_revision", return_value=revision),
                patch.object(
                    quantlab_core, "run_training_job", side_effect=inspect_training_handoff
                ),
            ):
                with self.assertRaises(StopBeforeTraining):
                    exporter.export_smoke(revision, output)

    def test_targeted_backtest_mock_lists_jobs_before_any_submission(self):
        routes = {}
        page = SimpleNamespace(
            route=lambda pattern, handler: routes.setdefault(pattern, handler)
        )
        TARGETED.mock_backtest_progress(page)
        response = {}
        route = SimpleNamespace(
            request=SimpleNamespace(
                url="http://127.0.0.1:8765/api/backtests", method="GET"
            ),
            fulfill=lambda **kwargs: response.update(kwargs),
        )

        routes["**/api/backtests**"](route)

        self.assertEqual([row["id"] for row in response["json"]], [1, 2, 3])

    def test_targeted_browser_server_requests_an_ephemeral_listening_socket(self):
        with patch.object(TARGETED.socket, "socket") as create_socket:
            server = TARGETED.open_server_socket()

        create_socket.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind.assert_called_once_with(("127.0.0.1", 0))
        server.listen.assert_called_once_with(128)

    def test_targeted_browser_server_can_reserve_requested_port(self):
        with patch.object(TARGETED.socket, "socket"):
            server = TARGETED.open_server_socket(43210)

        server.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind.assert_called_once_with(("127.0.0.1", 43210))

    def test_targeted_browser_hands_reserved_socket_to_uvicorn(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")

        self.assertIn('"--fd",\n                        str(server.fileno())', source)
        self.assertIn('pass_fds=(server.fileno(),)', source)
        restart_function = source.index("def check_research_models")
        restart_start = source.index("    process.terminate()", restart_function)
        restart_end = source.index("        deadline = time.monotonic() + 30", restart_start)
        restart = source[restart_start:restart_end]
        self.assertIn("server = open_server_socket(port)", restart)
        self.assertIn('"--fd", str(server.fileno())', restart)
        self.assertIn("pass_fds=(server.fileno(),)", restart)
        self.assertNotIn("PORT = 8766", source)

    def test_targeted_navigation_waits_for_requested_active_link(self):
        calls = []
        active = SimpleNamespace(
            wait_for=lambda **kwargs: calls.append(("active.wait_for", kwargs)),
            count=lambda: 1,
            get_attribute=lambda name: "#paper-trading",
        )
        nav = SimpleNamespace(
            wait_for=lambda **kwargs: calls.append(("nav.wait_for", kwargs)),
            locator=lambda selector: calls.append(("selector", selector)) or active,
        )
        heading = SimpleNamespace(
            wait_for=lambda **kwargs: calls.append(("heading.wait_for", kwargs))
        )

        def get_by_role(role, *, name, **kwargs):
            calls.append(("get_by_role", role, name, kwargs))
            return nav if role == "navigation" else heading

        TARGETED.check_navigation(
            SimpleNamespace(get_by_role=get_by_role),
            "paper-trading",
            "Paper Trading",
            mobile=False,
        )

        self.assertIn(
            (
                "selector",
                'a[aria-current="location"][href="#paper-trading"]',
            ),
            calls,
        )
        self.assertIn(("active.wait_for", {"state": "visible", "timeout": 10000}), calls)

    def test_targeted_runner_uses_static_directory_override_and_keeps_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            custom_dir = Path(temporary) / "export"
            with patch.dict(os.environ, {"QUANTLAB_STATIC_DIR": str(custom_dir)}):
                self.assertEqual(TARGETED.configured_static_dir(), custom_dir.resolve())
            self.assertFalse(custom_dir.exists())

            custom_dir.mkdir()
            symlink_dir = Path(temporary) / "export-alias"
            symlink_dir.symlink_to(custom_dir, target_is_directory=True)
            with patch.dict(os.environ, {"QUANTLAB_STATIC_DIR": str(symlink_dir)}):
                configured_symlink = TARGETED.configured_static_dir()
            self.assertTrue(configured_symlink.is_symlink())
            with self.assertRaisesRegex(SystemExit, "export directory is missing or invalid"):
                TARGETED.require_static_export_bound_to_source(configured_symlink)

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                TARGETED.configured_static_dir(),
                (TARGETED.ROOT / "apps" / "web" / "out").resolve(),
            )

        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('platform.system() not in {"Linux", "Darwin"}', source)
        self.assertIn(
            "static_source_revision = require_static_export_bound_to_source(static_dir)",
            source,
        )
        self.assertIn('print(f"Static source revision: {static_source_revision}"', source)

    def test_targeted_runner_requires_a_full_lowercase_static_source_revision(self):
        with tempfile.TemporaryDirectory() as temporary:
            static_dir = Path(temporary)
            marker = static_dir / TARGETED.STATIC_SOURCE_REVISION_MARKER
            with self.assertRaisesRegex(SystemExit, "marker is missing or invalid"):
                TARGETED.read_static_source_revision(static_dir)

            for revision in ("a" * 40, "b" * 64):
                marker.write_text(revision + "\n", encoding="ascii")
                self.assertEqual(TARGETED.read_static_source_revision(static_dir), revision)

            for invalid in ("a" * 39, "A" * 40, "a" * 40 + "\nextra"):
                marker.write_text(invalid, encoding="ascii")
                with self.assertRaisesRegex(SystemExit, "full lowercase Git SHA"):
                    TARGETED.read_static_source_revision(static_dir)

            marker.unlink()
            marker.symlink_to(static_dir / "marker-target")
            (static_dir / "marker-target").write_text("c" * 40, encoding="ascii")
            with self.assertRaisesRegex(SystemExit, "marker is missing or invalid"):
                TARGETED.read_static_source_revision(static_dir)

    def test_targeted_runner_binds_static_html_revision_to_exact_source(self):
        source_sha = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            static_dir = Path(temporary)
            marker = static_dir / TARGETED.STATIC_SOURCE_REVISION_MARKER
            index = static_dir / "index.html"
            marker.write_text(source_sha + "\n", encoding="ascii")

            with self.assertRaisesRegex(SystemExit, "index.html is missing or invalid"):
                TARGETED.require_static_export_bound_to_source(static_dir)

            index.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "missing or ambiguous"):
                TARGETED.require_static_export_bound_to_source(static_dir)

            index.write_text(
                '<meta name="quantlab-source-revision" content="' + source_sha + '">\n',
                encoding="utf-8",
            )
            self.assertEqual(
                TARGETED.require_static_export_bound_to_source(static_dir), source_sha
            )

            index.write_text(
                '<meta name="other" name="quantlab-source-revision" '
                'content="' + source_sha + '">\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(SystemExit, "does not match its sidecar"):
                TARGETED.require_static_export_bound_to_source(static_dir)

            index.write_text(
                '<meta name="quantlab-source-revision" content="' + source_sha + '">\n'
                '<meta name="quantlab-source-revision" content="' + source_sha + '">\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(SystemExit, "missing or ambiguous"):
                TARGETED.require_static_export_bound_to_source(static_dir)

            index.write_text(
                '<meta name="quantlab-source-revision" content="' + "b" * 40 + '">\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(SystemExit, "does not match its sidecar"):
                TARGETED.require_static_export_bound_to_source(static_dir)

            index.unlink()
            target = static_dir / "index-target.html"
            target.write_text(
                '<meta name="quantlab-source-revision" content="' + source_sha + '">\n',
                encoding="utf-8",
            )
            index.symlink_to(target)
            with self.assertRaisesRegex(SystemExit, "index.html is missing or invalid"):
                TARGETED.require_static_export_bound_to_source(static_dir)

            symlinked_export = static_dir / "symlinked-export"
            symlinked_export.symlink_to(static_dir, target_is_directory=True)
            with self.assertRaisesRegex(SystemExit, "export directory is missing or invalid"):
                TARGETED.require_static_export_bound_to_source(symlinked_export)

    def test_targeted_manifest_uses_full_head_sha_and_checks_only_tracked_changes(self):
        source_sha = "a" * 40
        with patch.object(
            TARGETED.subprocess,
            "run",
            side_effect=[SimpleNamespace(stdout=source_sha + "\n"), SimpleNamespace(stdout="")],
        ) as run:
            self.assertEqual(TARGETED.checked_out_source_sha(), source_sha)
            TARGETED.require_clean_tracked_worktree()

        self.assertEqual(run.call_args_list[0].args[0], ["git", "rev-parse", "HEAD"])
        status_command = run.call_args_list[1].args[0]
        self.assertEqual(status_command[:3], ["git", "status", "--porcelain"])
        self.assertIn("--untracked-files=no", status_command)

        with patch.object(
            TARGETED.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=" M scripts/colab_browser_targeted.py\n"),
        ):
            with self.assertRaisesRegex(SystemExit, "tracked worktree changes"):
                TARGETED.require_clean_tracked_worktree()

        with patch.object(
            TARGETED.subprocess,
            "run",
            return_value=SimpleNamespace(stdout="main\n"),
        ):
            with self.assertRaisesRegex(SystemExit, "full lowercase checked-out Git SHA"):
                TARGETED.checked_out_source_sha()

    def test_targeted_server_environment_removes_review_and_pins_code_revision(self):
        ambient = {
            "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": "configured review",
            "TIINGO_RIGHTS_REVIEW_JSON": "configured review",
            "TIINGO_API_TOKEN": "configured token",
            "ALPACA_PAPER_API_KEY": "configured key",
            "QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "0",
            "QUANTLAB_CODE_REVISION": "ambient revision",
        }
        with patch.dict(os.environ, ambient):
            manifest_env = TARGETED.isolated_server_environment("a" * 40)
            default_env = TARGETED.isolated_server_environment()

        self.assertNotIn("ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON", manifest_env)
        self.assertNotIn("TIINGO_RIGHTS_REVIEW_JSON", manifest_env)
        self.assertNotIn("TIINGO_API_TOKEN", manifest_env)
        self.assertNotIn("ALPACA_PAPER_API_KEY", manifest_env)
        self.assertEqual(manifest_env["QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS"], "1")
        self.assertEqual(manifest_env["QUANTLAB_CODE_REVISION"], "a" * 40)
        self.assertEqual(default_env["QUANTLAB_CODE_REVISION"], "ambient revision")
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("env = isolated_server_environment(checked_out_sha)", source)
        compatibility_call = source.index(
            "require_static_export_compatible(static_source_revision, checked_out_sha)"
        )
        manifest_branch = source.index("if args.manifest is not None:", compatibility_call)
        self.assertLess(compatibility_call, manifest_branch)

    def test_targeted_manifest_allows_docs_only_changes_and_rejects_app_code_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)

            def git(*args):
                return subprocess.run(
                    ["git", *args],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()

            git("init", "--quiet")
            git("config", "user.name", "QuantLab test")
            git("config", "user.email", "quantlab-test@example.invalid")
            app_file = repo / "apps" / "web" / "app.js"
            app_file.parent.mkdir(parents=True)
            app_file.write_text("base app\n", encoding="utf-8")
            api_runtime_file = repo / "apps" / "api" / "app" / "main.py"
            api_runtime_file.parent.mkdir(parents=True)
            api_runtime_file.write_text("base api runtime\n", encoding="utf-8")
            api_migration_file = repo / "apps" / "api" / "migrations" / "001_init.sql"
            api_migration_file.parent.mkdir(parents=True)
            api_migration_file.write_text("base migration\n", encoding="utf-8")
            api_test_file = repo / "apps" / "api" / "tests" / "test_api.py"
            api_test_file.parent.mkdir(parents=True)
            api_test_file.write_text("base api test\n", encoding="utf-8")
            lock_file = repo / "uv.lock"
            lock_file.write_text("base dependencies\n", encoding="utf-8")
            docs_file = repo / "TASKS.md"
            docs_file.write_text("base docs\n", encoding="utf-8")
            git("add", "--all")
            git("commit", "--quiet", "-m", "base")
            static_sha = git("rev-parse", "HEAD")

            docs_file.write_text("updated docs\n", encoding="utf-8")
            git("add", "TASKS.md")
            git("commit", "--quiet", "-m", "docs only")
            docs_sha = git("rev-parse", "HEAD")
            api_test_file.write_text("updated api test\n", encoding="utf-8")
            git("add", "apps/api/tests/test_api.py")
            git("commit", "--quiet", "-m", "api test only")
            api_test_sha = git("rev-parse", "HEAD")

            with patch.object(TARGETED, "ROOT", repo):
                TARGETED.require_static_export_compatible(static_sha, docs_sha)
                TARGETED.require_static_export_compatible(static_sha, api_test_sha)

                for path, relative_path in (
                    (app_file, "apps/web/app.js"),
                    (api_runtime_file, "apps/api/app/main.py"),
                    (api_migration_file, "apps/api/migrations/001_init.sql"),
                    (lock_file, "uv.lock"),
                ):
                    git("checkout", "--quiet", "--detach", static_sha)
                    path.write_text("changed\n", encoding="utf-8")
                    git("add", relative_path)
                    git("commit", "--quiet", "-m", f"change {relative_path}")
                    changed_sha = git("rev-parse", "HEAD")
                    with self.assertRaisesRegex(SystemExit, "app-code changes"):
                        TARGETED.require_static_export_compatible(static_sha, changed_sha)

    def test_targeted_manifest_writes_one_section_with_sha_and_responsive_metrics(self):
        source_sha = "a" * 40
        static_sha = "b" * 40
        checks = {
            "desktop": {
                "heading": "Overview",
                "navigation": "Main navigation",
                "passed": True,
            },
            "mobile": {
                "390": {
                    "heading": "Overview",
                    "navigation": "Mobile navigation",
                    "passed": True,
                },
                "320": {
                    "heading": "Overview",
                    "navigation": "Mobile navigation",
                    "passed": True,
                },
            },
        }
        metrics = {
            390: {"viewport": 390, "documentWidth": 390, "bodyWidth": 390},
            320: {"viewport": 320, "documentWidth": 320, "bodyWidth": 320},
        }
        with tempfile.TemporaryDirectory() as temporary:
            manifest_path = Path(temporary) / "overview.json"
            written_path = TARGETED.write_section_manifest(
                manifest_path,
                section="overview",
                source_sha=source_sha,
                static_source_sha=static_sha,
                platform_name="Darwin",
                architecture="arm64",
                heading_navigation_checks=checks,
                responsive_metrics=metrics,
            )
            written = json.loads(written_path.read_text(encoding="utf-8"))

        self.assertEqual(written["source_sha"], source_sha)
        self.assertEqual(written["static_export_source_sha"], static_sha)
        self.assertEqual(written["format"], "quantlab-t087-responsive-acceptance-v1")
        self.assertEqual(written["platform"], "Darwin")
        self.assertEqual(written["architecture"], "arm64")
        self.assertEqual(len(written["entries"]), 1)
        entry = written["entries"][0]
        self.assertEqual(entry["section"], "overview")
        self.assertEqual(entry["status"], "passed")
        self.assertEqual(entry["heading_navigation_checks"], checks)
        self.assertEqual(entry["responsive_metrics"], {"390": metrics[390], "320": metrics[320]})

    def test_targeted_responsive_layout_checks_populated_sections_at_mobile_widths(self):
        class Page:
            def __init__(self):
                self.viewport = None
                self.section_id = None
                self.metrics = {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [],
                    "tables": [],
                }

            def set_viewport_size(self, viewport):
                self.viewport = viewport

            def evaluate(self, expression, section_id):
                self.expression = expression
                self.section_id = section_id
                return self.metrics

        page = Page()
        metrics = TARGETED.check_populated_responsive_layout(page, "portfolio", 320)

        self.assertEqual(page.viewport, {"width": 320, "height": 844})
        self.assertEqual(page.section_id, "portfolio")
        self.assertEqual(metrics, page.metrics)
        self.assertIn("document.documentElement.scrollWidth", page.expression)
        self.assertIn("section?.getBoundingClientRect()", page.expression)

        page.metrics["documentWidth"] = 321
        with self.assertRaisesRegex(AssertionError, "#portfolio.*320px"):
            TARGETED.check_populated_responsive_layout(page, "portfolio", 320)

        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("for width in (390, 320):", source)
        self.assertIn("check_populated_responsive_layout(", source)
        self.assertIn("page, args.section, width", source)
        self.assertIn(
            "a[href], button, input, select, textarea, summary, [role=\"button\"]",
            source,
        )

    def test_targeted_responsive_layout_rejects_clipped_controls(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                return {
                    "viewport": 390,
                    "documentWidth": 390,
                    "bodyWidth": 390,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 390,
                    "controls": [
                        {"left": -1, "right": 40, "visible": True, "enabled": True}
                    ],
                    "tables": [],
                }

        with self.assertRaisesRegex(AssertionError, "Visible controls are clipped"):
            TARGETED.check_populated_responsive_layout(Page(), "settings", 390)

    def test_targeted_responsive_layout_requires_enabled_control_when_present(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                return {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [
                        {"left": 8, "right": 40, "visible": True, "enabled": False}
                    ],
                    "tables": [],
                }

        with self.assertRaisesRegex(AssertionError, "no enabled visible control"):
            TARGETED.check_populated_responsive_layout(Page(), "paper-trading", 320)

    def test_targeted_responsive_layout_rejects_sections_with_only_hidden_controls(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                return {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [
                        {"left": 8, "right": 40, "visible": False, "enabled": True}
                    ],
                    "tables": [],
                }

        with self.assertRaisesRegex(AssertionError, "no enabled visible control"):
            TARGETED.check_populated_responsive_layout(Page(), "settings", 320)

    def test_targeted_responsive_layout_allows_sections_without_controls(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                return {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [],
                    "tables": [],
                }

        TARGETED.check_populated_responsive_layout(Page(), "portfolio", 320)

    def test_targeted_responsive_layout_allows_contained_scrollable_table(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                return {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [
                        {"left": 8, "right": 40, "visible": True, "enabled": True}
                    ],
                    "tables": [{
                        "visible": True, "overflowing": True,
                        "wrapperPresent": True,
                        "wrapperContained": True, "wrapperScrollable": True,
                    }],
                }

        TARGETED.check_populated_responsive_layout(Page(), "portfolio", 320)

    def test_targeted_responsive_layout_rejects_overflowing_table_without_wrapper(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                self.expression = expression
                return {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [],
                    "tables": [{
                        "visible": True, "overflowing": True,
                        "wrapperPresent": False,
                        "wrapperContained": False, "wrapperScrollable": False,
                    }],
                }

        page = Page()
        with self.assertRaisesRegex(AssertionError, "contained horizontally scrollable wrapper"):
            TARGETED.check_populated_responsive_layout(page, "portfolio", 320)
        self.assertIn("section?.querySelectorAll('table')", page.expression)

    def test_targeted_layout_allows_scrollable_table_control(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                self.expression = expression
                return {
                    "viewport": 320,
                    "documentWidth": 320,
                    "bodyWidth": 320,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 320,
                    "controls": [
                        {
                            "left": 260,
                            "right": 380,
                            "visible": True,
                            "enabled": True,
                            "scrollableTable": True,
                        }
                    ],
                    "tables": [{
                        "visible": True, "overflowing": True,
                        "wrapperPresent": True,
                        "wrapperContained": True, "wrapperScrollable": True,
                    }],
                }

        page = Page()
        TARGETED.check_populated_responsive_layout(page, "market-data", 320)
        self.assertIn("control.closest('.table-scroll')", page.expression)

    def test_targeted_layout_allows_scrollable_mobile_navigation_control(self):
        class Page:
            def set_viewport_size(self, viewport):
                pass

            def evaluate(self, expression, section_id):
                self.expression = expression
                return {
                    "viewport": 390,
                    "documentWidth": 390,
                    "bodyWidth": 390,
                    "sectionVisible": True,
                    "sectionLeft": 0,
                    "sectionRight": 390,
                    "controls": [
                        {
                            "left": 361,
                            "right": 451,
                            "visible": True,
                            "enabled": True,
                            "scrollableNavigation": True,
                        }
                    ],
                    "tables": [],
                }

        page = Page()
        TARGETED.check_populated_responsive_layout(page, "overview", 390)
        self.assertIn("control.closest('.mobile-nav')", page.expression)

    def test_targeted_dashboard_check_covers_alerts_and_training_history(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")

        self.assertIn("def mock_dashboard_alerts(page)", source)
        self.assertIn("def check_dashboard_alerts(page)", source)
        self.assertIn("Experiment #902 failed", source)
        self.assertIn("Backtest #901 failed", source)
        self.assertIn("def mock_dashboard_training_history(page)", source)
        self.assertIn("def check_dashboard_training_history(page, active_model: dict)", source)
        self.assertIn('"a" * 64', source)
        self.assertIn('"b" * 64', source)
        self.assertIn('"width": 320', source)
        self.assertIn("def seed_dashboard_synthetic_active_model(page, base_url: str)", source)
        self.assertIn("synthetic_model_bundle(checked_out_source_revision())", source)
        self.assertIn('f"{base_url}/api/models/import"', source)
        self.assertIn('f"{base_url}/api/models/{artifact_id}/register"', source)
        self.assertIn('f"{base_url}/api/models/{artifact_id}/activate"', source)
        self.assertIn("check_dashboard_training_history(page, dashboard_active_model)", source)
        self.assertIn('"Dashboard active-model history overflows at 320px"', source)
        self.assertIn("def mock_dashboard_paper_account_details(page)", source)
        self.assertIn("def check_dashboard_paper_account_loading(page, state: dict)", source)
        self.assertIn('state["pending_details"].append(route)', source)
        self.assertIn('"Loading training records…"', source)

    def test_targeted_dashboard_check_renders_a_persisted_completed_backtest(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        check = source.split("def check_dashboard_completed_backtest(", 1)[1].split(
            "\ndef mock_dashboard_paper_account_details", 1
        )[0]

        self.assertIn(
            'page.request.get(f"{base_url}/api/backtests?status=completed")', check
        )
        self.assertIn("APIRequestContext response GET", check)
        self.assertIn('item.get("id") == job_id', check)
        self.assertIn('job.get("artifact_id") != artifact.get("run_id")', check)
        self.assertIn('"Latest persisted backtest performance"', check)
        self.assertIn('"Portfolio and SPY benchmark equity over time"', check)
        self.assertIn('"Annualized strategy return (CAGR; 252 sessions/year)"', check)
        self.assertIn('"Run-period return relative to SPY"', check)
        self.assertIn("strategy_version", check)
        self.assertIn("unknown", check)
        self.assertIn('path == "/api/backtests"', source)
        self.assertIn("path == dashboard_backtest_result_path", source)
        self.assertIn('"requestfailed"', source)
        self.assertIn("status=response.status", source)
        self.assertIn("failure=request.failure", source)
        self.assertIn("response.text()[:500]", source)
        self.assertIn('page.locator("#overview").inner_text(', source)
        self.assertIn("Dashboard Overview rendered text:", source)
        self.assertIn("Relevant backtest API events:", source)
        self.assertIn(
            'summary.get_by_role("status").filter(has_text=expected_status)', check
        )
        self.assertIn('summary.locator(".equity-empty").inner_text()', check)
        self.assertIn(
            "dashboard_backtest_fixture = create_synthetic_portfolio_backtest(", source
        )
        self.assertIn("check_dashboard_completed_backtest(", source)

    def test_t042_dashboard_acceptance_is_generated_and_exactly_scoped(self):
        args = SMOKE.parse_args(
            ["--t042-dashboard-persistence-only"], source_revision="a" * 40
        )
        self.assertTrue(args.t042_dashboard_persistence_only)
        base_url = "http://127.0.0.1:8765"
        self.assertTrue(
            SMOKE.should_fail_t042_dashboard_history(
                SimpleNamespace(method="GET", url=f"{base_url}/api/backtests"), base_url
            )
        )
        for request in (
            SimpleNamespace(
                method="GET",
                url="http://127.0.0.1:8765/api/backtests?status=completed",
            ),
            SimpleNamespace(
                method="GET",
                url="http://127.0.0.1:8765/api/backtests?status=failed",
            ),
            SimpleNamespace(method="GET", url="http://example.test/api/backtests"),
            SimpleNamespace(method="POST", url="http://127.0.0.1:8765/api/backtests"),
            SimpleNamespace(
                method="GET", url="http://127.0.0.1:8765/api/backtests/42/result"
            ),
        ):
            with self.subTest(request=request):
                self.assertFalse(SMOKE.should_fail_t042_dashboard_history(request, base_url))

        external = SMOKE.t042_external_request_evidence(
            SimpleNamespace(
                method="GET",
                url="https://alice:password@provider.example/private?token=secret#fragment",
            )
        )
        self.assertEqual(external, {"method": "GET", "hostname": "provider.example"})
        for sensitive in ("alice", "password", "/private", "secret", "fragment"):
            self.assertNotIn(sensitive, json.dumps(external))

        smoke_source = SCRIPT.read_text(encoding="utf-8")
        packaged_flow = smoke_source.split("def run_t042_packaged_dashboard_mode(", 1)[1].split(
            "\ndef prepare_isolated_t068_data_dir", 1
        )[0]
        caller_owned_t042_call = smoke_source.split(
            "process = run_t048_backtest_job_lifecycle(", 1
        )[1].split("\n                            )", 1)[0]
        self.assertIn("managed_t042_packaged=True", packaged_flow)
        self.assertIn("t042_dashboard_persistence=", caller_owned_t042_call)
        self.assertNotIn("managed_t042_packaged", caller_owned_t042_call)
        external_guard = smoke_source.split("def guard_t042_browser_request(", 1)[1].split(
            "t042_network_guard =", 1
        )[0]
        self.assertIn("t042_external_request_evidence(request)", external_guard)
        self.assertNotIn('"url": request.url', external_guard)
        smoke_flow = smoke_source.split("def run_t042_dashboard_persistence(", 1)[1].split(
            "\ndef model_backtest_receipt", 1
        )[0]
        for required in (
            "targeted.check_t042_dashboard_persistence(",
            'page.reload(wait_until="domcontentloaded", timeout=30000)',
            'page.route("**/api/backtests*", fail_unfiltered_history)',
            "route.fallback()",
            '"credential_lookups_disabled": True',
            '"result_sha256": result_sha256',
            "targeted.check_t042_mobile_keyboard_navigation(page, BASE_URL, width)",
            '"api_restart_persistence": True',
            '"page_reload_persistence": True',
        ):
            with self.subTest(required=required):
                self.assertIn(required, smoke_flow)
        for required in (
            "fresh empty --data-dir",
            "stop it in a shell finally/trap",
            "output `stopped` as cleanup evidence",
        ):
            with self.subTest(required=required):
                self.assertIn(required, smoke_source)
        self.assertNotIn("mock_dashboard_", smoke_flow)

        targeted_source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        mobile_check = targeted_source.split(
            "def check_t042_mobile_keyboard_navigation(", 1
        )[1].split("\ndef mock_dashboard_paper_account_details", 1)[0]
        for required in (
            'page.keyboard.press("Tab")',
            'page.keyboard.press("Enter")',
            'focus["outlineWidth"] < 2',
            '"fragment": "#settings"',
            '"current": "#settings"',
            '"heading": "Settings"',
        ):
            with self.subTest(required=required):
                self.assertIn(required, mobile_check)

    def test_model_strategy_preserves_edited_source_and_hashes_normalized_numbers(self):
        raw = {
            "eligibility_source": "edited copy",
            "threshold": -1, "risk_aversion": 1, "turnover_penalty": 0,
        }
        expected = {**raw, "threshold": -1.0, "risk_aversion": 1.0, "turnover_penalty": 0.0}
        normalized = SMOKE._model_backtest_config({"config": raw})
        self.assertEqual(
            json.dumps(normalized, sort_keys=True), json.dumps(expected, sort_keys=True)
        )
        self.assertIs(type(raw["threshold"]), int)

    def test_strategy_browser_smoke_covers_positive_ui_lifecycle(self):
        source = SCRIPT.read_text(encoding="utf-8")
        lifecycle = source.split("def exercise_strategy_ui_lifecycle(", 1)[1].split(
            "\ndef wait_for_completed_status", 1
        )[0]

        for contract in (
            'f"{BASE_URL}/api/strategies/{strategy_id}"',
            'strategy_list.get_by_role("listitem").filter(',
            'rf"v\\d+ · #{strategy_id}(?!\\d)"',
            'strategy_row.wait_for(state="detached", timeout=30000)',
            'name=f"Edit {strategy_name}"',
            'name="Save changes"',
            'f"{eligibility_source} browser smoke edit"',
            'edited.get("version") != initial_version + 1',
            'name=f"Duplicate {strategy_name}"',
            'duplicate.get("config") != edited_config',
            'name=f"Archive {strategy_name}"',
            'state="detached"',
            'any(row.get("id") == strategy_id for row in active_strategies)',
        ):
            self.assertIn(contract, lifecycle)
        self.assertEqual(
            source.count("strategy = exercise_strategy_ui_lifecycle(page, strategy)"), 2
        )

    def test_synthetic_demo_strategy_persists_after_restart_without_mutation(self):
        source = SCRIPT.read_text(encoding="utf-8")
        strategy_check = source.split(
            "def check_synthetic_demo_strategy_after_restart(", 1
        )[1].split("\ndef synthetic_model_bundle(", 1)[0]

        self.assertIn('for key in ("id", "name", "version", "config")', source)
        self.assertIn('f"{BASE_URL}/api/strategies/{strategy_id}"', strategy_check)
        self.assertIn('f"{BASE_URL}/api/strategies"', strategy_check)
        self.assertIn('strategy.get(key) for key in expected', strategy_check)
        self.assertIn('page.goto(f"{BASE_URL}/#strategies"', strategy_check)
        self.assertIn('name="Strategies list"', strategy_check)
        self.assertIn('v{expected[\'version\']} · #{strategy_id}', strategy_check)
        for forbidden in (
            'request.post(',
            'request.patch(',
            'request.delete(',
            '/api/backtests',
            '/orders',
            '/targets',
        ):
            self.assertNotIn(forbidden, strategy_check)

        after_final_restart = source.rsplit(
            "process = restart_smoke_api(process, env=env, log_path=log_path)", 1
        )[1]
        self.assertLess(
            after_final_restart.index("check_synthetic_market_data_after_restart("),
            after_final_restart.index("check_synthetic_demo_strategy_after_restart("),
        )
        self.assertIn("page, demo_strategy_snapshot", after_final_restart)

    def test_demo_response_matches_path_with_query_string(self):
        response = SimpleNamespace(
            url="http://127.0.0.1:8765/api/market-data/demo?start=2019-10-01&end=2024-02-02",
            request=SimpleNamespace(method="POST"),
        )

        self.assertTrue(
            SMOKE.response_matches(response, "/api/market-data/demo", "POST")
        )

    def test_transient_result_failure_retries_after_refreshing_completed_jobs(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('"button", name="Refresh", exact=True', source)
        self.assertIn('result_error.wait_for(state="hidden", timeout=30000)', source)
        self.assertIn('result_requests["count"] += 1', source)
        self.assertIn('manual_refresh_started = {"value": False}', source)
        self.assertIn('result_requests["after_manual_refresh"] += 1', source)
        self.assertIn('result_requests["after_manual_refresh"] < 1', source)
        self.assertNotIn('result_requests["count"] != 2', source)

    def test_registered_ridge_retry_uses_one_submission_and_persists_the_same_run(self):
        class FakeRoute:
            def __init__(self):
                self.action = None

            def fulfill(self, **kwargs):
                self.action = ("fulfill", kwargs)

            def continue_(self):
                self.action = ("continue", None)

            def fallback(self):
                self.action = ("fallback", None)

        reads = {"count": 0}
        first, second = FakeRoute(), FakeRoute()
        SMOKE.fail_first_backtest_result_read(first, reads)
        SMOKE.fail_first_backtest_result_read(second, reads)

        self.assertEqual(first.action[0], "fulfill")
        self.assertEqual(first.action[1]["status"], 503)
        self.assertEqual(first.action[1]["content_type"], "application/json")
        self.assertEqual(second.action, ("continue", None))
        self.assertEqual(reads, {"count": 2})

        guarded_reads = {"count": 1}
        guarded = FakeRoute()
        SMOKE.fail_first_backtest_result_read(guarded, guarded_reads, fallback=True)
        self.assertEqual(guarded.action, ("fallback", None))
        self.assertEqual(guarded_reads, {"count": 2})

        source = SCRIPT.read_text(encoding="utf-8")
        focused_flow = source.split("def run_registered_ridge_backtest(", 1)[1].split(
            "def run_t048_backtest_job_lifecycle(", 1
        )[0]
        route_start = focused_flow.index("page.route(result_route, retry_result_read)")
        submission_click = focused_flow.index(
            'page.get_by_role("button", name="Run backtest").click()'
        )
        self.assertLess(route_start, submission_click)
        self.assertIn("page.route(result_route, retry_result_read)", focused_flow)
        self.assertIn('result_route = "**/api/backtests/*/result"', focused_flow)
        self.assertIn('result_reads["count"] < 2', focused_flow)
        self.assertIn(
            'backtest_section.get_by_role("button", name="Retry result", exact=True).click()',
            focused_flow,
        )
        self.assertIn("len(backtest_submissions) != 1", focused_flow)
        self.assertIn('page.remove_listener("request", count_backtest_submission)', focused_flow)
        self.assertNotIn('page.off("request", count_backtest_submission)', focused_flow)
        self.assertIn("persisted_job.get(\"completed_sessions\")", focused_flow)
        self.assertIn("result_response.json() != artifact", focused_flow)
        self.assertIn("restarted_result.json() != artifact", focused_flow)
        self.assertIn("restarted_export.json() != artifact", focused_flow)
        self.assertIn("restarted_job_data.get(\"id\") != job_id", focused_flow)
        self.assertEqual(
            focused_flow.count("assert_completed_backtest_ui(page, job_id)"), 2
        )
        retry_guard = focused_flow.index('if result_reads["count"] < 2')
        first_ui_check = focused_flow.index("assert_completed_backtest_ui(page, job_id)")
        restart = focused_flow.index("process = restart_smoke_api(")
        reload = focused_flow.index('page.reload(wait_until="domcontentloaded"')
        reselection = focused_flow.index('run_select.select_option(str(job_id))')
        second_ui_check = focused_flow.rindex("assert_completed_backtest_ui(page, job_id)")
        self.assertLess(retry_guard, first_ui_check)
        self.assertLess(first_ui_check, restart)
        self.assertLess(restart, reload)
        self.assertLess(reload, reselection)
        self.assertLess(reselection, second_ui_check)
        self.assertIn('run_select.select_option(str(job_id))', focused_flow)
        self.assertIn('hashlib.sha256(export.body()).hexdigest()', focused_flow)
        self.assertIn('hashlib.sha256(result_response.body()).hexdigest()', focused_flow)
        self.assertIn("result_sha256 != export_sha256", focused_flow)
        initial_hash_comparison = focused_flow.index("or result_sha256 != export_sha256")
        self.assertLess(initial_hash_comparison, restart)
        restarted_result_hash = focused_flow.index(
            'hashlib.sha256(restarted_result.body()).hexdigest() != result_sha256'
        )
        restarted_export_hash = focused_flow.index(
            'hashlib.sha256(restarted_export.body()).hexdigest() != export_sha256'
        )
        self.assertLess(restart, restarted_result_hash)
        self.assertLess(restart, restarted_export_hash)
        self.assertIn('date.fromisoformat(payload["start"]) <= holdout_end', focused_flow)
        self.assertIn("require_post_holdout=True", focused_flow)
        self.assertIn("validate_model_backtest_artifact(", focused_flow)
        self.assertIn("source_revision=source_revision", focused_flow)
        self.assertIn("expected_bundle_version=expected_bundle_version", focused_flow)
        self.assertIn("model_id=model_id", focused_flow)
        self.assertIn('manifest.get("provider_labels") != ["synthetic"]', source)
        self.assertIn('manifest.get("license_labels") != ["generated"]', source)
        self.assertIn('"synthetic_only": True', source)

    def test_t048_browser_acceptance_covers_generated_job_lifecycle_and_hashes(self):
        source = SCRIPT.read_text(encoding="utf-8")
        focused_flow = source.split("def run_t048_backtest_job_lifecycle(", 1)[1].split(
            "def model_backtest_receipt(", 1
        )[0]

        for required in (
            'demo.json().get("provider") != "synthetic"',
            'demo.json().get("license") != "generated"',
            'completed_submission.get("status") != "queued"',
            'job.get("status") in {"completed", "failed"}',
            'completed_job.get("completed_sessions") != completed_job.get("total_sessions")',
            'type(completed) is int',
            'type(total) is int',
            'and 0 <= completed <= total',
            'observations.append({"completed": completed, "total": total})',
            'or not progress',
            'result_error.wait_for(timeout=30000)',
            'name="Retry result", exact=True',
            'result_reads["count"] < 2',
            'len(submissions) != 1',
            'failed_submission.get("status") != "queued"',
            'observe_job(failed_id, "failed")',
            'failed_job.get("error") != T048_SAFE_FAILURE',
            'history.get_by_text(f"Run #{failed_id} · failed", exact=True)',
            'hashlib.sha256(result_bytes).hexdigest()',
            'hashlib.sha256(export_bytes).hexdigest()',
            'restart_smoke_api(',
            'failed_detail.json().get("status") != "failed"',
            'failed_detail.json().get("error") != T048_SAFE_FAILURE',
            'completed_detail.json().get("status") != "completed"',
            'hashlib.sha256(restarted_result.body()).hexdigest() != result_sha256',
            'hashlib.sha256(restarted_export.body()).hexdigest() != export_sha256',
            'history.get_by_role("alert").filter(has_text=T048_SAFE_FAILURE)',
            '"restart_persistence": True',
        ):
            with self.subTest(required=required):
                self.assertIn(required, focused_flow)
        self.assertNotIn("MutationObserver", focused_flow)
        self.assertNotIn("__quantlabT048Progress", focused_flow)

        self.assertIn('"result_sha256": result_sha256', focused_flow)
        self.assertIn('"export_sha256": export_sha256', focused_flow)
        self.assertIn("assert_completed_backtest_ui(page, completed_id)", focused_flow)
        visual_check = source.split("def assert_completed_backtest_ui(", 1)[1].split(
            "def run_t048_backtest_job_lifecycle(", 1
        )[0]
        for required in (
            'name="Equity and SPY benchmark", exact=True',
            'name="Drawdown", exact=True',
            'name="Portfolio equity (USD)"',
            'name="Drawdown"',
            '.chart-hit-area',
            '.chart-hover-label',
            'label.locator("tspan").all_text_contents()',
            'point.matrixTransform(svg.getScreenCTM())',
            '"early", 0',
            '"middle", count // 2',
            '"late", count - 1',
            'check_hover_samples(',
            'name="Order outcomes"',
            'name="Backtest order outcomes", exact=True',
            '"No fills in this run."',
            '"Run provenance and execution assumptions", exact=True',
            '"Persisted provenance and execution assumptions for run #{job_id}"',
            'get_by_role("rowheader", name=field, exact=True)',
            '"Corporate-action status"',
            '"approximations."',
            'f"/api/backtests/{job_id}/export"',
        ):
            with self.subTest(required=required):
                self.assertIn(required, visual_check)

    def test_settings_retry_smoke_requires_the_intercepted_failure_alert(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('page.get_by_role("alert").filter(', source)
        self.assertIn('has_text="temporary diagnostics failure"', source)
        self.assertIn('diagnostics_retry_allowed = {"value": False}', source)
        self.assertIn('if not diagnostics_retry_allowed["value"]:', source)
        self.assertIn('diagnostics_retry_allowed["value"] = True', source)
        self.assertIn('diagnostics_requests["count"] < 1', source)

    def test_synthetic_demo_strategy_assertion_is_scoped_to_strategies_list(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn(
            'page.get_by_role("region", name="Strategies list").get_by_text(',
            source,
        )

    def test_targeted_strategies_check_covers_stale_model_list_response(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")

        self.assertIn("def hold_initial_strategy_models(page)", source)
        self.assertIn('url.endsWith("/api/models")', source)
        self.assertIn("def mock_strategy_models(page)", source)
        self.assertIn('route.fulfill(json=[] if requests["count"] == 1 else [model])', source)
        self.assertIn("def check_strategy_model_list_race(page, artifact_id: str)", source)
        self.assertIn('registered_option.wait_for(state="attached", timeout=10000)', source)
        self.assertIn('nav.get_by_role("link", name="Overview").click()', source)
        self.assertIn('nav.get_by_role("link", name="Strategies").click()', source)
        self.assertIn(
            'page.wait_for_function("window.__quantlabStaleModelsParsed === true"',
            source,
        )
        self.assertIn('"Unlisted artifact" in registered_label', source)
        self.assertIn('check_strategy_model_list_race(page, strategy_model_artifact)', source)

    def test_targeted_settings_check_covers_degraded_worker_and_recovery(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")

        self.assertIn("def check_settings_worker_liveness(page, base_url: str)", source)
        self.assertIn('response = page.request.get(f"{base_url}/api/settings/diagnostics"', source)
        self.assertIn('payload["workers"]["backtest"] = "unavailable"', source)
        self.assertIn('payload["status"] = "degraded"', source)
        self.assertIn('page.get_by_role("alert")', source)
        self.assertIn('state["degraded"] = False', source)
        self.assertIn(
            'state["degraded"] = True\n    page.reload(wait_until="domcontentloaded")',
            source,
        )
        self.assertIn('name="Refresh diagnostics and log"', source)
        self.assertIn('if args.section == "settings":', source)
        self.assertIn("check_settings_worker_liveness(page, base_url)", source)

    def test_targeted_strategy_list_race_scopes_market_date_fields(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        check = source.split("def check_strategy_list_race(page)", 1)[1].split(
            "\ndef check_market_data_ingestion", 1
        )[0]

        self.assertIn('page.get_by_role("region", name="Market data lookup")', check)
        self.assertIn('market_data.get_by_label("Start date")', check)
        self.assertIn('market_data.get_by_label("End date")', check)
        self.assertEqual(
            check.count('strategy_option.wait_for(state="attached", timeout=10000)'),
            2,
        )

    def test_targeted_strategy_membership_csv_import_covers_preview_and_saved_strategy(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        check = source.split("def check_strategy_membership_csv_import(page)", 1)[1].split(
            "\ndef check_market_data_ingestion", 1
        )[0]

        self.assertIn('#strategy-eligibility-csv', check)
        self.assertIn('buffer": b"session,symbol\\n', check)
        self.assertIn("Imported 3 memberships across 2 sessions into the unsaved draft.", check)
        self.assertIn('"eligibility_source": "Operator supplied CSV"', check)
        self.assertIn('"eligible_symbols_by_session": {', check)
        self.assertIn('route.request.method == "POST"', check)
        self.assertIn('route.request.method == "PATCH"', check)
        self.assertIn('check_strategy_membership_csv_import(page)', source)
        self.assertIn('option[value="{strategy["id"]}"]', check)

    def test_targeted_strategies_check_covers_model_catalog_failure_and_retry(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")

        self.assertIn('"fail_next": False', source)
        self.assertIn(
            'route.fulfill(status=503, json={"detail": "temporary model catalog failure"})',
            source,
        )
        self.assertIn("def check_strategy_model_error_retry(", source)
        self.assertIn('has_text="Could not load registered models."', source)
        self.assertIn('name="Retry model list"', source)
        self.assertIn('check_strategy_model_error_retry(', source)
        retry_check = source.split("def check_strategy_model_error_retry(", 1)[1].split(
            "\ndef check_strategy_list_race", 1
        )[0]
        self.assertIn(
            'model_option.wait_for(state="attached", timeout=10000)', retry_check
        )

    def test_backtesting_empty_state_links_to_strategy_creation(self):
        app = SCRIPT.parents[1] / "apps" / "web" / "app"
        source = (app / "backtesting-panel.tsx").read_text(encoding="utf-8")
        page = (app / "page.tsx").read_text(encoding="utf-8")

        self.assertIn("Create a saved strategy before running a backtest.", source)
        self.assertIn('<a href="#strategies">Go to Strategies</a>', source)
        self.assertIn("strategiesLoaded && !strategies.some(s => !s.archived)", source)
        self.assertIn("setStrategiesLoaded(true)", page)
        self.assertIn("strategiesLoaded={strategiesLoaded}", page)

    def test_targeted_backtest_check_covers_measurable_session_progress(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")

        self.assertIn('page.route("**/api/backtests**", mock_backtests)', source)
        self.assertIn('"Backtest queued; waiting to start."', source)
        self.assertIn('"Preparing market data and strategy inputs."', source)
        self.assertIn('"Simulating 3 of 10 XNYS sessions."', source)
        self.assertIn('"Finalizing results and saving the backtest."', source)
        self.assertIn('name="Simulation session progress"', source)
        self.assertIn('progress.get_attribute("value") != "3"', source)
        self.assertIn('progress.get_attribute("max") != "10"', source)
        self.assertIn(
            'state.update(phase="simulating", completed_sessions=3, total_sessions=10)',
            source,
        )
        self.assertIn('"Simulation session progress is unavailable."', source)
        self.assertIn(
            'state.update(phase="simulating", completed_sessions=None, total_sessions=None)',
            source,
        )
        self.assertIn('page.route("**/api/backtests/*/result", mock_result)', source)
        self.assertLess(
            source.index('page.route("**/api/backtests**", mock_backtests)'),
            source.index('page.route("**/api/backtests/*/result", mock_result)'),
        )
        self.assertIn(
            'equity.get_by_text("View Equity and SPY benchmark data", exact=True).click()',
            source,
        )
        self.assertIn('"SPY benchmark equity (USD)"', source)
        self.assertIn('{"session": "2023-12-29", "equity": 99500}', source)
        self.assertIn('"2024-01-02", "equity": 100500', source)
        self.assertIn(
            'equity_table.locator("tbody tr th[scope=\'row\']").all_inner_texts()',
            source,
        )
        self.assertIn(
            'equity_sessions != ["2023-12-29", "2024-01-02", "2024-01-03"]',
            source,
        )
        self.assertIn('"$100500.00" not in equity_values', source)
        self.assertRegex(
            source,
            r'drawdown\.get_by_text\(\s*"View Portfolio drawdown from '
            r'previous peak data",\s*exact=True\s*\)\.click\(\)',
        )
        self.assertIn('"0.00%" not in drawdown_row.inner_text()', source)
        self.assertIn('"QLTEST",\n                                    "side": "buy"', source)
        self.assertRegex(
            source,
            r'fill_cells != \[\s*"2024-01-03",\s*"QLTEST",\s*"buy",\s*'
            r'"2\.0000",\s*"2\.0000",\s*"0\.0000",\s*"101\.25",\s*"0\.02",\s*\]',
        )
        self.assertIn('name="Order outcomes", exact=False', source)
        self.assertIn('name="Backtest order outcomes", exact=True', source)
        self.assertIn('"Order outcomes do not render their persisted synthetic trade"', source)

    def test_targeted_backtest_chart_hover_matches_accessible_table_rows(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        check = source.split("def check_backtest_progress(", 1)[1].split(
            "def check_backtest_", 1
        )[0]

        self.assertIn('equity_chart.hover(', check)
        self.assertIn('position={"x": equity_box["width"] / 2', check)
        self.assertIn('equity_tooltip.locator("tspan").all_text_contents()', check)
        self.assertIn("equity_row_cells[0]", check)
        self.assertIn('f"Portfolio: {equity_row_cells[1]} · SPY: {equity_row_cells[2]}"', check)
        self.assertIn('drawdown_chart.hover(', check)
        self.assertIn('position={"x": drawdown_box["width"] / 2', check)
        self.assertIn('drawdown_tooltip.locator("tspan").all_text_contents()', check)
        self.assertIn("drawdown_row_cells[0]", check)
        self.assertIn('f"Drawdown: {drawdown_row_cells[1]}"', check)

    def test_targeted_backtest_check_covers_slow_history_poll_without_overlap(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")

        self.assertIn('"delay_next_history": False', source)
        self.assertIn('time.sleep(2.2)', source)
        self.assertIn('counts.active += 1', source)
        self.assertIn(
            'counts.maxActive = Math.max(counts.maxActive, counts.active)', source
        )
        self.assertRegex(
            source,
            r'state\.update\(\s*status="completed",\s*phase="completed",\s*'
            r'delay_next_history=True',
        )
        self.assertIn('completed_history.value.status != 200', source)
        self.assertIn('history_fetches["maxActive"] != 1', source)
        self.assertIn('get_by_role("heading", name="Performance", exact=False)', source)

    def test_targeted_backtest_check_renders_synthetic_provenance_note(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        check = source.split("def check_backtest_progress(", 1)[1].split(
            "def check_backtest_", 1
        )[0]

        self.assertIn('route.request.url.endswith("/api/backtests/900/result")', source)
        self.assertIn('"id": 900', source)
        backtest_fixture = source.split("def mock_backtest_progress(", 1)[1].split(
            "def mock_portfolio_result(", 1
        )[0]
        self.assertIn('"data_origins": ["unspecified"]', backtest_fixture)
        self.assertIn('"provider_labels": ["synthetic"]', backtest_fixture)
        self.assertIn('name="Latest persisted backtest performance"', check)
        self.assertIn(
            '"Synthetic / test input data; this run is not market-performance evidence."',
            check,
        )
        self.assertIn("exact=True", check)

    def test_targeted_backtest_check_hides_manual_retry_while_result_is_pending(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        check = source.split("def check_backtest_progress(", 1)[1].split(
            "def check_backtest_", 1
        )[0]

        self.assertIn("window.__quantlabHoldNextBacktestResult = true", check)
        self.assertIn("window.__quantlabHoldNextBacktestResultUntilAbort = true", check)
        self.assertIn(
            '"window.__quantlabBacktestResultResponsePending", timeout=10000', check
        )
        self.assertIn(
            '"window.__quantlabBacktestResultAbortObserved === true", timeout=20000', check
        )
        self.assertIn('window.__quantlabReleaseBacktestResult()', check)
        self.assertIn("window.__quantlabBacktestResultResponsePending = true", source)
        self.assertIn('signal.addEventListener("abort", onAbort, {once: true})', source)
        self.assertIn('name="Retry result", exact=True', check)
        self.assertIn('has_text="Loading saved backtest results…"', check)
        self.assertIn(
            'has_text="Saved backtest results did not respond in time. Try again."', check
        )
        self.assertIn('loading_result.wait_for(state="detached", timeout=10000)', check)
        self.assertIn('state["result_requests"] != 3', check)
        self.assertIn('state["result_requests"] != result_request_baseline + 2', check)
        self.assertIn('len(state["submitted_snapshots"]) != submission_baseline', check)
        self.assertIn('name="Download JSON", exact=True', check)
        self.assertIn(
            'export_payload["artifact"]["run_id"] != "targeted-chart-accessibility"',
            check,
        )
        self.assertIn(
            'export_payload["artifact"]["result"]["daily"][-1]["equity"] != 101250',
            check,
        )
        self.assertIn('state["export_requests"] != 1', check)
        self.assertIn('request.method == "POST" and "/orders" in request.url', check)
        self.assertIn("or order_posts", check)
        self.assertIn('path.endswith("/export")', source)
        self.assertIn('page.route("**/api/backtests/*/result", mock_result)', source)

    def test_targeted_backtest_check_preserves_comparison_error_during_polling(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        panel = SCRIPT.parents[1] / "apps" / "web" / "app" / "backtesting-panel.tsx"
        source = targeted.read_text(encoding="utf-8")
        panel_source = panel.read_text(encoding="utf-8")

        self.assertIn('endswith("/api/backtests/compare")', source)
        self.assertIn('"temporary comparison failure"', source)
        self.assertIn('name="Run #2"', source)
        self.assertIn('name="Run #3"', source)
        self.assertIn('and response.status == 200', source)
        self.assertIn('alert.get_by_text("temporary comparison failure", exact=False)', source)
        self.assertIn("setRefreshError(\"\")", panel_source)
        self.assertIn("setOperationError(safeMessage", panel_source)
        self.assertIn(
            '{operationError && <p role="alert" className="bt-error">{operationError}</p>}',
            panel_source,
        )
        self.assertIn(
            '{refreshError && <p role="alert" className="bt-error">{refreshError}</p>}',
            panel_source,
        )

    def test_targeted_backtest_flow_keeps_submission_time_strategy_versions(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")

        self.assertIn('"Targeted snapshot strategy"', source)
        self.assertIn('"strategy_version": strategy["version"]', source)
        self.assertIn('"strategy_config": dict(strategy["config"])', source)
        self.assertIn('page.locator("#bt-strategy").select_option(strategy_id)', source)
        self.assertIn('name="Edit Targeted snapshot strategy"', source)
        self.assertIn('"threshold": 0.1', source)
        self.assertIn('"max_weight": 0.3', source)
        self.assertIn('name="Save changes"', source)
        self.assertIn('job_status.get_by_text("Strategy 77 · version 1", exact=True)', source)
        self.assertIn('job_status.get_by_text("Strategy 77 · version 2", exact=True)', source)
        self.assertIn('snapshots[first_job_id]["strategy_config"]', source)
        self.assertIn('snapshots[second_job_id]["strategy_config"]', source)

    def test_targeted_strategy_demo_check_releases_a_stale_initial_list(self):
        page = SCRIPT.parents[1] / "apps" / "web" / "app" / "page.tsx"
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        page_source = page.read_text(encoding="utf-8")
        targeted_source = targeted.read_text(encoding="utf-8")

        self.assertIn("const requestId = ++strategyRequest.current", page_source)
        self.assertGreaterEqual(page_source.count("if (requestId === strategyRequest.current)"), 3)
        demo_callback = page_source.split("<MarketDataPanel onDemoCreated=", 1)[1].split(
            "} />", 1
        )[0]
        self.assertLess(
            demo_callback.index("++strategyRequest.current;"),
            demo_callback.index("setStrategies("),
        )
        self.assertIn("def hold_initial_strategy_list(page)", targeted_source)
        self.assertIn("def check_strategy_list_race(page)", targeted_source)
        self.assertIn('name="Create synthetic demo"', targeted_source)
        self.assertIn("window.__quantlabReleaseInitialStrategies()", targeted_source)
        self.assertIn('option[value="{strategy_id}"]', targeted_source)
        self.assertIn("backtest_strategy.select_option(str(strategy_id))", targeted_source)

    def test_targeted_strategy_create_refresh_failure_uses_mock_api_and_checks_rows(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        check = source.split(
            "def check_strategy_create_refresh_failure(browser, base_url: str) -> None:", 1
        )[1].split("\ndef check_strategy_membership_csv_import", 1)[0]
        for expected in (
            '"**/api/**"',
            'page.route("**/api/strategies**", mock_strategies)',
            'route.fulfill(status=201, json=strategy)',
            'state["list_reads"] == 2',
            'body="Synthetic strategy list refresh failed."',
            '"Strategies could not be loaded. Retry to check for saved strategies."',
            'error.get_by_role("button", name="Retry")',
            'strategy_list.get_by_text(existing["name"], exact=True).wait_for',
            'with page.expect_response(',
            'page.close()',
        ):
            self.assertIn(expected, check)

        dispatch = source.split(
            'if args.section == "strategies":\n'
            "                            check_strategy_list_race(page)",
            1,
        )[1].split('\n                        if args.section == "research-models":', 1)[0]
        self.assertIn("check_strategy_create_refresh_failure(browser, base_url)", dispatch)

    def test_targeted_strategy_archive_check_cancels_confirmation_without_api_request(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        strategy_check = source.split("def check_strategy_list_race(page) -> None:", 1)[1].split(
            "\ndef check_market_data_ingestion", 1
        )[0]

        self.assertIn('page.once("dialog", lambda dialog: dialog.dismiss())', strategy_check)
        self.assertIn('name=f"Archive {strategy[\'name\']}"', strategy_check)
        self.assertIn('endswith(f"/api/strategies/{strategy_id}/archive")', strategy_check)
        self.assertIn('request.method == "DELETE"', strategy_check)
        self.assertIn(
            'raise AssertionError("Canceling archive sent a strategy archive API request")',
            strategy_check,
        )
        self.assertIn(
            'strategy_list.get_by_text(strategy["name"], exact=True).wait_for', strategy_check
        )

    def test_local_paper_refresh_smoke_checks_the_delayed_loading_state(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('gate.holdNext = true', source)
        self.assertIn('window.__quantlabPaperDetailGate.started', source)
        self.assertIn('"Loading account details…"', source)
        self.assertIn('"Account details are unavailable. Reload to try again."', source)
        self.assertIn('page.evaluate("window.__quantlabPaperDetailGate.release()")', source)
        self.assertIn('page.get_by_text("ORDERS ENABLED", exact=True).wait_for(', source)
        self.assertLess(
            source.index('"Loading account details…"'),
            source.index('page.evaluate("window.__quantlabPaperDetailGate.release()")'),
        )

    def test_targeted_paper_trading_browser_checks_account_feedback_scope(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")

        self.assertIn("def check_paper_account_feedback_scope(page)", source)
        self.assertIn('env["QUANTLAB_DEV_FRONTEND_ORIGIN"] = base_url', source)
        self.assertIn('account_notice.wait_for(state="detached", timeout=10000)', source)
        self.assertIn('account_error.wait_for(state="detached", timeout=10000)', source)
        self.assertIn('if args.section == "paper-trading":', source)

    def test_targeted_paper_trading_checks_stale_supervised_session_poll(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        check = source.split("def check_paper_account_feedback_scope(page)", 1)[1].split(
            "\ndef hold_initial_strategy_list(page)", 1
        )[0]

        self.assertIn('"connection_state": "connected"', check)
        self.assertIn('if session_poll["count"] == 1:', check)
        self.assertIn(
            'route.fulfill(status=503, json={"detail": "synthetic session poll failure"})',
            check,
        )
        self.assertIn('"STATUS STALE · LAST KNOWN CONNECTED"', check)
        self.assertIn("generate_button.is_enabled()", check)
        self.assertIn("generate_button.is_disabled()", check)
        self.assertIn('name="Stop session", exact=True).is_enabled()', check)
        self.assertIn('account_selector.select_option(first_id)', check)
        self.assertIn('stale_status.wait_for(state="detached", timeout=10000)', check)

    def test_supervised_paper_fixture_covers_api_feature_warmup_window(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        check = source.split("def check_supervised_paper_lifecycle(", 1)[1].split(
            "\ndef hold_initial_strategy_list(page)", 1
        )[0]

        self.assertIn(
            "warmup_start = previous_xnys_session(signal_session) - timedelta(days=365)",
            check,
        )
        self.assertIn("sessions = xnys_sessions(warmup_start, signal_session)", check)
        self.assertIn(
            'membership = {session.isoformat(): ["QLFLOW"] for session in sessions}', check
        )

    def test_targeted_paper_trading_checks_supervised_order_lifecycle(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        dispatch = source.split('if args.section == "paper-trading":', 1)[1].split(
            'if args.section == "settings":', 1
        )[0]
        check = source.split("def check_supervised_paper_lifecycle(", 1)[1].split(
            "\ndef hold_initial_strategy_list(", 1
        )[0]
        fixture = source.split("def seed_targeted_paper_data(", 1)[1].split(
            "\ndef open_server_socket(", 1
        )[0]

        self.assertIn('"Synthetic supervised lifecycle"', check)
        self.assertIn('"eligible_symbols_by_session": membership', check)
        self.assertIn(
            "from quantlab_core import previous_xnys_session, xnys_sessions",
            check,
        )
        self.assertIn("execution_session = next_xnys_session(signal_session)", fixture)
        self.assertIn('verifiable_synthetic_daily_bars(("SPY", "QLFLOW")', fixture)
        self.assertNotIn('provider="Synthetic browser fixture"', fixture)
        self.assertNotIn('license="Generated synthetic data; test only"', fixture)
        self.assertIn("check_paper_trading_mobile_layout(page)", dispatch)
        self.assertIn("store.put(bars)", fixture)
        self.assertNotIn("/import-csv", check)
        self.assertIn('seed_targeted_paper_data(temporary_path / "data")', source)
        self.assertIn('name="Start session", exact=True', check)
        self.assertIn('filter(\n        has_text="Synthetic supervised lifecycle"', check)
        self.assertIn('name="Generate signal", exact=True', check)
        self.assertIn('Last signal · generated', check)
        self.assertIn(
            'session_card.get_by_text("Last signal · generated", exact=False).wait_for(',
            check,
        )
        self.assertIn(
            'diagnostics["signal_request_http_status"] = generated.value.status',
            check,
        )
        self.assertIn(
            "Supervised signal did not reach generated UI status within 30 seconds",
            check,
        )
        self.assertIn('name="Orders and history"', check)
        self.assertIn('name="Recorded fills"', check)
        self.assertIn('name="Stop session", exact=True', check)
        self.assertIn('STOPPED · DISCONNECTED', check)
        self.assertIn('page.reload(wait_until="domcontentloaded")', check)
        self.assertIn('state="attached", timeout=10000', check)
        self.assertIn('section.locator(".paper-state").all_inner_texts()', check)
        self.assertIn("check_supervised_paper_lifecycle(", source)
        self.assertIn("page, base_url, uvicorn_log_path", source)

    def test_targeted_route_wait_dispatches_and_times_out(self):
        routes = []
        page = SimpleNamespace(wait_for_timeout=lambda _: routes.append(object()))
        TARGETED._wait_for_held_route(page, routes, "route not held")
        self.assertEqual(len(routes), 1)

        ticks = iter((0.0, 11.0))
        with patch.object(TARGETED, "time", SimpleNamespace(monotonic=lambda: next(ticks))):
            with self.assertRaisesRegex(AssertionError, "route not held"):
                TARGETED._wait_for_held_route(page, [], "route not held")

    def test_targeted_supervised_signal_checks_portfolio_target_and_account_switch_race(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        lifecycle = source.split("def check_supervised_paper_lifecycle(", 1)[1].split(
            "\ndef hold_initial_strategy_list(", 1
        )[0]
        check = source.split("def check_portfolio_account_target(", 1)[1].split(
            "\ndef check_supervised_paper_lifecycle(", 1
        )[0]

        for contract in (
            'target.get("account_id") != account_id',
            'target.get("session_id") != session_id',
            'target.get("signal_session") != signal_session',
            'target.get("rights_status") != "synthetic_only_not_market_evidence"',
            'target.get("status") != "generated"',
            'f"Target signal session · {target[\'signal_session\']}"',
            '"Synthetic-only target · not market evidence."',
            '"They do not confirm that orders were accepted or filled."',
            'for symbol, weight in [*weights.items(), ("Cash", cash_weight)]',
            '"No supervised target snapshot for this account yet."',
            'second_target_path',
            'held_target_routes.pop().continue_()',
            '"A delayed prior-account target appeared after account switch"',
            'urlsplit(item.url).path == "/api/accounts"',
            'account_select.select_option(account_id)',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, check)
        self.assertLess(
            check.index('page.goto(f"{base_url}/#portfolio"'),
            check.index('urlsplit(item.url).path == "/api/accounts"'),
        )
        self.assertLess(
            check.index('urlsplit(item.url).path == "/api/accounts"'),
            check.index('account_select.select_option(account_id)'),
        )
        self.assertLess(
            check.index('account_select.select_option(account_id)'),
            check.index('page.route("**/api/paper-trading/accounts/*/target"'),
        )
        self.assertIn("check_portfolio_account_target(", lifecycle)
        self.assertIn(
            "check_synthetic_mean_variance_target(page, base_url, second_account_id)",
            check,
        )
        self.assertNotRegex(check, r"planned_order_ids|durable_order_intent_ids")

    def test_targeted_supervised_optimizer_contract_checks_api_diagnostics_against_inputs(self):
        target = {
            "weights": {"QLFLOW": 0.2},
            "cash_weight": 0.8,
            "optimizer_diagnostics": {
                "expected_return_5d": 0.01,
                "expected_risk_5d": 0.02,
                "turnover_fraction": 0.2,
                "estimated_cost_fraction": 0.0,
                "actual_sector_exposure": {"Technology": 0.0},
                "target_sector_exposure": {"Technology": 0.2},
                "sector_classifications": {"QLFLOW": {"Technology": 1.0}},
            },
            "optimizer_inputs": {
                "method": "mean_variance",
                "scope": "effective_optimizer_settings_only",
                "signal_session": "2025-01-10",
                "horizon_sessions": 5,
                "risk_aversion": 1.0,
                "max_weight": 0.2,
                "constraints": {
                    "current_weights": {"QLFLOW": 0.0},
                    "turnover_penalty": 0.0,
                    "transaction_cost_model": {
                        "commission_bps": 0.0,
                        "slippage_bps": 0.0,
                        "cost_basis": "modeled_not_observed",
                    },
                    "min_cash_weight": 0.1,
                    "symbol_max_weights": None,
                    "average_daily_dollar_volume": {"QLFLOW": 1_000_000.0},
                    "portfolio_equity": 1000.0,
                    "participation_rate": 0.01,
                    "sector_exposures": {"QLFLOW": {"Technology": 1.0}},
                    "max_sector_exposure": 0.8,
                },
            },
        }

        diagnostics, inputs = TARGETED.assert_supervised_target_optimizer_diagnostics(
            target, "2025-01-10"
        )
        self.assertIs(diagnostics, target["optimizer_diagnostics"])
        self.assertIs(inputs, target["optimizer_inputs"])
        for mutate in (
            lambda value: value["optimizer_diagnostics"].pop("expected_risk_5d"),
            lambda value: value["optimizer_diagnostics"].update(expected_risk_5d=float("nan")),
            lambda value: value["optimizer_diagnostics"].update(turnover_fraction=0.1),
            lambda value: value["optimizer_inputs"].update(method="equal_weight"),
        ):
            with self.subTest(mutation=mutate):
                import copy

                malformed = copy.deepcopy(target)
                mutate(malformed)
                with self.assertRaises(AssertionError):
                    TARGETED.assert_supervised_target_optimizer_diagnostics(
                        malformed, "2025-01-10"
                    )

    def test_targeted_supervised_mean_variance_browser_flow_checks_api_and_ui_parity(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        check = source.split("def check_synthetic_mean_variance_target(", 1)[1].split(
            "\ndef check_supervised_paper_lifecycle(", 1
        )[0]
        fixture = source.split("def seed_targeted_paper_data(", 1)[1].split(
            "\ndef open_server_socket(", 1
        )[0]

        for expected in (
            '"allocation_method": "mean_variance"',
            'f"{base_url}/api/paper-trading/sessions"',
            'target_path = f"/api/paper-trading/accounts/{account_id}/target"',
            "assert_supervised_target_optimizer_diagnostics(",
            "loaded_target.value.json() != target",
            'metric.locator("strong").inner_text() != f"{value * 100:.2f}%"',
            '"Synthetic-only target · not market evidence."',
            '"Modeled cost is based on assumptions, not observed fills"',
        ):
            with self.subTest(contract=expected):
                self.assertIn(expected, check)
        self.assertIn("covariance_sessions[-(252 * 5 + 1):]", fixture)
        self.assertIn("execution_session]", fixture)

    def test_targeted_portfolio_checks_marked_account_values_and_restart_persistence(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        account_view = source.split("def assert_portfolio_account_view(", 1)[1].split(
            "\ndef check_portfolio_account_target(", 1
        )[0]
        account_target = source.split("def check_portfolio_account_target(", 1)[1].split(
            "\ndef assert_supervised_target_optimizer_diagnostics(", 1
        )[0]
        mean_variance = source.split("def check_synthetic_mean_variance_target(", 1)[1].split(
            "\ndef check_supervised_paper_lifecycle(", 1
        )[0]
        persisted = source.split("def check_persisted_paper_portfolio_snapshot(", 1)[1].split(
            "\ndef restart_portfolio_api(", 1
        )[0]
        restart = source.split("def restart_portfolio_api(", 1)[1].split(
            "\ndef check_backtest_progress(", 1
        )[0]
        dispatch = source.split('if args.section == "paper-trading":', 1)[1].split(
            'if args.section == "settings":', 1
        )[0]

        for contract in (
            'positions = account.get("positions")',
            'cash = account.get("cash_usd")',
            'equity = account.get("equity_usd")',
            'market_value = position.get("market_value_usd")',
            'data_session = detail.get("data_session")',
            'data_status = detail.get("data_status")',
            'cash + fsum(value for _, value in positions_by_symbol.values())',
            '"MARKED EQUITY"',
            '"CASH ALLOCATION"',
            'f"Actual data session · {expected_session}"',
            '"Position marks use the latest common stored close and may be stale."',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, account_view)
        self.assertIn('account_path = f"/api/paper-trading/accounts/{account_id}"', account_target)
        self.assertIn("assert_portfolio_account_view(page, account_detail, target)", account_target)
        self.assertIn('"account_detail": account_detail', mean_variance)
        self.assertIn('"target": target', mean_variance)
        self.assertIn("saved_account.json() != account_detail", persisted)
        self.assertIn("saved_target.json() != target", persisted)
        self.assertIn("assert_portfolio_account_view(page, account_detail, target)", persisted)
        self.assertIn("if paper_snapshot is not None:", restart)
        self.assertIn(
            "check_persisted_paper_portfolio_snapshot(page, base_url, paper_snapshot)", restart
        )
        self.assertIn("paper_snapshot=paper_snapshot", dispatch)

    def test_targeted_paper_runner_covers_failed_latest_signal_and_no_auto_resume(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        signal_flow = source.split("def check_synthetic_mean_variance_target(", 1)[1].split(
            "\ndef check_supervised_paper_lifecycle(", 1
        )[0]
        persisted = source.split("def check_persisted_paper_portfolio_snapshot(", 1)[1].split(
            "\ndef restart_portfolio_api(", 1
        )[0]
        account_view = source.split("def assert_portfolio_account_view(", 1)[1].split(
            "\ndef check_portfolio_account_target(", 1
        )[0]

        self.assertEqual(
            signal_flow.count("/api/paper-trading/sessions/{session_id}/signals"), 2
        )
        self.assertIn("signal_session = date(2025, 1, 10)", signal_flow)
        self.assertIn(
            "for session in xnys_sessions(warmup_start, signal_session)", signal_flow
        )
        self.assertLess(
            signal_flow.index('target.get("status") != "generated"'),
            signal_flow.index("failed_signal_session = date(2025, 1, 17)"),
        )
        for contract in (
            'saved_session["last_signal_status"] != "blocked"',
            'saved_session["status"] != "active"',
            'saved_session["pending_signal_session"] is not None',
            'target.get("status") != "blocked"',
            'target.get("weights") is not None',
            'target.get("cash_weight") is not None',
            'failed_target.value.json() != target',
            '"Signal status · BLOCKED"',
            '"Target signal session · {failed_signal_session.isoformat()}"',
            '"session_id": session_id',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, signal_flow)
        self.assertNotIn("/sessions/{session_id}/stop", signal_flow)
        self.assertIn('"Unavailable"', account_view)
        self.assertIn('"Target weights are unavailable for this signal."', account_view)

        for contract in (
            '"status"] != "interrupted"',
            '"connection_state"] != "disconnected"',
            '"process_id"] is not None',
            'persisted["last_signal_status"] != target.get("status")',
            'persisted["last_signal_session"] != target.get("signal_session")',
            'any(row["status"] == "active" for row in sessions)',
            'page.goto(f"{base_url}/#paper-trading"',
            'page.reload(wait_until="domcontentloaded")',
            '"INTERRUPTED · DISCONNECTED"',
            '"Last signal · {target[\'status\']} · {target[\'signal_session\']}"',
            'name="Generate signal", exact=True).count()',
            'if account_select.input_value() != account_id:',
            '"Portfolio did not retain the selected account after API restart and reload"',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, persisted)
        portfolio_reload = persisted.split('page.goto(f"{base_url}/#portfolio"', 1)[1]
        self.assertNotIn("account_select.select_option(account_id)", portfolio_reload)

    def test_targeted_paper_fixture_has_minimum_covariance_history_and_execution_bar(self):
        from datetime import date

        from quantlab_core import ParquetMarketDataStore, is_verified_synthetic_bar

        signal_session = date(2025, 1, 10)
        execution_session = next_xnys_session(signal_session)
        covariance_sessions = xnys_sessions(date(2018, 1, 1), signal_session)
        expected_sessions = (*covariance_sessions[-(252 * 5 + 1):], execution_session)
        with tempfile.TemporaryDirectory() as directory:
            TARGETED.seed_targeted_paper_data(Path(directory))
            with ParquetMarketDataStore(Path(directory) / "market-data" / "market.duckdb") as store:
                for symbol in ("SPY", "QLFLOW"):
                    bars = store.get_daily(symbol, date(2018, 1, 1), execution_session)
                    self.assertEqual(tuple(bar.session for bar in bars), expected_sessions)
                    self.assertTrue(
                        all(
                            bar.data_origin == "synthetic_generated"
                            and bar.provider == "synthetic"
                            and bar.license == "generated"
                            and is_verified_synthetic_bar(bar)
                            for bar in bars
                        )
                    )
                    if symbol == "QLFLOW":
                        covariance, used_bars = estimate_5d_covariance_with_inputs(
                            bars, ExpectedReturns(signal_session, {symbol: 0.01})
                        )
                        self.assertEqual(covariance.signal_session, signal_session)
                        self.assertEqual(len(used_bars), 252 * 5 + 1)

    def test_paper_lifecycle_timeout_diagnostics_capture_safe_session_and_worker_state(self):
        session_id = "synthetic-session-17"
        sessions = [
            {
                "id": session_id,
                "account_id": "must-not-be-included",
                "status": "active",
                "process_id": 42,
                "heartbeat_at": "2025-01-03T15:00:00Z",
                "connection_state": "disconnected",
                "last_signal_status": "idle",
                "last_signal_order_ids": [],
                "last_risk_outcome": "not_run",
                "last_error": "worker stopped; token=private-test-value",
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            uvicorn_log = Path(directory) / "uvicorn.log"
            uvicorn_log.write_text(
                "worker heartbeat stale; Authorization: Bearer private-bearer-value\n"
                "paper session reconnect pending\n",
                encoding="utf-8",
            )
            diagnostics = TARGETED.build_paper_lifecycle_diagnostics(
                session_id,
                sessions,
                uvicorn_log,
                browser_poll_events=[
                    {
                        "method": "GET",
                        "status": 503,
                        "url": "/api/paper-trading/sessions?token=private-url-value",
                    },
                    {"method": "GET", "failure": "net::ERR_CONNECTION_REFUSED"},
                    {"method": "GET", "failure": "token=private-poll-value"},
                    {"method": "GET", "status": 200, "headers": {"Authorization": "secret"}},
                ],
                session_card_text=(
                    "STATUS STALE · LAST KNOWN CONNECTED; token=private-card-value"
                ),
            )

        self.assertEqual(diagnostics["session_id"], session_id)
        self.assertEqual(
            diagnostics["session_summary"],
            {
                "id": session_id,
                "status": "active",
                "process_id": 42,
                "heartbeat_at": "2025-01-03T15:00:00Z",
                "connection_state": "disconnected",
                "last_signal_status": "idle",
                "last_signal_order_ids": [],
                "last_risk_outcome": "not_run",
                "last_error": "worker stopped; token=<redacted>",
            },
        )
        self.assertIn("worker heartbeat stale", diagnostics["api_log_tail"][0])
        self.assertIn("<redacted>", diagnostics["api_log_tail"][0])
        self.assertNotIn("must-not-be-included", repr(diagnostics))
        self.assertNotIn("private-test-value", repr(diagnostics))
        self.assertNotIn("private-bearer-value", repr(diagnostics))
        self.assertEqual(
            diagnostics["browser_session_poll_events"],
            [
                {"method": "GET", "status": 503},
                {"method": "GET", "failure": "net::ERR_CONNECTION_REFUSED"},
                {"method": "GET", "failure": "token=<redacted>"},
                {"method": "GET", "status": 200},
            ],
        )
        self.assertEqual(
            diagnostics["session_card_text"],
            "STATUS STALE · LAST KNOWN CONNECTED; token=<redacted>",
        )
        self.assertNotIn("private-url-value", repr(diagnostics))
        self.assertNotIn("private-poll-value", repr(diagnostics))
        self.assertNotIn("private-card-value", repr(diagnostics))
        self.assertNotIn("secret", repr(diagnostics))

    def test_paper_trading_uses_shared_strategy_state(self):
        page = SCRIPT.parents[1] / "apps" / "web" / "app" / "page.tsx"
        panel = SCRIPT.parents[1] / "apps" / "web" / "app" / "paper-trading-panel.tsx"

        self.assertIn('<PaperTradingPanel strategies={strategies} />', page.read_text())
        panel_source = panel.read_text()
        self.assertIn(
            'function PaperTradingPanel({ strategies }: { strategies: Strategy[] })',
            panel_source,
        )
        self.assertNotIn('api.listStrategies().then(setStrategies)', panel_source)

    def test_select_option_readiness_waits_for_dom_attachment(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertEqual(source.count('.wait_for(state="attached", timeout=30000)'), 2)

    def test_descriptive_backtest_runs_share_execution_parameters(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertEqual(
            source.count('enumerate(("100000", "0.01", "1", "5"))'),
            2,
        )

    def test_comparison_settings_are_checked_as_numeric_json(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('json.loads(row.locator("code").inner_text())', source)
        self.assertIn('settings.get("threshold") != expected_thresholds[matched_id]', source)

    def test_portfolio_heading_wait_is_scoped_to_section(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn(
            'page.locator("#portfolio").get_by_role(\n'
            '                            "heading", name="Portfolio", exact=True\n'
            '                        ).wait_for(timeout=30000)',
            source,
        )

    def test_targeted_portfolio_check_renders_artifact_values_and_legacy_unavailable_fields(self):
        routes = {}
        page = SimpleNamespace(
            route=lambda pattern, handler: routes.setdefault(pattern, handler)
        )
        artifact = TARGETED.mock_portfolio_result(page)
        handler = routes["**/api/backtests**"]

        completed = {}
        handler(
            SimpleNamespace(
                request=SimpleNamespace(
                    url="http://127.0.0.1/api/backtests?status=completed", method="GET"
                ),
                fulfill=lambda **kwargs: completed.update(kwargs),
                continue_=lambda: self.fail("completed portfolio lookup was not served"),
            )
        )
        result = {}
        handler(
            SimpleNamespace(
                request=SimpleNamespace(
                    url="http://127.0.0.1/api/backtests/906/result", method="GET"
                ),
                fulfill=lambda **kwargs: result.update(kwargs),
                continue_=lambda: self.fail("portfolio result was not served"),
            )
        )

        self.assertEqual(completed["json"][0]["id"], 906)
        latest = artifact["manifest"]["events"][1]
        self.assertEqual(latest["actual_weights"], {"SPY": 0.25})
        self.assertEqual(latest["weights"], {"QQQ": 0.4})
        self.assertEqual(latest["optimizer_diagnostics"]["expected_return_5d"], 0.025)
        self.assertEqual(
            result["json"]["manifest"]["parameters"]["max_sector_exposure"], 0.35
        )
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("def check_portfolio_diagnostics(page)", source)
        self.assertIn("if args.section == \"portfolio\":", source)
        self.assertIn('"QQQ: 0.00% · SPY: 25.00%"', source)
        self.assertIn('"QQQ: 40.00% · SPY: 0.00%"', source)
        self.assertIn('"Legacy portfolio fields were not shown as unavailable"', source)

    def test_targeted_portfolio_flow_uses_real_synthetic_backtest_artifact(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        flow = source.split("def create_synthetic_portfolio_backtest(", 1)[1].split(
            "\ndef check_persisted_portfolio_artifact(", 1
        )[0]
        for expected in (
            "/api/market-data/demo?",
            'demo_response.json().get("provider") != "synthetic"',
            '"allocation_method": "mean_variance"',
            'f"{base_url}/api/backtests"',
            'f"{base_url}/api/backtests/{job_id}/result"',
            'event.get("actual_weights")',
            'event.get("optimizer_diagnostics")',
        ):
            self.assertIn(expected, flow)
        main = source.split("def main()", 1)[1]
        self.assertNotIn("mock_portfolio_result(page)", main)
        self.assertIn("create_synthetic_portfolio_backtest(", main)
        self.assertIn("check_persisted_portfolio_artifact(page, portfolio_artifact)", main)
        self.assertIn("process = restart_portfolio_api(", main)
        self.assertIn("response.url.endswith(f\"/api/backtests/{job_id}/result\")", main)
        self.assertIn("def restart_portfolio_api(", source)
        self.assertIn('job.json().get("artifact_id") != artifact.get("run_id")', source)
        self.assertIn("result.json() != artifact", source)
        self.assertIn("exported.json() != artifact", source)
        self.assertIn("fsum(actual_weights.values()) + actual_cash", source)

    def test_portfolio_provenance_asserts_runtime_bar_and_config_parity(self):
        import hashlib
        import json
        from datetime import date

        bar = DailyOHLCV(
            "QLPORT", date(2025, 1, 2), 10, 11, 9, 10.5, 100,
            provider="synthetic", license="generated",
            data_origin="synthetic_generated", corporate_actions_status="verified",
        )
        config = {"allocation_method": "mean_variance", "threshold": -1.0}
        config_sha256 = hashlib.sha256(
            json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        artifact = {
            "manifest": {
                "input_bars_sha256": input_bars_sha256([bar]),
                "parameters": {"strategy_config_sha256": config_sha256},
                "events": [{
                    "signals": [{
                        "symbol": "QLPORT",
                        "expected_absolute_return_5d": 0.01,
                    }]
                }],
            }
        }

        TARGETED.assert_portfolio_artifact_provenance(artifact, [bar], config)
        altered_bar = DailyOHLCV(
            "QLPORT", date(2025, 1, 2), 10, 11, 9, 10.4, 100,
            provider="synthetic", license="generated",
            data_origin="synthetic_generated", corporate_actions_status="verified",
        )
        with self.assertRaises(AssertionError):
            TARGETED.assert_portfolio_artifact_provenance(artifact, [altered_bar], config)
        with self.assertRaises(AssertionError):
            TARGETED.assert_portfolio_artifact_provenance(
                artifact, [bar], {**config, "threshold": 0}
            )

    def test_portfolio_provenance_rejects_missing_or_non_finite_forecasts(self):
        for events in (
            [],
            [{"signals": []}],
            [{"signals": [{"expected_absolute_return_5d": None}]}],
            [{"signals": [{"expected_absolute_return_5d": float("nan")}]}],
            [{"signals": [{"expected_absolute_return_5d": float("inf")}]}],
        ):
            with self.subTest(events=events), self.assertRaisesRegex(
                AssertionError, "forecasts are missing or non-finite"
            ):
                TARGETED.assert_portfolio_forecasts_finite(events)

        TARGETED.assert_portfolio_forecasts_finite(
            [{"signals": [{"expected_absolute_return_5d": 0.01}]}]
        )

    def test_portfolio_artifact_input_bars_reconstructs_exact_union(self):
        from datetime import date

        sessions = xnys_sessions(date(2017, 1, 1), date(2025, 1, 20))
        signal_session, execution_session = sessions[-2:]
        bars = synthetic_daily_bars(("QLPORT", "SPY"), sessions, seed=20261021)
        feature_start = sessions[-180]
        event = {
            "signal_session": signal_session.isoformat(),
            "execution_session": execution_session.isoformat(),
            "signals": [{"symbol": "QLPORT", "expected_absolute_return_5d": 0.01}],
            "optimizer_diagnostics": {"expected_return_5d": 0.01},
        }

        actual = TARGETED.portfolio_artifact_input_bars(
            bars, {"QLPORT"}, [event], feature_start, signal_session, execution_session
        )
        _, covariance_bars = estimate_5d_covariance_with_inputs(
            bars,
            ExpectedReturns(signal_session, {"QLPORT": 0.01}),
        )
        expected_keys = {
            (bar.symbol, bar.session)
            for bar in bars
            if feature_start <= bar.session <= execution_session
        } | {(bar.symbol, bar.session) for bar in covariance_bars}

        self.assertEqual(
            {(bar.symbol, bar.session) for bar in actual}, expected_keys
        )
        self.assertTrue(any(bar.session < feature_start for bar in actual))
        self.assertTrue(any(bar.symbol == "SPY" for bar in actual))

    def test_paper_trading_navigation_uses_the_primary_navigation_landmark(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn(
            'page.get_by_role("navigation", name="Main navigation").get_by_role(\n'
            '                            "link", name="Paper Trading"\n'
            "                        ).click()",
            source,
        )

    def test_synthetic_model_strategy_navigation_uses_primary_navigation(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn(
            'page.get_by_role("navigation", name="Main navigation").get_by_role(\n'
            '                                "link", name="Strategies"\n'
            '                            ).click()',
            source,
        )

    def test_market_demo_date_fields_use_unique_aria_selectors(self):
        page = FakeDatePage()

        SMOKE.fill_market_demo_date_range(page, "2019-10-01", "2020-10-01")

        self.assertEqual(
            page.filled_dates,
            {
                'input[aria-label="Start date"]': "2019-10-01",
                'input[aria-label="End date"]': "2020-10-01",
            },
        )

    def test_stored_symbol_row_is_scoped_to_the_market_data_table(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('"region", name="Market data lookup"', source)
        self.assertIn('response, "/api/market-data/search", "GET"', source)
        self.assertIn('has_text="QLSMOKE"', source)

    def test_market_data_query_changes_clear_loaded_results_and_preserve_pending_jobs(self):
        panel = SCRIPT.parents[1] / "apps" / "web" / "app" / "market-data-panel.tsx"
        source = panel.read_text(encoding="utf-8")
        clear_loaded_data = source.split("function clearLoadedData()", 1)[1].split("\n  }", 1)[0]

        for statement in (
            "setBars(null);",
            "setQuality(null);",
            'setError("");',
            'setQualityError("");',
        ):
            self.assertIn(statement, clear_loaded_data)
        self.assertNotIn("setPendingIngestion", clear_loaded_data)
        self.assertNotIn("setIngestionStatus", clear_loaded_data)
        self.assertIn(
            "clearSelectedHistory(); setSymbol(instrument.symbol);",
            source,
        )
        self.assertIn('clearSelectedHistory(); setStart(event.target.value);', source)
        self.assertIn('clearSelectedHistory(); setEnd(event.target.value);', source)

    def test_market_data_smoke_checks_selection_hides_stale_results(self):
        source = SCRIPT.read_text(encoding="utf-8")

        self.assertIn('name="Daily OHLC and volume for QLSMOKE"', source)
        self.assertIn('state="detached", timeout=10000', source)
        self.assertIn(
            'expect(market_panel.locator(".market-facts strong")).to_have_text('
            '\n                            ["Not loaded"] * 3, timeout=10000',
            source,
        )
        self.assertRegex(
            source,
            r'expect\(market_panel\.locator\("\.market-reports strong"\)\)'
            r'\.to_have_text\(\s*\["Not loaded"\]\s*\*\s*4\s*\+\s*\[\s*'
            r'"Unavailable — the API exposes a content fingerprint, "\s*'
            r'"not a dataset-version identifier\."\s*\]\s*,\s*timeout=10000,\s*\)',
        )
        self.assertIn('Selecting QLSMOKE displayed data before history was retrieved.', source)

    def test_market_data_targeted_browser_check_keeps_fixture_data_out_of_the_ui(self):
        targeted = SCRIPT.parents[1] / "scripts" / "colab_browser_targeted.py"
        source = targeted.read_text(encoding="utf-8")
        panel = SCRIPT.parents[1] / "apps" / "web" / "app" / "market-data-panel.tsx"
        seed = source.split("def seed_targeted_market_data(", 1)[1].split(
            "\ndef seed_targeted_model_data", 1
        )[0]
        readback = source.split("def check_market_data_persisted_readback(", 1)[1].split(
            "\ndef check_market_data_table_scrolling", 1
        )[0]

        self.assertIn("def check_market_data_ingestion(", source)
        self.assertIn("waitForIngestion", panel.read_text(encoding="utf-8"))
        self.assertIn("INGESTION_WAIT_WINDOW_MS = 60_000", panel.read_text(encoding="utf-8"))
        self.assertIn('name=f"Daily OHLC and volume for {expected_bar.symbol}"', source)
        self.assertIn("def seed_targeted_market_data(data_dir: Path)", source)
        self.assertIn("verifiable_synthetic_daily_bars(", seed)
        self.assertNotIn('provider="Synthetic fixture"', seed)
        self.assertIn('persisted_bars[0]["corporate_actions_status"] != "verified"', readback)
        self.assertIn('persisted_bars[0].get("synthetic_provenance_json")', readback)
        self.assertIn(
            'f"{base_url}/api/market-data/{expected_bar.symbol}?start={start}&end={end}"',
            source,
        )
        self.assertIn(
            'f"{base_url}/api/market-data/{expected_bar.symbol}/quality?start={start}&end={end}"',
            source,
        )
        self.assertIn(
            'persisted_bars[0]["operator_rights_attestation"] is not None', readback
        )
        self.assertIn(
            'persisted_bars[0]["corporate_actions_status"] != "verified"', readback
        )
        self.assertIn('or quality["corporate_actions_status_counts"]', readback)
        self.assertIn('"snapshot": 0', readback)
        self.assertIn(
            'section.get_by_role("textbox", name="Search stored symbols").fill("QL")',
            source,
        )
        self.assertIn("Stored-symbol selection left previous query results visible", source)
        self.assertIn('Alpaca\'s mandatory full-range refresh control must be disabled', source)
        panel_source = panel.read_text(encoding="utf-8")
        self.assertIn('disabled={!!busy || provider === "alpaca"}', panel_source)
        self.assertIn("all-date corporate-action snapshot", panel_source)
        self.assertIn('if submit_response.value.status != 503:', source)
        self.assertIn('"provider review must permit persistent market-data retention"', source)
        self.assertIn('page.request.get(f"{base_url}/api/market-data/ingestions/1")', source)
        self.assertIn('if no_job.status != 404:', source)
        self.assertNotIn("targeted_market_data_ui_fixtures", source)
        self.assertNotIn("mock_market_data_ingestion", source)

    def test_market_data_targeted_browser_check_covers_persisted_ohlcv_and_mobile_table(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        readback = source.split("def check_market_data_persisted_readback(", 1)[1].split(
            "\ndef check_market_data_table_scrolling", 1
        )[0]

        self.assertIn("input_bars_sha256([expected_bar])", readback)
        self.assertIn('page.set_viewport_size({"width": 1280, "height": 900})', readback)
        for field in (
            '"open"',
            '"high"',
            '"low"',
            '"close"',
            '"volume"',
            '"adjusted_open"',
            '"adjusted_high"',
            '"adjusted_low"',
            '"adjusted_close"',
            '"adjusted_volume"',
        ):
            self.assertIn(field, readback)
        self.assertIn('f"{expected_bar.provider} / {expected_bar.license}"', readback)
        self.assertIn(
            'section.get_by_text("View daily OHLCV records", exact=True).click()',
            readback,
        )
        self.assertIn("for width in (390, 320):", readback)
        self.assertIn('metrics["scrollWidth"] <= metrics["clientWidth"]', source)
        self.assertIn('metrics["tableWidth"] <= metrics["clientWidth"]', source)

    def test_targeted_market_data_api_seed_uses_verified_synthetic_bars(self):
        from quantlab_core import ParquetMarketDataStore, is_verified_synthetic_bar

        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary) / "data"
            expected = TARGETED.seed_targeted_market_data(data_dir)
            with ParquetMarketDataStore(
                data_dir / "market-data" / "market.duckdb"
            ) as store:
                bars = store.get_daily("QLPOLL", date(2024, 1, 2), date(2024, 1, 2))

        self.assertEqual(len(bars), 1)
        self.assertEqual(expected, bars[0])
        self.assertTrue(is_verified_synthetic_bar(bars[0]))
        self.assertEqual(bars[0].corporate_actions_status, "verified")
        self.assertIsNone(bars[0].rights_review_json)

    def test_market_data_targeted_check_requires_one_computed_grid_column(self):
        class Controls:
            def evaluate_all(self, expression):
                self.expression = expression
                return ["320px", "320px", "320px"]

        class Page:
            def __init__(self):
                self.viewport = None
                self.controls = Controls()

            def set_viewport_size(self, viewport):
                self.viewport = viewport

            def locator(self, selector):
                self.selector = selector
                return self.controls

        page = Page()
        TARGETED.check_market_controls_single_column(page, 320)

        self.assertEqual(page.viewport, {"width": 320, "height": 844})
        self.assertEqual(page.selector, ".market-controls")
        self.assertIn("getComputedStyle(form).gridTemplateColumns", page.controls.expression)

        page.controls.evaluate_all = lambda expression: ["160px 160px"]
        with self.assertRaisesRegex(AssertionError, "single column at 320px"):
            TARGETED.check_market_controls_single_column(page, 320)

    def test_market_data_targeted_browser_csv_import_fails_closed_without_rights_review(self):
        source = TARGETED_SCRIPT.read_text(encoding="utf-8")
        panel = SCRIPT.parents[1] / "apps" / "web" / "app" / "market-data-panel.tsx"
        panel_source = panel.read_text(encoding="utf-8")
        isolated_environment = source.split("def isolated_server_environment(", 1)[1].split(
            "\ndef ", 1
        )[0]

        self.assertIn("def check_market_data_csv_import(page, base_url:", source)
        self.assertIn('aria-label="CSV provider"', panel_source)
        self.assertIn('aria-label="Alpaca CSV feed"', panel_source)
        self.assertIn('section.get_by_label("CSV provider").select_option("alpaca")', source)
        self.assertIn('section.get_by_label("Alpaca CSV feed").select_option("iex")', source)
        self.assertNotIn('get_by_label("CSV provider label")', source)
        self.assertIn('"TIINGO_RIGHTS_REVIEW_JSON"', isolated_environment)
        self.assertIn('"ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON"', isolated_environment)
        self.assertIn("env.pop(name, None)", isolated_environment)
        self.assertIn("if response.status != 503:", source)
        self.assertIn('response.request.headers.get("content-type") != "text/csv"', source)
        self.assertIn("response.request.post_data != csv_text", source)
        self.assertIn('"start": [start]', source)
        self.assertIn('"end": [end]', source)
        self.assertIn('"provider": [provider]', source)
        self.assertIn('"license": [license_label]', source)
        self.assertIn('"feed": ["iex"]', source)
        self.assertIn("response.json().get(\"detail\")", source)
        self.assertIn(
            "configured provider review must permit persistent market-data retention", source
        )
        self.assertIn('section.get_by_role("alert").filter(', source)
        self.assertIn("if bars_response.json() != []:", source)
        self.assertIn("check_market_data_csv_import(page, base_url)", source)

    def test_synthetic_market_data_smoke_checks_quality_and_fingerprint_in_ui(self):
        source = SCRIPT.read_text(encoding="utf-8")
        panel = SCRIPT.parents[1] / "apps" / "web" / "app" / "market-data-panel.tsx"
        panel_source = panel.read_text(encoding="utf-8")

        self.assertIn('/api/market-data/QLSMOKE/quality', source)
        self.assertIn('re.fullmatch(r"[0-9a-f]{64}", fingerprint)', source)
        self.assertIn('"Valid · 0 duplicate · 0 unexpected"', source)
        self.assertIn('quality_panel.get_by_text(', source)
        self.assertIn('response, "/api/market-data/search", "GET"', source)
        self.assertIn('"Search locally stored"', source)
        self.assertIn('"1 locally stored symbol matched.", exact=True', source)
        self.assertNotIn('"1 locally stored symbols matched.", exact=True', source)
        self.assertEqual(
            source.count('page.get_by_role("textbox", name="Search stored symbols")'), 3
        )
        self.assertNotIn('page.get_by_label("Search stored symbols")', source)
        restart_market_data = source.split(
            "def check_synthetic_market_data_after_restart(", 1
        )[1].split("\ndef synthetic_model_bundle(", 1)[0]
        self.assertIn(
            "assert_synthetic_ohlcv_row(cells, expected_bars[0])", restart_market_data
        )
        self.assertIn(
            "assert_synthetic_ohlcv_row(first_bar_cells, market_bars[0])", source
        )
        self.assertIn('"adjusted_open"', source)
        self.assertIn('"adjusted_volume"', source)
        self.assertIn("bars_response.json() != expected_bars", restart_market_data)
        self.assertIn('quality.get("snapshot_sha256") != expected_fingerprint', restart_market_data)
        self.assertIn('page.goto(f"{BASE_URL}/#market-data"', restart_market_data)
        self.assertIn('name="Retrieve history"', restart_market_data)
        self.assertIn(
            'quality_panel.get_by_text(fingerprint_label, exact=True)', restart_market_data
        )
        self.assertIn(
            "check_synthetic_market_data_after_restart(page, market_bars, fingerprint)", source
        )
        after_final_restart = source.rsplit(
            "process = restart_smoke_api(process, env=env, log_path=log_path)", 1
        )[1]
        self.assertLess(
            after_final_restart.index("page.reload("),
            after_final_restart.index(
                "check_synthetic_market_data_after_restart(page, market_bars, fingerprint)"
            ),
        )
        self.assertIn(
            "Status describes corporate-action data completeness for this interval",
            panel_source,
        )
        self.assertIn("it does not verify provider rights or data provenance", panel_source)
        self.assertIn("“verified” is an operator attestation", panel_source)

    def test_synthetic_ohlcv_row_assertion_checks_all_adjusted_values(self):
        fields = (
            "open",
            "high",
            "low",
            "close",
            "volume",
            "adjusted_open",
            "adjusted_high",
            "adjusted_low",
            "adjusted_close",
            "adjusted_volume",
        )
        bar = {"session": "2024-01-02"}
        bar.update({field: index + 1 for index, field in enumerate(fields)})
        rendered = [bar["session"], *(str(bar[field]) for field in fields)]

        class Cells:
            def __init__(self, values):
                self.values = values

            def count(self):
                return len(self.values)

            def nth(self, index):
                return SimpleNamespace(inner_text=lambda: str(self.values[index]))

        SMOKE.assert_synthetic_ohlcv_row(Cells(rendered), bar)
        for index in range(6, 11):
            corrupted = rendered.copy()
            corrupted[index] = str(float(corrupted[index]) + 1)
            with self.subTest(column=index):
                with self.assertRaisesRegex(RuntimeError, "persisted API bar"):
                    SMOKE.assert_synthetic_ohlcv_row(Cells(corrupted), bar)

    def test_waits_until_the_requested_run_completes(self):
        page = FakePage(("Run #17 · Queued", "Run #17 · Completed"))
        with patch.object(SMOKE.time, "monotonic", side_effect=(0, 0, 0)), patch.object(
            SMOKE.time, "sleep"
        ) as sleep:
            SMOKE.wait_for_completed_status(page, 17)

        self.assertEqual(page.status.wait_timeout, 30000)
        sleep.assert_called_once_with(1)

    def test_fails_immediately_when_the_requested_run_fails(self):
        page = FakePage(("Run #23 · Failed",))
        with patch.object(SMOKE.time, "monotonic", side_effect=(0, 0)):
            with self.assertRaisesRegex(RuntimeError, "backtest #23 failed"):
                SMOKE.wait_for_completed_status(page, 23)

    def test_reports_timeout_when_the_run_stays_queued(self):
        page = FakePage(("Run #31 · Queued", "Run #31 · Queued"))
        with patch.object(SMOKE.time, "monotonic", side_effect=(0, 0, 119, 120)), patch.object(
            SMOKE.time, "sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "did not complete in 120 seconds"):
                SMOKE.wait_for_completed_status(page, 31)

        self.assertEqual(sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
