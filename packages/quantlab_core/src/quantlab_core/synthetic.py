"""Deterministic, locally generated daily market data."""

import hashlib
from datetime import date, datetime
from typing import Iterable

from .market_data import DailyOHLCV, _symbol


def synthetic_daily_bars(
    symbols: Iterable[str], sessions: Iterable[date], seed: int = 0
) -> tuple[DailyOHLCV, ...]:
    """Generate reproducible raw OHLCV bars without external data access."""
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("seed must be an int")
    tickers = tuple(_symbol(symbol) for symbol in symbols)
    if len(set(tickers)) != len(tickers):
        raise ValueError("symbols must be unique")
    dates = tuple(sessions)
    if any(not isinstance(session, date) or isinstance(session, datetime) for session in dates):
        raise ValueError("sessions must be dates")
    if len(set(dates)) != len(dates):
        raise ValueError("sessions must be unique")

    bars = []
    for symbol in sorted(tickers):
        price = (
            10_000
            + int.from_bytes(hashlib.sha256(f"{seed}:{symbol}".encode()).digest()[:4], "big")
            % 90_000
        )
        for session in sorted(dates):
            digest = hashlib.sha256(f"{seed}:{symbol}:{session.isoformat()}".encode()).digest()
            change = int.from_bytes(digest[:2], "big") % 401 - 200
            opening = price
            closing = max(1, opening + change)
            high = max(opening, closing) + int.from_bytes(digest[2:4], "big") % 101
            low = max(1, min(opening, closing) - int.from_bytes(digest[4:6], "big") % 101)
            volume = int.from_bytes(digest[6:10], "big") % 10_000_001
            bars.append(
                DailyOHLCV(
                    symbol,
                    session,
                    opening / 100,
                    high / 100,
                    low / 100,
                    closing / 100,
                    volume,
                    "synthetic",
                    "generated",
                    data_origin="synthetic_generated",
                    corporate_actions_status="verified",
                )
            )
            price = closing
    return tuple(bars)
