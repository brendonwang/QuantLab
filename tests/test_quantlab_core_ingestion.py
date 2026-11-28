import json
from dataclasses import replace
from datetime import date
from unittest.mock import patch

import pytest
from quantlab_core import (
    AlpacaMarketDataProvider,
    CorporateActionEvent,
    DailyOHLCV,
    FixtureMarketDataProvider,
    ParquetMarketDataStore,
    ingest_daily,
)


def bar(day, close=101):
    return DailyOHLCV(
        "SPY", date.fromisoformat(day), 100, max(102, close), 99, close, 10, "fixture", "generated"
    )


class RecordingProvider:
    def __init__(self, bars):
        self.provider = FixtureMarketDataProvider(bars)
        self.calls = []

    def get_daily(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        return self.provider.get_daily(symbol, start, end)


class RawProvider:
    def __init__(self, bars):
        self.bars = bars

    def get_daily(self, _symbol, _start, _end):
        return self.bars


def test_ingestion_resumes_with_latest_session_overlap_and_is_idempotent(tmp_path):
    bars = [bar("2024-01-02"), bar("2024-01-03", 103), bar("2024-01-04", 104)]
    provider = RecordingProvider(bars)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([bars[0]])
        assert ingest_daily(provider, store, "spy", bars[0].session, bars[-1].session) == tuple(
            bars
        )
        assert provider.calls == [("spy", bars[0].session, bars[-1].session)]
        assert ingest_daily(provider, store, "spy", bars[0].session, bars[-1].session) == tuple(
            bars
        )
        assert provider.calls[-1] == ("spy", bars[-1].session, bars[-1].session)


def test_empty_store_fetches_from_requested_start(tmp_path):
    bars = [bar("2024-01-02"), bar("2024-01-03", 103)]
    provider = RecordingProvider(bars)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        assert ingest_daily(provider, store, "SPY", bars[0].session, bars[-1].session) == tuple(
            bars
        )
    assert provider.calls == [("SPY", bars[0].session, bars[-1].session)]


def test_ingestion_attaches_operator_review_to_fetched_bars(tmp_path):
    review = '{"provider":"Tiingo","reviewed_on":"2026-10-17"}'
    bars = [bar("2024-01-02"), bar("2024-01-03", 103)]
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        actual = ingest_daily(
            RecordingProvider(bars),
            store,
            "SPY",
            bars[0].session,
            bars[-1].session,
            rights_review_json=review,
        )
    assert [item.rights_review_json for item in actual] == [review, review]


def test_corporate_action_full_refetch_keeps_operator_review(tmp_path):
    review = '{"provider":"Tiingo","reviewed_on":"2026-10-17"}'
    first = bar("2024-01-02")
    action = DailyOHLCV(
        "SPY", date(2024, 1, 3), 100, 102, 99, 101, 10, "fixture", "generated",
        dividend_cash=0.25,
    )
    last = bar("2024-01-04", 104)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        actual = ingest_daily(
            RecordingProvider([first, action, last]),
            store,
            "SPY",
            first.session,
            last.session,
            rights_review_json=review,
        )
    assert [item.rights_review_json for item in actual] == [review, review, review]


def test_provider_marker_refreshes_old_actions_to_capture_corrections(tmp_path):
    class FullRangeProvider(RecordingProvider):
        requires_full_range_refresh = True

    first = bar("2024-01-02")
    corrected = DailyOHLCV(
        "SPY", first.session, 100, 102, 99, 101, 10, "fixture", "generated",
        dividend_cash=0.5,
    )
    last = bar("2024-01-03", 103)
    provider = FullRangeProvider([corrected, last])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        actual = ingest_daily(provider, store, "SPY", first.session, last.session)
    assert provider.calls == [("SPY", first.session, last.session)]
    assert actual[0].dividend_cash == 0.5


def test_alpaca_action_without_matching_bar_preserves_existing_snapshot(tmp_path):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return json.dumps(self.payload).encode()

    first, mismatched_session = date(2024, 1, 2), date(2024, 1, 3)
    original = bar("2024-01-02", 99)
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        previous_snapshot = parquet.read_bytes()
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-02T05:00:00Z", "o": 100, "h": 102,
                             "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
                    "next_page_token": None,
                }),
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-02T05:00:00Z", "o": 99, "h": 101,
                             "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100}],
                    "next_page_token": None,
                }),
                Response({
                    "corporate_actions": {"cash_dividends": [{
                        "id": "00000000-0000-0000-0000-000000000009",
                        "symbol": "SPY", "cusip": "123456789", "rate": 0.1,
                        "special": False, "foreign": False,
                        "process_date": date(2024, 1, 4).isoformat(),
                        "ex_date": mismatched_session.isoformat(), "currency": "USD",
                    }]},
                    "next_page_token": None,
                }),
            ],
        ), pytest.raises(ValueError, match="no matching raw bar session"):
            ingest_daily(
                AlpacaMarketDataProvider("fixture-key", "fixture-secret"),
                store, "SPY", first, mismatched_session,
            )
        assert store.get_daily("SPY", first, mismatched_session) == (original,)
        assert parquet.read_bytes() == previous_snapshot


