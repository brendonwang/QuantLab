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
from .covariance import estimate_5d_covariance, estimate_5d_covariance_with_inputs
from .data_quality import (
    DailyDataQualityReport,
    IntervalCompletenessEvidence,
    check_daily_data_quality,
    verify_complete_daily_interval,
)
from .events import (
    OptimizerDiagnostics,
    RebalanceEvent,
    SymbolSignal,
    build_rebalance_events,
    weekly_rebalance_sessions,
)
from .features import FEATURE_COLUMNS, build_point_in_time_features
from .inference import infer_five_session_return_series, infer_five_session_returns
from .ingestion import ingest_daily
from .labels import five_session_forward_return
from .ledger import CorporateActionEntry, LedgerEntry, PortfolioLedger
from .lightgbm_regression import LightGBMRegressor
from .market_data import (
    AlpacaMarketDataProvider,
    CorporateActionEvent,
    CsvDailyMarketDataProvider,
    DailyOHLCV,
    FixtureMarketDataProvider,
    Instrument,
    TiingoMarketDataProvider,
    Universe,
)
from .model_bundle import MAX_MODEL_BUNDLE_BYTES, export_model_bundle, load_model_bundle
from .model_evaluation import (
    ModelComparisonReport,
    ModelFoldMetrics,
    ModelRobustnessSummary,
    compare_walk_forward_predictions,
)
from .model_importance import model_feature_importance
from .model_search import (
    HyperparameterSearchResult,
    SearchTrial,
    bounded_hyperparameter_search,
    normalize_hyperparameter_candidates,
)
from .model_store import ModelBundleStore
from .optimizer import PortfolioConstraints, PortfolioTargets, optimize_portfolio
from .orders import SimulatedMarketOrder, SimulatedOrderFill, simulate_market_order_fill
from .performance import BacktestPerformance, EquityPoint, PerformanceMetrics, analyze_backtest
from .portfolio_inputs import (
    OPTIMIZATION_HORIZON_SESSIONS,
    CovarianceEstimate,
    ExpectedReturns,
    average_daily_dollar_volume,
)
from .preprocessing import FeatureStandardizer
from .ridge import RidgeRegressor
from .risk import PendingOrder, PreTradeRiskContext, evaluate_pretrade_risk
from .storage import ParquetMarketDataStore
from .strategies import momentum_baseline_predictions
from .synthetic import (
    is_verified_synthetic_bar,
    synthetic_daily_bars,
    verifiable_synthetic_daily_bars,
)
from .temporal_split import (
    LABEL_PURGE_SESSIONS,
    MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE,
    MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE,
    PurgedTemporalSplit,
    WalkForwardFold,
    WalkForwardValidation,
    purged_temporal_split,
    purged_walk_forward_splits,
)
from .training_job import load_training_job_bundle, make_training_job_bundle, validate_training_job
from .training_run import (
    make_synthetic_training_dataset_manifest,
    make_training_dataset_manifest,
    run_hyperparameter_search,
    run_training_job,
    run_walk_forward_comparison,
    write_observation_history,
)
from .transaction_costs import TransactionCostEstimate, TransactionCostModel
from .universes import (
    DEFAULT_ETF_ELIGIBILITY_RULE,
    DEFAULT_ETF_ELIGIBILITY_SOURCE,
    DEFAULT_ETF_INSTRUMENTS,
    DEFAULT_ETF_MAX_WEIGHT,
    DEFAULT_ETF_UNIVERSE_ID,
    DEFAULT_ETF_UNIVERSE_NAME,
    DEFAULT_ETF_UNIVERSE_NOTE,
    DEFAULT_ETF_UNIVERSE_VERSION,
    default_etf_symbols_for_session,
    default_etf_universe_snapshot,
)

