"""Local Parquet persistence and DuckDB queries for daily bars."""

import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

import duckdb

from .market_data import DailyOHLCV, _symbol


class ParquetMarketDataStore:
    """Store daily bars in a local DuckDB catalog backed by Parquet."""

    def __init__(self, database: str | Path) -> None:
        path = Path(database)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._parquet_path = path.with_suffix(".parquet")
        self._connection = duckdb.connect(str(path))
        self._connection.execute("BEGIN TRANSACTION")
        recovered_snapshot = False
        try:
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
            ):
                if name not in columns:
                    self._connection.execute(
                        f"ALTER TABLE daily_bars ADD COLUMN {name} {kind} {default}"
                    )
            if (not had_table or empty_table) and self._parquet_path.exists():
                recovered_snapshot = True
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
                }
                select_fields = ", ".join(
                    field if field in snapshot_columns else defaults[field] for field in fields
                )
                self._connection.execute(
                    f"INSERT INTO daily_bars SELECT {select_fields} FROM read_parquet('{parquet}')"
                )
            self._connection.execute("COMMIT")
        except Exception:
            self._connection.execute("ROLLBACK")
            self._connection.close()
            raise
        try:
            self._write_snapshot(preserve_on_error=recovered_snapshot)
        except Exception:
            self._connection.close()
            raise

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "ParquetMarketDataStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def put(self, bars: Iterable[DailyOHLCV]) -> None:
        records = tuple(bars)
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
            )
            for b in records
        ]
        if not rows:
            return
        self._connection.execute("CREATE TEMP TABLE incoming AS SELECT * FROM daily_bars LIMIT 0")
        try:
            self._connection.executemany(
                "INSERT INTO incoming VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?)",
                rows,
            )
            conflict = self._connection.execute(
                """SELECT 1 FROM incoming i JOIN daily_bars d USING (symbol, session)
                   WHERE i.provider IS DISTINCT FROM d.provider
                      OR i.license IS DISTINCT FROM d.license
                      OR (
                          i.data_origin <> 'unspecified'
                          AND d.data_origin <> 'unspecified'
                          AND i.data_origin IS DISTINCT FROM d.data_origin
                      ) LIMIT 1"""
            ).fetchone()
            if conflict:
                raise ValueError(
                    "stored bar provenance conflicts with incoming symbol/session pair"
                )
            self._connection.execute(
                """INSERT INTO daily_bars SELECT * FROM incoming
                   ON CONFLICT (symbol, session) DO UPDATE SET
                   open = excluded.open, high = excluded.high, low = excluded.low,
                   close = excluded.close, volume = excluded.volume,
                   provider = excluded.provider, license = excluded.license,
                   adjusted_open = COALESCE(excluded.adjusted_open, daily_bars.adjusted_open),
                   adjusted_high = COALESCE(excluded.adjusted_high, daily_bars.adjusted_high),
                   adjusted_low = COALESCE(excluded.adjusted_low, daily_bars.adjusted_low),
                   adjusted_close = COALESCE(excluded.adjusted_close, daily_bars.adjusted_close),
                   adjusted_volume = COALESCE(excluded.adjusted_volume,
                                              daily_bars.adjusted_volume),
                   dividend_cash = excluded.dividend_cash,
                   split_factor = excluded.split_factor,
                   rights_review_json = COALESCE(excluded.rights_review_json,
                                                 daily_bars.rights_review_json),
                   data_origin = CASE WHEN excluded.data_origin = 'unspecified'
                                      THEN daily_bars.data_origin
                                      ELSE excluded.data_origin END,
                   corporate_actions_status = excluded.corporate_actions_status"""
            )
        finally:
            self._connection.execute("DROP TABLE incoming")
        self._write_snapshot()

    def _write_snapshot(self, preserve_on_error: bool = False) -> None:
        try:
            with tempfile.TemporaryDirectory(dir=self._parquet_path.parent) as directory:
                snapshot = Path(directory) / self._parquet_path.name
                parquet = str(snapshot).replace("'", "''")
                self._connection.execute(f"COPY daily_bars TO '{parquet}' (FORMAT PARQUET)")
                # shortcut: DB and snapshot lack atomic commit, upgrade for crash-safe recovery.
                os.replace(snapshot, self._parquet_path)
        except Exception as error:
            if preserve_on_error:
                raise RuntimeError(
                    "Parquet recovery succeeded but snapshot refresh failed; "
                    "the original snapshot was preserved"
                ) from error
            try:
                self._parquet_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                raise RuntimeError(
                    "DuckDB was updated, Parquet export failed, and the stale "
                    "snapshot could not be removed"
                ) from cleanup_error
            raise RuntimeError(
                "DuckDB was updated but Parquet export failed; the stale snapshot was removed"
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
                      corporate_actions_status
               FROM daily_bars WHERE symbol = ? AND session BETWEEN ? AND ? ORDER BY session""",
            [ticker, start, end],
        ).fetchall()
        return tuple(DailyOHLCV(*row) for row in rows)

    def search_instruments(self, query: str) -> tuple[dict[str, object], ...]:
        ticker = _symbol(query)
        if len(ticker) > 16:
            raise ValueError("search query must be at most 16 characters")
        rows = self._connection.execute(
            """SELECT symbol, min(session), max(session), count(*) FROM daily_bars
               WHERE symbol LIKE ? GROUP BY symbol ORDER BY symbol LIMIT 20""",
            [f"{ticker}%"],
        ).fetchall()
        return tuple(
            {"symbol": row[0], "first_session": row[1], "last_session": row[2], "bar_count": row[3]}
            for row in rows
        )