def test_alpaca_adjusted_session_mismatch_preserves_existing_snapshot(tmp_path):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return json.dumps(self.payload).encode()

    start, end = date(2024, 1, 2), date(2024, 1, 3)
    original = bar("2024-01-02", 99)
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        previous_snapshot = parquet.read_bytes()
        with (
            patch(
                "quantlab_core.market_data.urlopen",
                side_effect=[
                    Response({
                        "symbol": "SPY",
                        "bars": [{"t": "2024-01-02T05:00:00Z", "o": 100, "h": 102,
                                 "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
                        "next_page_token": None,
                    }),
                    Response({
                        "symbol": "SPY",
                        "bars": [{"t": "2024-01-03T05:00:00Z", "o": 99, "h": 101,
                                 "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100}],
                        "next_page_token": None,
                    }),
                ],
            ),
            pytest.raises(ValueError, match="different sessions"),
        ):
            ingest_daily(
                AlpacaMarketDataProvider("fixture-key", "fixture-secret"),
                store,
                "SPY",
                start,
                end,
            )
        assert store.get_daily("SPY", start, end) == (original,)
        assert parquet.read_bytes() == previous_snapshot


@pytest.mark.parametrize(
    "scenario", [
        "undated",
        "unsupported-dated",
        "unsupported-undated",
        "non-usd",
        "capital-gains-non-usd",
        "capital-gains-missing-rates",
        "capital-gains-negative-rate",
        "unit-split",
        "negative-split-rate",
        "revised",
        "duplicate",
    ]
)
def test_invalid_alpaca_actions_preserve_existing_snapshot(tmp_path, scenario):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return json.dumps(self.payload).encode()

    session = date(2024, 1, 3)
    original = bar("2024-01-02", 99)
    action = {
        "id": "ab000000-0000-0000-0000-000000000051",
        "symbol": "SPY",
        "cusip": "123456789",
        "rate": 0.1,
        "special": False,
        "foreign": False,
        "process_date": "2024-01-04",
        "ex_date": session.isoformat(),
        "currency": "USD",
    }
    action_pages = [{"corporate_actions": {"cash_dividends": [action]}, "next_page_token": None}]
    capital_gains_action = {
        "id": "ab000000-0000-0000-0000-000000000052",
        "symbol": "SPY",
        "cusip": "123456789",
        "currency": "USD",
        "ex_date": session.isoformat(),
        "process_date": date.today().isoformat(),
        "long_term_rate": "0.12",
        "short_term_rate": "0.03",
    }
    if scenario == "undated":
        del action["ex_date"]
    elif scenario == "unsupported-undated":
        action_pages = [{
            "corporate_actions": {
                "mergers": [{
                    "id": action["id"],
                    "process_date": action["process_date"],
                    "symbol": "SPY",
                }]
            },
            "next_page_token": None,
        }]
    elif scenario == "unsupported-dated":
        action_pages = [{
            "corporate_actions": {
                "mergers": [{
                    "id": action["id"],
                    "process_date": action["process_date"],
                    "effective_date": session.isoformat(),
                    "symbol": "SPY",
                }]
            },
            "next_page_token": None,
        }]
    elif scenario == "non-usd":
        action["currency"] = "EUR"
    elif scenario == "capital-gains-non-usd":
        action_pages = [{
            "corporate_actions": {
                "capital_gains_distributions": [{**capital_gains_action, "currency": "EUR"}]
            },
            "next_page_token": None,
        }]
    elif scenario == "capital-gains-missing-rates":
        action_pages = [{
            "corporate_actions": {
                "capital_gains_distributions": [{
                    key: value for key, value in capital_gains_action.items()
                    if key not in {"long_term_rate", "short_term_rate"}
                }]
            },
            "next_page_token": None,
        }]
    elif scenario == "capital-gains-negative-rate":
        action_pages = [{
            "corporate_actions": {
                "capital_gains_distributions": [{
                    **capital_gains_action,
                    "long_term_rate": "-0.01",
                }]
            },
            "next_page_token": None,
        }]
    elif scenario == "unit-split":
        action_pages = [{
            "corporate_actions": {
                "unit_splits": [{
                    "id": action["id"],
                    "process_date": action["process_date"],
                    "effective_date": session.isoformat(),
                    "old_symbol": "SPY",
                    "old_cusip": "123456789",
                    "old_rate": 1,
                    "new_symbol": "SPY",
                    "new_cusip": "123456789",
                    "new_rate": 1,
                    "alternate_symbol": "SPY.WS",
                    "alternate_cusip": "987654321",
                    "alternate_rate": 1,
                }]
            },
            "next_page_token": None,
        }]
    elif scenario == "negative-split-rate":
        action_pages = [{
            "corporate_actions": {
                "forward_splits": [{
                    "id": action["id"],
                    "process_date": action["process_date"],
                    "symbol": "SPY",
                    "cusip": "123456789",
                    "new_rate": -2,
                    "old_rate": -1,
                    "ex_date": session.isoformat(),
                }]
            },
            "next_page_token": None,
        }]
    elif scenario == "revised":
        action_pages = [
            {"corporate_actions": {"cash_dividends": [action]}, "next_page_token": "page-2"},
            {
                "corporate_actions": {
                    "cash_dividends": [{**action, "id": action["id"].upper(), "rate": 0.2}]
                },
                "next_page_token": None,
            },
        ]
    elif scenario == "duplicate":
        action_pages = [
            {"corporate_actions": {"cash_dividends": [action]}, "next_page_token": "page-2"},
            {"corporate_actions": {"cash_dividends": [action]}, "next_page_token": None},
        ]

    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        previous_snapshot = parquet.read_bytes()
        with (
            patch(
                "quantlab_core.market_data.urlopen",
                side_effect=[
                    Response({
                        "symbol": "SPY",
                        "bars": [{
                            "t": f"{session.isoformat()}T05:00:00Z",
                            "o": 100,
                            "h": 102,
                            "l": 99,
                            "c": 101,
                            "v": 10,
                            "n": 1,
                            "vw": 101,
                        }],
                        "next_page_token": None,
                    }),
                    Response({
                        "symbol": "SPY",
                        "bars": [{
                            "t": f"{session.isoformat()}T05:00:00Z",
                            "o": 99,
                            "h": 101,
                            "l": 98,
                            "c": 100,
                            "v": 11,
                            "n": 1,
                            "vw": 100,
                        }],
                        "next_page_token": None,
                    }),
                    *(Response(page) for page in action_pages),
                ],
            ),
            pytest.raises(ValueError, match="ambiguous"),
        ):
            ingest_daily(
                AlpacaMarketDataProvider("fixture-key", "fixture-secret"),
                store,
                "SPY",
                session,
                session,
            )
        assert store.get_daily("SPY", original.session, session) == (original,)
        assert parquet.read_bytes() == previous_snapshot


def test_initial_range_with_corporate_actions_is_fetched_once(tmp_path):
    bars = [
        bar("2024-01-02"),
        DailyOHLCV(
            "SPY", date(2024, 1, 3), 100, 102, 99, 101, 10, "fixture", "generated",
            dividend_cash=0.25,
        ),
    ]
    provider = RecordingProvider(bars)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        assert ingest_daily(provider, store, "SPY", bars[0].session, bars[-1].session) == tuple(
            bars
        )
    assert provider.calls == [("SPY", bars[0].session, bars[-1].session)]


def test_ingestion_backfills_interior_xnys_gaps(tmp_path):
    bars = [bar("2024-01-02"), bar("2024-01-03", 103), bar("2024-01-04", 104)]
    provider = RecordingProvider(bars)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([bars[0], bars[2]])
        assert ingest_daily(provider, store, "SPY", bars[0].session, bars[-1].session) == tuple(
            bars
        )
    assert provider.calls == [("SPY", bars[1].session, bars[2].session)]


@pytest.mark.parametrize(
    "invalid",
    [
        DailyOHLCV("QQQ", date(2024, 1, 2), 100, 102, 99, 101, 10),
        DailyOHLCV("SPY", date(2024, 1, 4), 100, 102, 99, 101, 10),
        None,
    ],
)
def test_rejects_provider_bars_outside_requested_range_or_symbol(tmp_path, invalid):
    provider = RawProvider([invalid])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        with pytest.raises(ValueError, match="outside"):
            ingest_daily(provider, store, "SPY", date(2024, 1, 2), date(2024, 1, 3))
        assert store.get_daily("SPY", date(2024, 1, 1), date(2024, 1, 5)) == ()


def test_rejects_duplicate_provider_bars(tmp_path):
    duplicate = bar("2024-01-02")
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        with pytest.raises(ValueError, match="duplicate"):
            ingest_daily(
                RawProvider([duplicate, duplicate]),
                store,
                "SPY",
                duplicate.session,
                duplicate.session,
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("provider", ""), ("provider", "  "), ("provider", None), ("provider", 1),
        ("license", ""), ("license", "  "), ("license", None), ("license", 1),
    ],
)
def test_rejects_provider_bars_without_string_provenance_before_writing(tmp_path, field, value):
    existing = bar("2024-01-02")
    valid_new = bar("2024-01-03", 103)
    metadata = {"provider": "fixture", "license": "generated"}
    metadata[field] = value
    invalid_new = DailyOHLCV(
        "SPY", date(2024, 1, 4), 100, 102, 99, 101, 10,
        **metadata,
    )
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([existing])
        with pytest.raises(ValueError, match="provider and license"):
            ingest_daily(
                RawProvider([valid_new, invalid_new]),
                store,
                "SPY",
                existing.session,
                invalid_new.session,
            )
        assert store.get_daily("SPY", existing.session, invalid_new.session) == (existing,)


def test_ingestion_refreshes_corrected_provider_rows(tmp_path):
    existing = bar("2024-01-02")
    revised = bar("2024-01-02", 102)
    provider = RecordingProvider([revised])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([existing])
        assert ingest_daily(provider, store, "SPY", existing.session, existing.session) == (
            revised,
        )


def test_empty_incremental_update_preserves_the_overlapping_session(tmp_path):
    existing = bar("2024-01-02")
    end = date(2024, 1, 3)
    provider = RecordingProvider([])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([existing])
        assert ingest_daily(provider, store, "SPY", existing.session, end) == (existing,)
    assert provider.calls == [("SPY", existing.session, end)]


@pytest.mark.parametrize("provider,license_text", [("other", "feed=iex"), ("Alpaca", "feed=sip")])
def test_incremental_update_rejects_conflicting_provider_or_feed(tmp_path, provider, license_text):
    session = date(2024, 1, 2)
    existing = DailyOHLCV("SPY", session, 100, 102, 99, 101, 10, "Alpaca", "feed=iex")
    incoming = DailyOHLCV("SPY", session, 100, 102, 99, 102, 10, provider, license_text)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([existing])
        with pytest.raises(ValueError, match="stored bar provenance conflicts"):
            ingest_daily(RecordingProvider([incoming]), store, "SPY", session, session)
        assert store.get_daily("SPY", session, session) == (existing,)


@pytest.mark.parametrize(
    "day,source,license_text",
    [("2024-01-03", "other", "feed=iex"), ("2024-01-04", "Alpaca", "feed=sip")],
)
def test_action_refetch_rejects_conflicting_sources_and_preserves_history(
    tmp_path, day, source, license_text
):
    first = replace(bar("2024-01-02"), provider="Alpaca", license="feed=iex")
    last = replace(first, session=date(2024, 1, 3))
    revised = replace(bar(day), provider=source, license=license_text, dividend_cash=0.25)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        with pytest.raises(ValueError, match="stored bar provenance conflicts"):
            ingest_daily(RecordingProvider([revised]), store, "SPY", first.session, revised.session)
        assert store.get_daily("SPY", first.session, revised.session) == (first, last)


def test_action_refetch_cannot_remove_another_data_origin_with_matching_labels(tmp_path):
    imported = replace(
        bar("2024-01-02"),
        provider="Tiingo",
        license="terms reviewed",
        data_origin="operator_csv",
    )
    incoming = replace(
        bar("2024-01-03"),
        provider=imported.provider,
        license=imported.license,
        data_origin="provider_api",
        dividend_cash=0.25,
    )
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([imported])
        with pytest.raises(ValueError, match="stored bar provenance conflicts"):
            ingest_daily(
                RecordingProvider([incoming]), store, "SPY", imported.session, incoming.session
            )
        assert store.get_daily("SPY", imported.session, incoming.session) == (imported,)


def test_action_refetch_rejects_providers_swapped_between_sessions(tmp_path):
    first = bar("2024-01-02")
    last = replace(bar("2024-01-03"), provider="other")
    provider = RecordingProvider([
        replace(first, provider=last.provider),
        replace(last, provider=first.provider, split_factor=2),
    ])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        with pytest.raises(ValueError, match="stored bar provenance conflicts"):
            ingest_daily(provider, store, "SPY", first.session, last.session)
        assert store.get_daily("SPY", first.session, last.session) == (first, last)


def test_empty_action_refetch_preserves_existing_history(tmp_path):
    first = bar("2024-01-02")
    last = bar("2024-01-03")
    provider = RecordingProvider([])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        with (
            patch.object(provider, "get_daily", side_effect=[(replace(last, split_factor=2),), ()]),
            pytest.raises(ValueError, match="stored bar provenance conflicts"),
        ):
            ingest_daily(provider, store, "SPY", first.session, last.session)
        assert store.get_daily("SPY", first.session, last.session) == (first, last)


def test_action_refetch_rejects_same_source_truncated_response_and_preserves_history(tmp_path):
    stale = replace(bar("2024-01-02"), dividend_cash=0.5)
    last = bar("2024-01-03")
    revised = replace(last, split_factor=2)
    provider = RecordingProvider([revised])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([stale, last])
        with pytest.raises(ValueError, match="omits existing stored sessions"):
            ingest_daily(provider, store, "SPY", stale.session, last.session)
        assert store.get_daily("SPY", stale.session, last.session) == (stale, last)
    assert provider.calls == [
        ("SPY", last.session, last.session),
        ("SPY", stale.session, last.session),
    ]


def test_explicit_refresh_reconciles_old_bars_and_actions(tmp_path):
    first = bar("2024-01-02")
    old_action = DailyOHLCV(
        "SPY", date(2024, 1, 3), 100, 102, 99, 101, 10, "fixture", "generated",
        dividend_cash=0.25,
    )
    last = bar("2024-01-04", 104)
    refreshed_first = bar("2024-01-02", 102)
    revised_action = DailyOHLCV(
        "SPY", date(2024, 1, 3), 100, 102, 99, 101, 10, "fixture", "generated",
        dividend_cash=0.5,
    )
    refreshed_last = bar("2024-01-04", 105)
    provider = RecordingProvider([refreshed_first, revised_action, refreshed_last])

    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, old_action, last])
        actual = ingest_daily(
            provider,
            store,
            "SPY",
            first.session,
            last.session,
            refresh_existing=True,
        )

    assert actual == (refreshed_first, revised_action, refreshed_last)
    assert provider.calls == [("SPY", first.session, last.session)]


def test_full_refresh_replaces_stored_action_events_in_duckdb_and_parquet(tmp_path):
    def snapshot_bar(day, events=()):
        return DailyOHLCV(
            "SPY",
            date.fromisoformat(day),
            100,
            102,
            99,
            101,
            10,
            "Alpaca",
            "fixture",
            data_origin="provider_api",
            corporate_actions_status="snapshot",
            corporate_action_events=events,
        )

    replaced_event = CorporateActionEvent(
        "00000000-0000-0000-0000-000000000011",
        "cash_dividends",
        date(2024, 1, 1),
        date(2024, 1, 2),
        "a" * 64,
    )
    omitted_event = CorporateActionEvent(
        "00000000-0000-0000-0000-000000000012",
        "cash_dividends",
        date(2024, 1, 1),
        date(2024, 1, 3),
        "b" * 64,
    )
    refreshed_event = CorporateActionEvent(
        "00000000-0000-0000-0000-000000000013",
        "cash_dividends",
        date(2024, 1, 4),
        date(2024, 1, 2),
        "c" * 64,
    )
    start, end = date(2024, 1, 2), date(2024, 1, 3)
    old_bars = [
        snapshot_bar("2024-01-02", (replaced_event,)),
        snapshot_bar("2024-01-03", (omitted_event,)),
    ]
    refreshed_bars = [
        snapshot_bar("2024-01-02", (refreshed_event,)),
        snapshot_bar("2024-01-03"),
    ]
    database = tmp_path / "market.duckdb"
    provider = RecordingProvider(refreshed_bars)

    with ParquetMarketDataStore(database) as store:
        store.put(old_bars)
        actual = ingest_daily(
            provider,
            store,
            "SPY",
            start,
            end,
            refresh_existing=True,
        )
        assert actual == tuple(refreshed_bars)
        assert all(bar.corporate_actions_status == "snapshot" for bar in actual)
        assert [bar.corporate_action_events for bar in actual] == [(refreshed_event,), ()]
        assert provider.calls == [("SPY", start, end)]

    database.unlink()
    with ParquetMarketDataStore(database) as restored_store:
        restored = restored_store.get_daily("SPY", start, end)
    assert restored == tuple(refreshed_bars)
    assert all(bar.corporate_actions_status == "snapshot" for bar in restored)
    assert [bar.corporate_action_events for bar in restored] == [(refreshed_event,), ()]


def test_full_refresh_removes_omitted_sessions_only_in_requested_range(tmp_path):
    first = bar("2024-01-02")
    omitted = bar("2024-01-03", 103)
    last = bar("2024-01-04", 104)
    outside = bar("2024-01-05", 105)
    other_symbol = DailyOHLCV(
        "QQQ", omitted.session, 100, 102, 99, 101, 10, "fixture", "generated"
    )
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, omitted, last, outside, other_symbol])
        actual = ingest_daily(
            RecordingProvider([first, last]),
            store,
            "SPY",
            first.session,
            last.session,
            refresh_existing=True,
        )
        assert actual == (first, last)
        assert store.get_daily("SPY", outside.session, outside.session) == (outside,)
        assert store.get_daily("QQQ", omitted.session, omitted.session) == (other_symbol,)


