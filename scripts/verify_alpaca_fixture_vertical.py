#!/usr/bin/env python3
"""Run a browser-to-API Alpaca ingestion flow with synthetic provider responses."""

from __future__ import annotations

import json
import os
import platform
import socket
import subprocess
import tempfile
import threading
import time
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import urlopen as health_urlopen

ROOT = Path(__file__).resolve().parents[1]
SESSION = date(2024, 1, 3)
API_KEY = "quantlab-fixture-api-key"
SECRET_KEY = "quantlab-fixture-secret-key"


class FixtureResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def __enter__(self) -> FixtureResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()


def provider_fixtures() -> list[FixtureResponse]:
    session = SESSION.isoformat()
    return [
        FixtureResponse({
            "bars": [{
                "t": f"{session}T05:00:00Z", "o": 100, "h": 102, "l": 99,
                "c": 101, "v": 10,
            }],
            "next_page_token": None,
        }),
        FixtureResponse({
            "corporate_actions": {
                "cash_dividends": [{
                    "id": "00000000-0000-0000-0000-000000000021",
                    "process_date": "2024-01-04", "symbol": "SPY",
                    "cusip": "123456789", "rate": 0.3, "currency": "USD",
                    "special": False, "foreign": False, "ex_date": session,
                }],
                "reverse_splits": [{
                    "id": "00000000-0000-0000-0000-000000000022",
                    "process_date": "2024-01-04", "symbol": "SPY",
                    "old_cusip": "123456789", "new_cusip": "123456789",
                    "new_rate": 1, "old_rate": 4, "ex_date": session,
                }],
            },
            "next_page_token": None,
        }),
    ]


