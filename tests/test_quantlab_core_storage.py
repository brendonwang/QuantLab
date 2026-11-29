import os
from dataclasses import replace
from datetime import date, datetime, timezone
from multiprocessing import get_context
from threading import Event, Thread, current_thread
from unittest.mock import patch

import duckdb
import pytest
import quantlab_core.storage as storage
from quantlab_core import (
    CorporateActionEvent,
    DailyOHLCV,
    ParquetMarketDataStore,
    is_verified_synthetic_bar,
    verifiable_synthetic_daily_bars,
)


def test_parquet_store_round_trips_metadata_and_rejects_provenance_conflicts(tmp_path):
    database = tmp_path / "market.duckdb"
    rights_review = '{"plan_tier":"Team","provider":"Tiingo"}'
    action = CorporateActionEvent(
        "00000000-0000-0000-0000-000000000001",
        "cash_dividends",
        date(2024, 1, 1),
        date(2024, 1, 2),
        "a" * 64,
    )
    bar = DailyOHLCV(
        "spy",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "provider",
        "license",
        99,
        101,
        98,
        100,
        51,
        0.25,
        2,
        rights_review,
        corporate_actions_status="snapshot",
        corporate_action_events=(action,),
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )

    with ParquetMarketDataStore(database) as store:
        store.put([bar])
        store.put([bar])
        recovered = store.get_daily("SPY", date(2024, 1, 1), date(2024, 1, 3))
        assert recovered == (bar,)
        assert recovered[0].retrieved_at == bar.retrieved_at
        with pytest.raises(ValueError, match="conflicts"):
            store.put([DailyOHLCV("SPY", bar.session, 100, 103, 99, 101, 50, "provider", "other")])
    parquet = database.with_suffix(".parquet")
    assert parquet.exists()
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        recovered = store.get_daily("SPY", bar.session, bar.session)
        assert recovered == (bar,)
        assert recovered[0].retrieved_at == bar.retrieved_at


def test_search_instruments_paginates_and_validates_offset(tmp_path):
    database = tmp_path / "market.duckdb"
    session = date(2024, 1, 2)
    bars = [
        DailyOHLCV(f"SP{index:02d}", session, 10, 12, 9, 11, 100, "Tiingo", "fixture")
        for index in range(25)
    ]

    with ParquetMarketDataStore(database) as store:
        store.put(bars)
        first_page = store.search_instruments("sp")
        second_page = store.search_instruments("sp", offset=len(first_page))

        assert [item["symbol"] for item in first_page] == [f"SP{index:02d}" for index in range(20)]
        assert [item["symbol"] for item in second_page] == [
            f"SP{index:02d}" for index in range(20, 25)
        ]
        for offset in (-1, 1.5, True):
            with pytest.raises(ValueError, match="search offset must be a non-negative integer"):
                store.search_instruments("sp", offset=offset)


def test_synthetic_generator_provenance_round_trips_and_cannot_be_backfilled(tmp_path):
    database = tmp_path / "market.duckdb"
    bar = verifiable_synthetic_daily_bars(
        ("SPY",), (date(2024, 1, 2),), seed=31
    )[0]
    other_provenance = verifiable_synthetic_daily_bars(
        ("SPY",), (date(2024, 1, 2),), seed=32
    )[0].synthetic_provenance_json
    assert is_verified_synthetic_bar(bar)
    with ParquetMarketDataStore(database) as store:
        store.put([bar])
        assert store.get_daily("SPY", bar.session, bar.session) == (bar,)
        assert is_verified_synthetic_bar(store.get_daily("SPY", bar.session, bar.session)[0])
        with pytest.raises(ValueError, match="conflicts"):
            store.put([replace(bar, synthetic_provenance_json=None)])
        with pytest.raises(ValueError, match="conflicts"):
            store.put([replace(bar, synthetic_provenance_json=other_provenance)])
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        recovered = store.get_daily("SPY", bar.session, bar.session)[0]
        assert recovered == bar
        assert is_verified_synthetic_bar(recovered)

    legacy_database = tmp_path / "legacy-synthetic.duckdb"
    with ParquetMarketDataStore(legacy_database) as store:
        store.put([replace(bar, synthetic_provenance_json=None)])
    with ParquetMarketDataStore(legacy_database) as store:
        old_row = store.get_daily("SPY", bar.session, bar.session)[0]
        assert old_row.synthetic_provenance_json is None
        assert not is_verified_synthetic_bar(old_row)
        with pytest.raises(ValueError, match="conflicts"):
            store.put([bar])


