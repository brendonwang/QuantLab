"""Small validated market-data contracts and deterministic fixtures."""

import csv
import json
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Iterable
from urllib.parse import urlencode
from urllib.request import Request, urlopen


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


class CsvDailyMarketDataProvider:
    """Reads validated daily bars from a caller-supplied local CSV file."""

    _REQUIRED_COLUMNS = {
        "session", "symbol", "open", "high", "low", "close", "volume"
    }
    _OPTIONAL_COLUMNS = {
        "adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close",
        "adjusted_volume", "dividend_cash", "split_factor",
    }

    def __init__(self, path: str | Path, *, provider: str, license: str) -> None:
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider label must not be empty")
        if not isinstance(license, str) or not license.strip():
            raise ValueError("license label must not be empty")
        self.path = Path(path)
        self.provider = provider.strip()
        self.license = license.strip()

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
        try:
            with self.path.open(newline="", encoding="utf-8-sig") as source:
                rows = csv.DictReader(source)
                columns = rows.fieldnames or []
                if (
                    len(columns) != len(set(columns))
                    or not self._REQUIRED_COLUMNS.issubset(columns)
                    or set(columns) - self._REQUIRED_COLUMNS - self._OPTIONAL_COLUMNS
                ):
                    raise ValueError("invalid daily-bars CSV headers")
                for row in rows:
                    if None in row or any(row.get(name) is None for name in self._REQUIRED_COLUMNS):
                        raise ValueError("invalid daily-bars CSV row")
                    session_text = row["session"]
                    session = date.fromisoformat(session_text)
                    if session.isoformat() != session_text:
                        raise ValueError("invalid daily-bars CSV session")
                    row_symbol = _symbol(row["symbol"])
                    key = (row_symbol, session)
                    if key in seen:
                        raise ValueError("duplicate daily-bars CSV row")
                    seen.add(key)

                    def number(name: str, default: float | None = None) -> float | None:
                        value = row.get(name) or ""
                        return default if value == "" else float(value)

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
                    )
                    if row_symbol == ticker and start <= session <= end:
                        bars.append(bar)
        except (OSError, csv.Error, KeyError, TypeError, ValueError, OverflowError) as error:
            if isinstance(error, ValueError) and str(error).startswith(
                ("invalid daily-bars", "duplicate daily-bars")
            ):
                raise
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
                )
                bars.append(bar)
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("invalid Tiingo daily record") from None
        bars.sort(key=lambda bar: bar.session)
        if len({bar.session for bar in bars}) != len(bars):
            raise ValueError("duplicate Tiingo daily record")
        return tuple(bars)


class AlpacaMarketDataProvider:
    """Fetch raw daily bars; corporate actions and retention rights need separate review."""

    _ENDPOINT = "https://data.alpaca.markets/v2/stocks/{symbol}/bars"
    _FEEDS = frozenset({"iex", "sip", "boats", "overnight"})
    _BAR_FIELDS = frozenset({"t", "o", "h", "l", "c", "v", "n", "vw"})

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

        bars: list[DailyOHLCV] = []
        sessions: set[date] = set()
        page_token: str | None = None
        seen_tokens: set[str] = set()
        while True:
            query = {
                "timeframe": "1Day",
                "start": f"{start.isoformat()}T00:00:00Z",
                "end": f"{end.isoformat()}T23:59:59Z",
                "adjustment": "raw",
                "feed": self._feed,
                "limit": "10000",
            }
            if page_token is not None:
                query["page_token"] = page_token
            request = Request(
                self._ENDPOINT.format(symbol=ticker) + "?" + urlencode(query),
                headers={
                    "APCA-API-KEY-ID": self._api_key,
                    "APCA-API-SECRET-KEY": self._secret_key,
                },
            )
            try:
                with urlopen(request, timeout=30) as response:
                    payload = json.loads(response.read())
            except Exception:
                raise RuntimeError("Alpaca market-data request failed") from None
            if (
                not isinstance(payload, dict)
                or set(payload) != {"bars", "next_page_token"}
                or not isinstance(payload["bars"], list)
            ):
                raise ValueError("invalid Alpaca response")
            try:
                for record in payload["bars"]:
                    if (
                        not isinstance(record, dict)
                        or not {"t", "o", "h", "l", "c", "v"}.issubset(record)
                        or set(record) - self._BAR_FIELDS
                    ):
                        raise ValueError
                    timestamp = record["t"]
                    if not isinstance(timestamp, str):
                        raise ValueError
                    parsed_time = datetime.fromisoformat(
                        timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp
                    )
                    if parsed_time.tzinfo is None:
                        raise ValueError
                    session = parsed_time.date()
                    if not start <= session <= end or session in sessions:
                        raise ValueError
                    values = (record["o"], record["h"], record["l"], record["c"], record["v"])
                    if any(
                        not isinstance(value, (int, float)) or isinstance(value, bool)
                        for value in values
                    ):
                        raise ValueError
                    if "n" in record and (
                        not isinstance(record["n"], int) or isinstance(record["n"], bool)
                    ):
                        raise ValueError
                    if "vw" in record and (
                        not isinstance(record["vw"], (int, float)) or isinstance(record["vw"], bool)
                    ):
                        raise ValueError
                    bars.append(
                        DailyOHLCV(
                            ticker,
                            session,
                            *map(float, values),
                            provider="Alpaca",
                            license=f"Alpaca historical bars feed={self._feed}; rights unverified",
                            data_origin="provider_api",
                        )
                    )
                    sessions.add(session)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("invalid Alpaca daily record") from None
            next_token = payload["next_page_token"]
            if next_token is None:
                break
            if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                raise ValueError("invalid Alpaca pagination token")
            seen_tokens.add(next_token)
            page_token = next_token
        return tuple(sorted(bars, key=lambda bar: bar.session))
