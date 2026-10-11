"""Small shared primitives for QuantLab."""

from .allocation import EqualWeightTargets, equal_weight_targets
from .backtest import (
    DailyBacktestSnapshot,
    HistoricalBacktestResult,
    run_historical_backtest,
)
from .backtest_store import BacktestArtifactStore, input_bars_sha256
from .calendar import (
    is_xnys_session,
    next_xnys_session,
    previous_xnys_session,
    xnys_sessions,
)
from .data_quality import DailyDataQualityReport, check_daily_data_quality
from .events import (
    RebalanceEvent,
    SymbolSignal,
    build_rebalance_events,
    weekly_rebalance_sessions,
)
from .features import build_point_in_time_features
from .ingestion import ingest_daily
from .labels import five_session_forward_return
from .ledger import CorporateActionEntry, LedgerEntry, PortfolioLedger
from .market_data import (
    DailyOHLCV,
    FixtureMarketDataProvider,
    Instrument,
    TiingoMarketDataProvider,
    Universe,
)
from .orders import SimulatedMarketOrder, SimulatedOrderFill, simulate_market_order_fill
from .performance import BacktestPerformance, EquityPoint, PerformanceMetrics, analyze_backtest
from .storage import ParquetMarketDataStore
from .strategies import momentum_baseline_predictions
from .synthetic import synthetic_daily_bars
from .transaction_costs import TransactionCostEstimate, TransactionCostModel

__all__ = [
    "DailyOHLCV",
    "DailyBacktestSnapshot",
    "HistoricalBacktestResult",
    "run_historical_backtest",
    "BacktestArtifactStore",
    "input_bars_sha256",
    "BacktestPerformance",
    "EquityPoint",
    "PerformanceMetrics",
    "analyze_backtest",
    "CorporateActionEntry",
    "TransactionCostEstimate",
    "TransactionCostModel",
    "LedgerEntry",
    "PortfolioLedger",
    "SimulatedMarketOrder",
    "SimulatedOrderFill",
    "simulate_market_order_fill",
    "is_xnys_session",
    "next_xnys_session",
    "previous_xnys_session",
    "xnys_sessions",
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
    "build_point_in_time_features",
    "momentum_baseline_predictions",
    "EqualWeightTargets",
    "equal_weight_targets",
    "RebalanceEvent",
    "SymbolSignal",
    "build_rebalance_events",
    "weekly_rebalance_sessions",
]
