from datetime import date

import pytest
from quantlab_core import CovarianceEstimate, ExpectedReturns, PortfolioTargets, optimize_portfolio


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


def test_optimizer_requires_positive_explicit_risk_aversion():
    expected = ExpectedReturns(date(2024, 1, 3), {"SPY": 0.1})
    covariance = CovarianceEstimate(date(2024, 1, 3), ("SPY",), ((0.01,),))

    for risk_aversion in (0, -1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="risk_aversion"):
            optimize_portfolio(expected, covariance, risk_aversion)

    with pytest.raises(ValueError, match="risk_aversion"):
        optimize_portfolio(expected, covariance, 10**1000)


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
