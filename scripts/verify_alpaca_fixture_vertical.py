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
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen as health_urlopen

ROOT = Path(__file__).resolve().parents[1]
START = date(2024, 1, 2)
SESSION = date(2024, 1, 3)
END = date(2024, 1, 4)
SESSIONS = (START, SESSION, END)
FORBIDDEN_ENV = (
    "TIINGO_API_TOKEN",
    "TIINGO_RIGHTS_REVIEW_JSON",
    "ALPACA_PAPER_API_KEY",
    "ALPACA_PAPER_SECRET_KEY",
    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
)
TEST_ONLY_RIGHTS_REVIEW = {
    "provider": "Alpaca",
    "plan_tier": "fixture-only; no rights claim",
    "feed": "iex",
    "terms_url": "https://example.invalid/fixture-only",
    "reviewed_on": "2024-01-01",
    "local_retention_allowed": False,
    "derived_artifacts_allowed": False,
    "cloud_processing_allowed": False,
}
TEST_ONLY_RIGHTS_REVIEW_JSON = json.dumps(
    TEST_ONLY_RIGHTS_REVIEW,
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=True,
    allow_nan=False,
)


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
    bars = [
        {
            "t": f"{day.isoformat()}T05:00:00Z", "o": 99 + index,
            "h": 101 + index, "l": 98 + index, "c": 100 + index, "v": 10 + index,
        }
        for index, day in enumerate(SESSIONS)
    ]
    adjusted_bars = [
        {
            "t": f"{day.isoformat()}T05:00:00Z", "o": 89 + index,
            "h": 91 + index, "l": 88 + index, "c": 90 + index, "v": 20 + index,
        }
        for index, day in enumerate(SESSIONS)
    ]
    dividend = {
        "id": "00000000-0000-0000-0000-000000000021",
        "process_date": "2023-12-29", "symbol": "SPY",
        "cusip": "123456789", "rate": 0.3, "currency": "USD",
        "special": False, "foreign": False, "ex_date": session,
    }
    out_of_range_dividend = {
        "id": "00000000-0000-0000-0000-000000000024",
        "process_date": "2024-01-04", "symbol": "SPY",
        "cusip": "123456789", "rate": 0.7, "currency": "USD",
        "special": False, "foreign": False, "ex_date": "2024-01-05",
    }
    reverse_split = {
        "id": "00000000-0000-0000-0000-000000000022",
        "process_date": "2024-01-04", "symbol": "SPY",
        "old_cusip": "123456789", "new_cusip": "123456789",
        "new_rate": 1, "old_rate": 4, "ex_date": session,
    }
    forward_split = {
        "id": "00000000-0000-0000-0000-000000000023",
        "process_date": "2024-01-04", "symbol": "SPY",
        "cusip": "123456789", "new_rate": 2, "old_rate": 1,
        "ex_date": END.isoformat(),
    }
    return [
        FixtureResponse({
            "bars": bars[:2], "next_page_token": "bars-page-2",
        }),
        FixtureResponse({
            "bars": bars[2:], "next_page_token": None,
        }),
        FixtureResponse({
            "bars": adjusted_bars[:2], "next_page_token": "adjusted-page-2",
        }),
        FixtureResponse({
            "bars": adjusted_bars[2:], "next_page_token": None,
        }),
        FixtureResponse({
            "corporate_actions": {
                "cash_dividends": [dividend, out_of_range_dividend],
            },
            "next_page_token": "actions-page-2",
        }),
        FixtureResponse({
            "corporate_actions": {
                "reverse_splits": [reverse_split],
                "forward_splits": [forward_split],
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

    env = {
        "QUANTLAB_STATIC_DIR": str(static_dir),
    }
    if any(name in os.environ for name in FORBIDDEN_ENV):
        raise RuntimeError(
            "fixture acceptance requires Alpaca credentials and review env to be absent"
        )
    with tempfile.TemporaryDirectory(prefix="quantlab-alpaca-fixture-") as data_dir:
        env["QUANTLAB_DATA_DIR"] = data_dir
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_socket.bind(("127.0.0.1", 0))
        server_socket.listen(128)
        base_url = f"http://127.0.0.1:{server_socket.getsockname()[1]}"
        env["QUANTLAB_DEV_FRONTEND_ORIGIN"] = base_url
        with patch.dict(os.environ, env):
            for name in FORBIDDEN_ENV:
                os.environ.pop(name, None)
            if any(name in os.environ for name in FORBIDDEN_ENV):
                raise RuntimeError(
                    "fixture acceptance must not expose provider credentials or review"
                )
            import app.main as api
            import polars as pl
            import uvicorn
            from app.config import Settings
            from playwright.sync_api import sync_playwright
            from quantlab_core import (
                AlpacaMarketDataProvider,
                DailyOHLCV,
                ParquetMarketDataStore,
                ingest_daily,
            )

            settings = Settings.from_env()
            database_key = str(settings.database_path.resolve())
            database = settings.market_data_dir / "market.duckdb"
            stale_bars = tuple(
                DailyOHLCV(
                    "SPY", day, 80 + index, 83 + index, 79 + index, 81 + index, 1,
                    "Alpaca", "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                    dividend_cash=0.1 + index / 10,
                    split_factor=0.5 if day == SESSION else 1,
                    data_origin="provider_api",
                    corporate_actions_status="snapshot",
                )
                for index, day in enumerate(SESSIONS)
            )
            with ParquetMarketDataStore(database) as store:
                store.put(stale_bars)

            fixture_responses = provider_fixtures()
            fixture_calls: list[str] = []
            expected_requests = [
                ("/v2/stocks/SPY/bars", None),
                ("/v2/stocks/SPY/bars", "bars-page-2"),
                ("/v2/stocks/SPY/bars", None),
                ("/v2/stocks/SPY/bars", "adjusted-page-2"),
                ("/v1/corporate-actions", None),
                ("/v1/corporate-actions", "actions-page-2"),
            ]

            def fixture_urlopen(request, timeout=30):
                url = request.full_url
                fixture_calls.append(url)
                parsed = urlsplit(url)
                if len(fixture_calls) > len(expected_requests):
                    raise AssertionError("Unexpected provider request in fixture-only run.")
                expected_path, expected_token = expected_requests[len(fixture_calls) - 1]
                query = parse_qs(parsed.query)
                if parsed.path != expected_path:
                    raise AssertionError("Unexpected request path in fixture-only run.")
                if query.get("page_token") != ([expected_token] if expected_token else None):
                    raise AssertionError(
                        "Alpaca pagination token differs from the fixture sequence."
                    )
                if parsed.path == "/v2/stocks/SPY/bars":
                    bar_page_index = len(fixture_calls) - 1
                    expected_adjustment = "raw" if bar_page_index < 2 else "all"
                    if (
                        query.get("start") != [f"{START.isoformat()}T00:00:00Z"]
                        or query.get("end") != [f"{END.isoformat()}T23:59:59Z"]
                        or query.get("adjustment") != [expected_adjustment]
                        or query.get("feed") != ["iex"]
                    ):
                        raise AssertionError(
                            "Alpaca did not receive the expected raw/adjusted-bar request range."
                        )
                else:
                    if (
                        query.get("symbols") != ["SPY"]
                        or query.get("start") != [date.min.isoformat()]
                        or query.get("end") != [date.today().isoformat()]
                        or query.get("data_quality") != ["complete"]
                    ):
                        raise AssertionError(
                            "Alpaca did not receive the complete corporate-action snapshot request."
                        )
                return fixture_responses[len(fixture_calls) - 1]

            with patch("quantlab_core.market_data.urlopen", side_effect=fixture_urlopen):
                with ParquetMarketDataStore(database) as store:
                    persisted = ingest_daily(
                        AlpacaMarketDataProvider("fixture-key", "fixture-secret", feed="iex"),
                        store,
                        "SPY",
                        START,
                        END,
                        rights_review_json=TEST_ONLY_RIGHTS_REVIEW_JSON,
                    )
            if len(persisted) != 3 or any(
                bar.rights_review_json != TEST_ONLY_RIGHTS_REVIEW_JSON for bar in persisted
            ):
                raise AssertionError("Fixture ingestion did not persist the test-only review.")

            observations: dict[str, object] = {}
            target_writes: list[str] = []
            server = uvicorn.Server(uvicorn.Config(api.app, log_level="error"))
            server_thread = threading.Thread(
                target=server.run, kwargs={"sockets": [server_socket]}, daemon=True
            )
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

                        def record_target_write(request) -> None:
                            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                                path = urlsplit(request.url).path
                                if any(
                                    part in path.lower()
                                    for part in ("order", "portfolio", "target")
                                ):
                                    target_writes.append(f"{request.method} {path}")

                        page.on("request", record_target_write)

                        page.goto(f"{base_url}/#market-data", wait_until="domcontentloaded")
                        section = page.get_by_role("region", name="Market data lookup")
                        section.get_by_label("Instrument symbol").fill("SPY")
                        section.get_by_label("Start date").fill(START.isoformat())
                        section.get_by_label("End date").fill(END.isoformat())
                        section.get_by_label("Historical data provider").select_option("alpaca")
                        section.get_by_role("button", name="Retrieve history").click()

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
                        forward_row = actions.get_by_role("row").filter(
                            has_text=END.isoformat()
                        )
                        if [
                            cell.inner_text()
                            for cell in forward_row.get_by_role("cell").all()
                        ] != [END.isoformat(), "0", "2"]:
                            raise AssertionError(
                                "Browser did not render the mapped forward split."
                            )
                        section.get_by_text(
                            "0 verified · 3 snapshot · 0 unknown rows", exact=True
                        ).wait_for()
                        section.get_by_text(
                            "Alpaca / Alpaca historical bars feed=iex; adjustment=all; "
                            "rights unverified",
                            exact=True,
                        ).wait_for()
                        section.get_by_text(
                            "Stored operator-review metadata: 3 of 3 returned bars have an "
                            "attestation; 0 have none.",
                            exact=False,
                        ).wait_for()
                        review_group = section.get_by_role(
                            "group", name="Provider rights attestations"
                        )
                        review_group.get_by_text(
                            "Unverified operator attestation. This does not establish "
                            "legal clearance.",
                            exact=True,
                        ).wait_for()
                        review_group.get_by_text(
                            "Alpaca · fixture-only; no rights claim · reviewed 2024-01-01",
                            exact=False,
                        ).wait_for()
                        review_group.get_by_text(
                            "https://example.invalid/fixture-only", exact=False
                        ).wait_for()
                        review_group.get_by_text(
                            "local retention not permitted by operator review", exact=False
                        ).wait_for()
                        section.get_by_text(
                            "Corporate-action status is unverified for some or all rows.",
                            exact=False,
                        ).wait_for()
                        section.get_by_text("View daily OHLCV records", exact=True).click()
                        daily = section.get_by_role(
                            "table",
                            name=(
                                "Persisted daily bars · price currency unspecified · "
                                "volume in shares"
                            ),
                        )
                        daily_rows = [
                            [cell.inner_text() for cell in row.get_by_role("cell").all()]
                            for row in daily.get_by_role("row").all()[1:]
                        ]
                        expected_daily_rows = [
                            [
                                day.isoformat(),
                                str(99 + index),
                                str(101 + index),
                                str(98 + index),
                                str(100 + index),
                                str(10 + index),
                            ]
                            for index, day in enumerate(SESSIONS)
                        ]
                        if daily_rows != expected_daily_rows:
                            raise AssertionError(
                                "Browser did not render all refreshed OHLCV sessions."
                            )
                        market_data_response = page.request.get(
                            f"{base_url}/api/market-data/SPY?start={START}&end={END}"
                        )
                        if market_data_response.status != 200:
                            raise AssertionError(
                                "Refreshed market-data API read failed: "
                                f"HTTP {market_data_response.status}"
                            )
                        observations["market_data"] = market_data_response.json()
                        with page.expect_response(
                            lambda response: urlsplit(response.url).path
                            == "/api/market-data/SPY/ingest"
                            and response.request.method == "POST"
                        ) as gated_response_info:
                            section.get_by_role("button", name="Download / update").click()
                        gated_response = gated_response_info.value
                        if gated_response.status != 503:
                            raise AssertionError(
                                "The Market Data page's Alpaca ingestion did not fail closed: "
                                f"HTTP {gated_response.status}"
                            )
                        observations["gated_ingestion_status"] = gated_response.status
                        gate_error = section.get_by_role("alert")
                        gate_error.wait_for(timeout=15000)
                        gate_message = gate_error.inner_text()
                        if (
                            "provider review must permit persistent market-data retention"
                            not in gate_message
                        ):
                            raise AssertionError(
                                "The Market Data page did not render the Alpaca rights-review gate:"
                                " "
                                f"{gate_message}"
                            )
                        observations["gated_ingestion_message"] = gate_message
                        gated_job_response = page.request.get(
                            f"{base_url}/api/market-data/ingestions/1"
                        )
                        if gated_job_response.status != 404:
                            raise AssertionError(
                                "Rights-gated Alpaca ingestion created a durable job: "
                                f"HTTP {gated_job_response.status}"
                            )
                        observations["gated_ingestion_job"] = gated_job_response.status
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

            if observations.get("gated_ingestion_status") != 503:
                raise AssertionError(
                    "The Market Data page's rights-gated request was not rejected with HTTP 503."
                )
            if "provider review must permit persistent market-data retention" not in str(
                observations.get("gated_ingestion_message", "")
            ):
                raise AssertionError(
                    "The Market Data page did not render the rights-review gate."
                )
            if observations.get("gated_ingestion_job") != 404:
                raise AssertionError("Rights-gated Alpaca ingestion created a durable job.")
            if target_writes:
                raise AssertionError(
                    "Fixture vertical issued an order or portfolio write: "
                    f"{target_writes}"
                )
            if len(fixture_calls) != len(expected_requests):
                raise AssertionError(
                    "The fixture-only Alpaca page sequence was not fully consumed."
                )

            with ParquetMarketDataStore(database) as store:
                persisted = store.get_daily("SPY", START, END)
            parquet = pl.read_parquet(database.with_suffix(".parquet")).sort("session")
            if len(persisted) != 3 or parquet.height != 3:
                raise AssertionError(
                    "Ingestion did not replace the full three-session DuckDB and Parquet range."
                )
            if any(
                bar.rights_review_json != TEST_ONLY_RIGHTS_REVIEW_JSON for bar in persisted
            ) or (
                "rights_review_json" not in parquet.columns
                or parquet.get_column("rights_review_json").to_list()
                != [TEST_ONLY_RIGHTS_REVIEW_JSON] * parquet.height
            ):
                raise AssertionError("Fixture-only review differs across DuckDB and Parquet.")
            expected_rows = [
                (
                    day,
                    99.0 + index,
                    101.0 + index,
                    98.0 + index,
                    100.0 + index,
                    10.0 + index,
                    89.0 + index,
                    91.0 + index,
                    88.0 + index,
                    90.0 + index,
                    20.0 + index,
                    0.3 if day == SESSION else 0.0,
                    0.25 if day == SESSION else 2.0 if day == END else 1.0,
                    "snapshot",
                    "Alpaca",
                    "provider_api",
                    "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                )
                for index, day in enumerate(SESSIONS)
            ]
            persisted_rows = [
                (
                    bar.session,
                    bar.open,
                    bar.high,
                    bar.low,
                    bar.close,
                    bar.volume,
                    bar.adjusted_open,
                    bar.adjusted_high,
                    bar.adjusted_low,
                    bar.adjusted_close,
                    bar.adjusted_volume,
                    bar.dividend_cash,
                    bar.split_factor,
                    bar.corporate_actions_status,
                    bar.provider,
                    bar.data_origin,
                    bar.license,
                )
                for bar in persisted
            ]
            parquet_rows = [
                tuple(row)
                for row in parquet.select(
                    "session",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "adjusted_open",
                    "adjusted_high",
                    "adjusted_low",
                    "adjusted_close",
                    "adjusted_volume",
                    "dividend_cash",
                    "split_factor",
                    "corporate_actions_status",
                    "provider",
                    "data_origin",
                    "license",
                ).rows()
            ]
            api_bars = observations.get("market_data")
            if not isinstance(api_bars, list) or any(
                bar.get("operator_rights_attestation") != TEST_ONLY_RIGHTS_REVIEW
                for bar in api_bars
            ):
                raise AssertionError("API did not expose the test-only review for every bar.")
            api_rows = (
                [
                    (
                        date.fromisoformat(bar["session"]),
                        bar["open"],
                        bar["high"],
                        bar["low"],
                        bar["close"],
                        bar["volume"],
                        bar["adjusted_open"],
                        bar["adjusted_high"],
                        bar["adjusted_low"],
                        bar["adjusted_close"],
                        bar["adjusted_volume"],
                        bar["dividend_cash"],
                        bar["split_factor"],
                        bar["corporate_actions_status"],
                        bar["provider"],
                        bar["data_origin"],
                        bar["license"],
                    )
                    for bar in api_bars
                ]
                if isinstance(api_bars, list)
                else []
            )
            if (
                persisted_rows != expected_rows
                or parquet_rows != expected_rows
                or api_rows != expected_rows
            ):
                raise AssertionError(
                    "The refreshed API, DuckDB, or Parquet snapshot differs from the fixture."
                )
            if any(name in os.environ for name in FORBIDDEN_ENV):
                raise AssertionError("Alpaca credential or rights-review env was present.")

            engine = api._engines.pop(database_key, None)
            api._migrated_databases.discard(database_key)
            if engine is not None:
                engine.dispose()

    print(
        "ALPACA_FIXTURE_VERTICAL=PASS "
        f"SOURCE_SHA={revision} GATED_INGESTION={observations['gated_ingestion_status']} "
        f"BAR_FIXTURE_CALLS={len(fixture_calls)} DUCKDB_ROWS=3 PARQUET_ROWS=3"
    )


if __name__ == "__main__":
    main()
