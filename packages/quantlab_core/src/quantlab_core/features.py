"""Causal daily features for point-in-time research."""

from datetime import date
from math import fsum, isfinite, sqrt
from statistics import fmean
from typing import Iterable, Mapping

import polars as pl

from .calendar import xnys_sessions
from .data_quality import verify_complete_daily_interval
from .market_data import DailyOHLCV, _symbol

_RANKS = (
    ("momentum_5", "momentum_5_percentile_rank"),
    ("momentum_20", "momentum_20_percentile_rank"),
    ("momentum_60", "momentum_60_percentile_rank"),
)
_READY_FEATURES = (
    "momentum_5",
    "momentum_20",
    "momentum_60",
    "short_term_reversal",
    "volatility_20",
    "atr_14",
    "moving_average_distance_20",
    "relative_volume_20",
    "dollar_volume",
    "market_relative_strength_20",
    "spy_momentum_20",
    "spy_momentum_60",
    "spy_ma_200_distance",
)
FEATURE_COLUMNS = (*_READY_FEATURES, *(target for _, target in _RANKS))
_OUTPUT_SCHEMA = {
    "session": pl.Date,
    "symbol": pl.String,
    **{name: pl.Float64 for name in FEATURE_COLUMNS},
}


def _sample_stdev(values: list[float]) -> float:
    average = fmean(values)
    return sqrt(fsum((value - average) ** 2 for value in values) / (len(values) - 1))


