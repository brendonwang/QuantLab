"""Validated five-session inputs for portfolio optimization."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import fsum, isfinite
from numbers import Real
from types import MappingProxyType

import numpy as np

from .calendar import is_xnys_session, xnys_sessions
from .data_quality import verify_complete_daily_interval
from .market_data import DailyOHLCV, _symbol

OPTIMIZATION_HORIZON_SESSIONS = 5


def average_daily_dollar_volume(
    bars: Iterable[DailyOHLCV], symbols: Sequence[str], signal_session: date
) -> dict[str, float]:
    """Estimate mean raw close-times-volume over the prior 20 XNYS sessions."""
    signal_session = _signal_session(signal_session)
    sessions = xnys_sessions(signal_session - timedelta(days=40), signal_session)[-20:]
    if len(sessions) != 20:
        raise ValueError("insufficient sessions for liquidity estimates")
    try:
        rows = iter(bars)
    except TypeError as exc:
        raise ValueError("bars must be an iterable of DailyOHLCV") from exc
    by_key = {}
    for bar in rows:
        if not isinstance(bar, DailyOHLCV):
            raise ValueError("bars must contain only DailyOHLCV")
        key = (bar.symbol, bar.session)
        if key in by_key:
            raise ValueError("bars contain duplicate symbol/session rows")
        by_key[key] = bar
    missing = {
        (symbol, session)
        for symbol in symbols
        for session in sessions
        if (symbol, session) not in by_key
    }
    if missing:
        raise ValueError("missing bars for signal-date liquidity estimates")
    if any(
        by_key[(symbol, session)].corporate_actions_status != "verified"
        for symbol in symbols
        for session in sessions
    ):
        raise ValueError("liquidity estimates require verified corporate actions")
    for symbol in symbols:
        verify_complete_daily_interval(
            (by_key[(symbol, session)] for session in sessions), sessions
        )
    result = {
        symbol: fsum(
            by_key[(symbol, session)].close * by_key[(symbol, session)].volume
            for session in sessions
        )
        / len(sessions)
        for symbol in symbols
    }
    if any(not isfinite(value) or value < 0 for value in result.values()):
        raise ValueError("liquidity estimates must be finite")
    return result


def _signal_session(value: date) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError("signal_session must be a date")
    if not is_xnys_session(value):
        raise ValueError("signal_session must be an XNYS session")
    return value


def _ticker(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("symbols must be strings")
    return _symbol(value)


def _finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be finite")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


@dataclass(frozen=True)
class ExpectedReturns:
    """Five-session simple-return forecasts, keyed by normalized symbol."""

    signal_session: date
    values: Mapping[str, float]
    horizon_sessions: int = OPTIMIZATION_HORIZON_SESSIONS

    def __post_init__(self) -> None:
        session = _signal_session(self.signal_session)
        if (
            isinstance(self.horizon_sessions, bool)
            or not isinstance(self.horizon_sessions, int)
            or self.horizon_sessions != OPTIMIZATION_HORIZON_SESSIONS
        ):
            raise ValueError("optimization inputs must use a five-session horizon")
        if not isinstance(self.values, Mapping) or not self.values:
            raise ValueError("expected returns must contain at least one symbol")
        normalized: dict[str, float] = {}
        for raw_symbol, raw_value in self.values.items():
            symbol = _ticker(raw_symbol)
            value = _finite(raw_value, "expected return")
            if value < -1:
                raise ValueError("expected simple returns cannot be below -1")
            if symbol in normalized:
                raise ValueError("expected returns contain duplicate normalized symbols")
            normalized[symbol] = value
        object.__setattr__(self, "signal_session", session)
        object.__setattr__(self, "values", MappingProxyType(dict(sorted(normalized.items()))))


@dataclass(frozen=True)
class CovarianceEstimate:
    """Unannualized covariance of five-session simple returns in symbol order."""

    signal_session: date
    symbols: tuple[str, ...]
    values: Sequence[Sequence[float]] | np.ndarray
    horizon_sessions: int = OPTIMIZATION_HORIZON_SESSIONS

    def __post_init__(self) -> None:
        session = _signal_session(self.signal_session)
        if (
            isinstance(self.horizon_sessions, bool)
            or not isinstance(self.horizon_sessions, int)
            or self.horizon_sessions != OPTIMIZATION_HORIZON_SESSIONS
        ):
            raise ValueError("optimization inputs must use a five-session horizon")
        if isinstance(self.symbols, (str, bytes)):
            raise ValueError("covariance symbols must be a sequence")
        try:
            symbols = tuple(_ticker(symbol) for symbol in self.symbols)
        except TypeError as exc:
            raise ValueError("covariance symbols must be a sequence") from exc
        if not symbols or len(set(symbols)) != len(symbols):
            raise ValueError("covariance symbols must be non-empty and unique")
        if symbols != tuple(sorted(symbols)):
            raise ValueError("covariance symbols must be sorted")
        if isinstance(self.values, (str, bytes)):
            raise ValueError("covariance must be a square matrix")
        try:
            rows = tuple(tuple(row) for row in self.values)
        except TypeError as exc:
            raise ValueError("covariance must be a square matrix") from exc
        if any(isinstance(row, (str, bytes)) for row in self.values):
            raise ValueError("covariance must be a square matrix")
        size = len(symbols)
        if len(rows) != size or any(len(row) != size for row in rows):
            raise ValueError("covariance must be square and match its symbols")
        array = np.asarray(rows)
        if array.dtype.kind not in "iuf":
            raise ValueError("covariance must contain numeric values")
        array = array.astype(np.float64)
        if not np.isfinite(array).all():
            raise ValueError("covariance must be finite")
        scale = float(np.max(np.abs(array)))
        scaled = array / scale if scale else array
        tolerance = np.finfo(np.float64).eps * size * 8
        if not np.allclose(scaled, scaled.T, rtol=0, atol=tolerance):
            raise ValueError("covariance must be symmetric")
        symmetric = 0.5 * scaled + 0.5 * scaled.T
        if float(np.linalg.eigvalsh(symmetric)[0]) < -tolerance:
            raise ValueError("covariance must be positive semidefinite")
        canonical = tuple(tuple(float(value * scale) for value in row) for row in symmetric)
        object.__setattr__(self, "signal_session", session)
        object.__setattr__(self, "symbols", symbols)
        object.__setattr__(self, "values", canonical)

    def validate_against(self, expected_returns: ExpectedReturns) -> None:
        """Require forecasts and risk estimates for the same session and universe."""
        if not isinstance(expected_returns, ExpectedReturns):
            raise TypeError("expected_returns must be an ExpectedReturns")
        if self.signal_session != expected_returns.signal_session:
            raise ValueError("optimization inputs must use the same signal session")
        if self.horizon_sessions != expected_returns.horizon_sessions:
            raise ValueError("optimization inputs must use the same return horizon")
        if self.symbols != tuple(expected_returns.values):
            raise ValueError("optimization inputs must use the same symbols")
