import os
import re
import subprocess
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Literal

import polars as pl
from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator
from quantlab_core import (
    BacktestArtifactStore,
    ParquetMarketDataStore,
    TiingoMarketDataProvider,
    TransactionCostModel,
    analyze_backtest,
    build_point_in_time_features,
    build_rebalance_events,
    ingest_daily,
    is_xnys_session,
    momentum_baseline_predictions,
    next_xnys_session,
    previous_xnys_session,
    run_historical_backtest,
    xnys_sessions,
)
from quantlab_core.market_data import _symbol
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

from app.config import Settings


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
    trials: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    selected_validation_mse: Mapped[float | None] = mapped_column(Float)
    code_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    shared_core_version: Mapped[str] = mapped_column(String(32), nullable=False)
    artifact_id: Mapped[str | None] = mapped_column(String(64))
    failure_code: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BacktestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy_id: int = Field(gt=0, strict=True)
    start: date
    end: date
    initial_cash: float = Field(gt=0, allow_inf_nan=False, strict=True)
    participation_rate: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    commission_bps: float = Field(ge=0, allow_inf_nan=False, strict=True)
    slippage_bps: float = Field(ge=0, allow_inf_nan=False, strict=True)


class ExperimentTrial(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settings: dict[str, Any]
    validation_mse: float = Field(ge=0, allow_inf_nan=False, strict=True)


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


class ExperimentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "failed"]
    model: Literal["momentum_baseline", "ridge", "lightgbm"]
    target: Literal["absolute_five_session_open_to_open_return"]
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
    failure_code: (
        Literal[
            "data_unavailable",
            "insufficient_samples",
            "training_error",
            "validation_error",
        ]
        | None
    ) = None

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
        if len(purge_sessions) - 1 < 6:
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


class ExperimentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    verification_status: Literal["unverified"] = "unverified"
    id: int
    status: str
    model: str
    target: str
    train_start: date
    train_end: date
    validation_start: date
    validation_end: date
    seed: int
    model_settings: dict[str, Any]
    trials: list[dict[str, Any]]
    selected_validation_mse: float | None
    code_revision: str
    shared_core_version: str
    artifact_id: str | None
    failure_code: str | None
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
    name: str
    description: str | None
    config: dict[str, Any]
    archived: bool


_engines: dict[str, Any] = {}
_migrated_databases: set[str] = set()
_database_lock = Lock()
_worker: Thread | None = None
_worker_stop: Event | None = None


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
    engine = _ensure_database(Settings.from_env())
    with Session(engine) as session:
        yield session


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _worker, _worker_stop
    _ensure_database(Settings.from_env())
    with Session(_engines[str(Settings.from_env().database_path)]) as session:
        now = datetime.now(timezone.utc)
        for job in session.scalars(select(BacktestJob).where(BacktestJob.status == "running")):
            job.status, job.finished_at, job.error = "failed", now, "interrupted by restart"
        session.commit()
    _worker_stop = Event()
    _worker = Thread(target=_backtest_worker, args=(_worker_stop,), name="backtest-worker")
    _worker.start()
    yield
    _worker_stop.set()
    _worker.join()
    _worker = _worker_stop = None


