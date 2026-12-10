"""Local Parquet persistence and DuckDB queries for daily bars."""

import fcntl
import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock, get_ident
from typing import Iterable

import duckdb

from .market_data import CorporateActionEvent, DailyOHLCV, _symbol

_active_market_data_stores: set[tuple[int, Path]] = set()
_active_market_data_stores_lock = Lock()
_REVISION_KEY_BATCH_SIZE = 500


def _bar_payload(bar: DailyOHLCV, *, include_retrieved_at: bool = True) -> dict[str, object]:
    """Serialize a bar without changing the deterministic backtest fingerprint."""
    payload: dict[str, object] = {
        "symbol": bar.symbol,
        "session": bar.session.isoformat(),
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
        "rights_review_json": bar.rights_review_json,
        "data_origin": bar.data_origin,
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
        "synthetic_provenance_json": bar.synthetic_provenance_json,
    }
    if include_retrieved_at:
        payload["retrieved_at"] = (
            bar.retrieved_at.isoformat() if bar.retrieved_at is not None else None
        )
    return payload


def _bar_json(bar: DailyOHLCV) -> str:
    return json.dumps(_bar_payload(bar), sort_keys=True, separators=(",", ":"))


def _bar_content_sha256(bar: DailyOHLCV) -> str:
    content = json.dumps(
        _bar_payload(bar, include_retrieved_at=False), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _tombstone_content_sha256(symbol: str, session: date, received_at: datetime) -> str:
    """Identify an observed deletion independently from the deleted bar content."""
    if (
        not isinstance(session, date)
        or isinstance(session, datetime)
        or not isinstance(received_at, datetime)
        or received_at.tzinfo is None
        or received_at.utcoffset() is None
    ):
        raise ValueError("tombstone received_at must be timezone-aware")
    canonical = "\n".join(
        (
            _symbol(symbol),
            session.isoformat(),
            received_at.astimezone(timezone.utc).isoformat(),
            "tombstone-v1",
        )
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _bar_from_payload(payload: str) -> DailyOHLCV:
    try:
        values = json.loads(payload)
        if not isinstance(values, dict):
            raise ValueError
        retrieved_at = values.get("retrieved_at")
        events = values.get("corporate_action_events", [])
        if not isinstance(events, list):
            raise ValueError
        corporate_action_events = tuple(
            CorporateActionEvent(
                event["event_id"],
                event["action_type"],
                date.fromisoformat(event["process_date"]),
                date.fromisoformat(event["effective_date"]),
                event["record_sha256"],
            )
            for event in events
        )
        return DailyOHLCV(
            symbol=values["symbol"],
            session=date.fromisoformat(values["session"]),
            open=values["open"],
            high=values["high"],
            low=values["low"],
            close=values["close"],
            volume=values["volume"],
            provider=values["provider"],
            license=values["license"],
            adjusted_open=values.get("adjusted_open"),
            adjusted_high=values.get("adjusted_high"),
            adjusted_low=values.get("adjusted_low"),
            adjusted_close=values.get("adjusted_close"),
            adjusted_volume=values.get("adjusted_volume"),
            dividend_cash=values.get("dividend_cash", 0),
            split_factor=values.get("split_factor", 1),
            rights_review_json=values.get("rights_review_json"),
            data_origin=values.get("data_origin", "unspecified"),
            corporate_actions_status=values.get("corporate_actions_status", "unknown"),
            corporate_action_events=corporate_action_events,
            synthetic_provenance_json=values.get("synthetic_provenance_json"),
            retrieved_at=(datetime.fromisoformat(retrieved_at) if retrieved_at else None),
        )
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError("invalid daily bar revision payload") from error


def _bar_from_row(row: tuple[object, ...]) -> DailyOHLCV:
    return DailyOHLCV(
        *row[:-3],
        retrieved_at=row[-3],
        corporate_action_events=tuple(
            CorporateActionEvent(
                event["event_id"],
                event["action_type"],
                date.fromisoformat(event["process_date"]),
                date.fromisoformat(event["effective_date"]),
                event["record_sha256"],
            )
            for event in json.loads(row[-2] or "[]")
        ),
        synthetic_provenance_json=row[-1],
    )


_DAILY_BAR_COLUMNS = """symbol, session, open, high, low, close, volume, provider, license,
    adjusted_open, adjusted_high, adjusted_low, adjusted_close, adjusted_volume,
    dividend_cash, split_factor, rights_review_json, data_origin,
    corporate_actions_status, retrieved_at, corporate_action_events,
    synthetic_provenance_json"""


def _sync_path(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _link_or_copy(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


class ParquetMarketDataStore:
    """Store daily bars in a local DuckDB catalog backed by Parquet."""

    def __init__(self, database: str | Path) -> None:
        path = Path(database).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._parquet_path = path.with_suffix(".parquet")
        self._journal_path = self._parquet_path.with_suffix(".parquet.journal")
        self._backup_path = self._parquet_path.with_suffix(".parquet.previous")
        self._lock_key = (get_ident(), path)
        with _active_market_data_stores_lock:
            if self._lock_key in _active_market_data_stores:
                raise RuntimeError(
                    "nested market-data store opens for the same database are not supported"
                )
        self._lock_file = None
        self._lock_key_registered = False
        lock_path = path.with_name(f"{path.name}.lock")
        # Opening reconciles DuckDB with Parquet, so serialize the full store lifetime.
        descriptor = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            lock_stat = os.fstat(descriptor)
            if not stat.S_ISREG(lock_stat.st_mode) or lock_stat.st_nlink != 1:
                raise RuntimeError(f"refusing unsafe market-data lock file: {lock_path}")
            self._lock_file = os.fdopen(descriptor, "a+b")
            descriptor = -1
            fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX)
            with _active_market_data_stores_lock:
                _active_market_data_stores.add(self._lock_key)
            self._lock_key_registered = True
        except Exception:
            if descriptor >= 0:
                os.close(descriptor)
            self._release_lock()
            raise
        try:
            self._connection = duckdb.connect(str(path))
        except Exception:
            self._release_lock()
            raise
        try:
            self._connection.execute("BEGIN TRANSACTION")
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS market_data_snapshot_state AS
                   SELECT 0::BIGINT AS snapshot_generation"""
            )
            committed_snapshot = self._recover_snapshot(defer_committed=True)
            had_table = self._connection.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = 'daily_bars'"
            ).fetchone()[0]
            empty_table = (
                had_table
                and not self._connection.execute("SELECT 1 FROM daily_bars LIMIT 1").fetchone()
            )
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS daily_bars (
                    symbol VARCHAR NOT NULL, session DATE NOT NULL,
                    open DOUBLE NOT NULL, high DOUBLE NOT NULL, low DOUBLE NOT NULL,
                    close DOUBLE NOT NULL, volume DOUBLE NOT NULL,
                    provider VARCHAR NOT NULL, license VARCHAR NOT NULL,
                    adjusted_open DOUBLE, adjusted_high DOUBLE, adjusted_low DOUBLE,
                    adjusted_close DOUBLE, adjusted_volume DOUBLE,
                    dividend_cash DOUBLE NOT NULL DEFAULT 0,
                    split_factor DOUBLE NOT NULL DEFAULT 1,
                    rights_review_json VARCHAR,
                    data_origin VARCHAR NOT NULL DEFAULT 'unspecified',
                    corporate_actions_status VARCHAR NOT NULL DEFAULT 'unknown',
                    corporate_action_events VARCHAR NOT NULL DEFAULT '[]',
                    synthetic_provenance_json VARCHAR,
                    retrieved_at TIMESTAMPTZ,
                    PRIMARY KEY (symbol, session)
                )"""
            )
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS daily_bar_revisions (
                    revision_id BIGINT NOT NULL,
                    symbol VARCHAR NOT NULL,
                    session DATE NOT NULL,
                    revision_type VARCHAR NOT NULL,
                    bar_json VARCHAR NOT NULL,
                    recorded_at TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
                    PRIMARY KEY (revision_id)
                )"""
            )
            # shortcut: Parquet-only recovery loses revisions; mirror this if that becomes required.
            self._connection.execute(
                """CREATE INDEX IF NOT EXISTS daily_bar_revisions_symbol_session_revision_id
                   ON daily_bar_revisions(symbol, session, revision_id)"""
            )
            # shortcut: Parquet-only recovery loses observations because the append-only
            # receipt log is DuckDB-only; retain this limitation until Parquet can carry it.
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS daily_bar_observations (
                    observation_id BIGINT NOT NULL,
                    symbol VARCHAR NOT NULL,
                    session DATE NOT NULL,
                    retrieved_at TIMESTAMPTZ NOT NULL,
                    content_sha256 VARCHAR NOT NULL,
                    bar_json VARCHAR NOT NULL,
                    recorded_at TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
                    PRIMARY KEY (observation_id)
                )"""
            )
            self._connection.execute(
                """CREATE INDEX IF NOT EXISTS daily_bar_observations_symbol_session_retrieved_at
                   ON daily_bar_observations(symbol, session, retrieved_at, observation_id)"""
            )
            columns = {
                row[1]
                for row in self._connection.execute("PRAGMA table_info('daily_bars')").fetchall()
            }
            for name, kind, default in (
                ("adjusted_open", "DOUBLE", ""),
                ("adjusted_high", "DOUBLE", ""),
                ("adjusted_low", "DOUBLE", ""),
                ("adjusted_close", "DOUBLE", ""),
                ("adjusted_volume", "DOUBLE", ""),
                ("dividend_cash", "DOUBLE", "DEFAULT 0"),
                ("split_factor", "DOUBLE", "DEFAULT 1"),
                ("rights_review_json", "VARCHAR", ""),
                ("data_origin", "VARCHAR", "DEFAULT 'unspecified'"),
                ("corporate_actions_status", "VARCHAR", "DEFAULT 'unknown'"),
                ("corporate_action_events", "VARCHAR", "DEFAULT '[]'"),
                ("synthetic_provenance_json", "VARCHAR", ""),
                ("retrieved_at", "TIMESTAMPTZ", ""),
            ):
                if name not in columns:
                    self._connection.execute(
                        f"ALTER TABLE daily_bars ADD COLUMN {name} {kind} {default}"
                    )
            if (
                not committed_snapshot
                and (not had_table or empty_table)
                and self._parquet_path.exists()
            ):
                parquet = str(self._parquet_path).replace("'", "''")
                snapshot_columns = {
                    row[0]
                    for row in self._connection.execute(
                        f"DESCRIBE SELECT * FROM read_parquet('{parquet}')"
                    ).fetchall()
                }
                fields = (
                    "symbol",
                    "session",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "provider",
                    "license",
                    "adjusted_open",
                    "adjusted_high",
                    "adjusted_low",
                    "adjusted_close",
                    "adjusted_volume",
                    "dividend_cash",
                    "split_factor",
                    "rights_review_json",
                    "data_origin",
                    "corporate_actions_status",
                    "corporate_action_events",
                    "synthetic_provenance_json",
                    "retrieved_at",
                )
                defaults = {
                    "adjusted_open": "NULL",
                    "adjusted_high": "NULL",
                    "adjusted_low": "NULL",
                    "adjusted_close": "NULL",
                    "adjusted_volume": "NULL",
                    "dividend_cash": "0",
                    "split_factor": "1",
                    "rights_review_json": "NULL",
                    "data_origin": "'unspecified'",
                    "corporate_actions_status": "'unknown'",
                    "corporate_action_events": "'[]'",
                    "synthetic_provenance_json": "NULL",
                    "retrieved_at": "NULL",
                }
                select_fields = ", ".join(
                    field if field in snapshot_columns else defaults[field] for field in fields
                )
                self._connection.execute(
                    f"INSERT INTO daily_bars SELECT {select_fields} FROM read_parquet('{parquet}')"
                )
            self._connection.execute(
                """UPDATE daily_bars SET data_origin = 'unspecified'
                   WHERE data_origin IN ('provider_api', 'operator_csv', 'synthetic_generated')
                     AND (provider IS NULL OR trim(provider) = ''
                          OR license IS NULL OR trim(license) = '')"""
            )
            self._connection.execute("COMMIT")
        except Exception:
            try:
                self._connection.execute("ROLLBACK")
            except Exception:
                pass
            try:
                self._connection.close()
            finally:
                self._release_lock()
            raise
        try:
            self._write_snapshot()
            self._clear_snapshot_journal()
        except Exception:
            try:
                self._connection.close()
            finally:
                self._release_lock()
            raise

    def close(self) -> None:
        try:
            self._connection.close()
        finally:
            self._release_lock()

    def _release_lock(self) -> None:
        lock_file = self._lock_file
        self._lock_file = None
        if self._lock_key_registered:
            with _active_market_data_stores_lock:
                _active_market_data_stores.discard(self._lock_key)
            self._lock_key_registered = False
        if lock_file is not None:
            lock_file.close()

    def __enter__(self) -> "ParquetMarketDataStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def put(self, bars: Iterable[DailyOHLCV]) -> None:
        self._put(tuple(bars))

    def _load_bars_for_keys(
        self, keys: Iterable[tuple[str, date]]
    ) -> dict[tuple[str, date], DailyOHLCV]:
        normalized = tuple(keys)
        if not normalized:
            return {}
        rows = []
        for offset in range(0, len(normalized), _REVISION_KEY_BATCH_SIZE):
            batch = normalized[offset : offset + _REVISION_KEY_BATCH_SIZE]
            predicate = " OR ".join("(symbol = ? AND session = ?)" for _ in batch)
            parameters = [value for key in batch for value in key]
            rows.extend(
                self._connection.execute(
                    f"SELECT {_DAILY_BAR_COLUMNS} FROM daily_bars WHERE {predicate}", parameters
                ).fetchall()
            )
        bars = (_bar_from_row(row) for row in rows)
        return {(bar.symbol, bar.session): bar for bar in bars}

    def _load_bars_for_range(
        self, replacement: tuple[str, date, date]
    ) -> dict[tuple[str, date], DailyOHLCV]:
        rows = self._connection.execute(
            f"""SELECT {_DAILY_BAR_COLUMNS} FROM daily_bars
                WHERE symbol = ? AND session BETWEEN ? AND ?""",
            replacement,
        ).fetchall()
        bars = (_bar_from_row(row) for row in rows)
        return {(bar.symbol, bar.session): bar for bar in bars}

    @staticmethod
    def _merged_bar(existing: DailyOHLCV, incoming: DailyOHLCV) -> DailyOHLCV:
        merged = replace(
            incoming,
            adjusted_open=(
                incoming.adjusted_open
                if incoming.adjusted_open is not None
                else existing.adjusted_open
            ),
            adjusted_high=(
                incoming.adjusted_high
                if incoming.adjusted_high is not None
                else existing.adjusted_high
            ),
            adjusted_low=(
                incoming.adjusted_low
                if incoming.adjusted_low is not None
                else existing.adjusted_low
            ),
            adjusted_close=(
                incoming.adjusted_close
                if incoming.adjusted_close is not None
                else existing.adjusted_close
            ),
            adjusted_volume=(
                incoming.adjusted_volume
                if incoming.adjusted_volume is not None
                else existing.adjusted_volume
            ),
            rights_review_json=(
                incoming.rights_review_json
                if incoming.rights_review_json is not None
                else existing.rights_review_json
            ),
            data_origin=(
                existing.data_origin
                if incoming.data_origin == "unspecified"
                else incoming.data_origin
            ),
            retrieved_at=None,
        )
        changed = _bar_payload(existing, include_retrieved_at=False) != _bar_payload(
            merged, include_retrieved_at=False
        )
        return replace(
            merged,
            retrieved_at=(
                incoming.retrieved_at
                if incoming.retrieved_at is not None or changed
                else existing.retrieved_at
            ),
        )

    def _record_revisions(
        self,
        previous: dict[tuple[str, date], DailyOHLCV],
        current: dict[tuple[str, date], DailyOHLCV],
    ) -> None:
        rows: list[tuple[int, str, date, str, str]] = []
        for key, old_bar in sorted(previous.items()):
            new_bar = current.get(key)
            old_content = _bar_payload(old_bar, include_retrieved_at=False)
            new_content = (
                _bar_payload(new_bar, include_retrieved_at=False) if new_bar is not None else None
            )
            if new_content is not None and old_content == new_content:
                continue
            revision_type = "superseded" if new_bar is not None else "deleted"
            rows.append((0, old_bar.symbol, old_bar.session, revision_type, _bar_json(old_bar)))
        if not rows:
            return
        next_id = self._connection.execute(
            "SELECT COALESCE(MAX(revision_id), 0) + 1 FROM daily_bar_revisions"
        ).fetchone()[0]
        self._connection.executemany(
            """INSERT INTO daily_bar_revisions
               (revision_id, symbol, session, revision_type, bar_json)
               VALUES (?, ?, ?, ?, ?)""",
            [
                (next_id + offset, symbol, session, revision_type, bar_json)
                for offset, (_, symbol, session, revision_type, bar_json) in enumerate(rows)
            ],
        )

    def _record_observations(self, records: Iterable[DailyOHLCV]) -> None:
        rows = [
            (
                0,
                bar.symbol,
                bar.session,
                bar.retrieved_at,
                _bar_content_sha256(bar),
                _bar_json(bar),
            )
            for bar in records
            if bar.retrieved_at is not None
        ]
        if not rows:
            return
        next_id = self._connection.execute(
            "SELECT COALESCE(MAX(observation_id), 0) + 1 FROM daily_bar_observations"
        ).fetchone()[0]
        self._connection.executemany(
            """INSERT INTO daily_bar_observations
               (observation_id, symbol, session, retrieved_at, content_sha256, bar_json)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (next_id + offset, symbol, session, retrieved_at, content_sha256, bar_json)
                for offset, (
                    _,
                    symbol,
                    session,
                    retrieved_at,
                    content_sha256,
                    bar_json,
                ) in enumerate(rows)
            ],
        )

    def get_daily_revisions(
        self, symbol: str, start: date, end: date
    ) -> tuple[dict[str, object], ...]:
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")
        rows = self._connection.execute(
            """SELECT revision_id, symbol, session, revision_type, bar_json, recorded_at
               FROM daily_bar_revisions
               WHERE symbol = ? AND session BETWEEN ? AND ?
               ORDER BY revision_id""",
            [ticker, start, end],
        ).fetchall()
        return tuple(
            {
                "revision_id": row[0],
                "symbol": row[1],
                "session": row[2],
                "revision_type": row[3],
                "bar": _bar_from_payload(row[4]),
                "recorded_at": row[5],
            }
            for row in rows
        )

    def get_daily_observations(
        self, symbol: str, start: date, end: date
    ) -> tuple[dict[str, object], ...]:
        """Return timestamped provider receipts without changing the current-bar projection.

        Results are ordered by ``retrieved_at`` and ``observation_id``. Each mapping contains
        ``observation_id``, ``symbol``, ``session``, ``retrieved_at`` (provider receipt time),
        ``content_sha256`` (the snapshot digest excluding ``retrieved_at``), ``bar`` (the full
        snapshot), and ``recorded_at`` (the local append time).
        """
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")
        rows = self._connection.execute(
            """SELECT observation_id, symbol, session, retrieved_at, content_sha256,
                      bar_json, recorded_at
               FROM daily_bar_observations
               WHERE symbol = ? AND session BETWEEN ? AND ?
               ORDER BY retrieved_at, observation_id""",
            [ticker, start, end],
        ).fetchall()
        return tuple(
            {
                "observation_id": row[0],
                "symbol": row[1],
                "session": row[2],
                "retrieved_at": row[3],
                "content_sha256": row[4],
                "bar": _bar_from_payload(row[5]),
                "recorded_at": row[6],
            }
            for row in rows
        )

    def get_daily_observations_as_of(
        self, symbol: str, start: date, end: date, cutoff: datetime
    ) -> tuple[dict[str, object], ...]:
        """Select the latest explicit receipt for each session no later than ``cutoff``."""
        if not isinstance(cutoff, datetime) or cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("cutoff must be a timezone-aware datetime")
        cutoff_utc = cutoff.astimezone(timezone.utc)
        selected = {}
        for item in self.get_daily_observations(symbol, start, end):
            if item["retrieved_at"] <= cutoff_utc:
                selected[item["session"]] = item
        return tuple(selected[session] for session in sorted(selected))

    def replace_range(
        self,
        symbol: str,
        start: date,
        end: date,
        bars: Iterable[DailyOHLCV],
        *,
        require_matching_provenance: bool = False,
    ) -> None:
        ticker = _symbol(symbol)
        if (
            not isinstance(start, date)
            or isinstance(start, datetime)
            or not isinstance(end, date)
            or isinstance(end, datetime)
            or start > end
        ):
            raise ValueError("start and end must be dates with start <= end")
        records = tuple(bars)
        if any(
            not isinstance(bar, DailyOHLCV)
            or bar.symbol != ticker
            or not start <= bar.session <= end
            for bar in records
        ):
            raise ValueError("replacement bars must match the symbol and range")
        self._put(
            records, (ticker, start, end), require_matching_provenance=require_matching_provenance
        )

    def _put(
        self,
        records: tuple[DailyOHLCV, ...],
        replacement: tuple[str, date, date] | None = None,
        *,
        require_matching_provenance: bool = False,
    ) -> None:
        keys = [(bar.symbol, bar.session) for bar in records]
        if len(keys) != len(set(keys)):
            raise ValueError("bars must have unique symbol/session pairs")
        if not records and replacement is None:
            return
        observation_keys = {key for key, bar in zip(keys, records) if bar.retrieved_at is not None}
        if self._journal_path.exists():
            self._recover_snapshot()
        previous = (
            self._load_bars_for_range(replacement)
            if replacement is not None
            else self._load_bars_for_keys((bar.symbol, bar.session) for bar in records)
        )
        incoming = {(bar.symbol, bar.session): bar for bar in records}
        current = (
            incoming
            if replacement is not None
            else {
                key: self._merged_bar(previous[key], bar) if key in previous else bar
                for key, bar in incoming.items()
            }
        )
        if replacement is None:
            records = tuple(current[key] for key in keys)
        observation_records = tuple(current[key] for key in keys if key in observation_keys)
        rows = [
            (
                b.symbol,
                b.session,
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.provider,
                b.license,
                b.adjusted_open,
                b.adjusted_high,
                b.adjusted_low,
                b.adjusted_close,
                b.adjusted_volume,
                b.dividend_cash,
                b.split_factor,
                b.rights_review_json,
                b.data_origin,
                b.corporate_actions_status,
                json.dumps(
                    [
                        {
                            "event_id": event.event_id,
                            "action_type": event.action_type,
                            "process_date": event.process_date.isoformat(),
                            "effective_date": event.effective_date.isoformat(),
                            "record_sha256": event.record_sha256,
                        }
                        for event in b.corporate_action_events
                    ],
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                b.synthetic_provenance_json,
                b.retrieved_at,
            )
            for b in records
        ]
        self._connection.execute("BEGIN TRANSACTION")
        try:
            if require_matching_provenance:
                stored_sources = self._connection.execute(
                    """SELECT DISTINCT provider, license, data_origin,
                                      synthetic_provenance_json FROM daily_bars
                       WHERE symbol = ? AND session BETWEEN ? AND ?""",
                    replacement,
                ).fetchall()
                incoming_sources = {
                    (bar.provider, bar.license, bar.data_origin, bar.synthetic_provenance_json)
                    for bar in records
                }
                if set(stored_sources) != incoming_sources:
                    raise ValueError(
                        "stored bar provenance conflicts with incoming replacement range"
                    )
                stored_keys = {
                    (symbol, session)
                    for symbol, session in self._connection.execute(
                        """SELECT symbol, session FROM daily_bars
                           WHERE symbol = ? AND session BETWEEN ? AND ?""",
                        replacement,
                    ).fetchall()
                }
                incoming_keys = {(bar.symbol, bar.session) for bar in records}
                if not stored_keys.issubset(incoming_keys):
                    raise ValueError("incoming replacement range omits existing stored sessions")
            if rows:
                self._connection.execute(
                    "CREATE TEMP TABLE incoming AS SELECT * FROM daily_bars LIMIT 0"
                )
                try:
                    self._connection.executemany(
                        "INSERT INTO incoming VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    if replacement is None or require_matching_provenance:
                        conflict = self._connection.execute(
                            """SELECT 1 FROM incoming i JOIN daily_bars d USING (symbol, session)
                               WHERE i.provider IS DISTINCT FROM d.provider
                                  OR i.license IS DISTINCT FROM d.license
                                  OR (
                                      i.data_origin <> 'unspecified'
                                      AND d.data_origin <> 'unspecified'
                                      AND i.data_origin IS DISTINCT FROM d.data_origin
                                  )
                                  OR (
                                      (
                                          (i.provider = 'synthetic'
                                           AND i.data_origin = 'synthetic_generated')
                                          OR (d.provider = 'synthetic'
                                              AND d.data_origin = 'synthetic_generated')
                                      )
                                      AND i.synthetic_provenance_json
                                          IS DISTINCT FROM d.synthetic_provenance_json
                                  ) LIMIT 1"""
                        ).fetchone()
                        if conflict:
                            raise ValueError(
                                "stored bar provenance conflicts with incoming symbol/session pair"
                            )
                    if replacement is not None:
                        self._connection.execute(
                            "DELETE FROM daily_bars WHERE symbol = ? AND session BETWEEN ? AND ?",
                            replacement,
                        )
                    self._connection.execute(
                        """INSERT INTO daily_bars SELECT * FROM incoming
                           ON CONFLICT (symbol, session) DO UPDATE SET
                           open = excluded.open, high = excluded.high, low = excluded.low,
                           close = excluded.close, volume = excluded.volume,
                           provider = excluded.provider, license = excluded.license,
                           adjusted_open = COALESCE(excluded.adjusted_open,
                                                    daily_bars.adjusted_open),
                           adjusted_high = COALESCE(excluded.adjusted_high,
                                                    daily_bars.adjusted_high),
                           adjusted_low = COALESCE(excluded.adjusted_low,
                                                   daily_bars.adjusted_low),
                           adjusted_close = COALESCE(excluded.adjusted_close,
                                                     daily_bars.adjusted_close),
                           adjusted_volume = COALESCE(excluded.adjusted_volume,
                                                      daily_bars.adjusted_volume),
                           dividend_cash = excluded.dividend_cash,
                           split_factor = excluded.split_factor,
                           rights_review_json = COALESCE(excluded.rights_review_json,
                                                         daily_bars.rights_review_json),
                           data_origin = CASE WHEN excluded.data_origin = 'unspecified'
                                              THEN daily_bars.data_origin
                                              ELSE excluded.data_origin END,
                           corporate_actions_status = excluded.corporate_actions_status,
                           corporate_action_events = excluded.corporate_action_events,
                           synthetic_provenance_json = excluded.synthetic_provenance_json,
                           retrieved_at = excluded.retrieved_at"""
                    )
                finally:
                    self._connection.execute("DROP TABLE incoming")
            elif replacement is not None:
                self._connection.execute(
                    "DELETE FROM daily_bars WHERE symbol = ? AND session BETWEEN ? AND ?",
                    replacement,
                )
            self._record_observations(observation_records)
            self._record_revisions(previous, current)
            self._write_snapshot(commit_transaction=True)
        except BaseException as error:
            try:
                self._connection.execute("ROLLBACK")
            except duckdb.Error:
                pass
            try:
                committed = self._recover_snapshot()
            except OSError as restore_error:
                raise RuntimeError(
                    "Parquet snapshot recovery failed; journal retained for retry"
                ) from restore_error
            if committed and isinstance(error, Exception):
                return
            raise

    def _clear_snapshot_journal(self) -> None:
        if self._journal_path.exists():
            self._journal_path.unlink()
            _sync_path(self._parquet_path.parent)
        self._backup_path.unlink(missing_ok=True)

    def _recover_snapshot(self, *, defer_committed: bool = False) -> bool:
        """Return whether the pending publication committed in DuckDB."""
        try:
            journal = json.loads(self._journal_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._backup_path.unlink(missing_ok=True)
            return False
        if (
            not isinstance(journal, dict)
            or type(journal.get("generation")) is not int
            or journal["generation"] < 1
            or type(journal.get("had_snapshot")) is not bool
        ):
            raise ValueError("invalid market-data snapshot journal")
        committed_generation = self._connection.execute(
            "SELECT snapshot_generation FROM market_data_snapshot_state"
        ).fetchone()[0]
        if journal["generation"] == committed_generation:
            if not defer_committed:
                self._write_snapshot()
                self._clear_snapshot_journal()
            return True
        if journal["had_snapshot"]:
            if not self._parquet_path.exists() or not self._parquet_path.samefile(
                self._backup_path
            ):
                with tempfile.TemporaryDirectory(dir=self._parquet_path.parent) as directory:
                    previous = Path(directory) / "previous.parquet"
                    _link_or_copy(self._backup_path, previous)
                    _sync_path(previous)
                    os.replace(previous, self._parquet_path)
        else:
            self._parquet_path.unlink(missing_ok=True)
        _sync_path(self._parquet_path.parent)
        self._clear_snapshot_journal()
        return False

    def _write_snapshot(self, *, commit_transaction: bool = False) -> None:
        with tempfile.TemporaryDirectory(dir=self._parquet_path.parent) as directory:
            snapshot = Path(directory) / self._parquet_path.name
            parquet = str(snapshot).replace("'", "''")
            self._connection.execute(f"COPY daily_bars TO '{parquet}' (FORMAT PARQUET)")
            _sync_path(snapshot)
            try:
                if commit_transaction:
                    generation = self._connection.execute(
                        """UPDATE market_data_snapshot_state
                           SET snapshot_generation = snapshot_generation + 1
                           RETURNING snapshot_generation"""
                    ).fetchone()[0]
                    had_snapshot = self._parquet_path.exists()
                    if had_snapshot:
                        backup = Path(directory) / "previous"
                        _link_or_copy(self._parquet_path, backup)
                        _sync_path(backup)
                        os.replace(backup, self._backup_path)
                        _sync_path(self._parquet_path.parent)
                    journal = Path(directory) / "journal"
                    journal.write_text(
                        json.dumps({"generation": generation, "had_snapshot": had_snapshot}),
                        encoding="utf-8",
                    )
                    _sync_path(journal)
                    os.replace(journal, self._journal_path)
                    _sync_path(self._parquet_path.parent)
                # shortcut: direct Parquet readers can see uncommitted data until journal recovery.
                os.replace(snapshot, self._parquet_path)
                _sync_path(self._parquet_path.parent)
            except Exception as error:
                raise RuntimeError(
                    "Parquet snapshot publish failed; the previous snapshot was preserved"
                ) from error
            if commit_transaction:
                try:
                    self._connection.execute("COMMIT")
                except Exception as error:
                    raise RuntimeError(
                        "DuckDB snapshot commit failed; the previous Parquet snapshot was restored"
                    ) from error
        if commit_transaction:
            try:
                self._clear_snapshot_journal()
            except OSError:
                # Both stores committed. The next open can retry journal cleanup.
                pass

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
        rows = self._connection.execute(
            """SELECT symbol, session, open, high, low, close, volume, provider, license,
                      adjusted_open, adjusted_high, adjusted_low, adjusted_close, adjusted_volume,
                      dividend_cash, split_factor, rights_review_json, data_origin,
                      corporate_actions_status, retrieved_at, corporate_action_events,
                      synthetic_provenance_json
               FROM daily_bars WHERE symbol = ? AND session BETWEEN ? AND ? ORDER BY session""",
            [ticker, start, end],
        ).fetchall()
        return tuple(
            DailyOHLCV(
                *row[:-3],
                retrieved_at=row[-3],
                corporate_action_events=tuple(
                    CorporateActionEvent(
                        event["event_id"],
                        event["action_type"],
                        date.fromisoformat(event["process_date"]),
                        date.fromisoformat(event["effective_date"]),
                        event["record_sha256"],
                    )
                    for event in json.loads(row[-2] or "[]")
                ),
                synthetic_provenance_json=row[-1],
            )
            for row in rows
        )

    def search_instruments(self, query: str, offset: int = 0) -> tuple[dict[str, object], ...]:
        ticker = _symbol(query)
        if len(ticker) > 16:
            raise ValueError("search query must be at most 16 characters")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("search offset must be a non-negative integer")
        rows = self._connection.execute(
            """SELECT symbol, min(session), max(session), count(*) FROM daily_bars
               WHERE symbol LIKE ? GROUP BY symbol ORDER BY symbol LIMIT 20 OFFSET ?""",
            [f"{ticker}%", offset],
        ).fetchall()
        return tuple(
            {"symbol": row[0], "first_session": row[1], "last_session": row[2], "bar_count": row[3]}
            for row in rows
        )
