"""Incremental ingestion of daily market data."""

from datetime import date
from typing import Protocol

from .calendar import xnys_sessions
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
    *,
    refresh_existing: bool = False,
) -> tuple[DailyOHLCV, ...]:
    """Fetch missing sessions or explicitly refresh the full requested range.

    This low-level helper does not enforce provider terms or require a rights
    attestation before writing fetched bars to the supplied store.
    """
    if not isinstance(refresh_existing, bool):
        raise ValueError("refresh_existing must be a boolean")
    existing = store.get_daily(symbol, start, end)
    ticker = _symbol(symbol)
    latest = existing[-1].session if existing else None
    by_session = {bar.session: bar for bar in existing}
    missing = set(xnys_sessions(start, end)) - by_session.keys()
    fetch_starts = list(missing)
    if latest is not None:
        fetch_starts.append(latest)
    if refresh_existing:
        fetch_start = start
    else:
        fetch_start = min(fetch_starts) if fetch_starts else start

    def fetch(first: date) -> tuple[DailyOHLCV, ...]:
        bars = tuple(provider.get_daily(symbol, first, end))
        if any(
            not isinstance(bar, DailyOHLCV)
            or bar.symbol != ticker
            or not first <= bar.session <= end
            for bar in bars
        ):
            raise ValueError(
                "provider returned invalid bars or bars outside the requested symbol/range"
            )
        if len({bar.session for bar in bars}) != len(bars):
            raise ValueError("provider returned duplicate daily bars")
        return bars

    bars = fetch(fetch_start)
    revised_actions = False
    for bar in bars:
        stored = by_session.get(bar.session)
        bar_has_action = bar.dividend_cash != 0 or bar.split_factor != 1
        if stored is None:
            revised_actions |= bar_has_action
        elif (stored.dividend_cash, stored.split_factor) != (
            bar.dividend_cash,
            bar.split_factor,
        ):
            revised_actions |= (
                bar_has_action or stored.dividend_cash != 0 or stored.split_factor != 1
            )
    if latest is not None and revised_actions and fetch_start > start:
        bars = fetch(start)
    store.put(bars)
    return store.get_daily(symbol, start, end)