def test_rights_review_is_preserved_on_partial_updates_and_replaced_explicitly(tmp_path):
    database = tmp_path / "market.duckdb"
    original_review = '{"provider":"Tiingo","reviewed_on":"2026-10-17"}'
    replacement_review = '{"provider":"Tiingo","reviewed_on":"2026-10-18"}'
    bar = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "provider",
        "license",
        rights_review_json=original_review,
    )
    with ParquetMarketDataStore(database) as store:
        store.put([bar])
        store.put([DailyOHLCV("SPY", bar.session, 100, 102, 99, 101, 50, "provider", "license")])
        assert store.get_daily("SPY", bar.session, bar.session) == (bar,)
        store.put(
            [
                DailyOHLCV(
                    "SPY",
                    bar.session,
                    100,
                    102,
                    99,
                    101,
                    50,
                    "provider",
                    "license",
                    rights_review_json=replacement_review,
                )
            ]
        )
        stored = store.get_daily("SPY", bar.session, bar.session)[0]
        assert stored.rights_review_json == replacement_review


def test_provider_revisions_replace_snapshot_but_missing_adjusted_fields_are_preserved(tmp_path):
    database = tmp_path / "market.duckdb"
    raw = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l", 99, 101, 98, 100, 51)
    revised = DailyOHLCV(
        "SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l", 98, 100, 97, 99, 52
    )
    with ParquetMarketDataStore(database) as store:
        store.put([raw])
        store.put([revised])
        assert store.get_daily("SPY", raw.session, raw.session) == (revised,)
        store.put([DailyOHLCV("SPY", raw.session, 100, 102, 99, 101, 50, "p", "l")])
        assert store.get_daily("SPY", raw.session, raw.session) == (revised,)

        corrected_action = DailyOHLCV(
            "SPY", raw.session, 100, 102, 99, 101, 50, "p", "l", 98, 100, 97, 99, 52, 0.25, 1
        )
        store.put([corrected_action])
        assert store.get_daily("SPY", raw.session, raw.session) == (corrected_action,)

        with pytest.raises(ValueError, match="conflicts"):
            store.put([DailyOHLCV("SPY", raw.session, 100, 102, 99, 101, 50, "other", "l")])


