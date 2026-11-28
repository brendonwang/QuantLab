"""Versioned, point-in-time instrument universes."""

from dataclasses import dataclass
from datetime import date, datetime

from .calendar import is_xnys_session

DEFAULT_ETF_UNIVERSE_ID = "core-etfs-v1"
DEFAULT_ETF_UNIVERSE_VERSION = 1
DEFAULT_ETF_UNIVERSE_NAME = "QuantLab Core ETF Universe v1"
DEFAULT_ETF_ELIGIBILITY_SOURCE = "QuantLab core ETFs v1 issuer inception dates"
DEFAULT_ETF_ELIGIBILITY_RULE = "XNYS sessions on or after each issuer-reported inception date"
DEFAULT_ETF_UNIVERSE_NOTE = (
    "Fixed curated ETF set; no claim of delisted-ETF history or survivorship-free coverage."
)
DEFAULT_ETF_MAX_WEIGHT = 0.20


@dataclass(frozen=True)
class ETFUniverseInstrument:
    symbol: str
    name: str
    inception_date: date
    source_url: str


DEFAULT_ETF_INSTRUMENTS = (
    ETFUniverseInstrument(
        "SPY", "SPDR S&P 500 ETF Trust", date(1993, 1, 22),
        "https://www.ssga.com/us/en/intermediary/etfs/state-street-spdr-sp-500-etf-trust-spy",
    ),
    ETFUniverseInstrument(
        "IWM", "iShares Russell 2000 ETF", date(2000, 5, 22),
        "https://www.ishares.com/us/products/239710/ishares-russell-2000-etf",
    ),
    ETFUniverseInstrument(
        "EFA", "iShares MSCI EAFE ETF", date(2001, 8, 14),
        "https://www.ishares.com/us/products/239623/ishares-msci-eafe-etf",
    ),
    ETFUniverseInstrument(
        "EEM", "iShares MSCI Emerging Markets ETF", date(2003, 4, 7),
        "https://www.ishares.com/us/products/239637/ishares-msci-emerging-markets-etf-eem",
    ),
    ETFUniverseInstrument(
        "TLT", "iShares 20+ Year Treasury Bond ETF", date(2002, 7, 22),
        "https://www.ishares.com/us/products/239454/ishares-20-year-treasury-bond-etf",
    ),
    ETFUniverseInstrument(
        "AGG", "iShares Core U.S. Aggregate Bond ETF", date(2003, 9, 22),
        "https://www.ishares.com/us/products/239458/ishares-core-u-s-aggregate-bond-etf-agg",
    ),
)


def default_etf_universe_snapshot() -> dict[str, object]:
    """Return the canonical, auditable metadata for the versioned default universe."""
    return {
        "universe_id": DEFAULT_ETF_UNIVERSE_ID,
        "version": DEFAULT_ETF_UNIVERSE_VERSION,
        "name": DEFAULT_ETF_UNIVERSE_NAME,
        "eligibility_source": DEFAULT_ETF_ELIGIBILITY_SOURCE,
        "eligibility_rule": DEFAULT_ETF_ELIGIBILITY_RULE,
        "default_max_weight": DEFAULT_ETF_MAX_WEIGHT,
        "instruments": [
            {
                "symbol": instrument.symbol,
                "name": instrument.name,
                "inception_date": instrument.inception_date.isoformat(),
                "source_url": instrument.source_url,
            }
            for instrument in DEFAULT_ETF_INSTRUMENTS
        ],
        "note": DEFAULT_ETF_UNIVERSE_NOTE,
    }


def default_etf_symbols_for_session(session: date) -> tuple[str, ...]:
    """Return default ETF members on an XNYS session from their inception onward."""
    if (
        not isinstance(session, date)
        or isinstance(session, datetime)
        or not is_xnys_session(session)
    ):
        raise ValueError("session must be an XNYS date")
    return tuple(
        sorted(
            instrument.symbol
            for instrument in DEFAULT_ETF_INSTRUMENTS
            if instrument.inception_date <= session
        )
    )
