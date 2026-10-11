from datetime import date

import duckdb
import pytest
from quantlab_core import DailyOHLCV, ParquetMarketDataStore


def test_parquet_store_round_trips_metadata_and_rejects_conflicts(tmp_path):
    database = tmp_path / "market.duckdb"
    bar = DailyOHLCV("spy", date(2024, 1, 2), 100, 102, 99, 101, 50, "provider", "license")

    with ParquetMarketDataStore(database) as store:
        store.put([bar])
        store.put([bar])
        assert store.get_daily("SPY", date(2024, 1, 1), date(2024, 1, 3)) == (bar,)
        with pytest.raises(ValueError, match="conflicts"):
            store.put(
                [DailyOHLCV("SPY", bar.session, 100, 103, 99, 101, 50, "provider", "license")]
            )

    parquet = database.with_suffix(".parquet")
    assert parquet.exists()
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        assert store.get_daily("SPY", bar.session, bar.session) == (bar,)


def test_parquet_store_rejects_duplicate_batch_keys(tmp_path):
    bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50)
    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        with pytest.raises(ValueError, match="unique"):
            store.put([bar, bar])


def test_existing_catalog_refreshes_its_parquet_snapshot(tmp_path):
    database = tmp_path / "market.duckdb"
    with ParquetMarketDataStore(database):
        pass

    connection = duckdb.connect(str(database))
    connection.execute(
        """INSERT INTO daily_bars VALUES
           ('SPY', '2024-01-02', 100, 102, 99, 101, 50, 'provider', 'license')"""
    )
    connection.close()

    with ParquetMarketDataStore(database) as store:
        assert len(store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))) == 1
    database.unlink()
    with ParquetMarketDataStore(database) as store:
        assert len(store.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))) == 1


def test_failed_parquet_recovery_preserves_snapshot_for_retry(tmp_path):
    database = tmp_path / "market.duckdb"
    parquet = database.with_suffix(".parquet")
    invalid_snapshot = b"not a parquet file"
    parquet.write_bytes(invalid_snapshot)

    for _ in range(2):
        with pytest.raises(duckdb.Error):
            ParquetMarketDataStore(database)
        assert parquet.read_bytes() == invalid_snapshot
