import unittest
from dataclasses import replace
from datetime import date
from unittest.mock import patch

import quantlab_core.calendar as calendar
from quantlab_core import (
    DailyOHLCV,
    PortfolioLedger,
    RebalanceEvent,
    TransactionCostModel,
    run_historical_backtest,
)


def bar(symbol, session, open_price=100, close=100, volume=100_000, split=1):
    return DailyOHLCV(
        symbol,
        session,
        open_price,
        max(open_price, close),
        min(open_price, close),
        close,
        volume,
        adjusted_open=1,
        adjusted_high=2,
        adjusted_low=0.5,
        adjusted_close=1,
        split_factor=split,
        corporate_actions_status="verified",
    )


def event(signal, targets):
    return RebalanceEvent(signal, date(2024, 4, 2), (), targets, 1 - sum(targets.values()))


class HistoricalBacktestTests(unittest.TestCase):
    def test_backtest_rejects_unverified_action_snapshot(self):
        with self.assertRaisesRegex(ValueError, "must be verified"):
            run_historical_backtest(
                [replace(bar("SPY", date(2024, 4, 1)), corporate_actions_status="snapshot")],
                [],
                1000,
                TransactionCostModel(0, 0),
            )

    def test_backtest_rejects_internal_per_symbol_session_gap(self):
        with self.assertRaisesRegex(ValueError, "exactly cover expected sessions"):
            run_historical_backtest(
                [bar("SPY", date(2024, 4, 1)), bar("SPY", date(2024, 4, 3))],
                [],
                1000,
                TransactionCostModel(0, 0),
            )

    def test_progress_callback_reports_xnys_sessions_without_changing_result(self):
        bars = [bar("SPY", date(2024, 4, 1)), bar("SPY", date(2024, 4, 2))]
        expected = run_historical_backtest(bars, [], 1000, TransactionCostModel(0, 0))
        progress = []
        actual = run_historical_backtest(
            bars,
            [],
            1000,
            TransactionCostModel(0, 0),
            progress_callback=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(progress, [(0, 2), (1, 2), (2, 2)])
        self.assertEqual(actual, expected)

    def test_validates_bar_sessions_with_one_range_and_cached_lookup(self):
        calendar._is_xnys_session.cache_clear()
        calendar._year_calendar.cache_clear()
        original_calendar = calendar._calendar
        with patch("quantlab_core.calendar._calendar", wraps=original_calendar) as mocked_calendar:
            result = run_historical_backtest(
                [bar("SPY", date(2024, 4, 1)), bar("SPY", date(2024, 4, 2))],
                [],
                1000,
                TransactionCostModel(0, 0),
            )

        self.assertEqual(len(result.daily), 2)
        self.assertEqual(mocked_calendar.call_count, 3)

    def test_invalid_bar_session_precedes_duplicate_bar_error(self):
        saturday = date(2024, 4, 6)
        with self.assertRaisesRegex(ValueError, "bar sessions must be XNYS sessions"):
            run_historical_backtest(
                [bar("SPY", saturday), bar("SPY", saturday)],
                [],
                1000,
                TransactionCostModel(0, 0),
            )

    def test_sizes_from_signal_close_and_scales_buys_for_open_gap_and_cost(self):
        signal, execution = date(2024, 4, 1), date(2024, 4, 2)
        result = run_historical_backtest(
            [bar("SPY", signal), bar("SPY", execution, open_price=120, close=125)],
            [event(signal, {"SPY": 1})],
            1000,
            TransactionCostModel(100, 0),
        )
        entry = result.final_ledger.entries[0]
        self.assertEqual(entry.fill.requested_quantity, 10)
        self.assertAlmostEqual(result.final_ledger.cash, 0, places=10)
        self.assertAlmostEqual(result.final_ledger.positions["SPY"], 1000 / 121.2)
        self.assertAlmostEqual(result.daily[-1].equity, result.final_ledger.equity({"SPY": 125}))
        self.assertGreater(result.daily[-1].equity, result.final_ledger.equity({"SPY": 1}))

    def test_point_in_time_signal_bars_size_orders_without_changing_execution_marks(self):
        signal, execution = date(2024, 4, 1), date(2024, 4, 2)
        result = run_historical_backtest(
            [bar("SPY", signal), bar("SPY", execution)],
            [event(signal, {"SPY": 1})],
            1000,
            TransactionCostModel(0, 0),
            signal_bars_by_session={signal: [bar("SPY", signal, close=50)]},
        )
        self.assertEqual(result.final_ledger.entries[0].fill.requested_quantity, 20)
        self.assertEqual(result.daily[0].equity, 1000)
        self.assertEqual(result.daily[1].equity, 1000)

    def test_point_in_time_signal_bars_reject_duplicate_symbols(self):
        signal = date(2024, 4, 1)
        with self.assertRaisesRegex(ValueError, "unique symbols"):
            run_historical_backtest(
                [bar("SPY", signal)],
                [],
                1000,
                TransactionCostModel(0, 0),
                signal_bars_by_session={
                    signal: [bar("SPY", signal), bar("SPY", signal, close=50)]
                },
            )

    def test_execution_split_adjusts_pending_shares_and_rotations_sell_first(self):
        first, second, third = date(2024, 4, 1), date(2024, 4, 2), date(2024, 4, 3)
        events = [
            event(first, {"SPY": 1}),
            RebalanceEvent(second, third, (), {"QQQ": 1}, 0),
        ]
        bars = [
            bar("SPY", first),
            bar("SPY", second, open_price=50, close=50, split=2),
            bar("QQQ", second),
            bar("SPY", third),
            bar("QQQ", third),
        ]
        result = run_historical_backtest(bars, events, 1000, TransactionCostModel(0, 0))
        self.assertEqual(result.final_ledger.positions, {"QQQ": 10})
        self.assertEqual(result.final_ledger.cash, 1000)
        self.assertEqual(result.final_ledger.entries[0].fill.requested_quantity, 20)
        self.assertEqual(result.final_ledger.equity({"QQQ": 100}), 2000)
        self.assertEqual(len(result.final_ledger.corporate_actions), 1)

    def test_multiple_rebalances_match_sequential_ledger_accounting(self):
        first, second, third, fourth = (
            date(2024, 4, 1),
            date(2024, 4, 2),
            date(2024, 4, 3),
            date(2024, 4, 4),
        )
        events = (
            RebalanceEvent(first, second, (), {"SPY": 0.5, "QQQ": 0.5}, 0),
            RebalanceEvent(second, third, (), {"SPY": 0.25, "QQQ": 0.75}, 0),
            RebalanceEvent(third, fourth, (), {"SPY": 0.75, "QQQ": 0.25}, 0),
        )
        bars = [
            bar(symbol, session, volume=1_000_000)
            for session in (first, second, third, fourth)
            for symbol in ("SPY", "QQQ")
        ]

        result = run_historical_backtest(bars, events, 1000, TransactionCostModel(0, 0))
        sequential = PortfolioLedger(1000)
        for entry in result.final_ledger.entries:
            sequential = sequential.apply_fill(entry.fill, entry.fee)

        self.assertEqual(len(result.final_ledger.entries), 6)
        self.assertEqual(result.final_ledger.entries, sequential.entries)
        self.assertEqual(result.final_ledger.cash, sequential.cash)
        self.assertEqual(result.final_ledger.positions, sequential.positions)

    def test_fails_closed_when_signal_target_bar_is_missing(self):
        session = date(2024, 4, 1)
        with self.assertRaisesRegex(ValueError, "missing signal-session bars"):
            run_historical_backtest(
                [bar("QQQ", session), bar("SPY", date(2024, 4, 2))],
                [event(session, {"SPY": 1})],
                1000,
                TransactionCostModel(0, 0),
            )

    def test_missing_execution_symbol_bar_cannot_fabricate_an_open_fill(self):
        signal, execution = date(2024, 4, 1), date(2024, 4, 2)
        with self.assertRaisesRegex(ValueError, "missing execution bar for SPY"):
            run_historical_backtest(
                [bar("SPY", signal), bar("QQQ", execution)],
                [event(signal, {"SPY": 1})],
                1000,
                TransactionCostModel(0, 0),
            )

    def test_volume_cap_and_missing_execution_or_held_bars(self):
        signal, execution, later = (
            date(2024, 4, 1),
            date(2024, 4, 2),
            date(2024, 4, 3),
        )
        capped = run_historical_backtest(
            [bar("SPY", signal), bar("SPY", execution, volume=500)],
            [event(signal, {"SPY": 1})],
            1000,
            TransactionCostModel(0, 0),
        )
        self.assertEqual(capped.final_ledger.entries[0].fill.filled_quantity, 5)
        self.assertEqual(capped.final_ledger.entries[0].fill.unfilled_quantity, 5)

        with self.assertRaisesRegex(ValueError, "missing execution session"):
            run_historical_backtest(
                [bar("SPY", signal)],
                [event(signal, {"SPY": 1})],
                1000,
                TransactionCostModel(0, 0),
            )
        with self.assertRaisesRegex(ValueError, "missing held-position bar"):
            run_historical_backtest(
                [bar("SPY", signal), bar("SPY", execution), bar("QQQ", later)],
                [event(signal, {"SPY": 1})],
                1000,
                TransactionCostModel(0, 0),
            )

    def test_scales_simultaneous_buy_fills_proportionally_to_available_cash(self):
        signal, execution = date(2024, 4, 1), date(2024, 4, 2)
        result = run_historical_backtest(
            [
                bar("SPY", signal),
                bar("QQQ", signal),
                bar("SPY", execution, open_price=120),
                bar("QQQ", execution, open_price=120),
            ],
            [event(signal, {"SPY": 0.5, "QQQ": 0.5})],
            1000,
            TransactionCostModel(0, 0),
        )

        self.assertAlmostEqual(
            result.final_ledger.positions["SPY"],
            result.final_ledger.positions["QQQ"],
        )
        self.assertGreaterEqual(result.final_ledger.cash, 0)
        self.assertAlmostEqual(result.final_ledger.cash, 0, places=10)

    def test_cash_scaling_accounts_for_sequential_float_rounding(self):
        signal, execution = date(2024, 4, 1), date(2024, 4, 2)
        initial_cash = 8868.760964607623
        requested = (
            (6207.783203004045, 545.6717191937959),
            (2897.7181377011375, 356.5913180680512),
            (6370.2341765719175, 253.00654633562647),
            (393.11092076308677, 264.289222458808),
        )
        total_shares = sum(quantity for quantity, _ in requested)
        signal_close = initial_cash / total_shares
        weights = {
            f"Q{index}": quantity / total_shares for index, (quantity, _) in enumerate(requested)
        }
        bars = []
        for index, (_, open_price) in enumerate(requested):
            symbol = f"Q{index}"
            bars.extend(
                (
                    bar(symbol, signal, signal_close, signal_close, volume=1_000_000_000),
                    bar(symbol, execution, open_price, open_price, volume=1_000_000_000),
                )
            )

        result = run_historical_backtest(
            bars,
            [RebalanceEvent(signal, execution, (), weights, 1 - sum(weights.values()))],
            initial_cash,
            TransactionCostModel(10, 10),
        )

        self.assertGreaterEqual(result.final_ledger.cash, 0)
        self.assertAlmostEqual(result.final_ledger.cash, 0, places=8)
        scales = [
            entry.fill.filled_quantity / entry.fill.requested_quantity
            for entry in result.final_ledger.entries
        ]
        for scale in scales[1:]:
            self.assertAlmostEqual(scale, scales[0], places=14)

    def test_target_allocator_receives_causal_holdings_and_records_effective_events(self):
        first, first_execution, second, second_execution = (
            date(2024, 4, 1),
            date(2024, 4, 2),
            date(2024, 4, 3),
            date(2024, 4, 4),
        )
        events = (
            RebalanceEvent(first, first_execution, (), {}, 1),
            RebalanceEvent(second, second_execution, (), {}, 1),
        )
        received = []

        def allocate(event, current_weights, signal_bars, equity):
            received.append((event.signal_session, dict(current_weights), equity))
            target, cash = (
                ({"SPY": 0.6}, 0.4)
                if event.signal_session == first
                else ({"SPY": 0.25, "QQQ": 0.5}, 0.25)
            )
            return RebalanceEvent(
                event.signal_session, event.execution_session, (), target, cash
            )

        prices = {
            first: {"SPY": (10, 10), "QQQ": (25, 25)},
            first_execution: {"SPY": (12, 12), "QQQ": (25, 25)},
            second: {"SPY": (15, 15), "QQQ": (25, 25)},
            second_execution: {"SPY": (18, 18), "QQQ": (28, 28)},
        }
        bars = [
            bar(symbol, session, open_price, close)
            for session, session_prices in prices.items()
            for symbol, (open_price, close) in session_prices.items()
        ]
        result = run_historical_backtest(
            bars, events, 1000, TransactionCostModel(0, 0), target_allocator=allocate
        )

        self.assertEqual(received[0], (first, {}, 1000))
        self.assertEqual(received[1][0], second)
        self.assertAlmostEqual(received[1][1]["SPY"], 900 / 1180)
        self.assertAlmostEqual(received[1][2], 1180)
        self.assertEqual(
            [event.weights for event in result.events],
            [{"SPY": 0.6}, {"SPY": 0.25, "QQQ": 0.5}],
        )
        self.assertEqual([event.cash_weight for event in result.events], [0.4, 0.25])
        self.assertEqual(result.events[0].actual_weights, {})
        self.assertEqual(result.events[0].actual_cash_weight, 1)
        self.assertEqual(result.events[1].actual_weights, {"SPY": 900 / 1180})
        self.assertAlmostEqual(result.events[1].actual_cash_weight, 280 / 1180)
        self.assertAlmostEqual(result.final_ledger.positions["SPY"], 1180 * 0.25 / 15)
        self.assertAlmostEqual(result.final_ledger.positions["QQQ"], 1180 * 0.5 / 25)

    def test_rejects_off_session_bars_and_signal_dates(self):
        with self.assertRaisesRegex(ValueError, "bar sessions must be XNYS"):
            run_historical_backtest(
                [bar("SPY", date(2024, 3, 30))],
                [],
                1000,
                TransactionCostModel(0, 0),
            )
        with self.assertRaisesRegex(ValueError, "next XNYS session"):
            run_historical_backtest(
                [bar("SPY", date(2024, 4, 1))],
                [RebalanceEvent(date(2024, 3, 29), date(2024, 4, 1), (), {}, 1)],
                1000,
                TransactionCostModel(0, 0),
            )


if __name__ == "__main__":
    unittest.main()
