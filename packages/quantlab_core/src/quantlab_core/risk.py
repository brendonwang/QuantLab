"""Fail-closed pre-trade checks for paper broker orders."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from numbers import Real
from typing import Literal, Mapping, Sequence

from .calendar import is_xnys_session
from .market_data import DailyOHLCV, _symbol

MAX_SYMBOL_WEIGHT = 0.20


@dataclass(frozen=True)
class PendingOrder:
    symbol: str
    side: Literal["buy", "sell"]
    remaining_quantity: float


@dataclass(frozen=True)
class PreTradeRiskContext:
    mode: str
    account_id: str
    signal_session: date
    cash_usd: float
    equity_usd: float
    positions: Mapping[str, float]
    pending_orders: Sequence[PendingOrder]
    reference_bars: Sequence[DailyOHLCV]
    symbol_max_weight: float = MAX_SYMBOL_WEIGHT


def evaluate_pretrade_risk(
    *,
    context: PreTradeRiskContext,
    mode: str,
    account_id: str,
    signal_session: date,
    symbol: str,
    side: str,
    quantity: float,
) -> str | None:
    """Return a stable rejection code, or None when the order passes these checks."""
    if not isinstance(context, PreTradeRiskContext):
        return "invalid_risk_context"
    if (
        not isinstance(context.mode, str)
        or not context.mode
        or not isinstance(context.account_id, str)
        or not context.account_id
        or context.account_id != context.account_id.strip()
    ):
        return "invalid_risk_context"
    if (
        context.mode != mode
        or context.account_id != account_id
        or context.signal_session != signal_session
    ):
        return "risk_context_mismatch"
    if (
        not isinstance(signal_session, date)
        or isinstance(signal_session, datetime)
        or not is_xnys_session(signal_session)
    ):
        return "invalid_signal_session"
    if (
        not _finite(context.equity_usd)
        or not _finite(context.cash_usd)
        or context.equity_usd <= 0
        or context.cash_usd < 0
        or context.cash_usd > context.equity_usd
        or not _finite(context.symbol_max_weight)
        or not 0 <= context.symbol_max_weight <= MAX_SYMBOL_WEIGHT
    ):
        return "invalid_account_values"
    if side not in ("buy", "sell") or not _finite(quantity) or quantity <= 0:
        return "invalid_order"

    try:
        target = _symbol(symbol)
        positions = {_symbol(key): value for key, value in context.positions.items()}
        pending = tuple(context.pending_orders)
        bars = tuple(context.reference_bars)
    except (AttributeError, TypeError, ValueError):
        return "invalid_risk_context"
    if len(positions) != len(context.positions):
        return "invalid_risk_context"
    if any(not _finite(value) or value < 0 for value in positions.values()):
        return "invalid_risk_context"
    if any(
        not isinstance(order, PendingOrder)
        or order.side not in ("buy", "sell")
        or not _finite(order.remaining_quantity)
        or order.remaining_quantity <= 0
        for order in pending
    ):
        return "invalid_risk_context"
    try:
        pending = tuple(
            PendingOrder(_symbol(order.symbol), order.side, order.remaining_quantity)
            for order in pending
        )
        prices = {}
        for bar in bars:
            if not isinstance(bar, DailyOHLCV):
                return "invalid_risk_context"
            if bar.symbol in prices:
                return "invalid_risk_context"
            prices[bar.symbol] = (bar.session, bar.close)
    except (AttributeError, TypeError, ValueError):
        return "invalid_risk_context"

    required_symbols = {target}
    required_symbols.update(order.symbol for order in pending if order.side == "buy")
    if not required_symbols.issubset(prices):
        return "missing_reference_bar"
    if any(prices[ticker][0] != signal_session for ticker in required_symbols):
        return "bar_session_mismatch"
    prices = {ticker: value[1] for ticker, value in prices.items()}

    if side == "sell":
        pending_sells = sum(
            order.remaining_quantity
            for order in pending
            if order.symbol == target and order.side == "sell"
        )
        if quantity + pending_sells > positions.get(target, 0.0):
            return "sell_exceeds_position"
    else:
        proposed_notional = quantity * prices[target]
        pending_buy_notional = sum(
            order.remaining_quantity * prices[order.symbol]
            for order in pending
            if order.side == "buy"
        )
        if proposed_notional + pending_buy_notional > context.cash_usd:
            return "insufficient_cash"

    target_exposure = positions.get(target, 0.0) * prices[target]
    target_exposure += sum(
        order.remaining_quantity * prices[target]
        for order in pending
        if order.symbol == target and order.side == "buy"
    )
    if side == "buy":
        target_exposure += quantity * prices[target]
    if side == "buy" and target_exposure > context.equity_usd * context.symbol_max_weight:
        return "symbol_exposure_limit"
    return None


def _finite(value: object) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)
