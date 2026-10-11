import unittest
from datetime import date

from app.broker import (
    AccountSnapshot,
    ExecutionMode,
    MarketOrderRequest,
    OrderSnapshot,
    PositionSnapshot,
)
from pydantic import ValidationError


class BrokerContractTests(unittest.TestCase):
    def test_request_normalizes_symbol_and_uses_next_xnys_session(self):
        order = MarketOrderRequest(
            client_order_id="client-123",
            symbol="spy",
            side="buy",
            quantity=1.25,
            signal_session=date(2024, 3, 28),
        )
        self.assertEqual(order.symbol, "SPY")
        self.assertEqual(order.eligible_session, date(2024, 4, 1))
        self.assertEqual(
            list(ExecutionMode),
            [ExecutionMode.LOCAL_SIMULATED, ExecutionMode.ALPACA_PAPER],
        )
        with self.assertRaises(ValidationError):
            order.symbol = "QQQ"

    def test_request_rejects_blank_id_bad_session_and_invalid_quantity(self):
        payload = {
            "client_order_id": "id-1",
            "symbol": "SPY",
            "side": "buy",
            "quantity": 1.0,
            "signal_session": date(2024, 3, 28),
        }
        for changes in (
            {"client_order_id": "  "},
            {"signal_session": date(2024, 3, 29)},
            {"quantity": 0.0},
            {"quantity": float("inf")},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                MarketOrderRequest(**(payload | changes))

    def test_snapshots_are_normalized_usd_and_long_only(self):
        account = AccountSnapshot(
            mode=ExecutionMode.LOCAL_SIMULATED,
            account_id="paper-1",
            cash_usd=1000.0,
            equity_usd=1250.0,
        )
        position = PositionSnapshot(
            mode=ExecutionMode.LOCAL_SIMULATED,
            symbol="abc",
            quantity=2.5,
            market_value_usd=250.0,
        )
        self.assertEqual(account.mode, ExecutionMode.LOCAL_SIMULATED)
        self.assertEqual(position.mode, ExecutionMode.LOCAL_SIMULATED)
        self.assertEqual(account.currency, "USD")
        self.assertEqual(position.symbol, "ABC")
        with self.assertRaises(ValidationError):
            AccountSnapshot(
                mode=ExecutionMode.LOCAL_SIMULATED,
                account_id=" paper-1 ",
                cash_usd=1000.0,
                equity_usd=1250.0,
            )
        with self.assertRaises(ValidationError):
            AccountSnapshot(
                mode=ExecutionMode.LOCAL_SIMULATED,
                account_id="paper-1",
                cash_usd=-1.0,
                equity_usd=0.0,
            )
        with self.assertRaises(ValidationError):
            PositionSnapshot(
                mode=ExecutionMode.LOCAL_SIMULATED,
                symbol="ABC",
                quantity=-1.0,
                market_value_usd=100.0,
            )

    def test_order_snapshots_validate_status_fill_quantity_and_average_price(self):
        base = {
            "mode": ExecutionMode.ALPACA_PAPER,
            "client_order_id": "client-123",
            "broker_order_id": "remote-123",
            "symbol": "spy",
            "side": "buy",
            "quantity": 5.0,
            "signal_session": date(2024, 3, 28),
            "eligible_session": date(2024, 4, 1),
            "status": "partially_filled",
            "filled_quantity": 2.5,
            "average_fill_price_usd": 100.0,
        }
        order = OrderSnapshot(**base)
        self.assertEqual(order.symbol, "SPY")
        self.assertEqual(order.mode, ExecutionMode.ALPACA_PAPER)
        self.assertEqual(order.broker_order_id, "remote-123")
        self.assertEqual(
            OrderSnapshot(**(base | {"broker_order_id": "remote-123"})).broker_order_id,
            "remote-123",
        )
        for changes in (
            {"filled_quantity": 5.0},
            {"filled_quantity": 6.0},
            {"average_fill_price_usd": None},
            {"eligible_session": date(2024, 4, 2)},
            {"status": "rejected", "filled_quantity": 1.0},
            {"status": "accepted", "filled_quantity": 1.0},
            {"status": "filled", "filled_quantity": 4.0},
            {"status": "canceled", "filled_quantity": 5.0},
            {"broker_order_id": " "},
            {"broker_order_id": None},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                OrderSnapshot(**(base | changes))

        canceled_partial = OrderSnapshot(**(base | {"status": "canceled", "filled_quantity": 2.5}))
        self.assertEqual(canceled_partial.status, "canceled")
        rejected_before_ack = OrderSnapshot(
            **(
                base
                | {
                    "broker_order_id": None,
                    "status": "rejected",
                    "filled_quantity": 0.0,
                    "average_fill_price_usd": None,
                }
            )
        )
        self.assertEqual(rejected_before_ack.status, "rejected")
        rejected_with_reason = OrderSnapshot(
            **(
                base
                | {
                    "broker_order_id": None,
                    "status": "rejected",
                    "filled_quantity": 0.0,
                    "average_fill_price_usd": None,
                    "rejection_reason": "symbol_exposure_limit",
                }
            )
        )
        self.assertEqual(rejected_with_reason.rejection_reason, "symbol_exposure_limit")
        with self.assertRaises(ValidationError):
            OrderSnapshot(**(base | {"rejection_reason": "symbol_exposure_limit"}))


if __name__ == "__main__":
    unittest.main()
