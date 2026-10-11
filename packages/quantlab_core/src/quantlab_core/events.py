"""Scheduled rebalance events built from baseline forecasts."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isclose, isfinite

import polars as pl

from .allocation import equal_weight_targets
from .calendar import next_xnys_session, xnys_sessions
from .market_data import _symbol


@dataclass(frozen=True)
class SymbolSignal:
    symbol: str
    expected_absolute_return_5d: float
    expected_benchmark_return_5d: float
    expected_excess_return_5d: float


@dataclass(frozen=True)
class RebalanceEvent:
    signal_session: date
    execution_session: date
    signals: tuple[SymbolSignal, ...]
    weights: dict[str, float]
    cash_weight: float


def weekly_rebalance_sessions(start: date, end: date) -> tuple[date, ...]:
    """Return each ISO week's final XNYS session within the inclusive range."""
    if (
        not isinstance(start, date)
        or isinstance(start, datetime)
        or not isinstance(end, date)
        or isinstance(end, datetime)
    ):
        raise TypeError("start and end must be dates")
    if start > end:
        raise ValueError("start must be on or before end")
    sessions = xnys_sessions(start - timedelta(days=7), end + timedelta(days=7))
    rebalance_dates = []
    for index, session in enumerate(sessions[:-1]):
        if start <= session <= end and session.isocalendar()[:2] != sessions[
            index + 1
        ].isocalendar()[:2]:
            rebalance_dates.append(session)
    return tuple(rebalance_dates)


def build_rebalance_events(
    predictions: pl.DataFrame,
    start: date,
    end: date,
    threshold: float = 0.0,
    max_weight: float = 0.20,
) -> tuple[RebalanceEvent, ...]:
    """Build weekly next-session targets from T030 forecast rows."""
    if not isinstance(predictions, pl.DataFrame):
        raise TypeError("predictions must be a Polars DataFrame")
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not isfinite(threshold)
    ):
        raise ValueError("threshold must be finite")
    empty_targets = equal_weight_targets((), max_weight)
    required = {
        "session",
        "symbol",
        "expected_absolute_return_5d",
        "expected_benchmark_return_5d",
        "expected_excess_return_5d",
    }
    missing = required - set(predictions.columns)
    if missing:
        names = ", ".join(sorted(missing))
        raise ValueError(f"missing required prediction columns: {names}")

    by_session: dict[date, list[SymbolSignal]] = {}
    seen: set[tuple[date, str]] = set()
    prediction_sessions: set[date] = set()
    for row in predictions.select(sorted(required)).iter_rows(named=True):
        session = row["session"]
        if not isinstance(session, date) or isinstance(session, datetime):
            raise ValueError("prediction sessions must be dates")
        prediction_sessions.add(session)
        if not isinstance(row["symbol"], str):
            raise ValueError("prediction symbols must be ticker strings")
        symbol = _symbol(row["symbol"])
        key = (session, symbol)
        if key in seen:
            raise ValueError("prediction symbol/session keys must be unique")
        seen.add(key)
        absolute = row["expected_absolute_return_5d"]
        benchmark = row["expected_benchmark_return_5d"]
        excess = row["expected_excess_return_5d"]
        try:
            valid = all(
                value is not None and not isinstance(value, bool) and isfinite(value)
                for value in (absolute, benchmark, excess)
            )
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError("prediction returns must be finite")
        if not isclose(
            excess, absolute - benchmark, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError(
                "expected excess return must equal absolute minus benchmark return"
            )
        if absolute > threshold:
            by_session.setdefault(session, []).append(
                SymbolSignal(symbol, absolute, benchmark, excess)
            )

    if prediction_sessions:
        available_sessions = set(
            xnys_sessions(min(prediction_sessions), max(prediction_sessions))
        )
        if prediction_sessions - available_sessions:
            raise ValueError("prediction sessions must be XNYS sessions")

    scheduled = weekly_rebalance_sessions(start, end)
    events = []
    for session in scheduled:
        signals = tuple(
            sorted(by_session.get(session, ()), key=lambda signal: signal.symbol)
        )
        targets = (
            equal_weight_targets((signal.symbol for signal in signals), max_weight)
            if signals
            else empty_targets
        )
        events.append(
            RebalanceEvent(
                session,
                next_xnys_session(session),
                signals,
                targets.weights,
                targets.cash_weight,
            )
        )
    return tuple(events)
