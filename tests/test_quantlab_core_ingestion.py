from datetime import date

import pytest
from quantlab_core import (
    DailyOHLCV,
    FixtureMarketDataProvider,
    ParquetMarketDataStore,
    ingest_daily,
)


def bar(day, close=101):
    return DailyOHLCV("SPY", date.fromisoformat(day), 100, max(102, close), 99, close, 10)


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


def test_initial_range_with_corporate_actions_is_fetched_once(tmp_path):
    bars = [
        bar("2024-01-02"),
        DailyOHLCV("SPY", date(2024, 1, 3), 100, 102, 99, 101, 10, dividend_cash=0.25),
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


def test_ingestion_refreshes_corrected_provider_rows(tmp_path):
    existing = bar("2024-01-02")
    revised = bar("2024-01-02", 102)
    provider = RecordingProvider([revised])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([existing])
        assert ingest_daily(
            provider, store, "SPY", existing.session, existing.session
        ) == (revised,)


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
        dividend_cash=0.25,
        adjusted_open=99,
        adjusted_high=101,
        adjusted_low=98,
        adjusted_close=100,
    )
    provider = RecordingProvider([first, action])
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([first])
        assert ingest_daily(provider, store, "SPY", first.session, action.session) == (
            first,
            action,
        )
        assert provider.calls == [
            ("SPY", first.session, action.session),
            ("SPY", first.session, action.session),
        ]
        ingest_daily(provider, store, "SPY", first.session, action.session)
        assert provider.calls[-1] == ("SPY", action.session, action.session)
        assert len(provider.calls) == 3
