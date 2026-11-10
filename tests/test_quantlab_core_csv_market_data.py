import csv
from datetime import date
from unittest.mock import patch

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


def test_csv_provider_reports_safe_line_and_reason_without_path_or_cell_contents(tmp_path):
    source = tmp_path / "private-path.csv"
    private_value = "private-cell-value\ncontinued"
    source.write_text(
        HEADER + f'\n2024-01-02,SPY,10,"{private_value}",9,11,100\n',
        encoding="utf-8",
    )
    provider = CsvDailyMarketDataProvider(source, provider="source", license="label")

    with pytest.raises(ValueError) as error:
        provider.get_daily("SPY", date(2024, 1, 1), date(2024, 1, 3))

    assert str(error.value) == (
        "invalid daily-bars CSV record ending at line 3: invalid numeric value"
    )
    assert private_value not in str(error.value)
    assert str(source) not in str(error.value)


def test_csv_provider_does_not_report_stale_line_for_parser_errors(tmp_path):
    source = tmp_path / "malformed.csv"
    source.write_text(HEADER + "\n", encoding="utf-8")

    class BrokenCsvReader:
        fieldnames = HEADER.split(",")
        line_num = 1

        def __iter__(self):
            raise csv.Error("malformed")

    reader = BrokenCsvReader()
    provider = CsvDailyMarketDataProvider(source, provider="source", license="label")

    with patch("quantlab_core.market_data.csv.DictReader", return_value=reader):
        with pytest.raises(ValueError) as error:
            provider.get_daily("SPY", date(2024, 1, 1), date(2024, 1, 3))

    assert str(error.value) == "invalid daily-bars CSV: malformed CSV"
    assert "line" not in str(error.value)


@pytest.mark.parametrize("provider,license", [("", "label"), ("source", " ")])
def test_csv_provider_requires_explicit_provenance(tmp_path, provider, license):
    with pytest.raises(ValueError):
        CsvDailyMarketDataProvider(tmp_path / "bars.csv", provider=provider, license=license)
