import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

from quantlab_core import (
    FEATURE_COLUMNS,
    BacktestArtifactStore,
    BacktestPerformance,
    CorporateActionEvent,
    DailyBacktestSnapshot,
    DailyOHLCV,
    EquityPoint,
    HistoricalBacktestResult,
    OptimizerDiagnostics,
    PerformanceMetrics,
    PortfolioLedger,
    RebalanceEvent,
    SimulatedOrderFill,
    SymbolSignal,
    analyze_backtest,
    default_etf_universe_snapshot,
    input_bars_sha256,
    is_verified_synthetic_bar,
    verifiable_synthetic_daily_bars,
)
from quantlab_core.backtest_store import _bar_data

_AUTO_RIGHTS_REVIEW = object()


def review_json_v2(provider="Tiingo", **overrides):
    review = {
        "rights_review_version": 2,
        "provider": provider,
        "plan_tier": "Test-only fixture",
        "terms_url": {
            "Tiingo": "https://www.tiingo.com/terms",
            "Alpaca": "https://alpaca.markets/terms",
        }.get(provider, "https://example.invalid/terms"),
        "reviewed_on": "2024-01-02",
        "local_retention_allowed": True,
        "derived_artifacts_allowed": True,
        "cloud_processing_allowed": True,
        "personal_research_allowed": True,
        "local_visualization_allowed": True,
        "redistribution_allowed": False,
    }
    if provider == "Alpaca":
        review["feed"] = "iex"
    review.update(overrides)
    return json.dumps(review, sort_keys=True, separators=(",", ":"))


def bar(
    close=1234.5,
    provider="Tiingo",
    license="internal",
    symbol="SPY",
    session=date(2024, 4, 1),
    data_origin="unspecified",
    corporate_actions_status="unknown",
    corporate_action_events=(),
    rights_review_json=_AUTO_RIGHTS_REVIEW,
):
    if rights_review_json is _AUTO_RIGHTS_REVIEW:
        rights_review_json = review_json_v2(provider)
    return DailyOHLCV(
        symbol,
        session,
        100,
        close,
        99,
        close,
        100,
        adjusted_open=close,
        adjusted_high=close + 1,
        adjusted_low=close - 1,
        adjusted_close=close,
        provider=provider,
        license=license,
        data_origin=data_origin,
        corporate_actions_status=corporate_actions_status,
        corporate_action_events=corporate_action_events,
        rights_review_json=rights_review_json,
    )


def result(equity=1000, events=()):
    return HistoricalBacktestResult(
        (DailyBacktestSnapshot(date(2024, 4, 1), equity, equity, {}),),
        PortfolioLedger(equity),
        tuple(events),
    )


def performance(total_return=0, equity=1000):
    report = analyze_backtest(result(equity), [bar()])
    if total_return == 0:
        return report
    return BacktestPerformance(
        PerformanceMetrics(total_return, None, None, None, 0),
        report.benchmark,
        report.benchmark_equity,
        report.benchmark_relative_return,
        report.tracking_error,
        report.information_ratio,
    )


def event(session):
    execution = date(2024, 4, session.day + 1)
    return RebalanceEvent(session, execution, (), {}, 1)


PARAMETERS = {
    "initial_cash": 1000,
    "participation_rate": 0.01,
    "commission_bps": 0,
    "slippage_bps": 0,
}
REVISION = "a" * 40


