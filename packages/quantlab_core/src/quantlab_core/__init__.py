"""Small shared primitives for QuantLab."""

from .data_quality import DailyDataQualityReport, check_daily_data_quality
from .ingestion import ingest_daily
from .labels import five_session_forward_return
from .market_data import (
    DailyOHLCV,
    FixtureMarketDataProvider,
    Instrument,
    TiingoMarketDataProvider,
    Universe,
)
from .storage import ParquetMarketDataStore
from .synthetic import synthetic_daily_bars

__all__ = [
    "DailyOHLCV",
    "DailyDataQualityReport",
    "FixtureMarketDataProvider",
    "Instrument",
    "ingest_daily",
    "TiingoMarketDataProvider",
    "ParquetMarketDataStore",
    "synthetic_daily_bars",
    "Universe",
    "five_session_forward_return",
    "check_daily_data_quality",
]
