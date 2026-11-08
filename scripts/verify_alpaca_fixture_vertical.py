#!/usr/bin/env python3
"""Run a browser-to-API Alpaca ingestion flow with synthetic provider responses."""

from __future__ import annotations

import hashlib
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
RETURNED_SESSIONS = SESSIONS[1:]
STALE_ACTION_ID = "00000000-0000-0000-0000-000000000025"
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
    "terms_url": "https://fixture.alpaca.markets/no-rights-claim",
    "reviewed_on": "2024-01-01",
    "local_retention_allowed": True,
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
NONAFFIRMATIVE_TEST_REVIEW = {
    "provider": "Alpaca",
    "plan_tier": "fixture-only; no rights claim",
    "feed": "iex",
    "terms_url": "https://fixture.alpaca.markets/no-rights-claim",
    "reviewed_on": "2024-01-01",
    "local_retention_allowed": False,
    "derived_artifacts_allowed": False,
    "cloud_processing_allowed": False,
}
NONAFFIRMATIVE_TEST_REVIEW_JSON = json.dumps(
    NONAFFIRMATIVE_TEST_REVIEW,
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
    ][1:]
    adjusted_bars = [
        {
            "t": f"{day.isoformat()}T05:00:00Z", "o": 89 + index,
            "h": 91 + index, "l": 88 + index, "c": 90 + index, "v": 20 + index,
        }
        for index, day in enumerate(SESSIONS)
    ][1:]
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
            "bars": bars[:1], "next_page_token": "bars-page-2",
        }),
        FixtureResponse({
            "bars": bars[1:], "next_page_token": None,
        }),
        FixtureResponse({
            "bars": adjusted_bars[:1], "next_page_token": "adjusted-page-2",
        }),
        FixtureResponse({
            "bars": adjusted_bars[1:], "next_page_token": None,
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


def assert_fixture_quality_report(quality: object, persisted_fingerprint: str) -> str:
    if not isinstance(quality, dict):
        raise AssertionError(f"Market-data quality report is not an object: {quality!r}")
    expected = {
        "symbol": "SPY",
        "start": START.isoformat(),
        "end": END.isoformat(),
        "valid": False,
        "expected_sessions": len(SESSIONS),
        "observed_sessions": len(RETURNED_SESSIONS),
        "missing_sessions": [START.isoformat()],
        "duplicate_sessions": [],
        "unexpected_sessions": [],
        "corporate_actions_status_counts": {
            "unknown": 0,
            "snapshot": len(RETURNED_SESSIONS),
            "verified": 0,
        },
        "snapshot_sha256": persisted_fingerprint,
    }
    mismatches = {
        name: {"actual": quality.get(name), "expected": value}
        for name, value in expected.items()
        if quality.get(name) != value
    }
    if mismatches:
        raise AssertionError(
            "Market-data quality report differs from the partial-range fixture: "
            f"{mismatches}"
        )
    return quality["snapshot_sha256"]


def require_supported_browser_platform(system: str, machine: str) -> None:
    if system != "Linux" and not (system == "Darwin" and machine == "arm64"):
        raise SystemExit(
            "This browser acceptance check is supported on Colab/Linux or macOS ARM64."
        )


def main() -> None:
    require_supported_browser_platform(platform.system(), platform.machine())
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
                CorporateActionEvent,
                DailyOHLCV,
                ParquetMarketDataStore,
                ingest_daily,
            )
            from quantlab_core.backtest_store import input_bars_sha256

            settings = Settings.from_env()
            database_key = str(settings.database_path.resolve())
            database = settings.market_data_dir / "market.duckdb"
            stale_action = CorporateActionEvent(
                STALE_ACTION_ID,
                "cash_dividends",
                date(2023, 12, 29),
                END,
                "f" * 64,
            )
            stale_bars = tuple(
                DailyOHLCV(
                    "SPY", day, 80 + index, 83 + index, 79 + index, 81 + index, 1,
                    "Alpaca", "Alpaca historical bars feed=iex; adjustment=all; rights unverified",
                    dividend_cash=0.1 + index / 10,
                    split_factor=0.5 if day == SESSION else 1,
                    data_origin="provider_api",
                    corporate_actions_status="unknown",
                    corporate_action_events=(stale_action,) if day == END else (),
                )
                for index, day in enumerate(SESSIONS)
            )
            legacy_bar = DailyOHLCV(
                "QQQ", SESSION, 70, 72, 69, 71, 2,
                provider="legacy-fixture",
                license="legacy fixture",
                corporate_actions_status="unknown",
            )
            with ParquetMarketDataStore(database) as store:
                store.put((*stale_bars, legacy_bar))

            observations: dict[str, object] = {}
            target_writes: list[str] = []
            server = uvicorn.Server(uvicorn.Config(api.app, log_level="error"))
            server_thread = threading.Thread(
                target=server.run, kwargs={"sockets": [server_socket]}, daemon=True
            )
            server_thread.start()
            provider_patch = None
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

                test_credentials = {
                    "ALPACA_PAPER_API_KEY": "fixture-only-api-key",
                    "ALPACA_PAPER_SECRET_KEY": "fixture-only-secret",
                }
                test_credentials_enabled = {"value": False}

                def fixture_credential(name: str) -> str | None:
                    return (
                        test_credentials.get(name)
                        if test_credentials_enabled["value"]
                        else None
                    )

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
                    if day in RETURNED_SESSIONS
                ]
                expected_event_rows = []
                expected_sessions = {day.isoformat() for day in RETURNED_SESSIONS}
                for response in fixture_responses[4:]:
                    for action_type, actions in response.payload["corporate_actions"].items():
                        for action in actions:
                            if action["ex_date"] in expected_sessions:
                                expected_event_rows.append(
                                    [
                                        action["ex_date"],
                                        action_type,
                                        action["process_date"],
                                        action["id"],
                                        hashlib.sha256(
                                            json.dumps(
                                                action,
                                                sort_keys=True,
                                                separators=(",", ":"),
                                                allow_nan=False,
                                            ).encode("utf-8")
                                        ).hexdigest(),
                                    ]
                                )
                expected_event_rows.sort(key=lambda row: (row[0], row[3]))

                bar_fields = (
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
                )

                def field(value, name):
                    return value[name] if isinstance(value, dict) else getattr(value, name)

                def bar_rows(bars):
                    return [
                        (
                            date.fromisoformat(session) if isinstance(session, str) else session,
                            *(field(bar, name) for name in bar_fields[1:]),
                        )
                        for bar in bars
                        for session in (field(bar, "session"),)
                    ]

                def parquet_bar_rows(frame):
                    return bar_rows(frame.select(*bar_fields).to_dicts())

                def event_rows(bars):
                    rows = [
                        [
                            normalized_date(field(event, "effective_date")),
                            field(event, "action_type"),
                            normalized_date(field(event, "process_date")),
                            field(event, "event_id"),
                            field(event, "record_sha256"),
                        ]
                        for bar in bars
                        for event in field(bar, "corporate_action_events")
                    ]
                    return sorted(rows, key=lambda row: (row[0], row[3]))

                def parquet_event_rows(frame):
                    return event_rows(
                        [
                            {"corporate_action_events": json.loads(value or "[]")}
                            for value in frame.get_column(
                                "corporate_action_events"
                            ).to_list()
                        ]
                    )

                def normalized_date(value):
                    return value.isoformat() if isinstance(value, date) else value

                expected_daily_rows = [
                    [row[0].isoformat(), *(str(int(value)) for value in row[1:6])]
                    for row in expected_rows
                ]

                def read_ui_snapshot_rows(section):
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
                    event_rows = [
                        [cell.inner_text() for cell in row.get_by_role("cell").all()]
                        for row in section.get_by_role(
                            "table", name="Persisted provider corporate-action event provenance"
                        ).get_by_role("row").all()[1:]
                    ]
                    section.get_by_text("View daily OHLCV records", exact=True).click()
                    return daily_rows, event_rows

                def assert_no_job_and_provider_call(label):
                    with page.expect_response(
                        lambda response: urlsplit(response.url).path
                        == "/api/market-data/SPY/ingest"
                        and response.request.method == "POST"
                    ) as response_info:
                        section.get_by_role("button", name="Download / update").click()
                    response = response_info.value
                    if response.status != 503:
                        raise AssertionError(
                            f"{label} ingestion did not fail closed: HTTP {response.status}"
                        )
                    job_response = page.request.get(
                        f"{base_url}/api/market-data/ingestions/1"
                    )
                    if job_response.status != 404:
                        raise AssertionError(
                            f"{label} ingestion created a durable job: HTTP {job_response.status}"
                        )
                    if fixture_calls:
                        raise AssertionError(
                            f"{label} ingestion reached the provider fixture."
                        )
                    observations[f"{label}_status"] = response.status
                    observations[f"{label}_job"] = job_response.status
                    observations[f"{label}_provider_calls"] = len(fixture_calls)
                    return response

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
                                    "Alpaca did not receive the expected raw/adjusted-bar "
                                    "request range."
                            )
                    elif (
                        query.get("symbols") != ["SPY"]
                        or query.get("start") != [date.min.isoformat()]
                        or query.get("end") != [date.today().isoformat()]
                        or query.get("data_quality") != ["complete"]
                    ):
                        raise AssertionError(
                            "Alpaca did not receive the complete corporate-action snapshot request."
                        )
                    return fixture_responses[len(fixture_calls) - 1]

                provider_patch = patch(
                    "quantlab_core.market_data.urlopen", side_effect=fixture_urlopen
                )
                provider_patch.start()
                with patch("app.main.get_credential", side_effect=fixture_credential):
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True)
                        try:
                            page = browser.new_page(viewport={"width": 1280, "height": 900})
                            ingestion_status_responses = []

                            def record_target_write(request) -> None:
                                if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                                    path = urlsplit(request.url).path
                                    if any(
                                        part in path.lower()
                                        for part in ("order", "portfolio", "target")
                                    ):
                                        target_writes.append(f"{request.method} {path}")

                            def record_ingestion_status(response) -> None:
                                if (
                                    response.request.method == "GET"
                                    and urlsplit(response.url).path.startswith(
                                        "/api/market-data/ingestions/"
                                    )
                                ):
                                    ingestion_status_responses.append(response)

                            page.on("request", record_target_write)
                            page.on("response", record_ingestion_status)
                            page.goto(f"{base_url}/#market-data", wait_until="domcontentloaded")
                            section = page.get_by_role("region", name="Market data lookup")
                            section.get_by_label("Instrument symbol").fill("SPY")
                            section.get_by_label("Start date").fill(START.isoformat())
                            section.get_by_label("End date").fill(END.isoformat())
                            section.get_by_label("Historical data provider").select_option("alpaca")
                            section.get_by_role("button", name="Retrieve history").click()
                            section.get_by_text(
                                "Stored operator-review metadata: 0 of 3 returned bars have an "
                                "attestation; 3 have none.",
                                exact=False,
                            ).wait_for(timeout=15000)

                            stale_response = page.request.get(
                                f"{base_url}/api/market-data/SPY?start={START}&end={END}"
                            )
                            stale_api_bars = stale_response.json()
                            if (
                                stale_response.status != 200
                                or len(stale_api_bars) != len(SESSIONS)
                                or any(
                                    bar["open"] != 80 + index
                                    for index, bar in enumerate(stale_api_bars)
                                )
                            ):
                                raise AssertionError("The stale fixture snapshot was not loaded.")
                            if STALE_ACTION_ID not in {
                                event["event_id"]
                                for bar in stale_api_bars
                                for event in bar["corporate_action_events"]
                            }:
                                raise AssertionError(
                                    "The stale fixture action event was not seeded before refresh."
                                )
                            stale_quality_response = page.request.get(
                                f"{base_url}/api/market-data/SPY/quality?start={START}&end={END}"
                            )
                            if (
                                stale_quality_response.status != 200
                                or stale_quality_response.json()["corporate_actions_status_counts"]
                                != {"unknown": 3, "snapshot": 0, "verified": 0}
                            ):
                                raise AssertionError(
                                    "Unattested legacy bars did not remain unknown before refresh."
                                )

                            gated_response = assert_no_job_and_provider_call("no_review")
                            observations["gated_ingestion_status"] = gated_response.status
                            gate_error = section.get_by_role("alert")
                            gate_error.wait_for(timeout=15000)
                            gate_message = gate_error.inner_text()
                            if (
                                "provider review must permit persistent market-data retention"
                                not in gate_message
                            ):
                                raise AssertionError(
                                    "The Market Data page did not render the Alpaca review gate: "
                                    f"{gate_message}"
                                )
                            observations["gated_ingestion_message"] = gate_message
                            observations["gated_ingestion_job"] = observations["no_review_job"]

                            with patch.dict(
                                os.environ,
                                {
                                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON":
                                        TEST_ONLY_RIGHTS_REVIEW_JSON
                                },
                            ):
                                no_credentials_response = assert_no_job_and_provider_call(
                                    "no_credentials"
                                )
                                if no_credentials_response.json().get("detail") != (
                                    "market-data provider is not configured"
                                ):
                                    raise AssertionError(
                                        "The valid-review missing-credentials request did not "
                                        "return the credential-specific error."
                                    )

                            with ParquetMarketDataStore(database) as store:
                                nonaffirmative_bars = ingest_daily(
                                    AlpacaMarketDataProvider(
                                        "fixture-only-api-key", "fixture-only-secret"
                                    ),
                                    store,
                                    "SPY",
                                    START,
                                    END,
                                    rights_review_json=NONAFFIRMATIVE_TEST_REVIEW_JSON,
                                )
                            if len(nonaffirmative_bars) != len(RETURNED_SESSIONS) or any(
                                bar.rights_review_json != NONAFFIRMATIVE_TEST_REVIEW_JSON
                                or bar.corporate_actions_status != "snapshot"
                                for bar in nonaffirmative_bars
                            ):
                                raise AssertionError(
                                    "Direct fixture ingestion did not persist the explicit "
                                    "nonaffirmative review and snapshot status."
                                )
                            if any(
                                bar.session == START
                                or any(
                                    event.event_id == STALE_ACTION_ID
                                    for event in bar.corporate_action_events
                                )
                                for bar in nonaffirmative_bars
                            ):
                                raise AssertionError(
                                    "Full-range refresh retained an omitted bar or action event."
                                )
                            if len(fixture_calls) != len(expected_requests):
                                raise AssertionError(
                                    "Direct fixture ingestion did not consume the mocked "
                                    "Alpaca response sequence."
                                )
                            observations["nonaffirmative_fixture_calls"] = len(fixture_calls)

                            section.get_by_role("button", name="Retrieve history").click()
                            section.get_by_text(
                                f"Stored operator-review metadata: {len(RETURNED_SESSIONS)} of "
                                f"{len(RETURNED_SESSIONS)} returned bars have an "
                                "attestation; 0 have none.",
                                exact=False,
                            ).wait_for(timeout=15000)
                            section.get_by_text(
                                f"0 verified · {len(RETURNED_SESSIONS)} snapshot · "
                                "0 unknown rows",
                                exact=True,
                            ).wait_for()
                            section.get_by_text(
                                "Corporate-action status is unverified for some or all rows.",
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
                            for review_text in (
                                "local retention not permitted by operator review",
                                "derived artifacts not permitted by operator review",
                                "cloud processing not permitted by operator review",
                            ):
                                review_group.get_by_text(review_text, exact=False).wait_for()

                            nonaffirmative_ui_rows, nonaffirmative_ui_events = (
                                read_ui_snapshot_rows(section)
                            )
                            if (
                                nonaffirmative_ui_rows != expected_daily_rows
                                or nonaffirmative_ui_events != expected_event_rows
                            ):
                                raise AssertionError(
                                    "The UI did not render the all-false fixture bars and actions."
                                )

                            nonaffirmative_response = page.request.get(
                                f"{base_url}/api/market-data/SPY?start={START}&end={END}"
                            )
                            nonaffirmative_quality_response = page.request.get(
                                f"{base_url}/api/market-data/SPY/quality?start={START}&end={END}"
                            )
                            if (
                                nonaffirmative_response.status != 200
                                or nonaffirmative_quality_response.status != 200
                            ):
                                raise AssertionError(
                                    "The nonaffirmative fixture snapshot was not readable "
                                    "through the API."
                                )
                            nonaffirmative_api_bars = nonaffirmative_response.json()
                            nonaffirmative_quality = nonaffirmative_quality_response.json()
                            if len(nonaffirmative_api_bars) != len(RETURNED_SESSIONS) or any(
                                bar["operator_rights_attestation"]
                                != NONAFFIRMATIVE_TEST_REVIEW
                                or bar["corporate_actions_status"] != "snapshot"
                                for bar in nonaffirmative_api_bars
                            ) or nonaffirmative_quality[
                                "corporate_actions_status_counts"
                            ] != {
                                "unknown": 0,
                                "snapshot": len(RETURNED_SESSIONS),
                                "verified": 0,
                            }:
                                raise AssertionError(
                                    "The API did not expose the nonaffirmative persisted "
                                    "fixture snapshot."
                                )
                            with ParquetMarketDataStore(database) as store:
                                nonaffirmative_persisted = store.get_daily(
                                    "SPY", START, END
                                )
                            nonaffirmative_parquet = pl.read_parquet(
                                database.with_suffix(".parquet")
                            ).filter(pl.col("symbol") == "SPY").sort("session")
                            if (
                                len(nonaffirmative_persisted) != len(RETURNED_SESSIONS)
                                or nonaffirmative_parquet.height != len(RETURNED_SESSIONS)
                                or any(
                                    bar.rights_review_json
                                    != NONAFFIRMATIVE_TEST_REVIEW_JSON
                                    or bar.corporate_actions_status != "snapshot"
                                    for bar in nonaffirmative_persisted
                                )
                                or nonaffirmative_parquet.get_column(
                                    "rights_review_json"
                                ).to_list()
                                != [NONAFFIRMATIVE_TEST_REVIEW_JSON]
                                * len(RETURNED_SESSIONS)
                                or bar_rows(nonaffirmative_persisted) != expected_rows
                                or parquet_bar_rows(nonaffirmative_parquet) != expected_rows
                                or bar_rows(nonaffirmative_api_bars) != expected_rows
                                or event_rows(nonaffirmative_persisted) != expected_event_rows
                                or parquet_event_rows(nonaffirmative_parquet)
                                != expected_event_rows
                                or event_rows(nonaffirmative_api_bars) != expected_event_rows
                            ):
                                raise AssertionError(
                                    "The all-false fixture bars or actions differ across "
                                    "DuckDB, Parquet, and API."
                                )
                            nonaffirmative_sessions = {
                                bar.session for bar in nonaffirmative_persisted
                            }
                            nonaffirmative_event_ids = {
                                event.event_id
                                for bar in nonaffirmative_persisted
                                for event in bar.corporate_action_events
                            }
                            if (
                                START in nonaffirmative_sessions
                                or STALE_ACTION_ID in nonaffirmative_event_ids
                            ):
                                raise AssertionError(
                                    "Full-range refresh retained the omitted legacy bar "
                                    "or action event."
                                )

                            legacy_api_response = page.request.get(
                                f"{base_url}/api/market-data/QQQ?start={SESSION}&end={SESSION}"
                            )
                            legacy_quality_response = page.request.get(
                                f"{base_url}/api/market-data/QQQ/quality?start={SESSION}&end={SESSION}"
                            )
                            if (
                                legacy_api_response.status != 200
                                or legacy_quality_response.status != 200
                            ):
                                raise AssertionError(
                                    "The pre-existing legacy fixture bar was not readable."
                                )
                            legacy_api_bars = legacy_api_response.json()
                            with ParquetMarketDataStore(database) as store:
                                legacy_persisted = store.get_daily("QQQ", SESSION, SESSION)
                            legacy_parquet = pl.read_parquet(
                                database.with_suffix(".parquet")
                            ).filter(pl.col("symbol") == "QQQ").sort("session")
                            if (
                                len(legacy_api_bars) != 1
                                or legacy_api_bars[0]["corporate_actions_status"] != "unknown"
                                or legacy_api_bars[0]["operator_rights_attestation"] is not None
                                or legacy_quality_response.json()[
                                    "corporate_actions_status_counts"
                                ]
                                != {"unknown": 1, "snapshot": 0, "verified": 0}
                                or len(legacy_persisted) != 1
                                or legacy_persisted[0].corporate_actions_status != "unknown"
                                or legacy_persisted[0].rights_review_json is not None
                                or legacy_parquet.height != 1
                                or legacy_parquet.get_column(
                                    "corporate_actions_status"
                                ).to_list()
                                != ["unknown"]
                                or legacy_parquet.get_column("rights_review_json").to_list()
                                != [None]
                            ):
                                raise AssertionError(
                                    "The pre-existing unattested legacy bar did not remain "
                                    "unknown across API and storage."
                                )
                            observations["nonaffirmative_market_data"] = (
                                nonaffirmative_api_bars
                            )
                            observations["nonaffirmative_quality"] = (
                                nonaffirmative_quality
                            )
                            fixture_calls.clear()

                            with ParquetMarketDataStore(database) as store:
                                store.replace_range("SPY", START, END, stale_bars)
                                store.put((legacy_bar,))
                                prequeue_spy = store.get_daily("SPY", START, END)
                                prequeue_legacy = store.get_daily("QQQ", SESSION, SESSION)
                            if (
                                len(prequeue_spy) != len(SESSIONS)
                                or any(
                                    bar.corporate_actions_status != "unknown"
                                    or bar.rights_review_json is not None
                                    for bar in prequeue_spy
                                )
                                or not any(
                                    event.event_id == STALE_ACTION_ID
                                    for bar in prequeue_spy
                                    for event in bar.corporate_action_events
                                )
                                or len(prequeue_legacy) != 1
                                or prequeue_legacy[0].corporate_actions_status != "unknown"
                                or prequeue_legacy[0].rights_review_json is not None
                            ):
                                raise AssertionError(
                                    "The queued-refresh stale bars, action, or legacy row "
                                    "were not reseeded."
                                )
                            section.get_by_role("button", name="Retrieve history").click()
                            section.get_by_text(
                                "Stored operator-review metadata: 0 of 3 returned bars have an "
                                "attestation; 3 have none.",
                                exact=False,
                            ).wait_for(timeout=15000)

                            test_credentials_enabled["value"] = True
                            with patch.dict(
                                os.environ,
                                {
                                    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON":
                                        TEST_ONLY_RIGHTS_REVIEW_JSON
                                },
                            ):
                                with page.expect_response(
                                    lambda response: urlsplit(response.url).path
                                    == "/api/market-data/SPY/ingest"
                                    and response.request.method == "POST"
                                ) as queued_response_info:
                                    section.get_by_role(
                                        "button", name="Download / update"
                                    ).click()
                                queued_response = queued_response_info.value
                                if queued_response.status != 202:
                                    raise AssertionError(
                                        "Fixture Alpaca ingestion was not queued: "
                                        f"HTTP {queued_response.status}"
                                    )
                                queued = queued_response.json()
                                job_id = queued["id"]
                                if (
                                    queued["status"] != "queued"
                                    or queued["rights_review"] != TEST_ONLY_RIGHTS_REVIEW
                                ):
                                    raise AssertionError(
                                        "The queued fixture job did not retain its test-only "
                                        "review."
                                    )
                                observations["queued_ingestion"] = queued

                                section.get_by_text(
                                    f"Stored operator-review metadata: {len(RETURNED_SESSIONS)} "
                                    f"of {len(RETURNED_SESSIONS)} returned bars have an "
                                    "attestation; 0 have none.",
                                    exact=False,
                                ).wait_for(timeout=30000)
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
                                    TEST_ONLY_RIGHTS_REVIEW["terms_url"], exact=False
                                ).wait_for()
                                for review_text in (
                                    "local retention permitted by operator review",
                                    "derived artifacts not permitted by operator review",
                                    "cloud processing not permitted by operator review",
                                ):
                                    review_group.get_by_text(review_text, exact=False).wait_for()

                                completed_response = page.request.get(
                                    f"{base_url}/api/market-data/ingestions/{job_id}"
                                )
                                if (
                                    completed_response.status != 200
                                    or completed_response.json()["status"] != "completed"
                                    or completed_response.json()["row_count"]
                                    != len(RETURNED_SESSIONS)
                                ):
                                    raise AssertionError(
                                        "The queued fixture worker did not complete all "
                                        "returned rows "
                                        f"(HTTP {completed_response.status})."
                                    )
                                if not any(
                                    response.json()["status"] == "completed"
                                    for response in ingestion_status_responses
                                ):
                                    raise AssertionError(
                                        "The browser did not observe the completed ingestion "
                                        "status."
                                    )
                                observations["completed_ingestion"] = completed_response.json()

                                section.get_by_text(
                                    f"0 verified · {len(RETURNED_SESSIONS)} snapshot · "
                                    "0 unknown rows",
                                    exact=True,
                                ).wait_for()
                                section.get_by_text(
                                    "Alpaca / Alpaca historical bars feed=iex; adjustment=all; "
                                    "rights unverified",
                                    exact=True,
                                ).wait_for()
                                section.get_by_text(
                                    "Corporate-action status is unverified for some or all rows.",
                                    exact=False,
                                ).wait_for()
                                positive_ui_rows, positive_ui_events = read_ui_snapshot_rows(
                                    section
                                )
                                if (
                                    positive_ui_rows != expected_daily_rows
                                    or positive_ui_events != expected_event_rows
                                ):
                                    raise AssertionError(
                                        "The UI did not render all queued fixture bars and actions."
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
                                queued_legacy_response = page.request.get(
                                    f"{base_url}/api/market-data/QQQ?"
                                    f"start={SESSION}&end={SESSION}"
                                )
                                if queued_legacy_response.status != 200:
                                    raise AssertionError(
                                        "The queued refresh made the legacy API row unreadable: "
                                        f"HTTP {queued_legacy_response.status}"
                                    )
                                queued_legacy_bars = queued_legacy_response.json()
                                if (
                                    len(queued_legacy_bars) != 1
                                    or queued_legacy_bars[0]["corporate_actions_status"]
                                    != "unknown"
                                    or queued_legacy_bars[0][
                                        "operator_rights_attestation"
                                    ]
                                    is not None
                                ):
                                    raise AssertionError(
                                        "The queued refresh changed the unattested legacy API "
                                        "bar from unknown."
                                    )
                                observations["legacy_market_data_after_queue"] = (
                                    queued_legacy_bars
                                )
                                with ParquetMarketDataStore(database) as store:
                                    queued_legacy_persisted = store.get_daily(
                                        "QQQ", SESSION, SESSION
                                    )
                                queued_legacy_parquet = pl.read_parquet(
                                    database.with_suffix(".parquet")
                                ).filter(pl.col("symbol") == "QQQ").sort("session")
                                if (
                                    len(queued_legacy_persisted) != 1
                                    or queued_legacy_persisted[
                                        0
                                    ].corporate_actions_status
                                    != "unknown"
                                    or queued_legacy_persisted[0].rights_review_json
                                    is not None
                                    or queued_legacy_parquet.height != 1
                                    or queued_legacy_parquet.get_column(
                                        "corporate_actions_status"
                                    ).to_list()
                                    != ["unknown"]
                                    or queued_legacy_parquet.get_column(
                                        "rights_review_json"
                                    ).to_list()
                                    != [None]
                                ):
                                    raise AssertionError(
                                        "The queued refresh changed the unattested legacy "
                                        "QQQ bar from unknown in storage."
                                    )
                                quality_response = page.request.get(
                                    f"{base_url}/api/market-data/SPY/quality?start={START}&end={END}"
                                )
                                if quality_response.status != 200:
                                    raise AssertionError(
                                        "Refreshed market-data quality read failed: "
                                        f"HTTP {quality_response.status}"
                                    )
                                observations["quality"] = quality_response.json()
                                fingerprint = observations["quality"]["snapshot_sha256"]
                                section.get_by_text(
                                    "SHA-256 fingerprint of bars currently stored in the "
                                    f"requested range: {fingerprint}",
                                    exact=False,
                                ).wait_for()
                                section.get_by_label("Instrument symbol").fill("QQQ")
                                section.get_by_label("Start date").fill(SESSION.isoformat())
                                section.get_by_label("End date").fill(SESSION.isoformat())
                                section.get_by_role(
                                    "button", name="Retrieve history"
                                ).click()
                                section.get_by_text(
                                    "0 verified · 0 snapshot · 1 unknown rows",
                                    exact=True,
                                ).wait_for(timeout=15000)
                                section.get_by_text(
                                    "Corporate-action status is unverified for some or all rows.",
                                    exact=False,
                                ).wait_for()
                            test_credentials_enabled["value"] = False
                        finally:
                            browser.close()
            finally:
                try:
                    server.should_exit = True
                    server_thread.join(timeout=60)
                    if server_thread.is_alive():
                        server.force_exit = True
                        server_thread.join(timeout=5)
                    server_socket.close()
                    if server_thread.is_alive():
                        raise RuntimeError("QuantLab API did not shut down cleanly.")
                finally:
                    try:
                        engine = api._engines.pop(database_key, None)
                        api._migrated_databases.discard(database_key)
                        if engine is not None:
                            engine.dispose()
                    finally:
                        if provider_patch is not None:
                            provider_patch.stop()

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
            if observations.get("queued_ingestion", {}).get("status") != "queued":
                raise AssertionError("Fixture Alpaca ingestion was not queued.")
            if observations.get("completed_ingestion", {}).get("status") != "completed":
                raise AssertionError("Fixture Alpaca worker did not complete the queued job.")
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
            parquet_all = pl.read_parquet(database.with_suffix(".parquet"))
            parquet = parquet_all.filter(pl.col("symbol") == "SPY").sort("session")
            if (
                len(persisted) != len(RETURNED_SESSIONS)
                or parquet.height != len(RETURNED_SESSIONS)
            ):
                raise AssertionError(
                    "Ingestion did not replace the full requested DuckDB and Parquet range."
                )
            if any(
                bar.rights_review_json != TEST_ONLY_RIGHTS_REVIEW_JSON for bar in persisted
            ) or (
                "rights_review_json" not in parquet.columns
                or parquet.get_column("rights_review_json").to_list()
                != [TEST_ONLY_RIGHTS_REVIEW_JSON] * parquet.height
            ):
                raise AssertionError("Fixture-only review differs across DuckDB and Parquet.")
            persisted_rows = bar_rows(persisted)
            parquet_rows = parquet_bar_rows(parquet)
            api_bars = observations.get("market_data")
            if not isinstance(api_bars, list) or any(
                bar.get("operator_rights_attestation") != TEST_ONLY_RIGHTS_REVIEW
                for bar in api_bars
            ):
                raise AssertionError("API did not expose the test-only review for every bar.")
            api_rows = bar_rows(api_bars) if isinstance(api_bars, list) else []
            if (
                persisted_rows != expected_rows
                or parquet_rows != expected_rows
                or api_rows != expected_rows
            ):
                raise AssertionError(
                    "The refreshed API, DuckDB, or Parquet snapshot differs from the fixture."
                )
            persisted_event_rows = event_rows(persisted)
            api_event_rows = event_rows(api_bars)
            parquet_events = parquet_event_rows(parquet)
            if any(
                rows != expected_event_rows
                for rows in (persisted_event_rows, parquet_events, api_event_rows)
            ):
                raise AssertionError(
                    "Corporate-action event records or hashes differ across API and storage."
                )
            persisted_sessions = {bar.session for bar in persisted}
            api_sessions = {date.fromisoformat(bar["session"]) for bar in api_bars}
            parquet_sessions = set(parquet.get_column("session").to_list())
            persisted_event_ids = {
                event.event_id
                for bar in persisted
                for event in bar.corporate_action_events
            }
            api_event_ids = {
                event["event_id"]
                for bar in api_bars
                for event in bar["corporate_action_events"]
            }
            parquet_event_ids = {row[3] for row in parquet_events}
            if any(
                START in sessions for sessions in (
                    persisted_sessions, api_sessions, parquet_sessions
                )
            ) or any(
                STALE_ACTION_ID in event_ids
                for event_ids in (persisted_event_ids, api_event_ids, parquet_event_ids)
            ):
                raise AssertionError(
                    "The queued refresh retained the omitted Jan 2 bar or stale action "
                    "in API, DuckDB, or Parquet."
                )
            queued_legacy_bars = observations.get("legacy_market_data_after_queue")
            if (
                not isinstance(queued_legacy_bars, list)
                or len(queued_legacy_bars) != 1
                or queued_legacy_bars[0]["corporate_actions_status"] != "unknown"
                or queued_legacy_bars[0]["operator_rights_attestation"] is not None
                or len(queued_legacy_persisted) != 1
                or queued_legacy_persisted[0].corporate_actions_status != "unknown"
                or queued_legacy_persisted[0].rights_review_json is not None
                or queued_legacy_parquet.height != 1
                or queued_legacy_parquet.get_column(
                    "corporate_actions_status"
                ).to_list() != ["unknown"]
                or queued_legacy_parquet.get_column("rights_review_json").to_list()
                != [None]
            ):
                raise AssertionError(
                    "The queued refresh changed the unattested legacy QQQ bar from unknown "
                    "in API, DuckDB, or Parquet."
                )
            quality = observations.get("quality")
            observations["snapshot_sha256"] = assert_fixture_quality_report(
                quality, input_bars_sha256(persisted)
            )
            if any(name in os.environ for name in FORBIDDEN_ENV):
                raise AssertionError("Alpaca credential or rights-review env was present.")

    print(
        "ALPACA_FIXTURE_VERTICAL=PASS "
        f"SOURCE_SHA={revision} NO_REVIEW={observations['gated_ingestion_status']} "
        f"QUEUED={observations['completed_ingestion']['status']} "
        f"BAR_FIXTURE_CALLS={len(fixture_calls)} "
        f"SPY_DUCKDB_ROWS={len(persisted)} SPY_PARQUET_ROWS={parquet.height} "
        f"SNAPSHOT_SHA256={observations['snapshot_sha256']}"
    )


if __name__ == "__main__":
    main()
