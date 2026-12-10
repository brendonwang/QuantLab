import unittest
from datetime import date

from quantlab_core import FEATURE_COLUMNS, load_training_job_bundle, make_training_job_bundle
from quantlab_core.calendar import xnys_sessions
from quantlab_core.training_job import ALPACA_RETRIEVAL, SYNTHETIC_RETRIEVAL


def sample_job():
    purge = xnys_sessions(date(2024, 6, 28), date(2024, 8, 31))
    return {
        "format": "quantlab-training-job-v1",
        "job_id": "daily-ridge-001",
        "strategy": {"name": "momentum_baseline", "market_symbol": "SPY"},
        "features": list(FEATURE_COLUMNS),
        "target": {
            "name": "absolute_five_session_open_to_open_return",
            "horizon_sessions": 5,
            "entry": "next_open",
            "exit": "open_after_five_sessions",
        },
        "dataset": {
            "provider": "tiingo",
            "manifest_sha256": "a" * 64,
            "retrieval": (
                "Tiingo adjusted daily OHLCV from immutable Parquet inputs; "
                "no live retrieval or provider credential."
            ),
            "development_start": "2024-01-02",
            "development_end": "2024-12-31",
            "holdout_start": "2025-01-10",
            "holdout_end": "2025-06-30",
            "signal_cutoff_minutes_after_close": 0,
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


class TrainingJobBundleTests(unittest.TestCase):
    def test_round_trip_is_canonical(self):
        encoded = make_training_job_bundle(sample_job())
        self.assertEqual(load_training_job_bundle(encoded), sample_job())
        self.assertEqual(make_training_job_bundle(load_training_job_bundle(encoded)), encoded)

    def test_signal_cutoff_defaults_to_close_and_rejects_invalid_offsets(self):
        legacy = sample_job()
        del legacy["dataset"]["signal_cutoff_minutes_after_close"]
        encoded = make_training_job_bundle(legacy)
        self.assertEqual(
            load_training_job_bundle(encoded)["dataset"]["signal_cutoff_minutes_after_close"], 0
        )
        for value in (-1, 1441, True, 1.5):
            job = sample_job()
            job["dataset"]["signal_cutoff_minutes_after_close"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "signal cutoff"):
                make_training_job_bundle(job)
        synthetic = sample_job()
        synthetic["dataset"]["provider"] = "synthetic"
        synthetic["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
        synthetic["dataset"]["signal_cutoff_minutes_after_close"] = 1
        with self.assertRaisesRegex(ValueError, "synthetic training does not use"):
            make_training_job_bundle(synthetic)

    def test_legacy_output_contract_is_upgraded_to_feature_availability_v3(self):
        legacy = sample_job()
        legacy["output_schema"] = {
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
        job = load_training_job_bundle(make_training_job_bundle(legacy))
        self.assertEqual(job["output_schema"]["format"], "quantlab-training-result-v3")
        self.assertIn("feature_availability", job["output_schema"]["required"])
        self.assertIn("eligibility_availability", job["output_schema"]["required"])

    def test_synthetic_source_requires_its_exact_nonlicensed_description(self):
        job = sample_job()
        job["dataset"]["provider"] = "synthetic"
        job["dataset"]["retrieval"] = SYNTHETIC_RETRIEVAL
        encoded = make_training_job_bundle(job)
        self.assertEqual(load_training_job_bundle(encoded)["dataset"], job["dataset"])

        job["dataset"]["retrieval"] = "Generated market data licensed for Colab use."
        with self.assertRaisesRegex(ValueError, "retrieval method"):
            make_training_job_bundle(job)

    def test_alpaca_job_binds_supported_feed_and_all_adjustment(self):
        job = sample_job()
        job["dataset"].update(
            {
                "provider": "alpaca",
                "retrieval": ALPACA_RETRIEVAL,
                "market_data": {"feed": "iex", "adjustment": "all"},
            }
        )
        self.assertEqual(load_training_job_bundle(make_training_job_bundle(job)), job)

        for market_data in (
            {"feed": "not-a-feed", "adjustment": "all"},
            {"feed": "iex", "adjustment": "raw"},
        ):
            with self.subTest(market_data=market_data):
                invalid = {**job, "dataset": {**job["dataset"], "market_data": market_data}}
                with self.assertRaises(ValueError):
                    make_training_job_bundle(invalid)

    def test_rejects_unknown_sensitive_and_bar_fields(self):
        for key in ("api_key", "path", "bars"):
            with self.subTest(key=key):
                job = sample_job()
                job["dataset"][key] = "not-allowed"
                with self.assertRaises(ValueError):
                    make_training_job_bundle(job)

    def test_rejects_non_xnys_and_leakage_prone_gap(self):
        job = sample_job()
        job["split"]["train_end"] = "2024-07-04"
        with self.assertRaises(ValueError):
            make_training_job_bundle(job)
        job = sample_job()
        job["split"]["validation_start"] = xnys_sessions(date(2024, 6, 28), date(2024, 8, 31))[
            11
        ].isoformat()
        with self.assertRaises(ValueError):
            make_training_job_bundle(job)

    def test_rejects_non_integer_purge_session_count(self):
        job = sample_job()
        job["split"]["purge_sessions"] = 6.0
        with self.assertRaisesRegex(ValueError, "six XNYS sessions"):
            make_training_job_bundle(job)

    def test_rejects_validation_outside_development_and_holdout_overlap(self):
        job = sample_job()
        job["split"]["validation_end"] = "2025-01-10"
        with self.assertRaises(ValueError):
            make_training_job_bundle(job)

    def test_validation_label_must_finish_before_holdout(self):
        job = sample_job()
        job["split"]["validation_end"] = "2025-01-02"
        job["dataset"]["holdout_start"] = "2025-01-10"
        job["dataset"]["holdout_end"] = "2025-06-30"
        job["dataset"]["development_end"] = "2025-01-03"
        with self.assertRaisesRegex(ValueError, "untouched final holdout"):
            make_training_job_bundle(job)

    def test_rejects_model_settings_outside_shared_core_bounds(self):
        for model in (
            {"type": "ridge", "alpha": 0},
            {"type": "ridge", "alpha": 10**400},
            {"type": "lightgbm", "learning_rate": 0.1, "num_leaves": 256, "num_boost_round": 10},
            {"type": "lightgbm", "learning_rate": 0.1, "num_leaves": 15, "num_boost_round": 1001},
        ):
            with self.subTest(model=model):
                job = sample_job()
                job["model"] = model
                with self.assertRaises(ValueError):
                    make_training_job_bundle(job)

    def test_rejects_dates_outside_calendar_range(self):
        job = sample_job()
        job["dataset"]["holdout_end"] = "9999-12-31"
        with self.assertRaises(ValueError):
            make_training_job_bundle(job)

    def test_rejects_duplicate_json_fields(self):
        with self.assertRaises(ValueError):
            load_training_job_bundle(b'{"format":"x","format":"y"}')


if __name__ == "__main__":
    unittest.main()
