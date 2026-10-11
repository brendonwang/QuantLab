import os
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Any

from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from quantlab_core import ParquetMarketDataStore, TiingoMarketDataProvider, ingest_daily
from quantlab_core.market_data import _symbol
from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, create_engine, func, select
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
    _ensure_database(Settings.from_env())
    yield


app = FastAPI(title="QuantLab API", lifespan=lifespan)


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
