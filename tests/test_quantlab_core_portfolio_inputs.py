from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest.mock import patch

import numpy as np
import pytest
from quantlab_core import (
    CovarianceEstimate,
    DailyOHLCV,
    ExpectedReturns,
    average_daily_dollar_volume,
    xnys_sessions,
)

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


def test_average_daily_dollar_volume_means_raw_close_times_volume():
    signal_session = date(2024, 12, 31)
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    bars = [
        DailyOHLCV(
            symbol,
            day,
            close,
            close,
            close,
            close,
            volume,
            adjusted_open=close * 2,
            adjusted_high=close * 2,
            adjusted_low=close * 2,
            adjusted_close=close * 2,
            adjusted_volume=volume * 2,
            corporate_actions_status="verified",
        )
        for symbol, close, volume in (("AAA", 2.0, 10.0), ("BBB", 4.0, 5.0))
        for day in sessions
    ]
    bars.append(
        DailyOHLCV(
            "AAA", sessions[0] - timedelta(days=1), 1.0, 1.0, 1.0, 1.0, 10.0,
            corporate_actions_status="unknown",
        )
    )

    assert average_daily_dollar_volume(bars, ("AAA", "BBB"), signal_session) == {
        "AAA": 20.0,
        "BBB": 20.0,
    }


@pytest.mark.parametrize("status", ["unknown", "snapshot"])
def test_average_daily_dollar_volume_requires_verified_actions_in_window(status):
    signal_session = date(2024, 12, 31)
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    bars = [
        DailyOHLCV(
            "AAA", day, 1.0, 1.0, 1.0, 1.0, 10.0,
            corporate_actions_status="verified",
        )
        for day in sessions
    ]
    bars[-1] = replace(bars[-1], corporate_actions_status=status)

    with pytest.raises(ValueError, match="verified corporate actions"):
        average_daily_dollar_volume(bars, ("AAA",), signal_session)


@pytest.mark.parametrize("signal_session", [date(2024, 12, 28), datetime(2024, 12, 31)])
def test_average_daily_dollar_volume_requires_an_xnys_date(signal_session):
    with pytest.raises(ValueError, match="signal_session"):
        average_daily_dollar_volume((), ("AAA",), signal_session)


def test_average_daily_dollar_volume_rejects_missing_bar():
    signal_session = date(2024, 12, 31)
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    bars = [DailyOHLCV("AAA", day, 1.0, 1.0, 1.0, 1.0, 10.0) for day in sessions[:-1]]

    with pytest.raises(ValueError, match="missing bars"):
        average_daily_dollar_volume(bars, ("AAA",), signal_session)


def test_average_daily_dollar_volume_rejects_duplicate_bar():
    signal_session = date(2024, 12, 31)
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    bars = [DailyOHLCV("AAA", day, 1.0, 1.0, 1.0, 1.0, 10.0) for day in sessions]
    bars.append(DailyOHLCV("AAA", sessions[0], 2.0, 2.0, 2.0, 2.0, 10.0))

    with pytest.raises(ValueError, match="duplicate symbol/session"):
        average_daily_dollar_volume(bars, ("AAA",), signal_session)


def test_average_daily_dollar_volume_rejects_insufficient_sessions():
    signal_session = date(2024, 12, 31)
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    with (
        patch("quantlab_core.portfolio_inputs.xnys_sessions", return_value=sessions[-19:]),
        pytest.raises(ValueError, match="insufficient sessions"),
    ):
        average_daily_dollar_volume((), ("AAA",), signal_session)