class BacktestArtifactStoreTests(unittest.TestCase):
    def test_data_availability_statuses_are_persisted_and_canonical(self):
        declarations = (
            {
                "status": "observed_receipt",
                "basis": "provider receipt lineage",
                "signal_cutoff": "2024-04-01T16:00:00-04:00",
                "receipt_lineage_sha256": "a" * 64,
            },
            {
                "status": "reconstructed_assumption",
                "basis": "signal close policy",
                "signal_cutoff": "16:00 America/New_York",
                "assumption": "bars were available at each signal close",
            },
            {"status": "unknown", "basis": "provider publication unverified"},
            {"status": "synthetic_only_not_market_evidence", "basis": "generated fixture"},
        )
        for declaration in declarations:
            with (
                self.subTest(status=declaration["status"]),
                tempfile.TemporaryDirectory() as temporary,
            ):
                store = BacktestArtifactStore(temporary)
                run_id = store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[bar()],
                    data_availability=dict(reversed(list(declaration.items()))),
                )
                path = Path(temporary) / f"{run_id}.json"
                artifact_bytes = path.read_bytes()
                self.assertEqual(
                    artifact_bytes,
                    json.dumps(
                        json.loads(artifact_bytes),
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=True,
                        allow_nan=False,
                    ).encode(),
                )
                self.assertEqual(
                    store.read(run_id)["manifest"]["data_availability"], declaration
                )

    def test_data_availability_rejects_malformed_and_contradictory_values(self):
        invalid = (
            {"status": "unknown", "basis": "x", "extra": True},
            {"status": "not_a_status", "basis": "x"},
            {"status": "unknown", "basis": "token=hidden"},
            {
                "status": "observed_receipt",
                "basis": "x",
                "receipt_lineage_sha256": "A" * 64,
            },
            {
                "status": "observed_receipt",
                "basis": "x",
                "receipt_lineage_sha256": "a" * 64,
            },
            {
                "status": "reconstructed_assumption",
                "basis": "x",
                "assumption": "claimed",
            },
            {
                "status": "observed_receipt",
                "basis": "x",
                "assumption": "claimed",
                "receipt_lineage_sha256": "a" * 64,
            },
            {
                "status": "reconstructed_assumption",
                "basis": "x",
                "receipt_lineage_sha256": "a" * 64,
                "assumption": "claimed",
            },
            {"status": "unknown", "basis": "x", "assumption": "claimed"},
            {
                "status": "observed_receipt",
                "basis": "x",
                "receipt_lineage_sha256": "a" * 63,
            },
            {
                "status": "observed_receipt",
                "basis": "x",
                "receipt_lineage_sha256": "a" * 64,
                "signal_cutoff": "2024-04-01T16:00:00",
            },
            {
                "status": "unknown",
                "basis": "x",
                "signal_cutoff": "16:00 America/Chicago",
            },
            {
                "status": "reconstructed_assumption",
                "basis": "x",
                "assumption": "a" * 257,
            },
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            for declaration in invalid:
                with self.subTest(declaration=declaration), self.assertRaisesRegex(
                    ValueError, "data_availability"
                ):
                    store.write(
                        result(),
                        performance(),
                        code_revision=REVISION,
                        parameters=PARAMETERS,
                        events=(),
                        bars=[bar()],
                        data_availability=declaration,
                    )

    def test_older_artifact_without_data_availability_remains_readable(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar()],
            )
            artifact = store.read(run_id)
            self.assertNotIn("data_availability", artifact["manifest"])

    def test_on_run_id_runs_before_artifact_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            observed = []

            def before_write(run_id):
                observed.append(run_id)
                self.assertFalse((Path(temporary) / f"{run_id}.json").exists())

            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar()],
                on_run_id=before_write,
            )

            self.assertEqual(observed, [run_id])
            self.assertTrue((Path(temporary) / f"{run_id}.json").exists())

    def test_corporate_action_events_change_fingerprint_deterministically(self):
        actions = (
            CorporateActionEvent(
                "00000000-0000-0000-0000-000000000002",
                "forward_splits",
                date(2024, 3, 29),
                date(2024, 4, 1),
                "b" * 64,
            ),
            CorporateActionEvent(
                "00000000-0000-0000-0000-000000000001",
                "cash_dividends",
                date(2024, 3, 29),
                date(2024, 4, 1),
                "a" * 64,
            ),
        )
        first = bar(corporate_action_events=actions)
        reordered = bar(corporate_action_events=tuple(reversed(actions)))
        self.assertEqual(first.corporate_action_events, reordered.corporate_action_events)
        self.assertEqual(input_bars_sha256([first]), input_bars_sha256([reordered]))
        self.assertNotEqual(input_bars_sha256([first]), input_bars_sha256([bar()]))

    def test_retrieval_metadata_does_not_change_input_fingerprint(self):
        first = bar()
        refreshed = replace(first, retrieved_at=datetime(2024, 4, 1, 23, tzinfo=timezone.utc))
        self.assertEqual(input_bars_sha256([first]), input_bars_sha256([refreshed]))
        self.assertNotIn("retrieved_at", _bar_data(refreshed))

    def test_read_and_idempotent_write_reject_symlinked_artifact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = BacktestArtifactStore(root / "store")
            kwargs = dict(
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar()],
            )
            run_id = store.write(result(), performance(), **kwargs)
            path = root / "store" / f"{run_id}.json"
            target = root / "outside.json"
            target.write_bytes(path.read_bytes())
            path.unlink()
            os.symlink(target, path)
            with self.assertRaises(OSError):
                store.read(run_id)
            with self.assertRaises(OSError):
                store.write(result(), performance(), **kwargs)

    def test_read_rejects_tampered_result_or_performance(self):
        for field in ("result", "performance"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                store = BacktestArtifactStore(temporary)
                run_id = store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[bar()],
                )
                path = Path(temporary) / f"{run_id}.json"
                artifact = json.loads(path.read_text())
                artifact[field]["tampered"] = True
                path.write_text(json.dumps(artifact))
                with self.assertRaisesRegex(ValueError, "result and performance"):
                    store.read(run_id)

    def test_legacy_artifact_without_payload_digest_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar()],
            )
            path = Path(temporary) / f"{run_id}.json"
            artifact = json.loads(path.read_text())
            del artifact["manifest"]["result_payload_sha256"]
            legacy_run_id = hashlib.sha256(
                json.dumps(
                    artifact["manifest"],
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode()
            ).hexdigest()
            artifact["run_id"] = legacy_run_id
            path.unlink()
            (Path(temporary) / f"{legacy_run_id}.json").write_text(json.dumps(artifact))
            with self.assertRaisesRegex(ValueError, "missing its result payload digest"):
                store.read(legacy_run_id)

    def test_relative_performance_metrics_are_persisted(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            report = performance()
            run_id = store.write(
                result(),
                report,
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar()],
            )
            persisted = store.read(run_id)["performance"]
            self.assertEqual(
                persisted["benchmark_relative_return"], report.benchmark_relative_return
            )
            self.assertIsNone(persisted["tracking_error"])
            self.assertIsNone(persisted["information_ratio"])

    def test_unsupported_provider_label_is_rejected_before_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(Path(temporary) / "store")
            callback_ids = []
            with self.assertRaisesRegex(ValueError, "does not affirm"):
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[bar(provider="MonkeyData", data_origin="operator_csv")],
                    on_run_id=callback_ids.append,
                )
            self.assertFalse(store.root.exists())
            self.assertEqual(callback_ids, [])

    def test_tiingo_license_provenance_is_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            tiingo_bar = bar(
                provider="Tiingo",
                license="Tiingo EOD API — personal/internal use only",
                data_origin="provider_api",
            )
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[tiingo_bar],
            )
            manifest = json.loads((Path(temporary) / f"{run_id}.json").read_text())["manifest"]
            self.assertEqual(manifest["provider_labels"], ["Tiingo"])
            self.assertEqual(manifest["data_origins"], ["provider_api"])
            self.assertEqual(
                manifest["license_labels"],
                ["Tiingo EOD API — personal/internal use only"],
            )

    def test_alpaca_license_provenance_is_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            license_label = (
                "Alpaca historical bars feed=otc; adjustment=all; rights unverified"
            )
            review = review_json_v2(provider="Alpaca", feed="otc")
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[
                    bar(
                        provider="Alpaca",
                        license=license_label,
                        data_origin="provider_api",
                        rights_review_json=review,
                    )
                ],
            )
            manifest = json.loads((Path(temporary) / f"{run_id}.json").read_text())["manifest"]
            self.assertEqual(manifest["license_labels"], [license_label])

    def test_alpaca_review_feed_must_match_bar_provenance_before_write(self):
        review = review_json_v2(provider="Alpaca", feed="iex")
        input_bar = bar(
            provider="Alpaca",
            license="Alpaca historical bars feed=otc; adjustment=all; rights unverified",
            data_origin="provider_api",
            rights_review_json=review,
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(Path(temporary) / "store")
            callback_ids = []
            with self.assertRaisesRegex(ValueError, "does not affirm"):
                store.write(
                    result(),
                    analyze_backtest(result(), [input_bar]),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[input_bar],
                    on_run_id=callback_ids.append,
                )
            self.assertFalse(store.root.exists())
            self.assertEqual(callback_ids, [])

    def test_license_labels_reject_camel_case_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            for license_label in (
                "apiKey=hidden",
                "dbPassword=hidden",
                "APIKey=hidden",
                "APIKEY=hidden",
                "DBPASSWORD=hidden",
            ):
                with self.subTest(license_label=license_label):
                    with self.assertRaisesRegex(ValueError, "credential-like"):
                        store.write(
                            result(),
                            performance(),
                            code_revision=REVISION,
                            parameters=PARAMETERS,
                            events=(),
                            bars=[bar(license=license_label)],
                        )

    def test_license_label_limit_is_80_characters(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            kwargs = dict(
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
            )
            license_label = "x" * 80
            run_id = store.write(
                result(), performance(), bars=[bar(license=license_label)], **kwargs
            )
            self.assertEqual(
                store.read(run_id)["manifest"]["license_labels"], [license_label]
            )
            with self.assertRaisesRegex(ValueError, "safe label"):
                store.write(
                    result(), performance(), bars=[bar(license=license_label + "x")], **kwargs
                )

    def test_data_origin_changes_input_fingerprint_and_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            common = {
                "result": result(),
                "performance": performance(),
                "code_revision": REVISION,
                "parameters": PARAMETERS,
                "events": (),
            }
            unspecified_id = store.write(bars=[bar()], **common)
            api_id = store.write(bars=[bar(data_origin="provider_api")], **common)
            snapshot_id = store.write(
                bars=[bar(corporate_actions_status="snapshot")], **common
            )
            unspecified = store.read(unspecified_id)["manifest"]
            api = store.read(api_id)["manifest"]
            snapshot = store.read(snapshot_id)["manifest"]
            self.assertEqual(unspecified["data_origins"], ["unspecified"])
            self.assertEqual(api["data_origins"], ["provider_api"])
            self.assertNotEqual(unspecified["input_bars_sha256"], api["input_bars_sha256"])
            self.assertEqual(snapshot["corporate_actions_statuses"], ["snapshot"])
            self.assertNotEqual(unspecified["input_bars_sha256"], snapshot["input_bars_sha256"])

    def test_manifest_records_deduplicated_unverified_operator_attestations(self):
        first_review = review_json_v2(
            plan_tier="Team", provider="Tiingo", reviewed_on="2026-10-17"
        )
        second_review = review_json_v2(
            plan_tier="Team", provider="Tiingo", reviewed_on="2026-10-18"
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            base = bar(provider="Tiingo", license="reviewed")
            reviewed = DailyOHLCV(
                base.symbol,
                base.session,
                base.open,
                base.high,
                base.low,
                base.close,
                base.volume,
                base.provider,
                base.license,
                base.adjusted_open,
                base.adjusted_high,
                base.adjusted_low,
                base.adjusted_close,
                base.adjusted_volume,
                base.dividend_cash,
                base.split_factor,
                first_review,
            )
            duplicate = DailyOHLCV(
                "QQQ",
                reviewed.session,
                reviewed.open,
                reviewed.high,
                reviewed.low,
                reviewed.close,
                reviewed.volume,
                reviewed.provider,
                reviewed.license,
                rights_review_json=first_review,
            )
            first_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[reviewed, duplicate],
            )
            first = store.read(first_id)["manifest"]
            self.assertEqual(
                first["operator_rights_attestations"],
                [{"status": "unverified", "review": json.loads(first_review)}],
            )

            changed = DailyOHLCV(
                reviewed.symbol,
                reviewed.session,
                reviewed.open,
                reviewed.high,
                reviewed.low,
                reviewed.close,
                reviewed.volume,
                reviewed.provider,
                reviewed.license,
                reviewed.adjusted_open,
                reviewed.adjusted_high,
                reviewed.adjusted_low,
                reviewed.adjusted_close,
                reviewed.adjusted_volume,
                reviewed.dividend_cash,
                reviewed.split_factor,
                second_review,
            )
            second_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[changed, duplicate],
            )
            second = store.read(second_id)["manifest"]
            self.assertNotEqual(first["input_bars_sha256"], second["input_bars_sha256"])
            self.assertNotEqual(first_id, second_id)

    def test_refuses_to_retain_backtest_when_rights_review_denies_derived_artifacts(self):
        review = json.dumps(
            {"provider": "Alpaca", "derived_artifacts_allowed": False},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(Path(temporary) / "store")
            with self.assertRaisesRegex(ValueError, "disallows retained derived artifacts"):
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[bar(provider="Alpaca", rights_review_json=review)],
                )
            self.assertFalse(store.root.exists())

    def test_requires_v2_action_rights_before_retaining_non_synthetic_bars(self):
        legacy_review = json.dumps(
            {
                "provider": "Tiingo",
                "plan_tier": "Professional",
                "terms_url": "https://app.tiingo.com/tos/",
                "reviewed_on": "2026-10-17",
                "local_retention_allowed": True,
                "derived_artifacts_allowed": True,
                "cloud_processing_allowed": True,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        missing_alpaca_feed = json.loads(review_json_v2(provider="Alpaca"))
        del missing_alpaca_feed["feed"]
        missing_alpaca_feed_json = json.dumps(
            missing_alpaca_feed, sort_keys=True, separators=(",", ":")
        )
        extra_field_review = json.loads(review_json_v2(provider="Tiingo"))
        extra_field_review["operator_note"] = "reviewed"
        extra_field_review_json = json.dumps(
            extra_field_review, sort_keys=True, separators=(",", ":")
        )
        strict_bool_fields = (
            "local_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
            "personal_research_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        )
        denied_reviews = (
            ("Tiingo", None),
            ("", review_json_v2(provider="")),
            ("Tiingo", legacy_review),
            (
                "Tiingo",
                review_json_v2(provider="Tiingo", rights_review_version=True),
            ),
            ("Tiingo", review_json_v2(provider="OtherProvider")),
            ("OtherProvider", review_json_v2(provider="OtherProvider")),
            ("Tiingo", extra_field_review_json),
            (
                "Tiingo",
                review_json_v2(provider="Tiingo", terms_url="https://example.com/terms"),
            ),
            (
                "Alpaca",
                review_json_v2(provider="Alpaca", terms_url="https://tiingo.com/terms"),
            ),
            ("Tiingo", review_json_v2(provider="Tiingo", plan_tier="Starter plan")),
            ("Tiingo", review_json_v2(provider="Tiingo", plan_tier="free trial")),
            (
                "Tiingo",
                review_json_v2(provider="Tiingo", local_retention_allowed=False),
            ),
            (
                "Tiingo",
                review_json_v2(provider="Tiingo", personal_research_allowed=False),
            ),
            (
                "Tiingo",
                review_json_v2(provider="Tiingo", derived_artifacts_allowed=False),
            ),
            (
                "Tiingo",
                review_json_v2(provider="Tiingo", local_visualization_allowed=False),
            ),
            ("Alpaca", review_json_v2(provider="Alpaca", feed="invalid")),
            ("Alpaca", review_json_v2(provider="Alpaca", feed="overnight")),
            ("Alpaca", missing_alpaca_feed_json),
            ("Tiingo", review_json_v2(provider="Tiingo", feed="iex")),
            ("Tiingo", "null"),
            ("Tiingo", "{"),
        ) + tuple(
            ("Tiingo", review_json_v2(provider="Tiingo", **{field: 1}))
            for field in strict_bool_fields
        ) + (
            ("Alpaca", review_json_v2(provider="Alpaca", feed=["iex"])),
            ("Alpaca", review_json_v2(provider="Alpaca", feed={"name": "iex"})),
        )
        for provider, review_json in denied_reviews:
            with (
                self.subTest(
                    provider=provider,
                    review_json=review_json,
                ),
                tempfile.TemporaryDirectory() as temporary,
            ):
                store = BacktestArtifactStore(Path(temporary) / "store")
                license_label = "internal"
                if (
                    provider == "Alpaca"
                    and isinstance(review_json, str)
                    and review_json not in ("null", "{")
                ):
                    review_fields = json.loads(review_json)
                    feed = review_fields.get("feed") if isinstance(review_fields, dict) else None
                    if isinstance(feed, str) and feed in {"iex", "otc", "sip", "boats"}:
                        license_label = (
                            f"Alpaca historical bars feed={feed}; adjustment=all; rights unverified"
                        )
                input_bar = bar(
                    provider=provider or "Tiingo",
                    license=license_label,
                    data_origin="operator_csv",
                    rights_review_json=(
                        None if review_json in ("null", "{") else review_json
                    ),
                )
                callback_ids = []

                if review_json in ("null", "{"):
                    object.__setattr__(input_bar, "rights_review_json", review_json)

                with self.assertRaises(ValueError):
                    store.write(
                        result(),
                        performance(),
                        code_revision=REVISION,
                        parameters=PARAMETERS,
                        events=(),
                        bars=[input_bar],
                        on_run_id=callback_ids.append,
                    )

                self.assertFalse(store.root.exists())
                self.assertEqual(callback_ids, [])

    def test_local_backtest_does_not_require_redistribution_rights(self):
        review = review_json_v2(provider="Tiingo", redistribution_allowed=False)
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(Path(temporary) / "store")
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar(provider="Tiingo", rights_review_json=review)],
            )
            self.assertTrue((store.root / f"{run_id}.json").is_file())

    def test_synthetic_provider_label_does_not_exempt_operator_csv_from_rights_review(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(Path(temporary) / "store")
            with self.assertRaisesRegex(ValueError, "does not affirm"):
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[
                        bar(
                            provider="synthetic",
                            data_origin="operator_csv",
                            rights_review_json=None,
                        )
                    ],
                )
            self.assertFalse(store.root.exists())

    def test_generated_synthetic_bars_remain_rights_free(self):
        synthetic_bar = verifiable_synthetic_daily_bars(
            ("SPY",), (date(2024, 4, 1),), seed=17
        )[0]
        synthetic_performance = analyze_backtest(result(), [synthetic_bar])
        self.assertTrue(is_verified_synthetic_bar(synthetic_bar))
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(Path(temporary) / "store")
            run_id = store.write(
                result(),
                synthetic_performance,
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[synthetic_bar],
            )
            self.assertTrue((store.root / f"{run_id}.json").is_file())

    def test_synthetic_labels_without_valid_generator_provenance_fail_before_write(self):
        generated = verifiable_synthetic_daily_bars(
            ("SPY",), (date(2024, 4, 1),), seed=23
        )[0]
        changed_raw_value = replace(
            generated,
            high=generated.high + 1,
            close=generated.close + 1,
        )
        invalid_version = replace(
            generated,
            synthetic_provenance_json=json.dumps(
                {
                    "generator_id": "quantlab_core.verifiable_synthetic_daily_bars",
                    "generator_version": 2,
                    "seed": 23,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
        missing_provenance = replace(generated, synthetic_provenance_json=None)
        invalid_bars = (missing_provenance, changed_raw_value, invalid_version)
        for input_bar in invalid_bars:
            with self.subTest(input_bar=input_bar), tempfile.TemporaryDirectory() as temporary:
                store = BacktestArtifactStore(Path(temporary) / "store")
                callback_ids = []
                with self.assertRaisesRegex(
                    ValueError, "synthetic generated bar provenance is invalid"
                ):
                    store.write(
                        result(),
                        analyze_backtest(result(), [input_bar]),
                        code_revision=REVISION,
                        parameters=PARAMETERS,
                        events=(),
                        bars=[input_bar],
                        on_run_id=callback_ids.append,
                    )
                self.assertFalse(store.root.exists())
                self.assertEqual(callback_ids, [])

    def test_write_is_canonical_idempotent_and_never_persists_bars(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            bars = [bar()]
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=bars,
            )
            self.assertEqual(len(run_id), 64)
            self.assertEqual(
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters=dict(reversed(list(PARAMETERS.items()))),
                    events=(),
                    bars=reversed(bars),
                ),
                run_id,
            )
            path = Path(temporary) / f"{run_id}.json"
            artifact_text = path.read_text()
            self.assertNotIn("1234.5", artifact_text)
            self.assertEqual(json.loads(artifact_text)["manifest"]["provider_labels"], ["Tiingo"])
            self.assertEqual(json.loads(artifact_text)["manifest"]["license_labels"], ["internal"])
            self.assertEqual(store.read(run_id, bars=bars)["run_id"], run_id)
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                store.read(run_id, bars=[bar(close=1234.6)])

    def test_universe_snapshot_is_canonical_and_rejects_tampered_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            snapshot = default_etf_universe_snapshot()
            parameters = {**PARAMETERS, "universe_snapshot": snapshot}
            run_id = store.write(
                result(), performance(), code_revision=REVISION,
                parameters=parameters, events=(), bars=[bar()],
            )
            persisted = store.read(run_id)
            self.assertEqual(
                persisted["manifest"]["parameters"]["universe_snapshot"], snapshot
            )
            reordered = dict(reversed(list(snapshot.items())))
            reordered["instruments"] = [
                dict(reversed(list(item.items()))) for item in snapshot["instruments"]
            ]
            self.assertEqual(
                store.write(
                    result(), performance(), code_revision=REVISION,
                    parameters={**PARAMETERS, "universe_snapshot": reordered},
                    events=(), bars=[bar()],
                ),
                run_id,
            )
            for tampered in (
                {
                    **json.loads(json.dumps(snapshot)),
                    "instruments": [
                        {
                            **snapshot["instruments"][0],
                            "source_url": "https://example.invalid/changed",
                        },
                        *snapshot["instruments"][1:],
                    ],
                },
                {**snapshot, "version": True},
            ):
                with self.subTest(snapshot=tampered), self.assertRaisesRegex(
                    ValueError, "universe snapshot"
                ):
                    store.write(
                        result(), performance(), code_revision=REVISION,
                        parameters={**PARAMETERS, "universe_snapshot": tampered},
                        events=(), bars=[bar()],
                    )

    def test_fingerprint_omits_absent_synthetic_provenance_for_legacy_bars(self):
        ordinary_bar = bar()
        generated_bar = verifiable_synthetic_daily_bars(
            ("SPY",), (ordinary_bar.session,), seed=29
        )[0]
        self.assertNotIn("synthetic_provenance_json", _bar_data(ordinary_bar))
        self.assertEqual(
            _bar_data(generated_bar)["synthetic_provenance_json"],
            generated_bar.synthetic_provenance_json,
        )

    def test_conflicting_artifact_and_credential_metadata_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            kwargs = dict(
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
                bars=[bar()],
            )
            run_id = store.write(result(), performance(), **kwargs)
            changed_run_id = store.write(result(equity=900), performance(equity=900), **kwargs)
            self.assertNotEqual(changed_run_id, run_id)
            with self.assertRaisesRegex(ValueError, "exactly the T037"):
                store.write(
                    result(),
                    performance(),
                    **{**kwargs, "parameters": {**PARAMETERS, "note": "secret value"}},
                )
            with self.assertRaisesRegex(ValueError, "full SHA-1"):
                store.write(result(), performance(), **{**kwargs, "code_revision": "abc1234"})
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                store.read("../" + run_id)

    def test_registered_model_provenance_is_validated_and_persisted(self):
        dataset_manifest = {
            "format": "quantlab-training-dataset-v2",
            "provider": "tiingo",
            "eligibility_source": "fixture",
            "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
            "license_review": {
                "rights_review_version": 2,
                "provider_plan": "retention-permitted plan",
                "terms_url": "https://www.tiingo.com/terms",
                "reviewed_on": "2024-01-02",
                "source_retention_allowed": True,
                "derived_artifacts_allowed": True,
                "cloud_processing_allowed": False,
                "personal_research_allowed": True,
                "local_visualization_allowed": True,
                "redistribution_allowed": False,
            },
        }
        dataset_manifest_sha256 = hashlib.sha256(
            (json.dumps(dataset_manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        ).hexdigest()
        model_parameters = {
            "prediction_model": "registered",
            "model_artifact_id": "b" * 64,
            "model_target": "absolute_five_session_open_to_open_return",
            "model_type": "ridge",
            "model_bundle_version": "1",
            "model_feature_columns": list(FEATURE_COLUMNS),
            "model_registry_version": 1,
            "model_provenance_verified": False,
            "benchmark_forecast_model": "momentum_baseline",
            "model_dataset_provider": "tiingo",
            "model_dataset_manifest_sha256": dataset_manifest_sha256,
            "model_dataset_manifest": dataset_manifest,
            "model_dataset_license_review": dataset_manifest["license_review"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            run_id = store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters={**PARAMETERS, **model_parameters},
                events=(),
                bars=[bar()],
            )
            self.assertEqual(
                store.read(run_id)["manifest"]["parameters"]["model_artifact_id"],
                "b" * 64,
            )
            persisted_parameters = store.read(run_id)["manifest"]["parameters"]
            self.assertEqual(
                persisted_parameters["model_dataset_manifest_sha256"], dataset_manifest_sha256
            )
            self.assertEqual(
                persisted_parameters["model_dataset_manifest"], dataset_manifest
            )
            self.assertEqual(
                persisted_parameters["model_dataset_license_review"],
                model_parameters["model_dataset_license_review"],
            )
            legacy_review = {
                key: value
                for key, value in model_parameters[
                    "model_dataset_license_review"
                ].items()
                if key
                in {
                    "provider_plan",
                    "terms_url",
                    "reviewed_on",
                    "source_retention_allowed",
                    "derived_artifacts_allowed",
                    "cloud_processing_allowed",
                }
            }
            legacy_manifest = {
                **dataset_manifest,
                "license_review": legacy_review,
            }
            legacy_manifest_sha256 = hashlib.sha256(
                (
                    json.dumps(
                        legacy_manifest,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                ).encode()
            ).hexdigest()
            with tempfile.TemporaryDirectory() as denied_temporary:
                denied_store = BacktestArtifactStore(
                    Path(denied_temporary) / "store"
                )
                callback_ids = []
                with self.assertRaisesRegex(
                    ValueError, "registered model dataset review"
                ):
                    denied_store.write(
                        result(),
                        performance(),
                        code_revision=REVISION,
                        parameters={
                            **PARAMETERS,
                            **model_parameters,
                            "model_dataset_manifest": legacy_manifest,
                            "model_dataset_manifest_sha256": legacy_manifest_sha256,
                            "model_dataset_license_review": legacy_review,
                        },
                        events=(),
                        bars=[bar()],
                        on_run_id=callback_ids.append,
                    )
                self.assertFalse(denied_store.root.exists())
                self.assertEqual(callback_ids, [])
            trial_review = {
                **model_parameters["model_dataset_license_review"],
                "provider_plan": "Free trial plan",
            }
            trial_manifest = {**dataset_manifest, "license_review": trial_review}
            trial_manifest_sha256 = hashlib.sha256(
                (
                    json.dumps(
                        trial_manifest,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    + "\n"
                ).encode()
            ).hexdigest()
            with tempfile.TemporaryDirectory() as denied_temporary:
                denied_store = BacktestArtifactStore(
                    Path(denied_temporary) / "store"
                )
                callback_ids = []
                with self.assertRaisesRegex(
                    ValueError, "registered model dataset review"
                ):
                    denied_store.write(
                        result(),
                        performance(),
                        code_revision=REVISION,
                        parameters={
                            **PARAMETERS,
                            **model_parameters,
                            "model_dataset_manifest": trial_manifest,
                            "model_dataset_manifest_sha256": trial_manifest_sha256,
                            "model_dataset_license_review": trial_review,
                        },
                        events=(),
                        bars=[bar()],
                        on_run_id=callback_ids.append,
                    )
                self.assertFalse(denied_store.root.exists())
                self.assertEqual(callback_ids, [])
            with self.assertRaisesRegex(ValueError, "registered model dataset manifest"):
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters={
                        **PARAMETERS,
                        **model_parameters,
                        "model_dataset_manifest": {
                            **dataset_manifest,
                            "eligibility_source": "changed",
                        },
                    },
                    events=(),
                    bars=[bar()],
                )
            with self.assertRaisesRegex(ValueError, "registered model provenance"):
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters={
                        **PARAMETERS,
                        **model_parameters,
                        "model_provenance_verified": True,
                    },
                    events=(),
                    bars=[bar()],
                )
            with self.assertRaisesRegex(ValueError, "registered model dataset review"):
                store.write(
                    result(),
                    performance(),
                    code_revision=REVISION,
                    parameters={
                        **PARAMETERS,
                        **model_parameters,
                        "model_dataset_license_review": {
                            **model_parameters["model_dataset_license_review"],
                            "terms_url": "https://example.com/terms",
                        },
                    },
                    events=(),
                    bars=[bar()],
                )
            for invalid_review in (
                None,
                {
                    **model_parameters["model_dataset_license_review"],
                    "cloud_processing_allowed": 1,
                },
                {
                    **model_parameters["model_dataset_license_review"],
                    "derived_artifacts_allowed": False,
                },
                {
                    **model_parameters["model_dataset_license_review"],
                    "terms_url": "https://www.tiingo.com/terms page",
                },
                {
                    **model_parameters["model_dataset_license_review"],
                    "terms_url": "https://www.tiingo.com:invalid/terms",
                },
            ):
                with self.assertRaisesRegex(ValueError, "registered model dataset review"):
                    store.write(
                        result(),
                        performance(),
                        code_revision=REVISION,
                        parameters={
                            **PARAMETERS,
                            **model_parameters,
                            "model_dataset_license_review": invalid_review,
                        },
                        events=(),
                        bars=[bar()],
                    )
            store.write(
                result(),
                performance(),
                code_revision=REVISION,
                parameters={
                    **PARAMETERS,
                    **model_parameters,
                    "model_dataset_provider": "synthetic",
                    "model_dataset_manifest": None,
                    "model_dataset_license_review": None,
                },
                events=(),
                bars=[bar()],
            )

    def test_credential_like_fill_order_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            fill = SimulatedOrderFill(
                "token=hidden",
                "SPY",
                date(2024, 4, 2),
                "buy",
                1,
                1,
                0,
                100,
            )
            unsafe_result = HistoricalBacktestResult(
                result().daily,
                PortfolioLedger(1000).apply_fill(fill),
            )
            with self.assertRaisesRegex(ValueError, "T037 backtest format"):
                store.write(
                    unsafe_result,
                    analyze_backtest(unsafe_result, [bar()]),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=(),
                    bars=[bar()],
                )

    def test_provenance_is_derived_from_input_bars_and_must_be_safe(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            kwargs = dict(
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=(),
            )
            run_id = store.write(
                result(),
                performance(),
                bars=[
                    bar(),
                    bar(
                        provider="Alpaca",
                        license=(
                            "Alpaca historical bars feed=iex; adjustment=all; rights unverified"
                        ),
                        symbol="QQQ",
                        session=date(2024, 4, 2),
                    ),
                ],
                **kwargs,
            )
            manifest = store.read(run_id)["manifest"]
            self.assertEqual(manifest["provider_labels"], ["Alpaca", "Tiingo"])
            self.assertEqual(
                manifest["license_labels"],
                [
                    "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                    "internal",
                ],
            )
            with self.assertRaisesRegex(ValueError, "credential-like"):
                store.write(
                    result(),
                    performance(),
                    bars=[bar(license="token=hidden")],
                    **kwargs,
                )

    def test_metrics_are_recomputed_and_events_are_canonical_unique(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            kwargs = dict(
                code_revision=REVISION,
                parameters=PARAMETERS,
                bars=[bar()],
            )
            events = [event(date(2024, 4, 2)), event(date(2024, 4, 1))]
            first_id = store.write(result(events=events), performance(), events=events, **kwargs)
            self.assertEqual(
                first_id,
                store.write(
                    result(events=events), performance(), events=reversed(events), **kwargs
                ),
            )
            duplicate = [event(date(2024, 4, 1)), event(date(2024, 4, 1))]
            with self.assertRaisesRegex(ValueError, "unique signal"):
                store.write(result(), performance(), events=duplicate, **kwargs)
            with self.assertRaisesRegex(ValueError, "strategy metrics"):
                store.write(result(events=events), performance(0.5), events=events, **kwargs)
            bad_alignment = BacktestPerformance(
                PerformanceMetrics(0, None, None, None, 0),
                PerformanceMetrics(0, None, None, None, 0),
                (EquityPoint(date(2024, 4, 2), 100),),
            )
            with self.assertRaisesRegex(ValueError, "exactly match"):
                store.write(result(events=events), bad_alignment, events=events, **kwargs)

    def test_signal_order_is_canonical(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            spy = SymbolSignal("SPY", 0.04, 0.01, 0.03)
            qqq = SymbolSignal("QQQ", 0.03, 0.01, 0.02)
            first = RebalanceEvent(
                date(2024, 4, 1), date(2024, 4, 2), (spy, qqq), {"SPY": 0.5}, 0.5
            )
            reordered = RebalanceEvent(
                date(2024, 4, 1), date(2024, 4, 2), (qqq, spy), {"SPY": 0.5}, 0.5
            )
            kwargs = dict(
                code_revision=REVISION,
                parameters=PARAMETERS,
                bars=[bar()],
            )
            first_id = store.write(result(events=[first]), performance(), events=[first], **kwargs)
            self.assertEqual(
                first_id,
                store.write(result(events=[first]), performance(), events=[reordered], **kwargs),
            )

    def test_manifest_events_must_match_effective_backtest_events(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            spy = SymbolSignal("SPY", 0.04, 0.01, 0.03)
            actual = RebalanceEvent(date(2024, 4, 1), date(2024, 4, 2), (spy,), {"SPY": 0.5}, 0.5)
            claimed = RebalanceEvent(date(2024, 4, 1), date(2024, 4, 2), (spy,), {"QQQ": 0.5}, 0.5)
            with self.assertRaisesRegex(ValueError, "effective events"):
                store.write(
                    result(events=[actual]),
                    performance(),
                    code_revision=REVISION,
                    parameters=PARAMETERS,
                    events=[claimed],
                    bars=[bar()],
                )

    def test_optimizer_diagnostics_reject_unsafe_sector_classifications(self):
        for classifications in (
            {"AAA": {"Technology": 0.6, "Finance": 0.6}},
            {"AAA": {"Technology": 1.0}, "aaa": {"Finance": 1.0}},
        ):
            with self.subTest(classifications=classifications), self.assertRaises(ValueError):
                OptimizerDiagnostics(
                    0.02, 0.03, None, None, sector_classifications=classifications
                )

    def test_manifest_persists_signal_close_weights_and_optimizer_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = BacktestArtifactStore(temporary)
            snapshot = RebalanceEvent(
                date(2024, 4, 1),
                date(2024, 4, 2),
                (),
                {"SPY": 0.4},
                0.6,
                {"QQQ": 0.25},
                0.75,
                OptimizerDiagnostics(
                    expected_return_5d=0.02,
                    expected_risk_5d=0.03,
                    turnover_fraction=0.4,
                    estimated_cost_fraction=0.001,
                    actual_sector_exposure={"technology": 0.25},
                    target_sector_exposure={"technology": 0.4},
                ),
            )

            run_id = store.write(
                result(events=[snapshot]),
                performance(),
                code_revision=REVISION,
                parameters=PARAMETERS,
                events=[snapshot],
                bars=[bar()],
            )

            saved = store.read(run_id)["manifest"]["events"][0]
            self.assertEqual(saved["actual_weights"], {"QQQ": 0.25})
            self.assertEqual(saved["actual_cash_weight"], 0.75)
            self.assertEqual(
                saved["optimizer_diagnostics"],
                {
                    "expected_return_5d": 0.02,
                    "expected_risk_5d": 0.03,
                    "turnover_fraction": 0.4,
                    "estimated_cost_fraction": 0.001,
                    "actual_sector_exposure": {"technology": 0.25},
                    "target_sector_exposure": {"technology": 0.4},
                    "sector_classifications": None,
                },
            )


if __name__ == "__main__":
    unittest.main()
