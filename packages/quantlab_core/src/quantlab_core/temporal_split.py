"""Chronological splits that keep forward-return label windows disjoint."""

from dataclasses import dataclass
from datetime import date
from numbers import Real

import polars as pl

from .calendar import xnys_sessions
from .labels import LABEL_END_OFFSET_SESSIONS

LABEL_PURGE_SESSIONS = 6
MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE = LABEL_END_OFFSET_SESSIONS + LABEL_PURGE_SESSIONS
MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE = LABEL_END_OFFSET_SESSIONS + 1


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


@dataclass(frozen=True)
class WalkForwardFold:
    """One expanding-window training partition and its later validation block."""

    train: pl.DataFrame
    validation: pl.DataFrame
    train_sessions: tuple[date, ...]
    validation_sessions: tuple[date, ...]
    purged_train_sessions: tuple[date, ...]


@dataclass(frozen=True)
class WalkForwardValidation:
    """Five chronological folds and holdout dates used only as the final boundary."""

    folds: tuple[WalkForwardFold, ...]
    holdout_sessions: tuple[date, ...]


def purged_temporal_split(
    frame: pl.DataFrame,
    train_fraction: float = 0.70,
    validation_fraction: float = 0.15,
    session_column: str = "session",
) -> PurgedTemporalSplit:
    """Split labeled rows by date without overlapping forward-return labels.

    Fractions define the unpurged train and validation date ranges; test receives
    the remainder. Training label endpoints stay six XNYS sessions before
    validation, and validation labels finish before test. All rows on a retained
    session stay in the same partition.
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
        session
        for session in train_dates
        if validation_start is not None
        and validation_start - calendar_index[session]
        >= MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE
    )
    kept_validation = tuple(
        session
        for session in validation_dates
        if test_start is not None
        and test_start - calendar_index[session]
        >= MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE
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


def purged_walk_forward_splits(
    frame: pl.DataFrame,
    session_column: str = "session",
    *,
    holdout_sessions: tuple[date, ...] | None = None,
) -> WalkForwardValidation:
    """Build five expanding folds before either an explicit or trailing holdout.

    Without explicit holdout dates, the final 15% of input sessions are held out.
    When the dataset already has a separately declared holdout, pass its XNYS
    sessions so all input rows are treated as development candidates. Each
    validation block uses 10% of the safe pre-holdout dates. Training rows are
    purged until their label ends six XNYS sessions before validation. Development
    signals whose labels could touch the holdout are withheld, and holdout rows are
    never returned to callers.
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

    sessions = tuple(sorted(frame[session_column].unique().to_list()))
    if not sessions:
        raise ValueError("not enough sessions for walk-forward validation")
    if holdout_sessions is None:
        development_end = int(len(sessions) * 0.85)
        development_sessions = sessions[:development_end]
        final_holdout_sessions = sessions[development_end:]
    else:
        if not isinstance(holdout_sessions, tuple) or not holdout_sessions:
            raise ValueError("holdout_sessions must be a nonempty tuple of XNYS dates")
        if any(type(session) is not date for session in holdout_sessions):
            raise TypeError("holdout_sessions must contain dates, not datetimes")
        if tuple(sorted(set(holdout_sessions))) != holdout_sessions:
            raise ValueError("holdout_sessions must be unique and ordered")
        if sessions[-1] >= holdout_sessions[0]:
            raise ValueError("development sessions must precede the explicit holdout")
        development_sessions = sessions
        final_holdout_sessions = holdout_sessions
    if not final_holdout_sessions:
        raise ValueError("not enough sessions for five purged folds and a final holdout")

    calendar_sessions = xnys_sessions(sessions[0], final_holdout_sessions[-1])
    calendar_index = {session: index for index, session in enumerate(calendar_sessions)}
    if any(session not in calendar_index for session in (*sessions, *final_holdout_sessions)):
        raise ValueError("development and holdout sessions must contain only XNYS dates")
    safe_development_sessions = tuple(
        session
        for session in development_sessions
        if calendar_index[final_holdout_sessions[0]] - calendar_index[session]
        >= MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE
    )
    validation_size = max(1, len(safe_development_sessions) // 10)
    first_validation = len(safe_development_sessions) - 5 * validation_size
    if first_validation <= 0:
        raise ValueError("not enough sessions for five purged folds and a final holdout")

    def rows_on(dates: tuple[date, ...]) -> pl.DataFrame:
        return frame.filter(pl.col(session_column).is_in(dates)).sort(
            session_column, maintain_order=True
        )

    folds = []
    for fold_index in range(5):
        start = first_validation + fold_index * validation_size
        validation_sessions = safe_development_sessions[start : start + validation_size]
        candidate_train = safe_development_sessions[:start]
        validation_start = calendar_index[validation_sessions[0]]
        train_sessions = tuple(
            session
            for session in candidate_train
            if validation_start - calendar_index[session]
            >= MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE
        )
        if not train_sessions:
            raise ValueError("not enough sessions after purging walk-forward labels")
        retained_train = set(train_sessions)
        purged_train_sessions = tuple(
            session for session in candidate_train if session not in retained_train
        )
        folds.append(
            WalkForwardFold(
                train=rows_on(train_sessions),
                validation=rows_on(validation_sessions),
                train_sessions=train_sessions,
                validation_sessions=validation_sessions,
                purged_train_sessions=purged_train_sessions,
            )
        )
    return WalkForwardValidation(tuple(folds), final_holdout_sessions)
