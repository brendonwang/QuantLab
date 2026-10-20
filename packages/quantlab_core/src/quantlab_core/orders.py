"""Deterministic simulated market orders using daily-bar opening approximations."""

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite

from .calendar import is_xnys_session, next_xnys_session
from .market_data import DailyOHLCV, _symbol


@dataclass(frozen=True)
class SimulatedMarketOrder:
    """A validated order eligible only at the next XNYS session's raw open."""

    order_id: str
    symbol: str
    signal_session: date
    side: str
    quantity: float

    def __post_init__(self) -> None:
        if (
            not isinstance(self.order_id, str)
            or not self.order_id
            or self.order_id != self.order_id.strip()
        ):
            raise ValueError("order_id must be a non-empty stable string")
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        if (
            not isinstance(self.signal_session, date)
            or isinstance(self.signal_session, datetime)
            or not is_xnys_session(self.signal_session)
        ):
            raise ValueError("signal_session must be an XNYS session date")
        if not isinstance(self.side, str) or self.side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        if (
            isinstance(self.quantity, bool)
            or not isinstance(self.quantity, (int, float))
            or not isfinite(self.quantity)
            or self.quantity <= 0
        ):
            raise ValueError("quantity must be finite and positive")

    @property
    def eligible_session(self) -> date:
        return next_xnys_session(self.signal_session)


@dataclass(frozen=True)
class SimulatedOrderFill:
    order_id: str
    symbol: str
    session: date
    side: str
    requested_quantity: float
    filled_quantity: float
    unfilled_quantity: float
    fill_price: float | None


def simulate_market_order_fill(
    order: SimulatedMarketOrder,
    bar: DailyOHLCV,
    participation_rate: float = 0.01,
) -> SimulatedOrderFill:
    """Fill against raw open, capped by reported daily volume; no costs are applied.

    Daily open and volume are liquidity approximations, since daily bars do not
    expose executable opening liquidity. T036 adds transaction costs.
    """
    if not isinstance(order, SimulatedMarketOrder) or not isinstance(bar, DailyOHLCV):
        raise TypeError("order and bar must be validated core records")
    if (
        isinstance(participation_rate, bool)
        or not isinstance(participation_rate, (int, float))
        or not isfinite(participation_rate)
        or not 0 <= participation_rate <= 1
    ):
        raise ValueError("participation_rate must be finite and between 0 and 1")
    if bar.symbol != order.symbol:
        raise ValueError("bar symbol must match order symbol")
    if bar.session != order.eligible_session:
        raise ValueError("bar session must equal the order's next eligible XNYS session")
    if bar.corporate_actions_status != "verified":
        raise ValueError("bar corporate actions status must be verified")
    filled = min(float(order.quantity), bar.volume * participation_rate)
    return SimulatedOrderFill(
        order.order_id,
        order.symbol,
        bar.session,
        order.side,
        float(order.quantity),
        filled,
        float(order.quantity) - filled,
        bar.open if filled else None,
    )
