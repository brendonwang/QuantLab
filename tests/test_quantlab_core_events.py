import unittest
from datetime import date

import polars as pl
from quantlab_core import (
    RebalanceEvent,
    SymbolSignal,
    build_rebalance_events,
    next_xnys_session,
    weekly_rebalance_sessions,
)


def predictions(rows):
    return pl.DataFrame(
        rows,
        schema={
            "session": pl.Date,
            "symbol": pl.String,
            "expected_absolute_return_5d": pl.Float64,
            "expected_benchmark_return_5d": pl.Float64,
            "expected_excess_return_5d": pl.Float64,
        },
        orient="row",
    )


class RebalanceEventsTests(unittest.TestCase):
    def test_holiday_week_uses_final_session_and_next_xnys_execution(self):
        scheduled = weekly_rebalance_sessions(date(2024, 3, 25), date(2024, 3, 29))

        self.assertEqual(scheduled, (date(2024, 3, 28),))
        self.assertEqual(next_xnys_session(scheduled[0]), date(2024, 4, 1))

    def test_iso_year_boundary_and_non_session_prediction(self):
        self.assertEqual(
            weekly_rebalance_sessions(date(2020, 12, 28), date(2021, 1, 1)),
            (date(2020, 12, 31),),
        )
        frame = predictions([(date(2024, 3, 29), "AAA", 0.1, 0.0, 0.1)])

        with self.assertRaisesRegex(ValueError, "must be XNYS sessions"):
            build_rebalance_events(frame, date(2024, 3, 25), date(2024, 3, 29))

    def test_absolute_forecast_gates_and_preserves_benchmark_and_excess(self):
        frame = predictions(
            [
                (date(2024, 3, 28), "AAA", 0.03, 0.04, -0.01),
                (date(2024, 3, 28), "BBB", -0.01, -0.05, 0.04),
                (date(2024, 3, 27), "CCC", 0.10, 0.0, 0.10),
            ]
        )

        (event,) = build_rebalance_events(frame, date(2024, 3, 25), date(2024, 3, 29))

        self.assertIsInstance(event, RebalanceEvent)
        self.assertEqual(event.execution_session, date(2024, 4, 1))
        self.assertEqual(event.signals, (SymbolSignal("AAA", 0.03, 0.04, -0.01),))
        self.assertEqual(event.weights, {"AAA": 0.2})
        self.assertAlmostEqual(event.cash_weight, 0.8)

    def test_missing_or_unqualified_predictions_emit_cash_event(self):
        frame = predictions(
            [(date(2024, 3, 28), "AAA", 0.0, 0.0, 0.0)]
        )

        (event,) = build_rebalance_events(frame, date(2024, 3, 25), date(2024, 3, 29))

        self.assertEqual(event.signals, ())
        self.assertEqual(event.weights, {})
        self.assertEqual(event.cash_weight, 1.0)
        (empty_event,) = build_rebalance_events(
            predictions([]), date(2024, 3, 25), date(2024, 3, 29)
        )
        self.assertEqual(empty_event.cash_weight, 1.0)

    def test_rejects_invalid_schema_duplicate_keys_values_and_excess(self):
        with self.assertRaisesRegex(ValueError, "missing required"):
            build_rebalance_events(
                pl.DataFrame({"session": []}), date(2024, 3, 25), date(2024, 3, 29)
            )

        duplicate = predictions(
            [
                (date(2024, 3, 28), "aaa", 0.1, 0.0, 0.1),
                (date(2024, 3, 28), "AAA", 0.1, 0.0, 0.1),
            ]
        )
        with self.assertRaisesRegex(ValueError, "must be unique"):
            build_rebalance_events(
                duplicate, date(2024, 3, 25), date(2024, 3, 29)
            )

        for row, message in [
            (
                (date(2024, 3, 28), "AAA", float("inf"), 0.0, float("inf")),
                "must be finite",
            ),
            ((date(2024, 3, 28), "AAA", 0.1, 0.0, 0.0), "must equal"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(
                ValueError, message
            ):
                build_rebalance_events(
                    predictions([row]), date(2024, 3, 25), date(2024, 3, 29)
                )


if __name__ == "__main__":
    unittest.main()
