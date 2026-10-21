"""Five-session covariance estimation from daily market bars."""

from collections.abc import Iterable
from datetime import date

import numpy as np

from .calendar import xnys_sessions
from .data_quality import verify_complete_daily_interval
from .market_data import DailyOHLCV
from .portfolio_inputs import CovarianceEstimate, ExpectedReturns


def estimate_5d_covariance(
    bars: Iterable[DailyOHLCV], expected_returns: ExpectedReturns
) -> CovarianceEstimate:
    """Estimate unannualized OAS-shrunk covariance from trailing non-overlapping returns."""
    estimate, _ = estimate_5d_covariance_with_inputs(bars, expected_returns)
    return estimate


def estimate_5d_covariance_with_inputs(
    bars: Iterable[DailyOHLCV], expected_returns: ExpectedReturns
) -> tuple[CovarianceEstimate, tuple[DailyOHLCV, ...]]:
    """Estimate covariance and return the ordered bars used by its 252 observations."""
    if not isinstance(expected_returns, ExpectedReturns):
        raise TypeError("expected_returns must be an ExpectedReturns")
    if isinstance(bars, (str, bytes)):
        raise ValueError("bars must be an iterable of DailyOHLCV")
    try:
        rows = tuple(bars)
    except TypeError as exc:
        raise ValueError("bars must be an iterable of DailyOHLCV") from exc
    if any(not isinstance(bar, DailyOHLCV) for bar in rows):
        raise ValueError("bars must contain only DailyOHLCV")
    symbols = tuple(expected_returns.values)
    rows = tuple(
        bar
        for bar in rows
        if bar.symbol in symbols and bar.session <= expected_returns.signal_session
    )
    keys = [(bar.symbol, bar.session) for bar in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("bars contain duplicate symbol/session rows")

    as_of = expected_returns.signal_session
    sessions = xnys_sessions(date(as_of.year - 7, 1, 1), as_of)
    endpoint_index = sessions.index(as_of)
    endpoints = sessions[endpoint_index::-5][:252]
    if len(endpoints) != 252:
        raise ValueError("insufficient XNYS history for 252 return observations")
    first_index = sessions.index(endpoints[-1]) - 5
    window_sessions = sessions[first_index : endpoint_index + 1]
    needed = {(symbol, session) for symbol in symbols for session in window_sessions}
    by_key = {(bar.symbol, bar.session): bar for bar in rows if bar.session <= as_of}
    missing = needed.difference(by_key)
    if missing:
        raise ValueError("bars are missing required symbol/session rows")

    ordered_needed = tuple(sorted(needed))
    window_bars = [by_key[key] for key in ordered_needed]
    adjusted_flags = [bar.adjusted_open is not None for bar in window_bars]
    if any(adjusted_flags) and not all(adjusted_flags):
        raise ValueError("mixed adjusted and raw price bases")
    adjusted = all(adjusted_flags)
    if not adjusted and any(
        bar.corporate_actions_status != "verified" for bar in window_bars
    ):
        raise ValueError("raw opens require verified corporate actions")
    if not adjusted:
        for symbol in symbols:
            verify_complete_daily_interval(
                (bar for bar in window_bars if bar.symbol == symbol), window_sessions
            )
    if not adjusted and any(bar.dividend_cash != 0 or bar.split_factor != 1 for bar in window_bars):
        raise ValueError("raw opens require neutral corporate actions")

    prices = {
        key: (bar.adjusted_open if adjusted else bar.open)
        for key, bar in by_key.items()
        if key in needed
    }
    observations = []
    for endpoint in endpoints:
        start = sessions[sessions.index(endpoint) - 5]
        observations.append(
            [prices[(symbol, endpoint)] / prices[(symbol, start)] - 1 for symbol in symbols]
        )
    values = np.asarray(observations, dtype=np.float64)
    centered = values - values.mean(axis=0)
    empirical = centered.T @ centered / len(values)
    p = empirical.shape[0]
    mu = float(np.trace(empirical) / p)
    alpha = float(np.mean(empirical**2))
    denominator = (len(values) + 1) * (alpha - mu**2 / p)
    shrinkage = 1.0 if denominator <= 0 else min(1.0, (alpha + mu**2) / denominator)
    covariance = (1 - shrinkage) * empirical + shrinkage * mu * np.eye(p)
    return CovarianceEstimate(as_of, symbols, covariance), tuple(
        by_key[key] for key in ordered_needed
    )
