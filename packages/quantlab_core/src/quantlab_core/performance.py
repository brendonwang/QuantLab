"""Backtest performance and adjusted-close benchmark analysis."""

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite, sqrt
from statistics import mean, stdev
from typing import Iterable

from .backtest import HistoricalBacktestResult
from .calendar import is_xnys_session
from .market_data import DailyOHLCV


def _positive_finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be finite and positive")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite and positive") from exc
    if not isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be finite and positive")
    return number


@dataclass(frozen=True)
class PerformanceMetrics:
    total_return: float
    annualized_return: float | None
    annualized_volatility: float | None
    sharpe_ratio: float | None
    max_drawdown: float


@dataclass(frozen=True)
class EquityPoint:
    session: date
    equity: float


@dataclass(frozen=True)
class BacktestPerformance:
    strategy: PerformanceMetrics
    benchmark: PerformanceMetrics
    benchmark_equity: tuple[EquityPoint, ...]


def _metrics(equities: tuple[float, ...]) -> PerformanceMetrics:
    try:
        equities = tuple(_positive_finite(value, "equity") for value in equities)
    except ValueError as exc:
        raise ValueError("equity series must contain finite positive values") from exc
    if not equities:
        raise ValueError("equity series must contain finite positive values")
    total_return = equities[-1] / equities[0] - 1
    periods = len(equities) - 1
    try:
        annualized_return = (
            (equities[-1] / equities[0]) ** (252 / periods) - 1 if periods else None
        )
    except OverflowError as exc:
        raise ValueError("annualized return must be finite") from exc
    returns = tuple(current / previous - 1 for previous, current in zip(equities, equities[1:]))
    if any(not isfinite(value) for value in (total_return, *returns)):
        raise ValueError("computed returns must be finite")
    if len(returns) < 2:
        volatility = sharpe = None
    else:
        daily_std = stdev(returns)
        if daily_std:
            volatility = daily_std * sqrt(252)
            sharpe = mean(returns) / daily_std * sqrt(252)
        else:
            volatility = sharpe = None
    peak = equities[0]
    drawdown = 0.0
    for value in equities:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    values = (annualized_return, volatility, sharpe, drawdown)
    if any(value is not None and not isfinite(value) for value in values):
        raise ValueError("computed performance metrics must be finite")
    return PerformanceMetrics(total_return, annualized_return, volatility, sharpe, drawdown)


def analyze_backtest(
    result: HistoricalBacktestResult, benchmark_bars: Iterable[DailyOHLCV]
) -> BacktestPerformance:
    """Compare snapshot equity with SPY adjusted-close buy-and-hold equity."""
    if not isinstance(result, HistoricalBacktestResult):
        raise TypeError("result must be a HistoricalBacktestResult")
    snapshots = result.daily
    if not snapshots:
        raise ValueError("backtest must contain at least one daily snapshot")
    sessions = tuple(snapshot.session for snapshot in snapshots)
    if (
        any(
            not isinstance(session, date)
            or isinstance(session, datetime)
            or not is_xnys_session(session)
            for session in sessions
        )
        or sessions != tuple(sorted(set(sessions)))
    ):
        raise ValueError("snapshot sessions must be unique ordered XNYS sessions")
    strategy_values = tuple(snapshot.equity for snapshot in snapshots)
    strategy_metrics = _metrics(strategy_values)

    by_session = {}
    for bar in benchmark_bars:
        if not isinstance(bar, DailyOHLCV):
            raise TypeError("benchmark_bars must contain DailyOHLCV records")
        if bar.symbol != "SPY":
            raise ValueError("benchmark bars must be for SPY")
        if (
            not isinstance(bar.session, date)
            or isinstance(bar.session, datetime)
            or not is_xnys_session(bar.session)
        ):
            raise ValueError("benchmark sessions must be XNYS sessions")
        if bar.session in by_session:
            raise ValueError("benchmark bars must have unique sessions")
        if bar.adjusted_close is None:
            raise ValueError("SPY adjusted_close is required")
        by_session[bar.session] = _positive_finite(
            bar.adjusted_close, "SPY adjusted_close"
        )

    missing = set(sessions) - by_session.keys()
    if missing:
        raise ValueError(f"missing SPY benchmark bars for {', '.join(map(str, sorted(missing)))}")
    first_close = by_session[sessions[0]]
    benchmark_equity = tuple(
        EquityPoint(session, strategy_values[0] * by_session[session] / first_close)
        for session in sessions
    )
    benchmark_values = tuple(point.equity for point in benchmark_equity)
    return BacktestPerformance(
        strategy_metrics, _metrics(benchmark_values), benchmark_equity
    )