app = FastAPI(title="QuantLab API", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_error_response(_: Request, error: RequestValidationError):
    # Pydantic's default 422 body echoes the submitted input, which may contain credentials.
    details = [
        {key: item[key] for key in ("loc", "msg", "type") if key in item} for item in error.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": details})


def _code_revision() -> str:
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
    if not isinstance(config, dict) or set(config) - {
        "eligibility_source",
        "eligible_symbols_by_session",
        "threshold",
        "max_weight",
    }:
        raise ValueError("invalid baseline strategy configuration")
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
        for key, values in raw_membership.items():
            if not isinstance(key, str) or date.fromisoformat(key).isoformat() != key:
                raise ValueError
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise ValueError
            normalized = [_symbol(value) for value in values]
            if len(normalized) != len(set(normalized)):
                raise ValueError
            membership[key] = normalized
        threshold = config.get("threshold", 0.0)
        max_weight = config.get("max_weight", 0.20)
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not isfinite(threshold)
            or isinstance(max_weight, bool)
            or not isinstance(max_weight, (int, float))
            or not isfinite(max_weight)
            or not 0 < max_weight <= 1
        ):
            raise ValueError
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ValueError("invalid baseline strategy configuration") from None
    return {
        "eligibility_source": source,
        "eligible_symbols_by_session": membership,
        "threshold": float(threshold),
        "max_weight": float(max_weight),
    }


def _execute_backtest(snapshot: dict[str, Any], settings: Settings) -> str:
    params = snapshot["parameters"]
    config = snapshot["strategy_config"]
    if not isinstance(config.get("eligibility_source"), str) or not config.get(
        "eligibility_source"
    ):
        raise ValueError("eligibility source required")
    raw_membership = config.get("eligible_symbols_by_session")
    if not isinstance(raw_membership, dict):
        raise ValueError("eligibility map required")
    start, end = date.fromisoformat(params["start"]), date.fromisoformat(params["end"])
    if start > end:
        raise ValueError("start must be on or before end")
    sessions = xnys_sessions(start, end)
    if not sessions:
        raise ValueError("requested range has no XNYS sessions")
    previous_session = previous_xnys_session(start)
    warmup_sessions = xnys_sessions(
        previous_session - timedelta(days=365), start - timedelta(days=1)
    )[-200:]
    feature_sessions = (*warmup_sessions, *sessions)
    data_end = next_xnys_session(end)
    membership = {}
    for session in feature_sessions:
        values = raw_membership.get(session.isoformat())
        if not isinstance(values, list):
            raise ValueError("missing eligibility session")
        membership[session] = tuple(_symbol(value) for value in values)
    symbols = {symbol for values in membership.values() for symbol in values} | {"SPY"}
    bars = []
    with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
        for symbol in sorted(symbols):
            bars.extend(store.get_daily(symbol, min(feature_sessions), data_end))
    by_symbol_session = {(bar.symbol, bar.session) for bar in bars}
    if any(
        (symbol, session) not in by_symbol_session
        for session in feature_sessions
        for symbol in membership[session]
    ):
        raise ValueError("eligible symbol bars missing")
    if any(("SPY", session) not in by_symbol_session for session in feature_sessions):
        raise ValueError("SPY bars missing")
    feature_bars = tuple(bar for bar in bars if bar.session <= end)
    features = build_point_in_time_features(feature_bars, membership)
    predictions = momentum_baseline_predictions(features).filter(
        pl.col("session").is_between(start, end, closed="both")
    )
    events = build_rebalance_events(
        predictions, start, end, config.get("threshold", 0.0), config.get("max_weight", 0.20)
    )
    if events:
        execution_end = max(event.execution_session for event in events)
    else:
        execution_end = max(sessions)
    selected_bars = tuple(bar for bar in bars if bar.session <= execution_end)
    result = run_historical_backtest(
        selected_bars,
        events,
        params["initial_cash"],
        TransactionCostModel(params["commission_bps"], params["slippage_bps"]),
        params["participation_rate"],
    )
    result = type(result)(
        tuple(s for s in result.daily if start <= s.session <= execution_end), result.final_ledger
    )
    performance = analyze_backtest(result, (b for b in selected_bars if b.symbol == "SPY"))
    return BacktestArtifactStore(settings.backtests_dir).write(
        result,
        performance,
        code_revision=_code_revision(),
        parameters={
            key: params[key]
            for key in ("initial_cash", "participation_rate", "commission_bps", "slippage_bps")
        },
        events=events,
        bars=selected_bars,
    )


def _backtest_worker(stop: Event) -> None:
    settings = Settings.from_env()
    engine = _ensure_database(settings)
    while not stop.is_set():
        with Session(engine) as session:
            job = session.scalar(
                select(BacktestJob)
                .where(BacktestJob.status == "queued")
                .order_by(BacktestJob.id)
                .limit(1)
            )
            if job is not None:
                job.status, job.started_at = "running", datetime.now(timezone.utc)
                session.commit()
                job_id, snapshot = job.id, job.snapshot
            else:
                job_id = None
        if job_id is None:
            stop.wait(0.2)
            continue
        try:
            artifact_id = _execute_backtest(snapshot, settings)
            status, error = "completed", None
        except Exception:
            artifact_id, status, error = (
                None,
                "failed",
                "backtest failed; check data and strategy configuration",
            )
        with Session(engine) as session:
            job = session.get(BacktestJob, job_id)
            if job is not None:
                job.status, job.finished_at, job.artifact_id, job.error = (
                    status,
                    datetime.now(timezone.utc),
                    artifact_id,
                    error,
                )
                session.commit()


def _bar_payload(bar):
    return {
        "symbol": bar.symbol,
        "session": bar.session,
        "open": bar.open,
        "high": bar.high,
        "low": bar.low,
        "close": bar.close,
        "volume": bar.volume,
        "provider": bar.provider,
        "license": bar.license,
        "adjusted_open": bar.adjusted_open,
        "adjusted_high": bar.adjusted_high,
        "adjusted_low": bar.adjusted_low,
        "adjusted_close": bar.adjusted_close,
        "adjusted_volume": bar.adjusted_volume,
        "dividend_cash": bar.dividend_cash,
        "split_factor": bar.split_factor,
    }


@app.get("/api/market-data/{symbol}")
def get_market_data(symbol: str, start: date, end: date):
    settings = Settings.from_env()
    try:
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            return [_bar_payload(bar) for bar in store.get_daily(symbol, start, end)]
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@app.post("/api/market-data/{symbol}/ingest")
def ingest_market_data(symbol: str, start: date, end: date):
    if start > end:
        raise HTTPException(status_code=422, detail="start must be on or before end")
    try:
        # Validate the symbol before checking credentials or opening storage.
        _symbol(symbol)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    token = os.environ.get("TIINGO_API_TOKEN")
    if not token or not token.strip():
        raise HTTPException(status_code=503, detail="market-data provider is not configured")
    settings = Settings.from_env()
    try:
        with ParquetMarketDataStore(settings.market_data_dir / "market.duckdb") as store:
            bars = ingest_daily(TiingoMarketDataProvider(token), store, symbol, start, end)
            return [_bar_payload(bar) for bar in bars]
    except Exception:
        raise HTTPException(status_code=503, detail="market-data ingestion failed") from None


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/strategies", response_model=list[StrategyOut])
def list_strategies(session: Session = Depends(get_session)):
    return session.scalars(
        select(Strategy).where(Strategy.archived.is_(False)).order_by(Strategy.id)
    ).all()


@app.get("/api/strategies/{strategy_id}", response_model=StrategyOut)
def get_strategy(strategy_id: int, session: Session = Depends(get_session)):
    strategy = session.get(Strategy, strategy_id)
    if strategy is None or strategy.archived:
        raise HTTPException(status_code=404, detail="strategy not found")
    return strategy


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
    return strategy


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
    return strategy


def _archive_strategy(strategy_id: int, session: Session) -> Strategy:
    strategy = session.get(Strategy, strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    strategy.archived = True
    session.commit()
    session.refresh(strategy)
    return strategy


@app.post("/api/strategies/{strategy_id}/archive", response_model=StrategyOut)
def archive_strategy(strategy_id: int, session: Session = Depends(get_session)):
    return _archive_strategy(strategy_id, session)


@app.delete("/api/strategies/{strategy_id}", response_model=StrategyOut)
def delete_strategy(strategy_id: int, session: Session = Depends(get_session)):
    return _archive_strategy(strategy_id, session)


@app.post("/api/experiments", response_model=ExperimentOut, status_code=201)
def create_experiment(payload: ExperimentCreate, session: Session = Depends(get_session)):
    experiment = ExperimentRun(
        **payload.model_dump(exclude={"trials"}),
        trials=[trial.model_dump() for trial in payload.trials],
        created_at=datetime.now(timezone.utc),
    )
    session.add(experiment)
    session.commit()
    session.refresh(experiment)
    return experiment


@app.get("/api/experiments", response_model=list[ExperimentOut])
def list_experiments(
    limit: int = Query(default=50, ge=1, le=100), session: Session = Depends(get_session)
):
    return session.scalars(
        select(ExperimentRun).order_by(ExperimentRun.id.desc()).limit(limit)
    ).all()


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
        snapshot={"parameters": params, "strategy_config": strategy_config},
        created_at=datetime.now(timezone.utc),
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return {"id": job.id, "status": job.status}


@app.get("/api/backtests")
def list_backtests(
    limit: int = Query(default=50, ge=1, le=100), session: Session = Depends(get_session)
):
    jobs = session.scalars(select(BacktestJob).order_by(BacktestJob.id.desc()).limit(limit)).all()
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
                "error": job.error,
                "artifact_id": job.artifact_id,
                "strategy_id": parameters.get("strategy_id"),
                "strategy_version": parameters.get("strategy_version"),
            }
        )
    return output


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
        "error": job.error,
        "artifact_id": job.artifact_id,
    }


def _completed_backtest_artifact(job: BacktestJob) -> dict[str, object]:
    if job.status != "completed" or job.artifact_id is None:
        raise HTTPException(status_code=409, detail="backtest result is not available")
    try:
        return BacktestArtifactStore(Settings.from_env().backtests_dir).read(job.artifact_id)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(status_code=500, detail="backtest result is unavailable") from None


@app.get("/api/backtests/{job_id}/result")
def get_backtest_result(job_id: int, session: Session = Depends(get_session)):
    job = session.get(BacktestJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="backtest job not found")
    return _completed_backtest_artifact(job)


@app.get("/api/backtests/{job_id}/export")
def export_backtest(job_id: int, session: Session = Depends(get_session)):
    job = session.get(BacktestJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="backtest job not found")
    return JSONResponse(
        content=_completed_backtest_artifact(job),
        headers={"Content-Disposition": f'attachment; filename="quantlab-backtest-{job.id}.json"'},
    )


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
