#!/usr/bin/env python3
"""Run a browser-to-API Alpaca ingestion flow with synthetic provider responses."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import socket
import subprocess
import tempfile
import threading
import time
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen as health_urlopen

ROOT = Path(__file__).resolve().parents[1]
STATIC_SOURCE_REVISION_MARKER = "quantlab-source-revision.txt"
FULL_GIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
START = date(2024, 1, 2)
SESSION = date(2024, 1, 3)
END = date(2024, 1, 4)
SESSIONS = (START, SESSION, END)
RETURNED_SESSIONS = SESSIONS[1:]
STALE_ACTION_ID = "00000000-0000-0000-0000-000000000025"
LOCAL_VISUALIZATION_DENIAL = "market-data review does not affirm local visualization"
DAILY_BAR_TABLE_CAPTION = (
    "Persisted daily bars · raw and adjusted OHLCV · price currency unspecified · "
    "volume in shares"
)
FORBIDDEN_ENV = (
    "TIINGO_API_TOKEN",
    "TIINGO_RIGHTS_REVIEW_JSON",
    "ALPACA_PAPER_API_KEY",
    "ALPACA_PAPER_SECRET_KEY",
    "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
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


def expected_ui_daily_rows(expected_rows: list[tuple[object, ...]]) -> list[list[str]]:
    """Format expected raw and adjusted OHLCV values as rendered table cells."""
    return [
        [
            row[0].isoformat() if isinstance(row[0], date) else str(row[0]),
            *(
                "—" if value is None else format(value, ".15g")
                for value in row[1:11]
            ),
        ]
        for row in expected_rows
    ]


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
            "n": 1, "vw": 100 + index,
        }
        for index, day in enumerate(SESSIONS)
    ][1:]
    adjusted_bars = [
        {
            "t": f"{day.isoformat()}T05:00:00Z", "o": 89 + index,
            "h": 91 + index, "l": 88 + index, "c": 90 + index, "v": 20 + index,
            "n": 1, "vw": 90 + index,
        }
        for index, day in enumerate(SESSIONS)
    ][1:]
    dividend = {
        "id": "00000000-0000-0000-0000-000000000021",
        "process_date": "2023-12-29", "symbol": "SPY",
        "cusip": "123456789", "rate": 0.1, "currency": "USD",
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
    capital_gains_distribution = {
        "id": "00000000-0000-0000-0000-000000000026",
        "process_date": "2024-01-04", "symbol": "SPY",
        "cusip": "123456789", "currency": "USD", "ex_date": session,
        "long_term_rate": "0.12", "short_term_rate": "0.08",
    }
    return [
        FixtureResponse({
            "symbol": "SPY", "bars": bars[:1], "next_page_token": "bars-page-2",
        }),
        FixtureResponse({
            "symbol": "SPY", "bars": bars[1:], "next_page_token": None,
        }),
        FixtureResponse({
            "symbol": "SPY", "bars": adjusted_bars[:1], "next_page_token": "adjusted-page-2",
        }),
        FixtureResponse({
            "symbol": "SPY", "bars": adjusted_bars[1:], "next_page_token": None,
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
                "capital_gains_distributions": [capital_gains_distribution],
            },
            "next_page_token": None,
        }),
    ]


def assert_action_rejections_preserve_snapshot(database: Path) -> tuple[str, ...]:
    """Check malformed or unmatched action snapshots fail before persistence."""
    from quantlab_core import AlpacaMarketDataProvider, ParquetMarketDataStore, ingest_daily

    action = {
        "id": "00000000-0000-0000-0000-000000000031",
        "process_date": END.isoformat(), "symbol": "SPY", "cusip": "123456789",
        "rate": 0.3, "currency": "USD", "special": False, "foreign": False,
        "ex_date": SESSION.isoformat(),
    }
    unsupported_dated = {
        "id": "00000000-0000-0000-0000-000000000032",
        "process_date": END.isoformat(), "acquiree_symbol": "SPY",
        "acquiree_cusip": "123456789", "rate": 0.3, "acquirer_symbol": "QQQ",
        "effective_date": SESSION.isoformat(),
    }
    unsupported_undated = {
        "id": "00000000-0000-0000-0000-000000000033",
        "process_date": END.isoformat(), "acquiree_symbol": "SPY",
        "acquiree_cusip": "123456789", "rate": 0.3, "acquirer_symbol": "QQQ",
    }
    unit_split = {
        "id": "00000000-0000-0000-0000-000000000034",
        "process_date": END.isoformat(), "effective_date": SESSION.isoformat(),
        "old_symbol": "SPY", "old_cusip": "123456789", "old_rate": 1,
        "new_symbol": "SPY", "new_cusip": "123456789", "new_rate": 1,
        "alternate_symbol": "SPY.WS", "alternate_cusip": "987654321",
        "alternate_rate": 1,
    }
    capital_gains_distribution = {
        "id": "00000000-0000-0000-0000-000000000035",
        "process_date": END.isoformat(),
        "symbol": "SPY",
        "cusip": "123456789",
        "currency": "USD",
        "ex_date": SESSION.isoformat(),
        "long_term_rate": "0.12",
        "short_term_rate": "0.03",
    }
    scenarios = {
        "unsupported_dated_cash_merger": [{"cash_mergers": [unsupported_dated]}],
        "unsupported_undated_cash_merger": [{"cash_mergers": [unsupported_undated]}],
        "undatable": [
            {"cash_dividends": [{key: value for key, value in action.items() if key != "ex_date"}]}
        ],
        "non_usd": [{"cash_dividends": [{**action, "currency": "EUR"}]}],
        "capital-gains-non-usd": [
            {
                "capital_gains_distributions": [
                    {**capital_gains_distribution, "currency": "EUR"}
                ]
            }
        ],
        "capital-gains-missing-rates": [
            {
                "capital_gains_distributions": [
                    {
                        key: value
                        for key, value in capital_gains_distribution.items()
                        if key not in {"long_term_rate", "short_term_rate"}
                    }
                ]
            }
        ],
        "capital-gains-negative-rate": [
            {
                "capital_gains_distributions": [
                    {**capital_gains_distribution, "long_term_rate": "-0.01"}
                ]
            }
        ],
        "unit_split": [{"unit_splits": [unit_split]}],
        "duplicate": [
            {"cash_dividends": [action]}, {"cash_dividends": [action]},
        ],
        "revised": [
            {"cash_dividends": [action]},
            {"cash_dividends": [{**action, "rate": 0.4}]},
        ],
        "session_mismatch": [
            {"cash_dividends": [{**action, "ex_date": START.isoformat()}]}
        ],
    }
    parquet = database.with_suffix(".parquet")
    with ParquetMarketDataStore(database) as store:
        baseline = store.get_daily("SPY", START, END)
        if not baseline or not parquet.is_file():
            raise AssertionError("Action rejection check requires a persisted SPY snapshot.")
        snapshot = parquet.read_bytes()
        for label, action_pages in scenarios.items():
            action_responses = [
                FixtureResponse({
                    "corporate_actions": payload,
                    "next_page_token": (
                        f"actions-page-{index + 2}"
                        if index < len(action_pages) - 1 else None
                    ),
                })
                for index, payload in enumerate(action_pages)
            ]
            responses = [*provider_fixtures()[:4], *action_responses]
            with patch("quantlab_core.market_data.urlopen", side_effect=responses):
                try:
                    ingest_daily(
                        AlpacaMarketDataProvider("fixture-only-api-key", "fixture-only-secret"),
                        store, "SPY", START, END,
                    )
                except ValueError as error:
                    expected = (
                        "no matching raw bar session"
                        if label == "session_mismatch"
                        else "invalid or ambiguous Alpaca corporate-action record"
                    )
                    if expected not in str(error):
                        raise AssertionError(
                            f"{label} action failed for the wrong reason: {error}"
                        ) from error
                else:
                    raise AssertionError(f"{label} Alpaca action was accepted.")
            if store.get_daily("SPY", START, END) != baseline:
                raise AssertionError(f"{label} action partially changed stored daily bars.")
            if parquet.read_bytes() != snapshot:
                raise AssertionError(f"{label} action partially changed the Parquet snapshot.")
    return tuple(scenarios)


def assert_no_order_or_portfolio_target_rows(api: object, database_key: str) -> None:
    """Ensure the fixture flow did not persist ingestion or execution state."""
    with api.Session(api._engines[database_key]) as session:
        if session.scalars(api.select(api.MarketDataIngestionJob)).all():
            raise AssertionError("Fixture vertical created a market-data ingestion job.")
        if session.scalars(api.select(api.BrokerOrderIntent)).all():
            raise AssertionError("Fixture vertical created a broker order intent.")
        if session.scalars(api.select(api.SupervisedPaperTargetSnapshot)).all():
            raise AssertionError("Fixture vertical created a portfolio target.")


def assert_synthetic_quality_report(quality: object, persisted_fingerprint: str) -> str:
    if not isinstance(quality, dict):
        raise AssertionError(f"Market-data quality report is not an object: {quality!r}")
    expected = {
        "symbol": "SPY",
        "start": START.isoformat(),
        "end": END.isoformat(),
        "valid": True,
        "expected_sessions": len(SESSIONS),
        "observed_sessions": len(SESSIONS),
        "missing_sessions": [],
        "duplicate_sessions": [],
        "unexpected_sessions": [],
        "corporate_actions_status_counts": {
            "unknown": 0,
            "snapshot": 0,
            "verified": len(SESSIONS),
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
            "Market-data quality report differs from the synthetic demo fixture: "
            f"{mismatches}"
        )
    return quality["snapshot_sha256"]


def require_supported_browser_platform(system: str, machine: str) -> None:
    if system != "Linux" and not (system == "Darwin" and machine == "arm64"):
        raise SystemExit(
            "This browser acceptance check is supported on Colab/Linux or macOS ARM64."
        )


def checked_out_source_sha() -> str:
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not FULL_GIT_SHA.fullmatch(revision):
        raise RuntimeError("Could not resolve the checked-out source to a full Git SHA.")
    return revision


def require_clean_tracked_worktree() -> None:
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if status:
        raise RuntimeError(
            "Fixture acceptance requires a clean tracked source checkout."
        )


class _StaticSourceRevisionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.revisions: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "meta":
            return
        attributes = dict(attrs)
        if attributes.get("name") == "quantlab-source-revision":
            self.revisions.append(attributes.get("content"))


def require_static_export_for_revision(static_dir: Path, source_sha: str) -> None:
    if not FULL_GIT_SHA.fullmatch(source_sha):
        raise ValueError("Static export requires a full lowercase source SHA.")
    index = static_dir / "index.html"
    marker = static_dir / STATIC_SOURCE_REVISION_MARKER
    if static_dir.is_symlink() or not static_dir.is_dir():
        raise RuntimeError("Static export directory is missing or is a symlink.")
    if index.is_symlink() or not index.is_file():
        raise RuntimeError("Static export index is missing or is a symlink.")
    if marker.is_symlink() or not marker.is_file():
        raise RuntimeError("Static export source revision marker is missing or is a symlink.")
    try:
        marker_revision = marker.read_text(encoding="ascii")
    except UnicodeDecodeError as error:
        raise RuntimeError("Static export source revision marker is invalid.") from error
    if marker_revision != f"{source_sha}\n":
        raise RuntimeError("Static export source revision does not match checkout HEAD.")
    try:
        index_html = index.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise RuntimeError("Static export HTML is invalid.") from error
    parser = _StaticSourceRevisionParser()
    parser.feed(index_html)
    parser.close()
    if parser.revisions != [source_sha]:
        raise RuntimeError(
            "Static export HTML source revision does not match checkout HEAD."
        )


def main() -> None:
    require_supported_browser_platform(platform.system(), platform.machine())
    static_dir = ROOT / "apps" / "web" / "out"
    revision = checked_out_source_sha()
    require_clean_tracked_worktree()
    require_static_export_for_revision(static_dir, revision)

    env = {
        "QUANTLAB_STATIC_DIR": str(static_dir),
        "QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS": "1",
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
            from quantlab_core.synthetic import is_verified_synthetic_bar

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

                def parquet_daily_bars(frame):
                    bars = []
                    for row in frame.to_dicts():
                        raw_events = row.get("corporate_action_events") or "[]"
                        if isinstance(raw_events, str):
                            raw_events = json.loads(raw_events)
                        session = row["session"]
                        bars.append(
                            DailyOHLCV(
                                symbol=row["symbol"],
                                session=(
                                    date.fromisoformat(session)
                                    if isinstance(session, str)
                                    else session
                                ),
                                open=row["open"],
                                high=row["high"],
                                low=row["low"],
                                close=row["close"],
                                volume=row["volume"],
                                provider=row["provider"],
                                license=row["license"],
                                adjusted_open=row["adjusted_open"],
                                adjusted_high=row["adjusted_high"],
                                adjusted_low=row["adjusted_low"],
                                adjusted_close=row["adjusted_close"],
                                adjusted_volume=row["adjusted_volume"],
                                dividend_cash=row["dividend_cash"],
                                split_factor=row["split_factor"],
                                rights_review_json=row["rights_review_json"],
                                data_origin=row["data_origin"],
                                corporate_actions_status=row[
                                    "corporate_actions_status"
                                ],
                                corporate_action_events=tuple(
                                    CorporateActionEvent(
                                        event_id=event["event_id"],
                                        action_type=event["action_type"],
                                        process_date=(
                                            date.fromisoformat(event["process_date"])
                                            if isinstance(event["process_date"], str)
                                            else event["process_date"]
                                        ),
                                        effective_date=(
                                            date.fromisoformat(event["effective_date"])
                                            if isinstance(event["effective_date"], str)
                                            else event["effective_date"]
                                        ),
                                        record_sha256=event["record_sha256"],
                                    )
                                    for event in raw_events
                                ),
                                synthetic_provenance_json=row.get(
                                    "synthetic_provenance_json"
                                ),
                            )
                        )
                    return tuple(bars)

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

                def read_ui_snapshot_rows(section):
                    section.get_by_text("View daily OHLCV records", exact=True).click()
                    daily = section.get_by_role(
                        "table",
                        name=DAILY_BAR_TABLE_CAPTION,
                    )
                    daily_rows = [
                        [cell.inner_text() for cell in row.get_by_role("cell").all()]
                        for row in daily.get_by_role("row").all()[1:]
                    ]
                    event_table = section.get_by_role(
                        "table", name="Persisted provider corporate-action event provenance"
                    )
                    event_rows = [
                        [cell.inner_text() for cell in row.get_by_role("cell").all()]
                        for row in event_table.get_by_role("row").all()[1:]
                    ] if event_table.count() else []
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
                with patch("app.main.get_credential", return_value=None):
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True)
                        try:
                            page = browser.new_page(viewport={"width": 1280, "height": 900})
                            def guard_target_write(route) -> None:
                                request = route.request
                                if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                                    path = urlsplit(request.url).path
                                    if any(
                                        part in path.lower()
                                        for part in ("order", "portfolio", "target")
                                    ):
                                        target_writes.append(f"{request.method} {path}")
                                        route.abort()
                                        return
                                route.continue_()

                            page.route("**/api/**", guard_target_write)
                            page.goto(f"{base_url}/#market-data", wait_until="domcontentloaded")
                            section = page.get_by_role("region", name="Market data lookup")
                            section.get_by_label("Instrument symbol", exact=True).fill("SPY")
                            section.get_by_label("Start date").fill(START.isoformat())
                            section.get_by_label("End date").fill(END.isoformat())
                            section.get_by_label("Historical data provider").select_option("alpaca")
                            with page.expect_response(
                                lambda response: urlsplit(response.url).path
                                == "/api/market-data/SPY"
                                and response.request.method == "GET"
                            ) as initial_read_info:
                                section.get_by_role("button", name="Retrieve history").click()
                            if initial_read_info.value.status != 403 or (
                                initial_read_info.value.json()
                                != {"detail": LOCAL_VISUALIZATION_DENIAL}
                            ):
                                raise AssertionError(
                                    "Unattested stored bars did not return the expected HTTP 403."
                                )
                            initial_alert = section.get_by_role("alert")
                            initial_alert.wait_for(timeout=15000)
                            if initial_alert.inner_text() != LOCAL_VISUALIZATION_DENIAL:
                                raise AssertionError(
                                    "Unattested stored bars were not hidden behind the "
                                    "local-visualization gate."
                                )
                            if (
                                section.locator(".chart-wrap").count()
                                or section.get_by_role(
                                    "table", name=DAILY_BAR_TABLE_CAPTION
                                ).count()
                            ):
                                raise AssertionError(
                                    "The UI rendered a rights-gated stale bar or action."
                                )

                            gated_response = assert_no_job_and_provider_call("no_review")
                            observations["gated_ingestion_status"] = gated_response.status
                            if gated_response.json().get("detail") != (
                                "provider review must permit persistent market-data retention"
                            ):
                                raise AssertionError(
                                    "The review-absent API request returned an unexpected gate."
                                )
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
                                        NONAFFIRMATIVE_TEST_REVIEW_JSON
                                },
                            ):
                                nonaffirmative_gate_response = (
                                    assert_no_job_and_provider_call(
                                        "nonaffirmative_review"
                                    )
                                )
                                if nonaffirmative_gate_response.json().get("detail") != (
                                    "provider review must permit persistent market-data retention"
                                ):
                                    raise AssertionError(
                                        "The explicitly nonaffirmative review did not fail "
                                        "closed at the review gate."
                                    )
                                observations["nonaffirmative_ingestion_status"] = (
                                    nonaffirmative_gate_response.status
                                )
                                observations["nonaffirmative_ingestion_job"] = (
                                    observations["nonaffirmative_review_job"]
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
                            observations["action_rejection_scenarios"] = list(
                                assert_action_rejections_preserve_snapshot(database)
                            )

                            nonaffirmative_response = page.request.get(
                                f"{base_url}/api/market-data/SPY?start={START}&end={END}"
                            )
                            nonaffirmative_quality_response = page.request.get(
                                f"{base_url}/api/market-data/SPY/quality?start={START}&end={END}"
                            )
                            if (
                                nonaffirmative_response.status != 403
                                or nonaffirmative_response.json()
                                != {"detail": LOCAL_VISUALIZATION_DENIAL}
                                or nonaffirmative_quality_response.status != 403
                                or nonaffirmative_quality_response.json()
                                != {
                                    "detail": (
                                        "market-data review does not affirm local quality analysis"
                                    )
                                }
                            ):
                                raise AssertionError(
                                    "All-false provider bars or quality details escaped the "
                                    "rights-visibility gate."
                                )
                            search_response = page.request.get(
                                f"{base_url}/api/market-data/search?q=SPY"
                            )
                            if search_response.status != 200 or search_response.json() != []:
                                raise AssertionError(
                                    "Search exposed the all-false provider fixture symbol."
                                )
                            observations["nonaffirmative_api_status"] = (
                                nonaffirmative_response.status
                            )
                            observations["nonaffirmative_quality_status"] = (
                                nonaffirmative_quality_response.status
                            )
                            observations["nonaffirmative_search_count"] = len(
                                search_response.json()
                            )

                            with ParquetMarketDataStore(database) as store:
                                nonaffirmative_persisted = store.get_daily(
                                    "SPY", START, END
                                )
                            nonaffirmative_parquet = pl.read_parquet(
                                database.with_suffix(".parquet")
                            ).filter(
                                (pl.col("symbol") == "SPY")
                                & pl.col("session").cast(pl.String).is_in(
                                    [day.isoformat() for day in SESSIONS]
                                )
                            ).sort("session")
                            persisted_event_rows = event_rows(nonaffirmative_persisted)
                            parquet_events = parquet_event_rows(nonaffirmative_parquet)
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
                                or persisted_event_rows != expected_event_rows
                                or parquet_events != expected_event_rows
                                or START in {bar.session for bar in nonaffirmative_persisted}
                                or START.isoformat()
                                in set(nonaffirmative_parquet.get_column("session").cast(pl.String))
                                or STALE_ACTION_ID
                                in {
                                    event.event_id
                                    for bar in nonaffirmative_persisted
                                    for event in bar.corporate_action_events
                                }
                            ):
                                raise AssertionError(
                                    "All-false fixture persistence, snapshot actions, or "
                                    "full-range replacement differs across DuckDB and Parquet."
                                )
                            nonaffirmative_parquet_bars = parquet_daily_bars(
                                nonaffirmative_parquet
                            )
                            nonaffirmative_fingerprint = input_bars_sha256(
                                nonaffirmative_persisted
                            )
                            nonaffirmative_parquet_fingerprint = input_bars_sha256(
                                nonaffirmative_parquet_bars
                            )
                            if (
                                nonaffirmative_parquet_fingerprint
                                != nonaffirmative_fingerprint
                            ):
                                raise AssertionError(
                                    "The all-false fixture DuckDB and Parquet fingerprints differ."
                                )
                            observations[
                                "nonaffirmative_fixture_snapshot_sha256"
                            ] = nonaffirmative_fingerprint

                            with page.expect_response(
                                lambda response: urlsplit(response.url).path
                                == "/api/market-data/SPY"
                                and response.request.method == "GET"
                            ) as gated_read_info:
                                section.get_by_role(
                                    "button", name="Retrieve history"
                                ).click()
                            if gated_read_info.value.status != 403 or (
                                gated_read_info.value.json()
                                != {"detail": LOCAL_VISUALIZATION_DENIAL}
                            ):
                                raise AssertionError(
                                    "Browser retrieval did not receive the expected HTTP 403."
                                )
                            rights_alert = section.get_by_role("alert")
                            rights_alert.wait_for(timeout=15000)
                            if rights_alert.inner_text() != LOCAL_VISUALIZATION_DENIAL:
                                raise AssertionError(
                                    "Browser retrieval did not render the local-visualization "
                                    "403 response."
                                )
                            if (
                                section.locator(".chart-wrap").count()
                                or section.get_by_role(
                                    "table", name=DAILY_BAR_TABLE_CAPTION
                                ).count()
                                or section.get_by_role(
                                    "group", name="Provider rights attestations"
                                ).count()
                            ):
                                raise AssertionError(
                                    "The browser rendered rights-gated provider values or rows."
                                )
                            page.get_by_role("textbox", name="Search stored symbols").fill("SPY")
                            page.get_by_role(
                                "button", name="Search locally stored"
                            ).click()
                            page.get_by_text(
                                "No locally stored symbols matched this search.", exact=True
                            ).wait_for(timeout=15000)

                            with ParquetMarketDataStore(database) as store:
                                store.replace_range("SPY", START, END, ())
                                cleared_fixture = store.get_daily("SPY", START, END)
                            if cleared_fixture:
                                raise AssertionError(
                                    "The isolated all-false SPY fixture range was not cleared."
                                )
                            parquet_after_clear = pl.read_parquet(
                                database.with_suffix(".parquet")
                            ).filter(
                                (pl.col("symbol") == "SPY")
                                & pl.col("session").cast(pl.String).is_in(
                                    [day.isoformat() for day in SESSIONS]
                                )
                            )
                            if parquet_after_clear.height:
                                raise AssertionError(
                                    "The cleared SPY fixture range remains in Parquet."
                                )

                            with page.expect_response(
                                lambda response: urlsplit(response.url).path
                                == "/api/market-data/demo"
                                and response.request.method == "POST"
                            ) as demo_response_info:
                                section.get_by_role(
                                    "button", name="Create synthetic demo"
                                ).click()
                            demo_response = demo_response_info.value
                            if demo_response.status != 200:
                                raise AssertionError(
                                    "The verified synthetic demo route failed: "
                                    f"HTTP {demo_response.status}"
                                )
                            demo = demo_response.json()
                            if (
                                demo.get("provider") != "synthetic"
                                or demo.get("symbol") != "SPY"
                                or demo.get("start") != START.isoformat()
                                or demo.get("end") != END.isoformat()
                                or demo.get("row_count", 0) <= 0
                            ):
                                raise AssertionError(
                                    "The demo route did not return the selected synthetic dataset."
                                )
                            observations["synthetic_demo_rows"] = demo["row_count"]
                            section.get_by_text(
                                "This is not real market history.", exact=False
                            ).wait_for(timeout=30000)

                            api_response = page.request.get(
                                f"{base_url}/api/market-data/SPY?start={START}&end={END}"
                            )
                            quality_response = page.request.get(
                                f"{base_url}/api/market-data/SPY/quality?start={START}&end={END}"
                            )
                            if api_response.status != 200 or quality_response.status != 200:
                                raise AssertionError(
                                    "The synthetic demo was not readable through its API and "
                                    "quality routes."
                                )
                            api_bars = api_response.json()
                            quality = quality_response.json()
                            with ParquetMarketDataStore(database) as store:
                                persisted = store.get_daily("SPY", START, END)
                                legacy_persisted = store.get_daily("QQQ", SESSION, SESSION)
                            parquet_all = pl.read_parquet(database.with_suffix(".parquet"))
                            parquet = parquet_all.filter(
                                (pl.col("symbol") == "SPY")
                                & pl.col("session").cast(pl.String).is_in(
                                    [day.isoformat() for day in SESSIONS]
                                )
                            ).sort("session")
                            parquet_bars = parquet_daily_bars(parquet)
                            if (
                                len(persisted) != len(SESSIONS)
                                or parquet.height != len(SESSIONS)
                                or len(api_bars) != len(SESSIONS)
                                or bar_rows(persisted) != bar_rows(api_bars)
                                or bar_rows(persisted) != parquet_bar_rows(parquet)
                                or any(not is_verified_synthetic_bar(bar) for bar in persisted)
                                or any(not is_verified_synthetic_bar(bar) for bar in parquet_bars)
                                or any(
                                    bar.get("provider") != "synthetic"
                                    or bar.get("license") != "generated"
                                    or bar.get("data_origin") != "synthetic_generated"
                                    or bar.get("operator_rights_attestation") is not None
                                    or not bar.get("synthetic_provenance_json")
                                    for bar in api_bars
                                )
                            ):
                                raise AssertionError(
                                    "Synthetic raw/adjusted values or generated provenance "
                                    "differ across API, DuckDB, and Parquet."
                                )
                            if (
                                event_rows(persisted)
                                or event_rows(api_bars)
                                or parquet_event_rows(parquet)
                            ):
                                raise AssertionError(
                                    "Verified synthetic demo bars unexpectedly carry provider "
                                    "action events."
                                )
                            fingerprint = input_bars_sha256(persisted)
                            parquet_fingerprint = input_bars_sha256(parquet_bars)
                            if parquet_fingerprint != fingerprint:
                                raise AssertionError(
                                    "The synthetic Parquet and DuckDB fingerprints differ."
                                )
                            observations["snapshot_sha256"] = assert_synthetic_quality_report(
                                quality, fingerprint
                            )
                            section.get_by_text(
                                "SHA-256 fingerprint of bars currently stored in the "
                                f"requested range: {fingerprint}",
                                exact=False,
                            ).wait_for(timeout=15000)
                            synthetic_ui_rows, synthetic_ui_events = read_ui_snapshot_rows(
                                section
                            )
                            if (
                                synthetic_ui_rows != expected_ui_daily_rows(bar_rows(persisted))
                                or synthetic_ui_events
                            ):
                                raise AssertionError(
                                    "The browser's synthetic raw/adjusted values or action "
                                    "table differ from persisted data."
                                )

                            section.get_by_role(
                                "textbox", name="Search stored symbols"
                            ).fill("SPY")
                            with page.expect_response(
                                lambda response: urlsplit(response.url).path
                                == "/api/market-data/search"
                                and response.request.method == "GET"
                            ) as stored_search_response:
                                section.get_by_role(
                                    "button", name="Search locally stored"
                                ).click()
                            stored_matches = stored_search_response.value.json()
                            if (
                                stored_search_response.value.status != 200
                                or not any(
                                    match.get("symbol") == "SPY"
                                    and match.get("bar_count", 0) >= len(api_bars)
                                    for match in stored_matches
                                )
                            ):
                                raise AssertionError(
                                    "The generated synthetic symbol was missing from stored search."
                                )
                            section.get_by_role("status").filter(
                                has_text="1 locally stored symbol matched."
                            ).wait_for(timeout=15000)
                            stored_symbol = section.get_by_role(
                                "region", name="Stored symbols matching search"
                            ).get_by_role("row").filter(has_text="SPY")
                            stored_symbol.get_by_role(
                                "button", name="Use SPY as instrument symbol"
                            ).click()
                            if (
                                section.get_by_label(
                                    "Instrument symbol", exact=True
                                ).input_value()
                                != "SPY"
                                or section.locator(".chart-wrap").count()
                                or section.locator(".market-facts strong").all_text_contents()
                                != ["Not loaded"] * 3
                            ):
                                raise AssertionError(
                                    "Selecting the stored synthetic symbol did not "
                                    "clear stale results."
                                )

                            with page.expect_response(
                                lambda response: urlsplit(response.url).path
                                == "/api/market-data/SPY/quality"
                                and response.request.method == "GET",
                                timeout=15000,
                            ) as ui_quality_response:
                                with page.expect_response(
                                    lambda response: urlsplit(response.url).path
                                    == "/api/market-data/SPY"
                                    and response.request.method == "GET",
                                    timeout=15000,
                                ) as ui_bars_response:
                                    section.get_by_role(
                                        "button", name="Retrieve history"
                                    ).click()
                            if (
                                ui_bars_response.value.status != 200
                                or ui_bars_response.value.json() != api_bars
                                or ui_quality_response.value.status != 200
                                or ui_quality_response.value.json() != quality
                            ):
                                raise AssertionError(
                                    "Stored-symbol retrieval differed from the persisted "
                                    "synthetic API response."
                                )
                            section.get_by_role(
                                "img", name="Daily OHLC and volume for SPY"
                            ).wait_for(timeout=15000)
                            section.get_by_text(
                                "SHA-256 fingerprint of bars currently stored in the "
                                f"requested range: {fingerprint}",
                                exact=False,
                            ).wait_for(timeout=15000)
                            retrieved_ui_rows, retrieved_ui_events = read_ui_snapshot_rows(
                                section
                            )
                            if (
                                retrieved_ui_rows
                                != expected_ui_daily_rows(bar_rows(persisted))
                                or retrieved_ui_events
                            ):
                                raise AssertionError(
                                    "Stored-symbol retrieval rendered different synthetic bars."
                                )
                            observations["synthetic_demo_api_status"] = api_response.status
                            observations["synthetic_demo_quality_status"] = (
                                quality_response.status
                            )
                            observations["synthetic_demo_sessions"] = len(persisted)

                            with ParquetMarketDataStore(database) as store:
                                legacy_persisted = store.get_daily("QQQ", SESSION, SESSION)
                            legacy_parquet = pl.read_parquet(
                                database.with_suffix(".parquet")
                            ).filter(
                                (pl.col("symbol") == "QQQ")
                                & (pl.col("session").cast(pl.String) == SESSION.isoformat())
                            )
                            legacy_api_response = page.request.get(
                                f"{base_url}/api/market-data/QQQ?start={SESSION}&end={SESSION}"
                            )
                            legacy_quality_response = page.request.get(
                                f"{base_url}/api/market-data/QQQ/quality?start={SESSION}&end={SESSION}"
                            )
                            if (
                                len(legacy_persisted) != 1
                                or legacy_persisted[0].corporate_actions_status != "unknown"
                                or legacy_persisted[0].rights_review_json is not None
                                or legacy_parquet.height != 1
                                or legacy_parquet.get_column(
                                    "corporate_actions_status"
                                ).to_list()
                                != ["unknown"]
                                or legacy_parquet.get_column("rights_review_json").to_list()
                                != [None]
                                or legacy_api_response.status != 403
                                or legacy_api_response.json()
                                != {
                                    "detail": (
                                        "market-data review does not affirm local visualization"
                                    )
                                }
                                or legacy_quality_response.status != 403
                                or legacy_quality_response.json()
                                != {
                                    "detail": (
                                        "market-data review does not affirm local quality analysis"
                                    )
                                }
                            ):
                                raise AssertionError(
                                    "The unattested legacy QQQ bar did not remain unknown in "
                                    "DuckDB/Parquet or fail closed through API routes."
                                )
                            if target_writes:
                                raise AssertionError(
                                    "Fixture vertical issued an order or portfolio write: "
                                    f"{target_writes}"
                                )
                            assert_no_order_or_portfolio_target_rows(api, database_key)
                            if any(name in os.environ for name in FORBIDDEN_ENV):
                                raise AssertionError(
                                    "Alpaca credential or rights-review env was present."
                                )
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
            if observations.get("nonaffirmative_ingestion_status") != 503:
                raise AssertionError(
                    "The nonaffirmative-review request was not rejected with HTTP 503."
                )
            if observations.get("nonaffirmative_ingestion_job") != 404:
                raise AssertionError(
                    "The nonaffirmative-review request created a durable job."
                )
            if (
                observations.get("no_review_provider_calls") != 0
                or observations.get("nonaffirmative_review_provider_calls") != 0
            ):
                raise AssertionError("A rejected ingestion request reached the provider.")
            if (
                observations.get("nonaffirmative_api_status") != 403
                or observations.get("nonaffirmative_quality_status") != 403
                or observations.get("nonaffirmative_search_count") != 0
            ):
                raise AssertionError(
                    "The all-false provider snapshot was not hidden from read APIs."
                )
            if observations.get("synthetic_demo_sessions") != len(SESSIONS):
                raise AssertionError("The synthetic demo did not provide the full UI interval.")
            if target_writes:
                raise AssertionError(
                    "Fixture vertical issued an order or portfolio write: "
                    f"{target_writes}"
                )
            if len(fixture_calls) != len(expected_requests):
                raise AssertionError(
                    "The direct fixture-only Alpaca response sequence was not fully consumed."
                )
            if any(name in os.environ for name in FORBIDDEN_ENV):
                raise AssertionError("Alpaca credential or rights-review env was present.")

    print(
        "ALPACA_FIXTURE_VERTICAL=PASS "
        f"SOURCE_SHA={revision} NO_REVIEW={observations['gated_ingestion_status']} "
        f"NONAFFIRMATIVE_REVIEW={observations['nonaffirmative_ingestion_status']} "
        f"ACTION_REJECTION_SCENARIOS={len(observations['action_rejection_scenarios'])} "
        f"SYNTHETIC_SESSIONS={observations['synthetic_demo_sessions']} "
        f"ALPACA_FIXTURE_HTTP_CALLS={len(fixture_calls)} "
        "NONAFFIRMATIVE_FIXTURE_STORAGE_SHA256="
        f"{observations['nonaffirmative_fixture_snapshot_sha256']} "
        f"SPY_DUCKDB_ROWS={len(persisted)} SPY_PARQUET_ROWS={parquet.height} "
        f"SNAPSHOT_SHA256={observations['snapshot_sha256']}"
    )


if __name__ == "__main__":
    main()