def test_full_refresh_with_empty_provider_snapshot_clears_requested_range(tmp_path):
    first = bar("2024-01-02")
    last = bar("2024-01-03", 103)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        assert (
            ingest_daily(
                RecordingProvider([]),
                store,
                "SPY",
                first.session,
                last.session,
                refresh_existing=True,
            )
            == ()
        )


def test_ingestion_rejects_non_boolean_refresh_flag(tmp_path):
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        with pytest.raises(ValueError, match="must be a boolean"):
            ingest_daily(
                RecordingProvider([]),
                store,
                "SPY",
                date(2024, 1, 2),
                date(2024, 1, 3),
                refresh_existing=1,
            )


def test_new_action_refetches_full_range_once_and_stored_overlap_does_not(tmp_path):
    first = bar("2024-01-02")
    action = DailyOHLCV(
        "SPY",
        date(2024, 1, 3),
        100,
        102,
        99,
        101,
        10,
        "fixture",
        "generated",
        dividend_cash=0.25,
        adjusted_open=99,
        adjusted_high=101,
        adjusted_low=98,
        adjusted_close=100,
    )
    last = bar("2024-01-04", 104)
    provider = RecordingProvider([first, action, last])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first, last])
        assert ingest_daily(provider, store, "SPY", first.session, last.session) == (
            first,
            action,
            last,
        )
        assert provider.calls == [
            ("SPY", action.session, last.session),
            ("SPY", first.session, last.session),
        ]
        ingest_daily(provider, store, "SPY", first.session, last.session)
        assert provider.calls[-1] == ("SPY", last.session, last.session)
        assert len(provider.calls) == 3
