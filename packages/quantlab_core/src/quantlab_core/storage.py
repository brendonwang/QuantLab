"""Local Parquet persistence and DuckDB queries for daily bars."""

import fcntl
import json
import os
import shutil
import stat
import tempfile
from datetime import date, datetime
from pathlib import Path
from threading import Lock, get_ident
from typing import Iterable

import duckdb

from .market_data import CorporateActionEvent, DailyOHLCV, _symbol

_active_market_data_stores: set[tuple[int, Path]] = set()
_active_market_data_stores_lock = Lock()


class ParquetMarketDataStore:
    """Store daily bars in a local DuckDB catalog backed by Parquet."""

    def __init__(self, database: str | Path) -> None:
        path = Path(database).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._parquet_path = path.with_suffix(".parquet")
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
                    PRIMARY KEY (symbol, session)
                )"""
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
            ):
                if name not in columns:
                    self._connection.execute(
                        f"ALTER TABLE daily_bars ADD COLUMN {name} {kind} {default}"
                    )
            if (not had_table or empty_table) and self._parquet_path.exists():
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

    def replace_range(
        self,
        symbol: str,
        start: date,
        end: date,
        bars: Iterable[DailyOHLCV],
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
        self._put(records, (ticker, start, end))

    def _put(
        self,
        records: tuple[DailyOHLCV, ...],
        replacement: tuple[str, date, date] | None = None,
    ) -> None:
        keys = [(bar.symbol, bar.session) for bar in records]
        if len(keys) != len(set(keys)):
            raise ValueError("bars must have unique symbol/session pairs")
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
            )
            for b in records
        ]
        if not rows and replacement is None:
            return
        self._connection.execute("BEGIN TRANSACTION")
        try:
            if rows:
                self._connection.execute(
                    "CREATE TEMP TABLE incoming AS SELECT * FROM daily_bars LIMIT 0"
                )
                try:
                    self._connection.executemany(
                        "INSERT INTO incoming VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    if replacement is None:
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
                           synthetic_provenance_json = excluded.synthetic_provenance_json"""
                    )
                finally:
                    self._connection.execute("DROP TABLE incoming")
            elif replacement is not None:
                self._connection.execute(
                    "DELETE FROM daily_bars WHERE symbol = ? AND session BETWEEN ? AND ?",
                    replacement,
                )
            self._write_snapshot(commit_transaction=True)
        except Exception:
            try:
                self._connection.execute("ROLLBACK")
            except duckdb.Error:
                pass
            raise

    def _write_snapshot(self, *, commit_transaction: bool = False) -> None:
        with tempfile.TemporaryDirectory(dir=self._parquet_path.parent) as directory:
            snapshot = Path(directory) / self._parquet_path.name
            backup = Path(directory) / f"previous-{self._parquet_path.name}"
            parquet = str(snapshot).replace("'", "''")
            self._connection.execute(f"COPY daily_bars TO '{parquet}' (FORMAT PARQUET)")
            had_snapshot = self._parquet_path.exists()
            if commit_transaction and had_snapshot:
                try:
                    os.link(self._parquet_path, backup)
                except OSError:
                    shutil.copy2(self._parquet_path, backup)
            published = False
            try:
                # shortcut: startup reconciles the snapshots; no journal for readers before init.
                os.replace(snapshot, self._parquet_path)
                published = True
                if commit_transaction:
                    self._connection.execute("COMMIT")
            except Exception as error:
                if published:
                    try:
                        if had_snapshot:
                            os.replace(backup, self._parquet_path)
                        else:
                            self._parquet_path.unlink(missing_ok=True)
                    except OSError as restore_error:
                        raise RuntimeError(
                            "DuckDB snapshot commit failed and the previous Parquet snapshot "
                            "could not be restored"
                        ) from restore_error
                    raise RuntimeError(
                        "DuckDB snapshot commit failed; the previous Parquet snapshot was restored"
                    ) from error
                raise RuntimeError(
                    "Parquet snapshot publish failed; the previous snapshot was preserved"
                ) from error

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
                      corporate_actions_status, corporate_action_events,
                      synthetic_provenance_json
               FROM daily_bars WHERE symbol = ? AND session BETWEEN ? AND ? ORDER BY session""",
            [ticker, start, end],
        ).fetchall()
        return tuple(
            DailyOHLCV(
                *row[:-2],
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
