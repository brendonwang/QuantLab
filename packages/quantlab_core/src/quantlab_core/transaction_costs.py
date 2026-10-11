"""Explicit commission and slippage estimates for simulated fills."""

from dataclasses import dataclass
from math import isfinite

from .orders import SimulatedOrderFill


def _finite_nonnegative(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be finite and nonnegative")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite and nonnegative") from exc
    if not isfinite(number) or number < 0:
        raise ValueError(f"{name} must be finite and nonnegative")
    return number


@dataclass(frozen=True)
class TransactionCostEstimate:
    commission: float
    slippage: float
    total: float


@dataclass(frozen=True)
class TransactionCostModel:
    commission_bps: float
    slippage_bps: float

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "commission_bps", _finite_nonnegative(self.commission_bps, "commission_bps")
        )
        object.__setattr__(
            self, "slippage_bps", _finite_nonnegative(self.slippage_bps, "slippage_bps")
        )

    def estimate(self, fill: SimulatedOrderFill) -> TransactionCostEstimate:
        if not isinstance(fill, SimulatedOrderFill):
            raise TypeError("fill must be a SimulatedOrderFill")
        requested = _finite_nonnegative(fill.requested_quantity, "requested_quantity")
        quantity = _finite_nonnegative(fill.filled_quantity, "filled_quantity")
        unfilled = _finite_nonnegative(fill.unfilled_quantity, "unfilled_quantity")
        if requested <= 0 or quantity > requested or unfilled != requested - quantity:
            raise ValueError("fill quantities are inconsistent")
        if quantity == 0:
            if fill.fill_price is not None:
                raise ValueError("zero-quantity fills must not have a fill_price")
            return TransactionCostEstimate(0.0, 0.0, 0.0)
        price = _finite_nonnegative(fill.fill_price, "fill_price")
        if price == 0:
            raise ValueError("fill_price must be positive")

        notional = quantity * price
        commission = notional * self.commission_bps / 10_000
        slippage = notional * self.slippage_bps / 10_000
        total = commission + slippage
        if not all(isfinite(value) for value in (notional, commission, slippage, total)):
            raise ValueError("transaction cost estimate must be finite")
        return TransactionCostEstimate(commission, slippage, total)
