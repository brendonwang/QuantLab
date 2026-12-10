import errno
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import traceback
import zipfile
import zlib
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from datetime import time as datetime_time
from functools import wraps
from importlib.metadata import version
from math import floor, fsum, isclose, isfinite, nextafter, sqrt
from pathlib import Path
from threading import Event, Lock, RLock, Thread
from typing import Any, Callable, Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo

import polars as pl
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError, model_validator
from quantlab_core import (
    DEFAULT_ETF_ELIGIBILITY_SOURCE,
    DEFAULT_ETF_UNIVERSE_ID,
    DEFAULT_ETF_UNIVERSE_VERSION,
    FEATURE_COLUMNS,
    MAX_MODEL_BUNDLE_BYTES,
    MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE,
    AlpacaMarketDataProvider,
    BacktestArtifactStore,
    CsvDailyMarketDataProvider,
    ExpectedReturns,
    ModelBundleStore,
    OptimizerDiagnostics,
    ParquetMarketDataStore,
    PendingOrder,
    PortfolioConstraints,
    PortfolioLedger,
    PreTradeRiskContext,
    RebalanceEvent,
    SimulatedMarketOrder,
    SimulatedOrderFill,
    SymbolSignal,
    TiingoMarketDataProvider,
    TransactionCostModel,
    analyze_backtest,
    average_daily_dollar_volume,
    build_point_in_time_features,
    build_rebalance_events,
    check_daily_data_quality,
    default_etf_symbols_for_session,
    default_etf_universe_snapshot,
    estimate_5d_covariance_with_inputs,
    evaluate_pretrade_risk,
    infer_five_session_return_series,
    infer_five_session_returns,
    ingest_daily,
    input_bars_sha256,
    is_xnys_session,
    load_model_bundle,
    load_training_job_bundle,
    make_training_job_bundle,
    model_feature_importance,
    momentum_baseline_predictions,
    next_xnys_session,
    optimize_portfolio,
    previous_xnys_session,
    run_historical_backtest,
    simulate_market_order_fill,
    verifiable_synthetic_daily_bars,
    weekly_rebalance_sessions,
    xnys_sessions,
)
from quantlab_core.market_data import (
    _alpaca_provenance_label,
    _CsvDailyMarketDataError,
    _symbol,
)
from quantlab_core.optimizer import _aggregate_sector_exposure
from quantlab_core.risk import MAX_SYMBOL_WEIGHT
from quantlab_core.synthetic import is_verified_synthetic_bar
from quantlab_core.training_run import _load_dataset_manifest
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    case,
    create_engine,
    delete,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from starlette.middleware.cors import CORSMiddleware

from app.alpaca import AlpacaError, AlpacaPaperBroker
from app.broker import (
    AccountSnapshot,
    Broker,
    ExecutionMode,
    MarketOrderRequest,
    OrderSnapshot,
    PositionSnapshot,
)
from app.config import Settings
from app.credentials import clear_credential, credential_status, get_credential, save_credential
from app.instance_lock import LockUnavailableError, advisory_lock

logger = logging.getLogger(__name__)
_NEW_YORK = ZoneInfo("America/New_York")


class Base(DeclarativeBase):
    pass


class Strategy(Base):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(String(2000))
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    versions: Mapped[list["StrategyVersion"]] = relationship(back_populates="strategy")


class StrategyVersion(Base):
    __tablename__ = "strategy_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    strategy: Mapped[Strategy] = relationship(back_populates="versions")


