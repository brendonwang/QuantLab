"""Immutable long-only portfolio accounting for simulated fills."""

from dataclasses import dataclass, field
from datetime import date, datetime
from math import isfinite
from types import MappingProxyType
from typing import Mapping

from .calendar import is_xnys_session
from .market_data import DailyOHLCV, _symbol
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
class CorporateActionEntry:
    symbol: str
    session: date
    split_factor: float
    dividend_cash: float
    shares_before: float
    shares_after: float
    cash_change: float


def _validated_fill(fill: SimulatedOrderFill, fee: float) -> tuple[float, str, float, float]:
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
    notional = quantity * fill.fill_price if quantity else 0.0
    cash_change = -(notional + fee) if fill.side == "buy" else notional - fee
    return fee, symbol, quantity if fill.side == "buy" else -quantity, cash_change


def _apply_fill_state(
    cash: float,
    current_positions: Mapping[str, float],
    symbol: str,
    position_change: float,
    cash_change: float,
) -> tuple[float, dict[str, float]]:
    cash += cash_change
    position = current_positions.get(symbol, 0.0) + position_change
    if cash < 0:
        raise ValueError("fill would make cash negative")
    if position < 0:
        raise ValueError("fill would create a short position")
    cash = _number(cash, "cash")
    if position:
        position = _number(position, "position quantity")
    positions = dict(current_positions)
    if position:
        positions[symbol] = position
    else:
        positions.pop(symbol, None)
    return cash, positions


@dataclass(frozen=True)
class PortfolioLedger:
    cash: float
    positions: Mapping[str, float] = field(default_factory=dict)
    entries: tuple[LedgerEntry, ...] = field(default=(), init=False)
    corporate_actions: tuple[CorporateActionEntry, ...] = field(default=(), init=False)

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
        fee, symbol, quantity, cash_change = _validated_fill(fill, fee)
        for entry in self.entries:
            if entry.fill.order_id == fill.order_id:
                if entry.fill == fill and entry.fee == fee:
                    return self
                raise ValueError(
                    "order_id has already been applied with different fill data or fee"
                )
        if any(entry.fill.session > fill.session for entry in self.entries) or any(
            action.session > fill.session for action in self.corporate_actions
        ):
            raise ValueError("fills must follow ledger events in chronological order")
        cash, positions = _apply_fill_state(
            self.cash, self.positions, symbol, quantity, cash_change
        )
        return self._successor(
            cash,
            positions,
            entries=(*self.entries, LedgerEntry(fill, fee, cash_change)),
        )

    def _apply_backtest_fills(
        self, fill_fees: tuple[tuple[SimulatedOrderFill, float], ...]
    ) -> "PortfolioLedger":
        """Apply a chronological generated-fill group without repeated history scans."""
        if not fill_fees:
            return self
        entries_by_order_id = {entry.fill.order_id: entry for entry in self.entries}
        latest_entry_session = max(
            (entry.fill.session for entry in self.entries), default=None
        )
        latest_action_session = max(
            (action.session for action in self.corporate_actions), default=None
        )
        cash, positions = self.cash, self.positions
        additions = []
        for fill, fee in fill_fees:
            fee, symbol, quantity, cash_change = _validated_fill(fill, fee)
            existing = entries_by_order_id.get(fill.order_id)
            if existing is not None:
                if existing.fill == fill and existing.fee == fee:
                    continue
                raise ValueError(
                    "order_id has already been applied with different fill data or fee"
                )
            if (
                latest_entry_session is not None and latest_entry_session > fill.session
            ) or (
                latest_action_session is not None and latest_action_session > fill.session
            ):
                raise ValueError("fills must follow ledger events in chronological order")
            cash, positions = _apply_fill_state(cash, positions, symbol, quantity, cash_change)
            entry = LedgerEntry(fill, fee, cash_change)
            additions.append(entry)
            entries_by_order_id[fill.order_id] = entry
            latest_entry_session = fill.session
        if not additions:
            return self
        return self._successor(cash, positions, entries=(*self.entries, *additions))

    def apply_corporate_action(self, bar: DailyOHLCV) -> "PortfolioLedger":
        """Apply the bar's split then ex-date dividend from raw action fields."""
        if not isinstance(bar, DailyOHLCV):
            raise TypeError("bar must be a DailyOHLCV")
        if bar.corporate_actions_status != "verified":
            raise ValueError("corporate actions must be verified before applying ledger events")
        symbol = _symbol(bar.symbol)
        if not is_xnys_session(bar.session):
            raise ValueError("corporate action session must be an XNYS session")
        split = _number(bar.split_factor, "split_factor", minimum=0)
        dividend = _number(bar.dividend_cash, "dividend_cash", minimum=0)
        if split == 0:
            raise ValueError("split_factor must be positive")
        for action in self.corporate_actions:
            if action.symbol == symbol and action.session == bar.session:
                if action.split_factor == split and action.dividend_cash == dividend:
                    return self
                raise ValueError("corporate action symbol/session was reused with different data")
        if split == 1 and dividend == 0:
            return self
        if any(entry.fill.session >= bar.session for entry in self.entries) or any(
            action.session > bar.session for action in self.corporate_actions
        ):
            raise ValueError("corporate actions must follow ledger events in chronological order")

        before = self.positions.get(symbol, 0.0)
        after = before * split
        cash_change = after * dividend
        cash = self.cash + cash_change
        # Revalidate computed values so overflow cannot enter immutable state.
        after = _number(after, "post-split position")
        cash = _number(cash, "cash")
        cash_change = _number(cash_change, "corporate action cash change")
        positions = dict(self.positions)
        if after:
            positions[symbol] = after
        else:
            positions.pop(symbol, None)
        action = CorporateActionEntry(
            symbol, bar.session, split, dividend, before, after, cash_change
        )
        return self._successor(
            cash,
            positions,
            corporate_actions=(*self.corporate_actions, action),
        )

    def _successor(
        self,
        cash: float,
        positions: Mapping[str, float],
        *,
        entries: tuple[LedgerEntry, ...] | None = None,
        corporate_actions: tuple[CorporateActionEntry, ...] | None = None,
    ) -> "PortfolioLedger":
        successor = PortfolioLedger(cash, positions)
        object.__setattr__(successor, "entries", self.entries if entries is None else entries)
        object.__setattr__(
            successor,
            "corporate_actions",
            self.corporate_actions if corporate_actions is None else corporate_actions,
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
