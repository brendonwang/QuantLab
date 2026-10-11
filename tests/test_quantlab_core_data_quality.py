from datetime import date, datetime

import pytest
from quantlab_core import DailyOHLCV, check_daily_data_quality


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
