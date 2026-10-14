"""XNYS trading-session dates backed by exchange_calendars."""

from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

_NEW_YORK = ZoneInfo("America/New_York")
_PADDING = timedelta(days=7)


def _session_label(value: date | datetime) -> pd.Timestamp:
    if not isinstance(value, date):
        raise TypeError("session value must be a date or datetime")
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(_NEW_YORK).date()
    return pd.Timestamp(value.date() if isinstance(value, datetime) else value)


def _calendar(start: pd.Timestamp, end: pd.Timestamp):
    # shortcut: seven days covers known XNYS closures; extend if a future shutdown lasts longer.
    return xcals.get_calendar("XNYS", start=start - _PADDING, end=end + _PADDING)


@lru_cache(maxsize=256)
def _year_calendar(year: int):
    return _calendar(
        pd.Timestamp(year=year, month=1, day=1),
        pd.Timestamp(year=year, month=12, day=31),
    )


def xnys_sessions(start: date | datetime, end: date | datetime) -> tuple[date, ...]:
    """Return XNYS session dates in the inclusive New York calendar-date range."""
    first, last = _session_label(start), _session_label(end)
    if first > last:
        raise ValueError("start must be on or before end")
    return tuple(
        session.date() for session in _calendar(first, last).sessions_in_range(first, last)
    )


@lru_cache(maxsize=8192)
def _is_xnys_session(label: pd.Timestamp) -> bool:
    return bool(_year_calendar(label.year).is_session(label))


def is_xnys_session(value: date | datetime) -> bool:
    """Return whether the New York calendar date has an XNYS session."""
    return _is_xnys_session(_session_label(value))


def next_xnys_session(value: date | datetime) -> date:
    """Return the first XNYS session strictly after the given date/time."""
    label = _session_label(value)
    sessions = _year_calendar(label.year).sessions
    position = sessions.searchsorted(label, side="right")
    if position == len(sessions):
        raise ValueError("no later XNYS session in calendar range")
    return sessions[position].date()


def previous_xnys_session(value: date | datetime) -> date:
    """Return the last XNYS session strictly before the given date/time."""
    label = _session_label(value)
    sessions = _year_calendar(label.year).sessions
    position = sessions.searchsorted(label, side="left") - 1
    if position < 0:
        raise ValueError("no earlier XNYS session in calendar range")
    return sessions[position].date()
