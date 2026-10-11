"""Long-only mean-variance portfolio optimization."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from numbers import Real
from types import MappingProxyType

import cvxpy as cp
import numpy as np

from .portfolio_inputs import CovarianceEstimate, ExpectedReturns


@dataclass(frozen=True)
class PortfolioTargets:
    """Optimized target weights and their five-session portfolio statistics."""

    weights: Mapping[str, float]
    cash_weight: float
    expected_return: float
    variance: float
    objective_value: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "weights", MappingProxyType(dict(sorted(self.weights.items()))))


def optimize_portfolio(
    expected_returns: ExpectedReturns,
    covariance: CovarianceEstimate,
    risk_aversion: float,
    max_weight: float = 0.20,
) -> PortfolioTargets:
    """Maximize five-session return less risk penalty, leaving unallocated cash."""
    if not isinstance(expected_returns, ExpectedReturns):
        raise TypeError("expected_returns must be an ExpectedReturns")
    if not isinstance(covariance, CovarianceEstimate):
        raise TypeError("covariance must be a CovarianceEstimate")
    covariance.validate_against(expected_returns)
    if isinstance(risk_aversion, bool) or not isinstance(risk_aversion, Real):
        raise ValueError("risk_aversion must be finite and greater than zero")
    if isinstance(max_weight, bool) or not isinstance(max_weight, Real):
        raise ValueError("max_weight must be finite and in (0, 1]")
    try:
        risk_aversion = float(risk_aversion)
    except OverflowError as exc:
        raise ValueError("risk_aversion must be finite and greater than zero") from exc
    if not isfinite(risk_aversion) or risk_aversion <= 0:
        raise ValueError("risk_aversion must be finite and greater than zero")
    try:
        max_weight = float(max_weight)
    except OverflowError as exc:
        raise ValueError("max_weight must be finite and in (0, 1]") from exc
    if not isfinite(max_weight) or not 0 < max_weight <= 1:
        raise ValueError("max_weight must be finite and in (0, 1]")

    symbols = tuple(expected_returns.values)
    mu = np.array([expected_returns.values[symbol] for symbol in symbols])
    sigma = np.array(covariance.values)
    # Remove only negative round-off permitted by CovarianceEstimate's PSD tolerance.
    eigenvalues, eigenvectors = np.linalg.eigh(sigma)
    sigma = (eigenvectors * np.maximum(eigenvalues, 0.0)) @ eigenvectors.T
    weights = cp.Variable(len(symbols))
    objective = cp.Maximize(
        mu @ weights - risk_aversion * cp.quad_form(weights, cp.psd_wrap(sigma))
    )
    problem = cp.Problem(
        objective,
        [weights >= 0, weights <= max_weight, cp.sum(weights) <= 1],
    )
    problem.solve(solver=cp.CLARABEL)
    if problem.status != cp.OPTIMAL or weights.value is None:
        raise RuntimeError(f"portfolio optimization did not reach optimal status: {problem.status}")

    values = np.asarray(weights.value, dtype=float)
    if not np.isfinite(values).all():
        raise RuntimeError("portfolio optimization returned non-finite weights")
    tolerance = 1e-7
    if (
        np.any(values < -tolerance)
        or np.any(values > max_weight + tolerance)
        or values.sum() > 1 + tolerance
    ):
        raise RuntimeError("portfolio optimization returned weights outside constraints")
    values = np.clip(values, 0, max_weight)
    total_weight = float(values.sum())
    if total_weight > 1:
        values /= total_weight
        total_weight = 1.0
    target_weights = {symbol: float(weight) for symbol, weight in zip(symbols, values)}
    expected_return = float(mu @ values)
    variance = float(values @ sigma @ values)
    objective_value = float(expected_return - risk_aversion * variance)
    if not np.isfinite([expected_return, variance, objective_value]).all():
        raise RuntimeError("portfolio optimization returned non-finite statistics")
    return PortfolioTargets(
        MappingProxyType(target_weights),
        float(1 - total_weight),
        expected_return,
        variance,
        objective_value,
    )
