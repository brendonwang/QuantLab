from datetime import date, datetime

import numpy as np
import pytest
from quantlab_core import CovarianceEstimate, ExpectedReturns

SESSION = date(2024, 1, 2)


def test_expected_returns_are_normalized_immutable_and_horizon_bound():
    inputs = ExpectedReturns(SESSION, {"spy": 0.03, "qqq": -0.02})

    assert dict(inputs.values) == {"QQQ": -0.02, "SPY": 0.03}
    with pytest.raises(TypeError):
        inputs.values["SPY"] = 0
    with pytest.raises(ValueError, match="five-session"):
        ExpectedReturns(SESSION, {"SPY": 0.01}, horizon_sessions=1)
    with pytest.raises(ValueError, match="five-session"):
        ExpectedReturns(SESSION, {"SPY": 0.01}, horizon_sessions=5.0)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"spy": 0.0, "SPY": 0.1}, "duplicate normalized"),
        ({"SPY": float("nan")}, "finite"),
        ({"SPY": -1.01}, "below -1"),
    ],
)
def test_expected_returns_reject_invalid_values(values, message):
    with pytest.raises(ValueError, match=message):
        ExpectedReturns(SESSION, values)


def test_covariance_contract_is_immutable_and_matches_expected_returns():
    covariance = [[0.02, 0.01], [0.01, 0.03]]
    estimate = CovarianceEstimate(SESSION, ("QQQ", "SPY"), covariance)
    expected = ExpectedReturns(SESSION, {"SPY": 0.01, "QQQ": 0.02})
    covariance[0][0] = 9

    estimate.validate_against(expected)
    assert estimate.values == ((0.02, 0.01), (0.01, 0.03))
    with pytest.raises(ValueError, match="same signal session"):
        CovarianceEstimate(
            date(2024, 1, 3), ("QQQ", "SPY"), [[0.02, 0], [0, 0.03]]
        ).validate_against(expected)


def test_covariance_contract_accepts_numpy_arrays():
    estimate = CovarianceEstimate(SESSION, np.array(["QQQ", "SPY"]), np.diag([0.02, 0.03]))

    assert estimate.values == ((0.02, 0.0), (0.0, 0.03))


@pytest.mark.parametrize(
    ("symbols", "matrix", "message"),
    [
        (("SPY", "QQQ"), [[0.02, 0], [0, 0.03]], "sorted"),
        (("QQQ", "SPY"), [[0.02, 0.1], [0, 0.03]], "symmetric"),
        (("QQQ", "SPY"), [[0.02, 0.1], [0.1, 0.03]], "positive semidefinite"),
        (("QQQ", "SPY"), [[1e-12, 0], [0, -5e-11]], "positive semidefinite"),
        (("QQQ", "SPY"), [[1e-12, 5e-11], [0, 1e-12]], "symmetric"),
        (("QQQ",), [[0.02, 0]], "square"),
        ("SPY", [[0.02]], "sequence"),
    ],
)
def test_covariance_contract_rejects_invalid_matrices(symbols, matrix, message):
    with pytest.raises(ValueError, match=message):
        CovarianceEstimate(SESSION, symbols, matrix)


@pytest.mark.parametrize("session", [date(2024, 1, 6), datetime(2024, 1, 2)])
def test_optimization_inputs_require_an_xnys_date_without_time(session):
    with pytest.raises(ValueError, match="signal_session"):
        ExpectedReturns(session, {"SPY": 0.01})
