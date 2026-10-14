"""Alpaca paper trading adapter for the normalized broker contract."""

from __future__ import annotations

import json
from datetime import datetime, time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from quantlab_core.calendar import next_xnys_session

from .broker import (
    AccountSnapshot,
    ExecutionMode,
    MarketOrderRequest,
    OrderSnapshot,
    PositionSnapshot,
)

_ORIGIN = "https://paper-api.alpaca.markets"
_ET = ZoneInfo("America/New_York")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AlpacaError(RuntimeError):
    """Sanitized broker or transport error."""


class _NotFound(Exception):
    pass


class AlpacaPaperBroker:
    mode = ExecutionMode.ALPACA_PAPER

    def __init__(self, api_key: str, secret_key: str) -> None:
        if not api_key or not secret_key:
            raise ValueError("Alpaca credentials are required")
        self._api_key = api_key
        self._secret_key = secret_key

    @staticmethod
    def _now() -> datetime:
        return datetime.now(_ET)

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        not_found_ok: bool = False,
    ) -> Any:
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(
            _ORIGIN + path,
            data=data,
            method=method,
            headers={
                "APCA-API-KEY-ID": self._api_key,
                "APCA-API-SECRET-KEY": self._secret_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with build_opener(_NoRedirect).open(request, timeout=5) as response:
                body = response.read()
            return json.loads(body) if body else None
        except HTTPError as exc:
            if exc.code == 404 and not_found_ok:
                raise _NotFound from None
            raise AlpacaError("Alpaca paper request failed") from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise AlpacaError("Alpaca paper request failed") from None

    def get_account(self) -> AccountSnapshot:
        data = self._request("GET", "/v2/account")
        return AccountSnapshot(
            mode=self.mode,
            account_id=data["id"],
            currency=data["currency"],
            cash_usd=float(data["cash"]),
            equity_usd=float(data["equity"]),
        )

    def list_positions(self) -> list[PositionSnapshot]:
        result = []
        for row in self._request("GET", "/v2/positions"):
            quantity, value = float(row["qty"]), float(row["market_value"])
            if quantity <= 0 or value < 0:
                raise AlpacaError("Alpaca returned an invalid long position")
            result.append(
                PositionSnapshot(
                    mode=self.mode,
                    symbol=row["symbol"],
                    quantity=quantity,
                    market_value_usd=value,
                )
            )
        return result

    def list_orders(self) -> list[OrderSnapshot]:
        orders, after_id, seen_ids = [], None, set()
        while True:
            path = "/v2/orders?status=all&limit=500&direction=asc"
            if after_id is not None:
                path += f"&after_order_id={quote(after_id, safe='')}"
            page = self._request("GET", path)
            orders.extend(self._snapshot(row) for row in page)
            if len(page) < 500:
                return orders
            after_id = page[-1]["id"]
            if after_id in seen_ids:
                raise AlpacaError("Alpaca order pagination did not advance")
            seen_ids.add(after_id)

    def submit_order(self, order: MarketOrderRequest) -> OrderSnapshot:
        now = self._now()
        if now.date() != order.signal_session or now.time() < time(19, 0):
            raise AlpacaError("Order submission is outside the allowed signal window")
        if not order.quantity.is_integer():
            raise AlpacaError("Alpaca opening orders require whole-share quantities")
        data = self._request(
            "POST",
            "/v2/orders",
            {
                "symbol": order.symbol,
                "qty": str(int(order.quantity)),
                "side": order.side,
                "type": "market",
                "time_in_force": "opg",
                "client_order_id": order.client_order_id,
            },
        )
        return self._snapshot(data)

    def get_order(self, client_order_id: str) -> OrderSnapshot | None:
        try:
            data = self._request(
                "GET",
                f"/v2/orders:by_client_order_id/{quote(client_order_id, safe='')}",
                not_found_ok=True,
            )
        except _NotFound:
            return None
        return None if data is None else self._snapshot(data)

    def cancel_order(self, client_order_id: str) -> OrderSnapshot:
        order = self.get_order(client_order_id)
        if order is None or order.broker_order_id is None:
            raise AlpacaError("Alpaca order was not found")
        broker_id = quote(order.broker_order_id, safe="")
        self._request("DELETE", f"/v2/orders/{broker_id}")
        return self._snapshot(self._request("GET", f"/v2/orders/{broker_id}"))

    @staticmethod
    def _snapshot(data: dict[str, Any]) -> OrderSnapshot:
        created = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
        if created.tzinfo is None or created.utcoffset() is None:
            raise AlpacaError("Alpaca returned an order without a timezone")
        signal = created.astimezone(_ET).date()
        quantity = float(data["qty"])
        filled = float(data.get("filled_qty") or 0)
        provider_status = data["status"]
        if provider_status in {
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
        }:
            status = (
                "filled" if filled == quantity else "partially_filled" if filled > 0 else "accepted"
            )
        else:
            status = {
                "filled": "filled",
                "canceled": "canceled",
                "expired": "canceled",
                "replaced": "canceled",
                "rejected": "rejected",
            }.get(provider_status)
        if status is None:
            raise AlpacaError("Alpaca returned an unsupported order status")
        return OrderSnapshot(
            mode=ExecutionMode.ALPACA_PAPER,
            client_order_id=data["client_order_id"],
            broker_order_id=data["id"],
            symbol=data["symbol"],
            side=data["side"],
            quantity=quantity,
            signal_session=signal,
            eligible_session=next_xnys_session(signal),
            status=status,
            filled_quantity=filled,
            average_fill_price_usd=(
                float(data["filled_avg_price"])
                if data.get("filled_avg_price") is not None
                else None
            ),
        )
