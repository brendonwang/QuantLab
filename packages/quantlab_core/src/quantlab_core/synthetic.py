"""Deterministic, locally generated daily market data."""

import hashlib
import json
import math
from datetime import date, datetime
from typing import Iterable

from .market_data import DailyOHLCV, _symbol

_SYNTHETIC_GENERATOR_ID = "quantlab_core.verifiable_synthetic_daily_bars"
_SYNTHETIC_GENERATOR_VERSION = 4


def _synthetic_provenance_json(seed: int) -> str:
    return json.dumps(
        {
            "generator_id": _SYNTHETIC_GENERATOR_ID,
            "generator_version": _SYNTHETIC_GENERATOR_VERSION,
            "seed": seed,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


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


def _verifiable_open_cents(seed: int, symbol: str, session: date) -> int:
    base_digest = hashlib.sha256(f"verifiable-base:{seed}:{symbol}".encode()).digest()
    phase_digest = hashlib.sha256(f"verifiable-phase:{seed}:{symbol}".encode()).digest()
    base_cents = 10_000 + int.from_bytes(base_digest[:4], "big") % 90_000
    session_offset = session.toordinal() - date(2024, 1, 1).toordinal()
    slow_phase = int.from_bytes(phase_digest[:2], "big") % 360
    fast_phase = int.from_bytes(phase_digest[2:4], "big") % 90

    def triangle(position: int, period: int, amplitude_cents: int) -> int:
        phase = position % period
        half_period = period // 2
        rising = phase if phase <= half_period else period - phase
        return rising * (2 * amplitude_cents) // half_period - amplitude_cents

    jitter_digest = hashlib.sha256(
        f"verifiable-open-jitter:{seed}:{symbol}:{session.isoformat()}".encode()
    ).digest()
    jitter = int.from_bytes(jitter_digest[:2], "big") % 21 - 10
    level_cents = (
        base_cents
        + session_offset // 4
        + triangle(session_offset + slow_phase, 360, 300)
        + triangle(session_offset + fast_phase, 90, 75)
        + jitter
    )
    return max(1, level_cents)


def verifiable_synthetic_daily_bars(
    symbols: Iterable[str], sessions: Iterable[date], seed: int = 0
) -> tuple[DailyOHLCV, ...]:
    """Generate stateless bars with provenance that can be verified one row at a time."""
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
        for session in sorted(dates):
            opening = _verifiable_open_cents(seed, symbol, session)
            session_key = f"verifiable-bar:{seed}:{symbol}:{session.isoformat()}"
            change_digest = hashlib.sha256(f"{session_key}:close".encode()).digest()
            high_digest = hashlib.sha256(f"{session_key}:high".encode()).digest()
            low_digest = hashlib.sha256(f"{session_key}:low".encode()).digest()
            volume_digest = hashlib.sha256(f"{session_key}:volume".encode()).digest()
            change = int.from_bytes(change_digest[:2], "big") % 401 - 200
            closing = max(1, opening + change)
            high = max(opening, closing) + int.from_bytes(high_digest[:2], "big") % 101
            low = max(1, min(opening, closing) - int.from_bytes(low_digest[:2], "big") % 101)
            volume = int.from_bytes(volume_digest[:4], "big") % 10_000_001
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
                    adjusted_open=opening / 100,
                    adjusted_high=high / 100,
                    adjusted_low=low / 100,
                    adjusted_close=closing / 100,
                    adjusted_volume=volume,
                    data_origin="synthetic_generated",
                    corporate_actions_status="verified",
                    synthetic_provenance_json=_synthetic_provenance_json(seed),
                )
            )
    return tuple(bars)


def is_verified_synthetic_bar(bar: DailyOHLCV) -> bool:
    """Verify that a synthetic label names data generated by this exact generator."""
    if not isinstance(bar, DailyOHLCV) or not isinstance(
        bar.synthetic_provenance_json, str
    ):
        return False
    try:
        provenance = json.loads(bar.synthetic_provenance_json)
        canonical = json.dumps(
            provenance,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return False
    if (
        not isinstance(provenance, dict)
        or canonical != bar.synthetic_provenance_json
        or set(provenance) != {"generator_id", "generator_version", "seed"}
        or provenance["generator_id"] != _SYNTHETIC_GENERATOR_ID
        or type(provenance["generator_version"]) is not int
        or provenance["generator_version"] != _SYNTHETIC_GENERATOR_VERSION
        or type(provenance["seed"]) is not int
        or bar.provider != "synthetic"
        or bar.license != "generated"
        or bar.data_origin != "synthetic_generated"
        or bar.corporate_actions_status != "verified"
        or bar.rights_review_json is not None
        or bar.dividend_cash != 0
        or bar.split_factor != 1
        or bar.corporate_action_events
    ):
        return False
    try:
        expected = verifiable_synthetic_daily_bars(
            (bar.symbol,), (bar.session,), provenance["seed"]
        )[0]
    except (TypeError, ValueError, OverflowError):
        return False

    def raw_ohlcv_values(item: DailyOHLCV) -> tuple[str, ...] | None:
        values = (item.open, item.high, item.low, item.close, item.volume)
        if any(isinstance(value, bool) for value in values):
            return None
        try:
            if not all(math.isfinite(value) for value in values):
                return None
            return tuple(float(value).hex() for value in values)
        except (OverflowError, TypeError, ValueError):
            return None

    expected_raw_ohlcv = raw_ohlcv_values(expected)
    if expected_raw_ohlcv is None or raw_ohlcv_values(bar) != expected_raw_ohlcv:
        return False
    adjusted_ohlc = (
        bar.adjusted_open,
        bar.adjusted_high,
        bar.adjusted_low,
        bar.adjusted_close,
    )
    if any(value is not None for value in adjusted_ohlc) and (
        tuple(_canonical_number(value) for value in adjusted_ohlc)
        != expected_raw_ohlcv[:4]
    ):
        return False
    if bar.adjusted_volume is not None and (
        _canonical_number(bar.adjusted_volume) != expected_raw_ohlcv[4]
    ):
        return False
    return True


def _canonical_number(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    try:
        if not math.isfinite(value):
            return None
        return float(value).hex()
    except (OverflowError, TypeError, ValueError):
        return None
