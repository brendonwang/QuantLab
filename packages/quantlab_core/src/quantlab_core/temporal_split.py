"""Chronological splits that keep forward-return label windows disjoint."""

from dataclasses import dataclass
from datetime import date
from numbers import Real

import polars as pl

from .calendar import xnys_sessions


@dataclass(frozen=True)
class PurgedTemporalSplit:
    """Rows and session boundaries for a leakage-safe chronological split."""

    train: pl.DataFrame
    validation: pl.DataFrame
    test: pl.DataFrame
    train_sessions: tuple[date, ...]
    validation_sessions: tuple[date, ...]
    test_sessions: tuple[date, ...]
    purged_train_sessions: tuple[date, ...]
    purged_validation_sessions: tuple[date, ...]


def purged_temporal_split(
    frame: pl.DataFrame,
    train_fraction: float = 0.70,
    validation_fraction: float = 0.15,
    session_column: str = "session",
) -> PurgedTemporalSplit:
    """Split labeled rows by date and purge five sessions before each boundary.

    Fractions define the unpurged train and validation date ranges; test receives
    the remainder. All rows on a retained session stay in the same partition.
    """
    if not isinstance(frame, pl.DataFrame):
        raise TypeError("frame must be a Polars DataFrame")
    if not isinstance(session_column, str) or not session_column:
        raise ValueError("session_column must be a nonempty string")
    if session_column not in frame.columns:
        raise ValueError(f"frame must contain {session_column!r}")
    if frame.schema[session_column] != pl.Date:
        raise TypeError("session column must use Polars Date values")
    if frame[session_column].null_count():
        raise ValueError("session column must not contain nulls")
    for name, fraction in (
        ("train_fraction", train_fraction),
        ("validation_fraction", validation_fraction),
    ):
        if isinstance(fraction, bool) or not isinstance(fraction, Real):
            raise TypeError(f"{name} must be a number")
        if not 0 < fraction < 1:
            raise ValueError(f"{name} must be between 0 and 1")
    if train_fraction + validation_fraction >= 1:
        raise ValueError("train and validation fractions must sum to less than 1")

    sessions = tuple(sorted(frame[session_column].unique().to_list()))
    if not sessions:
        raise ValueError("not enough sessions for nonempty partitions after five-session purges")
    calendar_sessions = xnys_sessions(sessions[0], sessions[-1])
    calendar_index = {session: index for index, session in enumerate(calendar_sessions)}
    if any(session not in calendar_index for session in sessions):
        raise ValueError("session column must contain only XNYS sessions")
    train_end = int(len(sessions) * train_fraction)
    validation_end = train_end + int(len(sessions) * validation_fraction)
    train_dates, validation_dates, test_dates = (
        sessions[:train_end],
        sessions[train_end:validation_end],
        sessions[validation_end:],
    )
    validation_start = calendar_index[validation_dates[0]] if validation_dates else None
    test_start = calendar_index[test_dates[0]] if test_dates else None
    kept_train = tuple(
        session for session in train_dates
        if validation_start is not None and validation_start - calendar_index[session] >= 6
    )
    kept_validation = tuple(
        session for session in validation_dates
        if test_start is not None and test_start - calendar_index[session] >= 6
    )
    if not kept_train or not kept_validation or not test_dates:
        raise ValueError("not enough sessions for nonempty partitions after five-session purges")

    def rows_on(dates: tuple[date, ...]) -> pl.DataFrame:
        return frame.filter(pl.col(session_column).is_in(dates)).sort(
            session_column, maintain_order=True
        )

    return PurgedTemporalSplit(
        train=rows_on(kept_train),
        validation=rows_on(kept_validation),
        test=rows_on(test_dates),
        train_sessions=kept_train,
        validation_sessions=kept_validation,
        test_sessions=test_dates,
        purged_train_sessions=tuple(
            session for session in train_dates if session not in kept_train
        ),
        purged_validation_sessions=tuple(
            session for session in validation_dates if session not in kept_validation
        ),
    )
