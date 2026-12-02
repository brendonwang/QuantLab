import hashlib
import importlib.util
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

RUNNER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_alpaca_fixture_vertical.py"
SPEC = importlib.util.spec_from_file_location("alpaca_fixture_vertical", RUNNER_PATH)
assert SPEC is not None and SPEC.loader is not None
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class AlpacaFixtureVerticalTests(unittest.TestCase):
    def test_static_export_build_configuration_embeds_source_revision_meta(self):
        config = (RUNNER_PATH.parents[1] / "apps/web/next.config.ts").read_text(
            encoding="utf-8"
        )
        layout = (RUNNER_PATH.parents[1] / "apps/web/app/layout.tsx").read_text(
            encoding="utf-8"
        )

        self.assertIn("QUANTLAB_SOURCE_REVISION", config)
        self.assertIn('"git",', config)
        self.assertIn('"rev-parse", "HEAD"', config)
        self.assertIn("NEXT_PUBLIC_QUANTLAB_SOURCE_SHA", config)
        self.assertIn("sourceRevision !== checkoutSourceRevision", config)
        self.assertIn('name="quantlab-source-revision"', layout)
        self.assertIn("NEXT_PUBLIC_QUANTLAB_SOURCE_SHA", layout)

    def test_fixture_runner_requires_clean_tracked_worktree(self):
        with patch.object(
            RUNNER.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=""),
        ) as run:
            RUNNER.require_clean_tracked_worktree()

        self.assertEqual(
            run.call_args.args[0],
            ["git", "status", "--porcelain", "--untracked-files=no"],
        )

        with patch.object(
            RUNNER.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=" M apps/api/app/main.py\n"),
        ):
            with self.assertRaisesRegex(RuntimeError, "clean tracked source checkout"):
                RUNNER.require_clean_tracked_worktree()

    def test_fixture_runner_binds_source_revision_to_full_checkout_head(self):
        source_sha = "a" * 40
        with patch.object(
            RUNNER.subprocess,
            "run",
            return_value=SimpleNamespace(stdout=f"{source_sha}\n"),
        ) as run:
            self.assertEqual(RUNNER.checked_out_source_sha(), source_sha)

        run.assert_called_once_with(
            ["git", "rev-parse", "HEAD"],
            cwd=RUNNER.ROOT,
            check=True,
            capture_output=True,
            text=True,
        )

        with patch.object(
            RUNNER.subprocess,
            "run",
            return_value=SimpleNamespace(stdout="a" * 39),
        ):
            with self.assertRaisesRegex(RuntimeError, "full Git SHA"):
                RUNNER.checked_out_source_sha()

    def test_fixture_runner_requires_static_export_bound_to_checkout_sha(self):
        source_sha = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            static_dir = root / "out"
            static_dir.mkdir()
            index = static_dir / "index.html"
            marker = static_dir / RUNNER.STATIC_SOURCE_REVISION_MARKER

            with self.assertRaisesRegex(RuntimeError, "index is missing"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

            index.write_text(
                '<html><head><meta name="quantlab-source-revision" '
                f'content="{source_sha}"></head></html>',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "marker is missing"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

            marker.write_text("A" * 40 + "\n", encoding="ascii")
            with self.assertRaisesRegex(RuntimeError, "does not match checkout HEAD"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

            marker.write_text("b" * 40 + "\n", encoding="ascii")
            with self.assertRaisesRegex(RuntimeError, "does not match checkout HEAD"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

            marker.write_text(source_sha + "\n", encoding="ascii")
            RUNNER.require_static_export_for_revision(static_dir, source_sha)

            index.write_text(
                '<html><head><meta name="quantlab-source-revision" content="'
                + "b" * 40
                + '"></head></html>',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "HTML source revision"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)
            index.write_text(
                '<html><head><meta name="quantlab-source-revision" '
                f'content="{source_sha}"></head></html>',
                encoding="utf-8",
            )

            marker.unlink()
            marker.symlink_to(root / "marker-target")
            (root / "marker-target").write_text(source_sha + "\n", encoding="ascii")
            with self.assertRaisesRegex(RuntimeError, "marker is missing or is a symlink"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

    def test_fixture_runner_rejects_symlinked_static_directory_or_index(self):
        source_sha = "a" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            static_target = root / "static-target"
            static_target.mkdir()
            static_dir = root / "out"
            static_dir.symlink_to(static_target, target_is_directory=True)
            with self.assertRaisesRegex(RuntimeError, "directory is missing or is a symlink"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

            static_dir.unlink()
            static_dir.mkdir()
            index_target = root / "index-target"
            index_target.write_text("<html></html>", encoding="utf-8")
            (static_dir / "index.html").symlink_to(index_target)
            (static_dir / RUNNER.STATIC_SOURCE_REVISION_MARKER).write_text(
                source_sha + "\n", encoding="ascii"
            )
            with self.assertRaisesRegex(RuntimeError, "index is missing or is a symlink"):
                RUNNER.require_static_export_for_revision(static_dir, source_sha)

    def test_fixture_provider_review_stays_exact_nonaffirmative_v1(self):
        review = RUNNER.NONAFFIRMATIVE_TEST_REVIEW
        v1_rights = {
            "local_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        }

        self.assertEqual(
            set(review),
            {
                "provider",
                "plan_tier",
                "feed",
                "terms_url",
                "reviewed_on",
                *v1_rights,
            },
        )
        self.assertTrue(all(type(review[field]) is bool for field in v1_rights))
        self.assertTrue(all(review[field] is False for field in v1_rights))
        self.assertTrue(
            {
                "rights_review_version",
                "personal_research_allowed",
                "local_visualization_allowed",
                "redistribution_allowed",
            }.isdisjoint(review)
        )

    def test_daily_table_expectations_cover_raw_and_adjusted_ohlcv(self):
        row = (
            date(2024, 1, 3),
            99.0,
            101.0,
            98.0,
            100.0,
            10.0,
            89.0,
            91.0,
            88.0,
            90.0,
            20.0,
        )

        rendered = RUNNER.expected_ui_daily_rows([row])

        self.assertEqual(
            RUNNER.DAILY_BAR_TABLE_CAPTION,
            "Persisted daily bars · raw and adjusted OHLCV · price currency unspecified · "
            "volume in shares",
        )
        self.assertEqual(
            rendered,
            [["2024-01-03", "99", "101", "98", "100", "10", "89", "91", "88", "90", "20"]],
        )
        self.assertEqual(len(rendered[0]), 11)

    def test_fixture_capital_gains_distribution_persists_gross_cash_and_provenance(self):
        import polars as pl
        from quantlab_core import AlpacaMarketDataProvider, ParquetMarketDataStore, ingest_daily

        responses = RUNNER.provider_fixtures()
        dividend = responses[4].payload["corporate_actions"]["cash_dividends"][0]
        distribution = responses[5].payload["corporate_actions"]["capital_gains_distributions"][0]
        self.assertEqual(dividend["rate"], 0.1)
        self.assertEqual(distribution["currency"], "USD")

        with tempfile.TemporaryDirectory() as data_dir:
            database = Path(data_dir) / "market.duckdb"
            with ParquetMarketDataStore(database) as store:
                with patch("quantlab_core.market_data.urlopen", side_effect=responses) as mocked:
                    bars = ingest_daily(
                        AlpacaMarketDataProvider("fixture-only-api-key", "fixture-only-secret"),
                        store, "SPY", RUNNER.START, RUNNER.END,
                        rights_review_json=RUNNER.NONAFFIRMATIVE_TEST_REVIEW_JSON,
                    )
                self.assertEqual(mocked.call_count, 6)
                persisted = store.get_daily("SPY", RUNNER.START, RUNNER.END)
            self.assertEqual(bars, persisted)
            self.assertEqual(persisted[0].dividend_cash, 0.3)
            self.assertAlmostEqual(persisted[0].dividend_cash - dividend["rate"], 0.2)
            self.assertTrue(all(bar.corporate_actions_status == "snapshot" for bar in persisted))
            self.assertTrue(all(
                bar.rights_review_json == RUNNER.NONAFFIRMATIVE_TEST_REVIEW_JSON
                for bar in persisted
            ))

            event = next(
                event for event in persisted[0].corporate_action_events
                if event.action_type == "capital_gains_distributions"
            )
            expected_event = {
                "event_id": distribution["id"],
                "action_type": "capital_gains_distributions",
                "process_date": distribution["process_date"],
                "effective_date": RUNNER.SESSION.isoformat(),
                "record_sha256": hashlib.sha256(json.dumps(
                    distribution, sort_keys=True, separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")).hexdigest(),
            }
            self.assertEqual(
                (event.event_id, event.process_date.isoformat(), event.effective_date.isoformat(),
                 event.record_sha256),
                (expected_event["event_id"], expected_event["process_date"],
                 expected_event["effective_date"], expected_event["record_sha256"]),
            )
            parquet = pl.read_parquet(database.with_suffix(".parquet")).sort("session")
            self.assertEqual(parquet.get_column("dividend_cash").to_list(), [0.3, 0.0])
            self.assertEqual(parquet.get_column("corporate_actions_status").to_list(),
                             ["snapshot", "snapshot"])
            self.assertIn(expected_event, json.loads(parquet[0, "corporate_action_events"]))

    def test_daily_table_expectations_show_missing_adjusted_ohlcv(self):
        rendered = RUNNER.expected_ui_daily_rows(
            [(date(2024, 1, 3), 99, 101, 98, 100, 10, None, None, None, None, None)]
        )

        self.assertEqual(rendered[0][6:], ["—"] * 5)

    def test_browser_runner_supports_colab_linux_and_macos_arm64(self):
        RUNNER.require_supported_browser_platform("Linux", "x86_64")
        RUNNER.require_supported_browser_platform("Darwin", "arm64")

    def test_browser_runner_rejects_unsupported_platforms(self):
        for system, machine in (("Windows", "AMD64"), ("Darwin", "x86_64")):
            with self.subTest(system=system, machine=machine):
                with self.assertRaisesRegex(SystemExit, "Colab/Linux or macOS ARM64"):
                    RUNNER.require_supported_browser_platform(system, machine)

    def test_synthetic_demo_search_select_and_retrieve_matches_persisted_responses(self):
        source = RUNNER_PATH.read_text(encoding="utf-8")
        flow = source.split("as stored_search_response:", 1)[1].split(
            'observations["synthetic_demo_api_status"]', 1
        )[0]

        self.assertIn('== "/api/market-data/search"', source)
        for expected in (
            'name="Search locally stored"',
            'section.get_by_role("status")',
            'has_text="1 locally stored symbol matched."',
            'name="Use SPY as instrument symbol"',
            'name="Retrieve history"',
            'ui_bars_response.value.json() != api_bars',
            'ui_quality_response.value.json() != quality',
            'expected_ui_daily_rows(bar_rows(persisted))',
            'requested range: {fingerprint}',
        ):
            self.assertIn(expected, flow)

        search_position = flow.index('name="Search locally stored"')
        status_position = flow.index('has_text="1 locally stored symbol matched."')
        select_position = flow.index('name="Use SPY as instrument symbol"')
        retrieve_position = flow.index('name="Retrieve history"')
        compare_position = flow.index('ui_bars_response.value.json() != api_bars')
        self.assertLess(search_position, select_position)
        self.assertLess(search_position, status_position)
        self.assertLess(status_position, select_position)
        self.assertLess(select_position, retrieve_position)
        self.assertLess(retrieve_position, compare_position)

    def test_quality_report_expects_a_complete_verified_synthetic_interval(self):
        fingerprint = "a" * 64
        quality = {
            "symbol": "SPY",
            "start": RUNNER.START.isoformat(),
            "end": RUNNER.END.isoformat(),
            "valid": True,
            "expected_sessions": 3,
            "observed_sessions": 3,
            "missing_sessions": [],
            "duplicate_sessions": [],
            "unexpected_sessions": [],
            "corporate_actions_status_counts": {
                "unknown": 0,
                "snapshot": 0,
                "verified": 3,
            },
            "snapshot_sha256": fingerprint,
        }

        self.assertEqual(
            RUNNER.assert_synthetic_quality_report(quality, fingerprint), fingerprint
        )

    def test_synthetic_quality_report_names_each_mismatched_field(self):
        quality = {
            "symbol": "QQQ",
            "start": RUNNER.END.isoformat(),
            "end": RUNNER.START.isoformat(),
            "valid": False,
            "expected_sessions": 3,
            "observed_sessions": 2,
            "missing_sessions": [RUNNER.START.isoformat()],
            "duplicate_sessions": [],
            "unexpected_sessions": [],
            "corporate_actions_status_counts": {
                "unknown": 1,
                "snapshot": 0,
                "verified": 1,
            },
            "snapshot_sha256": "b" * 64,
        }

        with self.assertRaises(AssertionError) as raised:
            RUNNER.assert_synthetic_quality_report(quality, "a" * 64)

        message = str(raised.exception)
        self.assertIn("'valid'", message)
        self.assertIn("'symbol'", message)
        self.assertIn("'start'", message)
        self.assertIn("'end'", message)
        self.assertIn("'corporate_actions_status_counts'", message)
        self.assertIn("'snapshot_sha256'", message)

    def test_invalid_action_fixtures_reject_without_partial_snapshot_writes(self):
        from quantlab_core import DailyOHLCV, ParquetMarketDataStore

        expected_scenarios = (
            "unsupported_dated_cash_merger",
            "unsupported_undated_cash_merger",
            "undatable",
            "non_usd",
            "capital-gains-non-usd",
            "capital-gains-missing-rates",
            "capital-gains-negative-rate",
            "unit_split",
            "duplicate",
            "revised",
            "session_mismatch",
        )
        with tempfile.TemporaryDirectory() as data_dir:
            database = Path(data_dir) / "market.duckdb"
            with ParquetMarketDataStore(database) as store:
                store.put([DailyOHLCV(
                    "SPY", RUNNER.START, 99, 101, 98, 100, 10, "fixture", "generated"
                )])

            self.assertEqual(
                RUNNER.assert_action_rejections_preserve_snapshot(database),
                expected_scenarios,
            )

    def test_browser_fixture_runner_checks_database_execution_state(self):
        source = RUNNER_PATH.read_text(encoding="utf-8")

        self.assertIn("def assert_no_order_or_portfolio_target_rows", source)
        self.assertIn("api.MarketDataIngestionJob", source)
        self.assertIn("api.BrokerOrderIntent", source)
        self.assertIn("api.SupervisedPaperTargetSnapshot", source)
        self.assertIn("assert_no_order_or_portfolio_target_rows(api, database_key)", source)

    def test_database_guard_rejects_ingestion_job_with_nonfirst_id(self):
        with patch.dict("os.environ", {"QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "1"}):
            import app.main as api

        engine = api.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        api.Base.metadata.create_all(engine, tables=[
            api.MarketDataIngestionJob.__table__,
            api.BrokerOrderIntent.__table__,
            api.SupervisedPaperTargetSnapshot.__table__,
        ])
        with patch.dict(api._engines, {"fixture": engine}):
            RUNNER.assert_no_order_or_portfolio_target_rows(api, "fixture")
            with api.Session(engine) as session:
                session.add(api.MarketDataIngestionJob(
                    id=7, status="queued", symbol="SPY", start=RUNNER.START, end=RUNNER.END,
                    created_at=datetime.now(timezone.utc),
                ))
                session.commit()
            with self.assertRaisesRegex(AssertionError, "market-data ingestion job"):
                RUNNER.assert_no_order_or_portfolio_target_rows(api, "fixture")


if __name__ == "__main__":
    unittest.main()
