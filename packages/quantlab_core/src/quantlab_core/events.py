"""Scheduled rebalance events built from baseline forecasts."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import fsum, isclose, isfinite
from numbers import Real
from types import MappingProxyType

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
class OptimizerDiagnostics:
    expected_return_5d: float
    expected_risk_5d: float
    turnover_fraction: float | None
    estimated_cost_fraction: float | None
    actual_sector_exposure: Mapping[str, float] | None = None
    target_sector_exposure: Mapping[str, float] | None = None
    sector_classifications: Mapping[str, Mapping[str, float]] | None = None

    def __post_init__(self) -> None:
        for name in ("expected_return_5d", "expected_risk_5d"):
            raw = getattr(self, name)
            if isinstance(raw, bool) or not isinstance(raw, Real):
                raise ValueError(f"{name} must be finite")
            try:
                value = float(raw)
            except OverflowError as exc:
                raise ValueError(f"{name} must be finite") from exc
            if not isfinite(value) or (name == "expected_risk_5d" and value < 0):
                raise ValueError(f"{name} must be finite and nonnegative when applicable")
            object.__setattr__(self, name, value)
        for name in ("turnover_fraction", "estimated_cost_fraction"):
            raw = getattr(self, name)
            if raw is None:
                continue
            if isinstance(raw, bool) or not isinstance(raw, Real):
                raise ValueError(f"{name} must be finite and nonnegative")
            try:
                value = float(raw)
            except OverflowError as exc:
                raise ValueError(f"{name} must be finite and nonnegative") from exc
            if not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
            object.__setattr__(self, name, value)
        for name in ("actual_sector_exposure", "target_sector_exposure"):
            raw = getattr(self, name)
            if raw is None:
                continue
            if not isinstance(raw, Mapping):
                raise ValueError(f"{name} must be a mapping")
            exposure = {}
            for sector, fraction in raw.items():
                if not isinstance(sector, str) or not sector or sector != sector.strip():
                    raise ValueError(f"{name} must use non-empty sector names")
                if isinstance(fraction, bool) or not isinstance(fraction, Real):
                    raise ValueError(f"{name} values must be finite weights in [0, 1]")
                try:
                    value = float(fraction)
                except OverflowError as exc:
                    raise ValueError(f"{name} values must be finite weights in [0, 1]") from exc
                if not isfinite(value) or not 0 <= value <= 1:
                    raise ValueError(f"{name} values must be finite weights in [0, 1]")
                exposure[sector] = value
            if fsum(exposure.values()) > 1 + 1e-9:
                raise ValueError(f"{name} must sum to at most one")
            object.__setattr__(self, name, MappingProxyType(dict(sorted(exposure.items()))))
        if self.sector_classifications is not None:
            if not isinstance(self.sector_classifications, Mapping):
                raise ValueError("sector_classifications must be a mapping")
            classifications = {}
            for raw_symbol, raw_sectors in self.sector_classifications.items():
                if not isinstance(raw_symbol, str):
                    raise ValueError("sector_classifications must use ticker keys")
                symbol = _symbol(raw_symbol)
                if symbol in classifications or not isinstance(raw_sectors, Mapping):
                    raise ValueError("sector_classifications must map tickers to sector weights")
                sectors = {}
                for sector, raw_fraction in raw_sectors.items():
                    if (
                        not isinstance(sector, str)
                        or not sector
                        or sector != sector.strip()
                        or isinstance(raw_fraction, bool)
                        or not isinstance(raw_fraction, Real)
                    ):
                        raise ValueError("sector weights must be finite fractions in [0, 1]")
                    try:
                        fraction = float(raw_fraction)
                    except OverflowError as exc:
                        raise ValueError(
                            "sector weights must be finite fractions in [0, 1]"
                        ) from exc
                    if not isfinite(fraction) or not 0 <= fraction <= 1:
                        raise ValueError("sector weights must be finite fractions in [0, 1]")
                    sectors[sector] = fraction
                if fsum(sectors.values()) > 1 + 1e-9:
                    raise ValueError("sector_classifications must sum to at most one per ticker")
                classifications[symbol] = MappingProxyType(dict(sorted(sectors.items())))
            object.__setattr__(
                self,
                "sector_classifications",
                MappingProxyType(dict(sorted(classifications.items()))),
            )


@dataclass(frozen=True)
class RebalanceEvent:
    signal_session: date
    execution_session: date
    signals: tuple[SymbolSignal, ...]
    weights: dict[str, float]
    cash_weight: float
    actual_weights: Mapping[str, float] | None = None
    actual_cash_weight: float | None = None
    optimizer_diagnostics: OptimizerDiagnostics | None = None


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
