from dataclasses import replace
from datetime import date

import numpy as np
import pytest
from quantlab_core.calendar import xnys_sessions
from quantlab_core.covariance import (
    estimate_5d_covariance,
    estimate_5d_covariance_with_inputs,
)
from quantlab_core.market_data import DailyOHLCV
from quantlab_core.portfolio_inputs import CovarianceEstimate, ExpectedReturns


def bars_for(sessions, symbols=("AAA", "BBB"), *, adjusted=True):
    result = []
    for j, session in enumerate(sessions):
        for i, symbol in enumerate(symbols):
            opening = 100 + i * 20 + j * (i + 1) / 10
            result.append(
                DailyOHLCV(
                    symbol,
                    session,
                    opening,
                    opening + 1,
                    opening - 1,
                    opening,
                    1000,
                    adjusted_open=opening if adjusted else None,
                    adjusted_high=opening + 1 if adjusted else None,
                    adjusted_low=opening - 1 if adjusted else None,
                    adjusted_close=opening if adjusted else None,
                    corporate_actions_status="verified",
                )
            )
    return result


def test_estimate_uses_latest_252_non_overlapping_returns_and_ignores_future():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    as_of = sessions[-2]
    bars = bars_for(sessions)
    expected = ExpectedReturns(as_of, {"BBB": 0.01, "AAA": 0.02})
    estimate = estimate_5d_covariance(bars, expected)
    assert isinstance(estimate, CovarianceEstimate)
    assert estimate.signal_session == as_of
    assert estimate.symbols == ("AAA", "BBB")
    truncated = estimate_5d_covariance([b for b in bars if b.session <= as_of], expected)
    assert np.allclose(estimate.values, truncated.values)


def test_unrelated_and_future_rows_do_not_affect_as_of_estimate():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    as_of = sessions[-2]
    expected = ExpectedReturns(as_of, {"AAA": 0.01})
    bars = bars_for(sessions, ("AAA",))
    estimate = estimate_5d_covariance(bars, expected)
    future = sessions[-1]
    extra = DailyOHLCV("ZZZ", future, 10, 11, 9, 10, 0)
    assert np.allclose(
        estimate.values,
        estimate_5d_covariance([*bars, extra, extra], expected).values,
    )


def test_covariance_inputs_are_exact_ordered_union_of_return_sessions():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    as_of = sessions[-2]
    expected = ExpectedReturns(as_of, {"BBB": 0.01, "AAA": 0.02})
    bars = bars_for(sessions)
    estimate, used = estimate_5d_covariance_with_inputs(bars, expected)
    endpoint_indices = list(range(sessions.index(as_of), -1, -5))[:252]
    first_index = endpoint_indices[-1] - 5
    used_sessions = sessions[first_index : sessions.index(as_of) + 1]
    expected_keys = tuple(
        (symbol, session) for symbol in ("AAA", "BBB") for session in sorted(used_sessions)
    )
    assert tuple((bar.symbol, bar.session) for bar in used) == expected_keys
    assert np.array_equal(estimate_5d_covariance(bars, expected).values, estimate.values)

    irrelevant = [
        DailyOHLCV("AAA", date(2019, 12, 31), 1, 1, 1, 1, 0),
        DailyOHLCV("ZZZ", as_of, 1, 1, 1, 1, 0),
        DailyOHLCV("AAA", sessions[-1], 1, 1, 1, 1, 0),
    ]
    with_irrelevant, with_inputs = estimate_5d_covariance_with_inputs(
        [*bars, *irrelevant], expected
    )
    assert np.array_equal(estimate.values, with_irrelevant.values)
    assert with_inputs == used


def test_raw_fallback_requires_neutral_actions_and_mixed_prices_rejected():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    expected = ExpectedReturns(sessions[-1], {"AAA": 0.01})
    bars = bars_for(sessions, ("AAA",), adjusted=False)
    assert estimate_5d_covariance(bars, expected).symbols == ("AAA",)
    as_of_index = sessions.index(expected.signal_session)
    endpoint_indices = list(range(as_of_index, -1, -5))[:252]
    required_sessions = {
        sessions[index] for endpoint in endpoint_indices for index in (endpoint, endpoint - 5)
    }
    relevant = sorted(required_sessions)
    action = DailyOHLCV(
        "AAA",
        relevant[1],
        100,
        101,
        99,
        100,
        1000,
        adjusted_open=100,
        adjusted_high=101,
        adjusted_low=99,
        adjusted_close=100,
    )
    raw_action = DailyOHLCV(
        "AAA", relevant[1], 100, 101, 99, 100, 1000, dividend_cash=1,
        corporate_actions_status="verified",
    )
    with pytest.raises(ValueError, match="neutral corporate actions"):
        estimate_5d_covariance(
            [b for b in bars if b.session != raw_action.session] + [raw_action], expected
        )
    mixed = bars.copy()
    target = next(i for i, bar in enumerate(mixed) if bar.session == relevant[1])
    mixed[target] = action
    with pytest.raises(ValueError, match="mixed adjusted and raw"):
        estimate_5d_covariance(mixed, expected)


def test_unverified_snapshot_blocks_covariance_for_raw_and_adjusted_prices():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    as_of = sessions[-1]
    expected = ExpectedReturns(as_of, {"AAA": 0.01})
    raw_bars = bars_for(sessions, ("AAA",), adjusted=False)
    raw_bars[-1] = replace(raw_bars[-1], corporate_actions_status="snapshot")
    with pytest.raises(ValueError, match="verified corporate actions"):
        estimate_5d_covariance(raw_bars, expected)

    adjusted_bars = [
        replace(bar, corporate_actions_status="snapshot") for bar in bars_for(sessions, ("AAA",))
    ]
    with pytest.raises(ValueError, match="verified corporate actions"):
        estimate_5d_covariance(adjusted_bars, expected)


def test_single_symbol_oas_uses_population_variance_of_non_overlapping_returns():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    as_of = sessions[-1]
    bars = bars_for(sessions, ("AAA",))
    expected = ExpectedReturns(as_of, {"AAA": 0.01})
    endpoints = sessions[sessions.index(as_of) :: -5][:252]
    prices = {bar.session: bar.adjusted_open for bar in bars}
    returns = [
        prices[endpoint] / prices[sessions[sessions.index(endpoint) - 5]] - 1
        for endpoint in endpoints
    ]

    estimate = estimate_5d_covariance(bars, expected)

    assert estimate.values[0][0] == pytest.approx(np.var(returns, ddof=0))


def test_missing_duplicate_and_invalid_bars_fail_closed():
    sessions = xnys_sessions(date(2020, 1, 1), date(2026, 1, 1))
    expected = ExpectedReturns(sessions[-1], {"AAA": 0.01})
    bars = bars_for(sessions, ("AAA",))
    with pytest.raises(ValueError, match="missing required"):
        estimate_5d_covariance([bar for bar in bars if bar.session != sessions[-1]], expected)
    with pytest.raises(ValueError, match="duplicate"):
        estimate_5d_covariance(bars + [bars[0]], expected)
    with pytest.raises(ValueError, match="only DailyOHLCV"):
        estimate_5d_covariance([*bars, object()], expected)
