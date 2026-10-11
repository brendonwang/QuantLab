"""Small validated market-data contracts and deterministic fixtures."""

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from typing import Iterable


def _symbol(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or not value.isascii()
        or not value.replace(".", "").replace("-", "").isalnum()
    ):
        raise ValueError("symbol must be a non-empty ASCII ticker")
    return value.upper()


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

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _symbol(self.symbol))
        if not isinstance(self.session, date) or isinstance(self.session, datetime):
            raise ValueError("session must be a date")
        prices = (self.open, self.high, self.low, self.close)
        if not all(isfinite(value) and value > 0 for value in prices):
            raise ValueError("OHLC prices must be finite and positive")
        if self.high < max(self.open, self.low, self.close) or self.low > min(
            self.open, self.high, self.close
        ):
            raise ValueError("OHLC values are inconsistent")
        if not isfinite(self.volume) or self.volume < 0:
            raise ValueError("volume must be finite and nonnegative")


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