def main() -> None:
    if platform.system() != "Linux":
        raise SystemExit("This browser acceptance check is restricted to Colab/Linux.")
    static_dir = ROOT / "apps" / "web" / "out"
    if not (static_dir / "index.html").is_file():
        raise SystemExit("Build the static frontend before running this check.")
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    if len(revision) not in {40, 64} or any(char not in "0123456789abcdef" for char in revision):
        raise RuntimeError("Could not resolve the checked-out source to a full Git SHA.")

    review = json.dumps({
        "provider": "Alpaca", "plan_tier": "Synthetic test fixture", "feed": "iex",
        "terms_url": "https://docs.alpaca.markets/us/docs/about-market-data-api",
        "reviewed_on": date.today().isoformat(), "local_retention_allowed": True,
        "derived_artifacts_allowed": False, "cloud_processing_allowed": False,
    })
    env = {
        "QUANTLAB_STATIC_DIR": str(static_dir),
        "ALPACA_PAPER_API_KEY": API_KEY,
        "ALPACA_PAPER_SECRET_KEY": SECRET_KEY,
        "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON": review,
    }
    with tempfile.TemporaryDirectory(prefix="quantlab-alpaca-fixture-") as data_dir:
        env["QUANTLAB_DATA_DIR"] = data_dir
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_socket.bind(("127.0.0.1", 0))
        server_socket.listen(128)
        base_url = f"http://127.0.0.1:{server_socket.getsockname()[1]}"
        env["QUANTLAB_DEV_FRONTEND_ORIGIN"] = base_url
        with patch.dict(os.environ, env):
            import app.main as api
            import polars as pl
            import uvicorn
            from app.config import Settings
            from playwright.sync_api import sync_playwright
            from quantlab_core import ParquetMarketDataStore

            database_key = str(Settings.from_env().database_path.resolve())
            fixture_responses = provider_fixtures()
            fixture_calls: list[str] = []

            def fixture_urlopen(request, timeout=30):
                url = request.full_url
                fixture_calls.append(url)
                if len(fixture_calls) == 1 and "/v2/stocks/SPY/bars?" not in url:
                    raise AssertionError("Expected the fixture Alpaca bar request.")
                if len(fixture_calls) == 2 and "/v1/corporate-actions?" not in url:
                    raise AssertionError("Expected the fixture corporate-action request.")
                if len(fixture_calls) > len(fixture_responses):
                    raise AssertionError("Unexpected provider request in fixture-only run.")
                return fixture_responses[len(fixture_calls) - 1]

            observations: dict[str, object] = {"responses": []}
            server = uvicorn.Server(uvicorn.Config(api.app, log_level="error"))
            server_thread = threading.Thread(
                target=server.run, kwargs={"sockets": [server_socket]}, daemon=True
            )
            with patch("quantlab_core.market_data.urlopen", side_effect=fixture_urlopen):
                server_thread.start()
                try:
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        if not server_thread.is_alive():
                            raise RuntimeError("QuantLab API exited during startup.")
                        try:
                            with health_urlopen(f"{base_url}/api/health", timeout=1) as response:
                                if response.status == 200:
                                    break
                        except OSError:
                            time.sleep(0.1)
                    else:
                        raise RuntimeError("QuantLab API did not become healthy within 30 seconds.")

                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True)
                        try:
                            page = browser.new_page(viewport={"width": 1280, "height": 900})

                            def observe_api_response(response) -> None:
                                parsed = urlsplit(response.url)
                                if not parsed.path.startswith("/api/"):
                                    return
                                body = response.text()
                                observations["responses"].append(body)
                                if (
                                    response.request.method == "GET"
                                    and "/api/market-data/ingestions/" in parsed.path
                                ):
                                    job = json.loads(body)
                                    if job.get("status") in {"completed", "failed"}:
                                        observations["completed"] = job

                            page.on("response", observe_api_response)
                            page.goto(f"{base_url}/#market-data", wait_until="domcontentloaded")
                            section = page.get_by_role("region", name="Market data lookup")
                            section.get_by_label("Instrument symbol").fill("SPY")
                            section.get_by_label("Start date").fill(SESSION.isoformat())
                            section.get_by_label("End date").fill(SESSION.isoformat())
                            section.get_by_label("Historical data provider").select_option("alpaca")
                            with page.expect_response(
                                lambda response: response.url.split("?")[0].endswith(
                                    "/api/market-data/SPY/ingest"
                                ) and response.request.method == "POST",
                                timeout=10000,
                            ) as queued_response:
                                section.get_by_role("button", name="Download / update").click()
                            if queued_response.value.status != 202:
                                raise AssertionError(
                                    "Alpaca ingestion was not queued: "
                                    f"HTTP {queued_response.value.status}"
                                )
                            queued = queued_response.value.json()
                            observations["queued"] = queued

                            actions = section.get_by_role(
                                "table", name="Corporate actions reported in persisted daily bars"
                            )
                            row = actions.get_by_role("row").filter(has_text=SESSION.isoformat())
                            row.get_by_role("cell").nth(1).wait_for(timeout=15000)
                            if [
                                cell.inner_text() for cell in row.get_by_role("cell").all()
                            ] != [SESSION.isoformat(), "0.3", "0.25"]:
                                raise AssertionError(
                                    "Browser did not render the mapped dividend and split."
                                )
                            section.get_by_text(
                                "0 verified · 1 snapshot · 0 unknown rows", exact=True
                            ).wait_for()
                            section.get_by_text(
                                "Alpaca · Synthetic test fixture", exact=False
                            ).wait_for()
                            section.get_by_text(
                                "Unverified operator attestation. "
                                "This does not establish legal clearance."
                            ).wait_for()
                            section.get_by_text(
                                "Corporate-action status is unverified for some or all rows.",
                                exact=False,
                            ).wait_for()
                        finally:
                            browser.close()
                finally:
                    server.should_exit = True
                    server_thread.join(timeout=60)
                    if server_thread.is_alive():
                        server.force_exit = True
                        server_thread.join(timeout=5)
                    server_socket.close()
                    if server_thread.is_alive():
                        raise RuntimeError("QuantLab API did not shut down cleanly.")

            queued = observations.get("queued")
            completed = observations.get("completed")
            if not isinstance(queued, dict) or queued.get("status") != "queued":
                raise AssertionError("The browser did not create a queued ingestion job.")
            if (
                not isinstance(completed, dict)
                or completed.get("id") != queued.get("id")
                or completed.get("status") != "completed"
                or completed.get("row_count") != 1
            ):
                raise AssertionError(
                    "The browser did not observe the same completed ingestion job."
                )
            if (
                len(fixture_calls) != 2
                or not any("/v2/stocks/SPY/bars?" in url for url in fixture_calls)
                or not any("/v1/corporate-actions?" in url for url in fixture_calls)
            ):
                raise AssertionError(
                    "The fixture-only Alpaca bar/action requests were not both used."
                )

            settings = Settings.from_env()
            database = settings.market_data_dir / "market.duckdb"
            with ParquetMarketDataStore(database) as store:
                persisted = store.get_daily("SPY", SESSION, SESSION)
            parquet = pl.read_parquet(database.with_suffix(".parquet"))
            if len(persisted) != 1 or parquet.height != 1:
                raise AssertionError(
                    "Ingestion did not persist exactly one DuckDB and Parquet row."
                )
            bar = persisted[0]
            parquet_row = parquet.row(0, named=True)
            if (
                bar.provider != "Alpaca"
                or bar.data_origin != "provider_api"
                or bar.dividend_cash != 0.3
                or bar.split_factor != 0.25
                or bar.corporate_actions_status != "snapshot"
                or parquet_row["dividend_cash"] != 0.3
                or float(parquet_row["split_factor"]) != 0.25
                or parquet_row["corporate_actions_status"] != "snapshot"
            ):
                raise AssertionError(
                    "Persisted provider/action provenance differs from the fixtures."
                )
            output = json.dumps({
                "queued": queued,
                "completed": completed,
                "responses": observations["responses"],
            })
            if API_KEY in output or SECRET_KEY in output:
                raise AssertionError("A fixture credential appeared in an API response.")

            engine = api._engines.pop(database_key, None)
            api._migrated_databases.discard(database_key)
            if engine is not None:
                engine.dispose()

    print(
        "ALPACA_FIXTURE_VERTICAL=PASS "
        f"SOURCE_SHA={revision} JOB_ID={queued['id']} "
        f"BAR_FIXTURE_CALLS={len(fixture_calls)} DUCKDB_ROWS=1 PARQUET_ROWS=1"
    )


if __name__ == "__main__":
    main()
