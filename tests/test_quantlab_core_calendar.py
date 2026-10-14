import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import pandas as pd
import quantlab_core.calendar as calendar
from quantlab_core import (
    is_xnys_session,
    next_xnys_session,
    previous_xnys_session,
    xnys_sessions,
)


class XNYSCalendarTests(unittest.TestCase):
    def setUp(self):
        calendar._is_xnys_session.cache_clear()
        calendar._year_calendar.cache_clear()

    def test_inclusive_sessions_skip_weekends_and_holidays(self):
        self.assertEqual(
            xnys_sessions(date(2024, 11, 28), date(2024, 12, 2)),
            (date(2024, 11, 29), date(2024, 12, 2)),
        )

    def test_membership_and_strict_neighbors(self):
        session = date(2024, 1, 2)
        self.assertTrue(is_xnys_session(session))
        self.assertFalse(is_xnys_session(date(2024, 1, 1)))
        self.assertEqual(next_xnys_session(session), date(2024, 1, 3))
        self.assertEqual(previous_xnys_session(session), date(2023, 12, 29))

    def test_aware_datetimes_use_new_york_calendar_date(self):
        instant = datetime(2024, 1, 3, 2, tzinfo=timezone.utc)  # Jan 2 in New York
        self.assertTrue(is_xnys_session(instant))
        self.assertEqual(
            xnys_sessions(pd.Timestamp(instant), pd.Timestamp(instant)), (date(2024, 1, 2),)
        )

    def test_rejects_reversed_range(self):
        with self.assertRaises(ValueError):
            xnys_sessions(date(2024, 1, 3), date(2024, 1, 2))

    def test_explicit_calendar_bounds_cover_before_default_window(self):
        self.assertTrue(is_xnys_session(date(1990, 1, 2)))
        self.assertEqual(next_xnys_session(date(1990, 1, 2)), date(1990, 1, 3))

    def test_historical_ad_hoc_closure(self):
        self.assertFalse(is_xnys_session(date(2001, 9, 11)))
        self.assertEqual(next_xnys_session(date(2001, 9, 10)), date(2001, 9, 17))
        self.assertEqual(previous_xnys_session(date(2001, 9, 17)), date(2001, 9, 10))

    def test_lookup_reuses_calendar_for_one_year(self):
        original_calendar = calendar._calendar
        with patch("quantlab_core.calendar._calendar", wraps=original_calendar) as mocked_calendar:
            self.assertTrue(is_xnys_session(date(2024, 4, 1)))
            self.assertEqual(next_xnys_session(date(2024, 4, 1)), date(2024, 4, 2))
            self.assertEqual(previous_xnys_session(date(2024, 4, 2)), date(2024, 4, 1))

        self.assertEqual(mocked_calendar.call_count, 1)

    def test_lookup_year_boundaries_keep_strict_neighbors(self):
        original_calendar = calendar._calendar
        with patch("quantlab_core.calendar._calendar", wraps=original_calendar) as mocked_calendar:
            self.assertEqual(next_xnys_session(date(2023, 12, 29)), date(2024, 1, 2))
            self.assertEqual(next_xnys_session(date(2023, 12, 30)), date(2024, 1, 2))
            self.assertEqual(previous_xnys_session(date(2024, 1, 2)), date(2023, 12, 29))
            self.assertEqual(previous_xnys_session(date(2024, 1, 1)), date(2023, 12, 29))

        self.assertEqual(mocked_calendar.call_count, 2)


if __name__ == "__main__":
    unittest.main()
