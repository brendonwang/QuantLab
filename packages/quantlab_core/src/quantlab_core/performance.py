"""Backtest performance and adjusted-close benchmark analysis."""

from dataclasses import dataclass
from datetime import date, datetime
from math import fsum, isfinite, sqrt
from statistics import mean, stdev
from typing import Iterable

from .backtest import HistoricalBacktestResult
from .calendar import is_xnys_session, next_xnys_session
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
    sortino_ratio: float | None = None
    calmar_ratio: float | None = None
    turnover: float = 0.0
    exposure: float = 1.0
    profit_loss: float = 0.0
    win_rate: float | None = None


@dataclass(frozen=True)
class EquityPoint:
    session: date
    equity: float


@dataclass(frozen=True)
class BacktestPerformance:
    strategy: PerformanceMetrics
    benchmark: PerformanceMetrics
    benchmark_equity: tuple[EquityPoint, ...]
    benchmark_relative_return: float = 0.0
    tracking_error: float | None = None
    information_ratio: float | None = None


def _metrics(
    equities: tuple[float, ...],
    *,
    cash: tuple[float, ...] | None = None,
    turnover: float = 0.0,
    profit_loss: float | None = None,
    win_rate: float | None = None,
) -> PerformanceMetrics:
    try:
        equities = tuple(_positive_finite(value, "equity") for value in equities)
    except ValueError as exc:
        raise ValueError("equity series must contain finite positive values") from exc
    if not equities:
        raise ValueError("equity series must contain finite positive values")
    total_return = equities[-1] / equities[0] - 1
    periods = len(equities) - 1
    try:
        # This field is a CAGR: 252 XNYS sessions per year over len(equities)-1 periods.
        annualized_return = (equities[-1] / equities[0]) ** (252 / periods) - 1 if periods else None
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
    downside = sqrt(mean(min(value, 0.0) ** 2 for value in returns)) if returns else 0.0
    sortino = mean(returns) / downside * sqrt(252) if len(returns) >= 2 and downside > 0 else None
    peak = equities[0]
    drawdown = 0.0
    for value in equities:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    calmar = (
        annualized_return / abs(drawdown)
        if annualized_return is not None and drawdown < 0
        else None
    )
    exposure = (
        mean((equity - cash_value) / equity for equity, cash_value in zip(equities, cash))
        if cash is not None
        else 1.0
    )
    values = (annualized_return, volatility, sharpe, drawdown, sortino, calmar, turnover, exposure)
    if profit_loss is not None:
        values += (profit_loss,)
    if win_rate is not None:
        values += (win_rate,)
    if any(value is not None and not isfinite(value) for value in values):
        raise ValueError("computed performance metrics must be finite")
    return PerformanceMetrics(
        total_return,
        annualized_return,
        volatility,
        sharpe,
        drawdown,
        sortino,
        calmar,
        turnover,
        exposure,
        equities[-1] - equities[0] if profit_loss is None else profit_loss,
        win_rate,
    )


