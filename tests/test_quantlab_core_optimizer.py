from datetime import date

import cvxpy as cp
import pytest
from quantlab_core import (
    CovarianceEstimate,
    ExpectedReturns,
    PortfolioConstraints,
    PortfolioTargets,
    TransactionCostModel,
    optimize_portfolio,
)


def constrained(**kwargs):
    turnover_penalty = kwargs.pop("turnover_penalty", 0.0)
    cost_model = kwargs.pop("transaction_cost_model", TransactionCostModel(0, 0))
    return PortfolioConstraints(
        signal_session=date(2024, 1, 3),
        current_weights={"SPY": 0.0},
        turnover_penalty=turnover_penalty,
        transaction_cost_model=cost_model,
        **kwargs,
    )


def one_asset_inputs(return_value=0.5):
    session = date(2024, 1, 3)
    return (
        ExpectedReturns(session, {"SPY": return_value}),
        CovarianceEstimate(session, ("SPY",), ((0.0,),)),
    )


def test_optimizer_applies_weight_cap_and_keeps_remainder_as_cash():
    expected = ExpectedReturns(date(2024, 1, 3), {"SPY": 0.1})
    covariance = CovarianceEstimate(date(2024, 1, 3), ("SPY",), ((0.01,),))

    targets = optimize_portfolio(expected, covariance, risk_aversion=1)

    assert isinstance(targets, PortfolioTargets)
    assert targets.weights["SPY"] == pytest.approx(0.2, abs=1e-6)
    assert targets.cash_weight == pytest.approx(0.8, abs=1e-6)
    assert targets.expected_return == pytest.approx(0.02, abs=1e-6)
    assert targets.variance == pytest.approx(0.0004, abs=1e-6)
    assert targets.objective_value == pytest.approx(0.0196, abs=1e-6)


def test_optimizer_keeps_cash_when_all_expected_returns_are_negative():
    expected = ExpectedReturns(date(2024, 1, 3), {"SPY": -0.1})
    covariance = CovarianceEstimate(date(2024, 1, 3), ("SPY",), ((0.01,),))

    targets = optimize_portfolio(expected, covariance, risk_aversion=1)

    assert targets.weights["SPY"] == pytest.approx(0, abs=1e-6)
    assert targets.cash_weight == pytest.approx(1, abs=1e-6)


def test_optimizer_enforces_total_budget_before_solving():
    session = date(2024, 1, 3)
    symbols = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")
    expected = ExpectedReturns(
        session,
        {symbol: value for symbol, value in zip(symbols, (0.20, 0.15, 0.10, 0.08, 0.06, 0.01))},
    )
    covariance = CovarianceEstimate(session, symbols, tuple((0.0,) * 6 for _ in symbols))

    targets = optimize_portfolio(expected, covariance, risk_aversion=1)

    assert [targets.weights[symbol] for symbol in symbols[:5]] == pytest.approx([0.2] * 5, abs=1e-6)
    assert targets.weights["FFF"] == pytest.approx(0, abs=1e-6)
    assert sum(targets.weights.values()) == pytest.approx(1, abs=1e-6)
    assert targets.cash_weight == pytest.approx(0, abs=1e-6)


def test_optimizer_requires_positive_explicit_risk_aversion():
    expected = ExpectedReturns(date(2024, 1, 3), {"SPY": 0.1})
    covariance = CovarianceEstimate(date(2024, 1, 3), ("SPY",), ((0.01,),))

    for risk_aversion in (0, -1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="risk_aversion"):
            optimize_portfolio(expected, covariance, risk_aversion)

    with pytest.raises(ValueError, match="risk_aversion"):
        optimize_portfolio(expected, covariance, 10**1000)


def test_optimizer_fails_closed_when_solver_status_is_not_optimal(monkeypatch):
    expected, covariance = one_asset_inputs()

    def infeasible(problem, *, solver):
        problem._status = cp.INFEASIBLE

    monkeypatch.setattr(cp.Problem, "solve", infeasible)
    with pytest.raises(RuntimeError, match="did not reach optimal status: infeasible"):
        optimize_portfolio(expected, covariance, 1)


def test_optimizer_sanitizes_solver_errors_without_fallback_targets(monkeypatch):
    expected, covariance = one_asset_inputs()

    def solver_error(problem, *, solver):
        raise cp.error.SolverError("backend details")

    monkeypatch.setattr(cp.Problem, "solve", solver_error)
    with pytest.raises(RuntimeError, match="portfolio optimization solver failed") as error:
        optimize_portfolio(expected, covariance, 1)

    assert isinstance(error.value.__cause__, cp.error.SolverError)
    assert "backend details" not in str(error.value)


def test_optimizer_projects_permitted_covariance_roundoff_to_psd():
    session = date(2024, 1, 3)
    expected = ExpectedReturns(session, {"AAA": 0.02, "BBB": 0.03})
    covariance = CovarianceEstimate(
        session,
        ("AAA", "BBB"),
        ((0.01, 0.0), (0.0, -1e-18)),
    )

    targets = optimize_portfolio(expected, covariance, risk_aversion=1)

    assert targets.variance >= 0
    with pytest.raises(TypeError):
        targets.weights["AAA"] = 0.5


