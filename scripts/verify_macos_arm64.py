from __future__ import annotations

import json
import os
import platform
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from quantlab_core import DailyOHLCV, ParquetMarketDataStore, five_session_forward_return

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("This check must run on macOS ARM64.")

    prices = five_session_forward_return([100, 101, 102, 103, 104, 105, 106])
    assert len(prices) == 1 and round(float(prices[0]), 8) == round(106 / 101 - 1, 8)

    with tempfile.TemporaryDirectory(prefix="quantlab-arm64-") as data_dir:
        static_dir = Path(data_dir) / "static"
        static_dir.mkdir()
        (static_dir / "index.html").write_text("<html><title>QuantLab</title></html>")
        db_path = Path(data_dir) / "compatibility.sqlite3"
        with sqlite3.connect(db_path) as db:
            db.execute("create table check_value (value integer not null)")
            db.execute("insert into check_value values (42)")
        with sqlite3.connect(db_path) as db:
            assert db.execute("select value from check_value").fetchone() == (42,)
            assert db.execute("pragma integrity_check").fetchone() == ("ok",)

        market_db = Path(data_dir) / "market.duckdb"
        bar = DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 50, "fixture", "test")
        with ParquetMarketDataStore(market_db) as store:
            store.put([bar])
            assert store.get_daily("SPY", bar.session, bar.session) == (bar,)
        assert market_db.with_suffix(".parquet").is_file()

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env["QUANTLAB_DATA_DIR"] = data_dir
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(ROOT / "apps" / "api"), str(ROOT / "packages" / "quantlab_core" / "src")]
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        base_url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 15
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"API server exited early:\n{process.stdout.read()}")
                try:
                    with urlopen(f"{base_url}/api/health", timeout=1) as response:
                        assert response.status == 200
                        break
                except (URLError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("API server did not become healthy within 15 seconds.")
                    time.sleep(0.1)

            with urlopen(f"{base_url}/", timeout=3) as response:
                assert "QuantLab" in response.read().decode()

            request = Request(
                f"{base_url}/api/strategies",
                data=json.dumps({"name": "ARM64 smoke"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=3) as response:
                assert response.status == 201
                created = json.load(response)
            with urlopen(f"{base_url}/api/strategies", timeout=3) as response:
                assert json.load(response)[0]["id"] == created["id"]
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    print(
        "PASS: shared core, SQLite, DuckDB/Parquet, API startup, strategy persistence, and shutdown"
    )


if __name__ == "__main__":
    main()
