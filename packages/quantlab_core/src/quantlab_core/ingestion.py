"""Incremental ingestion of daily market data."""

from datetime import date
from typing import Protocol

from .market_data import DailyOHLCV, _symbol
from .storage import ParquetMarketDataStore


class DailyMarketDataProvider(Protocol):
    def get_daily(self, symbol: str, start: date, end: date) -> tuple[DailyOHLCV, ...]: ...


def ingest_daily(
    provider: DailyMarketDataProvider,
    store: ParquetMarketDataStore,
    symbol: str,
    start: date,
    end: date,
) -> tuple[DailyOHLCV, ...]:
    """Fetch the initial range or stored tail, overlapping the latest stored session."""
    existing = store.get_daily(symbol, start, end)
    # shortcut: repairs the tail only; add calendar-based gap backfills when available.
    fetch_start = existing[-1].session if existing else start
    bars = tuple(provider.get_daily(symbol, fetch_start, end))
    ticker = _symbol(symbol)
    if any(
        not isinstance(bar, DailyOHLCV)
        or bar.symbol != ticker
        or not fetch_start <= bar.session <= end
        for bar in bars
    ):
        raise ValueError(
            "provider returned invalid bars or bars outside the requested symbol/range"
        )
    if len({bar.session for bar in bars}) != len(bars):
        raise ValueError("provider returned duplicate daily bars")
    latest = existing[-1].session if existing else None
    if latest is not None and any(
        bar.session > latest and (bar.dividend_cash != 0 or bar.split_factor != 1) for bar in bars
    ):
        bars = tuple(provider.get_daily(symbol, start, end))
        if any(
            not isinstance(bar, DailyOHLCV)
            or bar.symbol != ticker
            or not start <= bar.session <= end
            for bar in bars
        ) or len({bar.session for bar in bars}) != len(bars):
            raise ValueError(
                "provider returned invalid bars or bars outside the requested symbol/range"
            )
    store.put(bars)
    return store.get_daily(symbol, start, end)
