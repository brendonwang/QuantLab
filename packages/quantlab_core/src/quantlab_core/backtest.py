"""Causal event-driven historical backtest execution."""

from dataclasses import dataclass, replace
from datetime import date, datetime
from math import fsum, isfinite, nextafter
from types import MappingProxyType
from typing import Callable, Iterable, Mapping

from .calendar import is_xnys_session, next_xnys_session, xnys_sessions
from .data_quality import verify_complete_daily_interval
from .events import OptimizerDiagnostics, RebalanceEvent
from .ledger import PortfolioLedger
from .market_data import DailyOHLCV, _symbol
from .orders import SimulatedMarketOrder, SimulatedOrderFill, simulate_market_order_fill
from .transaction_costs import TransactionCostModel


@dataclass(frozen=True)
class DailyBacktestSnapshot:
    session: date
    equity: float
    cash: float
    positions: Mapping[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", MappingProxyType(dict(self.positions)))


@dataclass(frozen=True)
class HistoricalBacktestResult:
    daily: tuple[DailyBacktestSnapshot, ...]
    final_ledger: PortfolioLedger
    events: tuple[RebalanceEvent, ...] = ()


def _scaled_buy_fill(fill: SimulatedOrderFill, scale: float) -> SimulatedOrderFill:
    quantity = fill.filled_quantity * scale
    return SimulatedOrderFill(
        fill.order_id,
        fill.symbol,
        fill.session,
        fill.side,
        fill.requested_quantity,
        quantity,
        fill.requested_quantity - quantity,
        fill.fill_price if quantity else None,
    )


def _scaled_buys_are_affordable(
    fills: list[SimulatedOrderFill], cash: float, cost_model: TransactionCostModel, scale: float
) -> bool:
    for fill in fills:
        scaled_fill = _scaled_buy_fill(fill, scale)
        fee = cost_model.estimate(scaled_fill).total
        if scaled_fill.filled_quantity:
            assert scaled_fill.fill_price is not None
            notional = scaled_fill.filled_quantity * scaled_fill.fill_price
            cash += -(notional + fee)
            if cash < 0:
                return False
    return True


def _affordable_buy_scale(
    fills: list[SimulatedOrderFill], cash: float, cost_model: TransactionCostModel
) -> float:
    required = sum(
        fill.filled_quantity * fill.fill_price + cost_model.estimate(fill).total
        for fill in fills
        if fill.filled_quantity
    )
    if not isfinite(required):
        raise ValueError("aggregate buy cost must be finite")
    scale = 1.0
    if required > cash:
        scale = max(0.0, nextafter(cash / required, 0.0))
    if _scaled_buys_are_affordable(fills, cash, cost_model, scale):
        return scale

    # Aggregate sums and sequential ledger cash updates can round in opposite
    # directions. Search down from the proportional clip until the exact
    # per-fill arithmetic used by PortfolioLedger remains nonnegative.
    lower, upper = 0.0, scale
    for _ in range(64):
        candidate = lower + (upper - lower) / 2
        if candidate == lower or candidate == upper:
            break
        if _scaled_buys_are_affordable(fills, cash, cost_model, candidate):
            lower = candidate
        else:
            upper = candidate
    return lower


TargetAllocator = Callable[
    [RebalanceEvent, Mapping[str, float], Mapping[str, DailyOHLCV], float], RebalanceEvent
]


def _validated_event(event: RebalanceEvent) -> RebalanceEvent:
    if not isinstance(event, RebalanceEvent):
        raise TypeError("events must contain RebalanceEvent records")
    if (
        not isinstance(event.signal_session, date)
        or isinstance(event.signal_session, datetime)
        or not is_xnys_session(event.signal_session)
        or not isinstance(event.execution_session, date)
        or isinstance(event.execution_session, datetime)
        or event.execution_session != next_xnys_session(event.signal_session)
    ):
        raise ValueError("event must execute on the next XNYS session")
    if not isinstance(event.weights, Mapping):
        raise ValueError("event weights must be a symbol-to-weight mapping")
    weights = {}
    for raw_symbol, raw_weight in event.weights.items():
        if not isinstance(raw_symbol, str):
            raise ValueError("event weights must have unique symbols and finite numbers")
        symbol = _symbol(raw_symbol)
        try:
            weight = float(raw_weight)
        except (OverflowError, TypeError, ValueError):
            weight = float("nan")
        if (
            symbol in weights
            or isinstance(raw_weight, bool)
            or not isfinite(weight)
            or not 0 <= weight <= 1
        ):
            raise ValueError("event weights must have unique symbols and finite numbers")
        weights[symbol] = weight
    if sum(weights.values()) > 1 + 1e-12:
        raise ValueError("event target weights must sum to at most one")
    try:
        cash_weight = float(event.cash_weight)
    except (OverflowError, TypeError, ValueError):
        cash_weight = float("nan")
    if (
        isinstance(event.cash_weight, bool)
        or not isfinite(cash_weight)
        or not 0 <= cash_weight <= 1
        or abs(sum(weights.values()) + cash_weight - 1) > 1e-12
    ):
        raise ValueError("event cash and target weights must sum to one")
    actual_weights = None
    actual_cash_weight = None
    if event.actual_weights is not None or event.actual_cash_weight is not None:
        if not isinstance(event.actual_weights, Mapping) or event.actual_cash_weight is None:
            raise ValueError("event actual weights and cash must be supplied together")
        actual_weights = {}
        for raw_symbol, raw_weight in event.actual_weights.items():
            if not isinstance(raw_symbol, str):
                raise ValueError("event actual weights must have unique symbols and finite numbers")
            symbol = _symbol(raw_symbol)
            try:
                weight = float(raw_weight)
            except (OverflowError, TypeError, ValueError):
                weight = float("nan")
            if (
                symbol in actual_weights
                or isinstance(raw_weight, bool)
                or not isfinite(weight)
                or not 0 <= weight <= 1
            ):
                raise ValueError("event actual weights must have unique symbols and finite numbers")
            actual_weights[symbol] = weight
        try:
            actual_cash_weight = float(event.actual_cash_weight)
        except (OverflowError, TypeError, ValueError):
            actual_cash_weight = float("nan")
        if (
            isinstance(event.actual_cash_weight, bool)
            or not isfinite(actual_cash_weight)
            or not 0 <= actual_cash_weight <= 1
            or abs(fsum(actual_weights.values()) + actual_cash_weight - 1) > 1e-12
        ):
            raise ValueError("event actual weights and cash must sum to one")
    diagnostics = event.optimizer_diagnostics
    if diagnostics is not None and not isinstance(diagnostics, OptimizerDiagnostics):
        raise ValueError("event optimizer diagnostics must be an OptimizerDiagnostics record")
    return RebalanceEvent(
        event.signal_session,
        event.execution_session,
        event.signals,
        weights,
        cash_weight,
        None if actual_weights is None else MappingProxyType(dict(sorted(actual_weights.items()))),
        actual_cash_weight,
        diagnostics,
    )


def run_historical_backtest(
    bars: Iterable[DailyOHLCV],
    events: Iterable[RebalanceEvent],
    initial_cash: float,
    cost_model: TransactionCostModel,
    participation_rate: float = 0.01,
    target_allocator: TargetAllocator | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
    signal_bars_by_session: Mapping[date, Iterable[DailyOHLCV]] | None = None,
) -> HistoricalBacktestResult:
    """Execute close-sized target weights at next-session raw opens."""
    if not isinstance(cost_model, TransactionCostModel):
        raise TypeError("cost_model must be a TransactionCostModel")
    if (
        isinstance(participation_rate, bool)
        or not isinstance(participation_rate, (int, float))
        or not isfinite(participation_rate)
        or not 0 <= participation_rate <= 1
    ):
        raise ValueError("participation_rate must be finite and between 0 and 1")

    raw_bars = tuple(bars)
    calendar_bars = []
    for bar in raw_bars:
        if not isinstance(bar, DailyOHLCV):
            break
        calendar_bars.append(bar)
    if calendar_bars:
        sessions = xnys_sessions(
            min(bar.session for bar in calendar_bars),
            max(bar.session for bar in calendar_bars),
        )
        valid_sessions = set(sessions)
    else:
        sessions = ()
        valid_sessions = set()

    by_session: dict[date, dict[str, DailyOHLCV]] = {}
    by_symbol: dict[str, list[DailyOHLCV]] = {}
    for bar in raw_bars:
        if not isinstance(bar, DailyOHLCV):
            raise TypeError("bars must contain DailyOHLCV records")
        if bar.session not in valid_sessions:
            raise ValueError("bar sessions must be XNYS sessions")
        session_bars = by_session.setdefault(bar.session, {})
        if bar.symbol in session_bars:
            raise ValueError("bars must have unique symbol/session pairs")
        session_bars[bar.symbol] = bar
        by_symbol.setdefault(bar.symbol, []).append(bar)
    del raw_bars
    if not by_session:
        raise ValueError("bars must not be empty")
    session_positions = {session: index for index, session in enumerate(sessions)}
    for symbol_bars in by_symbol.values():
        first = min(session_positions[bar.session] for bar in symbol_bars)
        last = max(session_positions[bar.session] for bar in symbol_bars)
        verify_complete_daily_interval(symbol_bars, sessions[first : last + 1])
    del by_symbol, session_positions

    if target_allocator is not None and not callable(target_allocator):
        raise TypeError("target_allocator must be callable")
    point_in_time_signal_bars: dict[date, dict[str, DailyOHLCV]] = {}
    if signal_bars_by_session is not None:
        if not isinstance(signal_bars_by_session, Mapping):
            raise ValueError("signal bars must be a mapping by session")
        for signal_session, supplied_bars in signal_bars_by_session.items():
            if (
                not isinstance(signal_session, date)
                or isinstance(signal_session, datetime)
                or signal_session not in valid_sessions
                or not is_xnys_session(signal_session)
            ):
                raise ValueError("signal bar session is invalid")
            selected: dict[str, DailyOHLCV] = {}
            for bar in supplied_bars:
                if not isinstance(bar, DailyOHLCV) or bar.session != signal_session:
                    raise ValueError("signal bars must match their session")
                if bar.symbol in selected:
                    raise ValueError("signal bars must have unique symbols")
                selected[bar.symbol] = bar
            point_in_time_signal_bars[signal_session] = selected
    by_signal: dict[date, RebalanceEvent] = {}
    by_execution: dict[date, RebalanceEvent] = {}
    for event in events:
        event = _validated_event(event)
        if event.signal_session in by_signal or event.execution_session in by_execution:
            raise ValueError("events must have unique signal and execution sessions")
        by_signal[event.signal_session] = event
        by_execution[event.execution_session] = event

    ledger = PortfolioLedger(initial_cash)
    if ledger.cash <= 0:
        raise ValueError("initial_cash must be positive")
    pending: dict[str, tuple[date, float]] = {}
    daily = []
    effective_events: dict[date, RebalanceEvent] = {}
    if progress_callback is not None:
        progress_callback(0, len(sessions))
    for completed_sessions, session in enumerate(sessions, 1):
        session_bars = by_session.get(session, {})

        # All session actions precede every fill, regardless of symbol.
        for symbol in sorted(session_bars):
            ledger = ledger.apply_corporate_action(session_bars[symbol])

        event = by_execution.get(session)
        if event is not None:
            if not session_bars:
                raise ValueError(f"missing execution bars for {session}")
            adjusted = {}
            for symbol, (signal_session, signed_quantity) in pending.items():
                bar = session_bars.get(symbol)
                if bar is None:
                    raise ValueError(f"missing execution bar for {symbol} on {session}")
                quantity = signed_quantity * bar.split_factor
                if not isfinite(quantity):
                    raise ValueError("split-adjusted pending quantity must be finite")
                adjusted[symbol] = (signal_session, quantity)
            pending.clear()

            orders = []
            for symbol, (signal_session, quantity) in sorted(adjusted.items()):
                if quantity == 0:
                    continue
                side = "buy" if quantity > 0 else "sell"
                order = SimulatedMarketOrder(
                    f"backtest:{signal_session}:{symbol}",
                    symbol,
                    signal_session,
                    side,
                    abs(quantity),
                )
                bar = session_bars[symbol]
                fill = simulate_market_order_fill(order, bar, participation_rate)
                orders.append((order, bar, fill))

            sells = [item for item in orders if item[0].side == "sell"]
            buys = [item for item in orders if item[0].side == "buy"]
            ledger = ledger._apply_backtest_fills(
                tuple((fill, cost_model.estimate(fill).total) for _, _, fill in sells)
            )

            buy_fills = [fill for _, _, fill in buys]
            scale = _affordable_buy_scale(buy_fills, ledger.cash, cost_model)
            scaled_buy_fills = tuple(_scaled_buy_fill(fill, scale) for fill in buy_fills)
            ledger = ledger._apply_backtest_fills(
                tuple(
                    (fill, cost_model.estimate(fill).total) for fill in scaled_buy_fills
                )
            )

        marks = {}
        for symbol in ledger.positions:
            bar = session_bars.get(symbol)
            if bar is None:
                raise ValueError(f"missing held-position bar for {symbol} on {session}")
            marks[symbol] = bar.close
        equity = ledger.equity(marks)
        daily.append(DailyBacktestSnapshot(session, equity, ledger.cash, ledger.positions))

        event = by_signal.get(session)
        if event is not None:
            signal_bars = point_in_time_signal_bars.get(session, session_bars)
            required_symbols = set(ledger.positions) | set(event.weights)
            missing = required_symbols - set(signal_bars)
            if missing:
                raise ValueError(
                    f"missing signal-session bars for {', '.join(sorted(missing))} on {session}"
                )
            signal_marks = {symbol: signal_bars[symbol].close for symbol in required_symbols}
            signal_equity = ledger.equity(signal_marks)
            if not isfinite(signal_equity) or signal_equity <= 0:
                raise ValueError("signal-session portfolio equity must be finite and positive")
            actual_weights = {
                symbol: ledger.positions[symbol] * signal_marks[symbol] / signal_equity
                for symbol in sorted(ledger.positions)
            }
            actual_cash_weight = ledger.cash / signal_equity
            if not all(isfinite(weight) for weight in actual_weights.values()) or not isfinite(
                actual_cash_weight
            ):
                raise ValueError("signal-session actual portfolio weights must be finite")
            if target_allocator is not None:
                current_weights = actual_weights
                allocated = target_allocator(event, current_weights, signal_bars, signal_equity)
                allocated = _validated_event(allocated)
                if (
                    allocated.signal_session != event.signal_session
                    or allocated.execution_session != event.execution_session
                ):
                    raise ValueError("target allocator must preserve event sessions")
                missing_targets = set(allocated.weights) - set(signal_bars)
                if missing_targets:
                    raise ValueError(
                        "missing signal-session bars for "
                        f"{', '.join(sorted(missing_targets))} on {session}"
                    )
                signal_marks.update(
                    {symbol: signal_bars[symbol].close for symbol in allocated.weights}
                )
                event = allocated
            event = _validated_event(
                replace(
                    event,
                    actual_weights=actual_weights,
                    actual_cash_weight=actual_cash_weight,
                )
            )
            effective_events[session] = event
            targets = {
                symbol: signal_equity * weight / signal_marks[symbol]
                for symbol, weight in event.weights.items()
            }
            if not all(isfinite(quantity) for quantity in targets.values()):
                raise ValueError("target share quantities must be finite")
            pending = {
                symbol: (
                    session,
                    targets.get(symbol, 0.0) - ledger.positions.get(symbol, 0.0),
                )
                for symbol in sorted(set(ledger.positions) | set(targets))
                if targets.get(symbol, 0.0) != ledger.positions.get(symbol, 0.0)
            }
        if progress_callback is not None:
            progress_callback(completed_sessions, len(sessions))

    for event in by_execution.values():
        if event.execution_session not in by_session:
            raise ValueError(f"missing execution session {event.execution_session}")
    for session in by_signal:
        if session not in by_session:
            raise ValueError(f"missing signal session {session}")
    return HistoricalBacktestResult(
        tuple(daily),
        ledger,
        tuple(effective_events[session] for session in sorted(effective_events)),
    )
