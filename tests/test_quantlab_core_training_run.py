import ast
import hashlib
import importlib.util
import json
import math
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    AlpacaMarketDataProvider,
    DailyOHLCV,
    load_model_bundle,
    make_synthetic_training_dataset_manifest,
    make_training_dataset_manifest,
    make_training_job_bundle,
    run_hyperparameter_search,
    run_walk_forward_comparison,
    synthetic_daily_bars,
    write_observation_history,
    xnys_sessions,
)
from quantlab_core import run_training_job as _run_training_job
from quantlab_core.training_job import ALPACA_RETRIEVAL, SYNTHETIC_RETRIEVAL
from quantlab_core.training_run import (
    _feature_availability,
    _load_dataset_manifest,
    _load_observation_history,
    _load_training_inputs,
    _training_validation_partitions,
    _xnys_close_cutoffs,
)

run_training_job = partial(_run_training_job, source_revision="a" * 40)

WORKFLOWS_SPEC = importlib.util.spec_from_file_location(
    "colab_workflows", Path(__file__).resolve().parents[1] / "scripts" / "colab_workflows.py"
)
WORKFLOWS = importlib.util.module_from_spec(WORKFLOWS_SPEC)
WORKFLOWS_SPEC.loader.exec_module(WORKFLOWS)


