"""Causal daily features for point-in-time research."""

import json
from datetime import date, datetime, timezone
from math import fsum, isfinite, sqrt
from statistics import fmean
from typing import Iterable, Mapping

import polars as pl

from .calendar import xnys_sessions
from .data_quality import verify_complete_daily_interval
from .market_data import DailyOHLCV, _symbol
from .storage import _bar_content_sha256, _tombstone_content_sha256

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
    *,
    observation_history: Iterable[Mapping[str, object]] | None = None,
    signal_cutoffs: Mapping[date, datetime] | None = None,
    legacy_availability_status: str = "reconstructed",
    legacy_availability_basis: str = "legacy_current_snapshot",
    eligibility_availability_status: str = "reconstructed_snapshot",
    eligibility_availability_basis: str = "current_manifest_snapshot_unverified",
) -> pl.DataFrame:
    """Build causal features; optionally reconstruct each row from captured revisions.

    History entries contain ``symbol``, ``session``, UTC ``received_at``,
    ``content_sha256``, ``bar`` (a full DailyOHLCV), and optional ``tombstone``.
    Receipt lineage is emitted as metadata and is never part of FEATURE_COLUMNS.
    """
    current_bars = tuple(bars)
    history_rows = None if observation_history is None else tuple(observation_history)
    if history_rows is not None:
        if signal_cutoffs is None:
            raise ValueError("signal cutoffs are required with observation history")
        frame = _build_features_from_observations(
            current_bars, eligible_symbols_by_session, market_symbol, history_rows, signal_cutoffs
        )
    else:
        if signal_cutoffs is not None:
            raise ValueError("signal cutoffs require observation history")
        if legacy_availability_status not in {"reconstructed", "synthetic"}:
            raise ValueError("legacy availability status must be reconstructed or synthetic")
        if not isinstance(legacy_availability_basis, str) or not legacy_availability_basis:
            raise ValueError("legacy availability basis is required")
        frame = _build_snapshot_features(
            current_bars, eligible_symbols_by_session, market_symbol
        ).with_columns(
            pl.lit(legacy_availability_status).alias("availability_status"),
            pl.lit(legacy_availability_basis).alias("availability_basis"),
            pl.lit(None, dtype=pl.String).alias("receipt_lineage_json"),
        )
    if eligibility_availability_status not in {"reconstructed_snapshot", "synthetic"}:
        raise ValueError("eligibility availability status is invalid")
    if not isinstance(eligibility_availability_basis, str) or not eligibility_availability_basis:
        raise ValueError("eligibility availability basis is required")
    return frame.with_columns(
        pl.lit(eligibility_availability_status).alias("eligibility_availability_status"),
        pl.lit(eligibility_availability_basis).alias("eligibility_availability_basis"),
    )


def _build_snapshot_features(
    bars: Iterable[DailyOHLCV],
    eligible_symbols_by_session: Mapping[date, Iterable[str]],
    market_symbol: str,
) -> pl.DataFrame:
    """Existing close-of-session calculations for explicitly labeled legacy inputs."""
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