def _ledger_stats(
    result: HistoricalBacktestResult, mean_equity: float
) -> tuple[float, float | None]:
    ledger = result.final_ledger
    notional = sum(
        entry.fill.filled_quantity * entry.fill.fill_price
        for entry in ledger.entries
        if entry.fill.filled_quantity
    )
    turnover = notional / mean_equity
    # FIFO lots carry purchase basis and cash distributions until shares are sold.
    lots: dict[str, list[list[float]]] = {}
    positions: dict[str, float] = {}
    events = [(entry.fill.session, 1, entry) for entry in ledger.entries]
    events += [(action.session, 0, action) for action in ledger.corporate_actions]
    sell_count = wins = 0
    for _, kind, item in sorted(events, key=lambda row: (row[0], row[1])):
        if kind == 0:
            action = item
            rows = lots.get(action.symbol, [])
            for lot in rows[:-1]:
                lot[0] *= action.split_factor
            if rows:
                rows[-1][0] = action.shares_after - fsum(lot[0] for lot in rows[:-1])
            for lot in rows:
                lot[2] += lot[0] * action.dividend_cash
            if action.shares_after:
                positions[action.symbol] = action.shares_after
            else:
                positions.pop(action.symbol, None)
            continue
        entry = item
        fill = entry.fill
        quantity = fill.filled_quantity
        if not quantity:
            continue
        rows = lots.setdefault(fill.symbol, [])
        if fill.side == "buy":
            rows.append([quantity, quantity * fill.fill_price + entry.fee, 0.0])
            positions[fill.symbol] = positions.get(fill.symbol, 0.0) + quantity
            continue
        sell_count += 1
        held = positions.get(fill.symbol, 0.0)
        if quantity > held:
            raise ValueError("ledger sell fills exceed FIFO buy lots")
        position_after = held - quantity
        if rows:
            rows[-1][0] = held - fsum(lot[0] for lot in rows[:-1])
            if rows[-1][0] <= 0:
                raise ValueError("ledger sell fills exceed FIFO buy lots")
        qty_left = quantity
        realized = 0.0
        while qty_left > 0:
            if not rows:
                raise ValueError("ledger sell fills exceed FIFO buy lots")
            lot = rows[0]
            closes_position = position_after == 0 and len(rows) == 1
            matched = qty_left if closes_position else min(qty_left, lot[0])
            fully_matched = closes_position or matched == lot[0]
            share = matched / lot[0]
            basis = lot[1] * share
            dividend = lot[2] * share
            fee = entry.fee * matched / quantity
            realized += matched * fill.fill_price - fee - basis + dividend
            qty_left -= matched
            if fully_matched:
                rows.pop(0)
            else:
                lot[0] -= matched
                lot[1] -= basis
                lot[2] -= dividend
        if position_after:
            if not rows:
                raise ValueError("ledger sell fills exceed FIFO buy lots")
            rows[-1][0] = position_after - fsum(lot[0] for lot in rows[:-1])
            if rows[-1][0] <= 0:
                raise ValueError("ledger sell fills exceed FIFO buy lots")
            positions[fill.symbol] = position_after
        else:
            positions.pop(fill.symbol, None)
        if realized > 0:
            wins += 1
    return turnover, (wins / sell_count if sell_count else None)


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
    if any(
        not isinstance(session, date)
        or isinstance(session, datetime)
        or not is_xnys_session(session)
        for session in sessions
    ) or sessions != tuple(sorted(set(sessions))):
        raise ValueError("snapshot sessions must be unique ordered XNYS sessions")
    if any(
        next_xnys_session(previous) != current for previous, current in zip(sessions, sessions[1:])
    ):
        raise ValueError("snapshot sessions must be consecutive XNYS sessions")
    strategy_values = tuple(_positive_finite(snapshot.equity, "equity") for snapshot in snapshots)
    cash_values = tuple(snapshot.cash for snapshot in snapshots)
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value < 0
        or value > equity
        for value, equity in zip(cash_values, strategy_values)
    ):
        raise ValueError("snapshot cash must be finite and within portfolio equity")
    mean_equity = mean(strategy_values)
    turnover, win_rate = _ledger_stats(result, mean_equity)
    strategy_metrics = _metrics(
        strategy_values,
        cash=cash_values,
        turnover=turnover,
        profit_loss=strategy_values[-1] - strategy_values[0],
        win_rate=win_rate,
    )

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
        by_session[bar.session] = _positive_finite(bar.adjusted_close, "SPY adjusted_close")

    missing = set(sessions) - by_session.keys()
    if missing:
        raise ValueError(f"missing SPY benchmark bars for {', '.join(map(str, sorted(missing)))}")
    first_close = by_session[sessions[0]]
    benchmark_equity = tuple(
        EquityPoint(session, strategy_values[0] * by_session[session] / first_close)
        for session in sessions
    )
    benchmark_values = tuple(point.equity for point in benchmark_equity)
    benchmark_metrics = _metrics(
        benchmark_values,
        turnover=0.0,
        profit_loss=benchmark_values[-1] - benchmark_values[0],
        win_rate=None,
    )
    strategy_returns = tuple(
        current / previous - 1 for previous, current in zip(strategy_values, strategy_values[1:])
    )
    benchmark_returns = tuple(
        current / previous - 1 for previous, current in zip(benchmark_values, benchmark_values[1:])
    )
    active_returns = tuple(a - b for a, b in zip(strategy_returns, benchmark_returns))
    tracking_error = information_ratio = None
    if len(active_returns) >= 2:
        active_std = stdev(active_returns)
        if active_std > 0:
            tracking_error = active_std * sqrt(252)
            information_ratio = mean(active_returns) / active_std * sqrt(252)
    return BacktestPerformance(
        strategy_metrics,
        benchmark_metrics,
        benchmark_equity,
        strategy_metrics.total_return - benchmark_metrics.total_return,
        tracking_error,
        information_ratio,
    )