class BacktestJob(Base):
    __tablename__ = "backtest_jobs"
    __table_args__ = (Index("ix_backtest_jobs_status_id", "status", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(200))
    artifact_id: Mapped[str | None] = mapped_column(String(64))
    phase: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    completed_sessions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_sessions: Mapped[int | None] = mapped_column(Integer)


class MarketDataIngestionJob(Base):
    __tablename__ = "market_data_ingestion_jobs"
    __table_args__ = (Index("ix_market_data_ingestion_jobs_status_id", "status", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    start: Mapped[date] = mapped_column(Date, nullable=False)
    end: Mapped[date] = mapped_column(Date, nullable=False)
    refresh_existing: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rights_review: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(200))
    row_count: Mapped[int | None] = mapped_column(Integer)


class ExperimentRun(Base):
    __tablename__ = "experiment_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    model: Mapped[str] = mapped_column(String(24), nullable=False)
    target: Mapped[str] = mapped_column(String(40), nullable=False)
    train_start: Mapped[date] = mapped_column(Date, nullable=False)
    train_end: Mapped[date] = mapped_column(Date, nullable=False)
    validation_start: Mapped[date] = mapped_column(Date, nullable=False)
    validation_end: Mapped[date] = mapped_column(Date, nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    model_settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    feature_availability: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    eligibility_availability: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    trials: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    selected_validation_mse: Mapped[float | None] = mapped_column(Float)
    code_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    shared_core_version: Mapped[str] = mapped_column(String(32), nullable=False)
    artifact_id: Mapped[str | None] = mapped_column(String(64))
    training_job_sha256: Mapped[str | None] = mapped_column(
        ForeignKey("training_job_bundles.sha256")
    )
    failure_code: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TrainingDatasetManifest(Base):
    __tablename__ = "training_dataset_manifests"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    manifest_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TrainingJobBundle(Base):
    __tablename__ = "training_job_bundles"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_json: Mapped[str] = mapped_column(Text, nullable=False)
    dataset_manifest_sha256: Mapped[str] = mapped_column(
        ForeignKey("training_dataset_manifests.sha256"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def _register_training_job(
    session: Session,
    job: dict[str, Any],
    *,
    require_personal_research_v2: bool = False,
) -> TrainingJobBundle:
    canonical_bytes = make_training_job_bundle(job)
    digest = hashlib.sha256(canonical_bytes).hexdigest()
    manifest_sha = job["dataset"]["manifest_sha256"]
    manifest_row = session.get(TrainingDatasetManifest, manifest_sha)
    if manifest_row is None:
        raise HTTPException(status_code=409, detail="register the matching dataset manifest first")
    manifest_bytes = manifest_row.manifest_json.encode("utf-8")
    if hashlib.sha256(manifest_bytes).hexdigest() != manifest_sha:
        raise HTTPException(status_code=500, detail="stored dataset manifest hash mismatch")
    try:
        manifest = _load_dataset_manifest(
            manifest_bytes,
            {
                "dataset": {
                    "manifest_sha256": manifest_sha,
                    "provider": job["dataset"]["provider"],
                    "market_data": job["dataset"].get("market_data"),
                }
            },
            allow_synthetic=job["dataset"]["provider"] == "synthetic",
        )
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=422, detail="training job does not match registered manifest"
        ) from None
    if (
        require_personal_research_v2
        and job["dataset"]["provider"].casefold() != "synthetic"
        and not _has_affirmative_v2_rights(
            manifest.get("license_review"),
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        )
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "provider training requires affirmative v2 personal-research, retention, "
                "derived-artifact, and cloud-processing attestations"
            ),
        )
    canonical = canonical_bytes.decode("utf-8")
    row = session.get(TrainingJobBundle, digest)
    if row is None:
        row = TrainingJobBundle(
            sha256=digest,
            job_json=canonical,
            dataset_manifest_sha256=manifest_sha,
            created_at=datetime.now(timezone.utc),
        )
        session.add(row)
        session.flush()
    elif row.job_json != canonical or row.dataset_manifest_sha256 != manifest_sha:
        raise HTTPException(status_code=409, detail="training job hash collision")
    return row


_V2_RIGHTS_BOOLEAN_FIELDS = (
    "source_retention_allowed",
    "derived_artifacts_allowed",
    "cloud_processing_allowed",
    "personal_research_allowed",
    "local_visualization_allowed",
    "redistribution_allowed",
)


def _has_affirmative_v2_rights(review: Any, *required_scopes: str) -> bool:
    return (
        isinstance(review, dict)
        and type(review.get("rights_review_version")) is int
        and review["rights_review_version"] == 2
        and all(type(review.get(field)) is bool for field in _V2_RIGHTS_BOOLEAN_FIELDS)
        and all(review.get(scope) is True for scope in required_scopes)
    )


def _load_model_dataset_manifest(
    session: Session,
    training_job: dict[str, Any],
) -> dict[str, Any] | None:
    dataset = training_job["dataset"]
    provider = dataset["provider"].casefold()
    if provider == "synthetic":
        return None
    dataset_sha = dataset["manifest_sha256"]
    row = session.get(TrainingDatasetManifest, dataset_sha)
    if row is None:
        raise HTTPException(status_code=409, detail="register the matching dataset manifest first")
    manifest_bytes = row.manifest_json.encode("utf-8")
    if hashlib.sha256(manifest_bytes).hexdigest() != dataset_sha:
        raise HTTPException(status_code=409, detail="stored dataset manifest hash mismatch")
    try:
        manifest = _load_dataset_manifest(manifest_bytes, training_job)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=422, detail="model dataset manifest is invalid"
        ) from None

    return manifest


def _require_model_dataset_scopes(
    manifest: dict[str, Any] | None, *required_scopes: str
) -> None:
    if manifest is not None and not _has_affirmative_v2_rights(
        manifest.get("license_review"), *required_scopes
    ):
        raise HTTPException(
            status_code=422,
            detail="provider model use requires affirmative v2 rights for this operation",
        )


def _rights_display_status(review: Any) -> str:
    if (
        not isinstance(review, dict)
        or type(review.get("rights_review_version")) is not int
        or review["rights_review_version"] != 2
        or not all(type(review.get(field)) is bool for field in _V2_RIGHTS_BOOLEAN_FIELDS)
    ):
        return "incomplete"
    return (
        "affirmative"
        if _has_affirmative_v2_rights(
            review,
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "local_visualization_allowed",
        )
        else "nonaffirmative"
    )


def _provider_rights_display_status(review: Any) -> str:
    if not isinstance(review, dict):
        return "incomplete"
    display_review = dict(review)
    display_review["source_retention_allowed"] = review.get("local_retention_allowed")
    return _rights_display_status(display_review)


def _model_dataset_rights_display_status(
    session: Session, training_job: dict[str, Any]
) -> str:
    try:
        manifest = _load_model_dataset_manifest(session, training_job)
    except HTTPException:
        return "incomplete"
    if manifest is None:
        return "synthetic_only_not_market_evidence"
    return _rights_display_status(manifest.get("license_review"))


class LocalPaperRiskSettings(Base):
    __tablename__ = "local_paper_risk_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_local_paper_risk_settings_singleton"),
        CheckConstraint(
            "max_symbol_weight >= 0 AND max_symbol_weight <= 0.2",
            name="ck_local_paper_risk_settings_max_symbol_weight",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    max_symbol_weight: Mapped[float] = mapped_column(Float, nullable=False)


class SupervisedPaperSession(Base):
    __tablename__ = "supervised_paper_sessions"
    __table_args__ = (
        Index("ix_supervised_paper_sessions_account_status", "account_id", "status"),
        CheckConstraint("mode = 'local_simulated'", name="ck_supervised_paper_sessions_mode"),
        CheckConstraint(
            "data_source = 'replayed_bars'",
            name="ck_supervised_paper_sessions_data_source",
        ),
        CheckConstraint(
            "status IN ('active', 'stopped', 'interrupted', 'failed')",
            name="ck_supervised_paper_sessions_status",
        ),
        CheckConstraint(
            "last_signal_status IN ('idle', 'queued', 'generated', 'blocked', 'failed')",
            name="ck_supervised_paper_sessions_signal_status",
        ),
        CheckConstraint(
            "last_risk_outcome IN ('not_run', 'passed', 'blocked', 'not_applicable')",
            name="ck_supervised_paper_sessions_risk_outcome",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("simulated_accounts.id"), nullable=False)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id"), nullable=False)
    strategy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(200), nullable=False)
    strategy_config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    model_registration: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    data_source: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    process_id: Mapped[int | None] = mapped_column(Integer)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connection_state: Mapped[str] = mapped_column(String(20), nullable=False)
    risk_limits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    last_reconciliation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pending_signal_session: Mapped[date | None] = mapped_column(Date)
    last_signal_session: Mapped[date | None] = mapped_column(Date)
    last_signal_status: Mapped[str] = mapped_column(String(20), nullable=False)
    last_signal_order_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    last_signal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_risk_outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupervisedPaperTargetSnapshot(Base):
    __tablename__ = "supervised_paper_target_snapshots"
    __table_args__ = (
        Index(
            "ix_paper_target_session_signal_created",
            "session_id",
            "signal_session",
            "created_at",
        ),
        CheckConstraint(
            "status IN ('queued', 'calculated', 'blocked', 'generated', 'failed')",
            name="ck_paper_target_snapshot_status",
        ),
        CheckConstraint(
            "cash_weight IS NULL OR (cash_weight >= 0 AND cash_weight <= 1)",
            name="ck_paper_target_snapshot_cash_weight",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("supervised_paper_sessions.id"), nullable=False
    )
    signal_session: Mapped[date] = mapped_column(Date, nullable=False)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id"), nullable=False)
    strategy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    weights: Mapped[dict[str, float] | None] = mapped_column(JSON)
    cash_weight: Mapped[float | None] = mapped_column(Float)
    rights_lineage: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    planned_order_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    planned_order_requests: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    optimizer_diagnostics: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    optimizer_inputs: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    durable_order_intent_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ImportedTrainingResult(Base):
    __tablename__ = "imported_training_results"

    artifact_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_manifest_sha256: Mapped[str] = mapped_column(
        ForeignKey("training_dataset_manifests.sha256"), nullable=False
    )
    record_json: Mapped[str] = mapped_column(Text, nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModelRegistration(Base):
    __tablename__ = "model_registrations"
    __table_args__ = (UniqueConstraint("target", "registry_version"),)

    artifact_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    target: Mapped[str] = mapped_column(String(64), nullable=False)
    model_type: Mapped[str] = mapped_column(String(24), nullable=False)
    bundle_version: Mapped[str] = mapped_column(String(128), nullable=False)
    feature_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    validation_mse: Mapped[float] = mapped_column(Float, nullable=False)
    registry_version: Mapped[int] = mapped_column(Integer, nullable=False)
    provenance_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModelActivation(Base):
    __tablename__ = "model_activations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_id: Mapped[str] = mapped_column(
        ForeignKey("model_registrations.artifact_id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SimulatedAccount(Base):
    __tablename__ = "simulated_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    initial_cash_usd: Mapped[float] = mapped_column(Float, nullable=False)


class BrokerOrderIntent(Base):
    __tablename__ = "broker_order_intents"
    __table_args__ = (UniqueConstraint("broker_mode", "broker_account_id", "client_order_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    broker_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    request: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class BrokerEmergencyStop(Base):
    __tablename__ = "broker_emergency_stops"

    broker_mode: Mapped[str] = mapped_column(String(32), primary_key=True)
    broker_account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SimulatedAccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initial_cash_usd: float = Field(gt=0, allow_inf_nan=False, strict=True)


class LocalPaperRiskLimitsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_paper_max_symbol_weight: float = Field(
        ge=0, le=MAX_SYMBOL_WEIGHT, allow_inf_nan=False, strict=True
    )


class SupervisedPaperSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(min_length=1, max_length=36)
    strategy_id: int = Field(gt=0, strict=True)


class SupervisedPaperSignalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_session: date


class SupervisedPaperSessionOut(BaseModel):
    id: str
    account_id: str
    strategy_id: int
    strategy_version: int
    strategy_name: str
    mode: Literal["local_simulated"]
    data_source: Literal["replayed_bars"]
    status: Literal["active", "stopped", "interrupted", "failed"]
    process_id: int | None
    heartbeat_at: datetime | None
    connection_state: Literal["connected", "disconnected"]
    risk_limits: dict[str, Any]
    last_reconciliation_at: datetime | None
    pending_signal_session: date | None
    last_signal_session: date | None
    last_signal_status: Literal["idle", "queued", "generated", "blocked", "failed"]
    last_signal_order_ids: list[str]
    last_signal_at: datetime | None
    last_risk_outcome: Literal["not_run", "passed", "blocked", "not_applicable"]
    last_error: str | None
    started_at: datetime
    stopped_at: datetime | None


class SupervisedPaperTargetTransactionCostModelOut(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    commission_bps: float = Field(ge=0, allow_inf_nan=False)
    slippage_bps: float = Field(ge=0, allow_inf_nan=False)
    cost_basis: Literal["modeled_not_observed"]


class SupervisedPaperTargetConstraintsOut(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    current_weights: dict[str, float]
    turnover_penalty: float = Field(ge=0, allow_inf_nan=False)
    transaction_cost_model: SupervisedPaperTargetTransactionCostModelOut
    min_cash_weight: float = Field(ge=0, le=1, allow_inf_nan=False)
    symbol_max_weights: dict[str, float] | None
    average_daily_dollar_volume: dict[str, float] | None
    portfolio_equity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    participation_rate: float = Field(ge=0, le=1, allow_inf_nan=False)
    sector_exposures: dict[str, dict[str, float]] | None
    max_sector_exposure: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class SupervisedPaperTargetOptimizerInputsOut(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    method: Literal["mean_variance"]
    scope: Literal["effective_optimizer_settings_only"]
    signal_session: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    horizon_sessions: Literal[5]
    risk_aversion: float = Field(gt=0, allow_inf_nan=False)
    max_weight: float = Field(gt=0, le=1, allow_inf_nan=False)
    constraints: SupervisedPaperTargetConstraintsOut


class SupervisedPaperTargetSnapshotOut(BaseModel):
    account_id: str
    session_id: str
    signal_session: date
    strategy_id: int
    strategy_version: int
    strategy_name: str
    status: Literal["queued", "calculated", "blocked", "generated", "failed"]
    weights: dict[str, float] | None
    cash_weight: float | None
    optimizer_diagnostics: dict[str, Any] | None
    optimizer_inputs: SupervisedPaperTargetOptimizerInputsOut | None
    rights_status: str = Field(
        description=(
            "Revalidated rights for target-weight and account-equity inputs only; risk-context "
            "market reads are checked separately."
        )
    )
    planned_order_ids: list[str] = Field(
        description="Stable order IDs planned before risk evaluation and submission."
    )
    durable_order_intent_ids: list[str] = Field(
        description=(
            "IDs with durable account-scoped order-intent records; may be unresolved or rejected "
            "and do not imply acceptance or fills."
        )
    )
    error: str | None
    is_stale: bool
    created_at: datetime
    updated_at: datetime


class ProviderCredentialUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["tiingo", "alpaca"]
    token: str | None = Field(default=None, min_length=1, max_length=4096)
    api_key: str | None = Field(default=None, min_length=1, max_length=4096)
    secret_key: str | None = Field(default=None, min_length=1, max_length=4096)

    @model_validator(mode="after")
    def validate_provider_fields(self):
        if self.provider == "tiingo":
            valid = self.token is not None and self.api_key is None and self.secret_key is None
        else:
            valid = self.token is None and self.api_key is not None and self.secret_key is not None
        if not valid:
            raise ValueError("invalid provider credential fields")
        return self


class ProviderCredentialClear(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["tiingo", "alpaca"]


class SimulatedAccountOut(BaseModel):
    id: str
    mode: Literal["local_simulated"] = "local_simulated"
    currency: Literal["USD"] = "USD"
    cash_usd: float
    equity_usd: float
    positions: list[dict[str, Any]] = Field(default_factory=list)

    @classmethod
    def from_account(cls, account: SimulatedAccount):
        return cls(
            id=account.id,
            cash_usd=account.initial_cash_usd,
            equity_usd=account.initial_cash_usd,
        )


class AlpacaPaperSnapshot(BaseModel):
    account: AccountSnapshot
    positions: list[PositionSnapshot]
    orders: list[OrderSnapshot]


class AlpacaPaperSnapshotEnvelope(BaseModel):
    status: Literal["not_configured", "misconfigured", "unavailable", "connected"]
    snapshot: AlpacaPaperSnapshot | None
    intents: list[dict[str, Any]] = Field(default_factory=list)
    emergency_stopped_account_ids: list[str] = Field(default_factory=list)


class BacktestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy_id: int = Field(gt=0, strict=True)
    start: date
    end: date
    initial_cash: float = Field(gt=0, allow_inf_nan=False, strict=True)
    participation_rate: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    commission_bps: float = Field(ge=0, allow_inf_nan=False, strict=True)
    slippage_bps: float = Field(ge=0, allow_inf_nan=False, strict=True)


class BacktestCompare(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_ids: list[int] = Field(min_length=2, max_length=4)

    @model_validator(mode="after")
    def unique_run_ids(self):
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("run_ids must be unique")
        return self


class InferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: date
    availability_policy: Literal["observed_receipt", "reconstructed_assumption"] = (
        "reconstructed_assumption"
    )
    signal_cutoff_time: str = Field(default="19:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    eligible_symbols: list[str] | None = Field(default=None, min_length=1, max_length=500)
    eligibility_source: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9 ./_—-]{0,63}$",
    )
    universe_id: str | None = None
    universe_version: int | None = Field(default=None, strict=True, ge=1)

    @model_validator(mode="after")
    def validate_inference_request(self):
        if not is_xnys_session(self.as_of):
            raise ValueError("as_of must be an XNYS session")
        if datetime_time.fromisoformat(self.signal_cutoff_time) < datetime_time(16):
            raise ValueError("signal_cutoff_time must be at or after 16:00 ET")
        manual = self.eligible_symbols is not None and self.eligibility_source is not None
        default = self.universe_id is not None and self.universe_version is not None
        if manual == default:
            raise ValueError("provide either manual eligibility or a versioned default universe")
        if manual:
            if self.universe_id is not None or self.universe_version is not None:
                raise ValueError("manual eligibility cannot include default-universe metadata")
            try:
                symbols = [_symbol(symbol) for symbol in self.eligible_symbols]
                if len(set(symbols)) != len(symbols):
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError("eligible_symbols must be unique valid tickers") from None
            if re.search(
                r"(?i)(?:^|[^a-z0-9])(?:token|secret|password|credential|key)(?:$|[^a-z0-9])",
                self.eligibility_source,
            ):
                raise ValueError("eligibility_source must not contain credentials")
            self.eligible_symbols = sorted(symbols)
        elif self.eligible_symbols is not None or self.eligibility_source is not None:
            raise ValueError("default-universe requests cannot include manual eligibility")
        elif (
            self.universe_id != DEFAULT_ETF_UNIVERSE_ID
            or self.universe_version != DEFAULT_ETF_UNIVERSE_VERSION
        ):
            raise ValueError("unsupported default ETF universe version")
        return self


class ExperimentTrial(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settings: dict[str, Any]
    validation_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)


_MODEL_COMPARISON_MODELS = Literal["momentum_baseline", "ridge", "lightgbm"]


class ModelComparisonFold(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fold: int = Field(ge=1, le=5, strict=True)
    validation_start: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    validation_end: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    sample_count: int = Field(gt=0, strict=True)
    mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    mae: float = Field(ge=0, allow_inf_nan=False, strict=True)
    mse_delta_vs_momentum_baseline: float = Field(allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def validate_dates(self):
        try:
            start = date.fromisoformat(self.validation_start)
            end = date.fromisoformat(self.validation_end)
        except ValueError:
            raise ValueError("validation dates must be ISO calendar dates") from None
        if start.isoformat() != self.validation_start or end.isoformat() != self.validation_end:
            raise ValueError("validation dates must be ISO calendar dates")
        if start > end:
            raise ValueError("validation_start must not follow validation_end")
        if not is_xnys_session(start) or not is_xnys_session(end):
            raise ValueError("validation dates must be XNYS sessions")
        return self


class ModelComparisonSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: _MODEL_COMPARISON_MODELS
    sample_count: int = Field(gt=0, strict=True)
    pooled_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    pooled_mae: float = Field(ge=0, allow_inf_nan=False, strict=True)
    best_fold_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    median_fold_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    worst_fold_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    fold_mse_range: float = Field(ge=0, allow_inf_nan=False, strict=True)
    pooled_mse_delta_vs_momentum_baseline: float = Field(allow_inf_nan=False, strict=True)
    folds: list[ModelComparisonFold] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def validate_folds(self):
        if [fold.fold for fold in self.folds] != [1, 2, 3, 4, 5]:
            raise ValueError("folds must be ordered from 1 through 5")
        if any(
            previous.validation_end >= following.validation_start
            for previous, following in zip(self.folds, self.folds[1:])
        ):
            raise ValueError("validation folds must be chronological and non-overlapping")
        if sum(fold.sample_count for fold in self.folds) != self.sample_count:
            raise ValueError("summary sample_count must equal the fold total")
        fold_mses = [fold.mse for fold in self.folds]
        best, worst = min(fold_mses), max(fold_mses)
        expected = (best, sorted(fold_mses)[2], worst, worst - best)
        actual = (
            self.best_fold_mse,
            self.median_fold_mse,
            self.worst_fold_mse,
            self.fold_mse_range,
        )
        if any(
            not isclose(value, expected_value, rel_tol=1e-9, abs_tol=1e-12)
            for value, expected_value in zip(actual, expected)
        ):
            raise ValueError("fold summary metrics must agree with the five folds")
        expected_mse = fsum(fold.mse * fold.sample_count for fold in self.folds) / self.sample_count
        expected_mae = fsum(fold.mae * fold.sample_count for fold in self.folds) / self.sample_count
        if not isclose(self.pooled_mse, expected_mse, rel_tol=1e-9, abs_tol=1e-12) or not isclose(
            self.pooled_mae, expected_mae, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("pooled metrics must agree with the five folds")
        return self


class ModelComparisonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: Literal["absolute_five_session_open_to_open_return"]
    verification_status: Literal["unverified"]
    baseline_model: Literal["momentum_baseline"]
    models: list[ModelComparisonSummary] = Field(min_length=2, max_length=3)

    @model_validator(mode="after")
    def validate_models(self):
        names = [model.model for model in self.models]
        if "momentum_baseline" not in names or len(names) < 2:
            raise ValueError("report must contain at least one candidate model")
        if len(set(names)) != len(names):
            raise ValueError("report model names must be unique")
        baseline = next(model for model in self.models if model.model == "momentum_baseline")
        for model in self.models:
            if model.model != "momentum_baseline" and (
                model.sample_count != baseline.sample_count
                or any(
                    (fold.validation_start, fold.validation_end, fold.sample_count)
                    != (
                        baseline_fold.validation_start,
                        baseline_fold.validation_end,
                        baseline_fold.sample_count,
                    )
                    for fold, baseline_fold in zip(model.folds, baseline.folds)
                )
            ):
                raise ValueError("models must use identical validation folds and rows")
            for fold, baseline_fold in zip(model.folds, baseline.folds):
                expected_delta = fold.mse - baseline_fold.mse
                if not isclose(
                    fold.mse_delta_vs_momentum_baseline,
                    expected_delta,
                    rel_tol=1e-9,
                    abs_tol=1e-12,
                ):
                    raise ValueError("fold paired deltas must agree with baseline metrics")
            expected_pooled_delta = model.pooled_mse - baseline.pooled_mse
            if not isclose(
                model.pooled_mse_delta_vs_momentum_baseline,
                expected_pooled_delta,
                rel_tol=1e-9,
                abs_tol=1e-12,
            ):
                raise ValueError("pooled paired deltas must agree with baseline metrics")
        return self


class ModelComparisonLicenseReviewV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_plan: str = Field(min_length=1, max_length=128, strict=True)
    terms_url: str = Field(min_length=1, max_length=2048, strict=True)
    reviewed_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", strict=True)
    source_retention_allowed: bool = Field(strict=True)
    derived_artifacts_allowed: bool = Field(strict=True)
    cloud_processing_allowed: bool = Field(strict=True)

    @model_validator(mode="after")
    def validate_attestation(self):
        if not self.provider_plan.strip():
            raise ValueError("provider_plan must not be blank")
        try:
            parsed_url = urlsplit(self.terms_url)
            parsed_url.port
        except ValueError:
            raise ValueError("terms_url must be an HTTPS URL") from None
        if (
            parsed_url.scheme != "https"
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
            or any(character.isspace() for character in self.terms_url)
        ):
            raise ValueError("terms_url must be an HTTPS URL")
        try:
            reviewed = date.fromisoformat(self.reviewed_on)
        except ValueError:
            raise ValueError("reviewed_on must be an ISO calendar date") from None
        if reviewed.isoformat() != self.reviewed_on or reviewed > datetime.now(timezone.utc).date():
            raise ValueError("reviewed_on must be a valid date no later than today")
        if (
            self.source_retention_allowed is not True
            or self.derived_artifacts_allowed is not True
            or self.cloud_processing_allowed is not True
        ):
            raise ValueError(
                "retention and cloud-processing permissions must be affirmatively attested"
            )
        return self


class ModelComparisonLicenseReviewV2(ModelComparisonLicenseReviewV1):
    rights_review_version: int = Field(strict=True, ge=2, le=2)
    personal_research_allowed: bool = Field(strict=True)
    local_visualization_allowed: bool = Field(strict=True)
    redistribution_allowed: bool = Field(strict=True)


ModelComparisonLicenseReview = ModelComparisonLicenseReviewV1 | ModelComparisonLicenseReviewV2


class FeatureAvailability(BaseModel):
    """Availability policy used to select bar features, bound to its source."""

    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["observed_receipt", "reconstructed_snapshot", "synthetic"]
    history_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    signal_cutoff_minutes_after_close: int = Field(ge=0, le=1440, strict=True)

    @model_validator(mode="after")
    def validate_history_binding(self):
        if (self.mode == "observed_receipt") != (self.history_sha256 is not None):
            raise ValueError("feature availability history hash must match its mode")
        if self.mode == "synthetic" and self.signal_cutoff_minutes_after_close != 0:
            raise ValueError("synthetic feature availability cutoff must be zero")
        return self


class EligibilityAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["reconstructed_snapshot", "synthetic"]
    basis: Literal["current_manifest_snapshot_unverified", "synthetic_generated_eligibility"]

    @model_validator(mode="after")
    def validate_basis(self):
        expected_basis = (
            "synthetic_generated_eligibility"
            if self.mode == "synthetic"
            else "current_manifest_snapshot_unverified"
        )
        if self.basis != expected_basis:
            raise ValueError("eligibility availability basis does not match its mode")
        return self


class ModelComparisonEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["quantlab-model-comparison-v2", "quantlab-model-comparison-v3"]
    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    dataset_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_files_sha256: dict[str, str]
    availability: dict[str, StrictStr] | None = None
    feature_availability: FeatureAvailability | None = None
    eligibility_availability: dict[str, Any] | None = None
    license_review: ModelComparisonLicenseReview
    report: ModelComparisonReport

    @model_validator(mode="after")
    def reject_null_availability(self):
        if "availability" in self.model_fields_set and self.availability is None:
            raise ValueError("availability must be an object when provided")
        if self.format == "quantlab-model-comparison-v3" and self.feature_availability is None:
            raise ValueError("feature availability is required by comparison v3")
        if self.format == "quantlab-model-comparison-v3" and self.eligibility_availability is None:
            raise ValueError("eligibility availability is required by comparison v3")
        return self

    @model_validator(mode="after")
    def validate_input_hashes(self):
        if set(self.input_files_sha256) not in (
            {"bars.parquet", "eligibility.parquet"},
            {"bars.parquet", "eligibility.parquet", "observation_history.parquet"},
        ) or any(
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in self.input_files_sha256.values()
        ):
            raise ValueError("input_files_sha256 must contain the two expected file digests")
        return self


class SyntheticModelComparisonEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal[
        "quantlab-model-comparison-synthetic-v1",
        "quantlab-model-comparison-synthetic-v2",
    ]
    data_status: Literal["synthetic_only_not_market_evidence"]
    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    dataset_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_files_sha256: dict[str, str]
    availability: dict[str, StrictStr] | None = None
    feature_availability: FeatureAvailability | None = None
    eligibility_availability: EligibilityAvailability | None = None
    report: ModelComparisonReport

    @model_validator(mode="after")
    def reject_null_availability(self):
        if "availability" in self.model_fields_set and self.availability is None:
            raise ValueError("availability must be an object when provided")
        if (
            self.format == "quantlab-model-comparison-synthetic-v2"
            and self.feature_availability is None
        ):
            raise ValueError("feature availability is required by synthetic comparison v2")
        if self.feature_availability is not None and self.feature_availability.mode != "synthetic":
            raise ValueError("synthetic comparison requires synthetic feature availability")
        if self.format == "quantlab-model-comparison-synthetic-v2" and (
            self.eligibility_availability is None
            or self.eligibility_availability.mode != "synthetic"
        ):
            raise ValueError("synthetic comparison requires synthetic eligibility availability")
        return self

    @model_validator(mode="after")
    def validate_input_hashes(self):
        if set(self.input_files_sha256) not in (
            {"bars.parquet", "eligibility.parquet"},
            {"bars.parquet", "eligibility.parquet", "observation_history.parquet"},
        ) or any(
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in self.input_files_sha256.values()
        ):
            raise ValueError("input_files_sha256 must contain the two expected file digests")
        return self


ModelComparisonImportEnvelope = ModelComparisonEnvelope | SyntheticModelComparisonEnvelope


class ImportedModelComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    imported_at: datetime
    report: ModelComparisonImportEnvelope

    @model_validator(mode="after")
    def validate_timestamp(self):
        if self.imported_at.utcoffset() is None:
            raise ValueError("imported_at must include a timezone")
        return self


class TrainingResultAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["unknown", "unavailable", "reconstructed_assumption"]
    basis: Literal[
        "provider_publication_unverified",
        "legacy_manifest_without_declaration",
        "synthetic_data_has_no_provider_availability",
        "caller_supplied_assumption",
    ]
    assumption: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def validate_declaration(self):
        assumption_supplied = "assumption" in self.model_fields_set
        if self.status == "unknown":
            valid = self.basis in {
                "provider_publication_unverified",
                "legacy_manifest_without_declaration",
            } and not assumption_supplied
        elif self.status == "unavailable":
            valid = (
                self.basis == "synthetic_data_has_no_provider_availability"
                and not assumption_supplied
            )
        else:
            valid = (
                self.basis == "caller_supplied_assumption"
                and assumption_supplied
                and self.assumption is not None
                and bool(self.assumption.strip())
                and "\n" not in self.assumption
                and "\r" not in self.assumption
            )
        if not valid:
            raise ValueError("availability declaration is invalid")
        return self


def _expected_feature_availability(manifest: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    provider = job["dataset"]["provider"].casefold()
    cutoff = job["dataset"].get("signal_cutoff_minutes_after_close", 0)
    files = manifest.get("files", {})
    base_files = {"bars.parquet", "eligibility.parquet"}
    if type(cutoff) is not int or not 0 <= cutoff <= 1440:
        raise ValueError("training job signal cutoff is invalid")
    if provider == "synthetic":
        if manifest.get("observation_history") is not None or set(files) != base_files:
            raise ValueError("synthetic datasets cannot declare observation history")
        return {"mode": "synthetic", "signal_cutoff_minutes_after_close": 0}
    descriptor = manifest.get("observation_history")
    if descriptor is None:
        if set(files) != base_files:
            raise ValueError("dataset file hashes do not match the observation history descriptor")
        return {
            "mode": "reconstructed_snapshot",
            "signal_cutoff_minutes_after_close": cutoff,
        }
    if descriptor != {
        "format": "quantlab-observation-history-v1",
        "file": "observation_history.parquet",
    }:
        raise ValueError("observation history descriptor is invalid")
    if set(files) != base_files | {"observation_history.parquet"}:
        raise ValueError("dataset file hashes do not match the observation history descriptor")
    history_sha256 = files.get("observation_history.parquet")
    if not isinstance(history_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", history_sha256):
        raise ValueError("observation history hash is invalid")
    return {
        "mode": "observed_receipt",
        "history_sha256": history_sha256,
        "signal_cutoff_minutes_after_close": cutoff,
    }


def _validate_feature_availability(
    value: FeatureAvailability | None,
    manifest: dict[str, Any],
    job: dict[str, Any],
) -> None:
    if value is None or value.model_dump(mode="json", exclude_none=True) != (
        _expected_feature_availability(manifest, job)
    ):
        raise ValueError(
            "feature availability does not match the dataset manifest and training job"
        )


def _expected_eligibility_availability(
    manifest: dict[str, Any], job: dict[str, Any]
) -> dict[str, str]:
    if job["dataset"]["provider"].casefold() == "synthetic":
        return {"mode": "synthetic", "basis": "synthetic_generated_eligibility"}
    return {"mode": "reconstructed_snapshot", "basis": "current_manifest_snapshot_unverified"}


def _validate_eligibility_availability(
    value: EligibilityAvailability | None,
    manifest: dict[str, Any],
    job: dict[str, Any],
) -> None:
    if value is None or value.model_dump(mode="json") != (
        _expected_eligibility_availability(manifest, job)
    ):
        raise ValueError("eligibility availability does not match dataset provenance")


def _validate_report_availability(
    feature: FeatureAvailability | None,
    eligibility: EligibilityAvailability | None,
    manifest: dict[str, Any],
    job: dict[str, Any],
    output_required: set[str],
    *,
    label: str,
) -> None:
    for field, value in (
        ("feature_availability", feature),
        ("eligibility_availability", eligibility),
    ):
        if field in output_required and value is None:
            raise ValueError(f"{label} omits availability required by the registered training job")
        if value is not None and field not in output_required:
            raise ValueError(f"{label} declares availability absent from its output schema")
    if feature is not None:
        _validate_feature_availability(feature, manifest, job)
    if eligibility is not None:
        _validate_eligibility_availability(eligibility, manifest, job)


class TrainingResultImport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    model_type: Literal["ridge", "lightgbm"]
    settings: dict[str, Any]
    train_rows: int = Field(ge=1, le=2**31 - 1)
    validation_rows: int = Field(ge=1, le=2**31 - 1)
    validation_mse: float = Field(ge=0, allow_inf_nan=False)
    model_bundle_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_files_sha256: dict[str, str]
    availability: TrainingResultAvailability | None = None
    feature_availability: FeatureAvailability | None = None
    eligibility_availability: EligibilityAvailability | None = None

    @model_validator(mode="after")
    def reject_null_availability(self):
        if "availability" in self.model_fields_set and self.availability is None:
            raise ValueError("availability must be an object when provided")
        return self

    @model_validator(mode="after")
    def validate_file_hashes(self):
        if set(self.input_files_sha256) not in (
            {"bars.parquet", "eligibility.parquet"},
            {"bars.parquet", "eligibility.parquet", "observation_history.parquet"},
        ) or any(
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in self.input_files_sha256.values()
        ):
            raise ValueError("input file hashes are invalid")
        return self


def _validate_model_settings(model: str, settings: dict[str, Any]) -> None:
    allowed = {
        "momentum_baseline": set(),
        "ridge": {"alpha"},
        "lightgbm": {"learning_rate", "num_leaves", "num_boost_round"},
    }[model]
    if set(settings) != allowed:
        raise ValueError("model settings must contain exactly the supported fields")
    for key, value in settings.items():
        try:
            finite = isfinite(float(value))
        except (OverflowError, TypeError, ValueError):
            finite = False
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not finite:
            raise ValueError("model settings must be finite numbers")
        if key == "alpha" and value <= 0:
            raise ValueError("alpha must be positive")
        if key == "learning_rate" and not 0 < value <= 1:
            raise ValueError("learning_rate must be from 0 to 1")
        if key == "num_leaves" and (not isinstance(value, int) or not 2 <= value <= 255):
            raise ValueError("num_leaves must be an integer from 2 to 255")
        if key == "num_boost_round" and (not isinstance(value, int) or not 1 <= value <= 1000):
            raise ValueError("num_boost_round must be an integer from 1 to 1000")


ExperimentStatus = Literal["completed", "failed"]
ExperimentModel = Literal["momentum_baseline", "ridge", "lightgbm"]
ExperimentTarget = Literal["absolute_five_session_open_to_open_return"]
ExperimentFailureCode = Literal[
    "data_unavailable", "insufficient_samples", "training_error", "validation_error"
]


class ExperimentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ExperimentStatus
    model: ExperimentModel
    target: ExperimentTarget
    train_start: date
    train_end: date
    validation_start: date
    validation_end: date
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    model_settings: dict[str, Any]
    trials: list[ExperimentTrial] = Field(default_factory=list, max_length=16)
    selected_validation_mse: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, strict=True
    )
    code_revision: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    shared_core_version: str = Field(
        pattern=r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$", max_length=32
    )
    artifact_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    training_job_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    failure_code: ExperimentFailureCode | None = None

    @model_validator(mode="after")
    def validate_experiment(self):
        if not (
            self.train_start <= self.train_end
            and self.train_end < self.validation_start
            and self.validation_start <= self.validation_end
        ):
            raise ValueError("experiment date boundaries are not chronological")
        boundaries = (self.train_start, self.train_end, self.validation_start, self.validation_end)
        try:
            valid_boundaries = all(is_xnys_session(boundary) for boundary in boundaries)
            purge_sessions = xnys_sessions(self.train_end, self.validation_start)
        except (OverflowError, ValueError):
            raise ValueError("experiment dates are outside the supported XNYS calendar") from None
        if not valid_boundaries:
            raise ValueError("experiment boundaries must be XNYS sessions")
        if len(purge_sessions) - 1 < MIN_TRAIN_TO_VALIDATION_SIGNAL_INDEX_DISTANCE:
            raise ValueError("training labels must be purged six XNYS sessions before validation")
        _validate_model_settings(self.model, self.model_settings)
        for trial in self.trials:
            _validate_model_settings(self.model, trial.settings)
        if self.status == "completed":
            if (
                self.failure_code is not None
                or not self.trials
                or self.selected_validation_mse is None
            ):
                raise ValueError(
                    "completed experiments require trials and a selected validation MSE"
                )
            best_mse = min(trial.validation_mse for trial in self.trials)
            if self.selected_validation_mse != best_mse or not any(
                trial.validation_mse == best_mse and trial.settings == self.model_settings
                for trial in self.trials
            ):
                raise ValueError("selected model settings must match the best validation trial")
        else:
            if self.failure_code is None:
                raise ValueError("failed experiments require a failure code")
            if self.selected_validation_mse is not None:
                raise ValueError("failed experiments cannot claim a selected validation MSE")
        return self


class HyperparameterSearchImport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    format: Literal["quantlab-hyperparameter-search-v1", "quantlab-hyperparameter-search-v2"]
    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    training_job_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_files_sha256: dict[str, str]
    feature_availability: FeatureAvailability | None = None
    eligibility_availability: EligibilityAvailability | None = None
    license_review: ModelComparisonLicenseReview
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    source_revision: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    shared_core_version: str = Field(
        pattern=r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$", max_length=32
    )
    best_settings: dict[str, Any]
    best_validation_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    trials: list[ExperimentTrial] = Field(min_length=1, max_length=16)
    verification_status: Literal["unverified"]

    @model_validator(mode="after")
    def validate_feature_availability(self):
        if self.format == "quantlab-hyperparameter-search-v2" and (
            self.feature_availability is None or self.eligibility_availability is None
        ):
            raise ValueError(
                "feature and eligibility availability are required by hyperparameter search v2"
            )
        return self

    @model_validator(mode="after")
    def validate_input_hashes(self):
        if set(self.input_files_sha256) not in (
            {"bars.parquet", "eligibility.parquet"},
            {"bars.parquet", "eligibility.parquet", "observation_history.parquet"},
        ) or any(
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in self.input_files_sha256.values()
        ):
            raise ValueError("input_files_sha256 must contain the two expected file digests")
        return self


class SyntheticHyperparameterSearchImport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    format: Literal[
        "quantlab-hyperparameter-search-synthetic-v1",
        "quantlab-hyperparameter-search-synthetic-v2",
    ]
    data_status: Literal["synthetic_only_not_market_evidence"]
    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    training_job_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_files_sha256: dict[str, str]
    feature_availability: FeatureAvailability | None = None
    eligibility_availability: EligibilityAvailability | None = None
    seed: int = Field(ge=0, le=2**32 - 1, strict=True)
    source_revision: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    shared_core_version: str = Field(
        pattern=r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$", max_length=32
    )
    best_settings: dict[str, Any]
    best_validation_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)
    trials: list[ExperimentTrial] = Field(min_length=1, max_length=16)
    verification_status: Literal["unverified"]

    @model_validator(mode="after")
    def validate_feature_availability(self):
        if self.format == "quantlab-hyperparameter-search-synthetic-v2" and (
            self.feature_availability is None or self.eligibility_availability is None
        ):
            raise ValueError(
                "feature and eligibility availability are required by synthetic "
                "hyperparameter search v2"
            )
        if (
            self.feature_availability is not None
            and self.feature_availability.mode != "synthetic"
        ):
            raise ValueError(
                "synthetic hyperparameter search requires synthetic feature availability"
            )
        if (
            self.eligibility_availability is not None
            and self.eligibility_availability.mode != "synthetic"
        ):
            raise ValueError(
                "synthetic hyperparameter search requires synthetic eligibility availability"
            )
        return self

    @model_validator(mode="after")
    def validate_input_hashes(self):
        if set(self.input_files_sha256) not in (
            {"bars.parquet", "eligibility.parquet"},
            {"bars.parquet", "eligibility.parquet", "observation_history.parquet"},
        ) or any(
            not re.fullmatch(r"[0-9a-f]{64}", digest)
            for digest in self.input_files_sha256.values()
        ):
            raise ValueError("input_files_sha256 must contain the two expected file digests")
        return self


class ExperimentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    verification_status: Literal["unverified"] = "unverified"
    data_status: Literal["synthetic_only_not_market_evidence"] | None = None
    rights_status: Literal[
        "affirmative", "incomplete", "nonaffirmative", "synthetic_only_not_market_evidence"
    ] | None = None
    id: int
    status: ExperimentStatus
    model: ExperimentModel
    target: ExperimentTarget
    train_start: date
    train_end: date
    validation_start: date
    validation_end: date
    seed: int
    model_settings: dict[str, Any]
    feature_availability: dict[str, Any] | None = None
    eligibility_availability: dict[str, Any] | None = None
    trials: list[dict[str, Any]]
    selected_validation_mse: float | None
    code_revision: str
    shared_core_version: str
    artifact_id: str | None
    training_job_sha256: str | None
    failure_code: ExperimentFailureCode | None
    created_at: datetime


class StrategyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    config: dict[str, Any] = Field(default_factory=dict)


class StrategyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    config: dict[str, Any] | None = None


class StrategyOut(BaseModel):
    id: int
    version: int
    name: str
    description: str | None
    config: dict[str, Any]
    archived: bool


def _strategy_payload(strategy: Strategy, version: int) -> dict[str, Any]:
    return {
        "id": strategy.id,
        "version": version,
        "name": strategy.name,
        "description": strategy.description,
        "config": strategy.config,
        "archived": strategy.archived,
    }


def _current_strategy_version(session: Session, strategy_id: int) -> int:
    return session.scalar(
        select(func.max(StrategyVersion.version)).where(
            StrategyVersion.strategy_id == strategy_id
        )
    ) or 0


_engines: dict[str, Any] = {}
_migrated_databases: set[str] = set()
_database_lock = Lock()
_synthetic_demo_lock = Lock()
_market_data_write_lock = Lock()
# Process-local dedupe; lifespan's advisory lock enforces one API process.
_training_result_lock = Lock()
# shortcut: registry writes assume one process; add database locking before supporting workers.
_model_registry_lock = Lock()
_order_submission_lock = RLock()
_worker: Thread | None = None
_worker_stop: Event | None = None
_supervised_session_worker: Thread | None = None
_supervised_session_worker_stop: Event | None = None
_SUPERVISED_SESSION_HEARTBEAT_TIMEOUT = timedelta(seconds=30)


class OrderIntentConflict(ValueError):
    pass


class OrderOutcomeUnknown(RuntimeError):
    pass


def submit_idempotent_order(
    session: Session,
    broker: Broker,
    broker_account_id: str,
    request: MarketOrderRequest,
    risk_context: PreTradeRiskContext | None = None,
    risk_rejection: str | None = None,
) -> OrderSnapshot:
    """Durably submit once per broker mode, account, and client order ID."""
    if (
        not isinstance(broker_account_id, str)
        or not broker_account_id
        or broker_account_id != broker_account_id.strip()
        or len(broker_account_id) > 128
    ):
        raise ValueError("broker_account_id must be nonblank, unpadded, and at most 128 characters")
    serialized = request.model_dump(mode="json")
    with _order_submission_lock:
        intent = session.scalar(
            select(BrokerOrderIntent).where(
                BrokerOrderIntent.broker_mode == broker.mode.value,
                BrokerOrderIntent.broker_account_id == broker_account_id,
                BrokerOrderIntent.client_order_id == request.client_order_id,
            )
        )
        fresh = intent is None
        if fresh:
            intent = BrokerOrderIntent(
                broker_mode=broker.mode.value,
                broker_account_id=broker_account_id,
                client_order_id=request.client_order_id,
                request=serialized,
                status="intent",
            )
            session.add(intent)
            session.commit()
        elif intent.request != serialized:
            raise OrderIntentConflict("client order ID already has a different request")
        elif intent.status in ("submitted", "rejected"):
            return OrderSnapshot.model_validate(intent.snapshot)

        if session.get(BrokerEmergencyStop, (broker.mode.value, broker_account_id)) is not None:
            if not fresh:
                raise OrderOutcomeUnknown(
                    "order outcome remains unknown while emergency stop is active"
                )
            snapshot = _rejected_order(request, broker.mode, "emergency_stop")
            intent.status = "rejected"
            intent.snapshot = snapshot.model_dump(mode="json")
            session.commit()
            return snapshot

        if not fresh and broker.mode is ExecutionMode.LOCAL_SIMULATED:
            rejection = risk_rejection or (
                "missing_risk_context"
                if risk_context is None
                else evaluate_pretrade_risk(
                    context=risk_context,
                    mode=broker.mode.value,
                    account_id=broker_account_id,
                    signal_session=request.signal_session,
                    symbol=request.symbol,
                    side=request.side,
                    quantity=request.quantity,
                )
            )
            if rejection:
                snapshot = _rejected_order(request, broker.mode, rejection)
                intent.status = "rejected"
                intent.snapshot = snapshot.model_dump(mode="json")
                session.commit()
                return snapshot
            try:
                snapshot = broker.get_order(request.client_order_id) or broker.submit_order(request)
            except Exception:
                snapshot = None
            if _snapshot_matches_request(snapshot, request, broker.mode):
                intent.status = "submitted"
                intent.snapshot = snapshot.model_dump(mode="json")
                session.commit()
                return snapshot
            intent.status = "unknown"
            session.commit()
            raise OrderOutcomeUnknown("local order outcome could not be recovered")

        if not fresh:
            snapshot = _lookup_order_intent(broker, request)
            if snapshot is not None:
                intent.status = "submitted"
                intent.snapshot = snapshot.model_dump(mode="json")
                session.commit()
                return snapshot
            intent.status = "unknown"
            session.commit()
            raise OrderOutcomeUnknown("order outcome is unknown; broker lookup did not confirm it")

        rejection = risk_rejection or (
            "missing_risk_context"
            if risk_context is None
            else evaluate_pretrade_risk(
                context=risk_context,
                mode=broker.mode.value,
                account_id=broker_account_id,
                signal_session=request.signal_session,
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
            )
        )
        if rejection is not None:
            snapshot = _rejected_order(request, broker.mode, rejection)
            intent.status = "rejected"
            intent.snapshot = snapshot.model_dump(mode="json")
            session.commit()
            return snapshot

        try:
            snapshot = broker.submit_order(request)
        except Exception:
            snapshot = None
        if _snapshot_matches_request(snapshot, request, broker.mode):
            intent.status = "submitted"
            intent.snapshot = snapshot.model_dump(mode="json")
            session.commit()
            return snapshot

        snapshot = _lookup_order_intent(broker, request)
        if snapshot is not None:
            intent.status = "submitted"
            intent.snapshot = snapshot.model_dump(mode="json")
            session.commit()
            return snapshot
        intent.status = "unknown"
        session.commit()
        raise OrderOutcomeUnknown("order outcome is unknown; broker lookup did not confirm it")


def _rejected_order(request: MarketOrderRequest, mode: ExecutionMode, reason: str) -> OrderSnapshot:
    return OrderSnapshot(
        mode=mode,
        client_order_id=request.client_order_id,
        symbol=request.symbol,
        side=request.side,
        quantity=request.quantity,
        signal_session=request.signal_session,
        eligible_session=request.eligible_session,
        status="rejected",
        rejection_reason=reason,
        filled_quantity=0,
        average_fill_price_usd=None,
    )


def _validate_broker_account_id(account_id: str) -> None:
    if (
        not isinstance(account_id, str)
        or not account_id
        or account_id != account_id.strip()
        or len(account_id) > 128
    ):
        raise ValueError("broker_account_id must be nonblank, unpadded, and at most 128 characters")


def _validate_broker_account(broker: Broker, account_id: str) -> None:
    _validate_broker_account_id(account_id)
    account = broker.get_account()
    if account.mode is not broker.mode or account.account_id != account_id:
        raise ValueError("broker account does not match requested execution scope")


def _active_orders(orders: list[OrderSnapshot]) -> list[OrderSnapshot]:
    return [order for order in orders if order.status in ("accepted", "partially_filled")]


def _cancel_active_orders(broker: Broker, orders: list[OrderSnapshot]) -> dict[str, list]:
    canceled: list[str] = []
    failures: list[dict[str, str]] = []
    for original in _active_orders(orders):
        key = original.broker_order_id or original.client_order_id
        try:
            canceled_order = broker.cancel_order(original.client_order_id)
        except Exception:
            failures.append({"order_id": key, "code": "cancel_failed"})
            continue
        if not _order_snapshot_progresses(original, canceled_order):
            failures.append({"order_id": key, "code": "cancel_response_mismatch"})
        elif canceled_order.status == "canceled":
            canceled.append(key)
        elif canceled_order.status in ("accepted", "partially_filled"):
            failures.append({"order_id": key, "code": "cancel_not_confirmed"})
        else:
            failures.append({"order_id": key, "code": "cancel_not_confirmed"})
    return {"canceled_order_ids": canceled, "failures": failures}


def _snapshot_matches_order_identity(snapshot: OrderSnapshot, original: OrderSnapshot) -> bool:
    return (
        snapshot.mode is original.mode
        and snapshot.client_order_id == original.client_order_id
        and snapshot.broker_order_id == original.broker_order_id
        and snapshot.symbol == original.symbol
        and snapshot.side == original.side
        and snapshot.quantity == original.quantity
        and snapshot.signal_session == original.signal_session
        and snapshot.eligible_session == original.eligible_session
    )


def _order_snapshot_progresses(previous: OrderSnapshot, current: OrderSnapshot) -> bool:
    """Require stable order identity and a non-regressing broker lifecycle snapshot."""
    if not _snapshot_matches_order_identity(current, previous):
        return False
    if current.filled_quantity < previous.filled_quantity:
        return False
    if (
        current.filled_quantity == previous.filled_quantity
        and current.average_fill_price_usd != previous.average_fill_price_usd
    ):
        return False
    if previous.status in {"filled", "canceled", "rejected"}:
        return (
            current.status == previous.status
            and current.filled_quantity == previous.filled_quantity
            and current.average_fill_price_usd == previous.average_fill_price_usd
            and current.rejection_reason == previous.rejection_reason
        )
    allowed_next_statuses = {
        "accepted": {"accepted", "partially_filled", "filled", "canceled", "rejected"},
        "partially_filled": {"partially_filled", "filled", "canceled"},
    }
    return current.status in allowed_next_statuses.get(previous.status, set())


def _activate_emergency_stop(session: Session, broker: Broker, account_id: str) -> None:
    _latch_emergency_stop(session, broker.mode.value, account_id)


def _latch_emergency_stop(session: Session, broker_mode: str, account_id: str) -> None:
    key = (broker_mode, account_id)
    if session.get(BrokerEmergencyStop, key) is None:
        session.add(
            BrokerEmergencyStop(
                broker_mode=key[0], broker_account_id=key[1], created_at=datetime.now(timezone.utc)
            )
        )
        session.commit()


def emergency_stop(session: Session, broker: Broker, account_id: str) -> dict[str, list]:
    """Latch execution off, then best-effort cancel active remote orders."""
    _validate_broker_account_id(account_id)
    with _order_submission_lock:
        _activate_emergency_stop(session, broker, account_id)
        try:
            _validate_broker_account(broker, account_id)
        except Exception:
            return {
                "canceled_order_ids": [],
                "failures": [{"order_id": "*", "code": "account_validation_failed"}],
            }
        try:
            orders = broker.list_orders()
        except Exception:
            return {
                "canceled_order_ids": [],
                "failures": [{"order_id": "*", "code": "order_list_failed"}],
            }
        return _cancel_active_orders(broker, orders)


def reconcile_broker_orders(session: Session, broker: Broker, account_id: str) -> dict[str, Any]:
    """Refresh local intents from remote broker state and fail closed on discrepancies."""
    _validate_broker_account_id(account_id)
    with _order_submission_lock:
        try:
            _validate_broker_account(broker, account_id)
        except Exception:
            _activate_emergency_stop(session, broker, account_id)
            return {
                "updated_order_ids": [],
                "discrepancies": ["account_validation_failed"],
                "canceled_order_ids": [],
                "failures": [{"order_id": "*", "code": "account_validation_failed"}],
            }
        try:
            remote = broker.list_orders()
        except Exception:
            _activate_emergency_stop(session, broker, account_id)
            return {
                "updated_order_ids": [],
                "discrepancies": ["order_list_failed"],
                "canceled_order_ids": [],
                "failures": [{"order_id": "*", "code": "order_list_failed"}],
            }
        intents = list(
            session.scalars(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_mode == broker.mode.value,
                    BrokerOrderIntent.broker_account_id == account_id,
                )
            )
        )
        by_client: dict[str, list[OrderSnapshot]] = {}
        by_remote: dict[str, list[OrderSnapshot]] = {}
        for order in remote:
            by_client.setdefault(order.client_order_id, []).append(order)
            if order.broker_order_id:
                by_remote.setdefault(order.broker_order_id, []).append(order)
        discrepancies: set[str] = set()
        if any(len(items) > 1 for items in by_client.values()) or any(
            len(items) > 1 for items in by_remote.values()
        ):
            discrepancies.add("duplicate_remote_orders")
        intents_by_client = {intent.client_order_id: intent for intent in intents}
        updated: list[str] = []
        for intent in intents:
            matches = by_client.get(intent.client_order_id, [])
            try:
                local_snapshot = (
                    OrderSnapshot.model_validate(intent.snapshot) if intent.snapshot else None
                )
                request = MarketOrderRequest.model_validate(intent.request)
            except Exception:
                discrepancies.add("local_intent_invalid")
                continue
            if intent.status not in ("intent", "unknown", "submitted", "rejected") or (
                intent.status == "rejected"
                and (local_snapshot is None or local_snapshot.status != "rejected")
            ):
                discrepancies.add("local_intent_invalid")
                continue
            if len(matches) > 1:
                continue
            if not matches:
                if (
                    intent.status in ("intent", "unknown")
                    or (
                        intent.status == "submitted"
                        and local_snapshot is not None
                        and local_snapshot.status in ("accepted", "partially_filled")
                    )
                    or (intent.status == "submitted" and local_snapshot is None)
                ):
                    discrepancies.add("local_order_missing_remotely")
                continue
            remote_order = matches[0]
            if (
                intent.status == "rejected"
                or not _snapshot_matches_request(remote_order, request, broker.mode)
                or (
                    local_snapshot is not None
                    and not _order_snapshot_progresses(local_snapshot, remote_order)
                )
            ):
                discrepancies.add("remote_order_mismatch")
                continue
            intent.status = "submitted"
            intent.snapshot = remote_order.model_dump(mode="json")
            updated.append(intent.client_order_id)
        for order in remote:
            if order.client_order_id not in intents_by_client and order.status in (
                "accepted",
                "partially_filled",
            ):
                discrepancies.add("untracked_active_order")
        if discrepancies:
            session.commit()
            _activate_emergency_stop(session, broker, account_id)
            cancel = _cancel_active_orders(broker, remote)
        else:
            session.commit()
            cancel = {"canceled_order_ids": [], "failures": []}
        return {"updated_order_ids": updated, "discrepancies": sorted(discrepancies), **cancel}


def clear_emergency_stop(session: Session, broker: Broker, account_id: str) -> None:
    """Clear the stop only after an entirely safe local and remote order audit."""
    _validate_broker_account_id(account_id)
    with _order_submission_lock:
        _validate_broker_account(broker, account_id)
        remote = broker.list_orders()
        if _active_orders(remote):
            raise ValueError("active remote orders prevent clearing emergency stop")
        if len({order.client_order_id for order in remote}) != len(remote):
            raise ValueError("duplicate remote orders prevent clearing emergency stop")
        broker_order_ids = [order.broker_order_id for order in remote if order.broker_order_id]
        if len(set(broker_order_ids)) != len(broker_order_ids):
            raise ValueError("duplicate remote order IDs prevent clearing emergency stop")
        intents = list(
            session.scalars(
                select(BrokerOrderIntent).where(
                    BrokerOrderIntent.broker_mode == broker.mode.value,
                    BrokerOrderIntent.broker_account_id == account_id,
                )
            )
        )
        for intent in intents:
            if intent.status in ("intent", "unknown"):
                raise ValueError("unresolved local intents prevent clearing emergency stop")
            try:
                snapshot = (
                    OrderSnapshot.model_validate(intent.snapshot) if intent.snapshot else None
                )
            except Exception as exc:
                raise ValueError("malformed local orders prevent clearing emergency stop") from exc
            if intent.status == "submitted" and (
                snapshot is None or snapshot.status in ("accepted", "partially_filled")
            ):
                raise ValueError(
                    "active or unresolved local orders prevent clearing emergency stop"
                )
            if intent.status == "rejected" and (snapshot is None or snapshot.status != "rejected"):
                raise ValueError("unresolved local intents prevent clearing emergency stop")
            if intent.status not in ("submitted", "rejected"):
                raise ValueError("unresolved local intents prevent clearing emergency stop")
        by_client: dict[str, list[OrderSnapshot]] = {}
        for order in remote:
            by_client.setdefault(order.client_order_id, []).append(order)
        for order in remote:
            matches = [
                intent for intent in intents if intent.client_order_id == order.client_order_id
            ]
            if len(by_client[order.client_order_id]) > 1 or not matches:
                if order.status in ("accepted", "partially_filled"):
                    raise ValueError("order discrepancies prevent clearing emergency stop")
                continue
            intent = matches[0]
            if (
                (
                    intent.status == "rejected"
                    and broker.mode is not ExecutionMode.LOCAL_SIMULATED
                )
                or not _snapshot_matches_request(
                    order, MarketOrderRequest.model_validate(intent.request), broker.mode
                )
                or (
                    intent.snapshot is not None
                    and not _order_snapshot_progresses(
                        OrderSnapshot.model_validate(intent.snapshot), order
                    )
                )
            ):
                raise ValueError("order discrepancies prevent clearing emergency stop")
        session.execute(
            delete(BrokerEmergencyStop).where(
                BrokerEmergencyStop.broker_mode == broker.mode.value,
                BrokerEmergencyStop.broker_account_id == account_id,
            )
        )
        session.commit()


def _lookup_order_intent(broker: Broker, request: MarketOrderRequest) -> OrderSnapshot | None:
    try:
        snapshot = broker.get_order(request.client_order_id)
    except Exception:
        return None
    return snapshot if _snapshot_matches_request(snapshot, request, broker.mode) else None


def _snapshot_matches_request(
    snapshot: OrderSnapshot | None, request: MarketOrderRequest, broker_mode
) -> bool:
    return isinstance(snapshot, OrderSnapshot) and (
        snapshot.client_order_id == request.client_order_id
        and snapshot.symbol == request.symbol
        and snapshot.side == request.side
        and snapshot.quantity == request.quantity
        and snapshot.signal_session == request.signal_session
        and snapshot.eligible_session == request.eligible_session
        and snapshot.mode == broker_mode
    )


def _ensure_database(settings: Settings):
    settings.ensure_directories()
    db_path = str(settings.database_path)
    with _database_lock:
        engine = _engines.get(db_path)
        if engine is None:
            engine = create_engine(f"sqlite:///{db_path}")
            _engines[db_path] = engine
        if db_path not in _migrated_databases:
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            command.upgrade(config, "head")
            _migrated_databases.add(db_path)
    return engine


def get_session():
    try:
        engine = _ensure_database(Settings.from_env())
    except RuntimeError as error:
        if not str(error).startswith("refusing symlinked data directory:"):
            raise
        raise HTTPException(409, "managed_data_path_unsafe") from None
    with Session(engine) as session:
        yield session


def _local_paper_max_symbol_weight(session: Session) -> float | None:
    setting = session.get(LocalPaperRiskSettings, 1)
    if setting is None:
        return None
    weight = setting.max_symbol_weight
    if (
        isinstance(weight, bool)
        or not isinstance(weight, (int, float))
        or not isfinite(weight)
        or not 0 <= weight <= MAX_SYMBOL_WEIGHT
    ):
        return None
    return float(weight)


def _interrupt_supervised_sessions(
    session: Session,
    now: datetime,
    process_id: int | None = None,
    pending_error: str = "worker interrupted before signal completion",
) -> None:
    query = select(SupervisedPaperSession).where(SupervisedPaperSession.status == "active")
    if process_id is not None:
        query = query.where(SupervisedPaperSession.process_id == process_id)
    for row in session.scalars(query):
        row.status = "interrupted"
        row.process_id = None
        row.connection_state = "disconnected"
        row.heartbeat_at = now
        row.stopped_at = now
        if row.pending_signal_session is not None:
            _finish_pending_target_snapshot(
                session,
                row.id,
                row.pending_signal_session,
                status="failed",
                error=pending_error,
            )
            row.pending_signal_session = None
            row.last_signal_status = "failed"
            row.last_risk_outcome = "passed" if row.last_signal_order_ids else "not_applicable"
            row.last_signal_at = now
            row.last_error = pending_error


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _worker, _worker_stop, _supervised_session_worker, _supervised_session_worker_stop
    settings = Settings.from_env()
    settings.ensure_directories()
    try:
        with advisory_lock(settings.config_dir / "instance.lock", blocking=False):
            _ensure_database(settings)
            with Session(_engines[str(settings.database_path)]) as session:
                now = datetime.now(timezone.utc)
                interrupted = session.scalars(
                    select(BacktestJob).where(BacktestJob.status == "running")
                )
                artifact_store = BacktestArtifactStore(settings.backtests_dir)
                for job in interrupted:
                    if job.artifact_id is not None:
                        try:
                            artifact_store.read(job.artifact_id)
                        except Exception:
                            job.artifact_id = None
                        else:
                            job.status, job.phase, job.finished_at, job.error = (
                                "completed",
                                "completed",
                                now,
                                None,
                            )
                            if type(job.total_sessions) is int and job.total_sessions > 0:
                                job.completed_sessions = job.total_sessions
                            continue
                    job.status, job.phase, job.finished_at, job.error = (
                        "failed", "failed", now, "interrupted by restart"
                    )
                ingestion_jobs = session.scalars(
                    select(MarketDataIngestionJob).where(MarketDataIngestionJob.status == "running")
                )
                for job in ingestion_jobs:
                    job.status, job.finished_at, job.error = "failed", now, "interrupted by restart"
                _interrupt_supervised_sessions(session, now)
                session.commit()
            _worker_stop = Event()
            _worker = Thread(target=_backtest_worker, args=(_worker_stop,), name="backtest-worker")
            _supervised_session_worker_stop = Event()
            _supervised_session_worker = Thread(
                target=_supervised_paper_session_worker,
                args=(_supervised_session_worker_stop,),
                name="supervised-paper-session-worker",
            )
            started_workers: list[Thread] = []
            try:
                _worker.start()
                started_workers.append(_worker)
                _supervised_session_worker.start()
                started_workers.append(_supervised_session_worker)
            except BaseException:
                _worker_stop.set()
                _supervised_session_worker_stop.set()
                for worker in started_workers:
                    worker.join()
                _worker = _worker_stop = None
                _supervised_session_worker = _supervised_session_worker_stop = None
                raise
            try:
                yield
            finally:
                _worker_stop.set()
                _supervised_session_worker_stop.set()
                _worker.join()
                _supervised_session_worker.join()
                with Session(_engines[str(settings.database_path)]) as session:
                    _interrupt_supervised_sessions(
                        session, datetime.now(timezone.utc), process_id=os.getpid()
                    )
                    session.commit()
                _worker = _worker_stop = None
                _supervised_session_worker = _supervised_session_worker_stop = None
    except LockUnavailableError as error:
        raise RuntimeError("another QuantLab API process already owns the instance lock") from error


app = FastAPI(title="QuantLab API", lifespan=lifespan)
_ALLOWED_FRONTEND_ORIGINS = Settings.from_env().frontend_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_ALLOWED_FRONTEND_ORIGINS),
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def enforce_local_api_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if (
        request.url.path.startswith("/api/")
        and origin is not None
        and origin not in _ALLOWED_FRONTEND_ORIGINS
    ):
        return JSONResponse(status_code=403, content={"detail": "origin not allowed"})
    response = await call_next(request)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers["cache-control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error_response(_: Request, error: RequestValidationError):
    # Pydantic's default 422 body echoes the submitted input, which may contain credentials.
    details = [
        {key: item[key] for key in ("loc", "msg", "type") if key in item} for item in error.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": details})


def _code_revision() -> str:
    package_root = Path(__file__).resolve().parents[3]
    manifest_path = package_root / "release-manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            revision = manifest.get("source_commit")
            if (
                manifest.get("format") == "quantlab-macos-arm64-v1"
                and isinstance(revision, str)
                and re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", revision)
            ):
                return revision.lower()
        except Exception:
            pass
        raise ValueError("code revision unavailable")

    revision = os.environ.get("QUANTLAB_CODE_REVISION")
    if revision is None:
        try:
            revision = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=Path(__file__).resolve().parents[3],
                check=True,
                capture_output=True,
                text=True,
                timeout=3,
            ).stdout.strip()
        except Exception:
            revision = ""
    if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", revision):
        raise ValueError("code revision unavailable")
    return revision.lower()


def _validated_strategy_config(config: object) -> dict[str, Any]:
    optimizer_fields = {
        "risk_aversion",
        "turnover_penalty",
        "min_cash_weight",
        "symbol_max_weights",
        "sector_exposures_by_session",
        "max_sector_exposure",
    }
    if not isinstance(config, dict) or set(config) - {
        "universe_id",
        "eligibility_source",
        "eligible_symbols_by_session",
        "threshold",
        "max_weight",
        "allocation_method",
        "model_artifact_id",
        "availability_policy",
        "signal_cutoff_time",
        *optimizer_fields,
    }:
        raise ValueError("invalid baseline strategy configuration")
    default_universe = "universe_id" in config
    if default_universe:
        if (
            config["universe_id"] != DEFAULT_ETF_UNIVERSE_ID
            or "eligible_symbols_by_session" in config
            or set(config) & {"sector_exposures_by_session", "max_sector_exposure"}
            or (
                "eligibility_source" in config
                and config["eligibility_source"] != DEFAULT_ETF_ELIGIBILITY_SOURCE
            )
        ):
            raise ValueError("invalid baseline strategy configuration")
        source = DEFAULT_ETF_ELIGIBILITY_SOURCE
        membership = None
    else:
        source = config.get("eligibility_source")
        if (
            not isinstance(source, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ./_—-]{0,63}", source)
            or re.search(
                r"(?i)(?:^|[^a-z0-9])(?:token|secret|password|credential|key)(?:$|[^a-z0-9])",
                source,
            )
        ):
            raise ValueError("invalid baseline strategy configuration")
        raw_membership = config.get("eligible_symbols_by_session")
        if not isinstance(raw_membership, dict):
            raise ValueError("invalid baseline strategy configuration")
        membership = {}
    try:
        if not default_universe:
            for key, values in raw_membership.items():
                if not isinstance(key, str) or date.fromisoformat(key).isoformat() != key:
                    raise ValueError
                if not isinstance(values, list) or any(
                    not isinstance(value, str) for value in values
                ):
                    raise ValueError
                normalized_symbols = [_symbol(value) for value in values]
                if len(normalized_symbols) != len(set(normalized_symbols)):
                    raise ValueError
                membership[key] = sorted(normalized_symbols)
        threshold = config.get("threshold", 0.0)
        max_weight = config.get("max_weight", 0.20)
        allocation_method = config.get("allocation_method", "equal_weight")
        availability_policy = config.get("availability_policy", "reconstructed_assumption")
        signal_cutoff_time = config.get("signal_cutoff_time", "19:00")
        if (
            availability_policy not in {"observed_receipt", "reconstructed_assumption"}
            or not isinstance(signal_cutoff_time, str)
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", signal_cutoff_time)
            or datetime_time.fromisoformat(signal_cutoff_time) < datetime_time(16)
        ):
            raise ValueError
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not isfinite(threshold)
            or isinstance(max_weight, bool)
            or not isinstance(max_weight, (int, float))
            or not isfinite(max_weight)
            or not 0 < max_weight <= 1
            or allocation_method not in {"equal_weight", "mean_variance"}
        ):
            raise ValueError
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError("invalid baseline strategy configuration") from None
    normalized = {
        **(
            {"universe_id": DEFAULT_ETF_UNIVERSE_ID}
            if default_universe
            else {"eligible_symbols_by_session": membership}
        ),
        "eligibility_source": source,
        "threshold": float(threshold),
        "max_weight": float(max_weight),
        "allocation_method": allocation_method,
        "availability_policy": availability_policy,
        "signal_cutoff_time": signal_cutoff_time,
    }
    artifact_id = config.get("model_artifact_id")
    if artifact_id is not None:
        if not isinstance(artifact_id, str) or not re.fullmatch(r"[0-9a-f]{64}", artifact_id):
            raise ValueError("invalid model artifact ID")
        normalized["model_artifact_id"] = artifact_id
    if allocation_method == "equal_weight":
        if set(config) & optimizer_fields:
            raise ValueError("invalid baseline strategy configuration")
        return normalized

    try:
        risk_aversion = config["risk_aversion"]
        turnover_penalty = config["turnover_penalty"]
        min_cash_weight = config.get("min_cash_weight", 0.0)
        if (
            isinstance(risk_aversion, bool)
            or not isinstance(risk_aversion, (int, float))
            or not isfinite(risk_aversion)
            or risk_aversion <= 0
            or isinstance(turnover_penalty, bool)
            or not isinstance(turnover_penalty, (int, float))
            or not isfinite(turnover_penalty)
            or turnover_penalty < 0
            or isinstance(min_cash_weight, bool)
            or not isinstance(min_cash_weight, (int, float))
            or not isfinite(min_cash_weight)
            or not 0 <= min_cash_weight <= 1
        ):
            raise ValueError
        normalized.update(
            risk_aversion=float(risk_aversion),
            turnover_penalty=float(turnover_penalty),
            min_cash_weight=float(min_cash_weight),
        )

        raw_caps = config.get("symbol_max_weights")
        if raw_caps is not None:
            if not isinstance(raw_caps, dict):
                raise ValueError
            caps = {}
            for raw_symbol, value in raw_caps.items():
                if not isinstance(raw_symbol, str):
                    raise ValueError
                symbol = _symbol(raw_symbol)
                if (
                    symbol in caps
                    or isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not isfinite(value)
                    or not 0 <= value <= 1
                ):
                    raise ValueError
                caps[symbol] = float(value)
            normalized["symbol_max_weights"] = dict(sorted(caps.items()))

        raw_sector_rows = config.get("sector_exposures_by_session")
        max_sector_exposure = config.get("max_sector_exposure")
        if (raw_sector_rows is None) != (max_sector_exposure is None):
            raise ValueError
        if raw_sector_rows is not None:
            if (
                not isinstance(raw_sector_rows, dict)
                or not raw_sector_rows
                or isinstance(max_sector_exposure, bool)
                or not isinstance(max_sector_exposure, (int, float))
                or not isfinite(max_sector_exposure)
                or not 0 <= max_sector_exposure <= 1
            ):
                raise ValueError
            sector_rows = {}
            for raw_session, raw_symbols in raw_sector_rows.items():
                session = date.fromisoformat(raw_session)
                if (
                    not isinstance(raw_session, str)
                    or session.isoformat() != raw_session
                    or not is_xnys_session(session)
                    or not isinstance(raw_symbols, dict)
                    or not raw_symbols
                ):
                    raise ValueError
                symbols = {}
                for raw_symbol, raw_sectors in raw_symbols.items():
                    if not isinstance(raw_symbol, str) or not isinstance(raw_sectors, dict):
                        raise ValueError
                    symbol = _symbol(raw_symbol)
                    if symbol in symbols or not raw_sectors:
                        raise ValueError
                    sectors = {}
                    for sector, fraction in raw_sectors.items():
                        if (
                            not isinstance(sector, str)
                            or not sector
                            or sector != sector.strip()
                            or isinstance(fraction, bool)
                            or not isinstance(fraction, (int, float))
                            or not isfinite(fraction)
                            or not 0 <= fraction <= 1
                        ):
                            raise ValueError
                        sectors[sector] = float(fraction)
                    if abs(fsum(sectors.values()) - 1) > 1e-9:
                        raise ValueError
                    symbols[symbol] = dict(sorted(sectors.items()))
                sector_rows[raw_session] = dict(sorted(symbols.items()))
            normalized["sector_exposures_by_session"] = dict(sorted(sector_rows.items()))
            normalized["max_sector_exposure"] = float(max_sector_exposure)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("invalid baseline strategy configuration") from None
    return normalized


def _signal_cutoff_datetime(signal_session: date, cutoff_time: str) -> datetime:
    if (
        not isinstance(signal_session, date)
        or isinstance(signal_session, datetime)
        or not isinstance(cutoff_time, str)
        or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", cutoff_time)
    ):
        raise ValueError("signal cutoff is invalid")
    parsed_time = datetime_time.fromisoformat(cutoff_time)
    if parsed_time < datetime_time(16):
        raise ValueError("signal cutoff must be at or after 16:00 ET")
    return datetime.combine(signal_session, parsed_time, tzinfo=ZoneInfo("America/New_York"))


def _signal_data_availability(
    bars: tuple[Any, ...],
    signal_session: date,
    cutoff_time: str,
    *,
    observations: tuple[dict[str, Any], ...] = (),
) -> dict[str, str]:
    if observations and any(is_verified_synthetic_bar(bar) for bar in bars):
        raise ValueError("synthetic bars cannot establish provider receipt availability")
    if bars and all(is_verified_synthetic_bar(bar) for bar in bars):
        return {
            "status": "synthetic_only_not_market_evidence",
            "basis": "synthetic data has no provider availability",
        }
    cutoff = _signal_cutoff_datetime(signal_session, cutoff_time)
    if observations:
        lineage = [
            {
                "symbol": item["symbol"],
                "session": item["session"].isoformat(),
                "observation_id": item["observation_id"],
                "retrieved_at": item["retrieved_at"].isoformat(),
                "content_sha256": item["content_sha256"],
            }
            for item in sorted(
                observations, key=lambda row: (row["symbol"], row["session"], row["observation_id"])
            )
        ]
        lineage_sha256 = hashlib.sha256(
            json.dumps(lineage, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        return {
            "status": "observed_receipt",
            "basis": "explicit provider receipts no later than signal cutoff",
            "signal_cutoff": cutoff.isoformat(),
            "receipt_lineage_sha256": lineage_sha256,
        }
    return {
        "status": "reconstructed_assumption",
        "basis": "current snapshot assumed available after close",
        "signal_cutoff": cutoff.isoformat(),
        "assumption": (
            "Current stored bars are treated as available by the signal cutoff; "
            "provider publication and correction times are unverified."
        ),
    }


def _select_signal_history(
    store: ParquetMarketDataStore,
    symbols: set[str],
    start: date,
    end: date,
    signal_session: date,
    availability_policy: str,
    cutoff_time: str,
) -> tuple[tuple[Any, ...], dict[str, str], tuple[dict[str, Any], ...]]:
    if availability_policy not in {"observed_receipt", "reconstructed_assumption"}:
        raise ValueError("availability policy is invalid")
    if availability_policy == "observed_receipt":
        return _select_observed_signal_history(
            {
                symbol: store.get_daily_observations(symbol, start, end)
                for symbol in sorted(symbols)
            },
            symbols,
            start,
            end,
            signal_session,
            cutoff_time,
        )
    _signal_cutoff_datetime(signal_session, cutoff_time)
    bars = tuple(
        bar
        for symbol in sorted(symbols)
        for bar in store.get_daily(symbol, start, end)
    )
    return bars, _signal_data_availability(bars, signal_session, cutoff_time), ()


def _select_observed_signal_history(
    history_by_symbol: dict[str, tuple[dict[str, Any], ...]],
    symbols: set[str],
    start: date,
    end: date,
    signal_session: date,
    cutoff_time: str,
) -> tuple[tuple[Any, ...], dict[str, str], tuple[dict[str, Any], ...]]:
    cutoff = _signal_cutoff_datetime(signal_session, cutoff_time)
    selected_by_symbol: list[dict[str, Any]] = []
    for symbol in sorted(symbols):
        latest_by_session = {}
        for observation in history_by_symbol.get(symbol, ()):
            session = observation["session"]
            if start <= session <= end and observation["retrieved_at"] <= cutoff:
                latest_by_session[session] = observation
        selected_by_symbol.extend(
            latest_by_session[session] for session in sorted(latest_by_session)
        )
    observations = tuple(selected_by_symbol)
    if not observations:
        raise ValueError("provider receipts are unavailable before the signal cutoff")
    bars = tuple(observation["bar"] for observation in observations)
    availability = _signal_data_availability(
        bars, signal_session, cutoff_time, observations=observations
    )
    return bars, availability, observations


def _strategy_membership_by_session(
    config: dict[str, Any],
    sessions: tuple[date, ...],
    missing_session_error: str = "missing eligibility session",
) -> dict[date, tuple[str, ...]]:
    if config.get("universe_id") == DEFAULT_ETF_UNIVERSE_ID:
        return {session: default_etf_symbols_for_session(session) for session in sessions}
    raw_membership = config.get("eligible_symbols_by_session")
    if not isinstance(raw_membership, dict):
        raise ValueError("eligibility map required")
    membership = {}
    for session in sessions:
        values = raw_membership.get(session.isoformat())
        if not isinstance(values, list):
            raise ValueError(missing_session_error)
        membership[session] = tuple(_symbol(value) for value in values)
    return membership


def _execute_backtest(
    snapshot: dict[str, Any],
    settings: Settings,
    progress_callback: Callable[[str, int, int | None], None] | None = None,
    artifact_id_callback: Callable[[str], None] | None = None,
) -> str:
    if progress_callback is not None:
        progress_callback("preparing", 0, None)
    params = snapshot["parameters"]
    config = _validated_strategy_config(snapshot["strategy_config"])
    if not isinstance(config.get("eligibility_source"), str) or not config.get(
        "eligibility_source"
    ):
        raise ValueError("eligibility source required")
    start, end = date.fromisoformat(params["start"]), date.fromisoformat(params["end"])
    if start > end:
        raise ValueError("start must be on or before end")
    selected_model = None
    model_registration = snapshot.get("model_registration")
    if config.get("model_artifact_id") is not None:
        if (
            not isinstance(model_registration, dict)
            or model_registration.get("artifact_id") != config["model_artifact_id"]
        ):
            raise ValueError("registered model snapshot is invalid")
        selected_model, model_manifest = ModelBundleStore(settings.models_dir).load(
            config["model_artifact_id"]
        )
        target = "absolute_five_session_open_to_open_return"
        if (
            model_registration.get("target") != target
            or model_registration.get("model_type") != model_manifest.get("model_type")
            or model_registration.get("bundle_version") != model_manifest.get("model_version")
            or model_registration.get("feature_columns") != list(FEATURE_COLUMNS)
            or model_manifest.get("target") != target
            or model_manifest.get("feature_columns") != list(FEATURE_COLUMNS)
            or not isinstance(model_registration.get("registry_version"), int)
            or model_registration.get("registry_version", 0) < 1
        ):
            raise ValueError("registered model does not match the supported forecast contract")
        training_job = model_manifest["training_job"]
        training_dataset = training_job["dataset"]
        dataset_manifest = None
        dataset_manifest_sha256 = training_dataset["manifest_sha256"]
        with Session(_ensure_database(settings)) as session:
            if training_dataset["provider"].casefold() == "synthetic":
                dataset_row = session.get(TrainingDatasetManifest, dataset_manifest_sha256)
                if dataset_row is not None:
                    dataset_manifest_bytes = dataset_row.manifest_json.encode("utf-8")
                    if (
                        hashlib.sha256(dataset_manifest_bytes).hexdigest()
                        != dataset_manifest_sha256
                    ):
                        raise ValueError("stored dataset manifest hash mismatch")
                    dataset_manifest = _load_dataset_manifest(
                        dataset_manifest_bytes, training_job, allow_synthetic=True
                    )
            else:
                dataset_manifest = _load_model_dataset_manifest(
                    session, training_job
                )
                _require_model_dataset_scopes(
                    dataset_manifest,
                    "personal_research_allowed",
                    "derived_artifacts_allowed",
                    "local_visualization_allowed",
                )
        if (
            model_registration.get("dataset_provider", training_dataset["provider"])
            != training_dataset["provider"]
            or model_registration.get(
                "dataset_manifest_sha256", training_dataset["manifest_sha256"]
            )
            != training_dataset["manifest_sha256"]
        ):
            raise ValueError("registered model dataset lineage does not match its bundle")
        if (
            training_dataset["provider"] != "synthetic"
            and not isinstance(model_registration.get("dataset_license_review"), dict)
        ):
            raise ValueError("registered model dataset rights review is missing")
        bundle_holdout_end = training_dataset["holdout_end"]
        if "holdout_end" in model_registration and (
            not isinstance(model_registration["holdout_end"], str)
            or model_registration["holdout_end"] != bundle_holdout_end
        ):
            raise ValueError("registered model final holdout does not match its bundle")
        holdout_end = date.fromisoformat(bundle_holdout_end)
        if start <= holdout_end:
            raise ValueError("backtest must start strictly after model final holdout")
    sessions = xnys_sessions(start, end)
    if not sessions:
        raise ValueError("requested range has no XNYS sessions")
    previous_session = previous_xnys_session(start)
    warmup_sessions = xnys_sessions(
        previous_session - timedelta(days=365), start - timedelta(days=1)
    )[-200:]
    feature_sessions = (*warmup_sessions, *sessions)
    data_end = next_xnys_session(end)
    membership = _strategy_membership_by_session(config, feature_sessions)
    symbols = {symbol for values in membership.values() for symbol in values} | {"SPY"}
    needs_optimizer_history = config["allocation_method"] == "mean_variance" and bool(
        weekly_rebalance_sessions(start, end)
    )
    history_start = date(start.year - 7, 1, 1) if needs_optimizer_history else min(feature_sessions)
    bars = []
    observation_history = {}
    with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
        for symbol in sorted(symbols):
            bars.extend(store.get_daily(symbol, history_start, data_end))
            if config["availability_policy"] == "observed_receipt":
                observation_history[symbol] = store.get_daily_observations(
                    symbol, history_start, data_end
                )
    if any(
        not _stored_bar_allows_v2_scopes(
            bar,
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "local_visualization_allowed",
        )
        for bar in bars
    ):
        raise ValueError("backtest input data rights are not affirmative")
    by_symbol_session = {(bar.symbol, bar.session) for bar in bars}
    if any(
        (symbol, session) not in by_symbol_session
        for session in feature_sessions
        for symbol in membership[session]
    ):
        raise ValueError("eligible symbol bars missing")
    if any(("SPY", session) not in by_symbol_session for session in feature_sessions):
        raise ValueError("SPY bars missing")
    feature_bars = tuple(bar for bar in bars if min(feature_sessions) <= bar.session <= end)
    signal_bars_by_session = {}
    optimizer_history_by_session = {}
    optimizer_features_by_session = {}
    availability_by_session = {}
    if config["availability_policy"] == "observed_receipt":
        signal_feature_frames = []
        optimizer_sessions = set(weekly_rebalance_sessions(start, end))
        snapshot_membership = {}
        for signal_session in sessions:
            snapshot_bars, availability, observations = _select_observed_signal_history(
                observation_history,
                symbols,
                history_start,
                signal_session,
                signal_session,
                config["signal_cutoff_time"],
            )
            if any(
                not _stored_bar_allows_v2_scopes(
                    bar,
                    "personal_research_allowed",
                    "source_retention_allowed",
                    "derived_artifacts_allowed",
                    "local_visualization_allowed",
                )
                for bar in snapshot_bars
            ):
                raise ValueError("backtest input data rights are not affirmative")
            snapshot_by_key = {(bar.symbol, bar.session): bar for bar in snapshot_bars}
            signal_feature_sessions = tuple(
                session for session in feature_sessions if session <= signal_session
            )
            if any(
                (symbol, session) not in snapshot_by_key
                for session in signal_feature_sessions
                for symbol in membership[session]
            ):
                raise ValueError("eligible symbol receipt history missing at signal cutoff")
            if any(("SPY", session) not in snapshot_by_key for session in signal_feature_sessions):
                raise ValueError("SPY receipt history missing at signal cutoff")
            selected_feature_bars = tuple(
                bar
                for bar in snapshot_bars
                if min(feature_sessions) <= bar.session <= signal_session
            )
            if not snapshot_membership:
                snapshot_membership = {
                    session: membership[session]
                    for session in feature_sessions
                    if session <= signal_session
                }
            else:
                snapshot_membership[signal_session] = membership[signal_session]
            session_features = build_point_in_time_features(
                selected_feature_bars, snapshot_membership
            ).filter(pl.col("session") == signal_session)
            signal_feature_frames.append(session_features)
            signal_bars_by_session[signal_session] = tuple(
                bar for bar in selected_feature_bars if bar.session == signal_session
            )
            availability_by_session[signal_session] = availability
            if signal_session in optimizer_sessions:
                optimizer_history_by_session[signal_session] = tuple(
                    bar for bar in snapshot_bars if bar.session <= signal_session
                )
                optimizer_features_by_session[signal_session] = selected_feature_bars
        features = pl.concat(signal_feature_frames) if signal_feature_frames else pl.DataFrame()
    else:
        features = build_point_in_time_features(feature_bars, membership)
    benchmark_predictions = momentum_baseline_predictions(features)
    if selected_model is None:
        predictions = benchmark_predictions
    else:
        model_features = features.filter(pl.col("session").is_between(start, end, closed="both"))
        model_predictions = infer_five_session_return_series(selected_model, model_features)
        predictions = model_predictions.join(
            benchmark_predictions.select("session", "symbol", "expected_benchmark_return_5d"),
            on=["session", "symbol"],
            how="left",
        ).with_columns(
            (pl.col("expected_absolute_return_5d") - pl.col("expected_benchmark_return_5d")).alias(
                "expected_excess_return_5d"
            )
        )
        eligible = {(session, symbol) for session in sessions for symbol in membership[session]}
        covered = set(
            predictions.filter(pl.col("session").is_between(start, end, closed="both"))
            .select("session", "symbol")
            .iter_rows()
        )
        if not eligible <= covered or predictions["expected_benchmark_return_5d"].null_count():
            raise ValueError("model forecasts do not cover the eligible backtest universe")
    predictions = predictions.filter(pl.col("session").is_between(start, end, closed="both"))
    events = build_rebalance_events(
        predictions, start, end, config.get("threshold", 0.0), config.get("max_weight", 0.20)
    )
    forecasts = {}
    for row in predictions.iter_rows(named=True):
        session = row["session"]
        signal = SymbolSignal(
            row["symbol"],
            row["expected_absolute_return_5d"],
            row["expected_benchmark_return_5d"],
            row["expected_excess_return_5d"],
        )
        forecasts.setdefault(session, {})[signal.symbol] = signal
    optimizer_symbols = {
        symbol for event in events for symbol in forecasts.get(event.signal_session, {})
    }
    optimizer_bars = tuple(
        bar for bar in bars if bar.symbol in optimizer_symbols and bar.session <= end
    )
    covariance_input_bars = {}
    target_allocator = None
    if config["allocation_method"] == "mean_variance":
        cost_model = TransactionCostModel(params["commission_bps"], params["slippage_bps"])

        def target_allocator(event, current_weights, signal_bars, equity):
            session_forecasts = forecasts.get(event.signal_session, {})
            missing_forecasts = set(current_weights) - set(session_forecasts)
            if missing_forecasts:
                raise ValueError("held positions lack point-in-time forecasts")
            selected = {
                symbol: signal
                for symbol, signal in session_forecasts.items()
                if signal.expected_absolute_return_5d > config["threshold"]
                or symbol in current_weights
            }
            if not selected:
                return RebalanceEvent(event.signal_session, event.execution_session, (), {}, 1.0)
            expected = ExpectedReturns(
                event.signal_session,
                {symbol: signal.expected_absolute_return_5d for symbol, signal in selected.items()},
            )
            if set(expected.values) - set(signal_bars):
                raise ValueError("optimizer universe lacks signal-session bars")
            covariance, used_covariance_bars = estimate_5d_covariance_with_inputs(
                optimizer_history_by_session.get(event.signal_session, optimizer_bars), expected
            )
            covariance_input_bars.update(
                {(bar.symbol, bar.session): bar for bar in used_covariance_bars}
            )
            sector_exposures = config.get("sector_exposures_by_session", {}).get(
                event.signal_session.isoformat()
            )
            if config.get("max_sector_exposure") is not None:
                if not isinstance(sector_exposures, dict) or not set(expected.values) <= set(
                    sector_exposures
                ):
                    raise ValueError("point-in-time sector exposures are incomplete")
                sector_exposures = {symbol: sector_exposures[symbol] for symbol in expected.values}
            raw_caps = config.get("symbol_max_weights")
            symbol_max_weights = (
                None
                if raw_caps is None
                else {symbol: raw_caps[symbol] for symbol in expected.values if symbol in raw_caps}
            )
            if config["max_weight"] > 0.20 and set(symbol_max_weights or {}) != set(
                expected.values
            ):
                raise ValueError("per-symbol caps are required for the complete optimizer universe")
            constraints = PortfolioConstraints(
                signal_session=event.signal_session,
                current_weights={
                    symbol: current_weights.get(symbol, 0.0) for symbol in expected.values
                },
                turnover_penalty=config["turnover_penalty"],
                transaction_cost_model=cost_model,
                min_cash_weight=config["min_cash_weight"],
                symbol_max_weights=symbol_max_weights,
                average_daily_dollar_volume=average_daily_dollar_volume(
                    optimizer_features_by_session.get(
                        event.signal_session, feature_bars
                    ),
                    tuple(expected.values),
                    event.signal_session,
                ),
                portfolio_equity=equity,
                participation_rate=params["participation_rate"],
                sector_exposures=sector_exposures,
                max_sector_exposure=config.get("max_sector_exposure"),
            )
            targets = optimize_portfolio(
                expected,
                covariance,
                risk_aversion=config["risk_aversion"],
                max_weight=config["max_weight"],
                constraints=constraints,
            )
            return RebalanceEvent(
                event.signal_session,
                event.execution_session,
                tuple(selected[symbol] for symbol in sorted(selected)),
                dict(targets.weights),
                targets.cash_weight,
                optimizer_diagnostics=OptimizerDiagnostics(
                    expected_return_5d=targets.expected_return,
                    expected_risk_5d=sqrt(max(0.0, targets.variance)),
                    turnover_fraction=targets.turnover_fraction,
                    estimated_cost_fraction=targets.estimated_cost_fraction,
                    actual_sector_exposure=targets.actual_sector_exposure,
                    target_sector_exposure=targets.target_sector_exposure,
                    sector_classifications=sector_exposures,
                ),
            )

    if events:
        execution_end = max(event.execution_session for event in events)
    else:
        execution_end = max(sessions)
    selected_bars = tuple(
        bar for bar in bars if min(feature_sessions) <= bar.session <= execution_end
    )
    if progress_callback is not None:
        progress_callback("simulating", 0, None)
    result = run_historical_backtest(
        selected_bars,
        events,
        params["initial_cash"],
        TransactionCostModel(params["commission_bps"], params["slippage_bps"]),
        params["participation_rate"],
        target_allocator,
        (lambda completed, total: progress_callback("simulating", completed, total))
        if progress_callback is not None else None,
        signal_bars_by_session=(
            signal_bars_by_session
            if config["availability_policy"] == "observed_receipt"
            else None
        ),
    )
    if progress_callback is not None:
        progress_callback("finalizing", 0, None)
    result = type(result)(
        tuple(s for s in result.daily if start <= s.session <= execution_end),
        result.final_ledger,
        result.events,
    )
    performance = analyze_backtest(result, (b for b in selected_bars if b.symbol == "SPY"))
    artifact_parameters = {
        key: params[key]
        for key in ("initial_cash", "participation_rate", "commission_bps", "slippage_bps")
    }
    artifact_parameters.update(
        allocation_method=config["allocation_method"],
        threshold=config["threshold"],
        max_weight=config["max_weight"],
        strategy_config_sha256=hashlib.sha256(
            json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest(),
    )
    if config.get("universe_id") == DEFAULT_ETF_UNIVERSE_ID:
        artifact_parameters["universe_snapshot"] = default_etf_universe_snapshot()
    if selected_model is not None:
        artifact_parameters.update(
            prediction_model="registered",
            model_artifact_id=config["model_artifact_id"],
            model_target=model_registration["target"],
            model_type=model_registration["model_type"],
            model_bundle_version=model_registration["bundle_version"],
            model_feature_columns=model_registration["feature_columns"],
            model_registry_version=model_registration["registry_version"],
            model_provenance_verified=False,
            benchmark_forecast_model="momentum_baseline",
            model_dataset_provider=training_dataset["provider"],
            model_dataset_manifest_sha256=training_dataset["manifest_sha256"],
            model_dataset_manifest=dataset_manifest,
            model_dataset_license_review=(
                dataset_manifest.get("license_review") if dataset_manifest is not None else None
            ),
        )
    if config["allocation_method"] == "mean_variance":
        artifact_parameters.update(
            risk_aversion=config["risk_aversion"],
            turnover_penalty=config["turnover_penalty"],
            min_cash_weight=config["min_cash_weight"],
        )
        if "symbol_max_weights" in config:
            artifact_parameters["symbol_max_weights"] = config["symbol_max_weights"]
        if "max_sector_exposure" in config:
            artifact_parameters["max_sector_exposure"] = config["max_sector_exposure"]
    artifact_bars = tuple(
        {
            (bar.symbol, bar.session): bar
            for bar in (*feature_bars, *selected_bars, *covariance_input_bars.values())
        }.values()
    )
    if config["availability_policy"] == "observed_receipt":
        session_lineage = [
            {
                "signal_session": signal_session.isoformat(),
                "receipt_lineage_sha256": availability_by_session[signal_session][
                    "receipt_lineage_sha256"
                ],
            }
            for signal_session in sessions
        ]
        data_availability = {
            "status": "observed_receipt",
            "basis": "explicit receipts selected at each signal cutoff",
            "signal_cutoff": f"{config['signal_cutoff_time']} America/New_York",
            "receipt_lineage_sha256": hashlib.sha256(
                json.dumps(
                    session_lineage, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode()
            ).hexdigest(),
        }
    elif artifact_bars and all(is_verified_synthetic_bar(bar) for bar in artifact_bars):
        data_availability = {
            "status": "synthetic_only_not_market_evidence",
            "basis": "synthetic data has no provider availability",
        }
    else:
        data_availability = {
            "status": "reconstructed_assumption",
            "basis": "current snapshot assumed available after close",
            "signal_cutoff": f"{config['signal_cutoff_time']} America/New_York",
            "assumption": (
                "Current stored bars are treated as available by the signal cutoff; "
                "provider publication and correction times are unverified."
            ),
        }
    return BacktestArtifactStore(settings.backtests_dir).write(
        result,
        performance,
        code_revision=_code_revision(),
        parameters=artifact_parameters,
        events=result.events,
        bars=artifact_bars,
        data_availability=data_availability,
        on_run_id=artifact_id_callback,
    )


def _backtest_worker(stop: Event) -> None:
    settings = Settings.from_env()
    engine = _ensure_database(settings)
    while not stop.is_set():
        try:
            with Session(engine) as session:
                try:
                    backtest = session.scalar(
                        select(BacktestJob)
                        .where(BacktestJob.status == "queued")
                        .order_by(BacktestJob.created_at, BacktestJob.id)
                        .limit(1)
                    )
                    ingestion = session.scalar(
                        select(MarketDataIngestionJob)
                        .where(MarketDataIngestionJob.status == "queued")
                        .order_by(MarketDataIngestionJob.created_at, MarketDataIngestionJob.id)
                        .limit(1)
                    )
                except Exception as exception:
                    logger.warning(
                        "Background job polling failed with %s", type(exception).__name__
                    )
                    stop.wait(0.2)
                    continue
                if backtest is not None and (
                    ingestion is None or backtest.created_at <= ingestion.created_at
                ):
                    backtest.status, backtest.phase, backtest.started_at = (
                        "running",
                        "preparing",
                        datetime.now(timezone.utc),
                    )
                    session.commit()
                    job_kind, job_id, snapshot = "backtest", backtest.id, backtest.snapshot
                elif ingestion is not None:
                    ingestion.status, ingestion.started_at = "running", datetime.now(timezone.utc)
                    session.commit()
                    job_kind, job_id = "ingestion", ingestion.id
                    snapshot = (
                        ingestion.symbol,
                        ingestion.start,
                        ingestion.end,
                        ingestion.refresh_existing,
                    )
                else:
                    job_kind = job_id = None
        except Exception as exception:
            logger.warning("Background job claim failed with %s", type(exception).__name__)
            stop.wait(0.2)
            continue
        if job_id is None:
            stop.wait(0.2)
            continue
        if job_kind == "backtest":
            try:
                last_persisted = -1
                final_session_total = None

                def report_progress(phase: str, completed: int, total: int | None) -> None:
                    nonlocal final_session_total, last_persisted
                    if (
                        phase == "simulating"
                        and type(completed) is int
                        and type(total) is int
                        and total > 0
                        and completed == total
                    ):
                        final_session_total = total
                    should_persist = phase != "simulating" or (
                        total is not None
                        and (
                            last_persisted < 0
                            or completed == total
                            or completed - last_persisted >= 10
                        )
                    )
                    if not should_persist:
                        return
                    try:
                        with Session(engine) as progress_session:
                            job = progress_session.get(BacktestJob, job_id)
                            if job is not None:
                                job.phase = phase
                                if phase == "simulating":
                                    job.completed_sessions = completed
                                    job.total_sessions = total
                                progress_session.commit()
                    except Exception as exception:
                        logger.warning(
                            "Backtest job progress persistence failed with %s",
                            type(exception).__name__,
                        )
                        return
                    if phase == "simulating":
                        last_persisted = completed

                def persist_artifact_id(artifact_id: str) -> None:
                    last_exception = None
                    for attempt in range(3):
                        job_not_running = False
                        try:
                            with Session(engine) as artifact_session:
                                job = artifact_session.get(BacktestJob, job_id)
                                if job is None or job.status != "running":
                                    job_not_running = True
                                    raise RuntimeError("backtest job is not running")
                                job.artifact_id = artifact_id
                                artifact_session.commit()
                            return
                        except RuntimeError as exception:
                            if job_not_running:
                                raise
                            last_exception = exception
                        except Exception as exception:
                            last_exception = exception
                        logger.warning(
                            "Backtest artifact ID persistence failed with %s",
                            type(last_exception).__name__,
                        )
                        if attempt < 2 and stop.wait(0.2):
                            raise last_exception
                    assert last_exception is not None
                    raise last_exception

                artifact_id = _execute_backtest(
                    snapshot,
                    settings,
                    report_progress,
                    artifact_id_callback=persist_artifact_id,
                )
                status, error = "completed", None
            except Exception as exception:
                frames = " -> ".join(
                    f"{frame.name}:{frame.lineno}"
                    for frame in traceback.extract_tb(exception.__traceback__)
                )
                logger.error(
                    "Backtest job %s failed with %s\nTraceback: %s",
                    job_id,
                    type(exception).__name__,
                    frames,
                )
                artifact_id, status, error = (
                    None,
                    "failed",
                    _backtest_failure_code(exception),
                )
            while True:
                persisted = False
                for attempt in range(3):
                    try:
                        with Session(engine) as session:
                            job = session.get(BacktestJob, job_id)
                            if job is not None:
                                (
                                    job.status,
                                    job.phase,
                                    job.finished_at,
                                    job.artifact_id,
                                    job.error,
                                ) = (
                                    status,
                                    "completed" if status == "completed" else "failed",
                                    datetime.now(timezone.utc),
                                    artifact_id,
                                    error,
                                )
                                if status == "completed" and final_session_total is not None:
                                    job.completed_sessions = final_session_total
                                    job.total_sessions = final_session_total
                                session.commit()
                        persisted = True
                        break
                    except Exception as exception:
                        logger.warning(
                            "Backtest job finalization failed with %s", type(exception).__name__
                        )
                        if attempt < 2:
                            stop.wait(0.2)
                if persisted:
                    break
                if stop.is_set():
                    logger.error(
                        "Backtest job %s terminal state remains unpersisted after shutdown retries",
                        job_id,
                    )
                    return
                stop.wait(0.2)
            continue
        try:
            with Session(engine) as session:
                job = session.get(MarketDataIngestionJob, job_id)
                review = job.rights_review if job is not None else None
            provider = review.get("provider") if isinstance(review, dict) else None
            if provider == "Tiingo":
                if not _tiingo_rights_review_is_current(review):
                    raise ValueError("provider unavailable")
                token = get_credential("TIINGO_API_TOKEN")
                if not token or not token.strip():
                    raise ValueError("provider unavailable")
                data_provider = TiingoMarketDataProvider(token)
            elif provider == "Alpaca":
                if not _alpaca_rights_review_is_current(review):
                    raise ValueError("provider unavailable")
                api_key = get_credential("ALPACA_PAPER_API_KEY")
                secret_key = get_credential("ALPACA_PAPER_SECRET_KEY")
                if (
                    not api_key
                    or not api_key.strip()
                    or not secret_key
                    or not secret_key.strip()
                ):
                    raise ValueError("provider unavailable")
                data_provider = AlpacaMarketDataProvider(
                    api_key, secret_key, feed=review["feed"]
                )
            else:
                raise ValueError("provider unavailable")
            symbol, start, end, refresh_existing = snapshot
            with _market_data_write_lock:
                with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                    bars = ingest_daily(
                        data_provider,
                        store,
                        symbol,
                        start,
                        end,
                        refresh_existing=refresh_existing,
                        rights_review_json=json.dumps(
                            review,
                            sort_keys=True,
                            separators=(",", ":"),
                            ensure_ascii=True,
                            allow_nan=False,
                        ),
                    )
            status, error, row_count = "completed", None, len(bars)
        except Exception:
            status, error, row_count = "failed", "market-data ingestion failed", None
        while True:
            persisted = False
            for attempt in range(3):
                try:
                    with Session(engine) as session:
                        job = session.get(MarketDataIngestionJob, job_id)
                        if job is not None:
                            job.status, job.finished_at, job.error, job.row_count = (
                                status,
                                datetime.now(timezone.utc),
                                error,
                                row_count,
                            )
                            session.commit()
                    persisted = True
                    break
                except Exception as exception:
                    logger.warning(
                        "Market-data ingestion finalization failed with %s",
                        type(exception).__name__,
                    )
                    if attempt < 2:
                        stop.wait(0.2)
            if persisted:
                break
            if stop.is_set():
                logger.error(
                    "Market-data ingestion job %s terminal state remains unpersisted "
                    "after shutdown retries",
                    job_id,
                )
                return
            stop.wait(0.2)


def _bar_payload(bar):
    payload = {
        "symbol": bar.symbol,
        "session": bar.session,
        "open": bar.open,
        "high": bar.high,
        "low": bar.low,
        "close": bar.close,
        "volume": bar.volume,
        "provider": bar.provider,
        "license": bar.license,
        "data_origin": bar.data_origin,
        "adjusted_open": bar.adjusted_open,
        "adjusted_high": bar.adjusted_high,
        "adjusted_low": bar.adjusted_low,
        "adjusted_close": bar.adjusted_close,
        "adjusted_volume": bar.adjusted_volume,
        "dividend_cash": bar.dividend_cash,
        "split_factor": bar.split_factor,
        "corporate_actions_status": bar.corporate_actions_status,
        "corporate_action_events": [
            {
                "event_id": event.event_id,
                "action_type": event.action_type,
                "process_date": event.process_date.isoformat(),
                "effective_date": event.effective_date.isoformat(),
                "record_sha256": event.record_sha256,
            }
            for event in bar.corporate_action_events
        ],
        "operator_rights_attestation": (
            json.loads(bar.rights_review_json) if bar.rights_review_json is not None else None
        ),
    }
    if bar.synthetic_provenance_json is not None:
        payload["synthetic_provenance_json"] = bar.synthetic_provenance_json
    return payload


_RIGHTS_REVIEW_V2_FIELDS = {
    "rights_review_version",
    "personal_research_allowed",
    "local_visualization_allowed",
    "redistribution_allowed",
}

_TIINGO_LEGACY_RIGHTS_REVIEW_FIELDS = {
    "provider", "plan_tier", "terms_url", "reviewed_on",
    "local_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed",
}
_ALPACA_LEGACY_RIGHTS_REVIEW_FIELDS = {
    "provider", "plan_tier", "feed", "terms_url", "reviewed_on",
    "local_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed",
}


def _rights_review_version(review: Any, legacy_fields: set[str]) -> int | None:
    if not isinstance(review, dict):
        return None
    if "rights_review_version" not in review:
        return 1 if set(review) == legacy_fields else None
    if type(review["rights_review_version"]) is not int or review["rights_review_version"] != 2:
        return None
    return 2 if set(review) == legacy_fields | _RIGHTS_REVIEW_V2_FIELDS else None


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _tiingo_rights_review() -> dict[str, Any] | None:
    try:
        value = json.loads(
            os.environ.get("TIINGO_RIGHTS_REVIEW_JSON", ""),
            object_pairs_hook=_unique_json_object,
        )
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _valid_tiingo_rights_review(review: Any) -> bool:
    review_version = _rights_review_version(review, _TIINGO_LEGACY_RIGHTS_REVIEW_FIELDS)
    if review_version is None:
        return False
    tier = review["plan_tier"]
    terms_url = review["terms_url"]
    reviewed_on = review["reviewed_on"]
    if (
        review["provider"] != "Tiingo"
        or not isinstance(tier, str) or not tier.strip()
        or re.search(r"\b(starter|trial)\b", tier, re.IGNORECASE)
        or not isinstance(terms_url, str)
        or not isinstance(reviewed_on, str)
        or not all(type(review[key]) is bool for key in (
            "local_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed"
        ))
        or (
            review_version == 2
            and not all(type(review[key]) is bool for key in (
                "personal_research_allowed", "local_visualization_allowed", "redistribution_allowed"
            ))
        )
        or review["local_retention_allowed"] is not True
    ):
        return False
    try:
        parsed = urlsplit(terms_url)
        parsed.port
        if (
            parsed.scheme != "https" or not parsed.hostname
            or not (
                parsed.hostname.casefold() == "tiingo.com"
                or parsed.hostname.casefold().endswith(".tiingo.com")
            )
            or parsed.username or parsed.password
            or any(character.isspace() for character in terms_url)
        ):
            return False
        review_date = date.fromisoformat(reviewed_on)
        return review_date.isoformat() == reviewed_on and review_date <= date.today()
    except (TypeError, ValueError):
        return False


def _tiingo_rights_review_is_current(review: Any) -> bool:
    """Require queued work to retain the exact operator review it recorded."""
    current = _tiingo_rights_review()
    return (
        _valid_tiingo_rights_review(review)
        and _valid_tiingo_rights_review(current)
        and _rights_review_version(review, _TIINGO_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
        and _rights_review_version(current, _TIINGO_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
        and review == current
    )


_ALPACA_MARKET_DATA_FEEDS = frozenset({"iex", "otc", "sip", "boats"})


def _alpaca_rights_review() -> dict[str, Any] | None:
    try:
        value = json.loads(
            os.environ.get("ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON", ""),
            object_pairs_hook=_unique_json_object,
        )
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _valid_alpaca_rights_review(review: Any) -> bool:
    review_version = _rights_review_version(review, _ALPACA_LEGACY_RIGHTS_REVIEW_FIELDS)
    if review_version is None:
        return False
    tier, feed = review["plan_tier"], review["feed"]
    terms_url, reviewed_on = review["terms_url"], review["reviewed_on"]
    if (
        review["provider"] != "Alpaca"
        or not isinstance(tier, str) or not tier.strip()
        or not isinstance(feed, str) or feed not in _ALPACA_MARKET_DATA_FEEDS
        or not isinstance(terms_url, str)
        or not isinstance(reviewed_on, str)
        or not all(type(review[key]) is bool for key in (
            "local_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed"
        ))
        or (
            review_version == 2
            and not all(type(review[key]) is bool for key in (
                "personal_research_allowed", "local_visualization_allowed", "redistribution_allowed"
            ))
        )
        or review["local_retention_allowed"] is not True
    ):
        return False
    try:
        parsed = urlsplit(terms_url)
        parsed.port
        if (
            parsed.scheme != "https" or not parsed.hostname
            or not (
                parsed.hostname.casefold() == "alpaca.markets"
                or parsed.hostname.casefold().endswith(".alpaca.markets")
            )
            or parsed.username or parsed.password
            or any(character.isspace() for character in terms_url)
        ):
            return False
        review_date = date.fromisoformat(reviewed_on)
        return review_date.isoformat() == reviewed_on and review_date <= date.today()
    except (TypeError, ValueError):
        return False


def _alpaca_rights_review_is_current(review: Any) -> bool:
    """Require queued Alpaca work to retain its exact provider/feed review."""
    current = _alpaca_rights_review()
    return (
        _valid_alpaca_rights_review(review)
        and _valid_alpaca_rights_review(current)
        and _rights_review_version(review, _ALPACA_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
        and _rights_review_version(current, _ALPACA_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
        and review == current
    )


def _stored_bar_allows_v2_scopes(bar: Any, *required_scopes: str) -> bool:
    if bar.provider == "synthetic" and bar.data_origin == "synthetic_generated":
        return is_verified_synthetic_bar(bar)
    if bar.rights_review_json is None:
        return False
    try:
        review = json.loads(bar.rights_review_json)
    except (TypeError, ValueError):
        return False
    if not isinstance(review, dict) or review.get("provider") != bar.provider:
        return False
    if bar.provider == "Tiingo":
        valid = _valid_tiingo_rights_review(review)
        legacy_fields = {
            "provider", "plan_tier", "terms_url", "reviewed_on",
            "local_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed",
        }
    elif bar.provider == "Alpaca":
        valid = _valid_alpaca_rights_review(review)
        legacy_fields = {
            "provider", "plan_tier", "feed", "terms_url", "reviewed_on",
            "local_retention_allowed", "derived_artifacts_allowed", "cloud_processing_allowed",
        }
        if valid and bar.license != _alpaca_provenance_label(review["feed"], "all"):
            return False
    else:
        return False
    if not valid or _rights_review_version(review, legacy_fields) != 2:
        return False
    scope_fields = {
        "source_retention_allowed": "local_retention_allowed",
        "derived_artifacts_allowed": "derived_artifacts_allowed",
        "cloud_processing_allowed": "cloud_processing_allowed",
        "personal_research_allowed": "personal_research_allowed",
        "local_visualization_allowed": "local_visualization_allowed",
        "redistribution_allowed": "redistribution_allowed",
    }
    return all(review.get(scope_fields.get(scope, scope)) is True for scope in required_scopes)


@app.get("/api/market-data/search")
def search_market_data_instruments(q: str = Query(min_length=1, max_length=16)):
    try:
        with ParquetMarketDataStore(Settings.from_env().market_data_dir / "market.duckdb") as store:
            visible = []
            offset = 0
            while len(visible) < 20:
                matches = store.search_instruments(q, offset=offset)
                if not matches:
                    break
                offset += len(matches)
                for match in matches:
                    first_session = match["first_session"]
                    last_session = match["last_session"]
                    if isinstance(first_session, str):
                        first_session = date.fromisoformat(first_session)
                    if isinstance(last_session, str):
                        last_session = date.fromisoformat(last_session)
                    if (
                        not isinstance(first_session, date)
                        or isinstance(first_session, datetime)
                        or not isinstance(last_session, date)
                        or isinstance(last_session, datetime)
                    ):
                        raise ValueError("stored market-data session is invalid")
                    bars = store.get_daily(
                        match["symbol"],
                        first_session,
                        last_session,
                    )
                    allowed = [
                        bar
                        for bar in bars
                        if _stored_bar_allows_v2_scopes(
                            bar,
                            "derived_artifacts_allowed",
                            "local_visualization_allowed",
                        )
                    ]
                    if allowed:
                        visible.append(
                            {
                                "symbol": match["symbol"],
                                "first_session": min(bar.session for bar in allowed),
                                "last_session": max(bar.session for bar in allowed),
                                "bar_count": len(allowed),
                            }
                        )
                        if len(visible) == 20:
                            break
            return visible
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@app.get("/api/market-data/{symbol}")
def get_market_data(symbol: str, start: date, end: date):
    settings = Settings.from_env()
    try:
        ticker = _symbol(symbol)
        if len(ticker) > 16:
            raise ValueError("symbol must be at most 16 characters")
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            bars = store.get_daily(ticker, start, end)
        for bar in bars:
            if not _stored_bar_allows_v2_scopes(bar, "local_visualization_allowed"):
                raise HTTPException(
                    status_code=403,
                    detail="market-data review does not affirm local visualization",
                )
        return [_bar_payload(bar) for bar in bars]
    except HTTPException:
        raise
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@app.post("/api/market-data/demo")
def create_synthetic_market_data_demo(symbol: str, start: date, end: date):
    if start > end:
        raise HTTPException(status_code=422, detail="start must be on or before end")
    try:
        ticker = _symbol(symbol)
        if len(ticker) > 16:
            raise ValueError("symbol must be at most 16 characters")
        sessions = xnys_sessions(start, end)
        if not sessions:
            raise ValueError("requested range has no XNYS sessions")
        previous_session = previous_xnys_session(start)
        warmup = xnys_sessions(previous_session - timedelta(days=365), start - timedelta(days=1))[
            -200:
        ]
        if len(warmup) < 200:
            raise ValueError("insufficient calendar history for demo strategy warmup")
        generated_sessions = xnys_sessions(warmup[0], next_xnys_session(end))
        bars = tuple(
            replace(
                bar,
                adjusted_open=bar.open,
                adjusted_high=bar.high,
                adjusted_low=bar.low,
                adjusted_close=bar.close,
                adjusted_volume=bar.volume,
            )
            for bar in verifiable_synthetic_daily_bars(
                {ticker, "SPY"}, generated_sessions, seed=2026
            )
        )
        membership = {session.isoformat(): [ticker] for session in generated_sessions}
        config = {
            "eligibility_source": "synthetic demo universe",
            "eligible_symbols_by_session": membership,
            "threshold": 0.0,
            "max_weight": 0.2,
            "allocation_method": "equal_weight",
        }
        strategy_name = f"Synthetic momentum demo {ticker} {start.isoformat()} to {end.isoformat()}"
        with _synthetic_demo_lock, _market_data_write_lock:
            settings = Settings.from_env()
            with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                existing = {
                    (bar.symbol, bar.session): bar
                    for ticker_name in {ticker, "SPY"}
                    for bar in store.get_daily(
                        ticker_name, generated_sessions[0], generated_sessions[-1]
                    )
                }
                for bar in bars:
                    prior = existing.get((bar.symbol, bar.session))
                    if prior is not None and prior != bar:
                        raise HTTPException(
                            status_code=409,
                            detail="synthetic demo would collide with existing market data",
                        )
            with Session(_ensure_database(settings)) as session:
                strategy = session.scalar(select(Strategy).where(Strategy.name == strategy_name))
                if strategy is not None and (strategy.archived or strategy.config != config):
                    raise HTTPException(
                        status_code=409,
                        detail="synthetic demo strategy name conflicts with an existing strategy",
                    )
            with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
                store.put(bars)
            with Session(_ensure_database(settings)) as session:
                strategy = session.scalar(select(Strategy).where(Strategy.name == strategy_name))
                if strategy is None:
                    strategy = Strategy(
                        name=strategy_name,
                        description="Generated demo data; not real market history.",
                        config=config,
                    )
                    strategy.versions.append(StrategyVersion(version=1, config=config))
                    session.add(strategy)
                    session.commit()
                    session.refresh(strategy)
                return {
                    "strategy": _strategy_payload(
                        strategy, _current_strategy_version(session, strategy.id)
                    ),
                    "symbol": ticker,
                    "start": start,
                    "end": end,
                    "row_count": len(bars),
                    "provider": "synthetic",
                    "license": "generated",
                }
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@app.get("/api/market-data/{symbol}/quality")
def get_market_data_quality(symbol: str, start: date, end: date):
    if start > end:
        raise HTTPException(status_code=422, detail="start must be on or before end")
    try:
        ticker = _symbol(symbol)
        expected = xnys_sessions(start, end)
        settings = Settings.from_env()
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            bars = store.get_daily(ticker, start, end)
        if any(
            not _stored_bar_allows_v2_scopes(
                bar, "derived_artifacts_allowed", "local_visualization_allowed"
            )
            for bar in bars
        ):
            raise HTTPException(
                status_code=403,
                detail="market-data review does not affirm local quality analysis",
            )
        report = check_daily_data_quality(bars, expected)
        return {
            "symbol": ticker,
            "start": start,
            "end": end,
            "expected_sessions": len(expected),
            "observed_sessions": len(bars),
            "valid": report.is_valid,
            "missing_sessions": report.missing_sessions,
            "duplicate_sessions": report.duplicate_sessions,
            "unexpected_sessions": report.unexpected_sessions,
            "corporate_actions_status_counts": {
                status: sum(bar.corporate_actions_status == status for bar in bars)
                for status in ("unknown", "snapshot", "verified")
            },
            "snapshot_sha256": input_bars_sha256(bars) if bars else None,
        }
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@app.post("/api/market-data/{symbol}/ingest")
def ingest_market_data(
    symbol: str,
    start: date,
    end: date,
    refresh_existing: bool = False,
    provider: Literal["tiingo", "alpaca"] = "alpaca",
):
    if start > end:
        raise HTTPException(status_code=422, detail="start must be on or before end")
    try:
        # Validate the symbol before checking credentials or opening storage.
        ticker = _symbol(symbol)
        if len(ticker) > 16:
            raise ValueError("symbol must be at most 16 characters")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    if provider == "tiingo":
        review = _tiingo_rights_review()
        review_valid = (
            _valid_tiingo_rights_review(review)
            and _rights_review_version(review, _TIINGO_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
        )
        credential_names = ("TIINGO_API_TOKEN",)
    else:
        review = _alpaca_rights_review()
        review_valid = (
            _valid_alpaca_rights_review(review)
            and _rights_review_version(review, _ALPACA_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
        )
        credential_names = ("ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY")
    if not review_valid:
        raise HTTPException(
            status_code=503,
            detail="provider review must permit persistent market-data retention",
        )
    if provider == "alpaca":
        try:
            AlpacaMarketDataProvider.validate_request_window(end, review["feed"])
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
    credentials = tuple(get_credential(name) for name in credential_names)
    if any(not credential or not credential.strip() for credential in credentials):
        raise HTTPException(status_code=503, detail="market-data provider is not configured")
    with Session(_ensure_database(Settings.from_env())) as session:
        job = MarketDataIngestionJob(
            status="queued",
            symbol=ticker,
            start=start,
            end=end,
            refresh_existing=refresh_existing,
            rights_review=review,
            created_at=datetime.now(timezone.utc),
        )
        session.add(job)
        session.commit()
        return Response(
            content=json.dumps(_ingestion_job_payload(job), default=str),
            status_code=202,
            media_type="application/json",
        )


_MARKET_DATA_CSV_MAX_BYTES = 16 * 1024 * 1024


@app.post("/api/market-data/{symbol}/import-csv")
async def import_market_data_csv(
    symbol: str,
    request: Request,
    start: date,
    end: date,
    provider: str = Query(min_length=1, max_length=128),
    license_label: str = Query(alias="license", min_length=1, max_length=512),
    feed: str | None = Query(default=None, min_length=1, max_length=32),
):
    if start > end:
        raise HTTPException(status_code=422, detail="start must be on or before end")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "text/csv":
        raise HTTPException(status_code=415, detail="market-data import must use text/csv")
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content length") from None
        if declared_size < 0:
            raise HTTPException(status_code=400, detail="invalid content length")
        if declared_size > _MARKET_DATA_CSV_MAX_BYTES:
            raise HTTPException(status_code=413, detail="market-data CSV exceeds size limit")
    try:
        ticker = _symbol(symbol)
        if len(ticker) > 16:
            raise ValueError("symbol must be at most 16 characters")
        provider = provider.strip().casefold()
        provider = {"tiingo": "Tiingo", "alpaca": "Alpaca"}.get(provider, "")
        license_label = license_label.strip()
        if not provider:
            raise ValueError("provider must be Tiingo or Alpaca")
        if not license_label:
            raise ValueError("license label must not be blank")
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None

    if provider == "Tiingo":
        review = _tiingo_rights_review()
        valid_review = _valid_tiingo_rights_review(review)
    else:
        review = _alpaca_rights_review()
        valid_review = _valid_alpaca_rights_review(review)
    if (
        not valid_review
        or not isinstance(review, dict)
        or type(review.get("rights_review_version")) is not int
        or review["rights_review_version"] != 2
    ):
        raise HTTPException(
            status_code=503,
            detail="configured provider review must permit persistent market-data retention",
        )
    if license_label != review["plan_tier"].strip():
        raise HTTPException(
            status_code=422,
            detail="license label must match the configured provider review plan tier",
        )
    if provider == "Alpaca":
        if feed is None or feed.strip() != review["feed"]:
            raise HTTPException(
                status_code=422,
                detail="Alpaca CSV import feed must match the configured provider review",
            )
    elif feed is not None:
        raise HTTPException(status_code=422, detail="feed is only valid for Alpaca CSV imports")
    rights_review_json = json.dumps(review, sort_keys=True, separators=(",", ":"))
    stored_license = (
        _alpaca_provenance_label(review["feed"], "all")
        if provider == "Alpaca"
        else license_label
    )

    settings = Settings.from_env()
    try:
        settings.ensure_directories()
    except (OSError, RuntimeError):
        raise HTTPException(
            status_code=409, detail="local imports storage is unavailable"
        ) from None

    upload_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=settings.imports_dir, prefix=".market-data-", suffix=".csv", delete=False
        ) as upload:
            upload_path = Path(upload.name)
            byte_count = 0
            async for chunk in request.stream():
                byte_count += len(chunk)
                if byte_count > _MARKET_DATA_CSV_MAX_BYTES:
                    raise HTTPException(
                        status_code=413, detail="market-data CSV exceeds size limit"
                    )
                upload.write(chunk)

        try:
            parsed_bars = CsvDailyMarketDataProvider(
                upload_path, provider=provider, license=stored_license
            ).get_daily(ticker, start, end)
        except _CsvDailyMarketDataError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        except ValueError:
            raise HTTPException(status_code=422, detail="invalid daily-bars CSV") from None
        if not parsed_bars:
            raise HTTPException(
                status_code=422,
                detail="CSV contains no bars for the selected symbol and date range",
            )
        bars = tuple(
            replace(bar, rights_review_json=rights_review_json) for bar in parsed_bars
        )
        try:
            with _market_data_write_lock:
                with ParquetMarketDataStore(
                    settings.market_data_dir / "market.duckdb"
                ) as store:
                    store.put(bars)
        except ValueError:
            raise HTTPException(
                status_code=409, detail="stored bar provenance conflicts with the CSV labels"
            ) from None
        return {
            "symbol": ticker,
            "start": start,
            "end": end,
            "row_count": len(bars),
            "provider": provider,
            "license": license_label,
        }
    finally:
        if upload_path is not None:
            upload_path.unlink(missing_ok=True)


def _ingestion_job_payload(job: MarketDataIngestionJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "status": job.status,
        "symbol": job.symbol,
        "start": job.start,
        "end": job.end,
        "refresh_existing": job.refresh_existing,
        "rights_review": job.rights_review,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error": job.error,
        "row_count": job.row_count,
    }


@app.get("/api/market-data/ingestions/{job_id}")
def get_market_data_ingestion(job_id: int):
    with Session(_ensure_database(Settings.from_env())) as session:
        job = session.get(MarketDataIngestionJob, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="market-data ingestion job not found")
        return _ingestion_job_payload(job)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/settings/diagnostics")
def settings_diagnostics(session: Session = Depends(get_session)):
    max_symbol_weight = _local_paper_max_symbol_weight(session)
    workers = {
        "backtest": "alive" if _worker is not None and _worker.is_alive() else "unavailable",
        "supervised_paper_sessions": (
            "alive"
            if _supervised_session_worker is not None and _supervised_session_worker.is_alive()
            else "unavailable"
        ),
    }
    settings = Settings.from_env()
    _require_safe_configured_data_dir(settings)
    usage = shutil.disk_usage(settings.data_dir)
    storage_paths = {
        name: {"path": str(path), "exists": path.exists()}
        for name, path in (
            ("database", settings.database_path),
            ("market_data", settings.market_data_dir),
            ("models", settings.models_dir),
            ("datasets", settings.datasets_dir),
            ("experiments", settings.experiments_dir),
            ("backtests", settings.backtests_dir),
            ("reports", settings.reports_dir),
            ("exports", settings.exports_dir),
            ("imports", settings.imports_dir),
            ("logs", settings.logs_dir),
        )
    }
    log_path = settings.logs_dir / "service.log"
    try:
        log_directory_fd = os.open(
            settings.logs_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        try:
            log_fd = os.open(
                "service.log",
                os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                dir_fd=log_directory_fd,
            )
        finally:
            os.close(log_directory_fd)
        with os.fdopen(log_fd, "rb") as log:
            info = os.fstat(log.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                log.seek(max(0, info.st_size - 32768))
                log_lines = log.read(32768).decode("utf-8", errors="replace").splitlines()[-100:]
                log_size = info.st_size
            else:
                log_lines, log_size = [], 0
    except FileNotFoundError:
        log_lines, log_size = [], 0
    except OSError as error:
        if error.errno not in {errno.ELOOP, errno.ENOTDIR}:
            raise
        log_lines, log_size = [], 0
    provider_token = get_credential("TIINGO_API_TOKEN")
    tiingo_status = credential_status("TIINGO_API_TOKEN")
    alpaca_key_status = credential_status("ALPACA_PAPER_API_KEY")
    alpaca_secret_status = credential_status("ALPACA_PAPER_SECRET_KEY")
    review = _tiingo_rights_review()
    review_valid = _valid_tiingo_rights_review(review)
    alpaca_review = _alpaca_rights_review()
    alpaca_review_valid = (
        _valid_alpaca_rights_review(alpaca_review)
        and _rights_review_version(alpaca_review, _ALPACA_LEGACY_RIGHTS_REVIEW_FIELDS) == 2
    )
    return {
        "status": "ok" if all(state == "alive" for state in workers.values()) else "degraded",
        "workers": workers,
        "app_version": version("quantlab-api"),
        "code_revision": _code_revision(),
        "market_data_provider": {
            "provider": "Tiingo",
            "token_configured": bool(provider_token and provider_token.strip()),
            "token_environment_override": tiingo_status["environment_override"],
            "rights_review_configured": review_valid,
            "rights_review": review if review_valid else None,
        },
        "alpaca_market_data": {
            "api_key_configured": alpaca_key_status["configured"],
            "secret_key_configured": alpaca_secret_status["configured"],
            "rights_review_configured": alpaca_review_valid,
            "rights_review": alpaca_review if alpaca_review_valid else None,
        },
        "broker_credentials": {
            "alpaca_api_key_configured": alpaca_key_status["configured"],
            "alpaca_secret_key_configured": alpaca_secret_status["configured"],
            "environment_override": (
                alpaca_key_status["environment_override"]
                or alpaca_secret_status["environment_override"]
            ),
        },
        "risk_limits": {"local_paper_max_symbol_weight": max_symbol_weight},
        "data_dir": str(settings.data_dir),
        "storage": {"total_bytes": usage.total, "free_bytes": usage.free},
        "storage_paths": storage_paths,
        "log": {"name": log_path.name, "size_bytes": log_size, "lines": log_lines},
    }


def _require_local_credential_request(request: Request) -> None:
    if request.client is None:
        raise HTTPException(403, "local_request_required")
    try:
        if not ipaddress.ip_address(request.client.host).is_loopback:
            raise HTTPException(403, "local_request_required")
    except ValueError as error:
        raise HTTPException(403, "local_request_required") from error


def _credential_names(provider: str) -> tuple[str, ...]:
    return ("TIINGO_API_TOKEN",) if provider == "tiingo" else (
        "ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY"
    )


@app.put("/api/settings/provider-credentials")
def update_provider_credentials(payload: ProviderCredentialUpdate, request: Request):
    _require_local_credential_request(request)
    values = (
        {"TIINGO_API_TOKEN": payload.token}
        if payload.provider == "tiingo"
        else {
            "ALPACA_PAPER_API_KEY": payload.api_key,
            "ALPACA_PAPER_SECRET_KEY": payload.secret_key,
        }
    )
    if any(not value or not value.strip() or value != value.strip() for value in values.values()):
        raise HTTPException(422, "invalid_provider_credentials")
    try:
        for name, value in values.items():
            save_credential(name, value)
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error
    return {"saved": True, "provider": payload.provider}


@app.delete("/api/settings/provider-credentials")
def delete_provider_credentials(payload: ProviderCredentialClear, request: Request):
    _require_local_credential_request(request)
    try:
        for name in _credential_names(payload.provider):
            clear_credential(name)
    except RuntimeError as error:
        raise HTTPException(503, str(error)) from error
    return {"cleared": True, "provider": payload.provider}


@app.put("/api/settings/risk-limits")
def update_local_paper_risk_limits(
    payload: LocalPaperRiskLimitsUpdate, session: Session = Depends(get_session)
):
    with _order_submission_lock:
        setting = session.get(LocalPaperRiskSettings, 1)
        if setting is None:
            raise HTTPException(503, "local_risk_settings_unavailable")
        setting.max_symbol_weight = payload.local_paper_max_symbol_weight
        session.commit()
        return {"local_paper_max_symbol_weight": setting.max_symbol_weight}


def _managed_storage_bytes(path: Path) -> int:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    if stat.S_ISREG(info.st_mode):
        return info.st_size
    if not stat.S_ISDIR(info.st_mode):
        return 0
    total = 0
    for _, directories, files, directory_fd in os.fwalk(path, follow_symlinks=False):
        for name in files:
            try:
                entry = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(entry.st_mode):
                total += entry.st_size
    return total


def _require_safe_configured_data_dir(settings: Settings) -> None:
    try:
        settings.validate_data_dir_path()
    except RuntimeError:
        raise HTTPException(409, "managed_data_path_unsafe") from None


@app.get("/api/settings/storage-usage")
def settings_storage_usage():
    settings = Settings.from_env()
    _require_safe_configured_data_dir(settings)
    areas = {
        "market_data": settings.market_data_dir,
        "models": settings.models_dir,
        "datasets": settings.datasets_dir,
        "experiments": settings.experiments_dir,
        "backtests": settings.backtests_dir,
        "reports": settings.reports_dir,
        "exports": settings.exports_dir,
        "imports": settings.imports_dir,
        "logs": settings.logs_dir,
    }
    usage = {name: _managed_storage_bytes(path) for name, path in areas.items()}
    usage["database"] = sum(
        _managed_storage_bytes(settings.data_dir / name)
        for name in ("quantlab.db", "quantlab.db-wal", "quantlab.db-shm")
    )
    return {"areas": usage, "total_bytes": sum(usage.values())}


@app.post("/api/settings/logs/clear")
def settings_clear_service_log():
    settings = Settings.from_env()
    _require_safe_configured_data_dir(settings)
    try:
        directory_fd = os.open(
            settings.logs_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
    except FileNotFoundError:
        return {"cleared": False}
    except OSError as error:
        status = 409 if error.errno in {errno.ELOOP, errno.ENOTDIR, errno.EISDIR} else 503
        raise HTTPException(status, "managed_log_path_unsafe") from None
    try:
        try:
            log_fd = os.open(
                "service.log",
                os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            return {"cleared": False}
        except OSError as error:
            status = 409 if error.errno in {errno.ELOOP, errno.ENOTDIR, errno.EISDIR} else 503
            raise HTTPException(status, "managed_log_path_unsafe") from None
        try:
            info = os.fstat(log_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise HTTPException(409, "managed_log_path_unsafe")
            os.ftruncate(log_fd, 0)
        except OSError:
            raise HTTPException(503, "managed_log_cleanup_unavailable") from None
        finally:
            os.close(log_fd)
    finally:
        os.close(directory_fd)
    return {"cleared": True}


@app.get("/api/accounts", response_model=list[SimulatedAccountOut])
def list_accounts(session: Session = Depends(get_session)):
    return [
        SimulatedAccountOut.from_account(account)
        for account in session.scalars(select(SimulatedAccount).order_by(SimulatedAccount.id))
    ]


@app.post("/api/accounts", response_model=SimulatedAccountOut, status_code=201)
def create_account(payload: SimulatedAccountCreate, session: Session = Depends(get_session)):
    account = SimulatedAccount(id=str(uuid4()), initial_cash_usd=payload.initial_cash_usd)
    session.add(account)
    session.commit()
    return SimulatedAccountOut.from_account(account)


@app.get("/api/accounts/{account_id}", response_model=SimulatedAccountOut)
def get_account(account_id: str, session: Session = Depends(get_session)):
    account = session.get(SimulatedAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    return SimulatedAccountOut.from_account(account)


class PaperOrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_order_id: str = Field(min_length=1, max_length=128)
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0, allow_inf_nan=False, strict=True)
    signal_session: date


def _paper_serialized(handler):
    @wraps(handler)
    def run(*args, **kwargs):
        with _order_submission_lock:
            return handler(*args, **kwargs)

    return run


def _paper_orders(session: Session, account_id: str):
    return list(
        session.scalars(
            select(BrokerOrderIntent)
            .where(
                BrokerOrderIntent.broker_mode == "local_simulated",
                BrokerOrderIntent.broker_account_id == account_id,
            )
            .order_by(BrokerOrderIntent.id)
        )
    )


def _paper_market_bars(symbol: str, start: date, end: date):
    with ParquetMarketDataStore(Settings.from_env().market_data_dir / "market.duckdb") as store:
        bars = store.get_daily(symbol, start, end)
    if any(
        not _stored_bar_allows_v2_scopes(
            bar,
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "local_visualization_allowed",
        )
        for bar in bars
    ):
        raise HTTPException(
            status_code=403,
            detail="paper market-data review does not affirm local use",
        )
    return bars


def _record_paper_ledger_bar(
    used_bars: dict[tuple[str, date], Any] | None, bar: Any
) -> None:
    """Collect each exact market-data row that affects a paper ledger calculation."""
    if used_bars is None:
        return
    key = (bar.symbol, bar.session)
    existing = used_bars.get(key)
    if existing is not None and existing != bar:
        raise ValueError("conflicting_paper_ledger_bar")
    used_bars[key] = bar


def _paper_target_bar_lineage_entry(bar: Any) -> dict[str, Any]:
    review = json.loads(bar.rights_review_json) if bar.rights_review_json is not None else None
    return {
        "symbol": bar.symbol,
        "session": bar.session.isoformat(),
        "provider": bar.provider,
        "license": bar.license,
        "data_origin": bar.data_origin,
        "corporate_actions_status": bar.corporate_actions_status,
        "bar_sha256": input_bars_sha256([bar]),
        "rights_review": review,
    }


def _paper_target_ledger_lineage_digest(entries: list[dict[str, Any]]) -> str:
    canonical = json.dumps(entries, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _paper_target_rights_status(lineage: Any) -> str:
    """Revalidate the read gate and the persisted account-ledger input manifest."""
    if not isinstance(lineage, dict):
        return "incomplete"
    entries = lineage.get("account_ledger_bar_inputs")
    count = lineage.get("account_ledger_bar_count")
    digest = lineage.get("account_ledger_bar_inputs_sha256")
    if (
        not isinstance(entries, list)
        or isinstance(count, bool)
        or not isinstance(count, int)
        or count != len(entries)
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or digest != _paper_target_ledger_lineage_digest(entries)
    ):
        return "incomplete"
    attestations = lineage.get("operator_rights_attestations")
    reviews = {
        json.dumps(attestation.get("review"), sort_keys=True, separators=(",", ":"))
        for attestation in attestations
        if isinstance(attestation, dict) and isinstance(attestation.get("review"), dict)
    } if isinstance(attestations, list) else set()
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            return "incomplete"
        symbol, session = entry.get("symbol"), entry.get("session")
        provider, origin = entry.get("provider"), entry.get("data_origin")
        bar_hash = entry.get("bar_sha256")
        key = (symbol, session)
        if (
            not isinstance(symbol, str)
            or not symbol
            or not isinstance(session, str)
            or not isinstance(provider, str)
            or not provider
            or not isinstance(origin, str)
            or not origin
            or not isinstance(entry.get("license"), str)
            or entry.get("corporate_actions_status") not in {"unknown", "snapshot", "verified"}
            or not isinstance(bar_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", bar_hash)
            or key in seen
        ):
            return "incomplete"
        try:
            if date.fromisoformat(session).isoformat() != session:
                return "incomplete"
        except ValueError:
            return "incomplete"
        seen.add(key)
        review = entry.get("rights_review")
        if provider == "synthetic" and origin == "synthetic_generated":
            if review is not None:
                return "incomplete"
        elif not isinstance(review, dict) or json.dumps(
            review, sort_keys=True, separators=(",", ":")
        ) not in reviews:
            return "incomplete"
    return _backtest_artifact_rights_status({"manifest": lineage})


def _paper_session_cutoff(now: datetime | None = None) -> date:
    """Use the exchange-local date when selecting the prior completed session."""
    current = now or datetime.now(timezone.utc)
    return previous_xnys_session(current.astimezone(_NEW_YORK).date())


def _local_paper_risk_context(
    session: Session,
    account_id: str,
    request: MarketOrderRequest,
    *,
    session_max_symbol_weight: float | None = None,
    additional_symbols: set[str] | None = None,
) -> tuple[PreTradeRiskContext | None, str | None]:
    account = session.get(SimulatedAccount, account_id)
    if account is None:
        return None, "account_not_found"
    try:
        if request.signal_session > _paper_session_cutoff():
            raise ValueError("future_signal_session")
        rows = _paper_orders(session, account_id)
        if any(
            row.snapshot and _paper_snapshot(row).signal_session > request.signal_session
            for row in rows
        ):
            raise ValueError("backdated_order")
        max_symbol_weight = _local_paper_max_symbol_weight(session)
        if max_symbol_weight is None:
            raise ValueError("local_risk_settings_unavailable")
        if session_max_symbol_weight is not None:
            if (
                isinstance(session_max_symbol_weight, bool)
                or not isinstance(session_max_symbol_weight, (int, float))
                or not isfinite(session_max_symbol_weight)
                or not 0 <= session_max_symbol_weight <= MAX_SYMBOL_WEIGHT
            ):
                raise ValueError("local_risk_settings_unavailable")
            max_symbol_weight = min(max_symbol_weight, float(session_max_symbol_weight))
        signal_bar = next(
            (
                bar
                for bar in _paper_market_bars(
                    request.symbol, request.signal_session, request.signal_session
                )
                if bar.session == request.signal_session
            ),
            None,
        )
        if signal_bar is None:
            raise ValueError("missing_exact_signal_bar")
        view, _, _ = _paper_account_view(account, rows, request.signal_session)
        positions = {position["symbol"]: position["quantity"] for position in view["positions"]}
        pending: list[PendingOrder] = []
        reference_symbols = {request.symbol, *positions, *(additional_symbols or set())}
        for row in rows:
            if row.snapshot is None:
                raise ValueError("paper_order_outcome_unresolved")
            order = _paper_snapshot(row)
            if order.status not in ("accepted", "partially_filled"):
                continue
            pending.append(
                PendingOrder(order.symbol, order.side, order.quantity - order.filled_quantity)
            )
            if order.side == "buy":
                reference_symbols.add(order.symbol)
        reference_bars = {request.symbol: signal_bar}
        for symbol in sorted(reference_symbols - set(reference_bars)):
            exact = next(
                (
                    bar
                    for bar in _paper_market_bars(
                        symbol, request.signal_session, request.signal_session
                    )
                    if bar.session == request.signal_session
                ),
                None,
            )
            if exact is None:
                raise ValueError("missing_exact_held_symbol_bar")
            reference_bars[symbol] = exact
        return (
            PreTradeRiskContext(
                mode=ExecutionMode.LOCAL_SIMULATED.value,
                account_id=account_id,
                signal_session=request.signal_session,
                cash_usd=view["cash_usd"],
                equity_usd=view["equity_usd"],
                positions=positions,
                pending_orders=pending,
                reference_bars=list(reference_bars.values()),
                symbol_max_weight=max_symbol_weight,
            ),
            None,
        )
    except (OSError, ValueError, TypeError, KeyError) as error:
        code = str(error)
        known = {
            "future_signal_session",
            "missing_exact_signal_bar",
            "backdated_order",
            "local_risk_settings_unavailable",
            "paper_order_outcome_unresolved",
        }
        return None, code if code in known else "signal_data_unavailable"


def _paper_snapshot(row: BrokerOrderIntent) -> OrderSnapshot:
    return OrderSnapshot.model_validate(row.snapshot)


def _paper_ledger(
    account: SimulatedAccount,
    orders: list[BrokerOrderIntent],
    through: date | None = None,
    used_bars: dict[tuple[str, date], Any] | None = None,
    market_bars_by_symbol: dict[str, tuple[Any, ...]] | None = None,
):
    cost_model = TransactionCostModel(0, 0)
    filled = sorted(
        (o for o in map(_paper_snapshot, orders) if o.filled_quantity),
        key=lambda order: (order.eligible_session, order.side != "sell", order.client_order_id),
    )
    if through is not None and any(order.eligible_session > through for order in filled):
        raise ValueError("backdated_order")
    symbols = sorted({order.symbol for order in filled})
    if not symbols:
        return PortfolioLedger(account.initial_cash_usd), [], None
    start = min(order.signal_session for order in filled)
    last_completed = _paper_session_cutoff()
    requested_end = min(through or last_completed, last_completed)
    histories = {
        symbol: (
            tuple(
                bar
                for bar in market_bars_by_symbol.get(symbol, ())
                if start <= bar.session <= requested_end
            )
            if market_bars_by_symbol is not None
            else _paper_market_bars(symbol, start, requested_end)
        )
        for symbol in symbols
    }
    if any(not history for history in histories.values()):
        raise ValueError("missing_ledger_history")
    # These complete histories determine coherent sessions as well as the ledger's
    # fill/action/mark rows, so preserve their provenance with any account target.
    for history in histories.values():
        for bar in history:
            _record_paper_ledger_bar(used_bars, bar)
    common_sessions = set.intersection(
        *(set(bar.session for bar in history) for history in histories.values())
    )
    valid_sessions = sorted(
        day for day in common_sessions if day >= max(o.eligible_session for o in filled)
    )
    if not valid_sessions:
        raise ValueError("missing_coherent_data_session")
    end = valid_sessions[-1]
    bars = {symbol: {bar.session: bar for bar in history} for symbol, history in histories.items()}
    if any(bars[order.symbol].get(order.signal_session) is None for order in filled):
        raise ValueError("missing_signal_session")
    ledger = PortfolioLedger(account.initial_cash_usd)
    curve = []
    for day in xnys_sessions(start, end):
        for symbol, quantity in list(ledger.positions.items()):
            bar = bars[symbol].get(day)
            if bar is None:
                raise ValueError("missing_held_symbol_session")
            if bar.corporate_actions_status != "verified":
                raise ValueError("unverified_corporate_actions")
            _record_paper_ledger_bar(used_bars, bar)
            ledger = ledger.apply_corporate_action(bar)
        for order in (order for order in filled if order.eligible_session == day):
            bar = bars[order.symbol].get(day)
            if bar is None:
                raise ValueError("missing_fill_session")
            if bar.corporate_actions_status != "verified":
                raise ValueError("unverified_corporate_actions")
            _record_paper_ledger_bar(used_bars, bar)
            fill = SimulatedOrderFill(
                order.client_order_id,
                order.symbol,
                day,
                order.side,
                order.quantity,
                order.filled_quantity,
                order.quantity - order.filled_quantity,
                order.average_fill_price_usd,
            )
            ledger = ledger.apply_fill(fill, fee=cost_model.estimate(fill).total)
        if ledger.positions:
            mark_bars = {symbol: bars[symbol][day] for symbol in ledger.positions}
            for bar in mark_bars.values():
                _record_paper_ledger_bar(used_bars, bar)
            marks = {symbol: bar.close for symbol, bar in mark_bars.items()}
            equity = ledger.equity(marks)
        else:
            equity = ledger.cash
        curve.append({"session": day.isoformat(), "equity_usd": equity, "cash_usd": ledger.cash})
    return ledger, curve, end


def _paper_account_view(
    account: SimulatedAccount,
    orders: list[BrokerOrderIntent],
    through: date | None = None,
    used_bars: dict[tuple[str, date], Any] | None = None,
    market_bars_by_symbol: dict[str, tuple[Any, ...]] | None = None,
):
    ledger, curve, data_session = _paper_ledger(
        account, orders, through, used_bars, market_bars_by_symbol
    )
    marks = {}
    if ledger.positions:
        if through is not None and data_session != through:
            raise ValueError("missing_exact_signal_session")
        for held_symbol in ledger.positions:
            mark_rows = (
                market_bars_by_symbol.get(held_symbol, ())
                if market_bars_by_symbol is not None
                else _paper_market_bars(held_symbol, data_session, data_session)
            )
            bar = next((b for b in mark_rows if b.session == data_session), None)
            if bar is None:
                raise ValueError("missing_position_mark")
            _record_paper_ledger_bar(used_bars, bar)
            marks[held_symbol] = bar.close
    view = {
        "id": account.id,
        "mode": "local_simulated",
        "currency": "USD",
        "cash_usd": ledger.cash,
        "equity_usd": ledger.equity(marks) if marks else ledger.cash,
        "positions": [
            {"symbol": symbol, "quantity": quantity, "market_value_usd": quantity * marks[symbol]}
            for symbol, quantity in ledger.positions.items()
        ],
    }
    return view, curve, data_session


def _paper_detail(account_id: str, session: Session):
    account = session.get(SimulatedAccount, account_id)
    if account is None:
        raise HTTPException(404, "account not found")
    rows = _paper_orders(session, account_id)
    if any(row.snapshot is None for row in rows):
        raise HTTPException(409, "paper_order_outcome_unresolved")
    try:
        view, curve, data_session = _paper_account_view(account, rows)
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(409, "paper_ledger_data_unavailable") from None
    if data_session is None and rows:
        snapshots = [_paper_snapshot(row) for row in rows if row.snapshot]
        latest_signal = max(order.signal_session for order in snapshots)
        symbols = {order.symbol for order in snapshots if order.signal_session == latest_signal}
        try:
            if symbols and all(
                any(
                    bar.session == latest_signal
                    for bar in _paper_market_bars(symbol, latest_signal, latest_signal)
                )
                for symbol in symbols
            ):
                data_session = latest_signal
        except (OSError, ValueError, TypeError, KeyError):
            raise HTTPException(409, "paper_market_data_unavailable") from None
    return {
        "account": view,
        "orders": [_paper_snapshot(r).model_dump(mode="json") for r in rows],
        "emergency_stop": session.get(BrokerEmergencyStop, ("local_simulated", account_id))
        is not None,
        "data_session": data_session.isoformat() if data_session else None,
        "data_status": "available" if data_session else "missing",
        "equity_curve": curve,
        "execution_assumptions": {
            "commission_bps": 0,
            "slippage_bps": 0,
            "participation_rate": 0.01,
        },
    }


def _alpaca_paper_broker() -> AlpacaPaperBroker:
    settings = Settings.from_env()
    api_key, secret_key = settings.alpaca_paper_api_key, settings.alpaca_paper_secret_key
    if (
        not api_key
        or not api_key.strip()
        or api_key != api_key.strip()
        or not secret_key
        or not secret_key.strip()
        or secret_key != secret_key.strip()
    ):
        raise HTTPException(503, "alpaca_paper_credentials_unavailable")
    return AlpacaPaperBroker(api_key, secret_key)


def _validate_alpaca_account_id(account_id: str) -> None:
    try:
        _validate_broker_account_id(account_id)
    except ValueError:
        raise HTTPException(422, "invalid_alpaca_account_id") from None


def _alpaca_tracked_state(session: Session, account_id: str | None = None) -> dict[str, Any]:
    intent_query = select(BrokerOrderIntent).where(
        BrokerOrderIntent.broker_mode == ExecutionMode.ALPACA_PAPER.value
    )
    stop_query = select(BrokerEmergencyStop.broker_account_id).where(
        BrokerEmergencyStop.broker_mode == ExecutionMode.ALPACA_PAPER.value
    )
    if account_id is not None:
        intent_query = intent_query.where(BrokerOrderIntent.broker_account_id == account_id)
        stop_query = stop_query.where(BrokerEmergencyStop.broker_account_id == account_id)
    intents = list(
        session.scalars(
            intent_query.order_by(BrokerOrderIntent.id)
        )
    )
    stopped = list(session.scalars(stop_query))
    return {
        "intents": [
            {
                "broker_account_id": row.broker_account_id,
                "client_order_id": row.client_order_id,
                "status": row.status,
                "request": row.request,
                "snapshot": row.snapshot,
            }
            for row in intents
        ],
        "emergency_stopped_account_ids": stopped,
    }


@app.get("/api/paper-trading/alpaca/snapshot", response_model=AlpacaPaperSnapshotEnvelope)
def paper_alpaca_snapshot(session: Session = Depends(get_session)):
    settings = Settings.from_env()
    api_key, secret_key = settings.alpaca_paper_api_key, settings.alpaca_paper_secret_key
    if api_key is None and secret_key is None:
        return {"status": "not_configured", "snapshot": None, **_alpaca_tracked_state(session)}
    if (
        not api_key
        or not api_key.strip()
        or api_key != api_key.strip()
        or not secret_key
        or not secret_key.strip()
        or secret_key != secret_key.strip()
    ):
        return {"status": "misconfigured", "snapshot": None, **_alpaca_tracked_state(session)}
    try:
        broker = AlpacaPaperBroker(api_key, secret_key)
        snapshot = AlpacaPaperSnapshot(
            account=broker.get_account(),
            positions=broker.list_positions(),
            orders=broker.list_orders(),
        )
    except (AlpacaError, KeyError, TypeError, ValueError):
        return {
            "status": "unavailable",
            "snapshot": None,
            **_alpaca_tracked_state(session),
        }
    return {
        "status": "connected",
        "snapshot": snapshot,
        **_alpaca_tracked_state(session, snapshot.account.account_id),
    }


def _alpaca_risk_context(
    session: Session,
    broker: AlpacaPaperBroker,
    account_id: str,
    request: MarketOrderRequest,
) -> tuple[PreTradeRiskContext | None, str | None]:
    _validate_broker_account_id(account_id)
    account = broker.get_account()
    if account.mode is not ExecutionMode.ALPACA_PAPER or account.account_id != account_id:
        raise HTTPException(409, "alpaca_account_mismatch")
    now = broker._now()
    if now.date() != request.signal_session or now.hour < 19:
        return None, "outside_signal_window"
    if now.tzinfo is None or now.utcoffset() is None:
        return None, "stale_signal_data"
    now_utc = now.astimezone(timezone.utc)

    def is_fresh_reference_bar(bar: Any) -> bool:
        if (
            bar.provider != "Alpaca"
            or bar.data_origin != "provider_api"
            or bar.retrieved_at is None
            or not isinstance(bar.retrieved_at, datetime)
            or bar.retrieved_at.tzinfo is None
            or bar.retrieved_at.utcoffset() is None
        ):
            return False
        try:
            retrieved_utc = bar.retrieved_at.astimezone(timezone.utc)
        except (OverflowError, ValueError):
            return False
        retrieved_et = retrieved_utc.astimezone(_NEW_YORK)
        return (
            retrieved_et.date() == request.signal_session
            and retrieved_et.time() >= datetime_time(19)
            and retrieved_utc <= now_utc
        )

    if not request.quantity.is_integer():
        return None, "whole_shares_required"
    intents = list(
        session.scalars(
            select(BrokerOrderIntent).where(
                BrokerOrderIntent.broker_mode == broker.mode.value,
                BrokerOrderIntent.broker_account_id == account_id,
            )
        )
    )
    if any(
        row.status in ("intent", "unknown") and row.client_order_id != request.client_order_id
        for row in intents
    ):
        return None, "unresolved_order_intent"
    positions = broker.list_positions()
    orders = broker.list_orders()
    if any(position.mode is not broker.mode for position in positions) or any(
        order.mode is not broker.mode for order in orders
    ):
        raise ValueError("broker returned a snapshot for another execution mode")
    pending = [
        PendingOrder(order.symbol, order.side, order.quantity - order.filled_quantity)
        for order in orders
        if order.status in ("accepted", "partially_filled")
    ]
    reference_symbols = {request.symbol} | {
        order.symbol for order in pending if order.side == "buy"
    }
    reference_bars = []
    for symbol in sorted(reference_symbols):
        try:
            bars = _paper_market_bars(symbol, request.signal_session, request.signal_session)
        except (OSError, ValueError, TypeError, KeyError):
            return None, "signal_data_unavailable"
        bar = next((item for item in bars if item.session == request.signal_session), None)
        if bar is None:
            return None, (
                "missing_exact_signal_bar"
                if symbol == request.symbol
                else "missing_exact_pending_symbol_bar"
            )
        if not is_fresh_reference_bar(bar):
            return None, "stale_signal_data"
        reference_bars.append(bar)
    return (
        PreTradeRiskContext(
            mode=broker.mode.value,
            account_id=account_id,
            signal_session=request.signal_session,
            cash_usd=account.cash_usd,
            equity_usd=account.equity_usd,
            positions={position.symbol: position.quantity for position in positions},
            pending_orders=pending,
            reference_bars=reference_bars,
            symbol_max_weight=MAX_SYMBOL_WEIGHT,
        ),
        None,
    )


@app.post("/api/paper-trading/alpaca/accounts/{account_id}/orders")
@_paper_serialized
def paper_alpaca_submit(
    account_id: str, payload: PaperOrderCreate, session: Session = Depends(get_session)
):
    _validate_alpaca_account_id(account_id)
    try:
        request = MarketOrderRequest(**payload.model_dump())
    except (TypeError, ValueError):
        raise HTTPException(422, "invalid_alpaca_order_request") from None
    existing = session.scalar(
        select(BrokerOrderIntent).where(
            BrokerOrderIntent.broker_mode == ExecutionMode.ALPACA_PAPER.value,
            BrokerOrderIntent.broker_account_id == account_id,
            BrokerOrderIntent.client_order_id == request.client_order_id,
        )
    )
    if existing is not None and existing.request != request.model_dump(mode="json"):
        raise HTTPException(409, "client_order_id_conflict")
    if existing is not None and existing.status in ("submitted", "rejected"):
        snapshot = OrderSnapshot.model_validate(existing.snapshot)
        if snapshot.status == "rejected":
            raise HTTPException(409, snapshot.rejection_reason or "order_rejected")
        return snapshot.model_dump(mode="json")
    try:
        broker = _alpaca_paper_broker()
    except HTTPException:
        raise
    try:
        if existing is None:
            risk_context, risk_rejection = _alpaca_risk_context(
                session, broker, account_id, request
            )
            snapshot = submit_idempotent_order(
                session, broker, account_id, request, risk_context, risk_rejection
            )
        else:
            _validate_broker_account(broker, account_id)
            snapshot = submit_idempotent_order(session, broker, account_id, request)
    except HTTPException:
        raise
    except OrderIntentConflict:
        raise HTTPException(409, "client_order_id_conflict") from None
    except OrderOutcomeUnknown:
        raise HTTPException(409, "order_outcome_unknown") from None
    except (AlpacaError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(503, "alpaca_paper_order_unavailable") from None
    if snapshot.status == "rejected":
        raise HTTPException(409, snapshot.rejection_reason or "order_rejected")
    return snapshot.model_dump(mode="json")


@app.post("/api/paper-trading/alpaca/accounts/{account_id}/orders/{client_order_id}/cancel")
@_paper_serialized
def paper_alpaca_cancel(
    account_id: str, client_order_id: str, session: Session = Depends(get_session)
):
    _validate_alpaca_account_id(account_id)
    intent = session.scalar(
        select(BrokerOrderIntent).where(
            BrokerOrderIntent.broker_mode == ExecutionMode.ALPACA_PAPER.value,
            BrokerOrderIntent.broker_account_id == account_id,
            BrokerOrderIntent.client_order_id == client_order_id,
        )
    )
    if intent is None:
        raise HTTPException(404, "tracked order not found")
    if intent.status == "rejected" and intent.snapshot:
        return intent.snapshot
    broker = None
    try:
        broker = _alpaca_paper_broker()
        _validate_broker_account(broker, account_id)
        request = MarketOrderRequest.model_validate(intent.request)
        remote = broker.get_order(client_order_id)
        if remote is None or not _snapshot_matches_request(remote, request, broker.mode):
            _activate_emergency_stop(session, broker, account_id)
            intent.status = "unknown"
            session.commit()
            emergency_stop(session, broker, account_id)
            raise HTTPException(409, "tracked_order_unconfirmed")
        local = OrderSnapshot.model_validate(intent.snapshot) if intent.snapshot else None
        if local is not None and not _order_snapshot_progresses(local, remote):
            _activate_emergency_stop(session, broker, account_id)
            intent.status = "unknown"
            session.commit()
            emergency_stop(session, broker, account_id)
            raise HTTPException(409, "tracked_order_mismatch")
        snapshot = (
            broker.cancel_order(client_order_id)
            if remote.status in ("accepted", "partially_filled")
            else remote
        )
        if not _order_snapshot_progresses(remote, snapshot):
            _activate_emergency_stop(session, broker, account_id)
            intent.status = "unknown"
            session.commit()
            emergency_stop(session, broker, account_id)
            raise HTTPException(502, "alpaca_paper_cancel_unconfirmed")
        if snapshot.status in ("accepted", "partially_filled"):
            intent.status = "unknown"
            intent.snapshot = snapshot.model_dump(mode="json")
            session.commit()
            emergency_stop(session, broker, account_id)
            raise HTTPException(502, "alpaca_paper_cancel_unconfirmed")
        intent.status = "submitted"
        intent.snapshot = snapshot.model_dump(mode="json")
        session.commit()
        return snapshot.model_dump(mode="json")
    except HTTPException:
        raise
    except Exception:
        if broker is None:
            _latch_emergency_stop(session, ExecutionMode.ALPACA_PAPER.value, account_id)
        else:
            emergency_stop(session, broker, account_id)
        intent.status = "unknown"
        session.commit()
        raise HTTPException(502, "alpaca_paper_cancel_unavailable") from None


@app.post("/api/paper-trading/alpaca/accounts/{account_id}/reconcile")
@_paper_serialized
def paper_alpaca_reconcile(account_id: str, session: Session = Depends(get_session)):
    _validate_alpaca_account_id(account_id)
    try:
        broker = _alpaca_paper_broker()
        return reconcile_broker_orders(session, broker, account_id)
    except HTTPException:
        _latch_emergency_stop(session, ExecutionMode.ALPACA_PAPER.value, account_id)
        raise
    except Exception:
        _latch_emergency_stop(session, ExecutionMode.ALPACA_PAPER.value, account_id)
        raise HTTPException(503, "alpaca_paper_reconciliation_unavailable") from None


@app.post("/api/paper-trading/alpaca/accounts/{account_id}/emergency-stop")
@_paper_serialized
def paper_alpaca_emergency_stop(account_id: str, session: Session = Depends(get_session)):
    _validate_alpaca_account_id(account_id)
    try:
        broker = _alpaca_paper_broker()
    except HTTPException:
        _latch_emergency_stop(session, ExecutionMode.ALPACA_PAPER.value, account_id)
        return {
            "canceled_order_ids": [],
            "failures": [{"order_id": "*", "code": "credentials_unavailable"}],
        }
    return emergency_stop(session, broker, account_id)


@app.delete("/api/paper-trading/alpaca/accounts/{account_id}/emergency-stop")
@_paper_serialized
def paper_alpaca_clear_emergency_stop(account_id: str, session: Session = Depends(get_session)):
    _validate_alpaca_account_id(account_id)
    try:
        broker = _alpaca_paper_broker()
        clear_emergency_stop(session, broker, account_id)
    except HTTPException:
        raise
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    except Exception:
        raise HTTPException(503, "alpaca_paper_stop_clear_unavailable") from None
    return {"emergency_stop": False}


@app.get("/api/paper-trading/accounts")
def paper_list_accounts(session: Session = Depends(get_session)):
    return [
        _paper_detail(a.id, session)["account"]
        for a in session.scalars(select(SimulatedAccount).order_by(SimulatedAccount.id))
    ]


@app.post("/api/paper-trading/accounts", status_code=201)
def paper_create_account(payload: SimulatedAccountCreate, session: Session = Depends(get_session)):
    a = SimulatedAccount(id=str(uuid4()), initial_cash_usd=payload.initial_cash_usd)
    session.add(a)
    session.commit()
    return _paper_detail(a.id, session)["account"]


@app.get("/api/paper-trading/accounts/{account_id}")
def paper_get_account(account_id: str, session: Session = Depends(get_session)):
    return _paper_detail(account_id, session)


@app.get(
    "/api/paper-trading/accounts/{account_id}/target",
    response_model=SupervisedPaperTargetSnapshotOut | None,
)
def paper_get_account_target(account_id: str, session: Session = Depends(get_session)):
    """Return the latest account-scoped target.

    Intent IDs do not imply acceptance or fills; lineage covers target inputs only.
    """
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    latest_session_id = session.scalar(
        select(SupervisedPaperSession.id)
        .where(SupervisedPaperSession.account_id == account_id)
        .order_by(SupervisedPaperSession.started_at.desc(), SupervisedPaperSession.id.desc())
        .limit(1)
    )
    latest = session.execute(
        select(SupervisedPaperTargetSnapshot, SupervisedPaperSession)
        .join(
            SupervisedPaperSession,
            SupervisedPaperSession.id == SupervisedPaperTargetSnapshot.session_id,
        )
        .where(SupervisedPaperSession.account_id == account_id)
        .order_by(
            SupervisedPaperTargetSnapshot.created_at.desc(),
            SupervisedPaperTargetSnapshot.id.desc(),
        )
        .limit(1)
    ).first()
    if latest is None:
        return None
    snapshot, supervised = latest
    rights_status = "not_applicable"
    if (snapshot.weights is None) != (snapshot.cash_weight is None):
        raise HTTPException(403, "paper target rights are not affirmative")
    if snapshot.weights is not None:
        try:
            validated_weights, validated_cash = _validated_paper_target(
                snapshot.weights, snapshot.cash_weight
            )
        except ValueError:
            raise HTTPException(403, "paper target snapshot is unavailable") from None
        if validated_weights != snapshot.weights or validated_cash != snapshot.cash_weight:
            raise HTTPException(403, "paper target snapshot is unavailable")
        rights_status = _paper_target_rights_status(snapshot.rights_lineage)
        if rights_status not in {"affirmative", "synthetic_only_not_market_evidence"}:
            raise HTTPException(403, "paper target rights are not affirmative")
    try:
        if snapshot.weights is None and (
            snapshot.optimizer_diagnostics is not None or snapshot.optimizer_inputs is not None
        ):
            raise ValueError("optimizer details cannot exist without target weights")
        optimizer_diagnostics, optimizer_inputs = _validated_supervised_optimizer_details(
            snapshot, supervised
        )
    except (TypeError, ValueError, ValidationError):
        raise HTTPException(403, "paper target snapshot is unavailable") from None
    return SupervisedPaperTargetSnapshotOut(
        account_id=account_id,
        session_id=snapshot.session_id,
        signal_session=snapshot.signal_session,
        strategy_id=snapshot.strategy_id,
        strategy_version=snapshot.strategy_version,
        strategy_name=snapshot.strategy_name,
        status=snapshot.status,
        weights=snapshot.weights,
        cash_weight=snapshot.cash_weight,
        optimizer_diagnostics=optimizer_diagnostics,
        optimizer_inputs=optimizer_inputs,
        rights_status=rights_status,
        planned_order_ids=snapshot.planned_order_ids,
        durable_order_intent_ids=_persisted_supervised_intent_ids(
            session, account_id, snapshot.planned_order_requests
        ),
        error=snapshot.error,
        is_stale=snapshot.session_id != latest_session_id,
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
    )


@app.post("/api/paper-trading/accounts/{account_id}/orders")
@_paper_serialized
def paper_submit(
    account_id: str, payload: PaperOrderCreate, session: Session = Depends(get_session)
):
    account = session.get(SimulatedAccount, account_id)
    if account is None:
        raise HTTPException(404, "account not found")
    try:
        request = MarketOrderRequest(**payload.model_dump())
        broker = _PaperBrokerFacade(account_id, session)
        existing = session.scalar(
            select(BrokerOrderIntent).where(
                BrokerOrderIntent.broker_mode == broker.mode.value,
                BrokerOrderIntent.broker_account_id == account_id,
                BrokerOrderIntent.client_order_id == request.client_order_id,
            )
        )
        if existing is not None and existing.status in ("submitted", "rejected"):
            snapshot = submit_idempotent_order(session, broker, account_id, request)
            if snapshot.status == "rejected":
                raise HTTPException(409, snapshot.rejection_reason)
            return snapshot.model_dump(mode="json")

        risk, risk_rejection = _local_paper_risk_context(session, account_id, request)

        snapshot = submit_idempotent_order(
            session, broker, account_id, request, risk, risk_rejection=risk_rejection
        )
        if snapshot.status == "rejected":
            raise HTTPException(409, snapshot.rejection_reason)
        return snapshot.model_dump(mode="json")
    except HTTPException:
        raise
    except OrderIntentConflict as error:
        raise HTTPException(409, str(error)) from None
    except OrderOutcomeUnknown as error:
        raise HTTPException(409, str(error)) from None
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(409, "paper_order_validation_failed") from None


def _process_local_paper_orders(
    account_id: str, session: Session, only_client_order_ids: set[str] | None = None
):
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    if session.get(BrokerEmergencyStop, ("local_simulated", account_id)):
        raise HTTPException(409, "emergency_stop_active")
    rows = _paper_orders(session, account_id)
    if any(row.snapshot is None for row in rows):
        raise HTTPException(409, "paper_order_outcome_unresolved")
    last_completed = _paper_session_cutoff()
    due = sorted(
        (
            r
            for r in rows
            if _paper_snapshot(r).status in ("accepted", "partially_filled")
            and _paper_snapshot(r).eligible_session <= last_completed
            and (only_client_order_ids is None or r.client_order_id in only_client_order_ids)
        ),
        key=lambda r: (
            _paper_snapshot(r).eligible_session,
            _paper_snapshot(r).side != "sell",
            r.client_order_id,
        ),
    )
    for day in sorted({_paper_snapshot(r).eligible_session for r in due}):
        todays = [r for r in due if _paper_snapshot(r).eligible_session == day]
        try:
            before, _, _ = _paper_account_view(
                session.get(SimulatedAccount, account_id),
                _paper_orders(session, account_id),
                previous_xnys_session(day),
            )
            ledger = PortfolioLedger(
                before["cash_usd"],
                {p["symbol"]: p["quantity"] for p in before["positions"]},
            )
            bars = {}
            for symbol in set(ledger.positions) | {_paper_snapshot(r).symbol for r in todays}:
                bars[symbol] = next(
                    (b for b in _paper_market_bars(symbol, day, day) if b.session == day), None
                )
            if any(bar is None for bar in bars.values()):
                if any(bars.get(symbol) is None for symbol in ledger.positions):
                    raise HTTPException(409, "missing_held_symbol_session")
                raise HTTPException(409, "missing_exact_execution_bar")
            if any(bar.corporate_actions_status != "verified" for bar in bars.values()):
                raise HTTPException(409, "unverified_corporate_actions")
            for symbol in tuple(ledger.positions):
                ledger = ledger.apply_corporate_action(bars[symbol])
            # A daily bar cannot map a new order's quantity across an execution-day split.
            for row in todays:
                order = _paper_snapshot(row)
                bar = bars[order.symbol]
                if bar.split_factor != 1:
                    row.snapshot = order.model_copy(
                        update={"status": "rejected", "rejection_reason": "split_on_execution_date"}
                    ).model_dump(mode="json")
            todays = [
                r for r in todays if _paper_snapshot(r).status in ("accepted", "partially_filled")
            ]
            used = {}
            for row in todays:
                order = _paper_snapshot(row)
                if order.side != "sell":
                    continue
                bar = bars[order.symbol]
                room = max(0, bar.volume * 0.01 - used.get(order.symbol, 0))
                liquidity = simulate_market_order_fill(
                    SimulatedMarketOrder(
                        order.client_order_id,
                        order.symbol,
                        order.signal_session,
                        order.side,
                        order.quantity - order.filled_quantity,
                    ),
                    bar,
                    0.01,
                ).filled_quantity
                qty = min(liquidity, room, ledger.positions.get(order.symbol, 0))
                if qty:
                    used[order.symbol] = used.get(order.symbol, 0) + qty
                    ledger = ledger.apply_fill(
                        SimulatedOrderFill(
                            order.client_order_id,
                            order.symbol,
                            day,
                            order.side,
                            order.quantity - order.filled_quantity,
                            qty,
                            order.quantity - order.filled_quantity - qty,
                            bar.open,
                        )
                    )
                    total = order.filled_quantity + qty
                    row.snapshot = order.model_copy(
                        update={
                            "status": "filled" if total == order.quantity else "canceled",
                            "filled_quantity": total,
                            "average_fill_price_usd": bar.open,
                        }
                    ).model_dump(mode="json")
                else:
                    row.snapshot = order.model_copy(
                        update={"status": "rejected", "rejection_reason": "no_executable_quantity"}
                    ).model_dump(mode="json")
            buys = []
            for row in todays:
                order = _paper_snapshot(row)
                if order.side == "buy":
                    bar = bars[order.symbol]
                    room = max(0, bar.volume * 0.01 - used.get(order.symbol, 0))
                    liquidity = simulate_market_order_fill(
                        SimulatedMarketOrder(
                            order.client_order_id,
                            order.symbol,
                            order.signal_session,
                            order.side,
                            order.quantity - order.filled_quantity,
                        ),
                        bar,
                        0.01,
                    ).filled_quantity
                    qty = min(liquidity, room)
                    if qty:
                        buys.append((row, order, bar, qty))
                        used[order.symbol] = used.get(order.symbol, 0) + qty
                    else:
                        row.snapshot = order.model_copy(
                            update={
                                "status": "rejected",
                                "rejection_reason": "no_executable_quantity",
                            }
                        ).model_dump(mode="json")
            total_cost = fsum(qty * bar.open for _, _, bar, qty in buys)
            scale = 1.0
            if total_cost > ledger.cash:
                scale = max(0.0, nextafter(ledger.cash / total_cost, 0.0))
            for row, order, bar, qty in buys:
                qty = min(qty * scale, order.quantity - order.filled_quantity)
                if qty * bar.open > ledger.cash:
                    qty = min(qty, ledger.cash / bar.open)
                    while qty and qty * bar.open > ledger.cash:
                        qty = nextafter(qty, 0.0)
                if qty:
                    ledger = ledger.apply_fill(
                        SimulatedOrderFill(
                            order.client_order_id,
                            order.symbol,
                            day,
                            order.side,
                            order.quantity - order.filled_quantity,
                            qty,
                            order.quantity - order.filled_quantity - qty,
                            bar.open,
                        )
                    )
                    total = order.filled_quantity + qty
                    row.snapshot = order.model_copy(
                        update={
                            "status": "filled" if total >= order.quantity else "canceled",
                            "filled_quantity": min(total, order.quantity),
                            "average_fill_price_usd": bar.open,
                        }
                    ).model_dump(mode="json")
                else:
                    row.snapshot = order.model_copy(
                        update={"status": "rejected", "rejection_reason": "no_executable_quantity"}
                    ).model_dump(mode="json")
            session.commit()
        except HTTPException:
            session.rollback()
            raise
        except (OSError, ValueError, TypeError, KeyError):
            session.rollback()
            raise HTTPException(409, "paper_execution_data_unavailable") from None
    return _paper_detail(account_id, session)


@app.post("/api/paper-trading/accounts/{account_id}/process")
@_paper_serialized
def paper_process(account_id: str, session: Session = Depends(get_session)):
    return _process_local_paper_orders(account_id, session)


@app.post("/api/paper-trading/accounts/{account_id}/orders/{client_order_id}/cancel")
@_paper_serialized
def paper_cancel(account_id: str, client_order_id: str, session: Session = Depends(get_session)):
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    row = session.scalar(
        select(BrokerOrderIntent).where(
            BrokerOrderIntent.broker_mode == "local_simulated",
            BrokerOrderIntent.broker_account_id == account_id,
            BrokerOrderIntent.client_order_id == client_order_id,
        )
    )
    if row is None:
        raise HTTPException(404, "order not found")
    order = _paper_snapshot(row)
    if order.status in ("accepted", "partially_filled"):
        order = order.model_copy(update={"status": "canceled"})
        row.snapshot = order.model_dump(mode="json")
        session.commit()
    return order.model_dump(mode="json")


@app.post("/api/paper-trading/accounts/{account_id}/reconcile")
@_paper_serialized
def paper_reconcile(account_id: str, session: Session = Depends(get_session)):
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    result = reconcile_broker_orders(
        session, _PaperBrokerFacade(account_id, session), account_id
    )
    failed_before_comparison = {"account_validation_failed", "order_list_failed"}
    if not failed_before_comparison.intersection(result.get("discrepancies", [])):
        reconciled_at = datetime.now(timezone.utc)
        active_sessions = session.scalars(
            select(SupervisedPaperSession).where(
                SupervisedPaperSession.account_id == account_id,
                SupervisedPaperSession.status == "active",
            )
        )
        for paper_session in active_sessions:
            paper_session.last_reconciliation_at = reconciled_at
        session.commit()
    return result


@app.post("/api/paper-trading/accounts/{account_id}/emergency-stop")
def paper_stop(account_id: str, session: Session = Depends(get_session)):
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    return emergency_stop(session, _PaperBrokerFacade(account_id, session), account_id)


class _PaperBrokerFacade:
    mode = ExecutionMode.LOCAL_SIMULATED

    def __init__(self, account_id, session):
        self.account_id, self.session = account_id, session

    def get_account(self):
        return AccountSnapshot(mode=self.mode, account_id=self.account_id, cash_usd=1, equity_usd=1)

    def list_orders(self):
        return [
            _paper_snapshot(r) for r in _paper_orders(self.session, self.account_id) if r.snapshot
        ]

    def list_positions(self):
        return []

    def submit_order(self, request):
        return OrderSnapshot(
            mode=self.mode,
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            side=request.side,
            quantity=request.quantity,
            signal_session=request.signal_session,
            eligible_session=request.eligible_session,
            status="accepted",
            filled_quantity=0,
            average_fill_price_usd=None,
        )

    def get_order(self, client_order_id):
        return next((o for o in self.list_orders() if o.client_order_id == client_order_id), None)

    def cancel_order(self, client_order_id):
        row = self.session.scalar(
            select(BrokerOrderIntent).where(
                BrokerOrderIntent.broker_mode == self.mode.value,
                BrokerOrderIntent.broker_account_id == self.account_id,
                BrokerOrderIntent.client_order_id == client_order_id,
            )
        )
        if row is None or not row.snapshot:
            raise ValueError("order not found")
        order = _paper_snapshot(row)
        if order.status in ("accepted", "partially_filled"):
            order = order.model_copy(update={"status": "canceled"})
            row.snapshot = order.model_dump(mode="json")
            self.session.commit()
        return order


class _SupervisedSignalBlocked(Exception):
    pass


def _supervised_session_payload(row: SupervisedPaperSession) -> dict[str, Any]:
    return SupervisedPaperSessionOut.model_validate(
        {
            "id": row.id,
            "account_id": row.account_id,
            "strategy_id": row.strategy_id,
            "strategy_version": row.strategy_version,
            "strategy_name": row.strategy_name,
            "mode": row.mode,
            "data_source": row.data_source,
            "status": row.status,
            "process_id": row.process_id,
            "heartbeat_at": row.heartbeat_at,
            "connection_state": _supervised_session_connection_state(row),
            "risk_limits": row.risk_limits,
            "last_reconciliation_at": row.last_reconciliation_at,
            "pending_signal_session": row.pending_signal_session,
            "last_signal_session": row.last_signal_session,
            "last_signal_status": row.last_signal_status,
            "last_signal_order_ids": row.last_signal_order_ids or [],
            "last_signal_at": row.last_signal_at,
            "last_risk_outcome": row.last_risk_outcome,
            "last_error": row.last_error,
            "started_at": row.started_at,
            "stopped_at": row.stopped_at,
        }
    ).model_dump(mode="python")


def _supervised_session_connection_state(
    row: SupervisedPaperSession, now: datetime | None = None
) -> Literal["connected", "disconnected"]:
    worker = _supervised_session_worker
    if (
        row.status != "active"
        or row.process_id != os.getpid()
        or worker is None
        or not worker.is_alive()
        or row.heartbeat_at is None
    ):
        return "disconnected"

    heartbeat = row.heartbeat_at
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    heartbeat_age = current - heartbeat
    if (
        heartbeat_age < -timedelta(seconds=2)
        or heartbeat_age > _SUPERVISED_SESSION_HEARTBEAT_TIMEOUT
    ):
        return "disconnected"
    return "connected"


def _supervised_paper_worker_available() -> bool:
    stop = _supervised_session_worker_stop
    worker = _supervised_session_worker
    return (
        stop is not None
        and not stop.is_set()
        and worker is not None
        and worker.is_alive()
    )


def _supervised_paper_worker_died_during_lifespan() -> bool:
    stop = _supervised_session_worker_stop
    worker = _supervised_session_worker
    return (
        stop is not None
        and not stop.is_set()
        and worker is not None
        and not worker.is_alive()
    )


def _supervised_model_snapshot(
    session: Session, config: dict[str, Any], settings: Settings
) -> dict[str, Any] | None:
    artifact_id = config.get("model_artifact_id")
    if artifact_id is None:
        return None
    registration = session.get(ModelRegistration, artifact_id)
    if registration is None:
        raise ValueError("selected model is not registered")
    _, manifest = ModelBundleStore(settings.models_dir).load(artifact_id)
    if (
        registration.target != "absolute_five_session_open_to_open_return"
        or not _model_registration_matches_manifest(registration, manifest)
        or manifest["feature_columns"] != list(FEATURE_COLUMNS)
    ):
        raise ValueError("selected model is invalid")
    model_dataset_manifest = _load_model_dataset_manifest(session, manifest["training_job"])
    _require_model_dataset_scopes(
        model_dataset_manifest,
        "personal_research_allowed",
        "derived_artifacts_allowed",
        "local_visualization_allowed",
    )
    return {
        "artifact_id": registration.artifact_id,
        "target": registration.target,
        "model_type": registration.model_type,
        "bundle_version": registration.bundle_version,
        "feature_columns": registration.feature_columns,
        "validation_mse": registration.validation_mse,
        "registry_version": registration.registry_version,
        "provenance_verified": False,
    }


def _validated_paper_target(weights: dict[str, float], cash_weight: float):
    rounding_tolerance = 1e-12
    if not isinstance(weights, dict):
        raise ValueError("invalid_paper_target_weights")
    normalized = {}
    for raw_symbol, weight in weights.items():
        symbol = _symbol(raw_symbol)
        if symbol in normalized or isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ValueError("invalid_paper_target_weights")
        value = float(weight)
        if not isfinite(value) or value < 0:
            raise ValueError("invalid_paper_target_weights")
        normalized[symbol] = value
    if isinstance(cash_weight, bool) or not isinstance(cash_weight, (int, float)):
        raise ValueError("invalid_paper_target_cash_weight")
    cash = float(cash_weight)
    total = fsum(normalized.values())
    if (
        not isfinite(cash)
        or cash < -rounding_tolerance
        or cash > 1 + rounding_tolerance
        or total > 1 + rounding_tolerance
        or not isclose(total + cash, 1.0, rel_tol=0, abs_tol=rounding_tolerance)
    ):
        raise ValueError("invalid_paper_target_cash_weight")
    # Correct only solver roundoff in the saved snapshot; order sizing keeps the raw target.
    if total > 1:
        largest_symbol = max(normalized, key=normalized.__getitem__)
        normalized[largest_symbol] -= total - 1
        if fsum(normalized.values()) > 1:
            normalized[largest_symbol] = nextafter(normalized[largest_symbol], -float("inf"))
    total = fsum(normalized.values())
    return dict(sorted(normalized.items())), 1 - total


def _new_supervised_target_snapshot(
    row: SupervisedPaperSession, signal_session: date
) -> SupervisedPaperTargetSnapshot:
    now = datetime.now(timezone.utc)
    return SupervisedPaperTargetSnapshot(
        id=str(uuid4()),
        session_id=row.id,
        signal_session=signal_session,
        strategy_id=row.strategy_id,
        strategy_version=row.strategy_version,
        strategy_name=row.strategy_name,
        status="queued",
        weights=None,
        cash_weight=None,
        rights_lineage=None,
        planned_order_ids=[],
        planned_order_requests=[],
        durable_order_intent_ids=[],
        error=None,
        created_at=now,
        updated_at=now,
    )


def _latest_supervised_target_snapshot(
    session: Session, session_id: str, signal_session: date
) -> SupervisedPaperTargetSnapshot | None:
    return session.scalar(
        select(SupervisedPaperTargetSnapshot)
        .where(
            SupervisedPaperTargetSnapshot.session_id == session_id,
            SupervisedPaperTargetSnapshot.signal_session == signal_session,
        )
        .order_by(
            SupervisedPaperTargetSnapshot.created_at.desc(),
            SupervisedPaperTargetSnapshot.id.desc(),
        )
        .limit(1)
    )


def _persisted_supervised_intent_ids(
    session: Session,
    account_id: str,
    planned_order_requests: list[dict[str, Any]] | None,
) -> list[str]:
    if not planned_order_requests:
        return []
    expected = {
        request.get("client_order_id"): request
        for request in planned_order_requests
        if isinstance(request, dict) and isinstance(request.get("client_order_id"), str)
    }
    if not expected:
        return []
    persisted = {
        intent.client_order_id
        for intent in session.scalars(
            select(BrokerOrderIntent).where(
                BrokerOrderIntent.broker_mode == ExecutionMode.LOCAL_SIMULATED.value,
                BrokerOrderIntent.broker_account_id == account_id,
                BrokerOrderIntent.client_order_id.in_(expected),
            )
        )
        if intent.request == expected[intent.client_order_id]
    }
    return [
        request["client_order_id"]
        for request in planned_order_requests
        if isinstance(request, dict)
        and request.get("client_order_id") in persisted
    ]


def _optimizer_diagnostics_data(
    diagnostics: OptimizerDiagnostics | None,
) -> dict[str, Any] | None:
    if diagnostics is None:
        return None
    if not isinstance(diagnostics, OptimizerDiagnostics):
        raise ValueError("optimizer diagnostics are invalid")
    return {
        "expected_return_5d": diagnostics.expected_return_5d,
        "expected_risk_5d": diagnostics.expected_risk_5d,
        "turnover_fraction": diagnostics.turnover_fraction,
        "estimated_cost_fraction": diagnostics.estimated_cost_fraction,
        "actual_sector_exposure": (
            None
            if diagnostics.actual_sector_exposure is None
            else dict(diagnostics.actual_sector_exposure)
        ),
        "target_sector_exposure": (
            None
            if diagnostics.target_sector_exposure is None
            else dict(diagnostics.target_sector_exposure)
        ),
        "sector_classifications": (
            None
            if diagnostics.sector_classifications is None
            else {
                symbol: dict(sectors)
                for symbol, sectors in diagnostics.sector_classifications.items()
            }
        ),
    }


def _supervised_optimizer_inputs(
    expected: ExpectedReturns,
    constraints: PortfolioConstraints,
    *,
    risk_aversion: float,
    max_weight: float,
) -> dict[str, Any]:
    transaction_cost_model = constraints.transaction_cost_model
    inputs = SupervisedPaperTargetOptimizerInputsOut(
        method="mean_variance",
        scope="effective_optimizer_settings_only",
        signal_session=expected.signal_session.isoformat(),
        horizon_sessions=expected.horizon_sessions,
        risk_aversion=float(risk_aversion),
        max_weight=float(max_weight),
        constraints={
            "current_weights": dict(constraints.current_weights),
            "turnover_penalty": constraints.turnover_penalty,
            "transaction_cost_model": {
                "commission_bps": transaction_cost_model.commission_bps,
                "slippage_bps": transaction_cost_model.slippage_bps,
                "cost_basis": "modeled_not_observed",
            },
            "min_cash_weight": constraints.min_cash_weight,
            "symbol_max_weights": (
                None
                if constraints.symbol_max_weights is None
                else dict(constraints.symbol_max_weights)
            ),
            "average_daily_dollar_volume": (
                None
                if constraints.average_daily_dollar_volume is None
                else dict(constraints.average_daily_dollar_volume)
            ),
            "portfolio_equity": constraints.portfolio_equity,
            "participation_rate": constraints.participation_rate,
            "sector_exposures": (
                None
                if constraints.sector_exposures is None
                else {
                    symbol: dict(sectors)
                    for symbol, sectors in constraints.sector_exposures.items()
                }
            ),
            "max_sector_exposure": constraints.max_sector_exposure,
        },
    )
    return inputs.model_dump(mode="json")


def _validated_supervised_optimizer_details(
    snapshot: SupervisedPaperTargetSnapshot,
    supervised: SupervisedPaperSession,
) -> tuple[dict[str, Any] | None, SupervisedPaperTargetOptimizerInputsOut | None]:
    diagnostics_data = snapshot.optimizer_diagnostics
    inputs_data = snapshot.optimizer_inputs
    if (
        (snapshot.strategy_id, snapshot.strategy_version, snapshot.strategy_name)
        != (supervised.strategy_id, supervised.strategy_version, supervised.strategy_name)
    ):
        raise ValueError("target strategy identity does not match session")
    if diagnostics_data is None and inputs_data is None:
        return None, None
    if not isinstance(diagnostics_data, dict) or not isinstance(inputs_data, dict):
        raise ValueError("optimizer details are incomplete")
    diagnostics = OptimizerDiagnostics(**diagnostics_data)
    inputs = SupervisedPaperTargetOptimizerInputsOut.model_validate(inputs_data)
    if inputs.signal_session != snapshot.signal_session.isoformat():
        raise ValueError("optimizer signal session does not match target")
    strategy_config = _validated_strategy_config(supervised.strategy_config)
    input_constraints = inputs.constraints
    if (
        strategy_config["allocation_method"] != inputs.method
        or strategy_config["risk_aversion"] != inputs.risk_aversion
        or strategy_config["max_weight"] != inputs.max_weight
        or strategy_config["turnover_penalty"] != input_constraints.turnover_penalty
        or strategy_config["min_cash_weight"] != input_constraints.min_cash_weight
        or strategy_config.get("max_sector_exposure")
        != input_constraints.max_sector_exposure
    ):
        raise ValueError("optimizer settings do not match saved strategy configuration")
    symbols = tuple(input_constraints.current_weights)
    configured_caps = strategy_config.get("symbol_max_weights")
    expected_caps = (
        None
        if configured_caps is None
        else {symbol: configured_caps[symbol] for symbol in symbols if symbol in configured_caps}
    )
    if input_constraints.symbol_max_weights != expected_caps:
        raise ValueError("optimizer symbol caps do not match saved strategy configuration")
    expected_sector_exposures = None
    if strategy_config.get("max_sector_exposure") is not None:
        configured_sectors = strategy_config.get("sector_exposures_by_session", {}).get(
            inputs.signal_session
        )
        if not isinstance(configured_sectors, dict) or not set(symbols) <= set(configured_sectors):
            raise ValueError(
                "saved strategy sector classifications do not cover optimizer universe"
            )
        expected_sector_exposures = {
            symbol: configured_sectors[symbol] for symbol in symbols
        }
    if input_constraints.sector_exposures != expected_sector_exposures:
        raise ValueError("optimizer sector classifications do not match saved strategy config")
    constraints = PortfolioConstraints(
        signal_session=date.fromisoformat(inputs.signal_session),
        current_weights=input_constraints.current_weights,
        turnover_penalty=input_constraints.turnover_penalty,
        transaction_cost_model=TransactionCostModel(
            input_constraints.transaction_cost_model.commission_bps,
            input_constraints.transaction_cost_model.slippage_bps,
        ),
        min_cash_weight=input_constraints.min_cash_weight,
        symbol_max_weights=input_constraints.symbol_max_weights,
        average_daily_dollar_volume=input_constraints.average_daily_dollar_volume,
        portfolio_equity=input_constraints.portfolio_equity,
        participation_rate=input_constraints.participation_rate,
        sector_exposures=input_constraints.sector_exposures,
        max_sector_exposure=input_constraints.max_sector_exposure,
    )
    symbols = tuple(constraints.current_weights)
    if not symbols or dict(constraints.current_weights) != input_constraints.current_weights:
        raise ValueError("optimizer current weights do not define a normalized universe")
    if fsum(constraints.current_weights.values()) > 1 + 1e-9:
        raise ValueError("optimizer current weights exceed the unlevered budget")
    if constraints.average_daily_dollar_volume is not None and tuple(
        constraints.average_daily_dollar_volume
    ) != symbols:
        raise ValueError("optimizer ADV does not cover the saved symbol universe")
    if constraints.average_daily_dollar_volume is not None and dict(
        constraints.average_daily_dollar_volume
    ) != input_constraints.average_daily_dollar_volume:
        raise ValueError("optimizer ADV symbols are not normalized")
    if constraints.sector_exposures is not None and tuple(
        constraints.sector_exposures
    ) != symbols:
        raise ValueError("optimizer sector classifications do not cover the saved universe")
    if constraints.sector_exposures is not None and {
        symbol: dict(sectors) for symbol, sectors in constraints.sector_exposures.items()
    } != input_constraints.sector_exposures:
        raise ValueError("optimizer sector symbols are not normalized")
    if constraints.symbol_max_weights is not None:
        if dict(constraints.symbol_max_weights) != input_constraints.symbol_max_weights:
            raise ValueError("optimizer symbol caps are not normalized")
        if set(constraints.symbol_max_weights) - set(symbols):
            raise ValueError("optimizer symbol caps include an unknown symbol")
    if inputs.max_weight > 0.20 and (
        constraints.symbol_max_weights is None
        or set(constraints.symbol_max_weights) != set(symbols)
    ):
        raise ValueError("optimizer caps do not cover the universe above the 20% limit")

    if snapshot.weights is None or snapshot.cash_weight is None:
        raise ValueError("optimizer details require saved target weights")
    target_weights, target_cash_weight = _validated_paper_target(
        snapshot.weights, snapshot.cash_weight
    )
    if tuple(target_weights) != symbols:
        raise ValueError("optimizer target does not cover the saved symbol universe")
    position_caps = constraints.symbol_max_weights or {}
    for symbol in symbols:
        if target_weights[symbol] > position_caps.get(symbol, inputs.max_weight) + 1e-12:
            raise ValueError("optimizer target exceeds a position cap")
    if fsum(target_weights.values()) > 1 - constraints.min_cash_weight + 1e-12:
        raise ValueError("optimizer target violates the cash reserve")
    if constraints.average_daily_dollar_volume is not None:
        max_delta = {
            symbol: min(
                1.0,
                constraints.average_daily_dollar_volume[symbol]
                / constraints.portfolio_equity
                * constraints.participation_rate,
            )
            if constraints.participation_rate
            else 0.0
            for symbol in symbols
        }
        if any(
            abs(target_weights[symbol] - constraints.current_weights[symbol])
            > max_delta[symbol] + 1e-12
            for symbol in symbols
        ):
            raise ValueError("optimizer target violates a liquidity limit")
    if constraints.sector_exposures is not None:
        target_sector_exposure = _aggregate_sector_exposure(
            target_weights, constraints.sector_exposures
        ) or {}
        if any(
            exposure > constraints.max_sector_exposure + 1e-12
            for exposure in target_sector_exposure.values()
        ):
            raise ValueError("optimizer target violates a sector limit")

    turnover = diagnostics.turnover_fraction
    estimated_cost = diagnostics.estimated_cost_fraction
    if turnover is None or estimated_cost is None:
        raise ValueError("optimizer turnover and modeled cost are required")
    expected_turnover = fsum(
        abs(target_weights[symbol] - constraints.current_weights[symbol])
        for symbol in symbols
    )
    cost_rate = (
        constraints.transaction_cost_model.commission_bps / 10_000
        + constraints.transaction_cost_model.slippage_bps / 10_000
    )
    expected_cost = expected_turnover * cost_rate
    if not isclose(turnover, expected_turnover, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("optimizer turnover does not match saved target weights")
    if not isclose(estimated_cost, expected_cost, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("optimizer modeled cost does not match saved assumptions")

    if diagnostics.sector_classifications != constraints.sector_exposures:
        raise ValueError("optimizer classifications do not match effective inputs")
    expected_actual_exposure = _aggregate_sector_exposure(
        constraints.current_weights, constraints.sector_exposures
    )
    expected_target_exposure = _aggregate_sector_exposure(
        target_weights, constraints.sector_exposures
    )
    for actual, expected in (
        (diagnostics.actual_sector_exposure, expected_actual_exposure),
        (diagnostics.target_sector_exposure, expected_target_exposure),
    ):
        if (actual is None) != (expected is None):
            raise ValueError("optimizer exposures do not match saved classifications")
        if actual is not None and expected is not None and (
            actual.keys() != expected.keys()
            or any(
                not isclose(actual[sector], expected[sector], rel_tol=1e-9, abs_tol=1e-12)
                for sector in expected
            )
        ):
            raise ValueError("optimizer exposures do not match saved weights")
    return _optimizer_diagnostics_data(diagnostics), inputs


def _finish_pending_target_snapshot(
    session: Session,
    session_id: str,
    signal_session: date,
    *,
    status: Literal["blocked", "failed"],
    error: str,
):
    snapshot = _latest_supervised_target_snapshot(session, session_id, signal_session)
    if snapshot is not None and snapshot.status in ("queued", "calculated"):
        supervised = session.get(SupervisedPaperSession, session_id)
        if supervised is not None:
            snapshot.durable_order_intent_ids = _persisted_supervised_intent_ids(
                session, supervised.account_id, snapshot.planned_order_requests
            )
        snapshot.status = status
        snapshot.error = error[:500]
        snapshot.updated_at = datetime.now(timezone.utc)


def _build_supervised_session_orders(
    session: Session,
    supervised: SupervisedPaperSession,
    signal_session: date,
    settings: Settings,
) -> tuple[
    list[MarketOrderRequest],
    RebalanceEvent,
    dict[str, Any],
    dict[str, Any] | None,
]:
    if not is_xnys_session(signal_session):
        raise ValueError("signal_session_not_xnys")
    if signal_session > _paper_session_cutoff():
        raise ValueError("future_signal_session")
    if weekly_rebalance_sessions(signal_session, signal_session) != (signal_session,):
        raise ValueError("signal_session_not_weekly_rebalance")
    account = session.get(SimulatedAccount, supervised.account_id)
    if account is None:
        raise ValueError("account_not_found")
    existing_orders = _paper_orders(session, supervised.account_id)
    for row in existing_orders:
        if row.snapshot is None:
            raise ValueError("paper_order_outcome_unresolved")
        order = _paper_snapshot(row)
        if order.status in ("accepted", "partially_filled"):
            raise ValueError("pending_orders_exist")
        if order.signal_session > signal_session:
            raise ValueError("backdated_order")

    config = _validated_strategy_config(supervised.strategy_config)
    prior_session = previous_xnys_session(signal_session)
    warmup_sessions = xnys_sessions(
        prior_session - timedelta(days=365), signal_session - timedelta(days=1)
    )[-200:]
    if not warmup_sessions:
        raise ValueError("feature_history_unavailable")
    feature_sessions = (*warmup_sessions, signal_session)
    membership = _strategy_membership_by_session(
        config, feature_sessions, "missing_eligibility_session"
    )
    symbols = {symbol for values in membership.values() for symbol in values} | {"SPY"}
    filled_orders = [
        _paper_snapshot(row)
        for row in existing_orders
        if _paper_snapshot(row).filled_quantity
    ]
    ledger_symbols = {order.symbol for order in filled_orders}
    needs_covariance = config["allocation_method"] == "mean_variance"
    history_start = (
        date(max(1900, signal_session.year - 7), 1, 1)
        if needs_covariance
        else min(feature_sessions)
    )
    bars = []
    availability_observations = ()
    ledger_market_bars_by_symbol = None
    ledger_observations = []
    cutoff = _signal_cutoff_datetime(signal_session, config["signal_cutoff_time"])
    with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
        bars, data_availability, availability_observations = _select_signal_history(
            store,
            symbols,
            history_start,
            signal_session,
            signal_session,
            config["availability_policy"],
            config["signal_cutoff_time"],
        )
        if config["availability_policy"] == "observed_receipt" and filled_orders:
            ledger_start = min(order.signal_session for order in filled_orders)
            ledger_market_bars_by_symbol = {}
            for symbol in sorted(ledger_symbols):
                observations = store.get_daily_observations_as_of(
                    symbol, ledger_start, signal_session, cutoff
                )
                if not observations:
                    raise ValueError("paper ledger receipt history is missing at signal cutoff")
                ledger_observations.extend(observations)
                ledger_market_bars_by_symbol[symbol] = tuple(
                    item["bar"] for item in observations
                )
    all_input_bars = (*bars, *(
        bar
        for history in (ledger_market_bars_by_symbol or {}).values()
        for bar in history
    ))
    if any(
        not _stored_bar_allows_v2_scopes(
            bar,
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "local_visualization_allowed",
        )
        for bar in all_input_bars
    ):
        raise ValueError("paper input market data rights are not affirmative")
    if ledger_observations:
        data_availability = _signal_data_availability(
            tuple(all_input_bars),
            signal_session,
            config["signal_cutoff_time"],
            observations=tuple((*availability_observations, *ledger_observations)),
        )
    elif config["availability_policy"] == "observed_receipt":
        data_availability = _signal_data_availability(
            bars,
            signal_session,
            config["signal_cutoff_time"],
            observations=availability_observations,
        )
    model_parameters = {}
    if supervised.model_registration is not None:
        _, model_manifest = ModelBundleStore(settings.models_dir).load(
            supervised.model_registration["artifact_id"]
        )
        model_dataset_manifest = _load_model_dataset_manifest(
            session, model_manifest["training_job"]
        )
        _require_model_dataset_scopes(
            model_dataset_manifest,
            "personal_research_allowed",
            "derived_artifacts_allowed",
            "local_visualization_allowed",
        )
        training_job = model_manifest["training_job"]
        dataset = training_job["dataset"]
        model_parameters = {
            "prediction_model": "registered",
            "model_artifact_id": supervised.model_registration["artifact_id"],
            "model_target": supervised.model_registration["target"],
            "model_type": supervised.model_registration["model_type"],
            "model_bundle_version": supervised.model_registration["bundle_version"],
            "model_feature_columns": supervised.model_registration["feature_columns"],
            "model_registry_version": supervised.model_registration["registry_version"],
            "model_provenance_verified": False,
            "benchmark_forecast_model": "momentum_baseline",
            "model_dataset_provider": dataset["provider"],
            "model_dataset_manifest_sha256": dataset["manifest_sha256"],
            "model_dataset_manifest": model_dataset_manifest,
            "model_dataset_license_review": (
                model_dataset_manifest.get("license_review")
                if model_dataset_manifest is not None
                else None
            ),
        }
    feature_start = min(feature_sessions)
    feature_bars = tuple(
        bar for bar in bars if feature_start <= bar.session <= signal_session
    )
    features = build_point_in_time_features(feature_bars, membership)
    signal_features = features.filter(pl.col("session") == signal_session)
    benchmark_predictions = momentum_baseline_predictions(features).filter(
        pl.col("session") == signal_session
    )
    predictions = benchmark_predictions
    if supervised.model_registration is not None:
        registration = supervised.model_registration
        if registration.get("artifact_id") != config.get("model_artifact_id"):
            raise ValueError("model_snapshot_mismatch")
        model, manifest = ModelBundleStore(settings.models_dir).load(registration["artifact_id"])
        if (
            registration.get("target") != "absolute_five_session_open_to_open_return"
            or registration.get("model_type") != manifest.get("model_type")
            or registration.get("bundle_version") != manifest.get("model_version")
            or registration.get("feature_columns") != list(FEATURE_COLUMNS)
            or registration.get("validation_mse") != manifest.get("validation_mse")
            or registration.get("provenance_verified") is not False
            or manifest.get("target") != "absolute_five_session_open_to_open_return"
            or manifest.get("feature_columns") != list(FEATURE_COLUMNS)
        ):
            raise ValueError("model_snapshot_invalid")
        holdout_start = date.fromisoformat(manifest["training_job"]["dataset"]["holdout_start"])
        if signal_session < holdout_start:
            raise ValueError("signal_session_before_model_holdout")
        model_predictions = infer_five_session_return_series(model, signal_features)
        predictions = model_predictions.join(
            benchmark_predictions.select(
                "session", "symbol", "expected_benchmark_return_5d"
            ),
            on=["session", "symbol"],
            how="left",
        ).with_columns(
            (pl.col("expected_absolute_return_5d") - pl.col("expected_benchmark_return_5d")).alias(
                "expected_excess_return_5d"
            )
        )
    eligible_symbols = set(membership[signal_session])
    predicted_symbols = set(predictions.select("symbol").to_series().to_list())
    if not eligible_symbols <= predicted_symbols:
        raise ValueError("signal_forecasts_incomplete")
    events = build_rebalance_events(
        predictions,
        signal_session,
        signal_session,
        config["threshold"],
        config["max_weight"],
    )
    if len(events) != 1:
        raise ValueError("signal_session_not_weekly_rebalance")
    event = events[0]
    ledger_bars: dict[tuple[str, date], Any] = {}
    view, _, _ = _paper_account_view(
        account,
        existing_orders,
        through=signal_session,
        used_bars=ledger_bars,
        market_bars_by_symbol=ledger_market_bars_by_symbol,
    )
    equity = view["equity_usd"]
    if not isfinite(equity) or equity <= 0:
        raise ValueError("invalid_account_equity")
    current_positions = {
        position["symbol"]: position["quantity"] for position in view["positions"]
    }
    if config["allocation_method"] == "mean_variance":
        forecasts = {
            row["symbol"]: SymbolSignal(
                row["symbol"],
                row["expected_absolute_return_5d"],
                row["expected_benchmark_return_5d"],
                row["expected_excess_return_5d"],
            )
            for row in predictions.iter_rows(named=True)
        }
        if set(current_positions) - set(forecasts):
            raise ValueError("held_positions_lack_point_in_time_forecasts")
        selected = {
            symbol: signal
            for symbol, signal in forecasts.items()
            if signal.expected_absolute_return_5d > config["threshold"]
            or symbol in current_positions
        }
        if not selected:
            event = RebalanceEvent(signal_session, next_xnys_session(signal_session), (), {}, 1.0)
            optimizer_inputs = None
        else:
            expected = ExpectedReturns(
                signal_session,
                {symbol: signal.expected_absolute_return_5d for symbol, signal in selected.items()},
            )
            covariance, _ = estimate_5d_covariance_with_inputs(bars, expected)
            sector_exposures = config.get("sector_exposures_by_session", {}).get(
                signal_session.isoformat()
            )
            if config.get("max_sector_exposure") is not None:
                if not isinstance(sector_exposures, dict) or not set(expected.values) <= set(
                    sector_exposures
                ):
                    raise ValueError("point_in_time_sector_exposures_incomplete")
                sector_exposures = {
                    symbol: sector_exposures[symbol] for symbol in expected.values
                }
            raw_caps = config.get("symbol_max_weights")
            symbol_max_weights = (
                None
                if raw_caps is None
                else {symbol: raw_caps[symbol] for symbol in expected.values if symbol in raw_caps}
            )
            if config["max_weight"] > MAX_SYMBOL_WEIGHT and set(symbol_max_weights or {}) != set(
                expected.values
            ):
                raise ValueError("complete_optimizer_symbol_caps_required")
            feature_symbols = tuple(expected.values)
            constraints = PortfolioConstraints(
                signal_session=signal_session,
                current_weights={
                    symbol: current_positions.get(symbol, 0.0)
                    * next(
                        bar.close
                        for bar in feature_bars
                        if bar.symbol == symbol and bar.session == signal_session
                    )
                    / equity
                    for symbol in feature_symbols
                },
                turnover_penalty=config["turnover_penalty"],
                transaction_cost_model=TransactionCostModel(0, 0),
                min_cash_weight=config["min_cash_weight"],
                symbol_max_weights=symbol_max_weights,
                average_daily_dollar_volume=average_daily_dollar_volume(
                    feature_bars, feature_symbols, signal_session
                ),
                portfolio_equity=equity,
                participation_rate=0.01,
                sector_exposures=sector_exposures,
                max_sector_exposure=config.get("max_sector_exposure"),
            )
            targets = optimize_portfolio(
                expected,
                covariance,
                risk_aversion=config["risk_aversion"],
                max_weight=config["max_weight"],
                constraints=constraints,
            )
            event = RebalanceEvent(
                signal_session,
                next_xnys_session(signal_session),
                tuple(selected[symbol] for symbol in sorted(selected)),
                dict(targets.weights),
                targets.cash_weight,
                optimizer_diagnostics=OptimizerDiagnostics(
                    expected_return_5d=targets.expected_return,
                    expected_risk_5d=sqrt(max(0.0, targets.variance)),
                    turnover_fraction=targets.turnover_fraction,
                    estimated_cost_fraction=targets.estimated_cost_fraction,
                    actual_sector_exposure=targets.actual_sector_exposure,
                    target_sector_exposure=targets.target_sector_exposure,
                    sector_classifications=constraints.sector_exposures,
                ),
            )
            optimizer_inputs = _supervised_optimizer_inputs(
                expected,
                constraints,
                risk_aversion=config["risk_aversion"],
                max_weight=config["max_weight"],
            )
    else:
        optimizer_inputs = None

    _validated_paper_target(event.weights, event.cash_weight)
    target_weights = event.weights
    target_symbols = set(current_positions) | set(target_weights)
    signal_bars = {
        bar.symbol: bar for bar in feature_bars if bar.session == signal_session
    }
    for symbol in sorted(target_symbols - set(signal_bars)):
        if config["availability_policy"] == "observed_receipt":
            raise ValueError("missing_exact_signal_bar_at_cutoff")
        exact = next(
            (
                bar
                for bar in _paper_market_bars(symbol, signal_session, signal_session)
                if bar.session == signal_session
            ),
            None,
        )
        if exact is None:
            raise ValueError("missing_exact_signal_bar")
        signal_bars[symbol] = exact
    target_quantities = {}
    for symbol in target_symbols:
        bar = signal_bars[symbol]
        weight = target_weights.get(symbol, 0.0)
        target_quantities[symbol] = floor((equity * weight / bar.close) * 1_000_000) / 1_000_000
    request_rows = []
    for symbol in sorted(target_symbols):
        delta = target_quantities[symbol] - current_positions.get(symbol, 0.0)
        if abs(delta) <= 1e-8:
            continue
        side = "buy" if delta > 0 else "sell"
        quantity = floor(abs(delta) * 1_000_000) / 1_000_000
        if quantity <= 0:
            continue
        client_order_id = str(
            uuid5(
                NAMESPACE_URL,
                f"quantlab:{supervised.id}:{signal_session.isoformat()}:{symbol}:{side}",
            )
        )
        request_rows.append(
            MarketOrderRequest(
                client_order_id=client_order_id,
                symbol=symbol,
                side=side,
                quantity=quantity,
                signal_session=signal_session,
            )
        )
    lineage_bars: dict[tuple[str, date], Any] = {}
    for bar in (*bars, *signal_bars.values(), *ledger_bars.values()):
        key = (bar.symbol, bar.session)
        existing = lineage_bars.get(key)
        if existing is not None and existing != bar:
            raise ValueError("conflicting_paper_target_input_bar")
        lineage_bars[key] = bar
    all_bars = [lineage_bars[key] for key in sorted(lineage_bars)]
    if any(
        not _stored_bar_allows_v2_scopes(
            bar,
            "personal_research_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "local_visualization_allowed",
        )
        for bar in all_bars
    ):
        raise ValueError("paper input market data rights are not affirmative")
    ledger_bar_inputs = [
        _paper_target_bar_lineage_entry(bar)
        for bar in sorted(ledger_bars.values(), key=lambda item: (item.symbol, item.session))
    ]
    reviews = sorted(
        {
            bar.rights_review_json
            for bar in all_bars
            if bar.rights_review_json is not None
        }
    )
    rights_lineage = {
        "provider_labels": sorted({bar.provider for bar in all_bars}),
        "data_origins": sorted({bar.data_origin for bar in all_bars}),
        "operator_rights_attestations": [
            {"status": "unverified", "review": json.loads(review)} for review in reviews
        ],
        "parameters": model_parameters,
        "data_availability": data_availability,
        "account_ledger_bar_inputs": ledger_bar_inputs,
        "account_ledger_bar_count": len(ledger_bar_inputs),
        "account_ledger_bar_inputs_sha256": _paper_target_ledger_lineage_digest(
            ledger_bar_inputs
        ),
    }
    if _paper_target_rights_status(rights_lineage) not in {
        "affirmative",
        "synthetic_only_not_market_evidence",
    }:
        raise ValueError("paper target rights lineage is incomplete")
    return (
        sorted(request_rows, key=lambda request: (request.side != "sell", request.symbol)),
        event,
        rights_lineage,
        optimizer_inputs,
    )


def _finish_supervised_signal(
    session: Session,
    row: SupervisedPaperSession,
    *,
    status: Literal["generated", "blocked", "failed"],
    risk_outcome: Literal["passed", "blocked", "not_applicable"],
    signal_session: date,
    order_ids: list[str],
    error: str | None,
    target_snapshot_id: str,
) -> None:
    now = datetime.now(timezone.utc)
    row.pending_signal_session = None
    row.last_signal_session = signal_session
    row.last_signal_status = status
    row.last_risk_outcome = risk_outcome
    row.last_signal_order_ids = order_ids
    row.last_signal_at = now
    row.last_error = error
    row.heartbeat_at = now
    target_snapshot = session.get(SupervisedPaperTargetSnapshot, target_snapshot_id)
    if target_snapshot is not None:
        target_snapshot.status = status
        target_snapshot.durable_order_intent_ids = _persisted_supervised_intent_ids(
            session, row.account_id, target_snapshot.planned_order_requests
        )
        target_snapshot.error = error
        target_snapshot.updated_at = now


def _process_supervised_signal(
    session: Session, row: SupervisedPaperSession, signal_session: date, settings: Settings
) -> None:
    order_ids: list[str] = []
    target_snapshot = _latest_supervised_target_snapshot(session, row.id, signal_session)
    if target_snapshot is None or target_snapshot.status not in ("queued", "calculated"):
        target_snapshot = _new_supervised_target_snapshot(row, signal_session)
        session.add(target_snapshot)
        session.commit()
    target_snapshot_id = target_snapshot.id
    try:
        if session.get(BrokerEmergencyStop, (ExecutionMode.LOCAL_SIMULATED.value, row.account_id)):
            raise _SupervisedSignalBlocked("emergency_stop_active")
        requests, event, rights_lineage, optimizer_inputs = _build_supervised_session_orders(
            session, row, signal_session, settings
        )
        optimizer_diagnostics = _optimizer_diagnostics_data(event.optimizer_diagnostics)
        if (optimizer_diagnostics is None) != (optimizer_inputs is None):
            raise ValueError("supervised optimizer details are incomplete")
        weights, cash_weight = _validated_paper_target(event.weights, event.cash_weight)
        target_snapshot = session.get(SupervisedPaperTargetSnapshot, target_snapshot_id)
        target_snapshot.weights = weights
        target_snapshot.cash_weight = cash_weight
        target_snapshot.rights_lineage = rights_lineage
        target_snapshot.optimizer_diagnostics = optimizer_diagnostics
        target_snapshot.optimizer_inputs = optimizer_inputs
        target_snapshot.planned_order_ids = [request.client_order_id for request in requests]
        target_snapshot.planned_order_requests = [
            request.model_dump(mode="json") for request in requests
        ]
        target_snapshot.status = "calculated"
        target_snapshot.updated_at = datetime.now(timezone.utc)
        session.commit()
        if not requests:
            _finish_supervised_signal(
                session,
                row,
                status="generated",
                risk_outcome="not_applicable",
                signal_session=signal_session,
                order_ids=[],
                error=None,
                target_snapshot_id=target_snapshot_id,
            )
            session.commit()
            return
        additional_symbols = {request.symbol for request in requests}
        base_context, rejection = _local_paper_risk_context(
            session,
            row.account_id,
            requests[0],
            session_max_symbol_weight=float(
                row.risk_limits["local_paper_max_symbol_weight"]
            ),
            additional_symbols=additional_symbols,
        )
        if rejection or base_context is None:
            raise _SupervisedSignalBlocked(rejection or "signal_data_unavailable")
        pending = list(base_context.pending_orders)
        for request in requests:
            context = replace(base_context, pending_orders=tuple(pending))
            reason = evaluate_pretrade_risk(
                context=context,
                mode=ExecutionMode.LOCAL_SIMULATED.value,
                account_id=row.account_id,
                signal_session=request.signal_session,
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
            )
            if reason is not None:
                raise _SupervisedSignalBlocked(reason)
            pending.append(PendingOrder(request.symbol, request.side, request.quantity))
        row.last_risk_outcome = "passed"
        broker = _PaperBrokerFacade(row.account_id, session)
        for request in requests:
            context, rejection = _local_paper_risk_context(
                session,
                row.account_id,
                request,
                session_max_symbol_weight=float(
                    row.risk_limits["local_paper_max_symbol_weight"]
                ),
                additional_symbols=additional_symbols,
            )
            if rejection or context is None:
                raise _SupervisedSignalBlocked(rejection or "signal_data_unavailable")
            snapshot = submit_idempotent_order(
                session, broker, row.account_id, request, risk_context=context
            )
            target_snapshot = session.get(SupervisedPaperTargetSnapshot, target_snapshot_id)
            target_snapshot.durable_order_intent_ids = _persisted_supervised_intent_ids(
                session, row.account_id, target_snapshot.planned_order_requests
            )
            target_snapshot.updated_at = datetime.now(timezone.utc)
            if snapshot.status == "rejected":
                session.commit()
                raise _SupervisedSignalBlocked(snapshot.rejection_reason or "order_rejected")
            order_ids.append(snapshot.client_order_id)
            row.last_signal_order_ids = list(order_ids)
            session.commit()
        _process_local_paper_orders(row.account_id, session, set(order_ids))
        _paper_detail(row.account_id, session)
        _finish_supervised_signal(
            session,
            row,
            status="generated",
            risk_outcome="passed",
            signal_session=signal_session,
            order_ids=order_ids,
            error=None,
            target_snapshot_id=target_snapshot_id,
        )
        session.commit()
    except _SupervisedSignalBlocked as error:
        _finish_supervised_signal(
            session,
            row,
            status="blocked",
            risk_outcome="blocked",
            signal_session=signal_session,
            order_ids=order_ids,
            error=str(error)[:500],
            target_snapshot_id=target_snapshot_id,
        )
        session.commit()
    except (OSError, ValueError, TypeError, KeyError, HTTPException):
        _finish_supervised_signal(
            session,
            row,
            status="blocked",
            risk_outcome=("passed" if order_ids else "not_applicable"),
            signal_session=signal_session,
            order_ids=order_ids,
            error="signal_data_unavailable" if not order_ids else "paper_order_processing_failed",
            target_snapshot_id=target_snapshot_id,
        )
        session.commit()
    except Exception:
        session.rollback()
        row = session.get(SupervisedPaperSession, row.id)
        if row is None:
            return
        _finish_supervised_signal(
            session,
            row,
            status="failed",
            risk_outcome=("passed" if order_ids else "not_applicable"),
            signal_session=signal_session,
            order_ids=order_ids,
            error="signal_generation_failed",
            target_snapshot_id=target_snapshot_id,
        )
        session.commit()


def _supervised_paper_session_worker(stop: Event) -> None:
    settings = Settings.from_env()
    engine = _ensure_database(settings)
    process_id = os.getpid()
    while not stop.wait(1.0):
        try:
            with _order_submission_lock, Session(engine) as session:
                rows = list(
                    session.scalars(
                        select(SupervisedPaperSession).where(
                            SupervisedPaperSession.status == "active",
                            SupervisedPaperSession.process_id == process_id,
                        )
                    )
                )
                now = datetime.now(timezone.utc)
                for row in rows:
                    row.heartbeat_at = now
                    row.connection_state = "connected"
                session.commit()
                queued = next((row for row in rows if row.pending_signal_session is not None), None)
                if queued is not None:
                    _process_supervised_signal(
                        session, queued, queued.pending_signal_session, settings
                    )
        except Exception as error:
            logger.warning(
                "Supervised paper session worker failed with %s", type(error).__name__
            )


@app.get(
    "/api/paper-trading/sessions",
    response_model=list[SupervisedPaperSessionOut],
)
@_paper_serialized
def list_supervised_paper_sessions(
    account_id: str = Query(min_length=1, max_length=36),
    session: Session = Depends(get_session),
):
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    if _supervised_paper_worker_died_during_lifespan():
        _interrupt_supervised_sessions(
            session,
            datetime.now(timezone.utc),
            process_id=os.getpid(),
            pending_error=(
                "worker stopped unexpectedly; inspect account orders before retrying"
            ),
        )
        session.commit()
    rows = session.scalars(
        select(SupervisedPaperSession)
        .where(SupervisedPaperSession.account_id == account_id)
        .order_by(SupervisedPaperSession.started_at.desc())
    )
    return [_supervised_session_payload(row) for row in rows]


@app.post(
    "/api/paper-trading/sessions",
    response_model=SupervisedPaperSessionOut,
    status_code=201,
)
@_paper_serialized
def start_supervised_paper_session(
    payload: SupervisedPaperSessionCreate, session: Session = Depends(get_session)
):
    account = session.get(SimulatedAccount, payload.account_id)
    if account is None:
        raise HTTPException(404, "account not found")
    if not _supervised_paper_worker_available():
        raise HTTPException(503, "supervised_session_worker_unavailable")
    if session.get(BrokerEmergencyStop, (ExecutionMode.LOCAL_SIMULATED.value, account.id)):
        raise HTTPException(409, "emergency_stop_active")
    if _local_paper_max_symbol_weight(session) is None:
        raise HTTPException(503, "local_risk_settings_unavailable")
    active = session.scalar(
        select(SupervisedPaperSession.id).where(
            SupervisedPaperSession.account_id == account.id,
            SupervisedPaperSession.status == "active",
        )
    )
    if active is not None:
        raise HTTPException(409, "active_supervised_session_exists")
    strategy = session.get(Strategy, payload.strategy_id)
    if strategy is None or strategy.archived:
        raise HTTPException(404, "strategy not found")
    version = session.scalar(
        select(StrategyVersion)
        .where(StrategyVersion.strategy_id == strategy.id)
        .order_by(StrategyVersion.version.desc())
        .limit(1)
    )
    if version is None:
        raise HTTPException(404, "strategy version not found")
    try:
        strategy_config = _validated_strategy_config(version.config)
        model_registration = _supervised_model_snapshot(
            session, strategy_config, Settings.from_env()
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(422, "strategy configuration or selected model is invalid") from None
    now = datetime.now(timezone.utc)
    row = SupervisedPaperSession(
        id=str(uuid4()),
        account_id=account.id,
        strategy_id=strategy.id,
        strategy_version=version.version,
        strategy_name=strategy.name,
        strategy_config=strategy_config,
        model_registration=model_registration,
        mode=ExecutionMode.LOCAL_SIMULATED.value,
        data_source="replayed_bars",
        status="active",
        process_id=os.getpid(),
        heartbeat_at=now,
        connection_state="connected",
        risk_limits={
            "local_paper_max_symbol_weight": _local_paper_max_symbol_weight(session)
        },
        last_reconciliation_at=None,
        pending_signal_session=None,
        last_signal_session=None,
        last_signal_status="idle",
        last_signal_order_ids=[],
        last_signal_at=None,
        last_risk_outcome="not_run",
        last_error=None,
        started_at=now,
        stopped_at=None,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _supervised_session_payload(row)


@app.post(
    "/api/paper-trading/sessions/{session_id}/signals",
    response_model=SupervisedPaperSessionOut,
    status_code=202,
)
@_paper_serialized
def queue_supervised_paper_signal(
    session_id: str,
    payload: SupervisedPaperSignalCreate,
    session: Session = Depends(get_session),
):
    row = session.get(SupervisedPaperSession, session_id)
    if row is None:
        raise HTTPException(404, "supervised session not found")
    if row.status != "active" or row.process_id != os.getpid():
        raise HTTPException(409, "supervised session is not active in this process")
    if _supervised_session_connection_state(row) == "disconnected":
        raise HTTPException(409, "supervised session worker is disconnected")
    signal_session = payload.signal_session
    if not is_xnys_session(signal_session) or signal_session > _paper_session_cutoff():
        raise HTTPException(422, "signal_session must be a completed XNYS session")
    if weekly_rebalance_sessions(signal_session, signal_session) != (signal_session,):
        raise HTTPException(422, "signal_session must be a weekly rebalance session")
    if row.pending_signal_session is not None:
        raise HTTPException(409, "signal_already_queued")
    if row.last_signal_session == signal_session and row.last_signal_status in (
        "generated",
        "failed",
    ):
        raise HTTPException(409, "signal_session_already_processed")
    row.pending_signal_session = signal_session
    row.last_signal_session = signal_session
    row.last_signal_status = "queued"
    row.last_signal_order_ids = []
    row.last_risk_outcome = "not_run"
    row.last_error = None
    now = datetime.now(timezone.utc)
    row.heartbeat_at = now
    session.add(_new_supervised_target_snapshot(row, signal_session))
    session.commit()
    session.refresh(row)
    return _supervised_session_payload(row)


@app.post(
    "/api/paper-trading/sessions/{session_id}/stop",
    response_model=SupervisedPaperSessionOut,
)
@_paper_serialized
def stop_supervised_paper_session(
    session_id: str, session: Session = Depends(get_session)
):
    row = session.get(SupervisedPaperSession, session_id)
    if row is None:
        raise HTTPException(404, "supervised session not found")
    if row.status == "active":
        now = datetime.now(timezone.utc)
        if row.pending_signal_session is not None:
            _finish_pending_target_snapshot(
                session,
                row.id,
                row.pending_signal_session,
                status="blocked",
                error="signal canceled because session stopped",
            )
            row.pending_signal_session = None
            row.last_signal_status = "blocked"
            row.last_risk_outcome = "not_applicable"
            row.last_error = "signal canceled because session stopped"
            row.last_signal_at = now
        row.status = "stopped"
        row.process_id = None
        row.heartbeat_at = now
        row.connection_state = "disconnected"
        row.stopped_at = now
        session.commit()
        session.refresh(row)
    return _supervised_session_payload(row)


@app.delete("/api/paper-trading/accounts/{account_id}/emergency-stop")
def paper_clear_stop(account_id: str, session: Session = Depends(get_session)):
    if session.get(SimulatedAccount, account_id) is None:
        raise HTTPException(404, "account not found")
    try:
        clear_emergency_stop(session, _PaperBrokerFacade(account_id, session), account_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    return {"emergency_stop": False}


@app.get("/api/universes/default")
def get_default_etf_universe():
    return default_etf_universe_snapshot()


@app.get("/api/universes/default/eligibility")
def get_default_etf_eligibility(as_of: date = Query(...)):
    if not is_xnys_session(as_of):
        raise HTTPException(status_code=422, detail="as_of must be an XNYS session")
    return {
        "universe_id": DEFAULT_ETF_UNIVERSE_ID,
        "version": DEFAULT_ETF_UNIVERSE_VERSION,
        "as_of": as_of.isoformat(),
        "eligibility_source": DEFAULT_ETF_ELIGIBILITY_SOURCE,
        "symbols": default_etf_symbols_for_session(as_of),
    }


@app.get("/api/strategies", response_model=list[StrategyOut])
def list_strategies(session: Session = Depends(get_session)):
    strategies = session.scalars(
        select(Strategy).where(Strategy.archived.is_(False)).order_by(Strategy.id)
    ).all()
    if not strategies:
        return []
    versions = dict(
        session.execute(
            select(StrategyVersion.strategy_id, func.max(StrategyVersion.version))
            .where(StrategyVersion.strategy_id.in_([strategy.id for strategy in strategies]))
            .group_by(StrategyVersion.strategy_id)
        ).all()
    )
    return [_strategy_payload(strategy, versions.get(strategy.id, 0)) for strategy in strategies]


@app.get("/api/strategies/{strategy_id}", response_model=StrategyOut)
def get_strategy(strategy_id: int, session: Session = Depends(get_session)):
    strategy = session.get(Strategy, strategy_id)
    if strategy is None or strategy.archived:
        raise HTTPException(status_code=404, detail="strategy not found")
    return _strategy_payload(strategy, _current_strategy_version(session, strategy.id))


@app.post("/api/strategies", response_model=StrategyOut, status_code=201)
def create_strategy(payload: StrategyCreate, session: Session = Depends(get_session)):
    strategy = Strategy(
        name=payload.name.strip(), description=payload.description, config=payload.config
    )
    if not strategy.name:
        raise HTTPException(status_code=422, detail="name must not be blank")
    strategy.versions.append(StrategyVersion(version=1, config=payload.config))
    session.add(strategy)
    session.commit()
    session.refresh(strategy)
    return _strategy_payload(strategy, 1)


@app.patch("/api/strategies/{strategy_id}", response_model=StrategyOut)
def update_strategy(
    strategy_id: int, payload: StrategyUpdate, session: Session = Depends(get_session)
):
    strategy = session.get(Strategy, strategy_id)
    if strategy is None or strategy.archived:
        raise HTTPException(status_code=404, detail="strategy not found")
    changes = payload.model_fields_set
    if "name" in changes:
        name = (payload.name or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name must not be blank")
        strategy.name = name
    if "description" in changes:
        strategy.description = payload.description
    if "config" in changes:
        if payload.config is None:
            raise HTTPException(status_code=422, detail="config must be an object")
        if payload.config != strategy.config:
            version = (
                session.scalar(
                    select(func.max(StrategyVersion.version)).where(
                        StrategyVersion.strategy_id == strategy.id
                    )
                )
                or 0
            )
            strategy.config = payload.config
            strategy.versions.append(StrategyVersion(version=version + 1, config=payload.config))
    session.commit()
    session.refresh(strategy)
    return _strategy_payload(strategy, _current_strategy_version(session, strategy.id))


def _archive_strategy(strategy_id: int, session: Session) -> dict[str, Any]:
    strategy = session.get(Strategy, strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    strategy.archived = True
    session.commit()
    session.refresh(strategy)
    return _strategy_payload(strategy, _current_strategy_version(session, strategy.id))


@app.post("/api/strategies/{strategy_id}/archive", response_model=StrategyOut)
def archive_strategy(strategy_id: int, session: Session = Depends(get_session)):
    return _archive_strategy(strategy_id, session)


@app.delete("/api/strategies/{strategy_id}", response_model=StrategyOut)
def delete_strategy(strategy_id: int, session: Session = Depends(get_session)):
    return _archive_strategy(strategy_id, session)


@app.post("/api/experiments", response_model=ExperimentOut, status_code=201)
def create_experiment(payload: ExperimentCreate, session: Session = Depends(get_session)):
    job_row = session.get(TrainingJobBundle, payload.training_job_sha256)
    if job_row is None:
        raise HTTPException(status_code=409, detail="register the matching training job first")
    try:
        job = load_training_job_bundle(job_row.job_json.encode("utf-8"))
        manifest_row = session.get(TrainingDatasetManifest, job_row.dataset_manifest_sha256)
        if (
            hashlib.sha256(make_training_job_bundle(job)).hexdigest() != job_row.sha256
            or job["dataset"]["manifest_sha256"] != job_row.dataset_manifest_sha256
            or manifest_row is None
            or hashlib.sha256(manifest_row.manifest_json.encode("utf-8")).hexdigest()
            != job_row.dataset_manifest_sha256
        ):
            raise ValueError("stored job hash mismatch")
        manifest = _load_dataset_manifest(
            manifest_row.manifest_json.encode("utf-8"),
            job,
            allow_synthetic=job["dataset"]["provider"].casefold() == "synthetic",
        )
    except (TypeError, ValueError):
        raise HTTPException(status_code=500, detail="stored training job is invalid") from None
    if job["dataset"]["provider"].casefold() != "synthetic" and not _has_affirmative_v2_rights(
        manifest.get("license_review"),
        "personal_research_allowed",
        "source_retention_allowed",
        "derived_artifacts_allowed",
        "cloud_processing_allowed",
    ):
        raise HTTPException(
            status_code=422,
            detail="provider experiments require affirmative v2 training rights",
        )
    if (
        payload.model != job["model"]["type"]
        or payload.target != job["target"]["name"]
        or payload.seed != job["seed"]
        or payload.train_start.isoformat() != job["split"]["train_start"]
        or payload.train_end.isoformat() != job["split"]["train_end"]
        or payload.validation_start.isoformat() != job["split"]["validation_start"]
        or payload.validation_end.isoformat() != job["split"]["validation_end"]
    ):
        raise HTTPException(
            status_code=422, detail="experiment does not match registered training job"
        )
    experiment = ExperimentRun(
        **payload.model_dump(exclude={"trials"}),
        trials=[trial.model_dump() for trial in payload.trials],
        created_at=datetime.now(timezone.utc),
    )
    session.add(experiment)
    session.commit()
    session.refresh(experiment)
    result = ExperimentOut.model_validate(experiment).model_dump()
    provider = job["dataset"]["provider"].casefold()
    rights_status = (
        "synthetic_only_not_market_evidence"
        if provider == "synthetic"
        else _rights_display_status(manifest.get("license_review"))
    )
    result["rights_status"] = rights_status
    if provider == "synthetic":
        result["data_status"] = "synthetic_only_not_market_evidence"
    elif rights_status != "affirmative":
        result["trials"] = []
        result["selected_validation_mse"] = None
    return result


@app.post(
    "/api/experiments/{experiment_id}/hyperparameter-search/import",
    response_model=ExperimentOut,
    status_code=201,
)
async def import_hyperparameter_search(
    experiment_id: int,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(
            status_code=415, detail="hyperparameter search must use application/json"
        )
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 64 * 1024:
            raise HTTPException(status_code=413, detail="hyperparameter search exceeds size limit")
        body.extend(chunk)

    def reject_duplicate_keys(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    try:
        parsed_report = json.loads(body, object_pairs_hook=reject_duplicate_keys)
        payload_type = (
            SyntheticHyperparameterSearchImport
            if isinstance(parsed_report, dict)
            and parsed_report.get("format") in {
                "quantlab-hyperparameter-search-synthetic-v1",
                "quantlab-hyperparameter-search-synthetic-v2",
            }
            else HyperparameterSearchImport
        )
        payload = payload_type.model_validate(parsed_report)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError):
        raise HTTPException(
            status_code=422, detail="invalid hyperparameter search report"
        ) from None

    source = session.get(ExperimentRun, experiment_id)
    if source is None:
        raise HTTPException(status_code=404, detail="source experiment not found")
    if source.training_job_sha256 is None:
        raise HTTPException(
            status_code=409, detail="source experiment has no registered training job"
        )
    job_row = session.get(TrainingJobBundle, source.training_job_sha256)
    if job_row is None:
        raise HTTPException(status_code=409, detail="register the matching training job first")
    manifest_row = session.get(TrainingDatasetManifest, job_row.dataset_manifest_sha256)
    if manifest_row is None:
        raise HTTPException(status_code=409, detail="register the matching dataset manifest first")
    try:
        job = load_training_job_bundle(job_row.job_json.encode("utf-8"))
        manifest_bytes = manifest_row.manifest_json.encode("utf-8")
        manifest = json.loads(manifest_bytes)
        if (
            hashlib.sha256(make_training_job_bundle(job)).hexdigest() != job_row.sha256
            or job["dataset"]["manifest_sha256"] != job_row.dataset_manifest_sha256
            or hashlib.sha256(manifest_bytes).hexdigest() != job_row.dataset_manifest_sha256
        ):
            raise ValueError("stored training job or manifest hash mismatch")
        manifest = _load_dataset_manifest(
            manifest_bytes,
            {
                "dataset": {
                    "manifest_sha256": job_row.dataset_manifest_sha256,
                    "provider": job["dataset"]["provider"],
                    "market_data": job["dataset"].get("market_data"),
                }
            },
            allow_synthetic=job["dataset"]["provider"].casefold() == "synthetic",
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        raise HTTPException(
            status_code=500, detail="stored training job or manifest is invalid"
        ) from None

    try:
        _validate_report_availability(
            payload.feature_availability,
            payload.eligibility_availability,
            manifest,
            job,
            set(job.get("output_schema", {}).get("required", [])),
            label="hyperparameter search",
        )
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=422,
            detail="hyperparameter search availability does not match its manifest and job policy",
        ) from None

    is_synthetic = isinstance(payload, SyntheticHyperparameterSearchImport)
    shared_mismatch = (
        source.status != "completed"
        or source.failure_code is not None
        or payload.job_id != job["job_id"]
        or payload.training_job_sha256 != job_row.sha256
        or payload.seed != job["seed"]
        or payload.dataset_manifest_sha256 != job_row.dataset_manifest_sha256
        or payload.input_files_sha256 != manifest.get("files")
        or source.model != job["model"]["type"]
        or source.target != job["target"]["name"]
        or source.train_start.isoformat() != job["split"]["train_start"]
        or source.train_end.isoformat() != job["split"]["train_end"]
        or source.validation_start.isoformat() != job["split"]["validation_start"]
        or source.validation_end.isoformat() != job["split"]["validation_end"]
        or source.seed != job["seed"]
        or payload.source_revision != source.code_revision
        or payload.shared_core_version != source.shared_core_version
    )
    provider_mismatch = (
        job["dataset"]["provider"].casefold() != "synthetic"
        if is_synthetic
        else job["dataset"]["provider"].casefold() == "synthetic"
        or not _has_affirmative_v2_rights(
            payload.license_review.model_dump(mode="json"),
            "personal_research_allowed",
            "local_visualization_allowed",
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
        )
        or payload.license_review.model_dump(mode="json") != manifest.get("license_review")
    )
    if shared_mismatch or provider_mismatch:
        raise HTTPException(
            status_code=422, detail="search report does not match the registered training job"
        )

    try:
        _validate_model_settings(job["model"]["type"], payload.best_settings)
        for trial in payload.trials:
            _validate_model_settings(job["model"]["type"], trial.settings)
    except (KeyError, TypeError, ValueError):
        raise HTTPException(
            status_code=422, detail="search report contains invalid model settings"
        ) from None
    best_mse = min(trial.validation_mse for trial in payload.trials)
    if payload.best_validation_mse != best_mse or not any(
        trial.validation_mse == best_mse and trial.settings == payload.best_settings
        for trial in payload.trials
    ):
        raise HTTPException(
            status_code=422, detail="search report selection does not match its best trial"
        )

    artifact_id = None
    if source.artifact_id is not None:
        model_path = Settings.from_env().models_dir / f"{source.artifact_id}.qmodel"
        if not model_path.is_symlink() and model_path.is_file():
            try:
                models_dir = Settings.from_env().models_dir
                _, model_bundle = ModelBundleStore(models_dir).load(source.artifact_id)
                bundle_job = model_bundle["training_job"]
                bundle_job_sha256 = hashlib.sha256(
                    make_training_job_bundle(bundle_job)
                ).hexdigest()
                bundle_settings = {
                    key: value for key, value in bundle_job["model"].items() if key != "type"
                }
                if (
                    bundle_job_sha256 == job_row.sha256
                    and bundle_settings == payload.best_settings
                    and model_bundle.get("source_revision") == payload.source_revision
                    and model_bundle.get("software", {}).get("quantlab-core")
                    == payload.shared_core_version
                    and isclose(
                        model_bundle["validation_mse"],
                        payload.best_validation_mse,
                        rel_tol=1e-9,
                        abs_tol=1e-12,
                    )
                ):
                    artifact_id = source.artifact_id
            except (OSError, KeyError, TypeError, ValueError):
                pass

    trials = [trial.model_dump() for trial in payload.trials]
    with _training_result_lock:
        session.rollback()
        source = session.get(ExperimentRun, experiment_id)
        if source is None:
            raise HTTPException(status_code=404, detail="source experiment not found")
        job_row = session.get(TrainingJobBundle, source.training_job_sha256)
        if job_row is None:
            raise HTTPException(status_code=409, detail="register the matching training job first")
        for existing in session.scalars(
            select(ExperimentRun).where(ExperimentRun.training_job_sha256 == job_row.sha256)
        ):
            if (
                existing.status == "completed"
                and existing.model == source.model
                and existing.target == source.target
                and existing.train_start == source.train_start
                and existing.train_end == source.train_end
                and existing.validation_start == source.validation_start
                and existing.validation_end == source.validation_end
                and existing.seed == payload.seed
                and existing.model_settings == payload.best_settings
                and existing.trials == trials
                and existing.selected_validation_mse == best_mse
                and existing.code_revision == payload.source_revision
                and existing.shared_core_version == payload.shared_core_version
            ):
                response.status_code = 200
                result = ExperimentOut.model_validate(existing).model_dump()
                result["data_status"] = (
                    "synthetic_only_not_market_evidence" if is_synthetic else None
                )
                result["rights_status"] = (
                    "synthetic_only_not_market_evidence" if is_synthetic else "affirmative"
                )
                return result

        experiment = ExperimentRun(
            status="completed",
            model=source.model,
            target=source.target,
            train_start=source.train_start,
            train_end=source.train_end,
            validation_start=source.validation_start,
            validation_end=source.validation_end,
            seed=payload.seed,
            model_settings=payload.best_settings,
            feature_availability=(
                payload.feature_availability.model_dump(mode="json", exclude_none=True)
                if payload.feature_availability is not None else None
            ),
            eligibility_availability=(
                payload.eligibility_availability.model_dump(mode="json")
                if payload.eligibility_availability is not None else None
            ),
            trials=trials,
            selected_validation_mse=best_mse,
            code_revision=payload.source_revision,
            shared_core_version=payload.shared_core_version,
            artifact_id=artifact_id,
            training_job_sha256=job_row.sha256,
            failure_code=None,
            created_at=datetime.now(timezone.utc),
        )
        session.add(experiment)
        session.commit()
        session.refresh(experiment)
        result = ExperimentOut.model_validate(experiment).model_dump()
        result["data_status"] = "synthetic_only_not_market_evidence" if is_synthetic else None
        result["rights_status"] = (
            "synthetic_only_not_market_evidence" if is_synthetic else "affirmative"
        )
        return result


@app.post("/api/training-dataset-manifests", status_code=201)
async def register_training_dataset_manifest(
    request: Request, session: Session = Depends(get_session)
):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="dataset manifest must use application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 64 * 1024:
            raise HTTPException(status_code=413, detail="dataset manifest exceeds size limit")
        body.extend(chunk)

    def reject_duplicate_keys(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    try:
        manifest = json.loads(body, object_pairs_hook=reject_duplicate_keys)
        provider = manifest.get("provider") if isinstance(manifest, dict) else None
        if (
            not isinstance(manifest, dict)
            or not isinstance(provider, str)
            or provider.casefold() not in {"tiingo", "alpaca", "synthetic"}
        ):
            raise ValueError("manifest fields are invalid")
        canonical = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), allow_nan=False
        ) + "\n"
        canonical_bytes = canonical.encode("utf-8")
        digest = hashlib.sha256(canonical_bytes).hexdigest()
        _load_dataset_manifest(
            canonical_bytes,
            {
                "dataset": {
                    "manifest_sha256": digest,
                    "provider": provider.casefold(),
                    "market_data": manifest.get("market_data"),
                }
            },
            allow_synthetic=provider.casefold() == "synthetic",
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid training dataset manifest") from None

    row = session.get(TrainingDatasetManifest, digest)
    if row is None:
        row = TrainingDatasetManifest(
            sha256=digest, manifest_json=canonical, created_at=datetime.now(timezone.utc)
        )
        session.add(row)
        session.commit()
    elif row.manifest_json != canonical:
        raise HTTPException(status_code=409, detail="manifest hash collision")
    return {"sha256": row.sha256, "created_at": row.created_at, "verification_status": "unverified"}


@app.post("/api/training-jobs/validate")
async def validate_training_job_bundle(request: Request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="training job must use application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 64 * 1024:
            raise HTTPException(status_code=413, detail="training job exceeds size limit")
        body.extend(chunk)
    try:
        load_training_job_bundle(bytes(body))
    except (RecursionError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid training job") from None
    return {"valid": True}


@app.post("/api/training-jobs/register", status_code=201)
async def register_training_job_bundle(request: Request, session: Session = Depends(get_session)):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="training job must use application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 64 * 1024:
            raise HTTPException(status_code=413, detail="training job exceeds size limit")
        body.extend(chunk)
    try:
        job = load_training_job_bundle(bytes(body))
    except (RecursionError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid training job") from None
    with _training_result_lock:
        row = _register_training_job(session, job, require_personal_research_v2=True)
        digest, created_at = row.sha256, row.created_at
        session.commit()
    return {"sha256": digest, "created_at": created_at, "verification_status": "unverified"}


@app.post("/api/training-results/import", status_code=201)
async def import_training_result(
    request: Request, response: Response, session: Session = Depends(get_session)
):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="training result must use application/json")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 64 * 1024:
            raise HTTPException(status_code=413, detail="training result exceeds size limit")
        body.extend(chunk)

    def reject_duplicate_keys(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    try:
        payload = json.loads(body, object_pairs_hook=reject_duplicate_keys)
        result = TrainingResultImport.model_validate(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid training result") from None

    artifact_id = result.model_bundle_sha256
    model_path = Settings.from_env().models_dir / f"{artifact_id}.qmodel"
    if model_path.is_symlink() or not model_path.is_file():
        raise HTTPException(status_code=409, detail="import the matching model bundle first")
    try:
        _, bundle = ModelBundleStore(Settings.from_env().models_dir).load(artifact_id)
    except (OSError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="stored model bundle is invalid") from None

    job = bundle["training_job"]
    data_provider = job["dataset"]["provider"].casefold()
    if (
        result.job_id != job["job_id"]
        or result.model_type != job["model"]["type"]
        or json.dumps(result.settings, sort_keys=True)
        != json.dumps(job["model"], sort_keys=True)
        or result.validation_mse != bundle["validation_mse"]
        or result.dataset_manifest_sha256 != job["dataset"]["manifest_sha256"]
    ):
        raise HTTPException(status_code=422, detail="training result does not match model bundle")
    manifest_row = session.get(TrainingDatasetManifest, result.dataset_manifest_sha256)
    if manifest_row is None:
        raise HTTPException(status_code=409, detail="register the matching dataset manifest first")
    try:
        manifest = _load_dataset_manifest(
            manifest_row.manifest_json.encode("utf-8"),
            {
                "dataset": {
                    "manifest_sha256": result.dataset_manifest_sha256,
                    "provider": job["dataset"]["provider"],
                    "market_data": job["dataset"].get("market_data"),
                }
            },
            allow_synthetic=job["dataset"]["provider"].casefold() == "synthetic",
        )
    except (TypeError, ValueError):
        raise HTTPException(status_code=500, detail="stored dataset manifest is invalid") from None
    output_required = set(job.get("output_schema", {}).get("required", []))
    feature_required = "feature_availability" in output_required
    eligibility_required = "eligibility_availability" in output_required
    if feature_required or result.feature_availability is not None:
        try:
            _validate_feature_availability(result.feature_availability, manifest, job)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422,
                detail=(
                    "training result feature availability does not match manifest "
                    "and job policy"
                ),
            ) from None
    if eligibility_required or result.eligibility_availability is not None:
        try:
            _validate_eligibility_availability(result.eligibility_availability, manifest, job)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422,
                detail=(
                    "training result eligibility availability does not match manifest "
                    "and job policy"
                ),
            ) from None
    manifest_availability = manifest.get(
        "availability",
        {"status": "unknown", "basis": "legacy_manifest_without_declaration"},
    )
    result_availability = (
        result.availability.model_dump(mode="json", exclude_unset=True)
        if result.availability is not None
        else None
    )
    if result_availability is not None and result_availability != manifest_availability:
        raise HTTPException(
            status_code=422,
            detail="training result availability does not match dataset manifest",
        )
    if result.input_files_sha256 != manifest.get("files"):
        raise HTTPException(
            status_code=422, detail="training result file hashes do not match manifest"
        )
    if data_provider != "synthetic" and not _has_affirmative_v2_rights(
        manifest.get("license_review"),
        "personal_research_allowed",
        "source_retention_allowed",
        "derived_artifacts_allowed",
        "cloud_processing_allowed",
    ):
        raise HTTPException(
            status_code=422,
            detail="provider training-result imports require a v2 personal-research attestation",
        )

    record = {
        "verification_status": "unverified",
        "artifact_id": artifact_id,
        "job_id": job["job_id"],
        "target": job["target"]["name"],
        "model_type": result.model_type,
        "model_settings": job["model"],
        "seed": job["seed"],
        "train_start": job["split"]["train_start"],
        "train_end": job["split"]["train_end"],
        "validation_start": job["split"]["validation_start"],
        "validation_end": job["split"]["validation_end"],
        "train_rows": result.train_rows,
        "validation_rows": result.validation_rows,
        "validation_mse": result.validation_mse,
        "shared_core_version": bundle["software"]["quantlab-core"],
        "source_revision": bundle.get("source_revision"),
        "dataset_manifest_sha256": result.dataset_manifest_sha256,
        "input_files_sha256": result.input_files_sha256,
        "availability": result_availability or manifest_availability,
        "feature_availability": (
            result.feature_availability.model_dump(mode="json", exclude_none=True)
            if result.feature_availability is not None
            else None
        ),
        "eligibility_availability": (
            result.eligibility_availability.model_dump(mode="json")
            if result.eligibility_availability is not None
            else None
        ),
        "result_sha256": hashlib.sha256(
            json.dumps(
                result.model_dump(mode="json", exclude_unset=True),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
    }
    rights_status = (
        "synthetic_only_not_market_evidence"
        if data_provider == "synthetic"
        else _rights_display_status(manifest.get("license_review"))
    )
    response_record = {
        **record,
        "validation_mse": (
            record["validation_mse"]
            if rights_status in {"affirmative", "synthetic_only_not_market_evidence"}
            else None
        ),
        "rights_status": rights_status,
    }
    serialized = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def add_experiment_history(training_job_sha256: str, imported_at: datetime) -> None:
        source_revision = bundle.get("source_revision")
        if source_revision is None:
            return
        model_settings = {key: value for key, value in job["model"].items() if key != "type"}
        existing_settings = session.scalars(
            select(ExperimentRun.model_settings).where(
                ExperimentRun.artifact_id == artifact_id,
                ExperimentRun.training_job_sha256 == training_job_sha256,
                ExperimentRun.status == "completed",
                ExperimentRun.model == result.model_type,
                ExperimentRun.code_revision == source_revision,
                ExperimentRun.shared_core_version == record["shared_core_version"],
                ExperimentRun.selected_validation_mse == result.validation_mse,
            )
        )
        if any(settings == model_settings for settings in existing_settings):
            return
        session.add(
            ExperimentRun(
                status="completed",
                model=result.model_type,
                target=job["target"]["name"],
                train_start=date.fromisoformat(job["split"]["train_start"]),
                train_end=date.fromisoformat(job["split"]["train_end"]),
                validation_start=date.fromisoformat(job["split"]["validation_start"]),
                validation_end=date.fromisoformat(job["split"]["validation_end"]),
                seed=job["seed"],
                model_settings=model_settings,
                trials=[
                    {
                        "settings": model_settings,
                        "validation_mse": result.validation_mse,
                    }
                ],
                selected_validation_mse=result.validation_mse,
                code_revision=source_revision,
                shared_core_version=record["shared_core_version"],
                feature_availability=record["feature_availability"],
                eligibility_availability=record["eligibility_availability"],
                artifact_id=artifact_id,
                training_job_sha256=training_job_sha256,
                failure_code=None,
                created_at=imported_at,
            )
        )

    with _training_result_lock:
        training_job_row = _register_training_job(session, job)
        existing = session.get(ImportedTrainingResult, artifact_id)
        if existing is not None:
            if existing.record_json != serialized:
                raise HTTPException(
                    status_code=409, detail="artifact already has a different result"
                )
            response.status_code = 200
            imported_at = existing.imported_at
            if imported_at.tzinfo is None:
                imported_at = imported_at.replace(tzinfo=timezone.utc)
            add_experiment_history(training_job_row.sha256, imported_at)
            session.commit()
            return {
                **response_record,
                "data_provider": data_provider,
                "imported_at": imported_at,
            }
        imported_at = datetime.now(timezone.utc)
        session.add(
            ImportedTrainingResult(
                artifact_id=artifact_id,
                dataset_manifest_sha256=result.dataset_manifest_sha256,
                record_json=serialized,
                imported_at=imported_at,
            )
        )
        add_experiment_history(training_job_row.sha256, imported_at)
        session.commit()
    return {
        **response_record,
        "data_provider": data_provider,
        "imported_at": imported_at,
    }


@app.get("/api/training-results")
def list_training_results(
    limit: int = Query(default=50, ge=1, le=100), session: Session = Depends(get_session)
):
    rows = session.scalars(
        select(ImportedTrainingResult)
        .order_by(ImportedTrainingResult.imported_at.desc())
        .limit(limit)
    ).all()
    records = []
    for row in rows:
        def omit(reason: str) -> None:
            artifact_id = row.artifact_id
            safe_artifact_id = (
                artifact_id[:12]
                if isinstance(artifact_id, str) and re.fullmatch(r"[0-9a-f]{64}", artifact_id)
                else "invalid"
            )
            logger.warning(
                "Omitting persisted training result artifact_id_prefix=%s: %s",
                safe_artifact_id,
                reason,
            )

        def reject_duplicate_keys(pairs):
            record = {}
            for key, value in pairs:
                if key in record:
                    raise ValueError("duplicate JSON key")
                record[key] = value
            return record

        def reject_nonfinite_json_constant(_value: str):
            raise ValueError("non-finite JSON value")

        def parse_finite_float(value: str) -> float:
            parsed = float(value)
            if not isfinite(parsed):
                raise ValueError("non-finite JSON value")
            return parsed

        try:
            record = json.loads(
                row.record_json,
                object_pairs_hook=reject_duplicate_keys,
                parse_constant=reject_nonfinite_json_constant,
                parse_float=parse_finite_float,
            )
        except (RecursionError, TypeError, ValueError):
            # A damaged local history entry must not make every valid imported result
            # unavailable. It cannot be trusted enough to return, so omit it.
            omit("invalid record JSON")
            continue
        if not isinstance(record, dict):
            omit("record is not an object")
            continue
        if record.get("artifact_id") != row.artifact_id:
            omit("record artifact does not match row")
            continue
        if record.get("dataset_manifest_sha256") != row.dataset_manifest_sha256:
            omit("record dataset manifest does not match row")
            continue
        manifest = session.get(TrainingDatasetManifest, row.dataset_manifest_sha256)
        rights_status = "incomplete"
        data_provider = None
        if manifest is not None:
            try:
                manifest_payload = json.loads(manifest.manifest_json)
                if not isinstance(manifest_payload, dict):
                    raise ValueError("stored dataset manifest is not an object")
                provider = manifest_payload.get("provider")
                if not isinstance(provider, str):
                    raise ValueError("stored dataset manifest provider is invalid")
                data_provider = provider.casefold()
                _, bundle = ModelBundleStore(Settings.from_env().models_dir).load(
                    row.artifact_id
                )
                training_job = bundle["training_job"]
                if (
                    hashlib.sha256(manifest.manifest_json.encode("utf-8")).hexdigest()
                    == row.dataset_manifest_sha256
                    and training_job["dataset"]["manifest_sha256"]
                    == row.dataset_manifest_sha256
                ):
                    rights_status = _model_dataset_rights_display_status(session, training_job)
            except (OSError, KeyError, TypeError, ValueError, HTTPException):
                rights_status = "incomplete"
        record["data_provider"] = data_provider
        record["rights_status"] = rights_status
        if rights_status not in {"affirmative", "synthetic_only_not_market_evidence"}:
            record["validation_mse"] = None
        record["imported_at"] = (
            row.imported_at
            if row.imported_at.tzinfo is not None
            else row.imported_at.replace(tzinfo=timezone.utc)
        )
        records.append(record)
    return records


@app.get("/api/experiments", response_model=list[ExperimentOut])
def list_experiments(
    limit: int = Query(default=50, ge=1, le=100), session: Session = Depends(get_session)
):
    rows = session.execute(
        select(
            ExperimentRun,
            TrainingJobBundle.job_json,
            TrainingJobBundle.dataset_manifest_sha256,
            TrainingDatasetManifest.manifest_json,
        )
        .outerjoin(TrainingJobBundle, TrainingJobBundle.sha256 == ExperimentRun.training_job_sha256)
        .outerjoin(
            TrainingDatasetManifest,
            TrainingDatasetManifest.sha256 == TrainingJobBundle.dataset_manifest_sha256,
        )
        .order_by(ExperimentRun.id.desc())
        .limit(limit)
    ).all()
    results = []
    for run, job_json, manifest_sha256, manifest_json in rows:
        result = ExperimentOut.model_validate(run).model_dump()
        rights_status = "incomplete"
        if job_json is not None and manifest_json is not None:
            try:
                job = load_training_job_bundle(job_json.encode("utf-8"))
                if (
                    hashlib.sha256(make_training_job_bundle(job)).hexdigest()
                    == run.training_job_sha256
                    and job["dataset"]["manifest_sha256"] == manifest_sha256
                    and hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()
                    == manifest_sha256
                ):
                    provider = job["dataset"]["provider"].casefold()
                    if provider == "synthetic":
                        _load_dataset_manifest(
                            manifest_json.encode("utf-8"),
                            {
                                "dataset": {
                                    "manifest_sha256": manifest_sha256,
                                    "provider": job["dataset"]["provider"],
                                    "market_data": job["dataset"].get("market_data"),
                                }
                            },
                            allow_synthetic=True,
                        )
                        rights_status = "synthetic_only_not_market_evidence"
                        result["data_status"] = "synthetic_only_not_market_evidence"
                    else:
                        rights_status = _model_dataset_rights_display_status(session, job)
            except (RecursionError, TypeError, ValueError):
                pass
        result["rights_status"] = rights_status
        if rights_status not in {"affirmative", "synthetic_only_not_market_evidence"}:
            result["trials"] = []
            result["selected_validation_mse"] = None
        results.append(result)
    return results


@app.post("/api/backtests", status_code=202)
def submit_backtest(payload: BacktestCreate, session: Session = Depends(get_session)):
    if payload.start > payload.end:
        raise HTTPException(status_code=422, detail="start must be on or before end")
    strategy = session.get(Strategy, payload.strategy_id)
    if strategy is None or strategy.archived:
        raise HTTPException(status_code=404, detail="strategy not found")
    version = session.scalar(
        select(StrategyVersion)
        .where(StrategyVersion.strategy_id == strategy.id)
        .order_by(StrategyVersion.version.desc())
        .limit(1)
    )
    if version is None:
        raise HTTPException(status_code=404, detail="strategy version not found")
    try:
        strategy_config = _validated_strategy_config(version.config)
    except ValueError:
        raise HTTPException(status_code=422, detail="strategy configuration is invalid") from None
    model_registration = None
    if strategy_config.get("model_artifact_id") is not None:
        registration = session.get(ModelRegistration, strategy_config["model_artifact_id"])
        if registration is None:
            raise HTTPException(status_code=422, detail="selected model is not registered")
        try:
            _, manifest = ModelBundleStore(Settings.from_env().models_dir).load(
                registration.artifact_id
            )
            if (
                registration.target != "absolute_five_session_open_to_open_return"
                or not _model_registration_matches_manifest(registration, manifest)
                or manifest["feature_columns"] != list(FEATURE_COLUMNS)
            ):
                raise ValueError("model registration does not match bundle")
            training_job = manifest["training_job"]
            training_dataset = training_job["dataset"]
            if training_dataset["provider"].casefold() == "synthetic":
                dataset_row = session.get(
                    TrainingDatasetManifest, training_dataset["manifest_sha256"]
                )
                registered_dataset_manifest = None
                if dataset_row is not None:
                    registered_dataset_manifest = _load_dataset_manifest(
                        dataset_row.manifest_json.encode("utf-8"),
                        training_job,
                        allow_synthetic=True,
                    )
                dataset_license_review = (
                    registered_dataset_manifest.get("license_review")
                    if registered_dataset_manifest is not None
                    else None
                )
            else:
                registered_dataset_manifest = _load_model_dataset_manifest(
                    session, training_job
                )
                _require_model_dataset_scopes(
                    registered_dataset_manifest,
                    "personal_research_allowed",
                    "derived_artifacts_allowed",
                    "local_visualization_allowed",
                )
                dataset_license_review = registered_dataset_manifest.get("license_review")
            holdout_end = date.fromisoformat(training_dataset["holdout_end"])
            if payload.start <= holdout_end:
                raise ValueError("backtest must start strictly after model final holdout")
            model_registration = {
                "artifact_id": registration.artifact_id,
                "target": registration.target,
                "model_type": registration.model_type,
                "bundle_version": registration.bundle_version,
                "feature_columns": registration.feature_columns,
                "registry_version": registration.registry_version,
                "holdout_end": holdout_end.isoformat(),
                "provenance_verified": False,
                "dataset_provider": training_dataset["provider"],
                "dataset_manifest_sha256": training_dataset["manifest_sha256"],
                "dataset_license_review": dataset_license_review,
            }
        except (OSError, ValueError, TypeError, KeyError):
            raise HTTPException(
                status_code=422, detail="selected model is invalid for backtest"
            ) from None
    params = {
        "strategy_id": strategy.id,
        "strategy_version": version.version,
        "start": payload.start.isoformat(),
        "end": payload.end.isoformat(),
        "initial_cash": payload.initial_cash,
        "participation_rate": payload.participation_rate,
        "commission_bps": payload.commission_bps,
        "slippage_bps": payload.slippage_bps,
    }
    job = BacktestJob(
        status="queued",
        snapshot={
            "parameters": params,
            "strategy_config": strategy_config,
            **({"model_registration": model_registration} if model_registration else {}),
        },
        created_at=datetime.now(timezone.utc),
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return {"id": job.id, "status": job.status}


@app.post("/api/backtests/compare")
def compare_backtests(payload: BacktestCompare, session: Session = Depends(get_session)):
    jobs = [session.get(BacktestJob, run_id) for run_id in payload.run_ids]
    if any(job is None for job in jobs):
        raise HTTPException(status_code=404, detail="one or more backtest runs were not found")
    if any(job.status != "completed" or job.artifact_id is None for job in jobs):
        raise HTTPException(status_code=409, detail="all compared runs must be completed")
    artifacts = [_completed_backtest_artifact(job) for job in jobs]
    for artifact in artifacts:
        _require_backtest_artifact_rights(artifact)
    try:
        baseline = artifacts[0]
        manifest = baseline["manifest"]
        parameters = manifest["parameters"]
        daily_sessions = [row["session"] for row in baseline["result"]["daily"]]
        benchmark_sessions = [row["session"] for row in baseline["performance"]["benchmark_equity"]]
        identity = (
            manifest["input_bars_sha256"],
            manifest["code_revision"],
            manifest["shared_core_version"],
        )
        shared_parameters = ("initial_cash", "participation_rate", "commission_bps", "slippage_bps")
        if not daily_sessions or not benchmark_sessions:
            raise ValueError
        rows = []
        for job, artifact in zip(jobs, artifacts, strict=True):
            current = artifact["manifest"]
            current_parameters = current["parameters"]
            if (
                (
                    current["input_bars_sha256"],
                    current["code_revision"],
                    current["shared_core_version"],
                )
                != identity
                or [row["session"] for row in artifact["result"]["daily"]] != daily_sessions
                or [row["session"] for row in artifact["performance"]["benchmark_equity"]]
                != benchmark_sessions
                or any(current_parameters[key] != parameters[key] for key in shared_parameters)
            ):
                raise ValueError
            rows.append({
                "job_id": job.id,
                "run_id": artifact["run_id"],
                "strategy_id": job.snapshot.get("parameters", {}).get("strategy_id"),
                "strategy_version": job.snapshot.get("parameters", {}).get("strategy_version"),
                "parameters": current_parameters,
                "strategy": artifact["performance"]["strategy"],
                "benchmark_relative_return": artifact["performance"]["benchmark_relative_return"],
                "tracking_error": artifact["performance"]["tracking_error"],
                "information_ratio": artifact["performance"]["information_ratio"],
            })
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise HTTPException(
            status_code=409,
            detail="backtest runs are incomplete or incompatible",
        ) from None
    return {"verification_status": "descriptive", "rows": rows}


@app.get("/api/backtests")
def list_backtests(
    limit: int = Query(default=50, ge=1, le=100),
    status: Literal["queued", "running", "completed", "failed"] | None = Query(default=None),
    session: Session = Depends(get_session),
):
    query = select(BacktestJob)
    if status is not None:
        query = query.where(BacktestJob.status == status)
    if status == "completed":
        ordering = (
            func.coalesce(BacktestJob.finished_at, BacktestJob.created_at).desc(),
            BacktestJob.id.desc(),
        )
    else:
        ordering = (BacktestJob.id.desc(),)
    jobs = session.scalars(query.order_by(*ordering).limit(limit)).all()
    if status is None:
        active_jobs = session.scalars(
            select(BacktestJob)
            .where(BacktestJob.status.in_(("running", "queued")))
            .order_by(
                case((BacktestJob.status == "running", 0), else_=1),
                BacktestJob.id.asc(),
            )
            .limit(limit)
        ).all()
        visible_ids = {job.id for job in jobs}
        jobs.extend(job for job in active_jobs if job.id not in visible_ids)
    output = []
    for job in jobs:
        parameters = job.snapshot.get("parameters", {}) if isinstance(job.snapshot, dict) else {}
        if not isinstance(parameters, dict):
            parameters = {}
        output.append(
            {
                "id": job.id,
                "status": job.status,
                "created_at": job.created_at,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "error": _backtest_error_message(job.error),
                "artifact_id": job.artifact_id if job.status == "completed" else None,
                "strategy_id": parameters.get("strategy_id"),
                "strategy_version": parameters.get("strategy_version"),
                "phase": job.phase,
                **_backtest_progress_fields(job),
            }
        )
    return output


def _backtest_progress_fields(job: BacktestJob) -> dict[str, int | None]:
    completed = job.completed_sessions
    total = job.total_sessions
    if type(completed) is not int or completed < 0:
        return {"completed_sessions": None, "total_sessions": None}
    if total is None:
        return {
            "completed_sessions": 0 if completed == 0 else None,
            "total_sessions": None,
        }
    if type(total) is not int or total <= 0 or completed > total:
        return {"completed_sessions": None, "total_sessions": None}
    return {"completed_sessions": completed, "total_sessions": total}


def _backtest_error_message(error: object) -> str | None:
    if error is None:
        return None
    actionable_errors = {
        "backtest_missing_eligibility_session": (
            "Add point-in-time eligibility snapshots for the run and required lookback "
            "sessions, then retry."
        ),
        "backtest_eligible_symbol_bars_missing": (
            "Update OHLCV for all eligible symbols across the run and required lookback "
            "sessions, then retry."
        ),
        "backtest_spy_bars_missing": (
            "Update SPY benchmark OHLCV across the run and required lookback "
            "sessions, then retry."
        ),
    }
    if type(error) is str and error in actionable_errors:
        return actionable_errors[error]
    if type(error) is str and error in (
        "backtest failed; check data and strategy configuration",
        "interrupted by restart",
    ):
        return error
    return "backtest failed; check data and strategy configuration"


def _backtest_failure_code(exception: Exception) -> str:
    if isinstance(exception, ValueError):
        return {
            "missing eligibility session": "backtest_missing_eligibility_session",
            "eligible symbol bars missing": "backtest_eligible_symbol_bars_missing",
            "SPY bars missing": "backtest_spy_bars_missing",
        }.get(str(exception), "backtest failed; check data and strategy configuration")
    return "backtest failed; check data and strategy configuration"


@app.get("/api/backtests/{job_id}")
def get_backtest(job_id: int, session: Session = Depends(get_session)):
    job = session.get(BacktestJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="backtest job not found")
    return {
        "id": job.id,
        "status": job.status,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error": _backtest_error_message(job.error),
        "artifact_id": job.artifact_id if job.status == "completed" else None,
        "phase": job.phase,
        **_backtest_progress_fields(job),
    }


def _completed_backtest_artifact(job: BacktestJob) -> dict[str, object]:
    if job.status != "completed" or job.artifact_id is None:
        raise HTTPException(status_code=409, detail="backtest result is not available")
    try:
        return BacktestArtifactStore(Settings.from_env().backtests_dir).read(job.artifact_id)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(status_code=500, detail="backtest result is unavailable") from None


def _backtest_model_dataset_rights_status(
    parameters: Any, *, require_redistribution: bool = False
) -> str | None:
    if not isinstance(parameters, dict):
        return "incomplete"
    model_fields = {
        "prediction_model",
        "model_artifact_id",
        "model_target",
        "model_type",
        "model_bundle_version",
        "model_feature_columns",
        "model_registry_version",
        "model_provenance_verified",
        "benchmark_forecast_model",
        "model_dataset_provider",
        "model_dataset_manifest_sha256",
        "model_dataset_manifest",
        "model_dataset_license_review",
    }
    if "prediction_model" not in parameters:
        return "incomplete" if model_fields.intersection(parameters) else None
    if parameters.get("prediction_model") != "registered" or not model_fields <= set(parameters):
        return "incomplete"

    provider = parameters.get("model_dataset_provider")
    review = parameters.get("model_dataset_license_review")
    dataset_manifest = parameters.get("model_dataset_manifest")
    manifest_sha = parameters.get("model_dataset_manifest_sha256")
    if (
        not isinstance(provider, str)
        or provider not in {"tiingo", "alpaca", "synthetic"}
        or not isinstance(manifest_sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha)
    ):
        return "incomplete"
    if provider == "synthetic":
        if review is not None:
            return "incomplete"
        if dataset_manifest is not None:
            if (
                not isinstance(dataset_manifest, dict)
                or not isinstance(dataset_manifest.get("provider"), str)
                or dataset_manifest["provider"].casefold() != "synthetic"
            ):
                return "incomplete"
            canonical = json.dumps(
                dataset_manifest, sort_keys=True, separators=(",", ":"), allow_nan=False
            ) + "\n"
            if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != manifest_sha:
                return "incomplete"
        return "synthetic_only_not_market_evidence"

    if not isinstance(dataset_manifest, dict):
        return "incomplete"
    dataset_provider = dataset_manifest.get("provider")
    if (
        not isinstance(dataset_provider, str)
        or dataset_provider.casefold() != provider
        or dataset_manifest.get("license_review") != review
        or not isinstance(review, dict)
    ):
        return "incomplete"
    canonical = json.dumps(
        dataset_manifest, sort_keys=True, separators=(",", ":"), allow_nan=False
    ) + "\n"
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != manifest_sha:
        return "incomplete"
    status = _rights_display_status(review)
    if status != "affirmative":
        return status
    if require_redistribution and review["redistribution_allowed"] is not True:
        return "nonaffirmative"
    return "affirmative"


def _backtest_artifact_rights_status(
    artifact: dict[str, Any], *, require_redistribution: bool = False
) -> str:
    manifest = artifact.get("manifest")
    if not isinstance(manifest, dict):
        return "incomplete"
    providers = manifest.get("provider_labels")
    origins = manifest.get("data_origins")
    attestations = manifest.get("operator_rights_attestations")
    parameters = manifest.get("parameters")
    if not isinstance(providers, list) or not isinstance(origins, list):
        return "incomplete"
    if any(not isinstance(provider, str) for provider in providers) or any(
        not isinstance(origin, str) for origin in origins
    ):
        return "incomplete"
    if not isinstance(attestations, list):
        return "incomplete"
    synthetic_bars_only = (
        providers == ["synthetic"]
        and origins == ["synthetic_generated"]
        and attestations == []
    )
    provider_labels = {provider for provider in providers if provider != "synthetic"}
    if "synthetic" in providers and "synthetic_generated" not in origins:
        return "incomplete"
    if not provider_labels and not synthetic_bars_only:
        return "incomplete"
    review_providers = set()
    reviews = []
    for attestation in attestations:
        if not isinstance(attestation, dict) or attestation.get("status") != "unverified":
            return "incomplete"
        review = attestation.get("review")
        if not isinstance(review, dict):
            return "incomplete"
        provider = review.get("provider")
        if provider == "Tiingo":
            valid = _valid_tiingo_rights_review(review)
        elif provider == "Alpaca":
            valid = _valid_alpaca_rights_review(review)
        else:
            return "incomplete"
        if not valid or _provider_rights_display_status(review) == "incomplete":
            return "incomplete"
        review_providers.add(provider)
        reviews.append(review)
    if provider_labels != review_providers:
        return "incomplete"
    for review in reviews:
        status = _provider_rights_display_status(review)
        if status != "affirmative":
            return status
        if require_redistribution and review["redistribution_allowed"] is not True:
            return "nonaffirmative"
    model_status = _backtest_model_dataset_rights_status(
        parameters, require_redistribution=require_redistribution
    )
    if model_status not in {None, "affirmative", "synthetic_only_not_market_evidence"}:
        return model_status
    if synthetic_bars_only and model_status in {
        None,
        "synthetic_only_not_market_evidence",
    }:
        return "synthetic_only_not_market_evidence"
    return "affirmative"


def _require_backtest_artifact_rights(
    artifact: dict[str, Any], *, require_redistribution: bool = False
) -> None:
    status = _backtest_artifact_rights_status(
        artifact, require_redistribution=require_redistribution
    )
    if status not in {"affirmative", "synthetic_only_not_market_evidence"}:
        detail = (
            "backtest export rights are not affirmative"
            if require_redistribution
            else "backtest result rights are not affirmative"
        )
        raise HTTPException(status_code=403, detail=detail)


@app.get("/api/backtests/{job_id}/result")
def get_backtest_result(job_id: int, session: Session = Depends(get_session)):
    job = session.get(BacktestJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="backtest job not found")
    artifact = _completed_backtest_artifact(job)
    _require_backtest_artifact_rights(artifact)
    return artifact


@app.get("/api/backtests/{job_id}/export")
def export_backtest(job_id: int, session: Session = Depends(get_session)):
    job = session.get(BacktestJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="backtest job not found")
    artifact = _completed_backtest_artifact(job)
    _require_backtest_artifact_rights(artifact, require_redistribution=True)
    return JSONResponse(
        content=artifact,
        headers={"Content-Disposition": f'attachment; filename="quantlab-backtest-{job.id}.json"'},
    )


def _model_registration_payload(registration: ModelRegistration) -> dict[str, Any]:
    return {
        "artifact_id": registration.artifact_id,
        "target": registration.target,
        "model_type": registration.model_type,
        "bundle_version": registration.bundle_version,
        "feature_columns": registration.feature_columns,
        "validation_mse": registration.validation_mse,
        "registry_version": registration.registry_version,
        "provenance_verified": registration.provenance_verified,
        "created_at": registration.created_at,
    }


def _load_registered_bundle(artifact_id: str) -> tuple[Any, dict[str, Any]]:
    if not re.fullmatch(r"[0-9a-f]{64}", artifact_id):
        raise HTTPException(status_code=422, detail="artifact ID must be a SHA-256 digest")
    try:
        return ModelBundleStore(Settings.from_env().models_dir).load(artifact_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="model artifact not found") from None
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=409, detail="model artifact is invalid") from None


def _model_registration_matches_manifest(
    registration: ModelRegistration, manifest: dict[str, Any]
) -> bool:
    return (
        registration.target == manifest["target"]
        and registration.model_type == manifest["model_type"]
        and registration.bundle_version == manifest["model_version"]
        and registration.feature_columns == manifest["feature_columns"]
        and registration.validation_mse == manifest["validation_mse"]
        and registration.provenance_verified is False
    )


_MODEL_COMPARISON_MAX_BYTES = 128 * 1024


def _model_comparison_path(artifact_id: str) -> Path:
    return Settings.from_env().reports_dir / f"model-comparison-{artifact_id}.json"


def _model_comparison_artifact_id(report: ModelComparisonImportEnvelope) -> str:
    canonical = json.dumps(
        report.model_dump(mode="json", exclude_unset=True),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _model_comparison_rights_status(
    session: Session, item: ImportedModelComparison
) -> str:
    report = item.report
    is_synthetic_report = isinstance(report, SyntheticModelComparisonEnvelope)
    report_review = (
        None if is_synthetic_report else report.license_review.model_dump(mode="json")
    )
    if report_review is not None and _rights_display_status(report_review) == "incomplete":
        return "incomplete"
    manifest_row = session.get(TrainingDatasetManifest, report.dataset_manifest_sha256)
    if (
        manifest_row is None
        or hashlib.sha256(manifest_row.manifest_json.encode("utf-8")).hexdigest()
        != report.dataset_manifest_sha256
    ):
        return "incomplete"
    try:
        registered_manifest = json.loads(manifest_row.manifest_json)
        provider = registered_manifest["provider"]
        if not isinstance(provider, str):
            return "incomplete"
        if is_synthetic_report != (provider.casefold() == "synthetic"):
            return "incomplete"
        manifest = _load_dataset_manifest(
            manifest_row.manifest_json.encode("utf-8"),
            {
                "dataset": {
                    "manifest_sha256": report.dataset_manifest_sha256,
                    "provider": provider.casefold(),
                    "market_data": registered_manifest.get("market_data"),
                }
            },
            allow_synthetic=is_synthetic_report,
        )
    except (KeyError, TypeError, ValueError):
        return "incomplete"
    if report.input_files_sha256 != manifest.get("files"):
        return "incomplete"
    if is_synthetic_report:
        return "synthetic_only_not_market_evidence"
    if report_review != manifest.get("license_review"):
        return "incomplete"
    return _rights_display_status(manifest.get("license_review"))


@app.post("/api/model-comparisons/import", status_code=201)
async def import_model_comparison(request: Request, session: Session = Depends(get_session)):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="model comparison must use application/json")
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content length") from None
        if declared_size < 0:
            raise HTTPException(status_code=400, detail="invalid content length")
        if declared_size > _MODEL_COMPARISON_MAX_BYTES:
            raise HTTPException(status_code=413, detail="model comparison exceeds size limit")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MODEL_COMPARISON_MAX_BYTES:
            raise HTTPException(status_code=413, detail="model comparison exceeds size limit")
        body.extend(chunk)

    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        payload = json.loads(body, object_pairs_hook=reject_duplicate_keys)
        envelope_type = (
            SyntheticModelComparisonEnvelope
            if isinstance(payload, dict)
            and payload.get("format") in {
                "quantlab-model-comparison-synthetic-v1",
                "quantlab-model-comparison-synthetic-v2",
            }
            else ModelComparisonEnvelope
        )
        report = envelope_type.model_validate(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid model comparison report") from None

    manifest_row = session.get(TrainingDatasetManifest, report.dataset_manifest_sha256)
    if manifest_row is None:
        raise HTTPException(status_code=409, detail="register the matching dataset manifest first")
    try:
        registered_manifest = json.loads(manifest_row.manifest_json)
        if not isinstance(registered_manifest, dict) or not isinstance(
            registered_manifest.get("provider"), str
        ):
            raise ValueError("stored manifest provider is invalid")
        provider = registered_manifest["provider"]
        is_synthetic_report = isinstance(report, SyntheticModelComparisonEnvelope)
        if is_synthetic_report != (provider.casefold() == "synthetic"):
            raise HTTPException(
                status_code=422, detail="comparison type does not match registered manifest"
            )
        manifest = _load_dataset_manifest(
            manifest_row.manifest_json.encode("utf-8"),
            {
                "dataset": {
                    "manifest_sha256": report.dataset_manifest_sha256,
                    "provider": provider.casefold(),
                    "market_data": registered_manifest.get("market_data"),
                }
            },
            allow_synthetic=is_synthetic_report,
        )
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=500, detail="stored dataset manifest is invalid") from None
    if report.input_files_sha256 != manifest.get("files"):
        raise HTTPException(
            status_code=422, detail="model comparison file hashes do not match manifest"
        )
    candidate_jobs = []
    for job_row in session.scalars(
        select(TrainingJobBundle).where(
            TrainingJobBundle.dataset_manifest_sha256 == report.dataset_manifest_sha256
        )
    ):
        try:
            candidate = load_training_job_bundle(job_row.job_json.encode("utf-8"))
        except (TypeError, ValueError):
            continue
        if candidate.get("job_id") == report.job_id:
            candidate_jobs.append(candidate)
    if report.feature_availability is not None:
        try:
            matches_feature_policy = any(
                _expected_feature_availability(manifest, candidate)
                == report.feature_availability.model_dump(mode="json", exclude_none=True)
                and _expected_eligibility_availability(manifest, candidate)
                == (
                    report.eligibility_availability.model_dump(mode="json")
                    if report.eligibility_availability
                    else None
                )
                for candidate in candidate_jobs
            )
        except (KeyError, TypeError, ValueError):
            matches_feature_policy = False
        if not candidate_jobs or not matches_feature_policy:
            raise HTTPException(
                status_code=422,
                detail=(
                    "model comparison feature availability does not match registered "
                    "manifest and job policy"
                ),
            )
    elif any(
        {"feature_availability", "eligibility_availability"}
        <= set(candidate.get("output_schema", {}).get("required", []))
        for candidate in candidate_jobs
    ):
        raise HTTPException(
            status_code=422,
            detail="model comparison omits availability required by the registered training job",
        )
    if "availability" in manifest and "availability" not in report.model_fields_set:
        raise HTTPException(
            status_code=422,
            detail="model comparison availability is required by manifest",
        )
    if "availability" in report.model_fields_set:
        expected_availability = manifest.get(
            "availability",
            {
                "status": "unknown",
                "basis": "legacy_manifest_without_declaration",
            },
        )
        if report.availability != expected_availability:
            raise HTTPException(
                status_code=422,
                detail="model comparison availability does not match manifest",
            )
    if not is_synthetic_report:
        report_review = report.license_review.model_dump(mode="json")
        if (
            not _has_affirmative_v2_rights(
                report_review,
                "personal_research_allowed",
                "local_visualization_allowed",
                "source_retention_allowed",
                "derived_artifacts_allowed",
                "cloud_processing_allowed",
            )
            or report_review != manifest["license_review"]
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "provider model comparison requires a matching v2 personal-research "
                    "and local-visualization review"
                ),
            )

    artifact_id = _model_comparison_artifact_id(report)
    destination = _model_comparison_path(artifact_id)
    if destination.exists():
        try:
            existing = ImportedModelComparison.model_validate_json(destination.read_bytes())
            if (
                existing.artifact_id != artifact_id
                or _model_comparison_artifact_id(existing.report) != artifact_id
            ):
                raise ValueError("stored content hash does not match")
            return existing.model_dump(mode="json", exclude_unset=True)
        except (OSError, ValueError):
            raise HTTPException(
                status_code=500, detail="stored model comparison is invalid"
            ) from None

    imported = ImportedModelComparison(
        artifact_id=artifact_id,
        imported_at=datetime.now(timezone.utc),
        report=report,
    )
    serialized = json.dumps(
        imported.model_dump(mode="json", exclude_unset=True),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    directory = destination.parent
    directory.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".model-comparison-", delete=False
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, destination)
    except OSError:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="could not persist model comparison") from None
    return imported.model_dump(mode="json", exclude_unset=True)


@app.get("/api/model-comparisons")
def list_model_comparisons(session: Session = Depends(get_session)):
    reports = []
    for path in Settings.from_env().reports_dir.glob("model-comparison-*.json"):
        if path.is_symlink() or not re.fullmatch(r"model-comparison-[0-9a-f]{64}\.json", path.name):
            continue
        try:
            item = ImportedModelComparison.model_validate_json(path.read_bytes())
            expected_id = path.name.removeprefix("model-comparison-").removesuffix(".json")
            if item.artifact_id == expected_id == _model_comparison_artifact_id(item.report):
                reports.append(item)
        except (OSError, ValueError):
            continue
    reports.sort(key=lambda item: (item.imported_at, item.artifact_id), reverse=True)
    visible = []
    for item in reports:
        rights_status = _model_comparison_rights_status(session, item)
        if rights_status in {"affirmative", "synthetic_only_not_market_evidence"}:
            visible.append(
                {
                    **item.model_dump(mode="json", exclude_unset=True),
                    "rights_status": rights_status,
                }
            )
        else:
            visible.append(
                {
                    "artifact_id": item.artifact_id,
                    "imported_at": item.imported_at,
                    "rights_status": rights_status,
                    "report": None,
                }
            )
    return {"reports": visible}


@app.post("/api/models/import", status_code=201)
async def import_model_bundle(request: Request, session: Session = Depends(get_session)):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/octet-stream":
        raise HTTPException(
            status_code=415, detail="model bundle must use application/octet-stream"
        )
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content length") from None
        if declared_size < 0:
            raise HTTPException(status_code=400, detail="invalid content length")
        if declared_size > MAX_MODEL_BUNDLE_BYTES:
            raise HTTPException(status_code=413, detail="model bundle exceeds size limit")

    bundle = bytearray()
    async for chunk in request.stream():
        if len(bundle) + len(chunk) > MAX_MODEL_BUNDLE_BYTES:
            raise HTTPException(status_code=413, detail="model bundle exceeds size limit")
        bundle.extend(chunk)
    bundle_bytes = bytes(bundle)
    try:
        _, manifest = load_model_bundle(bundle_bytes)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid model bundle") from None
    training_job = manifest["training_job"]
    dataset_manifest = _load_model_dataset_manifest(session, training_job)
    _require_model_dataset_scopes(
        dataset_manifest,
        "personal_research_allowed",
        "source_retention_allowed",
        "derived_artifacts_allowed",
        "cloud_processing_allowed",
    )
    try:
        artifact_id, manifest = ModelBundleStore(Settings.from_env().models_dir).import_bundle(
            bundle_bytes
        )
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="invalid model bundle") from None
    rights_status = (
        "synthetic_only_not_market_evidence"
        if dataset_manifest is None
        else _rights_display_status(dataset_manifest.get("license_review"))
    )
    return {
        "artifact_id": artifact_id,
        "model_type": manifest["model_type"],
        "model_version": manifest["model_version"],
        "target": manifest["target"],
        "feature_columns": manifest["feature_columns"],
        "validation_mse": (
            manifest["validation_mse"]
            if rights_status in {"affirmative", "synthetic_only_not_market_evidence"}
            else None
        ),
        "training_job_id": manifest["training_job"]["job_id"],
        "integrity_validated": True,
        "provenance_verified": False,
        "rights_status": rights_status,
    }


@app.post("/api/models/import-synthetic-smoke", status_code=201)
async def import_synthetic_model_smoke_archive(
    request: Request, response: Response, session: Session = Depends(get_session)
):
    """Import one complete, generated-only Colab Ridge smoke archive."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/zip":
        raise HTTPException(
            status_code=415, detail="synthetic model smoke must use application/zip"
        )
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content length") from None
        if declared_size < 0 or declared_size > 20 * 1024 * 1024:
            raise HTTPException(
                status_code=413, detail="synthetic model smoke archive exceeds size limit"
            )
    archive_bytes = bytearray()
    async for chunk in request.stream():
        if len(archive_bytes) + len(chunk) > 20 * 1024 * 1024:
            raise HTTPException(
                status_code=413, detail="synthetic model smoke archive exceeds size limit"
            )
        archive_bytes.extend(chunk)

    expected_names = {
        "dataset-manifest.json", "model.qmodel", "smoke-result.json", "training-result.json"
    }

    def reject_duplicate_keys(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    def parse_json_member(files: dict[str, bytes], name: str) -> dict[str, Any]:
        value = json.loads(files[name], object_pairs_hook=reject_duplicate_keys)
        if not isinstance(value, dict):
            raise ValueError("archive JSON members must be objects")
        return value

    def preflight_zip_directory(data: bytes) -> None:
        # Bound ZipInfo allocation before zipfile parses attacker-controlled central entries.
        eocd = data.rfind(b"PK\x05\x06", max(0, len(data) - 65_557))
        if eocd < 0 or eocd + 22 > len(data):
            raise ValueError("archive end directory is missing")
        (
            signature,
            disk,
            central_disk,
            disk_count,
            entry_count,
            central_size,
            central_offset,
            comment_size,
        ) = struct.unpack_from("<4s4H2LH", data, eocd)
        if (
            signature != b"PK\x05\x06"
            or eocd + 22 + comment_size != len(data)
            or disk != 0
            or central_disk != 0
            or disk_count != 4
            or entry_count != 4
            or central_size > 4096
            or central_offset + central_size != eocd
        ):
            raise ValueError("archive central directory is unsupported or exceeds limits")
        cursor = central_offset
        names = []
        for _ in range(4):
            if cursor + 46 > eocd:
                raise ValueError("archive central directory is truncated")
            fields = struct.unpack_from("<4s6H3L5H2L", data, cursor)
            name_size, extra_size, entry_comment_size = fields[10:13]
            end = cursor + 46 + name_size + extra_size + entry_comment_size
            if (
                fields[0] != b"PK\x01\x02"
                or name_size > 64
                or extra_size > 512
                or entry_comment_size != 0
                or end > eocd
            ):
                raise ValueError("archive central directory entry is invalid")
            try:
                names.append(data[cursor + 46 : cursor + 46 + name_size].decode("ascii"))
            except UnicodeDecodeError as error:
                raise ValueError("archive member name is invalid") from error
            cursor = end
        if cursor != eocd or len(names) != len(set(names)) or set(names) != expected_names:
            raise ValueError("archive central directory members are invalid")

    try:
        preflight_zip_directory(bytes(archive_bytes))
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or set(names) != expected_names:
                raise ValueError("archive members are missing, duplicated, or unexpected")
            if any(
                info.is_dir()
                or info.flag_bits & 1
                or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                or stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF)
                or info.file_size > 16 * 1024 * 1024
                or info.compress_size > 20 * 1024 * 1024
                or (info.file_size and info.file_size / max(info.compress_size, 1) > 200)
                for info in infos
            ) or sum(info.file_size for info in infos) > 20 * 1024 * 1024:
                raise ValueError("archive member size or compression ratio is invalid")
            files = {}
            actual_total = 0
            for info in infos:
                member = bytearray()
                with archive.open(info, "r") as source:
                    while chunk := source.read(64 * 1024):
                        if (
                            len(member) + len(chunk) > 16 * 1024 * 1024
                            or len(member) + len(chunk) > info.file_size
                            or actual_total + len(member) + len(chunk) > 20 * 1024 * 1024
                        ):
                            raise ValueError("archive decompressed size exceeds limits")
                        member.extend(chunk)
                if len(member) != info.file_size:
                    raise ValueError("archive member size does not match its directory entry")
                actual_total += len(member)
                files[info.filename] = bytes(member)

        receipt = parse_json_member(files, "smoke-result.json")
        manifest = parse_json_member(files, "dataset-manifest.json")
        result_payload = parse_json_member(files, "training-result.json")
        receipt_fields = {
            "format", "source_sha", "model_type", "target", "synthetic_only",
            "performance_claim", "training_result_import", "synthetic_fixture_manifest_sha256",
            "training_result_sha256", "model_bundle_sha256",
        }
        manifest_canonical = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        manifest_sha = hashlib.sha256(manifest_canonical).hexdigest()
        model_sha = hashlib.sha256(files["model.qmodel"]).hexdigest()
        result_sha = hashlib.sha256(files["training-result.json"]).hexdigest()
        if files["dataset-manifest.json"] != manifest_canonical:
            raise ValueError("dataset manifest is not in canonical form")
        model, bundle_metadata = load_model_bundle(files["model.qmodel"])
        job = bundle_metadata["training_job"]
        result = TrainingResultImport.model_validate(result_payload)
        if (
            set(receipt) != receipt_fields
            or receipt.get("format") != "quantlab-synthetic-model-smoke-v1"
            or not isinstance(receipt.get("source_sha"), str)
            or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", receipt["source_sha"])
            or receipt.get("model_type") != "ridge"
            or receipt.get("target") != "absolute_five_session_open_to_open_return"
            or receipt.get("synthetic_only") is not True
            or receipt.get("performance_claim") is not False
            or receipt.get("synthetic_fixture_manifest_sha256") != manifest_sha
            or receipt.get("model_bundle_sha256") != model_sha
            or receipt.get("training_result_sha256") != result_sha
            or manifest.get("provider") != "synthetic"
            or manifest.get("format") != "quantlab-synthetic-training-dataset-v1"
            or job.get("dataset", {}).get("provider") != "synthetic"
            or job.get("dataset", {}).get("manifest_sha256") != manifest_sha
            or job.get("model", {}).get("type") != "ridge"
            or bundle_metadata.get("source_revision") != receipt["source_sha"]
            or result.model_type != "ridge"
            or result.model_bundle_sha256 != model_sha
            or result.dataset_manifest_sha256 != manifest_sha
            or result.input_files_sha256 != manifest.get("files")
            or result.job_id != job.get("job_id")
        ):
            raise ValueError(
                "synthetic model smoke receipt, model, manifest, or result linkage is invalid"
            )
        if (
            result.settings != job.get("model")
            or result.validation_mse != bundle_metadata.get("validation_mse")
            or job.get("target", {}).get("name") != receipt["target"]
        ):
            raise ValueError("synthetic model smoke result does not match its model bundle")
        _load_dataset_manifest(
            manifest_canonical,
            {"dataset": {"manifest_sha256": manifest_sha, "provider": "synthetic"}},
            allow_synthetic=True,
        )
    except HTTPException:
        raise
    except (
        zipfile.BadZipFile, OSError, RecursionError, TypeError, ValueError, KeyError,
        json.JSONDecodeError, ValidationError, zlib.error, EOFError, RuntimeError, struct.error,
    ):
        raise HTTPException(
            status_code=422, detail="invalid synthetic model smoke archive"
        ) from None

    # These existing operations are individually idempotent. If the client loses the
    # response after a partial failure, submitting the same verified archive resumes safely.
    async def request_for(body: bytes, media_type: str) -> Request:
        sent = False

        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(
            {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "path": "/internal-import",
                "raw_path": b"/internal-import", "query_string": b"",
                "headers": [(b"content-type", media_type.encode("ascii")),
                            (b"content-length", str(len(body)).encode("ascii"))],
                "client": ("127.0.0.1", 0), "server": ("127.0.0.1", 80),
            },
            receive,
        )

    was_imported = session.get(ImportedTrainingResult, model_sha) is not None
    await register_training_dataset_manifest(
        await request_for(files["dataset-manifest.json"], "application/json"), session
    )
    imported_model = await import_model_bundle(
        await request_for(files["model.qmodel"], "application/octet-stream"), session
    )
    result_response = await import_training_result(
        await request_for(files["training-result.json"], "application/json"), Response(), session
    )
    if was_imported:
        response.status_code = 200
    return {"model": imported_model, "training_result": result_response}


@app.post("/api/models/{artifact_id}/register")
def register_model(artifact_id: str, response: Response, session: Session = Depends(get_session)):
    _, manifest = _load_registered_bundle(artifact_id)
    target = manifest["target"]
    dataset_manifest = _load_model_dataset_manifest(session, manifest["training_job"])
    _require_model_dataset_scopes(
        dataset_manifest,
        "personal_research_allowed",
        "derived_artifacts_allowed",
        "local_visualization_allowed",
    )
    rights_status = (
        _rights_display_status(dataset_manifest.get("license_review"))
        if dataset_manifest is not None
        else "synthetic_only_not_market_evidence"
    )
    with _model_registry_lock:
        existing = session.get(ModelRegistration, artifact_id)
        if existing is not None:
            if not _model_registration_matches_manifest(existing, manifest):
                raise HTTPException(
                    status_code=409, detail="registered model metadata does not match"
                )
            response.status_code = 200
            return {**_model_registration_payload(existing), "rights_status": rights_status}
        version = (
            session.scalar(
                select(func.max(ModelRegistration.registry_version)).where(
                    ModelRegistration.target == target
                )
            )
            or 0
        ) + 1
        registration = ModelRegistration(
            artifact_id=artifact_id,
            target=target,
            model_type=manifest["model_type"],
            bundle_version=manifest["model_version"],
            feature_columns=manifest["feature_columns"],
            validation_mse=manifest["validation_mse"],
            registry_version=version,
            provenance_verified=False,
            created_at=datetime.now(timezone.utc),
        )
        session.add(registration)
        session.commit()
        session.refresh(registration)
    response.status_code = 201
    return {**_model_registration_payload(registration), "rights_status": rights_status}


@app.get("/api/models")
def list_registered_models(
    limit: int = Query(default=100, ge=1, le=500), session: Session = Depends(get_session)
):
    registrations = session.scalars(
        select(ModelRegistration)
        .order_by(ModelRegistration.target, ModelRegistration.registry_version)
        .limit(limit)
    )
    models = []
    for registration in registrations:
        _, manifest = _load_registered_bundle(registration.artifact_id)
        if not _model_registration_matches_manifest(registration, manifest):
            raise HTTPException(status_code=409, detail="registered model metadata does not match")
        rights_status = _model_dataset_rights_display_status(session, manifest["training_job"])
        payload = {**_model_registration_payload(registration), "rights_status": rights_status}
        if rights_status not in {"affirmative", "synthetic_only_not_market_evidence"}:
            payload["validation_mse"] = None
        models.append(payload)
    return models


@app.get("/api/models/{artifact_id}/importance")
def get_model_importance(artifact_id: str, session: Session = Depends(get_session)):
    registration = session.get(ModelRegistration, artifact_id)
    if registration is None:
        raise HTTPException(status_code=404, detail="model is not registered")
    model, manifest = _load_registered_bundle(artifact_id)
    if not _model_registration_matches_manifest(registration, manifest):
        raise HTTPException(status_code=409, detail="registered model metadata does not match")
    dataset_manifest = _load_model_dataset_manifest(session, manifest["training_job"])
    _require_model_dataset_scopes(
        dataset_manifest,
        "personal_research_allowed",
        "derived_artifacts_allowed",
        "local_visualization_allowed",
    )
    try:
        method, features = model_feature_importance(model)
    except (RuntimeError, TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=409, detail="model importance is unavailable") from None
    if any(
        not isfinite(row[key])
        for row in features
        for key in ("value", "importance", "share")
    ):
        raise HTTPException(status_code=409, detail="model importance is invalid")
    return {
        "artifact_id": artifact_id,
        "target": registration.target,
        "model_type": registration.model_type,
        "provenance_verified": False,
        "method": method,
        "features": features,
    }


@app.post("/api/models/{artifact_id}/activate")
def activate_model(artifact_id: str, session: Session = Depends(get_session)):
    _, manifest = _load_registered_bundle(artifact_id)
    dataset_manifest = _load_model_dataset_manifest(session, manifest["training_job"])
    _require_model_dataset_scopes(dataset_manifest, "personal_research_allowed")
    with _model_registry_lock:
        registration = session.get(ModelRegistration, artifact_id)
        if registration is None:
            raise HTTPException(status_code=404, detail="model is not registered")
        if not _model_registration_matches_manifest(registration, manifest):
            raise HTTPException(status_code=409, detail="registered model metadata does not match")
        current = session.scalar(
            select(ModelActivation)
            .where(ModelActivation.target == registration.target)
            .order_by(ModelActivation.id.desc())
            .limit(1)
        )
        if current is None or current.artifact_id != artifact_id:
            session.add(
                ModelActivation(
                    target=registration.target,
                    artifact_id=artifact_id,
                    created_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
            current = session.scalar(
                select(ModelActivation)
                .where(ModelActivation.target == registration.target)
                .order_by(ModelActivation.id.desc())
                .limit(1)
            )
    return {
        "target": current.target,
        "artifact_id": current.artifact_id,
        "registry_version": registration.registry_version,
        "provenance_verified": False,
        "activated_at": current.created_at,
    }


@app.get("/api/models/active")
def list_active_models(session: Session = Depends(get_session)):
    latest_activation = select(func.max(ModelActivation.id)).group_by(ModelActivation.target)
    rows = session.execute(
        select(ModelActivation, ModelRegistration)
        .join(ModelRegistration, ModelActivation.artifact_id == ModelRegistration.artifact_id)
        .where(ModelActivation.id.in_(latest_activation))
        .order_by(ModelActivation.target)
    )
    active_models = []
    for activation, registration in rows:
        _, manifest = _load_registered_bundle(registration.artifact_id)
        if activation.target != registration.target or not _model_registration_matches_manifest(
            registration, manifest
        ):
            raise HTTPException(status_code=409, detail="registered model metadata does not match")
        rights_status = _model_dataset_rights_display_status(session, manifest["training_job"])
        active_models.append(
            {
                "target": activation.target,
                "artifact_id": registration.artifact_id,
                "registry_version": registration.registry_version,
                "model_type": registration.model_type,
                "bundle_version": registration.bundle_version,
                "provenance_verified": False,
                "rights_status": rights_status,
                "activated_at": activation.created_at,
            }
        )
    return active_models


@app.post("/api/models/{artifact_id}/predict")
def predict_with_model(
    artifact_id: str, payload: InferenceRequest, session: Session = Depends(get_session)
):
    if not re.fullmatch(r"[0-9a-f]{64}", artifact_id):
        raise HTTPException(status_code=422, detail="artifact ID must be a SHA-256 digest")
    registration = session.get(ModelRegistration, artifact_id)
    if registration is None:
        raise HTTPException(status_code=404, detail="model is not registered")
    model, manifest = _load_registered_bundle(artifact_id)
    if not _model_registration_matches_manifest(registration, manifest):
        raise HTTPException(status_code=409, detail="registered model metadata does not match")
    model_dataset_manifest = _load_model_dataset_manifest(session, manifest["training_job"])
    _require_model_dataset_scopes(
        model_dataset_manifest,
        "personal_research_allowed",
        "derived_artifacts_allowed",
        "local_visualization_allowed",
    )
    if payload.universe_id is None:
        eligible_symbols = payload.eligible_symbols or []
        eligibility_source = payload.eligibility_source or ""
        universe_snapshot = None
    else:
        eligible_symbols = list(default_etf_symbols_for_session(payload.as_of))
        eligibility_source = DEFAULT_ETF_ELIGIBILITY_SOURCE
        universe_snapshot = default_etf_universe_snapshot()

    try:
        market_symbol = _symbol(manifest["training_job"]["strategy"]["market_symbol"])
        sessions = xnys_sessions(payload.as_of - timedelta(days=365), payload.as_of)
        if len(sessions) < 200:
            raise ValueError("insufficient calendar history")
        history_start = sessions[-200]
        bars = []
        symbols = sorted(set(eligible_symbols) | {market_symbol})
        with ParquetMarketDataStore(Settings.from_env().market_data_dir / "market.duckdb") as store:
            bars, data_availability, _ = _select_signal_history(
                store,
                set(symbols),
                history_start,
                payload.as_of,
                payload.as_of,
                payload.availability_policy,
                payload.signal_cutoff_time,
            )
        if any(
            not _stored_bar_allows_v2_scopes(
                bar,
                "personal_research_allowed",
                "source_retention_allowed",
                "derived_artifacts_allowed",
                "local_visualization_allowed",
            )
            for bar in bars
        ):
            raise HTTPException(
                status_code=403,
                detail="input market data does not affirm local personal research",
            )
        predictions = infer_five_session_returns(
            model,
            bars,
            payload.as_of,
            eligible_symbols,
            market_symbol,
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(
            status_code=422,
            detail="complete point-in-time data is unavailable for the requested universe",
        ) from None

    result = {
        "artifact_id": artifact_id,
        "model_type": manifest["model_type"],
        "model_version": manifest["model_version"],
        "target": manifest["target"],
        "signal_session": payload.as_of,
        "market_symbol": market_symbol,
        "eligibility_source": eligibility_source,
        "eligibility_source_verified": False,
        "data_freshness_verified": False,
        "data_availability": {
            "policy": payload.availability_policy,
            **data_availability,
        },
        "provenance_verified": False,
        "forecast_only": True,
        "orders_created": False,
        "predictions": [
            {
                "symbol": row["symbol"],
                "expected_absolute_return_5d": row["expected_absolute_return_5d"],
            }
            for row in predictions.iter_rows(named=True)
        ],
    }
    if universe_snapshot is not None:
        result["universe_snapshot"] = universe_snapshot
    return result


STATIC_DIR = (
    Path(
        os.environ.get(
            "QUANTLAB_STATIC_DIR",
            Path(__file__).resolve().parents[3] / "apps" / "web" / "out",
        )
    )
    .expanduser()
    .resolve()
)
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="web")
