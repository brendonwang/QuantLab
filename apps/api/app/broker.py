"""Normalized paper-broker contracts; live execution is intentionally unsupported."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from math import isfinite
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator
from quantlab_core.calendar import is_xnys_session, next_xnys_session
from quantlab_core.market_data import _symbol


class ExecutionMode(str, Enum):
    LOCAL_SIMULATED = "local_simulated"
    ALPACA_PAPER = "alpaca_paper"


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MarketOrderRequest(_Snapshot):
    client_order_id: str = Field(min_length=1, max_length=128)
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0, allow_inf_nan=False, strict=True)
    signal_session: date

    @model_validator(mode="after")
    def validate_request(self) -> MarketOrderRequest:
        if not self.client_order_id.strip() or self.client_order_id != self.client_order_id.strip():
            raise ValueError("client_order_id must be nonblank and stable")
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        if not isinstance(self.signal_session, date) or isinstance(self.signal_session, datetime):
            raise ValueError("signal_session must be an XNYS session date")
        if not is_xnys_session(self.signal_session):
            raise ValueError("signal_session must be an XNYS session")
        return self

    @property
    def eligible_session(self) -> date:
        return next_xnys_session(self.signal_session)


class AccountSnapshot(_Snapshot):
    mode: ExecutionMode
    account_id: str = Field(min_length=1, max_length=128)
    currency: Literal["USD"] = "USD"
    cash_usd: float = Field(ge=0, allow_inf_nan=False, strict=True)
    equity_usd: float = Field(ge=0, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def validate_account(self) -> AccountSnapshot:
        if (
            not self.account_id.strip()
            or self.account_id != self.account_id.strip()
            or self.equity_usd < self.cash_usd
        ):
            raise ValueError("account snapshot must have an ID and equity at least equal to cash")
        return self


class PositionSnapshot(_Snapshot):
    mode: ExecutionMode
    symbol: str
    quantity: float = Field(gt=0, allow_inf_nan=False, strict=True)
    market_value_usd: float = Field(ge=0, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def normalize_position(self) -> PositionSnapshot:
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        return self


class OrderSnapshot(_Snapshot):
    mode: ExecutionMode
    client_order_id: str = Field(min_length=1, max_length=128)
    broker_order_id: str | None = Field(default=None, min_length=1, max_length=128)
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0, allow_inf_nan=False, strict=True)
    signal_session: date
    eligible_session: date
    status: Literal["accepted", "partially_filled", "filled", "canceled", "rejected"]
    rejection_reason: str | None = Field(default=None, min_length=1, max_length=64)
    filled_quantity: float = Field(ge=0, allow_inf_nan=False, strict=True)
    average_fill_price_usd: float | None = Field(
        default=None, gt=0, allow_inf_nan=False, strict=True
    )

    @model_validator(mode="after")
    def validate_order(self) -> OrderSnapshot:
        if not self.client_order_id.strip() or self.client_order_id != self.client_order_id.strip():
            raise ValueError("client_order_id must be nonblank and stable")
        if self.broker_order_id is not None and (
            not self.broker_order_id.strip() or self.broker_order_id != self.broker_order_id.strip()
        ):
            raise ValueError("broker_order_id must be nonblank when provided")
        if (
            self.mode is ExecutionMode.ALPACA_PAPER
            and self.status != "rejected"
            and self.broker_order_id is None
        ):
            raise ValueError("acknowledged Alpaca orders require a broker_order_id")
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        if not is_xnys_session(self.signal_session) or self.eligible_session != next_xnys_session(
            self.signal_session
        ):
            raise ValueError("eligible_session must be the next XNYS session")
        if self.filled_quantity > self.quantity:
            raise ValueError("filled quantity cannot exceed requested quantity")
        if self.status != "rejected" and self.rejection_reason is not None:
            raise ValueError("only rejected orders can have a rejection reason")
        if self.status == "accepted" and self.filled_quantity != 0:
            raise ValueError("accepted orders cannot have fills")
        if self.status == "partially_filled" and not 0 < self.filled_quantity < self.quantity:
            raise ValueError("partially filled orders require a partial fill quantity")
        if self.status == "filled" and self.filled_quantity != self.quantity:
            raise ValueError("filled orders must match requested quantity")
        if self.status == "rejected" and self.filled_quantity != 0:
            raise ValueError("rejected orders cannot have fills")
        if self.status == "canceled" and self.filled_quantity >= self.quantity:
            raise ValueError("canceled orders cannot be fully filled")
        if (self.filled_quantity == 0) != (self.average_fill_price_usd is None):
            raise ValueError("average fill price must be present exactly when quantity is filled")
        if self.average_fill_price_usd is not None and not isfinite(self.average_fill_price_usd):
            raise ValueError("average fill price must be finite")
        return self


class Broker(Protocol):
    @property
    def mode(self) -> ExecutionMode: ...

    def get_account(self) -> AccountSnapshot: ...

    def list_positions(self) -> list[PositionSnapshot]: ...

    def list_orders(self) -> list[OrderSnapshot]: ...

    def submit_order(self, order: MarketOrderRequest) -> OrderSnapshot: ...

    def get_order(self, client_order_id: str) -> OrderSnapshot | None: ...

    def cancel_order(self, client_order_id: str) -> OrderSnapshot: ...
