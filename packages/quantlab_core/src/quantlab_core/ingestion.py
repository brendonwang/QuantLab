"""Incremental ingestion of daily market data."""

from dataclasses import replace
from datetime import date
from typing import Protocol

from .calendar import xnys_sessions
from .market_data import DailyOHLCV, _symbol, _validate_rights_review_json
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
    rights_review_json: str | None = None,
) -> tuple[DailyOHLCV, ...]:
    """Fetch missing sessions or refresh the full requested range.

    Providers marked ``requires_full_range_refresh`` force a full refresh so
    late corporate-action revisions can replace older stored action fields.

    This low-level helper does not enforce provider terms or require a rights
    attestation before writing fetched bars to the supplied store. When supplied,
    the canonical review JSON is copied as opaque provenance metadata; it does
    not establish legal clearance.
    """
    if not isinstance(refresh_existing, bool):
        raise ValueError("refresh_existing must be a boolean")
    provider_refresh = getattr(provider, "requires_full_range_refresh", False)
    if not isinstance(provider_refresh, bool):
        raise ValueError("provider full-range refresh marker must be a boolean")
    refresh_existing = refresh_existing or provider_refresh
    _validate_rights_review_json(rights_review_json)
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
        if any(
            not isinstance(label, str) or not label.strip()
            for bar in bars
            for label in (bar.provider, bar.license)
        ):
            raise ValueError("provider bars must identify their provider and license")
        if len({bar.session for bar in bars}) != len(bars):
            raise ValueError("provider returned duplicate daily bars")
        return bars

    bars = fetch(fetch_start)
    if rights_review_json is not None:
        bars = tuple(replace(bar, rights_review_json=rights_review_json) for bar in bars)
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
    refresh_for_actions = latest is not None and revised_actions
    if refresh_for_actions and fetch_start > start:
        bars = fetch(start)
        if rights_review_json is not None:
            bars = tuple(replace(bar, rights_review_json=rights_review_json) for bar in bars)
    if refresh_existing or refresh_for_actions:
        store.replace_range(
            ticker, start, end, bars, require_matching_provenance=not refresh_existing
        )
    else:
        store.put(bars)
    return store.get_daily(symbol, start, end)
