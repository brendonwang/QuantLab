"""Small validated market-data contracts and deterministic fixtures."""

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from datetime import time as datetime_time
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path
from typing import Iterable
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID
from zoneinfo import ZoneInfo

_NEW_YORK_TIMEZONE = ZoneInfo("America/New_York")


def _finite_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def _symbol(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or not value.isascii()
        or not value.replace(".", "").replace("-", "").isalnum()
    ):
        raise ValueError("symbol must be a non-empty ASCII ticker")
    return value.upper()


def _alpaca_provenance_label(feed: str, adjustment: str) -> str:
    return f"Alpaca historical bars feed={feed}; adjustment={adjustment}; rights unverified"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_rights_review_json(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 16_384:
        raise ValueError("rights review must be a canonical JSON object no larger than 16 KiB")
    try:
        review = json.loads(value)
        canonical = json.dumps(
            review, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
        )
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        raise ValueError("rights review must be a canonical JSON object") from error
    if not isinstance(review, dict) or canonical != value:
        raise ValueError("rights review must be a canonical JSON object")
    return value


def _validate_synthetic_provenance_json(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 4096:
        raise ValueError("synthetic provenance must be canonical JSON no larger than 4 KiB")
    try:
        provenance = json.loads(value)
        canonical = json.dumps(
            provenance, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        )
    except (json.JSONDecodeError, TypeError, ValueError) as error:
        raise ValueError("synthetic provenance must be canonical JSON") from error
    if not isinstance(provenance, dict) or canonical != value:
        raise ValueError("synthetic provenance must be canonical JSON")
    return value


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    asset_type: str = "ETF"
    exchange: str = ""
    currency: str = "USD"

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        if not self.name.strip():
            raise ValueError("name must not be empty")


@dataclass(frozen=True)
class Universe:
    name: str
    instruments: tuple[Instrument, ...]

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.instruments:
            raise ValueError("universe requires a name and instruments")
        symbols = [instrument.symbol for instrument in self.instruments]
        if len(set(symbols)) != len(symbols):
            raise ValueError("universe symbols must be unique")


@dataclass(frozen=True)
class CorporateActionEvent:
    event_id: str
    action_type: str
    process_date: date
    effective_date: date
    record_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.event_id, str):
            raise ValueError("event_id must be a UUID")
        try:
            object.__setattr__(self, "event_id", str(UUID(self.event_id)))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("event_id must be a UUID") from None
        if not isinstance(self.action_type, str) or self.action_type not in {
            "cash_dividends", "forward_splits", "reverse_splits",
            "capital_gains_distributions",
        }:
            raise ValueError("unsupported corporate action type")
        for name in ("process_date", "effective_date"):
            value = getattr(self, name)
            if not isinstance(value, date) or isinstance(value, datetime):
                raise ValueError(f"{name} must be a date")
        if (
            not isinstance(self.record_sha256, str)
            or len(self.record_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.record_sha256)
        ):
            raise ValueError("record_sha256 must be a lowercase SHA-256 hex digest")


@dataclass(frozen=True)
class DailyOHLCV:
    symbol: str
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    provider: str = ""
    license: str = ""
    adjusted_open: float | None = None
    adjusted_high: float | None = None
    adjusted_low: float | None = None
    adjusted_close: float | None = None
    adjusted_volume: float | None = None
    dividend_cash: float = 0
    split_factor: float = 1
    # Opaque operator attestation metadata; it does not establish legal clearance.
    rights_review_json: str | None = None
    data_origin: str = "unspecified"
    corporate_actions_status: str = "unknown"
    corporate_action_events: tuple[CorporateActionEvent, ...] = ()
    synthetic_provenance_json: str | None = None
    retrieved_at: datetime | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        if not isinstance(self.session, date) or isinstance(self.session, datetime):
            raise ValueError("session must be a date")
        prices = (self.open, self.high, self.low, self.close)
        if not all(_finite_number(value) and value > 0 for value in prices):
            raise ValueError("OHLC prices must be finite and positive")
        if self.high < max(self.open, self.low, self.close) or self.low > min(
            self.open, self.high, self.close
        ):
            raise ValueError("OHLC values are inconsistent")
        if not _finite_number(self.volume) or self.volume < 0:
            raise ValueError("volume must be finite and nonnegative")
        adjusted = (self.adjusted_open, self.adjusted_high, self.adjusted_low, self.adjusted_close)
        if any(value is None for value in adjusted) != all(value is None for value in adjusted):
            raise ValueError("adjusted OHLC prices must be all present or all absent")
        if all(value is not None for value in adjusted):
            prices = adjusted
            if not all(_finite_number(value) and value > 0 for value in prices):
                raise ValueError("adjusted OHLC prices must be finite and positive")
            if prices[1] < max(prices[0], prices[2], prices[3]) or prices[2] > min(
                prices[0], prices[1], prices[3]
            ):
                raise ValueError("adjusted OHLC values are inconsistent")
        if self.adjusted_volume is not None and (
            not _finite_number(self.adjusted_volume) or self.adjusted_volume < 0
        ):
            raise ValueError("adjusted volume must be finite and nonnegative")
        if not _finite_number(self.dividend_cash) or self.dividend_cash < 0:
            raise ValueError("dividend cash must be finite and nonnegative")
        if not _finite_number(self.split_factor) or self.split_factor <= 0:
            raise ValueError("split factor must be finite and positive")
        _validate_rights_review_json(self.rights_review_json)
        if not isinstance(self.data_origin, str) or self.data_origin not in {
            "provider_api", "operator_csv", "synthetic_generated", "unspecified"
        }:
            raise ValueError("data_origin must be a supported origin value")
        if self.data_origin != "unspecified" and any(
            not isinstance(value, str) or not value.strip()
            for value in (self.provider, self.license)
        ):
            raise ValueError("known data origins require provider and license labels")
        if not isinstance(self.corporate_actions_status, str) or (
            self.corporate_actions_status not in {"unknown", "snapshot", "verified"}
        ):
            raise ValueError("corporate_actions_status must be unknown, snapshot, or verified")
        if not isinstance(self.corporate_action_events, tuple) or any(
            not isinstance(event, CorporateActionEvent) for event in self.corporate_action_events
        ):
            raise ValueError("corporate_action_events must contain CorporateActionEvent records")
        if any(event.effective_date != self.session for event in self.corporate_action_events):
            raise ValueError("corporate action events must match the bar session")
        _validate_synthetic_provenance_json(self.synthetic_provenance_json)
        if self.retrieved_at is not None:
            if not isinstance(self.retrieved_at, datetime):
                raise ValueError("retrieved_at must be a timezone-aware datetime")
            if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
                raise ValueError("retrieved_at must be a timezone-aware datetime")
            try:
                object.__setattr__(self, "retrieved_at", self.retrieved_at.astimezone(timezone.utc))
            except (OverflowError, ValueError):
                raise ValueError("retrieved_at must be a timezone-aware datetime") from None
        event_ids = [event.event_id for event in self.corporate_action_events]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("corporate action event ids must be unique per bar")
        object.__setattr__(
            self,
            "corporate_action_events",
            tuple(sorted(self.corporate_action_events, key=lambda event: event.event_id)),
        )


class FixtureMarketDataProvider:
    """Returns supplied bars in stable symbol/session order."""

    def __init__(self, bars: Iterable[DailyOHLCV] = ()) -> None:
        self._bars = tuple(bars)
        keys = [(bar.symbol, bar.session) for bar in self._bars]
        if len(set(keys)) != len(keys):
            raise ValueError("fixture bars must have unique symbol/session pairs")

    def get_daily(self, symbol: str, start: date, end: date) -> tuple[DailyOHLCV, ...]:
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")
        return tuple(
            sorted(
                (bar for bar in self._bars if bar.symbol == ticker and start <= bar.session <= end),
                key=lambda bar: bar.session,
            )
        )


class _CsvDailyMarketDataError(ValueError):
    """Safe CSV validation detail; never includes file paths or cell contents."""


class CsvDailyMarketDataProvider:
    """Reads validated daily bars from a caller-supplied local CSV file."""

    _REQUIRED_COLUMNS = {
        "session", "symbol", "open", "high", "low", "close", "volume"
    }
    _OPTIONAL_COLUMNS = {
        "adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close",
        "adjusted_volume", "dividend_cash", "split_factor",
        "corporate_actions_status",
    }

    def __init__(self, path: str | Path, *, provider: str, license: str) -> None:
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider label must not be empty")
        if not isinstance(license, str) or not license.strip():
            raise ValueError("license label must not be empty")
        self.path = Path(path)
        self.provider = provider.strip()
        self.license = license.strip()

    @staticmethod
    def _invalid_csv(
        line_number: int | None, reason: str, location: str = "record ending at"
    ) -> _CsvDailyMarketDataError:
        if line_number is None:
            return _CsvDailyMarketDataError(f"invalid daily-bars CSV: {reason}")
        return _CsvDailyMarketDataError(
            f"invalid daily-bars CSV {location} line {line_number}: {reason}"
        )

    def get_daily(self, symbol: str, start: date, end: date) -> tuple[DailyOHLCV, ...]:
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")

        bars = []
        seen = set()
        reader = None
        try:
            with self.path.open(newline="", encoding="utf-8-sig") as source:
                reader = csv.DictReader(source)
                columns = reader.fieldnames or []
                if (
                    len(columns) != len(set(columns))
                    or not self._REQUIRED_COLUMNS.issubset(columns)
                    or set(columns) - self._REQUIRED_COLUMNS - self._OPTIONAL_COLUMNS
                ):
                    raise self._invalid_csv(
                        reader.line_num or None, "invalid headers", "header ending at"
                    )
                for row in reader:
                    line_number = reader.line_num
                    if None in row or any(row.get(name) is None for name in self._REQUIRED_COLUMNS):
                        raise self._invalid_csv(line_number, "invalid row shape")
                    session_text = row["session"]
                    try:
                        session = date.fromisoformat(session_text)
                        if session.isoformat() != session_text:
                            raise ValueError
                    except (TypeError, ValueError):
                        raise self._invalid_csv(line_number, "invalid session") from None
                    try:
                        row_symbol = _symbol(row["symbol"])
                    except ValueError:
                        raise self._invalid_csv(line_number, "invalid symbol") from None
                    key = (row_symbol, session)
                    if key in seen:
                        raise self._invalid_csv(line_number, "duplicate symbol/session")
                    seen.add(key)

                    def number(name: str, default: float | None = None) -> float | None:
                        value = row.get(name) or ""
                        if value == "":
                            return default
                        try:
                            return float(value)
                        except (TypeError, ValueError, OverflowError):
                            raise self._invalid_csv(line_number, "invalid numeric value") from None

                    try:
                        bar = DailyOHLCV(
                            symbol=row_symbol,
                            session=session,
                            open=number("open"),
                            high=number("high"),
                            low=number("low"),
                            close=number("close"),
                            volume=number("volume"),
                            provider=self.provider,
                            license=self.license,
                            adjusted_open=number("adjusted_open"),
                            adjusted_high=number("adjusted_high"),
                            adjusted_low=number("adjusted_low"),
                            adjusted_close=number("adjusted_close"),
                            adjusted_volume=number("adjusted_volume"),
                            dividend_cash=number("dividend_cash", 0),
                            split_factor=number("split_factor", 1),
                            data_origin="operator_csv",
                            corporate_actions_status=(
                                row.get("corporate_actions_status") or "unknown"
                            ),
                        )
                    except _CsvDailyMarketDataError:
                        raise
                    except (TypeError, ValueError, OverflowError):
                        raise self._invalid_csv(line_number, "invalid bar values") from None
                    if row_symbol == ticker and start <= session <= end:
                        bars.append(bar)
        except _CsvDailyMarketDataError:
            raise
        except csv.Error:
            raise self._invalid_csv(None, "malformed CSV") from None
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("invalid daily-bars CSV") from None
        return tuple(sorted(bars, key=lambda bar: bar.session))


class TiingoMarketDataProvider:
    """Fetches daily EOD bars from Tiingo using a private API token."""

    _ENDPOINT = "https://api.tiingo.com/tiingo/daily/{symbol}/prices"

    def __init__(self, token: str) -> None:
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Tiingo token must not be empty")
        self._token = token.strip()

    def get_daily(self, symbol: str, start: date, end: date) -> tuple[DailyOHLCV, ...]:
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")
        url = (
            self._ENDPOINT.format(symbol=ticker)
            + "?"
            + urlencode({"startDate": start.isoformat(), "endDate": end.isoformat()})
        )
        request = Request(url, headers={"Authorization": f"Token {self._token}"})
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.loads(response.read())
            retrieved_at = _utc_now()
        except Exception:
            # Never include the request or upstream exception, either can contain secrets.
            raise RuntimeError("Tiingo market-data request failed") from None
        if not isinstance(payload, list):
            raise ValueError("invalid Tiingo response")
        bars = []
        try:
            for record in payload:
                if not isinstance(record, dict):
                    raise ValueError
                raw_session = record["date"]
                if not isinstance(raw_session, str):
                    raise ValueError
                session = date.fromisoformat(raw_session[:10])
                if not start <= session <= end:
                    raise ValueError
                adjusted = (
                    tuple(
                        float(record[field])
                        for field in ("adjOpen", "adjHigh", "adjLow", "adjClose")
                    )
                    if any(
                        field in record for field in ("adjOpen", "adjHigh", "adjLow", "adjClose")
                    )
                    else (None, None, None, None)
                )
                bar = DailyOHLCV(
                    ticker,
                    session,
                    float(record["open"]),
                    float(record["high"]),
                    float(record["low"]),
                    float(record["close"]),
                    float(record["volume"]),
                    "Tiingo",
                    "Tiingo EOD API; rights depend on plan and remain unverified",
                    *adjusted,
                    float(record["adjVolume"]) if "adjVolume" in record else None,
                    float(record.get("divCash", 0)),
                    float(record.get("splitFactor", 1)),
                    data_origin="provider_api",
                    corporate_actions_status="snapshot",
                    retrieved_at=retrieved_at,
                )
                bars.append(bar)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("invalid Tiingo daily record") from None
        bars.sort(key=lambda bar: bar.session)
        if len({bar.session for bar in bars}) != len(bars):
            raise ValueError("duplicate Tiingo daily record")
        return tuple(bars)


class AlpacaMarketDataProvider:
    """Fetch raw and all-adjusted bars plus full-range actions.

    This costs more API calls; REST snapshots may be delayed and have no update/deletion tombstones.
    """

    _ENDPOINT = "https://data.alpaca.markets/v2/stocks/{symbol}/bars"
    _FEEDS = frozenset({"iex", "otc", "sip", "boats"})
    _BAR_FIELDS = frozenset({"t", "o", "h", "l", "c", "v", "n", "vw"})
    _ACTIONS_ENDPOINT = "https://data.alpaca.markets/v1/corporate-actions"
    requires_full_range_refresh = True
    _ACTION_FIELDS = {
        "cash_dividends": ({"symbol", "cusip", "rate", "special", "foreign"},
                           {"currency", "isin", "sub_type", "record_date", "payable_date",
                            "due_bill_on_date", "due_bill_off_date"}),
        "forward_splits": ({"symbol", "cusip", "new_rate", "old_rate"},
                           {"currency", "isin", "record_date", "payable_date",
                            "due_bill_redemption_date"}),
        "reverse_splits": (
            {"symbol", "old_cusip", "new_cusip", "new_rate", "old_rate"},
            {"new_symbol", "currency", "isin", "record_date", "payable_date"},
        ),
        "unit_splits": ({"old_symbol", "old_cusip", "old_rate", "new_symbol", "new_cusip",
                         "new_rate", "alternate_symbol", "alternate_cusip", "alternate_rate",
                         "effective_date"}, {"payable_date", "currency", "isin", "old_isin",
                                            "new_isin", "alternate_isin"}),
        "stock_dividends": ({"symbol", "cusip", "rate", "ex_date"},
                            {"currency", "isin", "record_date", "payable_date"}),
        "spin_offs": ({"source_symbol", "source_cusip", "source_rate", "new_symbol", "new_cusip",
                       "new_rate", "ex_date"}, {"currency", "isin", "record_date", "payable_date",
                                                  "due_bill_redemption_date", "source_isin",
                                                  "new_isin"}),
        "cash_mergers": ({"acquiree_symbol", "acquiree_cusip", "rate", "effective_date"},
                         {"acquirer_symbol", "acquirer_cusip", "acquirer_isin", "acquiree_isin",
                          "currency", "payable_date"}),
        "stock_mergers": ({"acquirer_symbol", "acquirer_cusip", "acquirer_rate", "acquiree_symbol",
                           "acquiree_cusip", "acquiree_rate", "effective_date"},
                          {"acquirer_isin", "acquiree_isin", "currency", "payable_date"}),
        "stock_and_cash_mergers": ({"acquirer_symbol", "acquirer_cusip", "acquirer_rate",
                                    "acquiree_symbol", "acquiree_cusip", "acquiree_rate",
                                    "cash_rate", "effective_date"},
                                   {"acquirer_isin", "acquiree_isin", "currency", "payable_date"}),
        "redemptions": ({"symbol", "cusip", "rate"}, {"currency", "isin", "payable_date"}),
        "name_changes": ({"old_symbol", "old_cusip", "new_symbol", "new_cusip"},
                         {"old_isin", "new_isin", "currency"}),
        "worthless_removals": ({"symbol", "cusip"}, {"currency", "isin"}),
        "rights_distributions": (
            {"source_symbol", "source_cusip", "new_symbol", "new_cusip", "rate", "ex_date"},
            {
                "currency", "record_date", "payable_date", "expiration_date",
                "source_isin", "new_isin",
            },
        ),
        "partial_calls": ({"symbol"}, {"cusip", "isin", "currency", "ex_date", "record_date",
                                       "payable_date", "results_publication_date", "price",
                                       "lottery_date", "lottery_type", "dividend_rate"}),
        "reorganizations": (set(), {"symbol", "old_symbol", "new_symbol", "source_symbol",
                                    "acquirer_symbol", "acquiree_symbol", "cusip", "old_cusip",
                                    "new_cusip", "source_cusip", "effective_date", "ex_date",
                                    "payable_date", "currency", "isin", "sub_type"}),
        "capital_gains_distributions": ({"symbol", "cusip", "ex_date"},
                                       {"currency", "isin", "record_date", "payable_date",
                                        "long_term_rate", "short_term_rate"}),
    }
    _ACTION_COMMON_FIELDS = {"id", "process_date"}
    _ACTION_OPTIONAL_FIELDS = {
        "currency", "isin", "sub_type", "record_date", "payable_date", "due_bill_on_date",
        "due_bill_off_date", "due_bill_redemption_date", "effective_date", "ex_date",
        "expiration_date",
        "old_isin", "new_isin", "source_isin", "acquirer_isin", "acquiree_isin",
        "alternate_isin", "results_publication_date", "lottery_date", "lottery_type",
        "price", "dividend_rate", "long_term_rate", "short_term_rate",
        "new_cusip", "old_cusip", "source_cusip", "acquirer_cusip", "acquiree_cusip",
        "cusip", "old_rate", "new_rate", "alternate_rate", "source_rate", "acquirer_rate",
        "acquiree_rate", "cash_rate", "rate", "special", "foreign", "alternate_cusip",
    }

    def __init__(self, api_key: str, secret_key: str, *, feed: str = "iex") -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Alpaca API key must not be empty")
        if not isinstance(secret_key, str) or not secret_key.strip():
            raise ValueError("Alpaca secret key must not be empty")
        if not isinstance(feed, str) or feed not in self._FEEDS:
            raise ValueError("unsupported Alpaca market-data feed")
        self._api_key = api_key.strip()
        self._secret_key = secret_key.strip()
        self._feed = feed

    @classmethod
    def validate_request_window(
        cls, end: date, feed: str, *, now: datetime | None = None
    ) -> None:
        if not isinstance(end, date) or isinstance(end, datetime):
            raise ValueError("end must be a date")
        if not isinstance(feed, str) or feed not in cls._FEEDS:
            raise ValueError("unsupported Alpaca market-data feed")
        if now is not None and not isinstance(now, datetime):
            raise ValueError("current time must be a datetime")
        current = datetime.now(timezone.utc) if now is None else now
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("current time must be timezone-aware")
        current_utc = current.astimezone(timezone.utc)
        requested_end = datetime.combine(
            end, datetime_time(23, 59, 59), tzinfo=timezone.utc
        )
        if requested_end > current_utc:
            raise ValueError("Alpaca daily range end must be in the past")
        if feed == "sip" and requested_end > current_utc - timedelta(minutes=15):
            raise ValueError("Alpaca historical SIP range end must be at least 15 minutes old")

    def get_daily(self, symbol: str, start: date, end: date) -> tuple[DailyOHLCV, ...]:
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")
        self.validate_request_window(end, self._feed)

        raw_bars = self._get_daily_bars(ticker, start, end, "raw")
        adjusted_bars = self._get_daily_bars(ticker, start, end, "all")
        if raw_bars.keys() != adjusted_bars.keys():
            raise ValueError("Alpaca raw and adjusted bars have different sessions")
        license_text = _alpaca_provenance_label(self._feed, "all")
        bars = {}
        for session, raw in raw_bars.items():
            adjusted = adjusted_bars[session]
            bars[session] = replace(
                raw,
                adjusted_open=adjusted.open,
                adjusted_high=adjusted.high,
                adjusted_low=adjusted.low,
                adjusted_close=adjusted.close,
                adjusted_volume=adjusted.volume,
                license=license_text,
            )
        actions = self._get_corporate_actions(ticker, start, end)
        for session, (dividend_cash, split_factor, events) in actions.items():
            if session not in bars:
                raise ValueError("Alpaca corporate action has no matching raw bar session")
            bars[session] = replace(
                bars[session], dividend_cash=dividend_cash, split_factor=split_factor,
                corporate_action_events=events,
            )
        retrieved_at = _utc_now()
        return tuple(
            sorted(
                (replace(bar, retrieved_at=retrieved_at) for bar in bars.values()),
                key=lambda bar: bar.session,
            )
        )

    def _get_daily_bars(
        self, ticker: str, start: date, end: date, adjustment: str
    ) -> dict[date, DailyOHLCV]:
        bars: dict[date, DailyOHLCV] = {}
        page_token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            query = {
                "timeframe": "1Day",
                "start": f"{start.isoformat()}T00:00:00Z",
                "end": f"{end.isoformat()}T23:59:59Z",
                "adjustment": adjustment,
                "feed": self._feed,
                "currency": "USD",
                "limit": "10000",
            }
            if page_token is not None:
                query["page_token"] = page_token
            request = Request(
                self._ENDPOINT.format(symbol=ticker) + "?" + urlencode(query),
            )
            request.add_unredirected_header("APCA-API-KEY-ID", self._api_key)
            request.add_unredirected_header("APCA-API-SECRET-KEY", self._secret_key)
            try:
                with urlopen(request, timeout=30) as response:
                    payload = json.loads(response.read())
            except Exception:
                raise RuntimeError("Alpaca market-data request failed") from None
            if (
                not isinstance(payload, dict)
                or set(payload) - {"bars", "next_page_token", "symbol", "currency"}
                or not {"bars", "next_page_token", "symbol"}.issubset(payload)
                or payload["symbol"] != ticker
                or ("currency" in payload and payload["currency"] != "USD")
                or not isinstance(payload["bars"], list)
            ):
                raise ValueError("invalid Alpaca response")
            try:
                for record in payload["bars"]:
                    if (
                        not isinstance(record, dict)
                        or not self._BAR_FIELDS.issubset(record)
                        or set(record) - self._BAR_FIELDS
                    ):
                        raise ValueError
                    timestamp = record["t"]
                    if not isinstance(timestamp, str):
                        raise ValueError
                    # fromisoformat truncates fractional seconds beyond microseconds.
                    if re.search(r"[.,]\d{6}0*[1-9]", timestamp):
                        raise ValueError
                    parsed_time = datetime.fromisoformat(
                        timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp
                    )
                    if parsed_time.tzinfo is None:
                        raise ValueError
                    new_york_time = parsed_time.astimezone(_NEW_YORK_TIMEZONE)
                    if new_york_time.time() != datetime_time.min:
                        raise ValueError
                    session = new_york_time.date()
                    if not start <= session <= end or session in bars:
                        raise ValueError
                    values = (record["o"], record["h"], record["l"], record["c"], record["v"])
                    if any(
                        not isinstance(value, (int, float)) or isinstance(value, bool)
                        for value in values
                    ):
                        raise ValueError
                    if any(
                        not isinstance(record[name], int)
                        or isinstance(record[name], bool)
                        or not 0 <= record[name] <= 2**63 - 1
                        for name in ("v", "n")
                    ):
                        raise ValueError
                    if not _finite_number(record["vw"]):
                        raise ValueError
                    bars[session] = DailyOHLCV(
                        ticker,
                        session,
                        *map(float, values),
                        provider="Alpaca",
                        license=_alpaca_provenance_label(self._feed, adjustment),
                        data_origin="provider_api",
                        corporate_actions_status="snapshot",
                    )
            except (TypeError, ValueError, OverflowError):
                raise ValueError("invalid Alpaca daily record") from None
            next_token = payload["next_page_token"]
            if next_token is None:
                break
            if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                raise ValueError("invalid Alpaca pagination token")
            seen_tokens.add(next_token)
            page_token = next_token
        return bars

    def _get_corporate_actions(
        self, ticker: str, start: date, end: date
    ) -> dict[date, tuple[float, float, tuple[CorporateActionEvent, ...]]]:
        actions_endpoint = self._ACTIONS_ENDPOINT
        query = {
            "symbols": ticker,
            # Fetch all process dates; the API interval is not the requested ex-date interval.
            "start": date.min.isoformat(),
            "end": datetime.now(timezone.utc).date().isoformat(),
            "data_quality": "complete",
            "sort": "asc",
            "limit": "1000",
        }
        revisions: dict[str, str] = {}
        by_session: dict[date, list[Decimal]] = {}
        events_by_session: dict[date, list[CorporateActionEvent]] = {}
        page_token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            page_query = dict(query)
            if page_token is not None:
                page_query["page_token"] = page_token
            request = Request(
                actions_endpoint + "?" + urlencode(page_query),
            )
            request.add_unredirected_header("APCA-API-KEY-ID", self._api_key)
            request.add_unredirected_header("APCA-API-SECRET-KEY", self._secret_key)
            try:
                with urlopen(request, timeout=30) as response:
                    payload = json.loads(response.read())
            except Exception:
                raise RuntimeError("Alpaca corporate-actions request failed") from None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"corporate_actions", "next_page_token"}
                or not isinstance(payload["corporate_actions"], dict)
            ):
                raise ValueError("invalid Alpaca corporate-actions response")
            try:
                for action_type, records in payload["corporate_actions"].items():
                    if not isinstance(records, list):
                        raise ValueError
                    if action_type not in self._ACTION_FIELDS and not records:
                        continue
                    for record in records:
                        if not isinstance(record, dict):
                            raise ValueError
                        supported = action_type in {
                            "cash_dividends",
                            "forward_splits",
                            "reverse_splits",
                            "capital_gains_distributions",
                        }
                        if supported:
                            required, optional = self._ACTION_FIELDS[action_type]
                        else:
                            required, optional = set(), set()
                        required = required | self._ACTION_COMMON_FIELDS
                        optional = optional | self._ACTION_OPTIONAL_FIELDS
                        if not required.issubset(record) or (
                            supported and set(record) - required - optional
                        ):
                            raise ValueError
                        event_id = record["id"]
                        if not isinstance(event_id, str):
                            raise ValueError
                        event_id = str(UUID(event_id))
                        fingerprint = json.dumps(
                            record, sort_keys=True, separators=(",", ":"), allow_nan=False
                        )
                        if event_id in revisions:
                            if revisions[event_id] != fingerprint:
                                raise ValueError("revised duplicate")
                            raise ValueError("duplicate event")
                        revisions[event_id] = fingerprint
                        process_date = record["process_date"]
                        if date.fromisoformat(process_date).isoformat() != process_date:
                            raise ValueError
                        fields_to_validate = (
                            required | optional
                            if supported
                            else {
                                name
                                for name in record
                                if name == "process_date"
                                or name.endswith(("_date", "_symbol"))
                                or name == "symbol"
                            }
                        )
                        for name in fields_to_validate:
                            value = record.get(name)
                            if value is None:
                                if name in required:
                                    raise ValueError
                                continue
                            if name.endswith("_date") or name == "process_date":
                                if date.fromisoformat(value).isoformat() != value:
                                    raise ValueError
                            elif name in {"special", "foreign"}:
                                if not isinstance(value, bool):
                                    raise ValueError
                            elif name.endswith("_rate") or name in {"rate", "price"}:
                                number = Decimal(str(value))
                                if not number.is_finite():
                                    raise ValueError
                            elif name in {"currency", "sub_type", "lottery_type"} or name.endswith(
                                ("symbol", "cusip", "isin")
                            ):
                                if not isinstance(value, str):
                                    raise ValueError
                        if supported:
                            primary = _symbol(record["symbol"])
                            new_symbol = record.get("new_symbol", "")
                            post_split = primary if new_symbol == "" else _symbol(new_symbol)
                            if ticker not in (primary, post_split):
                                continue
                            event_dates = {
                                record[field]
                                for field in ("ex_date", "effective_date")
                                if record.get(field) is not None
                            }
                            if len(event_dates) != 1:
                                raise ValueError(
                                    "supported action has no unambiguous effective date"
                                )
                            effective = date.fromisoformat(event_dates.pop())
                            if not start <= effective <= end:
                                continue
                            if primary != post_split:
                                raise ValueError("unsupported symbol-changing reverse split")
                        else:
                            involved = {
                                _symbol(value)
                                for name, value in record.items()
                                if (name == "symbol" or name.endswith("_symbol"))
                                and value is not None
                            }
                            # Unsupported event types may expose both dates; either
                            # interval overlap must fail closed.
                            event_dates = [
                                date.fromisoformat(record[field])
                                for field in ("ex_date", "effective_date")
                                if record.get(field) is not None
                            ]
                            if event_dates and not any(start <= day <= end for day in event_dates):
                                continue
                            if action_type == "reorganizations":
                                movements = record.get("stock_movements", [])
                                if not isinstance(movements, list):
                                    raise ValueError
                                for movement in movements:
                                    if not isinstance(movement, dict) or not isinstance(
                                        movement.get("symbol"), str
                                    ):
                                        raise ValueError
                                    involved.add(_symbol(movement["symbol"]))
                            if involved and ticker not in involved:
                                continue
                            if not event_dates:
                                # process_date is API availability, not event timing.
                                raise ValueError("unsupported action has no effective date")
                            raise ValueError("unsupported corporate action")
                        if action_type in {
                            "cash_dividends", "capital_gains_distributions"
                        } and record.get("currency") != "USD":
                            raise ValueError("unsupported cash-distribution currency")
                        if action_type == "cash_dividends":
                            cash = Decimal(str(record["rate"]))
                            factor = Decimal(1)
                        elif action_type == "capital_gains_distributions":
                            rates = [
                                Decimal(str(record[name]))
                                for name in ("long_term_rate", "short_term_rate")
                                if record.get(name) is not None
                            ]
                            if not rates or any(not rate.is_finite() or rate < 0 for rate in rates):
                                raise ValueError("invalid capital-gains distribution rates")
                            # The ledger records gross cash; the event keeps its original type.
                            cash = sum(rates, Decimal(0))
                            factor = Decimal(1)
                        elif action_type in {"forward_splits", "reverse_splits"}:
                            cash = Decimal(0)
                            old_rate = Decimal(str(record["old_rate"]))
                            new_rate = Decimal(str(record["new_rate"]))
                            if old_rate <= 0 or new_rate <= 0:
                                raise ValueError
                            factor = new_rate / old_rate
                        else:
                            raise ValueError("unsupported corporate action")
                        if (
                            not cash.is_finite()
                            or cash < 0
                            or not factor.is_finite()
                            or factor <= 0
                        ):
                            raise ValueError
                        by_session.setdefault(effective, [Decimal(0), Decimal(1)])
                        by_session[effective][0] += cash
                        by_session[effective][1] *= factor
                        events_by_session.setdefault(effective, []).append(
                            CorporateActionEvent(
                                event_id,
                                action_type,
                                date.fromisoformat(process_date),
                                effective,
                                hashlib.sha256(fingerprint.encode("utf-8")).hexdigest(),
                            )
                        )
            except (
                KeyError,
                TypeError,
                ValueError,
                InvalidOperation,
                OverflowError,
                ZeroDivisionError,
            ):
                raise ValueError("invalid or ambiguous Alpaca corporate-action record") from None
            next_token = payload["next_page_token"]
            if next_token is None:
                break
            if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                raise ValueError("invalid Alpaca corporate-actions pagination token")
            seen_tokens.add(next_token)
            page_token = next_token
        return {
            session: (
                float(values[0]),
                float(values[1]),
                tuple(sorted(events_by_session[session], key=lambda event: event.event_id)),
            )
            for session, values in by_session.items()
        }
