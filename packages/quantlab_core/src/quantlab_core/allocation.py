"""Portfolio target allocation helpers."""

from math import isfinite
from typing import Iterable, NamedTuple

from .market_data import _symbol


class EqualWeightTargets(NamedTuple):
    weights: dict[str, float]
    cash_weight: float


def equal_weight_targets(
    selected_symbols: Iterable[str], max_weight: float = 0.20
) -> EqualWeightTargets:
    """Assign equal capped target weights and leave the remainder in cash."""
    if (
        isinstance(max_weight, bool)
        or not isinstance(max_weight, (int, float))
        or not isfinite(max_weight)
        or not 0 < max_weight <= 1
    ):
        raise ValueError("max_weight must be finite and in (0, 1]")

    if isinstance(selected_symbols, str):
        raise TypeError("selected_symbols must be an iterable of ticker strings")
    symbols = sorted(_symbol(symbol) for symbol in selected_symbols)
    if len(symbols) != len(set(symbols)):
        raise ValueError("selected symbols must be unique after normalization")
    weight = min(1 / len(symbols), max_weight) if symbols else 0.0
    weights = {symbol: weight for symbol in symbols}
    return EqualWeightTargets(weights, 1.0 - sum(weights.values()))