def _job(manifest: bytes, *, provider: str = "tiingo", feed: str = "iex") -> bytes:
    sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
    job = {
        "format": "quantlab-training-job-v1",
        "job_id": "training-run-test",
        "strategy": {"name": "momentum_baseline", "market_symbol": "SPY"},
        "features": list(FEATURE_COLUMNS),
        "target": {
            "name": "absolute_five_session_open_to_open_return",
            "horizon_sessions": 5,
            "entry": "next_open",
            "exit": "open_after_five_sessions",
        },
        "dataset": {
            "provider": provider,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "retrieval": ALPACA_RETRIEVAL
            if provider == "alpaca"
            else (
                "Tiingo adjusted daily OHLCV from immutable Parquet inputs; "
                "no live retrieval or provider credential."
            ),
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
    if provider == "alpaca":
        job["dataset"]["market_data"] = {"feed": feed, "adjustment": "all"}
    return make_training_job_bundle(job)


class TrainingRunTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        bars = synthetic_daily_bars(("SPY", "AAA", "BBB"), sessions, seed=12)
        bars = tuple(
            replace(bar, provider="tiingo", license="licensed test fixture") for bar in bars
        )
        pl.DataFrame(
            [
                {
                    name: value
                    for name, value in asdict(bar).items()
                    if name not in {"corporate_action_events", "retrieved_at"}
                }
                for bar in bars
            ]
        ).write_parquet(self.directory / "bars.parquet")
        pl.DataFrame(
            {
                "session": sessions,
                "symbols": [["AAA", "BBB"] for _ in sessions],
            },
            schema={"session": pl.Date, "symbols": pl.List(pl.String)},
        ).write_parquet(self.directory / "eligibility.parquet")
        self.manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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

    def tearDown(self):
        self.temporary.cleanup()

    def test_manifest_binds_immutable_full_bar_history_sidecar(self):
        received_at = datetime(2024, 1, 2, 22, tzinfo=timezone.utc)
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            11,
            9,
            10,
            100,
            provider="tiingo",
            license="licensed test fixture",
            corporate_actions_status="verified",
            retrieved_at=received_at,
        )
        from quantlab_core.storage import _bar_content_sha256

        write_observation_history(
            self.directory,
            [
                {
                    "symbol": bar.symbol,
                    "session": bar.session,
                    "received_at": received_at,
                    "content_sha256": _bar_content_sha256(bar),
                    "bar": bar,
                }
            ],
        )
        manifest = json.loads(
            make_training_dataset_manifest(
                self.directory,
                provider="tiingo",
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
        )
        self.assertIn("observation_history.parquet", manifest["files"])
        self.assertEqual(
            manifest["observation_history"],
            {"format": "quantlab-observation-history-v1", "file": "observation_history.parquet"},
        )
        self.assertEqual(
            _feature_availability(
                manifest,
                {"provider": "tiingo", "signal_cutoff_minutes_after_close": 180},
            ),
            {
                "mode": "observed_receipt",
                "history_sha256": manifest["files"]["observation_history.parquet"],
                "signal_cutoff_minutes_after_close": 180,
            },
        )
        loaded = _load_observation_history(self.directory, manifest)
        self.assertEqual(loaded[0]["bar"], bar)
        self.assertEqual(loaded[0]["received_at"], received_at)
        with self.assertRaises(FileExistsError):
            write_observation_history(self.directory, [])

    def test_training_signal_cutoffs_use_regular_and_early_xnys_close(self):
        cutoffs = _xnys_close_cutoffs({date(2024, 11, 27), date(2024, 11, 29)})
        self.assertEqual(
            cutoffs[date(2024, 11, 27)], datetime(2024, 11, 27, 21, tzinfo=timezone.utc)
        )
        self.assertEqual(
            cutoffs[date(2024, 11, 29)], datetime(2024, 11, 29, 18, tzinfo=timezone.utc)
        )
        delayed = _xnys_close_cutoffs({date(2024, 11, 29)}, minutes_after_close=180)
        self.assertEqual(
            delayed[date(2024, 11, 29)], datetime(2024, 11, 29, 21, tzinfo=timezone.utc)
        )
        with self.assertRaisesRegex(ValueError, "must precede the next XNYS open"):
            _xnys_close_cutoffs({date(2024, 11, 21)}, minutes_after_close=1050)

    def test_manifest_writer_emits_rights_review_v2_with_explicit_scopes(self):
        manifest = json.loads(self.manifest)
        review = manifest["license_review"]
        self.assertEqual(
            manifest["availability"],
            {"status": "unknown", "basis": "provider_publication_unverified"},
        )
        self.assertEqual(
            {key: value for key, value in review.items() if key != "reviewed_on"},
            {
                "rights_review_version": 2,
                "provider_plan": "eligible test plan",
                "terms_url": "https://app.tiingo.com/tos/",
                "source_retention_allowed": True,
                "derived_artifacts_allowed": True,
                "cloud_processing_allowed": True,
                "personal_research_allowed": True,
                "local_visualization_allowed": True,
                "redistribution_allowed": True,
            },
        )
        self.assertEqual(
            date.fromisoformat(review["reviewed_on"]).isoformat(), review["reviewed_on"]
        )

    def test_manifest_writer_labels_caller_supplied_reconstruction_assumption(self):
        manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
            availability_assumption="caller asserts bars were available at each signal close",
        )
        self.assertEqual(
            json.loads(manifest)["availability"],
            {
                "status": "reconstructed_assumption",
                "basis": "caller_supplied_assumption",
                "assumption": "caller asserts bars were available at each signal close",
            },
        )
        self.assertEqual(
            _load_dataset_manifest(manifest, json.loads(_job(manifest)))["availability"],
            json.loads(manifest)["availability"],
        )

    def test_reconstructed_availability_reaches_search_and_walk_forward_reports(self):
        availability = {
            "status": "reconstructed_assumption",
            "basis": "caller_supplied_assumption",
            "assumption": "bars assumed available at each signal close",
        }
        manifest = json.loads(self.manifest)
        manifest["availability"] = availability
        manifest_bytes = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        job_bundle = _job(manifest_bytes)

        search = json.loads(
            run_hyperparameter_search(job_bundle, manifest_bytes, self.directory, [{"alpha": 1.0}])
        )
        comparison = json.loads(
            run_walk_forward_comparison(job_bundle, manifest_bytes, self.directory)
        )

        self.assertEqual(search["availability"], availability)
        self.assertEqual(comparison["availability"], availability)

    def test_dataset_loader_rejects_malformed_or_provider_mismatched_availability(self):
        for availability in (
            {
                "status": "reconstructed_assumption",
                "basis": "caller_supplied_assumption",
            },
            {
                "status": "unavailable",
                "basis": "synthetic_data_has_no_provider_availability",
            },
        ):
            with self.subTest(availability=availability):
                manifest = json.loads(self.manifest)
                manifest["availability"] = availability
                manifest_bytes = (
                    json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
                ).encode()
                with self.assertRaisesRegex(
                    ValueError, "tiingo dataset availability declaration is invalid"
                ):
                    _load_dataset_manifest(manifest_bytes, json.loads(_job(manifest_bytes)))

    def test_manifest_writer_rejects_non_boolean_new_rights_scopes(self):
        base = {
            "provider": "tiingo",
            "provider_plan": "eligible test plan",
            "eligibility_source": "point-in-time fixture membership",
            "terms_url": "https://app.tiingo.com/tos/",
            "reviewed_on": date.today(),
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
            "personal_research_allowed": True,
            "local_visualization_allowed": True,
            "redistribution_allowed": True,
        }
        for field in (
            "personal_research_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        ):
            with self.subTest(field=field):
                arguments = {**base, field: 1}
                with self.assertRaisesRegex(ValueError, "permissions must be boolean"):
                    make_training_dataset_manifest(self.directory, **arguments)

    def test_manifest_loader_requires_strict_version_and_boolean_new_scopes(self):
        for field, value in (
            ("rights_review_version", True),
            ("personal_research_allowed", 1),
            ("local_visualization_allowed", "true"),
            ("redistribution_allowed", None),
        ):
            with self.subTest(field=field):
                manifest = json.loads(self.manifest)
                manifest["license_review"][field] = value
                encoded = (
                    json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
                ).encode()
                with self.assertRaisesRegex(ValueError, "license review fields are invalid"):
                    _load_dataset_manifest(encoded, json.loads(_job(encoded)))

    def test_tiingo_starter_and_trial_plans_are_rejected_on_create_and_load(self):
        create_arguments = {
            "provider": "tiingo",
            "provider_plan": "eligible test plan",
            "eligibility_source": "point-in-time fixture membership",
            "terms_url": "https://app.tiingo.com/tos/",
            "reviewed_on": date.today(),
            "source_retention_allowed": True,
            "derived_artifacts_allowed": True,
            "cloud_processing_allowed": True,
            "personal_research_allowed": True,
            "local_visualization_allowed": True,
            "redistribution_allowed": True,
        }
        for plan in ("Starter subscription", "FREE Trial account"):
            with self.subTest(plan=plan):
                with self.assertRaisesRegex(ValueError, "Tiingo Starter/trial"):
                    make_training_dataset_manifest(
                        self.directory,
                        **{**create_arguments, "provider_plan": plan},
                    )

                manifest = json.loads(self.manifest)
                manifest["license_review"]["provider_plan"] = plan
                encoded = (
                    json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
                ).encode()
                with self.assertRaisesRegex(ValueError, "Tiingo Starter/trial"):
                    _load_dataset_manifest(encoded, json.loads(_job(encoded)))

    def test_legacy_rights_review_is_readable_but_cannot_authorize_training(self):
        manifest = json.loads(self.manifest)
        review = manifest["license_review"]
        review["provider_plan"] = "Starter plan, historical metadata"
        for field in (
            "rights_review_version",
            "personal_research_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        ):
            review.pop(field)
        legacy_manifest = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        job_bundle = _job(legacy_manifest)

        loaded = _load_dataset_manifest(legacy_manifest, json.loads(job_bundle))
        self.assertEqual(loaded, manifest)
        self.assertNotIn("personal_research_allowed", loaded["license_review"])

        training_work = (
            (
                "training",
                run_training_job,
                (job_bundle, legacy_manifest, self.directory),
            ),
            (
                "hyperparameter search",
                run_hyperparameter_search,
                (job_bundle, legacy_manifest, self.directory, [{"alpha": 1.0}]),
            ),
            (
                "walk-forward comparison",
                run_walk_forward_comparison,
                (job_bundle, legacy_manifest, self.directory),
            ),
        )
        for name, operation, arguments in training_work:
            with (
                self.subTest(operation=name),
                self.assertRaisesRegex(ValueError, "complete version 2 rights review"),
            ):
                operation(*arguments)

    def test_legacy_manifest_results_are_explicitly_unknown(self):
        manifest = json.loads(self.manifest)
        manifest.pop("availability")
        legacy_manifest = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        _, result_bytes = run_training_job(
            _job(legacy_manifest),
            legacy_manifest,
            self.directory,
            source_revision="a" * 40,
        )
        self.assertEqual(
            json.loads(result_bytes)["availability"],
            {"status": "unknown", "basis": "legacy_manifest_without_declaration"},
        )

    def test_training_requires_personal_research_but_not_unused_local_scopes(self):
        manifest = json.loads(self.manifest)
        manifest["license_review"]["local_visualization_allowed"] = False
        manifest["license_review"]["redistribution_allowed"] = False
        manifest_bytes = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode()
        _, loaded, _, _ = _load_training_inputs(
            _job(manifest_bytes), manifest_bytes, self.directory
        )
        self.assertIs(loaded["license_review"]["local_visualization_allowed"], False)
        self.assertIs(loaded["license_review"]["redistribution_allowed"], False)

        manifest["license_review"]["personal_research_allowed"] = False
        denied_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        with self.assertRaisesRegex(ValueError, "personal-research permission"):
            run_training_job(_job(denied_bytes), denied_bytes, self.directory)

    def test_manifest_parse_is_action_neutral_but_training_requires_all_four_scopes(self):
        training_scopes = {
            "personal_research_allowed": "personal-research permission",
            "source_retention_allowed": "source-retention permission",
            "derived_artifacts_allowed": "derived-artifact permission",
            "cloud_processing_allowed": "cloud-processing permission",
        }
        for field, error in training_scopes.items():
            with self.subTest(field=field):
                permissions = {
                    "personal_research_allowed": True,
                    "source_retention_allowed": True,
                    "derived_artifacts_allowed": True,
                    "cloud_processing_allowed": True,
                    "local_visualization_allowed": True,
                    "redistribution_allowed": True,
                }
                permissions[field] = False
                manifest_bytes = make_training_dataset_manifest(
                    self.directory,
                    provider="tiingo",
                    provider_plan="eligible test plan",
                    eligibility_source="point-in-time fixture membership",
                    terms_url="https://app.tiingo.com/tos/",
                    reviewed_on=date.today(),
                    **permissions,
                )
                manifest = json.loads(manifest_bytes)
                job_bundle = _job(manifest_bytes)

                loaded = _load_dataset_manifest(manifest_bytes, json.loads(job_bundle))
                self.assertEqual(loaded, manifest)
                self.assertEqual(
                    manifest_bytes,
                    (
                        json.dumps(loaded, sort_keys=True, separators=(",", ":"), allow_nan=False)
                        + "\n"
                    ).encode("utf-8"),
                )
                with self.assertRaisesRegex(ValueError, error):
                    run_training_job(job_bundle, manifest_bytes, self.directory)

    def test_dataset_manifest_creation_rejects_synthetic_provider(self):
        with self.assertRaisesRegex(ValueError, "require Tiingo or Alpaca"):
            make_training_dataset_manifest(
                self.directory,
                provider="synthetic",
                provider_plan="none",
                eligibility_source="generated test data",
                terms_url="https://example.com/terms",
                reviewed_on=date.today(),
                source_retention_allowed=False,
                derived_artifacts_allowed=False,
                cloud_processing_allowed=False,
                personal_research_allowed=True,
                local_visualization_allowed=True,
                redistribution_allowed=True,
            )

    def test_dataset_manifest_terms_url_must_match_provider_domain(self):
        for terms_url in (
            "https://tiingo.com.example.org/terms",
            "https://app.tiingo.com:invalid/tos/",
            "https://app.tiingo.com/tos path",
            "https://app.tiingo.com/" + "a" * 2048,
        ):
            with (
                self.subTest(terms_url=terms_url),
                self.assertRaisesRegex(ValueError, "HTTPS Tiingo URL"),
            ):
                make_training_dataset_manifest(
                    self.directory,
                    provider="tiingo",
                    provider_plan="eligible test plan",
                    eligibility_source="point-in-time fixture membership",
                    terms_url=terms_url,
                    reviewed_on=date.today(),
                    source_retention_allowed=True,
                    derived_artifacts_allowed=True,
                    cloud_processing_allowed=True,
                    personal_research_allowed=True,
                    local_visualization_allowed=True,
                    redistribution_allowed=True,
                )

    def test_trains_exports_only_train_validation_and_hashes_result(self):
        source_revision = "b" * 40
        bundle, result_bytes = run_training_job(
            _job(self.manifest),
            self.manifest,
            self.directory,
            source_revision=source_revision,
        )
        result = json.loads(result_bytes)
        self.assertEqual(result["model_type"], "ridge")
        self.assertGreater(result["train_rows"], 0)
        self.assertGreater(result["validation_rows"], 0)
        self.assertEqual(result["model_bundle_sha256"], hashlib.sha256(bundle).hexdigest())
        self.assertEqual(
            result["dataset_manifest_sha256"], hashlib.sha256(self.manifest).hexdigest()
        )
        self.assertEqual(
            result["availability"],
            {"status": "unknown", "basis": "provider_publication_unverified"},
        )
        self.assertEqual(
            result["feature_availability"],
            {
                "mode": "reconstructed_snapshot",
                "signal_cutoff_minutes_after_close": 0,
            },
        )
        self.assertEqual(
            result["eligibility_availability"],
            {
                "mode": "reconstructed_snapshot",
                "basis": "current_manifest_snapshot_unverified",
            },
        )
        self.assertEqual(
            result["input_files_sha256"],
            {
                name: hashlib.sha256((self.directory / name).read_bytes()).hexdigest()
                for name in ("bars.parquet", "eligibility.parquet")
            },
        )
        model, metadata = load_model_bundle(bundle)
        self.assertEqual(metadata["training_job"]["job_id"], "training-run-test")
        self.assertEqual(metadata["validation_mse"], result["validation_mse"])
        self.assertEqual(metadata["source_revision"], source_revision)
        self.assertGreater(len(model._coefficients), 0)

    def test_alpaca_training_uses_all_adjusted_bars_and_never_falls_back_to_raw(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        raw_bars = synthetic_daily_bars(("SPY", "AAA", "BBB"), sessions, seed=12)
        sample = replace(
            raw_bars[0],
            provider="Alpaca",
            license="fixture",
            data_origin="provider_api",
            corporate_actions_status="snapshot",
        )
        adapter = AlpacaMarketDataProvider("fixture-key", "fixture-secret")
        with (
            patch.object(
                adapter,
                "_get_daily_bars",
                side_effect=[{sample.session: sample}, {sample.session: sample}],
            ),
            patch.object(adapter, "_get_corporate_actions", return_value={}),
        ):
            adapter_license = adapter.get_daily(sample.symbol, sample.session, sample.session)[
                0
            ].license
        split_session = sessions[208]
        bars = []
        for bar in raw_bars:
            post_split = bar.session >= split_session
            raw_price_factor = 0.5 if post_split else 1.0
            raw_volume_factor = 2.0 if post_split else 1.0
            bars.append(
                replace(
                    bar,
                    open=bar.open * raw_price_factor,
                    high=bar.high * raw_price_factor,
                    low=bar.low * raw_price_factor,
                    close=bar.close * raw_price_factor,
                    volume=bar.volume * raw_volume_factor,
                    provider="Alpaca",
                    license=adapter_license,
                    adjusted_open=bar.open * 0.5,
                    adjusted_high=bar.high * 0.5,
                    adjusted_low=bar.low * 0.5,
                    adjusted_close=bar.close * 0.5,
                    adjusted_volume=bar.volume * 2.0,
                    split_factor=2.0 if bar.session == split_session else 1.0,
                    data_origin="provider_api",
                    corporate_actions_status="snapshot",
                )
            )
        pl.DataFrame(
            [
                {
                    name: value
                    for name, value in asdict(bar).items()
                    if name not in {"corporate_action_events", "retrieved_at"}
                }
                for bar in bars
            ]
        ).write_parquet(self.directory / "bars.parquet")
        manifest = make_training_dataset_manifest(
            self.directory,
            provider="Alpaca",
            provider_plan="fixture-only reviewed plan",
            eligibility_source="point-in-time fixture membership",
            terms_url="https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
            reviewed_on=date.today(),
            source_retention_allowed=True,
            derived_artifacts_allowed=True,
            cloud_processing_allowed=True,
            personal_research_allowed=True,
            local_visualization_allowed=True,
            redistribution_allowed=True,
            feed="iex",
        )
        bundle, result_bytes = run_training_job(
            _job(manifest, provider="alpaca"),
            manifest,
            self.directory,
            source_revision="c" * 40,
        )
        result = json.loads(result_bytes)
        self.assertGreater(result["train_rows"], 0)
        self.assertGreater(result["validation_rows"], 0)
        job, _, loaded_bars, eligibility = _load_training_inputs(
            _job(manifest, provider="alpaca"), manifest, self.directory
        )
        training, _ = _training_validation_partitions(job, loaded_bars, eligibility)
        bars_by_session = {bar.session: bar for bar in loaded_bars if bar.symbol == "AAA"}
        signal_session, entry_session, exit_session = sessions[205], sessions[206], sessions[211]
        adjusted_target = (
            bars_by_session[exit_session].adjusted_open
            / bars_by_session[entry_session].adjusted_open
            - 1.0
        )
        raw_target = bars_by_session[exit_session].open / bars_by_session[entry_session].open - 1.0
        actual_target = training.filter(
            (pl.col("session") == signal_session) & (pl.col("symbol") == "AAA")
        )["target"][0]
        self.assertAlmostEqual(actual_target, adjusted_target, places=12)
        self.assertNotAlmostEqual(actual_target, raw_target, places=6)
        self.assertEqual(
            load_model_bundle(bundle)[1]["training_job"]["dataset"]["market_data"],
            {"feed": "iex", "adjustment": "all"},
        )

        wrong_feed_job = _job(manifest, provider="alpaca", feed="sip")
        with self.assertRaisesRegex(ValueError, "matching feed"):
            run_training_job(wrong_feed_job, manifest, self.directory)

        pl.read_parquet(self.directory / "bars.parquet").with_columns(
            *[
                pl.lit(None, dtype=pl.Float64).alias(name)
                for name in ("adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close")
            ]
        ).write_parquet(self.directory / "bars.parquet")
        missing_adjustment_manifest = make_training_dataset_manifest(
            self.directory,
            provider="Alpaca",
            provider_plan="fixture-only reviewed plan",
            eligibility_source="point-in-time fixture membership",
            terms_url="https://files.alpaca.markets/disclosures/library/TermsAndConditions.pdf",
            reviewed_on=date.today(),
            source_retention_allowed=True,
            derived_artifacts_allowed=True,
            cloud_processing_allowed=True,
            personal_research_allowed=True,
            local_visualization_allowed=True,
            redistribution_allowed=True,
            feed="iex",
        )
        with self.assertRaisesRegex(ValueError, "adjustment=all OHLCV"):
            run_training_job(
                _job(missing_adjustment_manifest, provider="alpaca"),
                missing_adjustment_manifest,
                self.directory,
            )

    def test_training_requires_a_source_revision(self):
        with self.assertRaisesRegex(TypeError, "source_revision"):
            _run_training_job(_job(self.manifest), self.manifest, self.directory)

    def test_training_rejects_a_non_full_source_revision_before_reading_data(self):
        with self.assertRaisesRegex(ValueError, "full lowercase Git SHA"):
            run_training_job(
                _job(self.manifest),
                self.manifest,
                self.directory / "missing-data",
                source_revision="short",
            )

    def test_training_accepts_legacy_bars_and_keeps_review_metadata_out_of_features(self):
        bars_path = self.directory / "bars.parquet"
        audit_timestamp = datetime(2026, 11, 28, 19, tzinfo=timezone.utc)
        current_bars = pl.read_parquet(bars_path).with_columns(
            pl.lit(audit_timestamp).alias("retrieved_at")
        )
        current_origin = current_bars["data_origin"][0]
        review = '{"provider":"Tiingo","reviewed_on":"2026-10-17"}'
        for dropped_fields, expected_review, expected_action_status, expected_origin in (
            (("data_origin",), review, "verified", "unspecified"),
            (("rights_review_json", "data_origin"), None, "verified", "unspecified"),
            (("corporate_actions_status",), review, "unknown", current_origin),
            (
                ("rights_review_json", "data_origin", "corporate_actions_status"),
                None,
                "unknown",
                "unspecified",
            ),
        ):
            legacy_bars = current_bars
            if "rights_review_json" not in dropped_fields:
                legacy_bars = legacy_bars.with_columns(
                    pl.lit(review, dtype=pl.String).alias("rights_review_json")
                )
            legacy_bars.drop(*dropped_fields).write_parquet(bars_path)
            manifest = make_training_dataset_manifest(
                self.directory,
                provider="tiingo",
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
            _, _, bars, _ = _load_training_inputs(_job(manifest), manifest, self.directory)
            self.assertTrue(bars)
            self.assertTrue(all(bar.retrieved_at == audit_timestamp for bar in bars))
            self.assertTrue(all(bar.data_origin == expected_origin for bar in bars))
            self.assertTrue(all(bar.rights_review_json == expected_review for bar in bars))
            self.assertTrue(
                all(bar.corporate_actions_status == expected_action_status for bar in bars)
            )
        self.assertNotIn("rights_review_json", FEATURE_COLUMNS)
        self.assertNotIn("retrieved_at", FEATURE_COLUMNS)

    def test_manifest_checksum_binds_retrieved_at_receipt_timestamps(self):
        bars_path = self.directory / "bars.parquet"
        pl.read_parquet(bars_path).with_columns(
            pl.lit(datetime(2026, 11, 28, 19, tzinfo=timezone.utc)).alias("retrieved_at")
        ).write_parquet(bars_path)
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            _load_training_inputs(_job(self.manifest), self.manifest, self.directory)

    def test_training_validates_new_per_bar_review_metadata(self):
        review = '{"plan_tier":"Team","provider":"Tiingo","reviewed_on":"2026-10-17"}'
        bars_path = self.directory / "bars.parquet"
        pl.read_parquet(bars_path).with_columns(
            pl.lit(review, dtype=pl.String).alias("rights_review_json")
        ).write_parquet(bars_path)
        manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        _, _, bars, _ = _load_training_inputs(_job(manifest), manifest, self.directory)
        self.assertTrue(bars)
        self.assertTrue(all(bar.rights_review_json == review for bar in bars))
        self.assertNotIn("rights_review_json", FEATURE_COLUMNS)

        mismatched_review = review.replace("Tiingo", "Alpaca")
        pl.read_parquet(bars_path).with_columns(
            pl.lit(mismatched_review, dtype=pl.String).alias("rights_review_json")
        ).write_parquet(bars_path)
        mismatched_manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        with self.assertRaisesRegex(ValueError, "rights review provider"):
            _load_training_inputs(_job(mismatched_manifest), mismatched_manifest, self.directory)

        pl.read_parquet(bars_path).with_columns(
            pl.lit('{"provider": NaN}', dtype=pl.String).alias("rights_review_json")
        ).write_parquet(bars_path)
        invalid_manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        with self.assertRaisesRegex(ValueError, "invalid OHLCV records"):
            _load_training_inputs(_job(invalid_manifest), invalid_manifest, self.directory)

    def test_synthetic_fixture_runs_shared_ridge_training_and_hashes_outputs(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            first_dir, second_dir = Path(first), Path(second)
            manifest = make_synthetic_training_dataset_manifest(
                first_dir, symbols=("AAA", "SPY"), sessions=sessions, seed=17
            )
            repeated_manifest = make_synthetic_training_dataset_manifest(
                second_dir, symbols=("AAA", "SPY"), sessions=sessions, seed=17
            )
            self.assertEqual(manifest, repeated_manifest)
            self.assertNotIn(
                "corporate_action_events",
                pl.read_parquet(first_dir / "bars.parquet").columns,
            )
            for name in ("bars.parquet", "eligibility.parquet"):
                self.assertEqual((first_dir / name).read_bytes(), (second_dir / name).read_bytes())

            job = json.loads(_job(manifest))
            job["dataset"]["provider"] = "synthetic"
            job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
            job_bundle = make_training_job_bundle(job)
            forged_synthetic_manifest = json.loads(manifest)
            forged_synthetic_manifest["files"]["observation_history.parquet"] = "f" * 64
            forged_manifest_bytes = (
                json.dumps(forged_synthetic_manifest, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode("utf-8")
            forged_job = json.loads(job_bundle)
            forged_job["dataset"]["manifest_sha256"] = hashlib.sha256(
                forged_manifest_bytes
            ).hexdigest()
            forged_job_bundle = make_training_job_bundle(forged_job)
            with self.assertRaisesRegex(ValueError, "synthetic datasets cannot include"):
                _load_training_inputs(forged_job_bundle, forged_manifest_bytes, first_dir)
            source_revision = "c" * 40
            bundle, result_bytes = run_training_job(
                job_bundle, manifest, first_dir, source_revision=source_revision
            )
            result = json.loads(result_bytes)
            model, metadata = load_model_bundle(bundle)
            self.assertEqual(metadata["source_revision"], source_revision)
            self.assertEqual(metadata["training_job"]["dataset"]["provider"], "synthetic")
            self.assertEqual(
                result["availability"],
                {
                    "status": "unavailable",
                    "basis": "synthetic_data_has_no_provider_availability",
                },
            )
            self.assertEqual(
                result["feature_availability"],
                {"mode": "synthetic", "signal_cutoff_minutes_after_close": 0},
            )
            self.assertEqual(
                result["eligibility_availability"],
                {"mode": "synthetic", "basis": "synthetic_generated_eligibility"},
            )
            self.assertTrue(math.isfinite(result["validation_mse"]))
            self.assertGreater(result["train_rows"], 0)
            self.assertGreater(result["validation_rows"], 0)
            self.assertEqual(result["model_bundle_sha256"], hashlib.sha256(bundle).hexdigest())
            self.assertEqual(
                result["dataset_manifest_sha256"], hashlib.sha256(manifest).hexdigest()
            )
            self.assertEqual(
                result_bytes,
                (
                    json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    + "\n"
                ).encode("utf-8"),
            )
            self.assertEqual(
                result["input_files_sha256"],
                {
                    name: hashlib.sha256((first_dir / name).read_bytes()).hexdigest()
                    for name in ("bars.parquet", "eligibility.parquet")
                },
            )
            again_bundle, again_result = run_training_job(
                job_bundle, manifest, first_dir, source_revision=source_revision
            )
            again_result_data = json.loads(again_result)
            again_model, _ = load_model_bundle(again_bundle)
            self.assertEqual(bundle, again_bundle)
            self.assertEqual(result_bytes, again_result)
            self.assertEqual(result["model_bundle_sha256"], hashlib.sha256(bundle).hexdigest())
            self.assertEqual(
                again_result_data["model_bundle_sha256"],
                hashlib.sha256(again_bundle).hexdigest(),
            )
            self.assertEqual(again_result_data["validation_mse"], result["validation_mse"])

            training_job, _, bars, eligible_by_session = _load_training_inputs(
                job_bundle, manifest, first_dir
            )
            _, validation = _training_validation_partitions(training_job, bars, eligible_by_session)
            validation_features = validation.select(FEATURE_COLUMNS)
            predictions = model.predict(validation_features)
            repeated_predictions = again_model.predict(validation_features)
            self.assertTrue(np.isfinite(predictions).all())
            self.assertTrue(np.isfinite(repeated_predictions).all())
            np.testing.assert_array_equal(predictions, repeated_predictions)
            comparison = json.loads(run_walk_forward_comparison(job_bundle, manifest, first_dir))
            comparison_again = json.loads(
                run_walk_forward_comparison(job_bundle, manifest, first_dir)
            )
            self.assertEqual(comparison, comparison_again)
            self.assertEqual(comparison["format"], "quantlab-model-comparison-synthetic-v2")
            self.assertEqual(comparison["data_status"], "synthetic_only_not_market_evidence")
            self.assertNotIn("license_review", comparison)
            self.assertEqual(
                comparison["dataset_manifest_sha256"], hashlib.sha256(manifest).hexdigest()
            )
            self.assertEqual(comparison["input_files_sha256"], json.loads(manifest)["files"])
            self.assertEqual(comparison["report"]["verification_status"], "unverified")
            search = json.loads(
                run_hyperparameter_search(job_bundle, manifest, first_dir, [{"alpha": 1.0}])
            )
            self.assertEqual(search["format"], "quantlab-hyperparameter-search-synthetic-v2")
            self.assertEqual(search["data_status"], "synthetic_only_not_market_evidence")
            self.assertNotIn("license_review", search)
            self.assertEqual(
                search["dataset_manifest_sha256"], hashlib.sha256(manifest).hexdigest()
            )
            self.assertEqual(search["input_files_sha256"], json.loads(manifest)["files"])
            with self.assertRaisesRegex(ValueError, "provider-backed dataset review"):
                _load_dataset_manifest(manifest, job)

    def test_synthetic_lightgbm_training_job_links_bundle_and_repeats_predictions(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = make_synthetic_training_dataset_manifest(
                directory, symbols=("AAA", "SPY"), sessions=sessions, seed=17
            )
            job = json.loads(_job(manifest))
            job["dataset"]["provider"] = "synthetic"
            job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
            job["model"] = {
                "type": "lightgbm",
                "learning_rate": 0.1,
                "num_leaves": 7,
                "num_boost_round": 3,
            }
            job_bundle = make_training_job_bundle(job)
            source_revision = "c" * 40

            first_bundle, first_result_bytes = run_training_job(
                job_bundle, manifest, directory, source_revision=source_revision
            )
            first_result = json.loads(first_result_bytes)
            first_model, first_metadata = load_model_bundle(first_bundle)

            second_bundle, second_result_bytes = run_training_job(
                job_bundle, manifest, directory, source_revision=source_revision
            )
            second_result = json.loads(second_result_bytes)
            second_model, second_metadata = load_model_bundle(second_bundle)

            self.assertEqual(first_result["model_type"], "lightgbm")
            self.assertEqual(first_result["settings"], job["model"])
            self.assertEqual(first_metadata["model_type"], "lightgbm")
            self.assertEqual(first_metadata["source_revision"], source_revision)
            self.assertEqual(first_metadata["training_job"]["dataset"]["provider"], "synthetic")
            self.assertEqual(
                first_result["model_bundle_sha256"], hashlib.sha256(first_bundle).hexdigest()
            )
            self.assertEqual(
                second_result["model_bundle_sha256"], hashlib.sha256(second_bundle).hexdigest()
            )
            self.assertEqual(first_bundle, second_bundle)
            self.assertEqual(first_result_bytes, second_result_bytes)
            self.assertEqual(first_result["validation_mse"], first_metadata["validation_mse"])
            self.assertEqual(second_result["validation_mse"], second_metadata["validation_mse"])
            self.assertEqual(first_result["validation_mse"], second_result["validation_mse"])
            self.assertTrue(math.isfinite(first_result["validation_mse"]))

            training_job, _, bars, eligible_by_session = _load_training_inputs(
                job_bundle, manifest, directory
            )
            _, validation = _training_validation_partitions(training_job, bars, eligible_by_session)
            validation_features = validation.select(FEATURE_COLUMNS)
            first_predictions = first_model.predict(validation_features)
            second_predictions = second_model.predict(validation_features)
            self.assertTrue(np.isfinite(first_predictions).all())
            self.assertTrue(np.isfinite(second_predictions).all())
            np.testing.assert_array_equal(first_predictions, second_predictions)

    def test_synthetic_training_rejects_provider_bars_and_fake_generator_metadata(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = make_synthetic_training_dataset_manifest(
                directory, symbols=("AAA", "SPY"), sessions=sessions, seed=17
            )
            job = json.loads(_job(manifest))
            job["dataset"]["provider"] = "synthetic"
            job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL

            bars_path = directory / "bars.parquet"
            pl.read_parquet(bars_path).with_columns(
                pl.lit("tiingo").alias("provider"),
                pl.lit("licensed test fixture").alias("license"),
            ).write_parquet(bars_path)
            provider_manifest = json.loads(manifest)
            provider_manifest["files"]["bars.parquet"] = hashlib.sha256(
                bars_path.read_bytes()
            ).hexdigest()
            provider_bytes = (
                json.dumps(provider_manifest, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            job["dataset"]["manifest_sha256"] = hashlib.sha256(provider_bytes).hexdigest()
            with self.assertRaisesRegex(ValueError, "reviewed provider"):
                run_training_job(make_training_job_bundle(job), provider_bytes, directory)

            # Restore the generated bytes before checking a forged seed declaration.
            bars_path.unlink()
            (directory / "eligibility.parquet").unlink()
            manifest = make_synthetic_training_dataset_manifest(
                directory, symbols=("AAA", "SPY"), sessions=sessions, seed=17
            )
            fake_manifest = json.loads(manifest)
            fake_manifest["generator"]["seed"] = 18
            fake_bytes = (
                json.dumps(fake_manifest, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            job = json.loads(_job(fake_bytes))
            job["dataset"]["provider"] = "synthetic"
            job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
            with self.assertRaisesRegex(ValueError, "do not match the declared generator"):
                run_training_job(make_training_job_bundle(job), fake_bytes, directory)
            with self.assertRaisesRegex(ValueError, "do not match the declared generator"):
                run_walk_forward_comparison(make_training_job_bundle(job), fake_bytes, directory)

    def test_synthetic_manifest_requires_exact_schema(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = make_synthetic_training_dataset_manifest(
                directory, symbols=("AAA", "SPY"), sessions=sessions, seed=17
            )
            malformed = json.loads(manifest)
            malformed["license_review"] = {"source_retention_allowed": True}
            malformed_bytes = (
                json.dumps(malformed, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            job = json.loads(_job(malformed_bytes))
            job["dataset"]["provider"] = "synthetic"
            job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
            with self.assertRaisesRegex(ValueError, "synthetic dataset manifest fields"):
                run_training_job(make_training_job_bundle(job), malformed_bytes, directory)

            malformed = json.loads(manifest)
            malformed["generator"]["seed"] = True
            malformed_bytes = (
                json.dumps(malformed, sort_keys=True, separators=(",", ":")) + "\n"
            ).encode()
            job = json.loads(_job(malformed_bytes))
            job["dataset"]["provider"] = "synthetic"
            job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
            with self.assertRaisesRegex(ValueError, "synthetic dataset manifest fields"):
                run_training_job(make_training_job_bundle(job), malformed_bytes, directory)

    def test_hyperparameter_search_returns_unverified_provenance(self):
        payload = run_hyperparameter_search(
            _job(self.manifest), self.manifest, self.directory, [{"alpha": 1.0}]
        )
        result = json.loads(payload)
        self.assertEqual(result["format"], "quantlab-hyperparameter-search-v2")
        self.assertEqual(result["job_id"], "training-run-test")
        self.assertEqual(result["seed"], 42)
        self.assertEqual(result["verification_status"], "unverified")
        self.assertEqual(result["best_settings"], {"alpha": 1.0})
        self.assertEqual(
            result["dataset_manifest_sha256"], hashlib.sha256(self.manifest).hexdigest()
        )
        self.assertEqual(result["input_files_sha256"], json.loads(self.manifest)["files"])
        self.assertEqual(result["license_review"], json.loads(self.manifest)["license_review"])
        self.assertEqual(len(result["trials"]), 1)

    def test_hyperparameter_search_uses_job_model_and_normalizes_lightgbm_settings(self):
        job = json.loads(_job(self.manifest))
        job["model"] = {
            "type": "lightgbm",
            "learning_rate": 0.1,
            "num_leaves": 15,
            "num_boost_round": 5,
        }
        job_bundle = make_training_job_bundle(job)
        settings = {"learning_rate": 0.05, "num_leaves": 31, "num_boost_round": 9}

        with patch("quantlab_core.model_search.LightGBMRegressor") as model:
            model.return_value.predict.side_effect = lambda features: np.zeros(features.height)
            result = json.loads(
                run_hyperparameter_search(job_bundle, self.manifest, self.directory, [settings])
            )

        model.assert_called_once_with(**settings, seed=42)
        self.assertEqual(result["best_settings"], settings)
        self.assertEqual(result["trials"][0]["settings"], settings)
        self.assertNotIn("model", result["best_settings"])
        self.assertNotIn("model", result["trials"][0]["settings"])

    def test_walk_forward_report_uses_five_unverified_development_folds(self):
        result = json.loads(
            run_walk_forward_comparison(_job(self.manifest), self.manifest, self.directory)
        )
        self.assertEqual(result["format"], "quantlab-model-comparison-v3")
        self.assertEqual(result["job_id"], "training-run-test")
        self.assertEqual(
            result["dataset_manifest_sha256"], hashlib.sha256(self.manifest).hexdigest()
        )
        self.assertEqual(result["license_review"], json.loads(self.manifest)["license_review"])
        self.assertIs(result["license_review"]["cloud_processing_allowed"], True)
        self.assertEqual(result["report"]["verification_status"], "unverified")
        self.assertEqual(
            {model["model"] for model in result["report"]["models"]},
            {"momentum_baseline", "ridge"},
        )
        folds = next(
            model["folds"] for model in result["report"]["models"] if model["model"] == "ridge"
        )
        self.assertEqual(len(folds), 5)
        self.assertTrue(all(isinstance(fold["validation_start"], str) for fold in folds))
        declared_sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
        declared_holdout_start = declared_sessions[338]
        self.assertTrue(
            all(fold["validation_end"] < declared_holdout_start.isoformat() for fold in folds)
        )
        self.assertEqual(folds[-1]["validation_end"], declared_sessions[330].isoformat())

    def test_colab_training_cell_validates_and_publishes_complete_output(self):
        import zipfile
        from contextlib import redirect_stdout
        from io import StringIO

        notebook = json.loads(Path("colab/00_setup.ipynb").read_text())
        helper = next(
            "".join(candidate["source"])
            for candidate in notebook["cells"]
            if candidate["cell_type"] == "code"
            and "def run_quantlab_with_training_inputs" in "".join(candidate["source"])
        )
        helper = helper[
            helper.index("def run_quantlab_with_training_inputs(") : helper.index(
                "\n\ntraining_job = json.loads("
            )
        ]
        cell = next(
            "".join(candidate["source"])
            for candidate in notebook["cells"]
            if candidate["cell_type"] == "code"
            and 'run_quantlab_with_training_inputs(\n        "train"'
            in "".join(candidate["source"])
        )
        output_root = self.directory / "output"
        job_bundle = _job(self.manifest)
        training_job = json.loads(job_bundle)
        source_revision = "a" * 40
        job_path = self.directory / "training-job.json"
        manifest_path = self.directory / "dataset-manifest.json"
        job_path.write_bytes(job_bundle)
        manifest_path.write_bytes(self.manifest)
        cell = cell.replace("/content/QuantLab-training-output", str(output_root))
        cell = cell.replace('Path("/content")', f"Path({str(self.directory)!r})")
        recorded_checks = []
        downloaded = []

        def run_verification_check(check_name, command, *, cwd=None, capture_stdout=False):
            self.assertTrue(capture_stdout)
            recorded_checks.append(check_name)
            command = list(command)
            if "/content/QuantLab-data" in command:
                command[command.index("/content/QuantLab-data")] = str(self.directory)
            script_index = command.index("scripts/colab_workflows.py")
            output = StringIO()
            with redirect_stdout(output):
                exit_code = WORKFLOWS.main(command[script_index + 1 :])
            self.assertEqual(exit_code, 0)
            return SimpleNamespace(stdout=output.getvalue(), returncode=exit_code)

        namespace = {
            "json": json,
            "Path": Path,
            "tempfile": tempfile,
            "job_bundle": job_bundle,
            "dataset_manifest": self.manifest,
            "run_verification_check": run_verification_check,
            "run_quantlab_with_training_inputs": None,
            "training_job": training_job,
            "training_data_directory": self.directory,
            "SOURCE_REVISION": source_revision,
            "DEST": self.directory,
            "uv": "uv",
            "files": SimpleNamespace(download=downloaded.append),
        }
        with patch.object(
            WORKFLOWS, "_require_clean_source_revision", return_value=source_revision
        ):
            exec(compile(helper, "colab/00_setup.ipynb#training-helper", "exec"), namespace)
            exec(compile(cell, "colab/00_setup.ipynb#training", "exec"), namespace)

        run_directory = output_root / training_job["job_id"]
        self.assertEqual(
            {path.name for path in run_directory.iterdir()},
            {
                "model.qmodel",
                "training-result.json",
                "model-comparison.json",
                "dataset-manifest.json",
                "training-job.json",
                "source-revision.txt",
            },
        )
        self.assertEqual((run_directory / "training-job.json").read_bytes(), job_bundle)
        self.assertEqual(
            (run_directory / "source-revision.txt").read_text(), source_revision + "\n"
        )
        result = json.loads((run_directory / "training-result.json").read_bytes())
        comparison = json.loads((run_directory / "model-comparison.json").read_bytes())
        self.assertEqual(comparison["job_id"], training_job["job_id"])
        self.assertEqual(
            comparison["dataset_manifest_sha256"], hashlib.sha256(self.manifest).hexdigest()
        )
        self.assertEqual(comparison["input_files_sha256"], json.loads(self.manifest)["files"])
        self.assertEqual(comparison["report"]["verification_status"], "unverified")
        model, metadata = load_model_bundle((run_directory / "model.qmodel").read_bytes())
        self.assertGreater(len(model._coefficients), 0)
        self.assertEqual(metadata["validation_mse"], result["validation_mse"])
        self.assertEqual(result["job_id"], training_job["job_id"])
        self.assertEqual(recorded_checks, ["t058-training-export", "t058-training-output-archive"])
        self.assertEqual(len(downloaded), 1)
        with zipfile.ZipFile(downloaded[0]) as archive:
            receipt = json.loads(archive.read("SHA256SUMS.json"))
            self.assertEqual(receipt["source_sha"], source_revision)
            self.assertEqual(receipt["job_id"], training_job["job_id"])
            self.assertFalse(receipt["data_included"])
            self.assertFalse(any(name.startswith("dataset/") for name in archive.namelist()))

    def test_colab_hyperparameter_cell_saves_validated_search_report(self):
        notebook = json.loads(Path("colab/00_setup.ipynb").read_text())
        cell = next(
            "".join(candidate["source"])
            for candidate in notebook["cells"]
            if candidate["cell_type"] == "code"
            and 'run_quantlab_with_training_inputs(\n        "search"'
            in "".join(candidate["source"])
        )
        output_root = self.directory / "hpo-output"
        job_bundle = _job(self.manifest)
        training_job = json.loads(job_bundle)
        candidates_bytes = b'[{"alpha": 0.1}, {"alpha": 1.0}]'
        run_directory = output_root / training_job["job_id"]
        source_revision = "a" * 40
        job_path = self.directory / "training-job.json"
        manifest_path = self.directory / "dataset-manifest.json"
        candidates_path = self.directory / "hyperparameter-candidates.json"
        job_path.write_bytes(job_bundle)
        manifest_path.write_bytes(self.manifest)
        candidates_path.write_bytes(candidates_bytes)
        with patch.object(
            WORKFLOWS, "_require_clean_source_revision", return_value=source_revision
        ):
            WORKFLOWS.train(
                SimpleNamespace(
                    job_bundle=job_path,
                    dataset_manifest=manifest_path,
                    data_directory=self.directory,
                    output_root=output_root,
                    source_revision=source_revision,
                )
            )
        cell = cell.replace("from google.colab import files\n", "")
        cell = cell.replace(
            "uploaded_candidates = files.upload()",
            f'uploaded_candidates = {{"hyperparameter-candidates.json": {candidates_bytes!r}}}',
        )
        cell = cell.replace("/content/QuantLab-data", str(self.directory))
        cell = cell.replace("/content/QuantLab-training-output", str(output_root))

        def run_workflow(command, *arguments, verification_check=None, attachments=()):
            self.assertEqual(verification_check, "t058-bounded-search")
            self.assertEqual(
                attachments,
                (("--candidates", "hyperparameter-candidates.json", candidates_bytes),),
            )
            parsed = WORKFLOWS._parser().parse_args(
                [
                    command,
                    "--job-bundle",
                    str(job_path),
                    "--dataset-manifest",
                    str(manifest_path),
                    *arguments,
                    "--candidates",
                    str(candidates_path),
                ]
            )
            for option, name, content in attachments:
                self.assertEqual(option, "--candidates")
                attached_path = Path(parsed.candidates)
                self.assertEqual(attached_path.name, name)
                attached_path.write_bytes(content)
            if command == "train":
                parsed.data_directory = self.directory
                parsed.output_root = output_root
                return json.dumps(WORKFLOWS.train(parsed), sort_keys=True)
            if command == "search":
                parsed.data_directory = self.directory
                return json.dumps(WORKFLOWS.search(parsed), sort_keys=True)
            raise AssertionError(f"unexpected Colab workflow command: {command}")

        namespace = {
            "hashlib": hashlib,
            "job_bundle": job_bundle,
            "dataset_manifest": self.manifest,
            "training_job": training_job,
            "training_data_directory": self.directory,
            "SOURCE_REVISION": source_revision,
            "Path": Path,
            "json": json,
            "run_quantlab_with_training_inputs": run_workflow,
            "uploaded_candidates": None,
        }

        with patch.object(
            WORKFLOWS, "_require_clean_source_revision", return_value=source_revision
        ):
            exec(compile(cell, "colab/00_setup.ipynb#hpo", "exec"), namespace)

        report_path = run_directory / "hyperparameter-search.json"
        report = json.loads(report_path.read_bytes())
        self.assertEqual(report["format"], "quantlab-hyperparameter-search-v2")
        self.assertEqual(report["job_id"], training_job["job_id"])
        self.assertEqual(report["seed"], training_job["seed"])
        self.assertEqual(report["verification_status"], "unverified")
        self.assertEqual(report["license_review"], json.loads(self.manifest)["license_review"])
        self.assertEqual(
            [trial["settings"] for trial in report["trials"]],
            [{"alpha": 0.1}, {"alpha": 1.0}],
        )

    def test_rejects_boolean_bar_columns(self):
        bars_path = self.directory / "bars.parquet"
        bars = pl.read_parquet(bars_path).with_columns(pl.lit(True).alias("open"))
        bars.write_parquet(bars_path)
        manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        with self.assertRaisesRegex(ValueError, "schema does not match"):
            run_training_job(_job(manifest), manifest, self.directory)

    def test_rejects_interior_symbol_history_gap_before_training(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        bars_path = self.directory / "bars.parquet"
        bars = pl.read_parquet(bars_path).filter(
            ~((pl.col("symbol") == "AAA") & (pl.col("session") == sessions[250]))
        )
        bars.write_parquet(bars_path)
        manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        with self.assertRaisesRegex(ValueError, "gapped AAA history"):
            run_training_job(_job(manifest), manifest, self.directory)

    def test_rejects_incomplete_validation_labels(self):
        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))[:337]
        bars_path = self.directory / "bars.parquet"
        bars = pl.read_parquet(bars_path).filter(
            (pl.col("symbol") != "AAA") | (pl.col("session") <= sessions[330])
        )
        bars.write_parquet(bars_path)
        eligibility_path = self.directory / "eligibility.parquet"
        eligibility = pl.read_parquet(eligibility_path).with_columns(
            pl.when(pl.col("session") > sessions[330])
            .then(pl.lit(["BBB"], dtype=pl.List(pl.String)))
            .otherwise(pl.col("symbols"))
            .alias("symbols")
        )
        eligibility.write_parquet(eligibility_path)
        manifest = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        with self.assertRaisesRegex(ValueError, "complete forward label"):
            run_training_job(_job(manifest), manifest, self.directory)

    def test_rejects_modified_dataset_rights_and_holdout_observations(self):
        job = _job(self.manifest)
        with self.assertRaisesRegex(ValueError, "does not match the training job"):
            run_training_job(job, self.manifest + b" ", self.directory)
        bars_path = self.directory / "bars.parquet"
        original = bars_path.read_bytes()
        bars_path.write_bytes(original + b"changed")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            run_training_job(job, self.manifest, self.directory)
        bars_path.write_bytes(original)

        denied = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
            provider_plan="eligible test plan",
            eligibility_source="point-in-time fixture membership",
            terms_url="https://app.tiingo.com/tos/",
            reviewed_on=date.today(),
            source_retention_allowed=True,
            derived_artifacts_allowed=False,
            cloud_processing_allowed=True,
            personal_research_allowed=True,
            local_visualization_allowed=True,
            redistribution_allowed=True,
        )
        with self.assertRaisesRegex(ValueError, "derived.artifact"):
            run_training_job(_job(denied), denied, self.directory)
        with self.assertRaisesRegex(ValueError, "derived.artifact"):
            run_walk_forward_comparison(_job(denied), denied, self.directory)

        cloud_denied = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
            provider_plan="eligible test plan",
            eligibility_source="point-in-time fixture membership",
            terms_url="https://app.tiingo.com/tos/",
            reviewed_on=date.today(),
            source_retention_allowed=True,
            derived_artifacts_allowed=True,
            cloud_processing_allowed=False,
            personal_research_allowed=True,
            local_visualization_allowed=True,
            redistribution_allowed=True,
        )
        with self.assertRaisesRegex(ValueError, "cloud-processing"):
            run_training_job(_job(cloud_denied), cloud_denied, self.directory)
        with self.assertRaisesRegex(ValueError, "cloud-processing"):
            run_hyperparameter_search(
                _job(cloud_denied), cloud_denied, self.directory, [{"alpha": 1.0}]
            )

        sessions = xnys_sessions(date(2022, 1, 3), date(2024, 12, 31))
        extra = tuple(
            replace(bar, provider="tiingo", license="licensed test fixture")
            for bar in synthetic_daily_bars(("SPY", "AAA", "BBB"), sessions[337:339], seed=13)
        )
        bars = pl.read_parquet(bars_path)
        pl.concat(
            [
                bars,
                pl.DataFrame(
                    [
                        {
                            name: value
                            for name, value in asdict(bar).items()
                            if name not in {"corporate_action_events", "retrieved_at"}
                        }
                        for bar in extra
                    ]
                ),
            ]
        ).write_parquet(bars_path)
        eligibility_path = self.directory / "eligibility.parquet"
        eligibility = pl.read_parquet(eligibility_path)
        pl.concat(
            [
                eligibility,
                pl.DataFrame(
                    {"session": sessions[337:339], "symbols": [["AAA", "BBB"]] * 2},
                    schema={"session": pl.Date, "symbols": pl.List(pl.String)},
                ),
            ]
        ).write_parquet(eligibility_path)
        includes_holdout = make_training_dataset_manifest(
            self.directory,
            provider="tiingo",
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
        with self.assertRaisesRegex(ValueError, "final-holdout observations"):
            run_training_job(_job(includes_holdout), includes_holdout, self.directory)
        with self.assertRaisesRegex(ValueError, "final-holdout observations"):
            run_hyperparameter_search(
                _job(includes_holdout), includes_holdout, self.directory, [{"alpha": 1.0}]
            )


class ColabSyntheticBacktestNotebookTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_large_synthetic_cell_is_reproducible_and_keeps_execution_in_range(self):
        notebook = json.loads(Path("colab/00_setup.ipynb").read_text())
        cell = next(
            "".join(candidate["source"])
            for candidate in notebook["cells"]
            if candidate["cell_type"] == "code"
            and '"synthetic-backtest"' in "".join(candidate["source"])
        )
        ast.parse(cell)
        cell = cell.replace(
            "/content/QuantLab-synthetic-backtest-output",
            str(self.directory),
        )
        cell = cell.replace("import subprocess\n", "")
        revision = "c" * 40
        run_id = "20261023T010203Z-1234abcd"
        output_path = self.directory / f"synthetic-backtest-{revision}-{run_id}.json"
        captured = {}

        def run_verification_check(check_name, command, *, cwd=None):
            captured["check_name"] = check_name
            captured["command"] = command
            captured["cwd"] = cwd
            captured["check"] = True

        namespace = {
            "Path": Path,
            "DEST": Path("/content/QuantLab"),
            "uv": "uv",
            "SOURCE_REVISION": revision,
            "_VERIFICATION_RUN_ID": run_id,
            "run_verification_check": run_verification_check,
        }
        exec(compile(cell, "colab/00_setup.ipynb#synthetic-backtest", "exec"), namespace)

        command = captured["command"]
        self.assertEqual(
            command[:9],
            [
                "uv",
                "run",
                "--project",
                str(namespace["DEST"]),
                "--python",
                "3.12.10",
                "python",
                "scripts/colab_workflows.py",
                "synthetic-backtest",
            ],
        )
        parsed = WORKFLOWS._parser().parse_args(command[8:])
        self.assertEqual(parsed.source_revision, revision)
        self.assertEqual(parsed.output, output_path)
        self.assertIs(captured["check"], True)
        self.assertEqual(captured["cwd"], namespace["DEST"])
        self.assertEqual(captured["check_name"], "release-synthetic-historical-backtest")
        persistence_cell = next(
            "".join(candidate["source"])
            for candidate in notebook["cells"]
            if candidate.get("id") == "persist-synthetic-backtest-report"
        )
        ast.parse(persistence_cell)
        output_path.write_text("synthetic report")
        persisted = []

        def persist_artifact(source):
            path = Path(source)
            persisted.append(path)
            return Path("/persistent/artifacts") / path.name

        namespace.update(
            {
                "_VERIFICATION_RESULTS": {
                    revision: [
                        {
                            "check": "release-synthetic-historical-backtest",
                            "status": "pending",
                        }
                    ]
                },
                "persist_artifact": persist_artifact,
            }
        )
        exec(
            compile(
                persistence_cell,
                "colab/00_setup.ipynb#persist-synthetic-backtest-report",
                "exec",
            ),
            namespace,
        )
        self.assertEqual(persisted, [])
        namespace["_VERIFICATION_RESULTS"][revision][0]["status"] = "passed"
        exec(
            compile(
                persistence_cell,
                "colab/00_setup.ipynb#persist-synthetic-backtest-report",
                "exec",
            ),
            namespace,
        )
        self.assertEqual(persisted, [output_path])
        output_path.write_text("preserve existing report")
        captured.clear()
        with self.assertRaises(FileExistsError):
            exec(compile(cell, "colab/00_setup.ipynb#synthetic-backtest", "exec"), namespace)
        self.assertEqual(captured, {})


if __name__ == "__main__":
    unittest.main()
