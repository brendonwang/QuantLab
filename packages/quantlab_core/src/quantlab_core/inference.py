"""Point-in-time forecasts from portable local models."""

from datetime import date, datetime
from math import isfinite
from typing import Iterable

import polars as pl

from .calendar import is_xnys_session, xnys_sessions
from .features import FEATURE_COLUMNS, build_point_in_time_features
from .lightgbm_regression import LightGBMRegressor
from .market_data import DailyOHLCV, _symbol
from .ridge import RidgeRegressor

_MODEL_TYPES = (RidgeRegressor, LightGBMRegressor)


def infer_five_session_returns(
    model: RidgeRegressor | LightGBMRegressor,
    bars: Iterable[DailyOHLCV],
    signal_session: date,
    eligible_symbols: Iterable[str],
    market_symbol: str = "SPY",
) -> pl.DataFrame:
    """Forecast absolute next-open to open-after-five-session returns.

    Eligibility is supplied for the signal close only. Bars after that close,
    stale-session substitution, and partially ready eligible universes fail closed.
    """
    if not isinstance(model, _MODEL_TYPES):
        raise TypeError("model must be a supported fitted regressor")
    if (
        not isinstance(signal_session, date)
        or isinstance(signal_session, datetime)
        or not is_xnys_session(signal_session)
    ):
        raise ValueError("signal_session must be an XNYS session date")

    normalized_symbols = tuple(_symbol(symbol) for symbol in eligible_symbols)
    if len(set(normalized_symbols)) != len(normalized_symbols):
        raise ValueError("eligible_symbols must be unique")
    symbols = tuple(sorted(normalized_symbols))
    if not symbols:
        raise ValueError("eligible_symbols must not be empty")
    market_symbol = _symbol(market_symbol)
    records = tuple(bars)
    if any(not isinstance(bar, DailyOHLCV) for bar in records):
        raise TypeError("bars must contain DailyOHLCV records")
    if any(bar.session > signal_session for bar in records):
        raise ValueError("bars after the signal session are not allowed")
    if not records or not any(bar.session == signal_session for bar in records):
        raise ValueError("signal-session bars are unavailable")

    history_sessions = {bar.session for bar in records}
    eligible_by_session = {session: () for session in history_sessions}
    eligible_by_session[signal_session] = symbols
    features = build_point_in_time_features(records, eligible_by_session, market_symbol)
    current = features.filter(pl.col("session") == signal_session).sort("symbol")
    if set(current["symbol"].to_list()) != set(symbols):
        raise ValueError("complete feature history is required for every eligible symbol")

    predictions = model.predict(current.select(FEATURE_COLUMNS))
    if not all(isfinite(float(value)) and float(value) >= -1 for value in predictions):
        raise ValueError("model produced an invalid absolute-return forecast")
    return pl.DataFrame(
        {
            "session": [signal_session] * len(symbols),
            "symbol": current["symbol"].to_list(),
            "expected_absolute_return_5d": predictions,
        },
        schema={
            "session": pl.Date,
            "symbol": pl.String,
            "expected_absolute_return_5d": pl.Float64,
        },
    )


def infer_five_session_return_series(
    model: RidgeRegressor | LightGBMRegressor, features: pl.DataFrame
) -> pl.DataFrame:
    """Apply one fitted model to an existing multi-session feature frame."""
    if not isinstance(model, _MODEL_TYPES):
        raise TypeError("model must be a supported fitted regressor")
    if not isinstance(features, pl.DataFrame):
        raise TypeError("features must be a Polars DataFrame")
    required = {"session", "symbol", *FEATURE_COLUMNS}
    if not required.issubset(features.columns):
        raise ValueError("features must include session, symbol, and all supported features")
    if features.is_empty():
        raise ValueError("features must contain at least one row")
    raw_symbols = features.get_column("symbol").to_list()
    if any(not isinstance(symbol, str) for symbol in raw_symbols):
        raise ValueError("features must contain valid ticker symbols")
    try:
        symbols = [_symbol(symbol) for symbol in raw_symbols]
    except ValueError:
        raise ValueError("features must contain valid ticker symbols") from None
    features = features.with_columns(pl.Series("symbol", symbols, dtype=pl.String))
    if features.select(pl.struct("session", "symbol").is_duplicated().any()).item():
        raise ValueError("features must have unique session/symbol pairs")
    sessions = features.get_column("session").to_list()
    if any(not isinstance(session, date) or isinstance(session, datetime) for session in sessions):
        raise ValueError("features must use XNYS session dates")
    unique_sessions = set(sessions)
    if not unique_sessions <= set(xnys_sessions(min(unique_sessions), max(unique_sessions))):
        raise ValueError("features must use XNYS session dates")
    ordered = features.select("session", "symbol", *FEATURE_COLUMNS).sort("session", "symbol")
    predictions = model.predict(ordered.select(FEATURE_COLUMNS))
    if not all(isfinite(float(value)) and float(value) >= -1 for value in predictions):
        raise ValueError("model produced an invalid absolute-return forecast")
    return pl.DataFrame(
        {
            "session": ordered["session"],
            "symbol": ordered["symbol"],
            "expected_absolute_return_5d": predictions,
        },
        schema={
            "session": pl.Date,
            "symbol": pl.String,
            "expected_absolute_return_5d": pl.Float64,
        },
    )
