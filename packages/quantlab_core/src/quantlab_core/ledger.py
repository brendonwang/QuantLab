"""Immutable long-only portfolio accounting for simulated fills."""

from dataclasses import dataclass, field
from datetime import date, datetime
from math import isfinite
from types import MappingProxyType
from typing import Mapping

from .calendar import is_xnys_session
from .market_data import _symbol
from .orders import SimulatedOrderFill


def _number(value: object, name: str, *, minimum: float = 0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be finite and at least {minimum}")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite and at least {minimum}") from exc
    if not isfinite(number) or number < minimum:
        raise ValueError(f"{name} must be finite and at least {minimum}")
    return number


@dataclass(frozen=True)
class LedgerEntry:
    fill: SimulatedOrderFill
    fee: float
    cash_change: float


@dataclass(frozen=True)
class PortfolioLedger:
    cash: float
    positions: Mapping[str, float] = field(default_factory=dict)
    entries: tuple[LedgerEntry, ...] = field(default=(), init=False)

    def __post_init__(self) -> None:
        cash = _number(self.cash, "cash")
        positions = {}
        for symbol, quantity in self.positions.items():
            normalized = _symbol(symbol)
            amount = _number(quantity, "position quantity")
            if amount:
                if normalized in positions:
                    raise ValueError("positions contain duplicate normalized symbols")
                positions[normalized] = amount
        object.__setattr__(self, "cash", cash)
        object.__setattr__(self, "positions", MappingProxyType(dict(sorted(positions.items()))))
        object.__setattr__(self, "entries", tuple(self.entries))

    def apply_fill(self, fill: SimulatedOrderFill, fee: float = 0) -> "PortfolioLedger":
        if not isinstance(fill, SimulatedOrderFill):
            raise TypeError("fill must be a SimulatedOrderFill")
        fee = _number(fee, "fee")
        if (
            not isinstance(fill.order_id, str)
            or not fill.order_id
            or fill.order_id != fill.order_id.strip()
            or not isinstance(fill.session, date)
            or isinstance(fill.session, datetime)
            or not isinstance(fill.side, str)
            or fill.side not in ("buy", "sell")
            or not is_xnys_session(fill.session)
        ):
            raise ValueError("fill has invalid order_id, session, or side")
        symbol = _symbol(fill.symbol)
        requested = _number(fill.requested_quantity, "requested_quantity")
        quantity = _number(fill.filled_quantity, "filled_quantity")
        unfilled = _number(fill.unfilled_quantity, "unfilled_quantity")
        if requested <= 0 or unfilled != requested - quantity:
            raise ValueError("fill quantities are inconsistent")
        if quantity == 0:
            if fill.fill_price is not None or fee:
                raise ValueError("zero-quantity fills cannot have a price or fee")
        elif fill.fill_price is None or _number(fill.fill_price, "fill_price") <= 0:
            raise ValueError("filled quantity requires a finite positive fill_price")

        for entry in self.entries:
            if entry.fill.order_id == fill.order_id:
                if entry.fill == fill and entry.fee == fee:
                    return self
                raise ValueError(
                    "order_id has already been applied with different fill data or fee"
                )

        notional = quantity * fill.fill_price if quantity else 0.0
        cash_change = -(notional + fee) if fill.side == "buy" else notional - fee
        cash = self.cash + cash_change
        position = self.positions.get(symbol, 0.0) + (quantity if fill.side == "buy" else -quantity)
        if cash < 0:
            raise ValueError("fill would make cash negative")
        if position < 0:
            raise ValueError("fill would create a short position")
        positions = dict(self.positions)
        if position:
            positions[symbol] = position
        else:
            positions.pop(symbol, None)
        successor = PortfolioLedger(cash, positions)
        object.__setattr__(
            successor, "entries", (*self.entries, LedgerEntry(fill, fee, cash_change))
        )
        return successor

    def equity(self, raw_mark_prices: Mapping[str, float]) -> float:
        marks = {}
        for symbol, price in raw_mark_prices.items():
            normalized = _symbol(symbol)
            if normalized in marks:
                raise ValueError("raw mark prices contain duplicate normalized symbols")
            marks[normalized] = price
        total = self.cash
        for symbol, quantity in self.positions.items():
            if symbol not in marks:
                raise ValueError(f"missing raw mark price for {symbol}")
            price = _number(marks[symbol], f"raw mark price for {symbol}", minimum=0)
            if price == 0:
                raise ValueError(f"raw mark price for {symbol} must be positive")
            total += quantity * price
            if not isfinite(total):
                raise ValueError("equity must be finite")
        return total
