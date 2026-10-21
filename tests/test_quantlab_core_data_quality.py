from dataclasses import replace
from datetime import date, datetime

import pytest
from quantlab_core import (
    DailyOHLCV,
    check_daily_data_quality,
    verify_complete_daily_interval,
)


def bar(day: date, symbol: str = "SPY") -> DailyOHLCV:
    return DailyOHLCV(symbol, day, 100, 102, 99, 101, 10)


def test_reports_issues_in_chronological_order() -> None:
    jan2, jan3, jan4, jan5 = (date(2024, 1, day) for day in range(2, 6))
    report = check_daily_data_quality(
        [bar(jan5), bar(jan3), bar(jan3), bar(jan2), bar(jan4)],
        [jan5, jan4, jan3],
    )

    assert report.missing_sessions == ()
    assert report.duplicate_sessions == (jan3,)
    assert report.unexpected_sessions == (jan2,)
    assert not report.is_valid


def test_reports_missing_sessions_and_accepts_empty_inputs() -> None:
    jan2, jan3 = date(2024, 1, 2), date(2024, 1, 3)
    assert check_daily_data_quality([bar(jan3)], [jan3, jan2]).missing_sessions == (jan2,)
    empty = check_daily_data_quality([], [])
    assert empty.is_valid


@pytest.mark.parametrize(
    "bars,expected",
    [
        ([], [datetime(2024, 1, 2)]),
        ([], [date(2024, 1, 2), date(2024, 1, 2)]),
        ([object()], []),
        ([bar(date(2024, 1, 2)), bar(date(2024, 1, 3), "QQQ")], []),
    ],
)
def test_rejects_invalid_inputs(bars: list, expected: list) -> None:
    with pytest.raises(ValueError):
        check_daily_data_quality(bars, expected)


def test_verifies_one_exact_verified_xnys_interval():
    sessions = [date(2024, 1, day) for day in (2, 3, 4)]
    evidence = verify_complete_daily_interval(
        [replace(bar(day), corporate_actions_status="verified") for day in sessions], sessions
    )
    assert (
        evidence.symbol,
        evidence.start_session,
        evidence.end_session,
        evidence.session_count,
    ) == ("SPY", sessions[0], sessions[-1], 3)


@pytest.mark.parametrize(
    "bars,expected",
    [
        (
            [bar(date(2024, 1, 2)), bar(date(2024, 1, 4))],
            [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)],
        ),
        (
            [bar(date(2024, 1, 2)), bar(date(2024, 1, 2)), bar(date(2024, 1, 3))],
            [date(2024, 1, 2), date(2024, 1, 3)],
        ),
        (
            [bar(date(2024, 1, 2)), bar(date(2024, 1, 3)), bar(date(2024, 1, 4))],
            [date(2024, 1, 2), date(2024, 1, 3)],
        ),
        (
            [bar(date(2024, 1, 2)), bar(date(2024, 1, 3), "QQQ")],
            [date(2024, 1, 2), date(2024, 1, 3)],
        ),
    ],
)
def test_rejects_missing_duplicate_extra_or_mixed_symbol_rows(bars, expected):
    with pytest.raises(ValueError):
        verify_complete_daily_interval(bars, expected)


@pytest.mark.parametrize(
    "expected",
    [
        [date(2024, 1, 3), date(2024, 1, 2)],
        [date(2024, 1, 2), date(2024, 1, 4)],
        [datetime(2024, 1, 2)],
    ],
)
def test_rejects_malformed_or_noncontiguous_expected_interval(expected):
    with pytest.raises(ValueError, match="contiguous XNYS"):
        verify_complete_daily_interval([], expected)


def test_requires_verified_corporate_actions():
    session = date(2024, 1, 2)
    with pytest.raises(ValueError, match="must be verified"):
        verify_complete_daily_interval(
            [replace(bar(session), corporate_actions_status="snapshot")], [session]
        )
