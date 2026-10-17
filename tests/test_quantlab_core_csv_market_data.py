from datetime import date

import pytest
from quantlab_core import CsvDailyMarketDataProvider, ParquetMarketDataStore, ingest_daily

HEADER = "session,symbol,open,high,low,close,volume"


def test_csv_provider_sorts_filters_and_ingests_validated_bars(tmp_path):
    source = tmp_path / "bars.csv"
    source.write_text(
        HEADER
        + ",adjusted_open,adjusted_high,adjusted_low,adjusted_close,adjusted_volume,"
        + "dividend_cash,split_factor\n"
        + "2024-01-03,SPY,101,103,100,102,12,100,102,99,101,11,0.5,2\n"
        + "2024-01-02,QQQ,50,51,49,50,8\n"
        + "2024-01-02,SPY,99,102,98,101,10\n",
        encoding="utf-8",
    )
    provider = CsvDailyMarketDataProvider(source, provider="My export", license="User supplied")
    bars = provider.get_daily("spy", date(2024, 1, 2), date(2024, 1, 3))

    assert [bar.session for bar in bars] == [date(2024, 1, 2), date(2024, 1, 3)]
    assert bars[1].adjusted_close == 101
    assert bars[1].dividend_cash == 0.5
    assert bars[1].split_factor == 2
    assert all(bar.provider == "My export" and bar.license == "User supplied" for bar in bars)
    assert all(bar.data_origin == "operator_csv" for bar in bars)

    with ParquetMarketDataStore(tmp_path / "market.duckdb") as store:
        stored = ingest_daily(provider, store, "SPY", bars[0].session, bars[-1].session)
    assert stored == bars


@pytest.mark.parametrize(
    "contents",
    [
        "session,symbol,open,high,low,close\n2024-01-02,SPY,1,1,1,1\n",
        HEADER + "\n2024-01-02,SPY,1,1,1,1,1\n2024-01-02,SPY,1,1,1,1,1\n",
        HEADER + "\n2024-01-02,SPY,1,broken,1,1,1\n",
    ],
)
def test_csv_provider_rejects_missing_headers_duplicate_and_invalid_rows(tmp_path, contents):
    source = tmp_path / "bad.csv"
    source.write_text(contents, encoding="utf-8")
    provider = CsvDailyMarketDataProvider(source, provider="source", license="label")
    with pytest.raises(ValueError):
        provider.get_daily("SPY", date(2024, 1, 1), date(2024, 1, 3))


@pytest.mark.parametrize("provider,license", [("", "label"), ("source", " ")])
def test_csv_provider_requires_explicit_provenance(tmp_path, provider, license):
    with pytest.raises(ValueError):
        CsvDailyMarketDataProvider(tmp_path / "bars.csv", provider=provider, license=license)