def test_constraints_apply_turnover_and_transaction_cost_penalties():
    expected, covariance = one_asset_inputs()
    turnover_limited = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(turnover_penalty=1),
    )
    cost_limited = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(transaction_cost_model=TransactionCostModel(10_000, 0)),
    )
    costed_target = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(transaction_cost_model=TransactionCostModel(100, 0)),
    )
    assert turnover_limited.weights["SPY"] == pytest.approx(0, abs=1e-8)
    assert turnover_limited.turnover_fraction == pytest.approx(0, abs=1e-8)
    assert cost_limited.weights["SPY"] == pytest.approx(0, abs=1e-8)
    assert cost_limited.estimated_cost_fraction == pytest.approx(0, abs=1e-8)
    assert optimize_portfolio(expected, covariance, 1).turnover_fraction is None
    assert costed_target.estimated_cost_fraction == pytest.approx(0.002, abs=1e-6)
    assert costed_target.objective_value == pytest.approx(0.098, abs=1e-6)


def test_constraints_apply_cash_and_symbol_caps():
    expected, covariance = one_asset_inputs()
    cash_targets = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(min_cash_weight=0.6, symbol_max_weights={"SPY": 0.8}),
    )
    cap_targets = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(symbol_max_weights={"SPY": 0.1}),
    )
    assert cash_targets.weights["SPY"] == pytest.approx(0.4, abs=1e-6)
    assert cap_targets.weights["SPY"] == pytest.approx(0.1, abs=1e-6)


def test_constraints_limit_trade_by_adv_and_sector_lookthrough():
    expected, covariance = one_asset_inputs()
    liquidity = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(average_daily_dollar_volume={"SPY": 100}, portfolio_equity=1000),
    )
    sectors = optimize_portfolio(
        expected,
        covariance,
        1,
        constraints=constrained(
            sector_exposures={"SPY": {"technology": 0.4, "other": 0.6}},
            max_sector_exposure=0.1,
        ),
    )
    assert liquidity.weights["SPY"] == pytest.approx(0.001, abs=1e-6)
    assert sectors.weights["SPY"] == pytest.approx(1 / 6, abs=1e-6)
    assert sectors.actual_sector_exposure == pytest.approx({"other": 0, "technology": 0})
    assert sectors.target_sector_exposure == pytest.approx(
        {"other": 0.1, "technology": 1 / 15}
    )
    assert sectors.turnover_fraction == pytest.approx(1 / 6, abs=1e-6)


def test_transaction_costs_count_buy_and_sell_turnover():
    session = date(2024, 1, 3)
    expected = ExpectedReturns(session, {"AAA": -1, "BBB": 0.5})
    covariance = CovarianceEstimate(session, ("AAA", "BBB"), ((0, 0), (0, 0)))
    constraints = PortfolioConstraints(
        signal_session=session,
        current_weights={"AAA": 0.2, "BBB": 0},
        turnover_penalty=0,
        transaction_cost_model=TransactionCostModel(100, 0),
    )

    targets = optimize_portfolio(expected, covariance, 1, constraints=constraints)

    assert targets.weights["AAA"] == pytest.approx(0, abs=1e-6)
    assert targets.weights["BBB"] == pytest.approx(0.2, abs=1e-6)
    assert targets.turnover_fraction == pytest.approx(0.4, abs=1e-6)
    assert targets.estimated_cost_fraction == pytest.approx(0.004, abs=1e-6)


def test_constraints_reject_misaligned_and_missing_inputs():
    expected, covariance = one_asset_inputs()
    with pytest.raises(ValueError, match="exact"):
        optimize_portfolio(
            expected,
            covariance,
            1,
            constraints=PortfolioConstraints(
                date(2024, 1, 3), {"QQQ": 0}, 0, TransactionCostModel(0, 0)
            ),
        )
    with pytest.raises(ValueError, match="TransactionCostModel"):
        PortfolioConstraints(date(2024, 1, 3), {"SPY": 0}, 0, None)
    with pytest.raises(ValueError, match="supplied together"):
        constrained(sector_exposures={"SPY": {"tech": 1}})
    with pytest.raises(ValueError, match="exact"):
        optimize_portfolio(
            expected,
            covariance,
            1,
            constraints=constrained(
                average_daily_dollar_volume={"QQQ": 100}, portfolio_equity=1000
            ),
        )


def test_constraints_require_signal_session_alignment():
    expected, covariance = one_asset_inputs()
    mismatched = PortfolioConstraints(
        signal_session=date(2024, 1, 4),
        current_weights={"SPY": 0.0},
        turnover_penalty=0,
        transaction_cost_model=TransactionCostModel(0, 0),
    )

    with pytest.raises(ValueError, match="same signal session"):
        optimize_portfolio(expected, covariance, 1, constraints=mismatched)


def test_t065_preserves_global_twenty_percent_cap_without_symbol_override():
    expected, covariance = one_asset_inputs()

    with pytest.raises(ValueError, match="20% cap"):
        optimize_portfolio(expected, covariance, 1, 0.21)

    with pytest.raises(ValueError, match="20% cap"):
        optimize_portfolio(expected, covariance, 1, 0.21, constraints=constrained())
