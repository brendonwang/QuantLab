"""Caller-directed quality checks for daily market data."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable

from .market_data import DailyOHLCV


@dataclass(frozen=True)
class DailyDataQualityReport:
    missing_sessions: tuple[date, ...]
    duplicate_sessions: tuple[date, ...]
    unexpected_sessions: tuple[date, ...]

    @property
    def is_valid(self) -> bool:
        return not (self.missing_sessions or self.duplicate_sessions or self.unexpected_sessions)


def check_daily_data_quality(
    bars: Iterable[DailyOHLCV], expected_sessions: Iterable[date]
) -> DailyDataQualityReport:
    """Compare one symbol's daily bars with caller-supplied trading sessions."""
    expected = tuple(expected_sessions)
    if any(not isinstance(session, date) or isinstance(session, datetime) for session in expected):
        raise ValueError("expected sessions must be dates")
    if len(set(expected)) != len(expected):
        raise ValueError("expected sessions must be unique")

    rows = tuple(bars)
    if any(not isinstance(bar, DailyOHLCV) for bar in rows):
        raise ValueError("bars must contain only DailyOHLCV rows")
    if len({bar.symbol for bar in rows}) > 1:
        raise ValueError("bars must contain one symbol")

    counts: dict[date, int] = {}
    for bar in rows:
        counts[bar.session] = counts.get(bar.session, 0) + 1
    expected_set = set(expected)
    observed_set = set(counts)
    return DailyDataQualityReport(
        tuple(sorted(expected_set - observed_set)),
        tuple(sorted(session for session, count in counts.items() if count > 1)),
        tuple(sorted(observed_set - expected_set)),
    )
