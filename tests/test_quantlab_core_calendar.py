import unittest
from datetime import date, datetime, timezone

import pandas as pd
from quantlab_core import (
    is_xnys_session,
    next_xnys_session,
    previous_xnys_session,
    xnys_sessions,
)


class XNYSCalendarTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