def build_point_in_time_features(
    bars: Iterable[DailyOHLCV],
    eligible_symbols_by_session: Mapping[date, Iterable[str]],
    market_symbol: str = "SPY",
) -> pl.DataFrame:
    """Build close-of-session features from supplied bars and historical eligibility."""
    market_symbol = _symbol(market_symbol)
    by_symbol: dict[str, dict[date, DailyOHLCV]] = {}
    for bar in bars:
        if not isinstance(bar, DailyOHLCV):
            raise TypeError("bars must contain DailyOHLCV records")
        history = by_symbol.setdefault(bar.symbol, {})
        if bar.session in history:
            raise ValueError("duplicate symbol/session bars")
        history[bar.session] = bar
    if market_symbol not in by_symbol:
        raise ValueError("market symbol history is required")
    all_sessions = sorted({session for history in by_symbol.values() for session in history})
    all_sessions_set = set(all_sessions)
    calendar_sessions = xnys_sessions(all_sessions[0], all_sessions[-1])
    calendar_positions = {session: index for index, session in enumerate(calendar_sessions)}
    if any(session not in calendar_positions for session in all_sessions):
        raise ValueError("bars must use XNYS sessions")
    for symbol, history in by_symbol.items():
        sessions = sorted(history)
        first, last = calendar_positions[sessions[0]], calendar_positions[sessions[-1]]
        if tuple(sessions) != calendar_sessions[first : last + 1]:
            raise ValueError(f"gapped {symbol} history")
        adjusted_flags = [history[s].adjusted_close is not None for s in sessions]
        if any(adjusted_flags) and not all(adjusted_flags):
            raise ValueError(f"partial adjusted OHLC history for {symbol}")
        adjusted_volume = [history[s].adjusted_volume is not None for s in sessions]
        if any(adjusted_volume) and not all(adjusted_volume):
            raise ValueError(f"partial adjusted volume history for {symbol}")
        if not all(adjusted_flags) and any(
            history[s].corporate_actions_status != "verified" for s in sessions
        ):
            raise ValueError(f"raw prices require verified corporate actions for {symbol}")
        if not all(adjusted_volume) and any(
            history[s].corporate_actions_status != "verified" for s in sessions
        ):
            raise ValueError(f"raw volume requires verified corporate actions for {symbol}")
        if not all(adjusted_flags) or not all(adjusted_volume):
            expected = calendar_sessions[first : last + 1]
            verify_complete_daily_interval((history[s] for s in expected), expected)
        if not all(adjusted_flags) and any(history[s].dividend_cash for s in sessions):
            raise ValueError(f"raw-only dividend history for {symbol}")
        if not all(adjusted_flags) and any(history[s].split_factor != 1 for s in sessions):
            raise ValueError(f"raw-only split history for {symbol}")
        if not all(adjusted_volume) and any(history[s].split_factor != 1 for s in sessions):
            raise ValueError(f"raw-only volume crosses split for {symbol}")

    membership: dict[date, set[str]] = {}
    for session, symbols in eligible_symbols_by_session.items():
        if session not in calendar_positions or session not in all_sessions_set:
            raise ValueError("eligibility sessions must match supplied XNYS sessions")
        membership[session] = {_symbol(symbol) for symbol in symbols}
    if any(session not in membership for session in all_sessions):
        raise ValueError("missing eligibility session")
    if any(session not in by_symbol[market_symbol] for session in all_sessions):
        raise ValueError("absent SPY history for a supplied session")
    for session, symbols in membership.items():
        if any(symbol not in by_symbol or session not in by_symbol[symbol] for symbol in symbols):
            raise ValueError("eligible symbol missing same-session bar")

    features_by_session: dict[date, dict[str, dict[str, float]]] = {
        session: {} for session in all_sessions
    }
    for symbol, history in by_symbol.items():
        sessions = sorted(history)
        close = [history[s].adjusted_close or history[s].close for s in sessions]
        high = [history[s].adjusted_high or history[s].high for s in sessions]
        low = [history[s].adjusted_low or history[s].low for s in sessions]
        volume = [
            history[s].adjusted_volume
            if history[s].adjusted_volume is not None
            else history[s].volume
            for s in sessions
        ]
        daily_returns = [float("nan")] + [close[i] / close[i - 1] - 1 for i in range(1, len(close))]
        true_ranges = [high[0] - low[0]] + [
            max(
                high[i] - low[i],
                abs(high[i] - close[i - 1]),
                abs(low[i] - close[i - 1]),
            )
            for i in range(1, len(close))
        ]
        for i, session in enumerate(sessions):
            vals: dict[str, float] = {
                "dollar_volume": history[session].close * history[session].volume
            }
            for n in (5, 20, 60):
                vals[f"momentum_{n}"] = close[i] / close[i - n] - 1 if i >= n else float("nan")
            vals["short_term_reversal"] = -daily_returns[i]
            vals["volatility_20"] = (
                _sample_stdev(daily_returns[i - 19 : i + 1]) * sqrt(252)
                if i >= 20
                else float("nan")
            )
            vals["atr_14"] = (
                fmean(true_ranges[i - 13 : i + 1]) / close[i] if i >= 13 else float("nan")
            )
            vals["moving_average_distance_20"] = (
                close[i] / fmean(close[i - 19 : i + 1]) - 1 if i >= 19 else float("nan")
            )
            prior_volume = fmean(volume[i - 20 : i]) if i >= 20 else 0
            vals["relative_volume_20"] = volume[i] / prior_volume if prior_volume else float("nan")
            vals["market_relative_strength_20"] = float("nan")
            features_by_session[session][symbol] = vals

    spy_history = by_symbol[market_symbol]
    spy_sessions = sorted(spy_history)
    spy_closes = [spy_history[s].adjusted_close or spy_history[s].close for s in spy_sessions]
    spy_ma_200 = [float("nan")] * len(spy_closes)
    rolling_sum = 0.0
    for index, close in enumerate(spy_closes):
        rolling_sum += close
        if index >= 200:
            rolling_sum -= spy_closes[index - 200]
        if index >= 199:
            spy_ma_200[index] = close / (rolling_sum / 200) - 1
    spy_index = {session: index for index, session in enumerate(spy_sessions)}

    ready_by_session: dict[date, list[str]] = {}
    for session in all_sessions:
        session_features = features_by_session[session]
        spy_values = session_features[market_symbol]
        spy_values["spy_momentum_20"] = spy_values["momentum_20"]
        spy_values["spy_momentum_60"] = spy_values["momentum_60"]
        spy_values["spy_ma_200_distance"] = spy_ma_200[spy_index[session]]
        for symbol, values in session_features.items():
            values["market_relative_strength_20"] = (
                values["momentum_20"] - spy_values["momentum_20"]
            )
            values["spy_momentum_20"] = spy_values["spy_momentum_20"]
            values["spy_momentum_60"] = spy_values["spy_momentum_60"]
            values["spy_ma_200_distance"] = spy_values["spy_ma_200_distance"]
        ready = [
            symbol
            for symbol in membership[session]
            if symbol in session_features
            and all(
                isfinite(session_features[symbol].get(name, float("nan")))
                for name in _READY_FEATURES
            )
        ]
        ready_by_session[session] = ready
        for source, target in _RANKS:
            ranked = [(symbol, session_features[symbol][source]) for symbol in ready]
            ranked.sort(key=lambda item: item[1])
            count = len(ranked)
            start = 0
            while start < count:
                end = start + 1
                while end < count and ranked[end][1] == ranked[start][1]:
                    end += 1
                percentile = ((start + 1 + end) / 2) / count
                for symbol, _ in ranked[start:end]:
                    session_features[symbol][target] = percentile
                start = end

    output = []
    for session, ready in ready_by_session.items():
        for symbol in ready:
            values = features_by_session[session][symbol]
            output.append({"session": session, "symbol": symbol, **values})
    return pl.DataFrame(output, schema=_OUTPUT_SCHEMA).sort(["session", "symbol"])