__all__ = [
    "CsvDailyMarketDataProvider",
    "CorporateActionEvent",
    "DailyOHLCV",
    "AlpacaMarketDataProvider",
    "DailyBacktestSnapshot",
    "HistoricalBacktestResult",
    "run_historical_backtest",
    "BacktestArtifactStore",
    "input_bars_sha256",
    "BacktestPerformance",
    "EquityPoint",
    "PerformanceMetrics",
    "OptimizerDiagnostics",
    "analyze_backtest",
    "CorporateActionEntry",
    "TransactionCostEstimate",
    "TransactionCostModel",
    "LedgerEntry",
    "PortfolioLedger",
    "SimulatedMarketOrder",
    "SimulatedOrderFill",
    "simulate_market_order_fill",
    "OPTIMIZATION_HORIZON_SESSIONS",
    "ExpectedReturns",
    "CovarianceEstimate",
    "average_daily_dollar_volume",
    "PortfolioTargets",
    "PortfolioConstraints",
    "optimize_portfolio",
    "is_xnys_session",
    "next_xnys_session",
    "previous_xnys_session",
    "xnys_sessions",
    "estimate_5d_covariance",
    "estimate_5d_covariance_with_inputs",
    "DailyDataQualityReport",
    "IntervalCompletenessEvidence",
    "FixtureMarketDataProvider",
    "Instrument",
    "ingest_daily",
    "TiingoMarketDataProvider",
    "ParquetMarketDataStore",
    "synthetic_daily_bars",
    "is_verified_synthetic_bar",
    "verifiable_synthetic_daily_bars",
    "Universe",
    "five_session_forward_return",
    "check_daily_data_quality",
    "verify_complete_daily_interval",
    "build_point_in_time_features",
    "infer_five_session_returns",
    "infer_five_session_return_series",
    "FEATURE_COLUMNS",
    "FeatureStandardizer",
    "RidgeRegressor",
    "PendingOrder",
    "PreTradeRiskContext",
    "evaluate_pretrade_risk",
    "LightGBMRegressor",
    "HyperparameterSearchResult",
    "SearchTrial",
    "bounded_hyperparameter_search",
    "normalize_hyperparameter_candidates",
    "export_model_bundle",
    "load_model_bundle",
    "MAX_MODEL_BUNDLE_BYTES",
    "ModelBundleStore",
    "ModelComparisonReport",
    "ModelFoldMetrics",
    "ModelRobustnessSummary",
    "compare_walk_forward_predictions",
    "model_feature_importance",
    "momentum_baseline_predictions",
    "EqualWeightTargets",
    "equal_weight_targets",
    "RebalanceEvent",
    "SymbolSignal",
    "build_rebalance_events",
    "weekly_rebalance_sessions",
    "PurgedTemporalSplit",
    "LABEL_PURGE_SESSIONS",
    "MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE",
    "MIN_VALIDATION_TO_NEXT_PARTITION_SIGNAL_INDEX_DISTANCE",
    "WalkForwardFold",
    "WalkForwardValidation",
    "purged_temporal_split",
    "purged_walk_forward_splits",
    "load_training_job_bundle",
    "make_training_job_bundle",
    "validate_training_job",
    "make_training_dataset_manifest",
    "make_synthetic_training_dataset_manifest",
    "write_observation_history",
    "run_hyperparameter_search",
    "run_training_job",
    "run_walk_forward_comparison",
    "DEFAULT_ETF_ELIGIBILITY_SOURCE",
    "DEFAULT_ETF_ELIGIBILITY_RULE",
    "DEFAULT_ETF_INSTRUMENTS",
    "DEFAULT_ETF_MAX_WEIGHT",
    "DEFAULT_ETF_UNIVERSE_ID",
    "DEFAULT_ETF_UNIVERSE_NAME",
    "DEFAULT_ETF_UNIVERSE_NOTE",
    "DEFAULT_ETF_UNIVERSE_VERSION",
    "default_etf_universe_snapshot",
    "default_etf_symbols_for_session",
]