def test_provider_revision_history_preserves_correction_and_skips_receipt_only_refresh(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    receipt_only = replace(first, retrieved_at=datetime(2024, 1, 3, tzinfo=timezone.utc))
    corrected = replace(
        receipt_only,
        high=103,
        close=102,
        retrieved_at=datetime(2024, 1, 4, tzinfo=timezone.utc),
    )
    with ParquetMarketDataStore(database) as store:
        store.put([first])
        store.put([receipt_only])
        assert store.get_daily_revisions("SPY", first.session, first.session) == ()
        store.put([corrected])
        revisions = store.get_daily_revisions("SPY", first.session, first.session)
        assert len(revisions) == 1
        assert revisions[0]["revision_type"] == "superseded"
        assert revisions[0]["bar"] == first
        assert revisions[0]["bar"].retrieved_at == receipt_only.retrieved_at


def test_observation_history_records_same_content_for_multiple_receipts(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    second_receipt = replace(first, retrieved_at=datetime(2024, 1, 3, 23, tzinfo=timezone.utc))
    without_receipt = replace(first, retrieved_at=None)

    with ParquetMarketDataStore(database) as store:
        store.put([without_receipt])
        store.put([first])
        store.put([second_receipt])
        observations = store.get_daily_observations("SPY", first.session, first.session)

    assert [item["retrieved_at"] for item in observations] == [
        first.retrieved_at,
        second_receipt.retrieved_at,
    ]
    assert [item["bar"].retrieved_at for item in observations] == [
        first.retrieved_at,
        second_receipt.retrieved_at,
    ]
    assert observations[0]["content_sha256"] == observations[1]["content_sha256"]
    assert len(observations[0]["content_sha256"]) == 64


def test_observation_history_digest_changes_for_distinct_content(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    corrected = replace(
        first,
        high=103,
        close=102,
        retrieved_at=datetime(2024, 1, 4, 23, tzinfo=timezone.utc),
    )

    with ParquetMarketDataStore(database) as store:
        store.put([first])
        store.put([corrected])
        observations = store.get_daily_observations("SPY", first.session, first.session)

    assert len(observations) == 2
    assert observations[0]["content_sha256"] != observations[1]["content_sha256"]
    assert observations[1]["bar"].high == corrected.high


def test_observation_as_of_selects_latest_receipt_not_local_record_time(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    same_content = replace(first, retrieved_at=datetime(2024, 1, 3, 23, tzinfo=timezone.utc))
    corrected = replace(
        first,
        close=102,
        high=103,
        retrieved_at=datetime(2024, 1, 4, 23, tzinfo=timezone.utc),
    )

    with ParquetMarketDataStore(database) as store:
        store.put([first])
        store.put([same_content])
        store.put([corrected])

        assert store.get_daily_observations_as_of(
            "SPY", first.session, first.session,
            datetime(2024, 1, 2, 22, tzinfo=timezone.utc),
        ) == ()
        before_refresh = store.get_daily_observations_as_of(
            "SPY", first.session, first.session,
            datetime(2024, 1, 3, 22, tzinfo=timezone.utc),
        )
        after_refresh = store.get_daily_observations_as_of(
            "SPY", first.session, first.session,
            datetime(2024, 1, 4, 22, tzinfo=timezone.utc),
        )
        after_correction = store.get_daily_observations_as_of(
            "SPY", first.session, first.session,
            datetime(2024, 1, 5, 22, tzinfo=timezone.utc),
        )

    assert before_refresh[0]["bar"] == first
    assert after_refresh[0]["bar"] == same_content
    assert after_correction[0]["bar"] == corrected

    with ParquetMarketDataStore(database) as store, pytest.raises(
        ValueError, match="cutoff must be a timezone-aware datetime"
    ):
        store.get_daily_observations_as_of(
            "SPY", first.session, first.session, datetime(2024, 1, 5)
        )


def test_observation_history_rolls_back_with_snapshot_publication_failure(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    original = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    revised = replace(
        original,
        high=103,
        close=102,
        retrieved_at=datetime(2024, 1, 3, 23, tzinfo=timezone.utc),
    )

    with ParquetMarketDataStore(database) as store:
        store.put([original])
        with (
            _fail_snapshot_publication(parquet),
            pytest.raises(RuntimeError, match="previous snapshot was preserved"),
        ):
            store.put([revised])
        observations = store.get_daily_observations("SPY", original.session, original.session)

    assert len(observations) == 1
    assert observations[0]["bar"] == original
    assert observations[0]["retrieved_at"] == original.retrieved_at


def test_observation_history_reopens_from_duckdb_log(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    second = replace(first, retrieved_at=datetime(2024, 1, 3, 23, tzinfo=timezone.utc))
    with ParquetMarketDataStore(database) as store:
        store.put([first])
        store.put([second])
        expected = store.get_daily_observations("SPY", first.session, first.session)

    with ParquetMarketDataStore(database) as store:
        assert store.get_daily_observations("SPY", first.session, first.session) == expected


def test_corrected_content_without_new_retrieval_time_clears_old_timestamp(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV(
        "SPY",
        date(2024, 1, 2),
        100,
        102,
        99,
        101,
        50,
        "p",
        "l",
        retrieved_at=datetime(2024, 1, 2, 23, tzinfo=timezone.utc),
    )
    corrected = replace(first, high=103, close=102, retrieved_at=None)
    with ParquetMarketDataStore(database) as store:
        store.put([first])
        store.put([corrected])
        current = store.get_daily("SPY", first.session, first.session)[0]
        revisions = store.get_daily_revisions("SPY", first.session, first.session)
        assert current == corrected
        assert current.retrieved_at is None
        assert revisions[0]["bar"] == first


def test_revision_key_lookup_handles_large_batches(tmp_path):
    database = tmp_path / "market.duckdb"
    session = date(2024, 1, 2)
    bars = tuple(
        DailyOHLCV(f"AA{index:04d}", session, 100, 102, 99, 101, 50, "p", "l")
        for index in range(1001)
    )
    with ParquetMarketDataStore(database) as store:
        store.put(bars)
        stored = store._load_bars_for_keys((bar.symbol, bar.session) for bar in bars)
        assert len(stored) == len(bars)


def test_range_replacement_records_deleted_tombstone_and_reopens(tmp_path):
    database = tmp_path / "market.duckdb"
    first = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    second = DailyOHLCV("SPY", date(2024, 1, 3), 101, 103, 100, 102, 50, "p", "l")
    replacement = replace(first, high=104, close=103)
    with ParquetMarketDataStore(database) as store:
        store.put([first, second])
        store.replace_range("SPY", first.session, second.session, [replacement])
        revisions = store.get_daily_revisions("SPY", first.session, second.session)
        assert [item["revision_type"] for item in revisions] == ["superseded", "deleted"]
        assert revisions[0]["bar"] == first
        assert revisions[1]["bar"] == second
    with ParquetMarketDataStore(database) as store:
        revisions = store.get_daily_revisions("SPY", first.session, second.session)
        assert [item["revision_type"] for item in revisions] == ["superseded", "deleted"]
        assert store.get_daily("SPY", first.session, second.session) == (replacement,)


def test_revision_history_rolls_back_with_snapshot_publication_failure(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    original = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    revised = replace(original, high=103, close=102)
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        with (
            _fail_snapshot_publication(parquet),
            pytest.raises(RuntimeError, match="previous snapshot was preserved"),
        ):
            store.put([revised])
        assert store.get_daily_revisions("SPY", original.session, original.session) == ()


def test_data_origin_upgrades_from_unspecified_and_unspecified_updates_do_not_downgrade(tmp_path):
    database = tmp_path / "market.duckdb"
    session = date(2024, 1, 2)
    with ParquetMarketDataStore(database) as store:
        unspecified = DailyOHLCV("SPY", session, 100, 102, 99, 101, 50, "p", "l")
        store.put([unspecified])
        api_bar = DailyOHLCV(
            "SPY", session, 100, 102, 99, 101, 50, "p", "l", data_origin="provider_api"
        )
        store.put([api_bar])
        assert store.get_daily("SPY", session, session)[0].data_origin == "provider_api"

        store.put([unspecified])
        assert store.get_daily("SPY", session, session)[0].data_origin == "provider_api"


def test_data_origin_conflicting_known_values_still_fail(tmp_path):
    database = tmp_path / "market.duckdb"
    session = date(2024, 1, 2)
    with ParquetMarketDataStore(database) as store:
        store.put(
            [
                DailyOHLCV(
                    "SPY", session, 100, 102, 99, 101, 50, "p", "l",
                    data_origin="provider_api",
                )
            ]
        )
        with pytest.raises(ValueError, match="conflicts"):
            store.put(
                [
                    DailyOHLCV(
                        "SPY", session, 100, 102, 99, 101, 50, "p", "l",
                        data_origin="operator_csv",
                    )
                ]
            )


def test_startup_downgrades_invalid_origin_without_changing_bar_data(tmp_path):
    database = tmp_path / "market.duckdb"
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50)
    with ParquetMarketDataStore(database) as store:
        store.put([bar])

    connection = duckdb.connect(str(database))
    connection.execute(
        """UPDATE daily_bars SET provider = ' ', license = '', data_origin = 'provider_api'
           WHERE symbol = 'SPY' AND session = '2024-01-02'"""
    )
    connection.close()

    with ParquetMarketDataStore(database) as store:
        recovered = store.get_daily("SPY", bar.session, bar.session)[0]
        assert (
            recovered.open, recovered.high, recovered.low, recovered.close, recovered.volume
        ) == (
            bar.open, bar.high, bar.low, bar.close, bar.volume
        )
        assert recovered.data_origin == "unspecified"
    connection = duckdb.connect(str(database))
    try:
        snapshot = connection.execute(
            """SELECT open, high, low, close, volume, data_origin
               FROM read_parquet(?) WHERE symbol = 'SPY' AND session = '2024-01-02'""",
            [str(database.with_suffix(".parquet"))],
        ).fetchone()
    finally:
        connection.close()
    assert snapshot == (bar.open, bar.high, bar.low, bar.close, bar.volume, "unspecified")


def test_migrates_legacy_database_and_parquet_snapshot(tmp_path):
    database = tmp_path / "market.duckdb"
    connection = duckdb.connect(str(database))
    connection.execute("""CREATE TABLE daily_bars (
        symbol VARCHAR NOT NULL, session DATE NOT NULL, open DOUBLE NOT NULL, high DOUBLE NOT NULL,
        low DOUBLE NOT NULL, close DOUBLE NOT NULL, volume DOUBLE NOT NULL,
        provider VARCHAR NOT NULL, license VARCHAR NOT NULL, PRIMARY KEY(symbol, session))""")
    connection.execute(
        "INSERT INTO daily_bars VALUES ('SPY', '2024-01-02', 100, 102, 99, 101, 50, 'p', 'l')"
    )
    connection.close()
    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2)) == (
            DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l"),
        )

    legacy_db = tmp_path / "legacy.duckdb"
    connection = duckdb.connect(str(legacy_db))
    connection.execute(
        """CREATE TABLE daily_bars (symbol VARCHAR, session DATE, open DOUBLE, high DOUBLE,
        low DOUBLE, close DOUBLE, volume DOUBLE, provider VARCHAR, license VARCHAR)"""
    )
    connection.execute(
        "INSERT INTO daily_bars VALUES ('QQQ', '2024-01-03', 50, 52, 49, 51, 20, 'p', 'l')"
    )
    parquet = legacy_db.with_suffix(".parquet")
    escaped = str(parquet).replace("'", "''")
    connection.execute(f"COPY daily_bars TO '{escaped}' (FORMAT PARQUET)")
    connection.close()
    legacy_db.unlink()
    with ParquetMarketDataStore(legacy_db) as store:
        recovered = store.get_daily("QQQ", date(2024, 1, 3), date(2024, 1, 3))[0]
        assert recovered.split_factor == 1
        assert recovered.rights_review_json is None
        assert recovered.data_origin == "unspecified"
        assert recovered.corporate_actions_status == "unknown"
        assert recovered.corporate_action_events == ()
        assert recovered.synthetic_provenance_json is None
        assert recovered.retrieved_at is None


def test_parquet_store_rejects_duplicate_batch_keys(tmp_path):
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        with pytest.raises(ValueError, match="unique"):
            store.put([bar, bar])


def _fail_snapshot_publication(parquet):
    replace_file = os.replace

    def fail_export(source, destination):
        if destination == parquet and source.name == parquet.name:
            raise OSError("disk full")
        return replace_file(source, destination)

    return patch("quantlab_core.storage.os.replace", side_effect=fail_export)


def test_snapshot_export_failure_rolls_back_catalog_and_preserves_parquet(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    original = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    revised = DailyOHLCV("SPY", original.session, 100, 103, 99, 102, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        previous_snapshot = parquet.read_bytes()
        with (
            _fail_snapshot_publication(parquet),
            pytest.raises(RuntimeError, match="previous snapshot was preserved"),
        ):
            store.put([revised])
        assert store.get_daily("SPY", original.session, original.session) == (original,)
        assert parquet.read_bytes() == previous_snapshot


def test_range_replacement_rolls_back_if_parquet_export_fails(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    original = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    replacement = DailyOHLCV("SPY", date(2024, 1, 3), 100, 103, 99, 102, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        previous_snapshot = parquet.read_bytes()
        with (
            _fail_snapshot_publication(parquet),
            pytest.raises(RuntimeError, match="previous snapshot was preserved"),
        ):
            store.replace_range("SPY", original.session, replacement.session, [replacement])
        assert store.get_daily("SPY", original.session, replacement.session) == (original,)
        assert parquet.read_bytes() == previous_snapshot


def test_range_replacement_allows_provider_and_feed_change(tmp_path):
    session = date(2024, 1, 2)
    previous = DailyOHLCV("SPY", session, 100, 102, 99, 101, 50, "Alpaca", "feed=iex")
    replacement = DailyOHLCV("SPY", session, 100, 103, 99, 102, 50, "Alpaca", "feed=sip")
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        store.put([previous])
        store.replace_range("SPY", session, session, [replacement])
        assert store.get_daily("SPY", session, session) == (replacement,)


def test_failed_duckdb_commit_restores_the_previous_parquet_snapshot(tmp_path):
    class FailCommitConnection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args, **kwargs):
            if sql == "COMMIT":
                raise RuntimeError("commit failed")
            return self.connection.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.connection, name)

    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    original = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    revised = DailyOHLCV("SPY", original.session, 100, 103, 99, 102, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
        previous_snapshot = parquet.read_bytes()
        store._connection = FailCommitConnection(store._connection)
        with pytest.raises(RuntimeError, match="previous Parquet snapshot was restored"):
            store.put([revised])
        assert store.get_daily("SPY", original.session, original.session) == (original,)
        assert parquet.read_bytes() == previous_snapshot


def _exit_at_snapshot_commit(database, stage):
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        connection = store._connection

        class InterruptedConnection:
            def execute(self, sql, *args):
                if sql == "COMMIT":
                    if stage == "after_delete_commit":
                        connection.execute(sql)
                    os._exit(73)
                return connection.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(connection, name)

        store._connection = InterruptedConnection()
        if stage == "after_delete_commit":
            store.replace_range("SPY", bar.session, bar.session, [])
        else:
            if stage == "before_first_commit_without_snapshot":
                database.with_suffix(".parquet").unlink()
            store.put([bar])


@pytest.mark.parametrize(
    "stage", ["before_first_commit", "before_first_commit_without_snapshot", "after_delete_commit"]
)
def test_recovery_respects_the_duckdb_commit_after_process_exit(tmp_path, stage):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        if stage == "after_delete_commit":
            store.put([bar])
    previous_snapshot = parquet.read_bytes()

    writer = get_context("spawn").Process(target=_exit_at_snapshot_commit, args=(database, stage))
    writer.start()
    writer.join(30)
    if writer.is_alive():
        writer.kill()
        writer.join()
        pytest.fail("writer did not reach the snapshot commit")
    assert writer.exitcode == 73
    with duckdb.connect() as connection:
        candidate_count = connection.execute(
            "SELECT count(*) FROM read_parquet(?)", [str(parquet)]
        ).fetchone()[0]
    assert candidate_count == (0 if stage == "after_delete_commit" else 1)

    if stage == "before_first_commit":
        replace_file = os.replace

        def interrupted_restore(source, destination):
            replace_file(source, destination)
            if destination == parquet:
                raise OSError("snapshot restoration interrupted")

        with (
            patch("quantlab_core.storage.os.replace", side_effect=interrupted_restore),
            pytest.raises(OSError, match="restoration interrupted"),
        ):
            ParquetMarketDataStore(database)
    elif stage == "after_delete_commit":
        # A stale Parquet must never resurrect the last row of a committed deletion.
        parquet.write_bytes(previous_snapshot)
        with (
            _fail_snapshot_publication(parquet),
            pytest.raises(RuntimeError, match="publish failed"),
        ):
            ParquetMarketDataStore(database)
    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", bar.session, bar.session) == ()
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", bar.session, bar.session) == ()


def test_startup_rebuilds_stale_parquet_from_nonempty_catalog(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    original = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        store.put([original])
    parquet.write_bytes(b"snapshot from an interrupted transaction")

    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", original.session, original.session) == (original,)
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", original.session, original.session) == (original,)


def test_existing_catalog_refreshes_its_parquet_snapshot(tmp_path):
    database = tmp_path / "market.duckdb"
    with ParquetMarketDataStore(database):
        pass

    connection = duckdb.connect(str(database))
    connection.execute(
        """INSERT INTO daily_bars (symbol, session, open, high, low, close, volume,
           provider, license) VALUES
           ('SPY', '2024-01-02', 100, 102, 99, 101, 50, 'provider', 'license')"""
    )
    connection.close()

    with ParquetMarketDataStore(database) as store:
        migrated = store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))
        assert len(migrated) == 1
        assert migrated[0].corporate_actions_status == "unknown"
        assert migrated[0].corporate_action_events == ()
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        assert len(store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))) == 1


def test_empty_catalog_recovers_nonempty_parquet_snapshot(tmp_path):
    database = tmp_path / "market.duckdb"
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")
    with ParquetMarketDataStore(database) as store:
        store.put([bar])

    connection = duckdb.connect(str(database))
    connection.execute("DELETE FROM daily_bars")
    connection.close()

    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", bar.session, bar.session) == (bar,)


def test_failed_parquet_recovery_preserves_snapshot_for_retry(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    invalid_snapshot = b"not a parquet file"
    parquet.write_bytes(invalid_snapshot)

    for _ in range(2):
        with pytest.raises(duckdb.Error):
            ParquetMarketDataStore(database)
        assert parquet.read_bytes() == invalid_snapshot


def test_nested_store_open_fails_fast_without_poisoning_the_outer_store(tmp_path):
    database = tmp_path / "market.duckdb"
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "p", "l")

    with ParquetMarketDataStore(database) as store:
        store.put([bar])
        with pytest.raises(RuntimeError, match="nested market-data store opens"):
            ParquetMarketDataStore(database)
        assert store.get_daily("SPY", bar.session, bar.session) == (bar,)

    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", bar.session, bar.session) == (bar,)


def test_store_instances_serialize_database_and_snapshot_access(tmp_path):
    database = tmp_path / "market.duckdb"
    first_opened = Event()
    release_first = Event()
    second_waiting_for_lock = Event()
    second_opened = Event()
    errors = []

    real_flock = storage.fcntl.flock

    def track_second_lock_attempt(descriptor, operation):
        if current_thread().name == "second-market-store":
            second_waiting_for_lock.set()
        return real_flock(descriptor, operation)

    def hold_first_store():
        try:
            with ParquetMarketDataStore(database):
                first_opened.set()
                if not release_first.wait(5):
                    errors.append(TimeoutError("first store was not released"))
        except Exception as error:
            errors.append(error)

    def open_second_store():
        try:
            with ParquetMarketDataStore(database):
                second_opened.set()
        except Exception as error:
            errors.append(error)

    with patch("quantlab_core.storage.fcntl.flock", side_effect=track_second_lock_attempt):
        first = Thread(target=hold_first_store, name="first-market-store")
        first.start()
        assert first_opened.wait(5)

        second = Thread(target=open_second_store, name="second-market-store")
        second.start()
        try:
            assert second_waiting_for_lock.wait(5)
            assert not second_opened.wait(0.1)
        finally:
            release_first.set()

        assert second_opened.wait(5)
        first.join(5)
        second.join(5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
