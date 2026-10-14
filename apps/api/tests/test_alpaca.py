import json
import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from app.alpaca import AlpacaError, AlpacaPaperBroker
from app.broker import MarketOrderRequest
from pydantic import ValidationError


class Response:
    def __init__(self, value):
        self.body = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return self.body


class AlpacaTests(unittest.TestCase):
    def setUp(self):
        self.broker = AlpacaPaperBroker("key", "secret")
        self.order = MarketOrderRequest(
            client_order_id="stable-id",
            symbol="aapl",
            side="buy",
            quantity=2,
            signal_session=date(2024, 4, 1),
        )

    def test_market_on_open_payload_fixed_origin_and_auth(self):
        payload = {
            "id": "remote",
            "client_order_id": "stable-id",
            "symbol": "AAPL",
            "side": "buy",
            "qty": "2",
            "created_at": "2024-04-01T23:01:00Z",
            "status": "new",
            "filled_qty": "0",
            "filled_avg_price": None,
        }
        opener = Mock()
        opener.open.return_value = Response(payload)
        with (
            patch("app.alpaca.build_opener", return_value=opener) as builder,
            patch.object(
                self.broker,
                "_now",
                return_value=datetime.fromisoformat("2024-04-01T19:01:00-04:00"),
            ),
        ):
            result = self.broker.submit_order(self.order)
        req = opener.open.call_args.args[0]
        self.assertEqual(builder.call_args.args[0].__name__, "_NoRedirect")
        self.assertEqual(req.full_url, "https://paper-api.alpaca.markets/v2/orders")
        self.assertEqual(req.get_header("Apca-api-key-id"), "key")
        self.assertEqual(req.get_header("Apca-api-secret-key"), "secret")
        self.assertEqual(
            json.loads(req.data),
            {
                "symbol": "AAPL",
                "qty": "2",
                "side": "buy",
                "type": "market",
                "time_in_force": "opg",
                "client_order_id": "stable-id",
            },
        )
        self.assertEqual(
            (result.signal_session, result.eligible_session),
            (date(2024, 4, 1), date(2024, 4, 2)),
        )

    def test_time_and_fractional_guards_do_not_send(self):
        for now, quantity in [
            (datetime.fromisoformat("2024-04-01T18:59:00-04:00"), 2),
            (datetime.fromisoformat("2024-04-02T19:00:00-04:00"), 2),
            (datetime.fromisoformat("2024-04-01T19:00:00-04:00"), 1.5),
        ]:
            with (
                self.subTest(now=now, quantity=quantity),
                patch("app.alpaca.build_opener") as http,
                patch.object(self.broker, "_now", return_value=now),
            ):
                with self.assertRaises(AlpacaError):
                    self.broker.submit_order(self.order.model_copy(update={"quantity": quantity}))
                http.assert_not_called()

    def test_maps_account_positions_orders_and_sanitizes_failure(self):
        opener = Mock()
        opener.open.return_value = Response(
            {
                "id": "acct",
                "currency": "USD",
                "cash": "10",
                "equity": "12",
            }
        )
        with patch("app.alpaca.build_opener", return_value=opener):
            account = self.broker.get_account()
        self.assertEqual(account.account_id, "acct")
        self.assertIn("https://paper-api.alpaca.markets", opener.open.call_args.args[0].full_url)

        opener.open.side_effect = OSError("secret response detail")
        with patch("app.alpaca.build_opener", return_value=opener):
            with self.assertRaisesRegex(AlpacaError, "request failed") as caught:
                self.broker.get_account()
        self.assertNotIn("secret response detail", str(caught.exception))

    def test_positions_reject_invalid_long_data(self):
        for row in (
            {"symbol": "AAPL", "qty": "-2", "market_value": "10"},
            {"symbol": "AAPL", "qty": "2", "market_value": "-10"},
        ):
            opener = Mock()
            opener.open.return_value = Response([row])
            with patch("app.alpaca.build_opener", return_value=opener):
                with self.assertRaises(AlpacaError):
                    self.broker.list_positions()

    def test_order_lookup_404_and_encoded_paths(self):
        opener = Mock()
        opener.open.side_effect = HTTPError("url", 404, "private", {}, None)
        with patch("app.alpaca.build_opener", return_value=opener):
            self.assertIsNone(self.broker.get_order("id/with space"))
        self.assertIn("id%2Fwith%20space", opener.open.call_args.args[0].full_url)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 5)

        opener.open.side_effect = HTTPError("url", 404, "private", {}, None)
        with patch("app.alpaca.build_opener", return_value=opener):
            with self.assertRaisesRegex(AlpacaError, "request failed"):
                self.broker.get_account()

    def test_list_orders_paginates_at_500_and_maps_pending_cancel(self):
        rows = [
            {
                "id": f"remote-{i}",
                "client_order_id": f"client-{i}",
                "symbol": "AAPL",
                "side": "buy",
                "qty": "2",
                "created_at": "2024-04-01T23:01:00Z",
                "status": "new",
                "filled_qty": "0",
                "filled_avg_price": None,
            }
            for i in range(500)
        ]
        rows[-1]["id"] = "remote /500"
        second = dict(
            rows[0],
            id="last",
            client_order_id="last",
            status="pending_cancel",
            filled_qty="1",
            filled_avg_price="10",
        )
        opener = Mock()
        opener.open.side_effect = [Response(rows), Response([second])]
        with patch("app.alpaca.build_opener", return_value=opener):
            result = self.broker.list_orders()
        self.assertEqual(len(result), 501)
        self.assertEqual(result[-1].status, "partially_filled")
        self.assertIn("limit=500", opener.open.call_args_list[0].args[0].full_url)
        self.assertIn("direction=asc", opener.open.call_args_list[0].args[0].full_url)
        self.assertIn(
            "after_order_id=remote%20%2F500", opener.open.call_args_list[1].args[0].full_url
        )

        filled = dict(second, qty="1", filled_qty="1", status="pending_cancel")
        self.assertEqual(self.broker._snapshot(filled).status, "filled")

    def test_list_orders_fails_on_repeated_page_and_snapshot_requires_timezone(self):
        page = [
            {
                "id": f"remote-{i}",
                "client_order_id": f"client-{i}",
                "symbol": "AAPL",
                "side": "buy",
                "qty": "2",
                "created_at": "2024-04-01T23:01:00Z",
                "status": "new",
                "filled_qty": "0",
                "filled_avg_price": None,
            }
            for i in range(500)
        ]
        opener = Mock()
        opener.open.side_effect = [Response(page), Response(page)]
        with patch("app.alpaca.build_opener", return_value=opener):
            with self.assertRaisesRegex(AlpacaError, "pagination did not advance"):
                self.broker.list_orders()

        row = dict(page[0], created_at="2024-04-01T23:01:00")
        with self.assertRaisesRegex(AlpacaError, "without a timezone"):
            self.broker._snapshot(row)

    def test_documented_unresolved_statuses_stay_active_and_follow_fill_quantity(self):
        unresolved = (
            "new",
            "accepted",
            "pending_new",
            "pending_cancel",
            "pending_replace",
            "partially_filled",
            "done_for_day",
            "accepted_for_bidding",
            "stopped",
            "suspended",
            "calculated",
        )
        base = {
            "id": "remote",
            "client_order_id": "stable-id",
            "symbol": "AAPL",
            "side": "buy",
            "qty": "2",
            "created_at": "2024-04-01T23:01:00Z",
            "filled_qty": "0",
            "filled_avg_price": None,
        }
        for provider_status in unresolved:
            for filled, expected in (("0", "accepted"), ("1", "partially_filled"), ("2", "filled")):
                with self.subTest(status=provider_status, filled=filled):
                    result = self.broker._snapshot(
                        base
                        | {
                            "status": provider_status,
                            "filled_qty": filled,
                            "filled_avg_price": "10" if filled != "0" else None,
                        }
                    )
                    self.assertEqual(result.status, expected)

    def test_terminal_status_mapping_and_contradictory_quantities(self):
        base = {
            "id": "remote",
            "client_order_id": "stable-id",
            "symbol": "AAPL",
            "side": "buy",
            "qty": "2",
            "created_at": "2024-04-01T23:01:00Z",
            "filled_qty": "0",
            "filled_avg_price": None,
        }
        for provider_status, expected in (
            ("filled", "filled"),
            ("canceled", "canceled"),
            ("expired", "canceled"),
            ("replaced", "canceled"),
            ("rejected", "rejected"),
        ):
            filled = "2" if provider_status == "filled" else "1" if expected == "canceled" else "0"
            result = self.broker._snapshot(
                base
                | {
                    "status": provider_status,
                    "filled_qty": filled,
                    "filled_avg_price": "10" if filled != "0" else None,
                }
            )
            self.assertEqual(result.status, expected)
        for provider_status, filled in (("filled", "1"), ("canceled", "2"), ("rejected", "1")):
            with (
                self.subTest(status=provider_status, filled=filled),
                self.assertRaises(ValidationError),
            ):
                self.broker._snapshot(
                    base
                    | {"status": provider_status, "filled_qty": filled, "filled_avg_price": "10"}
                )

    def test_list_orders_accepts_rare_active_status(self):
        row = {
            "id": "remote",
            "client_order_id": "stable-id",
            "symbol": "AAPL",
            "side": "buy",
            "qty": "2",
            "created_at": "2024-04-01T23:01:00Z",
            "status": "stopped",
            "filled_qty": "0",
            "filled_avg_price": None,
        }
        opener = Mock()
        opener.open.return_value = Response([row])
        with patch("app.alpaca.build_opener", return_value=opener):
            result = self.broker.list_orders()
        self.assertEqual([order.status for order in result], ["accepted"])


if __name__ == "__main__":
    unittest.main()
