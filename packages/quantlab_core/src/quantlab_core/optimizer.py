"""Long-only mean-variance portfolio optimization."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from math import fsum, isfinite
from numbers import Real
from types import MappingProxyType

import cvxpy as cp
import numpy as np

from .calendar import is_xnys_session
from .market_data import _symbol
from .portfolio_inputs import CovarianceEstimate, ExpectedReturns
from .transaction_costs import TransactionCostModel


def _number(value: object, name: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be finite and at least {minimum}")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite and at least {minimum}") from exc
    if not isfinite(result) or result < minimum:
        raise ValueError(f"{name} must be finite and at least {minimum}")
    return result


def _symbol_values(
    values: Mapping[str, object], name: str, *, minimum: float = 0.0
) -> dict[str, float]:
    if not isinstance(values, Mapping):
        raise ValueError(f"{name} must be a mapping")
    normalized = {}
    for raw_symbol, value in values.items():
        if not isinstance(raw_symbol, str):
            raise ValueError(f"{name} symbols must be strings")
        symbol = _symbol(raw_symbol)
        if symbol in normalized:
            raise ValueError(f"{name} contains duplicate normalized symbols")
        normalized[symbol] = _number(value, name, minimum=minimum)
    return dict(sorted(normalized.items()))


def _aggregate_sector_exposure(
    weights: Mapping[str, float],
    sector_exposures: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, float] | None:
    if sector_exposures is None:
        return None
    totals: dict[str, list[float]] = {}
    for symbol, sectors in sector_exposures.items():
        for sector, fraction in sectors.items():
            totals.setdefault(sector, []).append(weights.get(symbol, 0.0) * fraction)
    return {sector: fsum(values) for sector, values in sorted(totals.items())}


@dataclass(frozen=True)
class PortfolioConstraints:
    """Signal-close inputs; turnover penalty uses five-session return units.

    ADV is the 20-session mean raw dollar volume through ``signal_session``;
    sector fractions must cover each position's full weight.
    """

    signal_session: date
    current_weights: Mapping[str, float]
    turnover_penalty: float
    transaction_cost_model: TransactionCostModel
    min_cash_weight: float = 0.0
    symbol_max_weights: Mapping[str, float] | None = None
    average_daily_dollar_volume: Mapping[str, float] | None = None
    portfolio_equity: float | None = None
    participation_rate: float = 0.01
    sector_exposures: Mapping[str, Mapping[str, float]] | None = None
    max_sector_exposure: float | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.signal_session, date)
            or isinstance(self.signal_session, datetime)
            or not is_xnys_session(self.signal_session)
        ):
            raise ValueError("signal_session must be an XNYS session")
        current = _symbol_values(self.current_weights, "current_weights")
        if not isinstance(self.transaction_cost_model, TransactionCostModel):
            raise ValueError("constraints require a TransactionCostModel")
        penalty = _number(self.turnover_penalty, "turnover_penalty")
        cash = _number(self.min_cash_weight, "min_cash_weight")
        participation = _number(self.participation_rate, "participation_rate")
        if cash > 1:
            raise ValueError("min_cash_weight must be in [0, 1]")
        if participation > 1:
            raise ValueError("participation_rate must be in [0, 1]")

        caps = None
        if self.symbol_max_weights is not None:
            caps = _symbol_values(self.symbol_max_weights, "symbol_max_weights")
            if any(value > 1 for value in caps.values()):
                raise ValueError("symbol_max_weights must be in [0, 1]")

        adv = None
        if self.average_daily_dollar_volume is not None:
            adv = _symbol_values(self.average_daily_dollar_volume, "average_daily_dollar_volume")
        if (adv is None) != (self.portfolio_equity is None):
            raise ValueError(
                "average_daily_dollar_volume and portfolio_equity must be supplied together"
            )
        equity = (
            None
            if self.portfolio_equity is None
            else _number(self.portfolio_equity, "portfolio_equity", minimum=0.0)
        )
        if equity == 0:
            raise ValueError("portfolio_equity must be positive")

        sectors = None
        if self.sector_exposures is not None:
            if not isinstance(self.sector_exposures, Mapping):
                raise ValueError("sector_exposures must be a mapping")
            sectors = {}
            for raw_symbol, exposure in self.sector_exposures.items():
                if not isinstance(raw_symbol, str):
                    raise ValueError("sector exposure symbols must be strings")
                symbol = _symbol(raw_symbol)
                if symbol in sectors or not isinstance(exposure, Mapping) or not exposure:
                    raise ValueError(
                        "sector exposures must map each symbol to non-empty sector weights"
                    )
                rows = {}
                for sector, fraction in exposure.items():
                    if not isinstance(sector, str) or not sector or sector != sector.strip():
                        raise ValueError("sector names must be non-empty strings")
                    if sector in rows:
                        raise ValueError("sector exposures contain duplicate sectors")
                    rows[sector] = _number(fraction, "sector exposure")
                if any(value > 1 for value in rows.values()) or abs(sum(rows.values()) - 1) > 1e-9:
                    raise ValueError("each symbol's sector exposures must sum to one")
                sectors[symbol] = MappingProxyType(dict(sorted(rows.items())))
            sectors = dict(sorted(sectors.items()))
        sector_cap = (
            None
            if self.max_sector_exposure is None
            else _number(self.max_sector_exposure, "max_sector_exposure")
        )
        if (sectors is None) != (sector_cap is None):
            raise ValueError("sector_exposures and max_sector_exposure must be supplied together")
        if sector_cap is not None and sector_cap > 1:
            raise ValueError("max_sector_exposure must be in [0, 1]")

        object.__setattr__(self, "current_weights", MappingProxyType(current))
        object.__setattr__(self, "signal_session", self.signal_session)
        object.__setattr__(self, "turnover_penalty", penalty)
        object.__setattr__(self, "min_cash_weight", cash)
        object.__setattr__(self, "participation_rate", participation)
        object.__setattr__(
            self, "symbol_max_weights", None if caps is None else MappingProxyType(caps)
        )
        object.__setattr__(
            self,
            "average_daily_dollar_volume",
            None if adv is None else MappingProxyType(adv),
        )
        object.__setattr__(self, "portfolio_equity", equity)
        object.__setattr__(
            self, "sector_exposures", None if sectors is None else MappingProxyType(sectors)
        )
        object.__setattr__(self, "max_sector_exposure", sector_cap)


@dataclass(frozen=True)
class PortfolioTargets:
    """Targets, five-session statistics, and T065 costs as a fraction of equity."""

    weights: Mapping[str, float]
    cash_weight: float
    expected_return: float
    variance: float
    objective_value: float
    turnover_fraction: float | None = None
    estimated_cost_fraction: float | None = None
    actual_sector_exposure: Mapping[str, float] | None = None
    target_sector_exposure: Mapping[str, float] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "weights", MappingProxyType(dict(sorted(self.weights.items()))))
        for name in ("actual_sector_exposure", "target_sector_exposure"):
            exposure = getattr(self, name)
            if exposure is None:
                continue
            if not isinstance(exposure, Mapping):
                raise ValueError(f"{name} must be a mapping")
            values = {}
            for sector, raw in exposure.items():
                error = f"{name} must contain finite sector weights summing to at most one"
                if (
                    not isinstance(sector, str)
                    or not sector
                    or isinstance(raw, bool)
                    or not isinstance(raw, Real)
                ):
                    raise ValueError(error)
                try:
                    value = float(raw)
                except OverflowError as exc:
                    raise ValueError(error) from exc
                if not isfinite(value) or not 0 <= value <= 1:
                    raise ValueError(error)
                values[sector] = value
            values = dict(sorted(values.items()))
            if fsum(values.values()) > 1 + 1e-9:
                raise ValueError(
                    f"{name} must contain finite sector weights summing to at most one"
                )
            object.__setattr__(self, name, MappingProxyType(values))


def optimize_portfolio(
    expected_returns: ExpectedReturns,
    covariance: CovarianceEstimate,
    risk_aversion: float,
    max_weight: float = 0.20,
    *,
    constraints: PortfolioConstraints | None = None,
) -> PortfolioTargets:
    """Maximize five-session return less risk, turnover, and estimated-cost penalties."""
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
    if constraints is not None and not isinstance(constraints, PortfolioConstraints):
        raise TypeError("constraints must be a PortfolioConstraints")
    if constraints is not None and constraints.signal_session != expected_returns.signal_session:
        raise ValueError("constraints and expected returns must use the same signal session")

    symbols = tuple(expected_returns.values)
    if max_weight > 0.20 and (
        constraints is None
        or constraints.symbol_max_weights is None
        or set(constraints.symbol_max_weights) != set(symbols)
    ):
        raise ValueError(
            "max_weight exceeds the 20% cap; supply per-symbol caps for the full universe"
        )
    mu = np.array([expected_returns.values[symbol] for symbol in symbols])
    sigma = np.array(covariance.values)
    # Remove only negative round-off permitted by CovarianceEstimate's PSD tolerance.
    eigenvalues, eigenvectors = np.linalg.eigh(sigma)
    sigma = (eigenvectors * np.maximum(eigenvalues, 0.0)) @ eigenvectors.T
    weights = cp.Variable(len(symbols))
    objective = mu @ weights - risk_aversion * cp.quad_form(weights, cp.psd_wrap(sigma))
    bounds = np.full(len(symbols), max_weight)
    terms = [weights >= 0, weights <= bounds]
    current = np.zeros(len(symbols))
    max_invested = 1.0
    cost_rate = None
    max_delta = None
    exposure = None
    if constraints is not None:
        if tuple(constraints.current_weights) != symbols:
            raise ValueError("current_weights must cover the exact expected-return symbol universe")
        current = np.array([constraints.current_weights[symbol] for symbol in symbols])
        if current.sum() > 1 + 1e-9:
            raise ValueError("current_weights must be long-only and sum to at most one")
        if constraints.symbol_max_weights is not None:
            unknown = set(constraints.symbol_max_weights) - set(symbols)
            if unknown:
                raise ValueError(
                    "symbol_max_weights contain symbols outside the optimizer universe"
                )
            for index, symbol in enumerate(symbols):
                if symbol in constraints.symbol_max_weights:
                    bounds[index] = constraints.symbol_max_weights[symbol]
        terms[1] = weights <= bounds
        max_invested = 1 - constraints.min_cash_weight
        change = weights - current
        # L1 counts both buy and sell notionals, matching D-016's per-fill cost model.
        turnover_expr = cp.norm1(change)
        cost_rate = (
            constraints.transaction_cost_model.commission_bps / 10_000
            + constraints.transaction_cost_model.slippage_bps / 10_000
        )
        total_turnover_penalty = constraints.turnover_penalty + cost_rate
        if not isfinite(cost_rate) or not isfinite(total_turnover_penalty):
            raise ValueError("turnover and transaction-cost penalties must be finite")
        objective -= total_turnover_penalty * turnover_expr

        if constraints.average_daily_dollar_volume is not None:
            if tuple(constraints.average_daily_dollar_volume) != symbols:
                raise ValueError(
                    "average_daily_dollar_volume must cover the exact optimizer symbol universe"
                )
            max_delta = np.array(
                [
                    min(
                        1.0,
                        constraints.average_daily_dollar_volume[symbol]
                        / constraints.portfolio_equity
                        * constraints.participation_rate,
                    )
                    if constraints.participation_rate
                    else 0.0
                    for symbol in symbols
                ]
            )
            if not np.isfinite(max_delta).all():
                raise ValueError("liquidity constraints must be finite")
            terms.extend((change <= max_delta, -change <= max_delta))
        if constraints.sector_exposures is not None:
            if tuple(constraints.sector_exposures) != symbols:
                raise ValueError("sector_exposures must cover the exact optimizer symbol universe")
            sectors = sorted(
                {sector for row in constraints.sector_exposures.values() for sector in row}
            )
            exposure = np.array(
                [
                    [constraints.sector_exposures[symbol].get(sector, 0.0) for symbol in symbols]
                    for sector in sectors
                ]
            )
            terms.append(exposure @ weights <= constraints.max_sector_exposure)

    # Enforce the long-only, unlevered budget inside the optimization. Post-solve
    # scaling alone changes the mean-variance optimum when the universe has more
    # than five assets at the default 20% cap.
    terms.append(cp.sum(weights) <= max_invested)
    problem = cp.Problem(cp.Maximize(objective), terms)
    try:
        problem.solve(solver=cp.CLARABEL)
    except cp.error.SolverError as error:
        raise RuntimeError("portfolio optimization solver failed") from error
    if problem.status != cp.OPTIMAL or weights.value is None:
        raise RuntimeError(f"portfolio optimization did not reach optimal status: {problem.status}")

    values = np.asarray(weights.value, dtype=float)
    if not np.isfinite(values).all():
        raise RuntimeError("portfolio optimization returned non-finite weights")
    tolerance = 1e-7
    if (
        np.any(values < -tolerance)
        or np.any(values > bounds + tolerance)
        or values.sum() > max_invested + tolerance
    ):
        raise RuntimeError("portfolio optimization returned weights outside constraints")
    if constraints is not None:
        changes = values - current
        if max_delta is not None and np.any(np.abs(changes) > max_delta + tolerance):
            raise RuntimeError(
                "portfolio optimization returned weights outside liquidity constraints"
            )
        if constraints.sector_exposures is not None and np.any(
            exposure @ values > constraints.max_sector_exposure + tolerance
        ):
            raise RuntimeError("portfolio optimization returned weights outside sector constraints")
    values = np.clip(values, 0, bounds)
    total_weight = float(values.sum())
    if constraints is None and total_weight > 1:
        values /= total_weight
        total_weight = 1.0
    elif constraints is not None:
        lower = np.zeros(len(symbols))
        if max_delta is not None:
            lower = np.maximum(0, current - max_delta)
            upper = np.minimum(bounds, current + max_delta)
            if np.any(lower > upper):
                raise RuntimeError("portfolio constraints are infeasible")
            values = np.minimum(np.maximum(values, lower), upper)

        excess = max(0.0, float(values.sum()) - max_invested)
        for index in range(len(symbols)):
            reduction = min(excess, max(0.0, values[index] - lower[index]))
            values[index] -= reduction
            excess -= reduction
            if excess <= 0:
                break
        if excess > 1e-12:
            raise RuntimeError("portfolio optimization returned weights below the cash reserve")

        total_weight = float(values.sum())
        cash_weight = 1 - total_weight
        if (
            np.any(values < 0)
            or np.any(values > bounds + 1e-12)
            or total_weight > max_invested + 1e-12
            or cash_weight + 1e-12 < constraints.min_cash_weight
            or (max_delta is not None and np.any(np.abs(values - current) > max_delta + 1e-12))
            or (
                exposure is not None
                and np.any(exposure @ values > constraints.max_sector_exposure + 1e-12)
            )
        ):
            raise RuntimeError("portfolio optimization returned weights outside constraints")

    target_weights = {symbol: float(weight) for symbol, weight in zip(symbols, values)}
    expected_return = float(mu @ values)
    variance = float(values @ sigma @ values)
    if constraints is not None:
        turnover_value = float(np.abs(values - current).sum())
        estimated_cost_value = turnover_value * cost_rate
        objective_value = float(
            expected_return
            - risk_aversion * variance
            - constraints.turnover_penalty * turnover_value
            - estimated_cost_value
        )
    else:
        turnover_value = estimated_cost_value = None
        objective_value = float(expected_return - risk_aversion * variance)
    statistics = [expected_return, variance, objective_value, total_weight, 1 - total_weight]
    if constraints is not None:
        statistics.extend((turnover_value, estimated_cost_value))
    if not np.isfinite(statistics).all():
        raise RuntimeError("portfolio optimization returned non-finite statistics")
    actual_sector_exposure = _aggregate_sector_exposure(
        {symbol: float(weight) for symbol, weight in zip(symbols, current)},
        None if constraints is None else constraints.sector_exposures,
    )
    target_sector_exposure = _aggregate_sector_exposure(
        target_weights, None if constraints is None else constraints.sector_exposures
    )
    return PortfolioTargets(
        target_weights,
        float(1 - total_weight),
        expected_return,
        variance,
        objective_value,
        turnover_value,
        estimated_cost_value,
        actual_sector_exposure,
        target_sector_exposure,
    )