def _build_features_from_observations(bars, eligibility, market_symbol, history, cutoffs):
    """Select immutable captured revisions independently at every signal cutoff."""
    if not history:
        raise ValueError("observation history is empty")
    bar_sessions = {bar.session for bar in bars}
    if not cutoffs or any(session not in bar_sessions for session in cutoffs):
        raise ValueError("signal cutoffs must identify supplied bar sessions")
    sessions = sorted(cutoffs)
    by_key: dict[tuple[str, date], list[tuple[datetime, str, DailyOHLCV | None]]] = {}
    for row in history:
        if not isinstance(row, Mapping):
            raise ValueError("observation history row is invalid")
        try:
            symbol = _symbol(row["symbol"])
            session = row["session"]
            received = row["received_at"]
            digest = row["content_sha256"]
            tombstone = row.get("tombstone", False)
            bar = row.get("bar")
        except (KeyError, TypeError) as exc:
            raise ValueError("observation history row is incomplete") from exc
        if not isinstance(session, date) or isinstance(session, datetime):
            raise ValueError("observation session must be a date")
        if (
            not isinstance(received, datetime)
            or received.tzinfo is None
            or received.utcoffset() is None
        ):
            raise ValueError("observation received_at must be timezone-aware")
        received = received.astimezone(timezone.utc)
        if type(tombstone) is not bool or not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("observation identity or tombstone is invalid")
        if tombstone:
            if bar is not None:
                raise ValueError("tombstones cannot contain a bar")
            if _tombstone_content_sha256(symbol, session, received) != digest:
                raise ValueError("tombstone content identity is invalid")
        elif not isinstance(bar, DailyOHLCV) or bar.symbol != symbol or bar.session != session:
            raise ValueError("observation must contain the full matching DailyOHLCV bar")
        elif bar.retrieved_at is None or bar.retrieved_at.astimezone(timezone.utc) != received:
            raise ValueError("bar retrieved_at must match the captured received_at")
        elif _bar_content_sha256(bar) != digest:
            raise ValueError("observation content identity does not match its full bar")
        key = (symbol, session)
        candidates = by_key.setdefault(key, [])
        if any(
            timestamp == received and existing_digest != digest
            for timestamp, existing_digest, _ in candidates
        ):
            raise ValueError("ambiguous equal-time observations have different content")
        candidates.append((received, digest, None if tombstone else bar))
    for candidates in by_key.values():
        candidates.sort(key=lambda item: (item[0], item[1]))

    outputs = []
    for signal_session in sessions:
        cutoff = cutoffs.get(signal_session)
        if not isinstance(cutoff, datetime) or cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("every signal session requires an aware cutoff")
        cutoff = cutoff.astimezone(timezone.utc)
        for current in bars:
            if current.session > signal_session:
                continue
            if not any(
                timestamp <= cutoff
                for timestamp, _, _ in by_key.get((current.symbol, current.session), ())
            ):
                raise ValueError(
                    f"missing captured history for {current.symbol} {current.session} "
                    f"by signal cutoff {signal_session}"
                )
        selected = []
        lineage = []
        # A feature at t may only see observations of bars dated <= t and received by cutoff(t).
        for (symbol, bar_session), candidates in by_key.items():
            if bar_session > signal_session:
                continue
            visible = [item for item in candidates if item[0] <= cutoff]
            if not visible:
                continue
            latest_time = visible[-1][0]
            equal_time = [item for item in visible if item[0] == latest_time]
            digests = {item[1] for item in equal_time}
            if len(digests) > 1:
                raise ValueError("ambiguous equal-time observations have different content")
            chosen = equal_time[-1]
            lineage.append(
                {
                    "symbol": symbol,
                    "session": bar_session.isoformat(),
                    "received_at": chosen[0].isoformat(),
                    "content_sha256": chosen[1],
                    "tombstone": chosen[2] is None,
                }
            )
            if chosen[2] is not None:
                selected.append(chosen[2])
        if not selected:
            raise ValueError(
                f"observation history has no captured bars by signal cutoff {signal_session}"
            )
        visible_eligibility = {
            day: symbols for day, symbols in eligibility.items() if day <= signal_session
        }
        frame = _build_snapshot_features(selected, visible_eligibility, market_symbol)
        frame = frame.filter(pl.col("session") == signal_session)
        if frame.is_empty():
            # Warmup dates can have valid captured bars but no ready features yet.
            continue
        lineage.sort(key=lambda item: (item["symbol"], item["session"]))
        line = json.dumps(lineage, sort_keys=True, separators=(",", ":"))
        outputs.append(
            frame.with_columns(
                pl.lit("observed").alias("availability_status"),
                pl.lit("captured_receipt_as_of_signal_cutoff").alias("availability_basis"),
                pl.lit(line).alias("receipt_lineage_json"),
            )
        )
    if not outputs:
        return pl.DataFrame(
            schema={
                **_OUTPUT_SCHEMA,
                "availability_status": pl.String,
                "availability_basis": pl.String,
                "receipt_lineage_json": pl.String,
            }
        )
    return pl.concat(outputs).sort(["session", "symbol"])
