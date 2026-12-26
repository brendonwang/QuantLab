from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
SECTIONS = {
    "overview": "Overview",
    "strategies": "Strategies",
    "market-data": "Market Data",
    "backtesting": "Backtesting",
    "portfolio": "Portfolio",
    "paper-trading": "Paper Trading",
    "research-models": "Research / Models",
    "settings": "Settings",
}
STATIC_SOURCE_REVISION_MARKER = "quantlab-source-revision.txt"
FULL_GIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_LEGACY_UNKNOWN_AVAILABILITY = {
    "status": "unknown",
    "basis": "legacy_manifest_without_declaration",
}
_SYNTHETIC_AVAILABILITY = {
    "status": "unavailable",
    "basis": "synthetic_data_has_no_provider_availability",
}
MANIFEST_FORMAT = "quantlab-t087-responsive-acceptance-v1"
STATIC_COMPATIBILITY_PATHS = (
    "apps/web/",
    "apps/api/",
    ":(exclude,glob)apps/api/tests/**",
    "packages/quantlab_core/",
    "pyproject.toml",
    "uv.lock",
)


def _expected_synthetic_availability(manifest: dict[str, object]) -> dict[str, str]:
    if "availability" not in manifest:
        return _LEGACY_UNKNOWN_AVAILABILITY
    if manifest["availability"] != _SYNTHETIC_AVAILABILITY:
        raise ValueError("dataset manifest availability declaration is invalid")
    return _SYNTHETIC_AVAILABILITY


def _validate_synthetic_output_availability(
    payload: dict[str, object], expected: dict[str, str], label: str
) -> None:
    if "availability" not in payload:
        if expected == _LEGACY_UNKNOWN_AVAILABILITY:
            return
        raise ValueError(f"{label} availability declaration is required")
    availability = payload["availability"]
    if availability not in (_LEGACY_UNKNOWN_AVAILABILITY, _SYNTHETIC_AVAILABILITY):
        raise ValueError(f"{label} availability declaration is invalid")
    if availability != expected:
        raise ValueError(f"{label} availability declaration does not match the dataset manifest")


class SourceRevisionMetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.revisions: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        names = [name.lower() for name, _ in attrs]
        name_values = [value for name, value in attrs if name.lower() == "name"]
        if "quantlab-source-revision" not in name_values:
            return
        if len(set(names)) != len(names) or len(name_values) != 1:
            self.revisions.append(None)
            return
        content_values = [value for name, value in attrs if name.lower() == "content"]
        self.revisions.append(content_values[0] if len(content_values) == 1 else None)


def configured_static_dir() -> Path:
    configured = os.environ.get("QUANTLAB_STATIC_DIR")
    static_dir = (
        Path(configured).expanduser()
        if configured
        else ROOT / "apps" / "web" / "out"
    )
    if not static_dir.is_absolute():
        static_dir = ROOT / static_dir
    return static_dir.parent.resolve() / static_dir.name


def read_static_source_revision(static_dir: Path) -> str:
    marker = static_dir / STATIC_SOURCE_REVISION_MARKER
    if marker.is_symlink() or not marker.is_file():
        raise SystemExit("Static export source revision marker is missing or invalid.")
    try:
        revision = marker.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError) as error:
        raise SystemExit(
            "Static export source revision marker is missing or invalid."
        ) from error
    if not FULL_GIT_SHA.fullmatch(revision):
        raise SystemExit("Static export source revision must be a full lowercase Git SHA.")
    return revision


def require_static_export_bound_to_source(static_dir: Path) -> str:
    if static_dir.is_symlink() or not static_dir.is_dir():
        raise SystemExit("Static frontend export directory is missing or invalid.")
    revision = read_static_source_revision(static_dir)
    index = static_dir / "index.html"
    if index.is_symlink() or not index.is_file():
        raise SystemExit("Static frontend index.html is missing or invalid.")
    try:
        parser = SourceRevisionMetaParser()
        parser.feed(index.read_text(encoding="utf-8"))
        parser.close()
    except (OSError, UnicodeError) as error:
        raise SystemExit("Static frontend index.html is missing or invalid.") from error
    if len(parser.revisions) != 1:
        raise SystemExit("Static frontend source revision meta tag is missing or ambiguous.")
    if parser.revisions[0] != revision:
        raise SystemExit("Static frontend source revision meta tag does not match its sidecar.")
    return revision


def checked_out_source_sha() -> str:
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not FULL_GIT_SHA.fullmatch(revision):
        raise SystemExit("Manifest requires a full lowercase checked-out Git SHA.")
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
        raise SystemExit("Refusing to write a browser manifest with tracked worktree changes.")


def require_static_export_compatible(static_source_sha: str, source_sha: str) -> None:
    changed_paths = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            static_source_sha,
            source_sha,
            "--",
            *STATIC_COMPATIBILITY_PATHS,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    if changed_paths:
        raise SystemExit(
            "Static export cannot be paired with app-code changes since its marker: "
            + ", ".join(changed_paths)
        )


def write_section_manifest(
    path: Path,
    *,
    section: str,
    source_sha: str,
    static_source_sha: str,
    platform_name: str,
    architecture: str,
    heading_navigation_checks: dict[str, object],
    responsive_metrics: dict[int, dict[str, object]],
) -> Path:
    if not FULL_GIT_SHA.fullmatch(source_sha) or not FULL_GIT_SHA.fullmatch(
        static_source_sha
    ):
        raise ValueError("Manifest revisions must be full lowercase Git SHAs.")
    if set(responsive_metrics) != {390, 320}:
        raise ValueError("Manifest requires responsive metrics for 390px and 320px.")
    manifest = {
        "format": MANIFEST_FORMAT,
        "source_sha": source_sha,
        "static_export_source_sha": static_source_sha,
        "platform": platform_name,
        "architecture": architecture,
        "entries": [
            {
                "section": section,
                "status": "passed",
                "heading_navigation_checks": heading_navigation_checks,
                "responsive_metrics": {
                    str(width): responsive_metrics[width] for width in (390, 320)
                },
            }
        ],
    }
    manifest_path = path.expanduser()
    if not manifest_path.is_absolute():
        manifest_path = ROOT / manifest_path
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("x", encoding="utf-8") as output:
        json.dump(manifest, output, indent=2, sort_keys=True)
        output.write("\n")
    return manifest_path


def isolated_server_environment(source_sha: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for name in (
        "TIINGO_API_TOKEN",
        "TIINGO_RIGHTS_REVIEW_JSON",
        "ALPACA_PAPER_API_KEY",
        "ALPACA_PAPER_SECRET_KEY",
        "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
        "QUANTLAB_GITHUB_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    ):
        env.pop(name, None)
    env["QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS"] = "1"
    if source_sha is not None:
        env["QUANTLAB_CODE_REVISION"] = source_sha
    return env


def check_navigation(page, section: str, heading: str, *, mobile: bool) -> None:
    nav_name = "Mobile navigation" if mobile else "Main navigation"
    nav = page.get_by_role("navigation", name=nav_name)
    nav.wait_for(state="visible", timeout=10000)
    active = nav.locator(f'a[aria-current="location"][href="#{section}"]')
    active.wait_for(state="visible", timeout=10000)
    if active.count() != 1 or active.get_attribute("href") != f"#{section}":
        raise AssertionError(f"{nav_name} does not mark #{section} as current")
    page.get_by_role("heading", name=heading, exact=True, level=1).wait_for(timeout=10000)


def check_populated_responsive_layout(
    page, section: str, width: int
) -> dict[str, object]:
    page.set_viewport_size({"width": width, "height": 844})
    metrics = page.evaluate(
        """sectionId => {
          const section = document.getElementById(sectionId);
          const rect = section?.getBoundingClientRect();
          const controls = Array.from(section?.querySelectorAll(
            'a[href], button, input, select, textarea, summary, [role="button"]'
          ) ?? []);
          return {
            viewport: window.innerWidth,
            documentWidth: document.documentElement.scrollWidth,
            bodyWidth: document.body.scrollWidth,
            sectionVisible: Boolean(section && rect.width > 0 && rect.height > 0),
            sectionLeft: rect?.left ?? null,
            sectionRight: rect?.right ?? null,
            controls: controls.map(control => {
              const controlRect = control.getBoundingClientRect();
              const style = getComputedStyle(control);
              const table = control.closest('.table-scroll');
              const tableStyle = table && getComputedStyle(table);
              const navigation = control.closest('.mobile-nav');
              const navigationStyle = navigation && getComputedStyle(navigation);
              return {
                left: controlRect.left,
                right: controlRect.right,
                visible: controlRect.width > 0 && controlRect.height > 0 &&
                  style.display !== 'none' && style.visibility !== 'hidden',
                enabled: !control.matches(':disabled') &&
                  control.getAttribute('aria-disabled') !== 'true',
                scrollableTable: Boolean(table && table.scrollWidth > table.clientWidth &&
                  ['auto', 'scroll'].includes(tableStyle.overflowX)),
                scrollableNavigation: Boolean(navigation &&
                  navigation.scrollWidth > navigation.clientWidth &&
                  ['auto', 'scroll'].includes(navigationStyle.overflowX)),
              };
            }),
            tables: Array.from(section?.querySelectorAll('table') ?? [])
              .map(table => {
                const rect = table.getBoundingClientRect();
                const wrapper = table.closest('.table-scroll');
                const wrapperRect = wrapper?.getBoundingClientRect();
                const overflowX = wrapper && getComputedStyle(wrapper).overflowX;
                return {
                  visible: rect.width > 0 && rect.height > 0,
                  overflowing: table.scrollWidth > table.clientWidth ||
                    rect.left < 0 || rect.right > window.innerWidth,
                  wrapperPresent: Boolean(wrapper),
                  wrapperContained: Boolean(wrapper && wrapperRect.width > 0 &&
                    wrapperRect.height > 0 && wrapperRect.left >= 0 &&
                    wrapperRect.right <= window.innerWidth),
                  wrapperScrollable: Boolean(wrapper &&
                    wrapper.scrollWidth > wrapper.clientWidth &&
                    ['auto', 'scroll'].includes(overflowX)),
                };
              }),
          };
        }""",
        section,
    )
    if (
        metrics["viewport"] != width
        or metrics["documentWidth"] > width
        or metrics["bodyWidth"] > width
        or not metrics["sectionVisible"]
        or metrics["sectionLeft"] < 0
        or metrics["sectionRight"] > width
    ):
        raise AssertionError(
            f"Populated #{section} layout overflows or is clipped at {width}px: {metrics}"
        )
    visible_controls = [control for control in metrics["controls"] if control["visible"]]
    if any(
        (control["left"] < 0 or control["right"] > width)
        and not (
            control.get("scrollableTable", False)
            or control.get("scrollableNavigation", False)
        )
        for control in visible_controls
    ):
        raise AssertionError(
            f"Visible controls are clipped in populated #{section} at {width}px: {metrics}"
        )
    if metrics["controls"] and not any(
        control["visible"] and control["enabled"] for control in metrics["controls"]
    ):
        raise AssertionError(
            f"Populated #{section} has no enabled visible control at {width}px: {metrics}"
        )
    for table in metrics["tables"]:
        if table["visible"] and table["wrapperPresent"] and not table["wrapperContained"]:
            raise AssertionError(
                f"Table wrapper is clipped in populated #{section} at {width}px: {metrics}"
            )
        if table["visible"] and table["overflowing"] and not (
            table["wrapperContained"] and table["wrapperScrollable"]
        ):
            raise AssertionError(
                "Wide table lacks a contained horizontally scrollable wrapper "
                f"in populated #{section} "
                f"at {width}px: {metrics}"
            )
    return metrics


def check_settings_worker_liveness(page, base_url: str) -> None:
    response = page.request.get(f"{base_url}/api/settings/diagnostics", timeout=10000)
    if response.status != 200:
        raise AssertionError(f"Settings diagnostics returned HTTP {response.status}")
    diagnostics = response.json()
    if diagnostics["status"] != "ok" or any(
        state != "alive" for state in diagnostics["workers"].values()
    ):
        raise AssertionError("Settings browser check requires both real worker threads alive")
    state = {"degraded": True}

    def diagnostics_response(route) -> None:
        payload = dict(diagnostics)
        payload["workers"] = dict(diagnostics["workers"])
        if state["degraded"]:
            payload["workers"]["backtest"] = "unavailable"
            payload["status"] = "degraded"
        route.fulfill(json=payload)

    page.route("**/api/settings/diagnostics", diagnostics_response)
    page.reload(wait_until="domcontentloaded")
    check_navigation(page, "settings", SECTIONS["settings"], mobile=False)
    section = page.locator("#settings")
    facts = section.locator("dl.settings-facts").first.locator("dd")
    facts.nth(0).get_by_text("degraded", exact=True).wait_for(timeout=10000)
    facts.nth(1).get_by_text("unavailable", exact=True).wait_for(timeout=10000)
    facts.nth(2).get_by_text("alive", exact=True).wait_for(timeout=10000)
    alert = section.get_by_role("alert")
    alert.wait_for(timeout=10000)
    if "A background worker thread is unavailable" not in alert.inner_text():
        raise AssertionError("Settings did not explain the unavailable worker thread")
    if "thread liveness only" not in section.inner_text():
        raise AssertionError("Settings did not limit its worker-health claim to liveness")

    state["degraded"] = False
    page.get_by_role("button", name="Refresh diagnostics and log").click()
    alert.wait_for(state="hidden", timeout=10000)
    facts.nth(0).get_by_text("ok", exact=True).wait_for(timeout=10000)
    facts.nth(1).get_by_text("alive", exact=True).wait_for(timeout=10000)
    facts.nth(2).get_by_text("alive", exact=True).wait_for(timeout=10000)
    state["degraded"] = True
    page.reload(wait_until="domcontentloaded")
    facts.nth(0).get_by_text("degraded", exact=True).wait_for(timeout=10000)
    facts.nth(1).get_by_text("unavailable", exact=True).wait_for(timeout=10000)


def check_market_controls_single_column(page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 844})
    columns = page.locator(".market-controls").evaluate_all(
        "forms => forms.map(form => getComputedStyle(form).gridTemplateColumns)"
    )
    if not columns or any(len(value.split()) != 1 for value in columns):
        raise AssertionError(
            f"Market data controls are not a single column at {width}px: {columns}"
        )


def check_paper_trading_mobile_layout(page) -> None:
    page.set_viewport_size({"width": 320, "height": 844})
    metrics = page.locator("#paper-trading").evaluate(
        """section => {
          const captions = [
            "Local simulated account positions",
            "Local simulated order history",
            "Local simulated recorded fills",
          ];
          const tables = captions.map(caption => {
            const wrapper = Array.from(section.querySelectorAll(".table-scroll"))
              .find(
                candidate => candidate.querySelector("caption")?.textContent?.trim() === caption
              );
            if (!wrapper) return { caption, missing: true };
            const rect = wrapper.getBoundingClientRect();
            const table = wrapper.querySelector("table");
            return {
              caption,
              width: rect.width,
              clientWidth: wrapper.clientWidth,
              scrollWidth: wrapper.scrollWidth,
              overflowX: getComputedStyle(wrapper).overflowX,
              rows: table?.querySelectorAll("tbody tr").length ?? 0,
            };
          });
          const controls = Array.from(section.querySelectorAll(
            ".paper-layout .paper-order-form input, " +
            ".paper-layout .paper-order-form select, " +
            ".paper-layout .paper-order-form button"
          )).map(control => {
            const rect = control.getBoundingClientRect();
            return {
              left: rect.left,
              right: rect.right,
              visible: rect.width > 0 && rect.height > 0 &&
                getComputedStyle(control).visibility !== "hidden",
              disabled: Boolean(control.disabled),
            };
          });
          return {
            viewport: window.innerWidth,
            documentWidth: document.documentElement.scrollWidth,
            bodyWidth: document.body.scrollWidth,
            controls,
            tables,
          };
        }"""
    )
    if (
        metrics["viewport"] != 320
        or metrics["documentWidth"] > 320
        or metrics["bodyWidth"] > 320
    ):
        raise AssertionError(f"Paper Trading overflows at 320px: {metrics}")
    if not metrics["controls"] or any(
        not control["visible"]
        or control["disabled"]
        or control["left"] < 0
        or control["right"] > 320
        for control in metrics["controls"]
    ):
        raise AssertionError(f"Paper order controls are not reachable at 320px: {metrics}")
    tables = {table["caption"]: table for table in metrics["tables"]}
    positions = tables.get("Local simulated account positions", {})
    if (
        positions.get("missing")
        or not positions.get("rows")
        or positions["width"] <= 0
        or positions["clientWidth"] <= 0
        or positions["width"] > 320
    ):
        raise AssertionError(f"Paper positions are not populated at 320px: {metrics}")
    for caption in (
        "Local simulated order history",
        "Local simulated recorded fills",
    ):
        table = tables.get(caption, {})
        if (
            table.get("missing")
            or not table.get("rows")
            or table["width"] <= 0
            or table["clientWidth"] <= 0
            or table["width"] > 320
            or table["scrollWidth"] <= table["clientWidth"]
            or table["overflowX"] not in {"auto", "scroll"}
        ):
            raise AssertionError(f"{caption} does not scroll within its wrapper: {metrics}")
    print("Populated Paper Trading 320px layout passed: " + json.dumps(metrics, sort_keys=True))


def seed_targeted_market_data(data_dir: Path):
    from datetime import date

    from quantlab_core import ParquetMarketDataStore, verifiable_synthetic_daily_bars

    bar = verifiable_synthetic_daily_bars(
        ("QLPOLL",), (date(2024, 1, 2),), seed=20261020
    )[0]
    with ParquetMarketDataStore(data_dir / "market-data" / "market.duckdb") as store:
        store.put([bar])
    return bar


def seed_targeted_model_data(data_dir: Path) -> str:
    from datetime import date

    from quantlab_core import (
        ParquetMarketDataStore,
        verifiable_synthetic_daily_bars,
        xnys_sessions,
    )

    sessions = xnys_sessions(date(2024, 1, 2), date(2024, 12, 31))
    bars = verifiable_synthetic_daily_bars(
        ("SPY", "QLTARGET"), sessions, seed=20261020
    )
    with ParquetMarketDataStore(data_dir / "market-data" / "market.duckdb") as store:
        store.put(bars)
    return sessions[-1].isoformat()


def seed_targeted_paper_data(data_dir: Path) -> None:
    from datetime import date

    from quantlab_core import (
        ParquetMarketDataStore,
        next_xnys_session,
        verifiable_synthetic_daily_bars,
        xnys_sessions,
    )

    signal_session = date(2025, 1, 10)
    execution_session = next_xnys_session(signal_session)
    covariance_sessions = xnys_sessions(
        date(signal_session.year - 7, 1, 1), signal_session
    )
    sessions = [*covariance_sessions[-(252 * 5 + 1):], execution_session]
    bars = verifiable_synthetic_daily_bars(("SPY", "QLFLOW"), sessions, seed=20261020)
    with ParquetMarketDataStore(data_dir / "market-data" / "market.duckdb") as store:
        store.put(bars)


def open_server_socket(port: int = 0) -> socket.socket:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((HOST, port))
    server.listen(128)
    return server


def browser_launch_options() -> dict[str, str]:
    return {"channel": "chrome"} if platform.system() == "Darwin" else {}


def mock_dashboard_alerts(page) -> None:
    def backtests(route) -> None:
        if (
            route.request.method == "GET"
            and route.request.url.endswith("?status=failed")
        ):
            route.fulfill(
                json=[
                    {
                        "id": 901,
                        "status": "failed",
                        "created_at": "2025-01-02T10:00:00Z",
                        "finished_at": "2025-01-02T10:05:00Z",
                        "error": "backtest failed; check data and strategy configuration",
                    }
                ]
            )
        else:
            route.continue_()

    page.route("**/api/backtests*", backtests)


def mock_dashboard_training_history(page) -> None:
    # Render-only schema fixtures; these rows do not represent real training results.
    target = "absolute_five_session_open_to_open_return"
    new_job_id = "a" * 64
    older_job_id = "b" * 64
    common_experiment = {
        "verification_status": "unverified",
        "target": target,
        "train_start": "2024-01-02",
        "train_end": "2024-01-31",
        "validation_start": "2024-02-12",
        "validation_end": "2024-02-29",
        "seed": 7,
        "shared_core_version": "0.1.0",
    }
    experiments = [
        {
            **common_experiment,
            "id": 902,
            "status": "failed",
            "model": "ridge",
            "model_settings": {"alpha": 0.5},
            "trials": [],
            "selected_validation_mse": None,
            "code_revision": "a" * 40,
            "artifact_id": None,
            "training_job_sha256": None,
            "failure_code": "training_error",
            "created_at": "2025-01-03T10:00:00Z",
        },
        {
            **common_experiment,
            "id": 901,
            "status": "completed",
            "model": "lightgbm",
            "model_settings": {
                "learning_rate": 0.1,
                "num_leaves": 15,
                "num_boost_round": 20,
            },
            "trials": [
                {
                    "settings": {
                        "learning_rate": 0.1,
                        "num_leaves": 15,
                        "num_boost_round": 20,
                    },
                    "validation_mse": 0.012,
                }
            ],
            "selected_validation_mse": 0.012,
            "code_revision": "b" * 40,
            "artifact_id": "c" * 64,
            "training_job_sha256": "d" * 64,
            "failure_code": None,
            "created_at": "2025-01-02T10:00:00Z",
        },
    ]
    common_result = {
        "verification_status": "unverified",
        "target": target,
        "train_start": "2024-01-02",
        "train_end": "2024-01-31",
        "validation_start": "2024-02-12",
        "validation_end": "2024-02-29",
        "seed": 7,
        "train_rows": 100,
        "validation_rows": 20,
        "shared_core_version": "0.1.0",
        "source_revision": "a" * 40,
        "dataset_manifest_sha256": "e" * 64,
        "input_files_sha256": {
            "bars.parquet": "f" * 64,
            "eligibility.parquet": "1" * 64,
        },
    }
    imported_results = [
        {
            **common_result,
            "artifact_id": "2" * 64,
            "job_id": new_job_id,
            "model_type": "ridge",
            "model_settings": {"type": "ridge", "alpha": 0.5},
            "validation_mse": 0.013,
            "result_sha256": "3" * 64,
            "imported_at": "2025-01-03T10:00:00Z",
        },
        {
            **common_result,
            "artifact_id": "4" * 64,
            "job_id": older_job_id,
            "model_type": "lightgbm",
            "model_settings": {
                "type": "lightgbm",
                "learning_rate": 0.1,
                "num_leaves": 15,
                "num_boost_round": 20,
            },
            "validation_mse": 0.014,
            "result_sha256": "5" * 64,
            "imported_at": "2025-01-02T10:00:00Z",
        },
    ]
    page.route("**/api/experiments", lambda route: route.fulfill(json=experiments))
    page.route(
        "**/api/training-results",
        lambda route: route.fulfill(json=imported_results),
    )


def seed_dashboard_synthetic_active_model(page, base_url: str) -> dict:
    from colab_browser_smoke import checked_out_source_revision, synthetic_model_bundle

    bundle = synthetic_model_bundle(checked_out_source_revision())
    artifact_id = hashlib.sha256(bundle).hexdigest()
    imported = page.request.post(
        f"{base_url}/api/models/import",
        data=bundle,
        headers={"content-type": "application/octet-stream"},
        timeout=30000,
    )
    if imported.status != 201:
        raise AssertionError(f"Synthetic Dashboard model import failed: HTTP {imported.status}")
    imported_model = imported.json()
    if (
        imported_model.get("artifact_id") != artifact_id
        or imported_model.get("integrity_validated") is not True
        or imported_model.get("provenance_verified") is not False
    ):
        raise AssertionError("Synthetic Dashboard model import violated its provenance contract")

    registered = page.request.post(
        f"{base_url}/api/models/{artifact_id}/register", data=b"", timeout=30000
    )
    if registered.status != 201:
        raise AssertionError(
            f"Synthetic Dashboard model registration failed: HTTP {registered.status}"
        )
    registered_model = registered.json()
    activated = page.request.post(
        f"{base_url}/api/models/{artifact_id}/activate", data=b"", timeout=30000
    )
    if activated.status != 200:
        raise AssertionError(
            f"Synthetic Dashboard model activation failed: HTTP {activated.status}"
        )
    active_model = activated.json()
    if active_model.get("provenance_verified") is not False:
        raise AssertionError("Synthetic Dashboard active model was not labeled unverified")
    return {**active_model, "model_type": registered_model["model_type"]}


def check_dashboard_training_history(page, active_model: dict) -> None:
    activity = page.get_by_role(
        "region", name="Recent research and paper-trading activity"
    )
    experiments = activity.get_by_role("list", name="Recent model experiments")
    experiment_rows = experiments.get_by_role("listitem")
    experiment_rows.nth(1).wait_for(timeout=10000)
    if experiment_rows.count() != 2:
        raise AssertionError("Dashboard experiment fixtures did not render as history")
    newest_experiment = experiment_rows.nth(0).inner_text()
    older_experiment = experiment_rows.nth(1).inner_text()
    if "Experiment #902" not in newest_experiment or "failed" not in newest_experiment:
        raise AssertionError("The newest experiment is not first in Dashboard history")
    if "Experiment #901" not in older_experiment or "lightgbm" not in older_experiment:
        raise AssertionError("The older experiment is missing from Dashboard history")
    if "unverified" not in newest_experiment or "unverified" not in older_experiment:
        raise AssertionError("Dashboard experiment provenance is not labeled unverified")

    imports = activity.get_by_role("list", name="Recent imported training results")
    import_rows = imports.get_by_role("listitem")
    import_rows.nth(1).wait_for(timeout=10000)
    if import_rows.count() != 2:
        raise AssertionError("Dashboard imported fixtures did not render as history")
    newest_import = import_rows.nth(0).inner_text()
    older_import = import_rows.nth(1).inner_text()
    if "a" * 64 not in newest_import or "ridge" not in newest_import:
        raise AssertionError("The newest imported result is not first in Dashboard history")
    if "b" * 64 not in older_import or "lightgbm" not in older_import:
        raise AssertionError("The older imported result is missing from Dashboard history")
    if "unverified" not in newest_import or "unverified" not in older_import:
        raise AssertionError("Dashboard imported-result provenance is not labeled unverified")

    active_card = activity.get_by_role(
        "heading", name="Active inference models"
    ).locator("xpath=..")
    active_rows = active_card.get_by_role("list").get_by_role("listitem")
    active_rows.first.wait_for(timeout=10000)
    if active_rows.count() != 1:
        raise AssertionError("Dashboard did not render the seeded active synthetic model")
    active_text = active_rows.first.inner_text()
    if (
        active_model["target"] not in active_text
        or active_model["model_type"] not in active_text
        or f"v{active_model['registry_version']}" not in active_text
        or "unverified" not in active_text
    ):
        raise AssertionError("Dashboard active model is missing metadata or its unverified label")

    page.set_viewport_size({"width": 320, "height": 844})
    dimensions = page.evaluate(
        """() => {
          const grid = document.querySelector('.activity-grid');
          const history = [...document.querySelectorAll('.overview-training-history-list')];
          const activeHeading = [...document.querySelectorAll('.activity-item h3')]
            .find(heading => heading.textContent.trim() === 'Active inference models');
          const activeList = activeHeading?.parentElement?.querySelector('.overview-job-list');
          return {
            page: [document.documentElement.scrollWidth, document.documentElement.clientWidth],
            grid: [grid.scrollWidth, grid.clientWidth],
            rows: history.flatMap(list =>
              [...list.querySelectorAll('li')].map(row => [
                row.scrollWidth,
                row.clientWidth,
              ])
            ),
            activeRows: [...(activeList?.querySelectorAll('li') ?? [])].map(row => [
              row.scrollWidth,
              row.clientWidth,
            ]),
          };
        }"""
    )
    if dimensions["page"][0] > dimensions["page"][1]:
        raise AssertionError("Dashboard page overflows horizontally at 320px")
    if dimensions["grid"][0] > dimensions["grid"][1] or any(
        scroll_width > client_width for scroll_width, client_width in dimensions["rows"]
    ):
        raise AssertionError("Dashboard training history overflows at 320px")
    if not dimensions["activeRows"] or any(
        scroll_width > client_width
        for scroll_width, client_width in dimensions["activeRows"]
    ):
        raise AssertionError("Dashboard active-model history overflows at 320px")


def check_dashboard_alerts(page) -> None:
    activity = page.get_by_role(
        "region", name="Recent research and paper-trading activity"
    )
    alerts = activity.get_by_role("list", name="Recent backtest and experiment failures")
    alerts.wait_for(timeout=10000)
    rows = alerts.get_by_role("listitem")
    if rows.count() != 2:
        raise AssertionError("The Dashboard did not show both mocked operational failures")
    timestamps = alerts.locator("time")
    if timestamps.nth(0).get_attribute("datetime") != "2025-01-03T10:00:00Z":
        raise AssertionError("The newest Dashboard alert is not first")
    if timestamps.nth(1).get_attribute("datetime") != "2025-01-02T10:05:00Z":
        raise AssertionError("Dashboard alerts are not ordered newest first")
    if (
        alerts.get_by_role("link", name="Experiment #902 failed").get_attribute("href")
        != "#research-models"
    ):
        raise AssertionError("The failed experiment alert does not navigate to Research / Models")
    if (
        alerts.get_by_role("link", name="Backtest #901 failed").get_attribute("href")
        != "#backtesting"
    ):
        raise AssertionError("The failed backtest alert does not navigate to Backtesting")


def check_dashboard_completed_backtest(
    page, base_url: str, fixture: tuple[int, dict], network_events: list[str]
) -> dict[str, object]:
    import math

    job_id, artifact = fixture
    network_events.append(
        f"APIRequestContext request GET {base_url}/api/backtests?status=completed"
    )
    try:
        response = page.request.get(f"{base_url}/api/backtests?status=completed")
    except Exception as error:
        network_events.append(
            f"APIRequestContext request failed: {type(error).__name__}: {error}"
        )
        raise
    network_events.append(
        f"APIRequestContext response GET {response.url} HTTP {response.status}"
    )
    if response.status != 200:
        raise AssertionError(f"Persisted Dashboard jobs failed to load: HTTP {response.status}.")
    job = next((item for item in response.json() if item.get("id") == job_id), None)
    if job is None or job.get("artifact_id") != artifact.get("run_id"):
        raise AssertionError("Dashboard fixture is not a persisted completed backtest.")

    summary = page.get_by_role("region", name="Latest persisted backtest performance")
    expected_status = f"Latest completed backtest · run {artifact['run_id'][:10]}"
    status = summary.get_by_role("status").filter(has_text=expected_status)
    status.wait_for(state="visible", timeout=30000)
    daily = artifact["result"]["daily"]
    first_session, last_session = daily[0]["session"], daily[-1]["session"]
    last_equity = daily[-1]["equity"]
    rendered_summary = summary.locator(".equity-empty").inner_text()
    rendered_equity = rendered_summary.split("Final persisted equity ", 1)[-1].split(
        ". This is", 1
    )[0]

    def normalize_money(value: str) -> str:
        return re.sub(r"[^0-9.-]", "", value)

    if (
        f"Persisted sessions: {first_session} to {last_session}." not in rendered_summary
        or normalize_money(rendered_equity) != f"{last_equity:.2f}"
    ):
        raise AssertionError("Dashboard summary differs from the persisted run period or equity.")

    summary.get_by_role("img", name="Portfolio and SPY benchmark equity over time").wait_for(
        state="visible", timeout=10000
    )
    summary.get_by_text("SPY benchmark", exact=True).wait_for(timeout=10000)

    def display(value, percent=False):
        if value is None or not math.isfinite(value):
            return "Unavailable"
        return f"{value * 100:.2f}%" if percent else f"{value:.3f}"

    strategy = artifact["performance"]["strategy"]
    benchmark = artifact["performance"]["benchmark"]
    expected = {
        "Latest backtest equity": f"${last_equity:,.2f}",
        "Run-period strategy return": display(strategy.get("total_return"), True),
        "Annualized strategy return (CAGR; 252 sessions/year)": display(
            strategy.get("annualized_return"), True
        ),
        "Run-period SPY benchmark return": display(benchmark.get("total_return"), True),
        "Run-period return relative to SPY": display(
            artifact["performance"].get("benchmark_relative_return"), True
        ),
        "Strategy annualized volatility (252 sessions/year)": display(
            strategy.get("annualized_volatility"), True
        ),
        "Annualized strategy Sharpe ratio (252 sessions/year)": display(
            strategy.get("sharpe_ratio")
        ),
        "Run-period strategy maximum drawdown": display(strategy.get("max_drawdown"), True),
        "Run-period benchmark maximum drawdown": display(benchmark.get("max_drawdown"), True),
    }
    displayed_metrics = {}
    for label, value in expected.items():
        row = summary.locator(".metrics-grid > div").filter(has_text=label)
        actual = row.locator("dd").inner_text() if row.count() == 1 else "missing"
        if (
            row.count() != 1
            or row.locator("dt").inner_text() != label
            or (
                normalize_money(actual) != normalize_money(value)
                if label == "Latest backtest equity"
                else actual != value
            )
        ):
            raise AssertionError(f"Dashboard metric {label!r} was {actual!r}; expected {value!r}.")
        displayed_metrics[label] = actual

    attribution = page.get_by_role(
        "heading", name="Strategy used"
    ).locator("xpath=..").inner_text()
    expected_attribution = (
        f"Run #{job_id} used strategy #{job['strategy_id']}, "
        f"version {job.get('strategy_version') or 'unknown'}."
    )
    if expected_attribution not in attribution:
        raise AssertionError("Dashboard strategy attribution differs from the persisted job.")
    return {
        "job_id": job_id,
        "run_id": artifact["run_id"],
        "displayed_status": status.inner_text(),
        "period": {
            "first_session": first_session,
            "last_session": last_session,
            "displayed": f"Persisted sessions: {first_session} to {last_session}.",
        },
        "final_equity_usd": {"expected": last_equity, "displayed": rendered_equity},
        "kpis": {
            label: {"expected": value, "displayed": displayed_metrics[label]}
            for label, value in expected.items()
        },
        "strategy": {
            "strategy_id": job["strategy_id"],
            "strategy_version": job.get("strategy_version"),
            "displayed": attribution,
        },
    }


T042_DASHBOARD_HISTORY_ERROR = "Could not load saved backtests. Refresh to try again."


def check_t042_dashboard_persistence(
    page,
    base_url: str,
    fixture: tuple[int, dict],
    failed_job_id: int,
    safe_failure: str,
    history_failures: list[dict[str, object]],
    network_events: list[str],
) -> dict[str, object]:
    job_id, artifact = fixture
    completed_url = f"{base_url}/api/backtests/{job_id}"
    failed_url = f"{base_url}/api/backtests/{failed_job_id}"
    completed_response = page.request.get(completed_url)
    failed_response = page.request.get(failed_url)
    network_events.extend((
        f"APIRequestContext response GET {completed_url} HTTP {completed_response.status}",
        f"APIRequestContext response GET {failed_url} HTTP {failed_response.status}",
    ))
    if completed_response.status != 200 or failed_response.status != 200:
        raise AssertionError("Persisted Dashboard backtest jobs are unavailable.")
    completed_job, failed_job = completed_response.json(), failed_response.json()
    if (
        completed_job.get("status") != "completed"
        or completed_job.get("artifact_id") != artifact.get("run_id")
        or failed_job.get("id") != failed_job_id
        or failed_job.get("status") != "failed"
        or failed_job.get("error") != safe_failure
        or failed_job_id <= job_id
    ):
        raise AssertionError("Dashboard jobs do not contain the expected newer failed run.")
    try:
        completed_at = datetime.fromisoformat(completed_job["created_at"].replace("Z", "+00:00"))
        failed_at = datetime.fromisoformat(failed_job["created_at"].replace("Z", "+00:00"))
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise AssertionError("Persisted Dashboard jobs lack valid creation times.") from error
    if failed_at <= completed_at:
        raise AssertionError("The safely failed backtest is not newer than the completed run.")

    if not history_failures or any(
        failure != {
            "method": "GET",
            "path": "/api/backtests",
            "query": "",
            "status": 503,
        }
        for failure in history_failures
    ):
        raise AssertionError("T042 did not fail only unfiltered recent-backtest history GETs.")
    recent_backtests = page.get_by_role("heading", name="Recent backtests", exact=True).locator(
        "xpath=.."
    )
    activity_error = recent_backtests.get_by_role("alert")
    activity_error.wait_for(state="visible", timeout=10000)
    if activity_error.inner_text() != T042_DASHBOARD_HISTORY_ERROR:
        raise AssertionError("Recent backtests did not show its expected history error.")

    dashboard = check_dashboard_completed_backtest(
        page, base_url, fixture, network_events
    )
    return {
        "completed_run": dashboard,
        "newer_failed_run": {
            "job_id": failed_job_id,
            "created_at": failed_job["created_at"],
            "status": failed_job["status"],
            "error": failed_job["error"],
        },
        "recent_backtest_history": {
            "visible_error": activity_error.inner_text(),
            "failed_request_count": len(history_failures),
            "summary_preserved": True,
        },
    }


def check_t042_mobile_keyboard_navigation(page, base_url: str, width: int) -> dict[str, object]:
    if width not in {320, 390}:
        raise ValueError("T042 mobile keyboard acceptance requires 320px or 390px.")
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"{base_url}/#overview", wait_until="domcontentloaded", timeout=30000)
    page.get_by_role("heading", name="Overview", exact=True, level=1).wait_for(timeout=10000)
    nav = page.get_by_role("navigation", name="Mobile navigation")
    nav.wait_for(state="visible", timeout=10000)
    clipped = page.evaluate(
        """() => {
          const nav = document.querySelector('.mobile-nav');
          const target = nav?.querySelector('a[href="#settings"]');
          const navRect = nav?.getBoundingClientRect();
          const targetRect = target?.getBoundingClientRect();
          return Boolean(nav && target && nav.scrollWidth > nav.clientWidth &&
            (targetRect.left < navRect.left || targetRect.right > navRect.right));
        }"""
    )
    if not clipped:
        raise AssertionError(f"Settings navigation is not clipped at {width}px.")

    page.evaluate("document.activeElement?.blur()")
    focus = None
    steps = 0
    for steps in range(1, 41):
        page.keyboard.press("Tab")
        focus = page.evaluate(
            """() => {
              const active = document.activeElement;
              const nav = active?.closest('.mobile-nav');
              return {
                href: active?.getAttribute('href'),
                navigation: nav?.getAttribute('aria-label'),
              };
            }"""
        )
        if focus["href"] == "#settings" and focus["navigation"] == "Mobile navigation":
            break
    if (
        focus is None
        or focus.get("href") != "#settings"
        or focus.get("navigation") != "Mobile navigation"
    ):
        raise AssertionError(f"Tab did not reach the clipped mobile Settings link at {width}px.")
    page.wait_for_function(
        """() => {
          const active = document.activeElement;
          const navRect = active?.closest('.mobile-nav')?.getBoundingClientRect();
          const rect = active?.getBoundingClientRect();
          return active?.getAttribute('href') === '#settings' && navRect && rect &&
            rect.left >= navRect.left && rect.right <= navRect.right &&
            rect.top >= navRect.top && rect.bottom <= navRect.bottom;
        }""",
        timeout=10000,
    )
    focus = page.evaluate(
        """() => {
          const active = document.activeElement;
          const navRect = active?.closest('.mobile-nav')?.getBoundingClientRect();
          const rect = active?.getBoundingClientRect();
          const style = getComputedStyle(active);
          return {
            visible: Boolean(rect && rect.width > 0 && rect.height > 0 &&
              style.display !== 'none' && style.visibility !== 'hidden'),
            withinNavigation: Boolean(navRect && rect && rect.left >= navRect.left &&
              rect.right <= navRect.right && rect.top >= navRect.top &&
              rect.bottom <= navRect.bottom),
            focusVisible: active.matches(':focus-visible'),
            outlineWidth: parseFloat(style.outlineWidth),
            outlineStyle: style.outlineStyle,
          };
        }"""
    )
    if (
        not focus["visible"]
        or not focus["withinNavigation"]
        or not focus["focusVisible"]
        or focus["outlineWidth"] < 2
        or focus["outlineStyle"] == "none"
    ):
        raise AssertionError(f"Keyboard focus is not visibly outlined at {width}px.")

    page.keyboard.press("Enter")
    check_navigation(page, "settings", "Settings", mobile=True)
    navigation_state = page.evaluate(
        """() => ({
          fragment: window.location.hash,
          current: document
            .querySelector('.mobile-nav [aria-current="location"]')?.getAttribute('href'),
          heading: document.querySelector('h1')?.textContent?.trim(),
        })"""
    )
    if navigation_state != {
        "fragment": "#settings",
        "current": "#settings",
        "heading": "Settings",
    }:
        raise AssertionError(f"Keyboard navigation did not select Settings at {width}px.")
    return {
        "width": width,
        "target": "Settings",
        "was_clipped_before_focus": True,
        "tab_steps": steps,
        "focus_visible": focus["focusVisible"],
        "focus_within_navigation": focus["withinNavigation"],
        "focus_outline_width_px": focus["outlineWidth"],
        **navigation_state,
    }


def mock_dashboard_paper_account_details(page) -> dict:
    account = {
        "id": "overview-delayed-account",
        "mode": "local_simulated",
        "currency": "USD",
        "cash_usd": 10000.0,
        "equity_usd": 10000.0,
        "positions": [],
    }
    detail = {
        "account": account,
        "orders": [
            {
                "mode": "local_simulated",
                "client_order_id": "overview-test-fill",
                "broker_order_id": None,
                "symbol": "QLTEST",
                "side": "buy",
                "quantity": 1.0,
                "signal_session": "2025-01-02",
                "eligible_session": "2025-01-03",
                "status": "filled",
                "rejection_reason": None,
                "filled_quantity": 1.0,
                "average_fill_price_usd": 100.0,
            }
        ],
        "emergency_stop": False,
        "data_session": None,
        "data_status": "missing",
        "equity_curve": [],
        "execution_assumptions": {
            "commission_bps": 0,
            "slippage_bps": 0,
            "participation_rate": 0.1,
        },
    }
    state = {"account": account, "detail": detail, "pending_details": []}

    def accounts(route) -> None:
        path = urlsplit(route.request.url).path
        if route.request.method == "GET" and path == "/api/paper-trading/accounts":
            route.fulfill(json=[account])
        elif (
            route.request.method == "GET"
            and path == f"/api/paper-trading/accounts/{account['id']}"
        ):
            state["pending_details"].append(route)
        else:
            route.continue_()

    page.route("**/api/paper-trading/accounts**", accounts)
    return state


def check_dashboard_paper_account_loading(page, state: dict) -> None:
    activity = page.get_by_role(
        "region", name="Recent research and paper-trading activity"
    )
    account_loading = activity.get_by_role("status").filter(
        has_text="Loading account detail…"
    )
    fills_loading = activity.get_by_role("status").filter(
        has_text="Loading simulated fills…"
    )
    account_loading.wait_for(timeout=10000)
    fills_loading.wait_for(timeout=10000)
    if not state["pending_details"]:
        raise AssertionError("The Dashboard did not request its paper-account detail")

    delayed_panels = (
        "Loading saved jobs…",
        "Loading training records…",
        "Loading model registry…",
        "Loading saved backtests…",
        "Loading recent alerts…",
    )
    still_loading = [
        label for label in delayed_panels if activity.get_by_text(label, exact=True).count()
    ]
    if still_loading:
        raise AssertionError(
            "Unrelated Dashboard panels remained blocked by paper-account detail: "
            + ", ".join(still_loading)
        )

    for route in state["pending_details"]:
        route.fulfill(json=state["detail"])
    page.get_by_text("First listed account · overview-delayed-account", exact=False).wait_for(
        timeout=10000
    )
    fills = activity.get_by_role("list", name="Recent local simulated order fills")
    fills.get_by_text("QLTEST buy · 1 @ $100.00", exact=False).wait_for(timeout=10000)


def check_paper_account_feedback_scope(page) -> None:
    section = page.locator("#paper-trading")
    account_selector = section.locator(".paper-toolbar label").filter(
        has_text="ACCOUNT"
    ).locator("select")

    def create_account(initial_cash: str) -> str:
        page.locator("#paper-initial-cash").fill(initial_cash)
        with page.expect_response(
            lambda response: response.url.endswith("/api/paper-trading/accounts")
            and response.request.method == "POST",
            timeout=10000,
        ) as account_response:
            section.get_by_role("button", name="Create account").click()
        if account_response.value.status != 201:
            raise AssertionError(
                f"Paper account creation returned HTTP {account_response.value.status}"
            )
        account_id = account_response.value.json()["id"]
        section.get_by_text("ORDERS ENABLED", exact=True).wait_for(timeout=10000)
        return account_id

    first_id = create_account("10000")
    second_id = create_account("5000")
    account_notice = section.locator(":scope > p.paper-notice").filter(
        has_text="Local simulated paper account created."
    )
    account_notice.wait_for(timeout=10000)
    account_selector.select_option(first_id)
    section.get_by_text("ORDERS ENABLED", exact=True).wait_for(timeout=10000)
    account_notice.wait_for(state="detached", timeout=10000)

    order_box = section.locator(".paper-box").filter(
        has=page.get_by_role("heading", name="Submit market order")
    )
    inputs = order_box.locator("input")
    inputs.nth(0).fill("QLACCOUNT")
    order_box.locator("select").select_option("buy")
    inputs.nth(1).fill("1")
    inputs.nth(2).fill("2024-01-02")
    order_path = f"/api/paper-trading/accounts/{first_id}/orders"

    def fail_order(route) -> None:
        if route.request.method == "POST":
            route.fulfill(status=409, json={"detail": "synthetic account-scope failure"})
        else:
            route.continue_()

    page.route(f"**{order_path}", fail_order)
    with page.expect_response(
        lambda response: response.url.endswith(order_path)
        and response.request.method == "POST",
        timeout=10000,
    ) as failed_order:
        order_box.get_by_role("button", name="Submit order").click()
    if failed_order.value.status != 409:
        raise AssertionError("The targeted paper-order failure was not injected")
    account_error = section.locator(":scope > .bt-error").filter(
        has_text="synthetic account-scope failure"
    )
    account_error.wait_for(timeout=10000)

    session_poll = {"count": 0}
    session_fixture = {
        "id": "synthetic-stale-poll-session",
        "account_id": second_id,
        "strategy_id": 1,
        "strategy_version": 1,
        "strategy_name": "Synthetic stale-poll check",
        "mode": "local_simulated",
        "data_source": "replayed_bars",
        "status": "active",
        "process_id": 4242,
        "heartbeat_at": "2025-01-02T10:00:00Z",
        "connection_state": "connected",
        "risk_limits": {"local_paper_max_symbol_weight": 0.1},
        "last_reconciliation_at": None,
        "pending_signal_session": None,
        "last_signal_session": None,
        "last_signal_status": "idle",
        "last_signal_order_ids": [],
        "last_signal_at": None,
        "last_risk_outcome": "not_run",
        "last_error": None,
        "started_at": "2025-01-02T09:00:00Z",
        "stopped_at": None,
    }

    def fail_supervised_session_poll(route) -> None:
        request = route.request
        parsed_url = urlsplit(request.url)
        if (
            request.method != "GET"
            or parsed_url.path != "/api/paper-trading/sessions"
            or parse_qs(parsed_url.query).get("account_id") != [second_id]
        ):
            route.continue_()
            return
        session_poll["count"] += 1
        if session_poll["count"] == 1:
            route.fulfill(json=[session_fixture])
        else:
            route.fulfill(status=503, json={"detail": "synthetic session poll failure"})

    page.route("**/api/paper-trading/sessions*", fail_supervised_session_poll)
    account_selector.select_option(second_id)
    section.get_by_text("ORDERS ENABLED", exact=True).wait_for(timeout=10000)
    account_error.wait_for(state="detached", timeout=10000)
    section.get_by_text("ACTIVE · CONNECTED", exact=True).wait_for(timeout=10000)
    generate_button = section.get_by_role("button", name="Generate signal", exact=True)
    section.locator("#supervised-signal-session-synthetic-stale-poll-session").fill(
        "2025-01-02"
    )
    if not generate_button.is_enabled():
        raise AssertionError("The connected synthetic session did not enable signal generation")
    deadline = time.monotonic() + 7
    while session_poll["count"] < 2 and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    if session_poll["count"] < 2:
        raise AssertionError("The next supervised-session poll was not intercepted")
    section.get_by_text(
        "STATUS STALE · LAST KNOWN CONNECTED", exact=True
    ).wait_for(timeout=10000)
    if not generate_button.is_disabled():
        raise AssertionError("Signal generation remained enabled after a failed session poll")
    if not section.get_by_role("button", name="Stop session", exact=True).is_enabled():
        raise AssertionError("Stop session was disabled after a failed session poll")

    stale_status = section.get_by_text(
        "STATUS STALE · LAST KNOWN CONNECTED", exact=True
    )
    account_selector.select_option(first_id)
    section.get_by_text("ORDERS ENABLED", exact=True).wait_for(timeout=10000)
    stale_status.wait_for(state="detached", timeout=10000)


_PAPER_SESSION_DIAGNOSTIC_FIELDS = (
    "id",
    "status",
    "process_id",
    "heartbeat_at",
    "connection_state",
    "last_signal_status",
    "last_signal_order_ids",
    "last_risk_outcome",
    "last_error",
    "started_at",
    "stopped_at",
)


def _redact_diagnostic_text(value: str) -> str:
    value = re.sub(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]+", r"\1<redacted>", value)
    value = re.sub(
        r"(?i)(\b(?:authorization|proxy-authorization|access[_-]?token|refresh[_-]?token|token|api[_-]?key|password|secret)\b\s*[:=]\s*)(['\"]?)([^,\s;'\"]+)",
        r"\1<redacted>",
        value,
    )
    value = re.sub(
        r"(?i)\b(?:gh[pousr]_[a-z0-9_]{20,}|github_pat_[a-z0-9_]{20,})\b",
        "<redacted>",
        value,
    )
    return value


def _bounded_paper_poll_diagnostics(events: object) -> list[dict[str, object]]:
    if not isinstance(events, list):
        return []
    bounded_events = []
    for event in events[-12:]:
        if not isinstance(event, dict):
            continue
        summary: dict[str, object] = {}
        method = event.get("method")
        if method in {"GET", "POST"}:
            summary["method"] = method
        status = event.get("status")
        if isinstance(status, int) and 100 <= status <= 599:
            summary["status"] = status
        failure = event.get("failure")
        if isinstance(failure, str):
            summary["failure"] = _redact_diagnostic_text(failure)[:200]
        if summary:
            bounded_events.append(summary)
    return bounded_events


def build_paper_lifecycle_diagnostics(
    session_id: str,
    sessions: object,
    uvicorn_log_path: Path,
    *,
    browser_poll_events: object = None,
    session_card_text: str = "",
) -> dict[str, object]:
    session_summary = None
    if isinstance(sessions, list):
        matching_session = next(
            (
                row
                for row in sessions
                if isinstance(row, dict) and row.get("id") == session_id
            ),
            None,
        )
        if matching_session is not None:
            session_summary = {
                key: (
                    _redact_diagnostic_text(value)[:500]
                    if key == "last_error" and isinstance(value, str)
                    else value
                )
                for key in _PAPER_SESSION_DIAGNOSTIC_FIELDS
                if (value := matching_session.get(key)) is not None
            }

    try:
        log_lines = uvicorn_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        api_log_tail = [_redact_diagnostic_text(line)[:500] for line in log_lines[-30:]]
    except OSError as error:
        api_log_tail = [f"<unavailable: {type(error).__name__}>"]

    return {
        "session_id": session_id,
        "session_summary": session_summary,
        "api_log_tail": api_log_tail,
        "browser_session_poll_events": _bounded_paper_poll_diagnostics(
            browser_poll_events
        ),
        "session_card_text": _redact_diagnostic_text(session_card_text)[:1000],
    }


def collect_paper_lifecycle_diagnostics(
    page,
    base_url: str,
    account_id: str,
    session_id: str,
    uvicorn_log_path: Path,
    *,
    browser_poll_events: object = None,
    session_card_text: str = "",
) -> dict[str, object]:
    try:
        response = page.request.get(
            f"{base_url}/api/paper-trading/sessions?account_id={account_id}",
            timeout=5000,
        )
        sessions = response.json() if response.status == 200 else []
        diagnostics = build_paper_lifecycle_diagnostics(
            session_id,
            sessions,
            uvicorn_log_path,
            browser_poll_events=browser_poll_events,
            session_card_text=session_card_text,
        )
        diagnostics["session_list_http_status"] = response.status
    except Exception as error:
        diagnostics = build_paper_lifecycle_diagnostics(
            session_id,
            [],
            uvicorn_log_path,
            browser_poll_events=browser_poll_events,
            session_card_text=session_card_text,
        )
        diagnostics["session_list_error"] = type(error).__name__
    return diagnostics


def assert_portfolio_account_view(
    page, detail: dict[str, object], target: dict[str, object]
) -> None:
    from math import fsum, isclose, isfinite

    account = detail.get("account")
    positions = account.get("positions") if isinstance(account, dict) else None
    weights = target.get("weights")
    cash_weight = target.get("cash_weight")
    if (
        not isinstance(account, dict)
        or account.get("id") != target.get("account_id")
        or account.get("mode") != "local_simulated"
        or not isinstance(positions, list)
        or (weights is None) != (cash_weight is None)
        or (
            weights is not None
            and (
                not isinstance(weights, dict)
                or isinstance(cash_weight, bool)
                or not isinstance(cash_weight, (int, float))
                or not isfinite(cash_weight)
                or not 0 <= cash_weight <= 1
            )
        )
        or any(
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not isfinite(weight)
            or not 0 <= weight <= 1
            for weight in (weights.values() if isinstance(weights, dict) else ())
        )
    ):
        raise AssertionError("Portfolio account or target response is incomplete")
    target_available = isinstance(weights, dict) and cash_weight is not None
    cash = account.get("cash_usd")
    equity = account.get("equity_usd")
    if (
        isinstance(cash, bool)
        or not isinstance(cash, (int, float))
        or not isfinite(cash)
        or isinstance(equity, bool)
        or not isinstance(equity, (int, float))
        or not isfinite(equity)
        or equity <= 0
    ):
        raise AssertionError("Portfolio account cash or equity is invalid")
    positions_by_symbol = {}
    for position in positions:
        if not isinstance(position, dict):
            raise AssertionError("Portfolio account position is invalid")
        symbol = position.get("symbol")
        quantity = position.get("quantity")
        market_value = position.get("market_value_usd")
        if (
            not isinstance(symbol, str)
            or symbol in positions_by_symbol
            or isinstance(quantity, bool)
            or not isinstance(quantity, (int, float))
            or not isfinite(quantity)
            or isinstance(market_value, bool)
            or not isinstance(market_value, (int, float))
            or not isfinite(market_value)
        ):
            raise AssertionError("Portfolio account position values are invalid")
        positions_by_symbol[symbol] = (quantity, market_value)
    if not isclose(
        cash + fsum(value for _, value in positions_by_symbol.values()),
        equity,
        rel_tol=1e-9,
        abs_tol=1e-6,
    ):
        raise AssertionError("Portfolio marked positions and cash do not reconcile to equity")
    data_session = detail.get("data_session")
    data_status = detail.get("data_status")
    if data_status not in {"available", "missing"} or (
        (data_session is None) != (data_status == "missing")
    ):
        raise AssertionError("Portfolio account data session and status do not reconcile")

    def money(value: float) -> str:
        return f"${value:,.2f}"

    def percent(value: float) -> str:
        return f"{value * 100:.2f}%"

    def quantity_text(value: float) -> str:
        return f"{value:,.6f}".rstrip("0").rstrip(".")

    current = page.locator("#portfolio .portfolio-current")
    status = current.locator(".portfolio-mark-state")
    status.get_by_text(f"Actual data status · {data_status.title()}", exact=True).wait_for(
        timeout=10000
    )
    expected_session = data_session or (
        "Unavailable" if positions else "Not applicable · cash-only account"
    )
    status.get_by_text(f"Actual data session · {expected_session}", exact=True).wait_for(
        timeout=10000
    )
    current.get_by_text(
        "Position marks use the latest common stored close and may be stale.", exact=False
    ).wait_for(timeout=10000)
    metrics = current.locator(".portfolio-current-metrics > div")
    expected_metrics = (
        ("SELECTED ACCOUNT", account["id"]),
        ("MARKED EQUITY", money(equity)),
        ("CASH", money(cash)),
        ("CASH ALLOCATION", percent(cash / equity)),
    )
    if metrics.count() != len(expected_metrics):
        raise AssertionError("Portfolio did not render all marked account values")
    for index, (label, value) in enumerate(expected_metrics):
        metric = metrics.nth(index)
        if (
            metric.locator("span").inner_text().strip() != label
            or metric.locator("strong").inner_text().strip() != value
        ):
            raise AssertionError(f"Portfolio account metric differs from the API: {label}")

    table = current.get_by_role("region", name="Actual and target allocation table").get_by_role(
        "table"
    )
    rendered_rows = []
    for row in table.locator("tbody tr").all():
        cells = row.locator("td").all_text_contents()
        if len(cells) != 5:
            raise AssertionError("Portfolio allocation row has an unexpected column count")
        rendered_rows.append([cell.strip() for cell in cells])
    rows = {cells[0]: cells for cells in rendered_rows}
    expected_symbols = set(positions_by_symbol) | set(weights or {})
    if len(rows) != len(rendered_rows) or set(rows) != expected_symbols | {"Cash"}:
        raise AssertionError("Portfolio allocation rows differ from API holdings and target")
    for symbol in expected_symbols:
        shares, market_value = positions_by_symbol.get(symbol, (0.0, 0.0))
        expected = [
            symbol,
            quantity_text(shares),
            money(market_value),
            percent(market_value / equity),
            percent(weights.get(symbol, 0.0)) if target_available else "Unavailable",
        ]
        if rows[symbol] != expected:
            raise AssertionError(
                f"Portfolio actual/target allocation differs from the API: {symbol}"
            )
    expected_cash = [
        "Cash",
        "—",
        money(cash),
        percent(cash / equity),
        percent(cash_weight) if target_available else "Unavailable",
    ]
    if rows["Cash"] != expected_cash:
        raise AssertionError("Portfolio cash row differs from the account and target APIs")
    target_panel = page.locator("#portfolio .portfolio-target")
    target_panel.get_by_text(
        f"Signal status · {target['status'].upper()}", exact=True
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        f"Target signal session · {target['signal_session']}", exact=True
    ).wait_for(timeout=10000)
    if target_available:
        target_panel.get_by_text(
            "Synthetic-only target · not market evidence.", exact=True
        ).wait_for(timeout=10000)
    else:
        if target.get("status") not in {"blocked", "failed"}:
            raise AssertionError("Unavailable target weights do not have an unsuccessful status")
        target_panel.get_by_text(
            "Target weights are unavailable for this signal.", exact=True
        ).wait_for(timeout=10000)
        target_panel.get_by_text(
            "Signal processing did not complete. See Paper Trading for session status.",
            exact=True,
        ).wait_for(timeout=10000)
    stale_copy = (
        "Snapshot belongs to the latest supervised session."
        if target["is_stale"] is False
        else "Previous supervised session snapshot · may not match the latest session."
    )
    target_panel.get_by_text(stale_copy, exact=True).wait_for(timeout=10000)
    target_panel.get_by_text(
        "They do not confirm that orders were accepted or filled.", exact=False
    ).wait_for(timeout=10000)
    diagnostics = target.get("optimizer_diagnostics")
    if isinstance(diagnostics, dict):
        diagnostic_metrics = (
            ("EXPECTED RETURN (5 SESSIONS)", diagnostics["expected_return_5d"]),
            ("EXPECTED RISK (5 SESSIONS)", diagnostics["expected_risk_5d"]),
            ("GROSS TURNOVER", diagnostics["turnover_fraction"]),
            ("MODELED COST", diagnostics["estimated_cost_fraction"]),
        )
        rendered_metrics = target_panel.locator(".portfolio-target-diagnostics > div")
        if rendered_metrics.count() != len(diagnostic_metrics):
            raise AssertionError("Portfolio did not render the persisted optimizer diagnostics")
        for index, (label, value) in enumerate(diagnostic_metrics):
            metric = rendered_metrics.nth(index)
            if (
                metric.locator("span").inner_text().strip() != label
                or metric.locator("strong").inner_text().strip() != percent(value)
            ):
                raise AssertionError(
                    f"Portfolio optimizer diagnostic differs from the target API: {label}"
                )
    elif not target_available:
        target_panel.get_by_text(
            "Optimizer diagnostics are unavailable for this target.", exact=True
        ).wait_for(timeout=10000)


def _wait_for_held_route(page, routes, label: str) -> None:
    deadline = time.monotonic() + 10
    while not routes:
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            raise AssertionError(label)
        page.wait_for_timeout(min(25, remaining_ms))


def check_portfolio_account_target(
    page, base_url: str, account_id: str, session_id: str, signal_session: str
) -> dict[str, object]:
    from math import fsum, isclose, isfinite

    target_path = f"/api/paper-trading/accounts/{account_id}/target"
    account_path = f"/api/paper-trading/accounts/{account_id}"
    response = page.request.get(f"{base_url}{target_path}")
    if response.status != 200:
        raise AssertionError(f"Synthetic account target returned HTTP {response.status}")
    target = response.json()
    account_response = page.request.get(f"{base_url}{account_path}")
    if account_response.status != 200:
        raise AssertionError(f"Synthetic account detail returned HTTP {account_response.status}")
    account_detail = account_response.json()
    weights = target.get("weights")
    cash_weight = target.get("cash_weight")
    if (
        target.get("account_id") != account_id
        or target.get("session_id") != session_id
        or target.get("signal_session") != signal_session
        or target.get("status") != "generated"
        or target.get("rights_status") != "synthetic_only_not_market_evidence"
        or target.get("is_stale") is not False
        or not isinstance(weights, dict)
        or cash_weight is None
        or not all(isfinite(weight) and 0 <= weight <= 1 for weight in weights.values())
        or not isfinite(cash_weight)
        or not isclose(fsum(weights.values()) + cash_weight, 1.0, rel_tol=0, abs_tol=1e-6)
    ):
        raise AssertionError(f"Synthetic account target response is invalid: {target}")

    page.goto(f"{base_url}/#portfolio", wait_until="domcontentloaded")
    portfolio = page.locator("#portfolio")
    portfolio.get_by_role("heading", name="Portfolio", exact=True).wait_for(timeout=10000)
    account_select = portfolio.locator("#portfolio-paper-account")
    refresh_account = portfolio.get_by_role("button", name="Refresh account", exact=True)

    def wait_for_refresh_enabled() -> None:
        page.wait_for_function(
            "() => { const button = document.querySelector("
            "'#portfolio .portfolio-current-toolbar button'); "
            "return button && !button.disabled; }",
            timeout=10000,
        )

    wait_for_refresh_enabled()
    with page.expect_response(
        lambda item: item.request.method == "GET"
        and urlsplit(item.url).path == "/api/accounts"
        and item.status == 200,
        timeout=10000,
    ):
        refresh_account.click()
    account_select.locator(f'option[value="{account_id}"]').wait_for(
        state="attached", timeout=10000
    )
    page.wait_for_function(
        "() => !document.querySelector('#portfolio-paper-account')?.disabled",
        timeout=10000,
    )
    if account_select.input_value() != account_id:
        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == account_path
            and item.status == 200,
            timeout=10000,
        ) as loaded_account:
            with page.expect_response(
                lambda item: item.request.method == "GET"
                and urlsplit(item.url).path == target_path
                and item.status == 200,
                timeout=10000,
            ) as loaded_target:
                account_select.select_option(account_id)
    else:
        wait_for_refresh_enabled()
        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == account_path
            and item.status == 200,
            timeout=10000,
        ) as loaded_account:
            with page.expect_response(
                lambda item: item.request.method == "GET"
                and urlsplit(item.url).path == target_path
                and item.status == 200,
                timeout=10000,
            ) as loaded_target:
                refresh_account.click()
    if (
        loaded_account.value.status != 200
        or loaded_account.value.json() != account_detail
        or loaded_target.value.status != 200
        or loaded_target.value.json() != target
    ):
        raise AssertionError("Portfolio did not load the saved account and target API responses")
    assert_portfolio_account_view(page, account_detail, target)
    target_panel = portfolio.locator(".portfolio-target")
    if account_select.input_value() != account_id:
        raise AssertionError("Portfolio did not select the account that generated the target")
    target_panel.get_by_text("Signal status · GENERATED", exact=True).wait_for(timeout=10000)
    target_panel.get_by_text(
        f"Target signal session · {target['signal_session']}", exact=True
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        "Synthetic-only target · not market evidence.", exact=True
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        "They do not confirm that orders were accepted or filled.", exact=False
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        "Snapshot belongs to the latest supervised session.", exact=True
    ).wait_for(timeout=10000)

    allocation_table = portfolio.get_by_role(
        "region", name="Actual and target allocation table"
    ).get_by_role("table")

    def target_weight(symbol: str) -> str:
        matching_rows = [
            row for row in allocation_table.locator("tbody tr").all()
            if row.locator("td").nth(0).inner_text() == symbol
        ]
        if len(matching_rows) != 1:
            raise AssertionError(f"Expected one actual/target row for {symbol}")
        return matching_rows[0].locator("td").nth(4).inner_text()

    for symbol, weight in [*weights.items(), ("Cash", cash_weight)]:
        if target_weight(symbol) != f"{weight * 100:.2f}%":
            raise AssertionError(
                f"Portfolio target weight for {symbol} differs from the API response"
            )

    second_account_response = page.request.post(
        f"{base_url}/api/paper-trading/accounts", data={"initial_cash_usd": 1000}
    )
    if second_account_response.status != 201:
        raise AssertionError(
            f"Synthetic empty account creation returned HTTP {second_account_response.status}"
        )
    second_account_id = second_account_response.json()["id"]
    second_target_path = f"/api/paper-trading/accounts/{second_account_id}/target"
    held_target_routes = []
    held_initial_target = {"value": False}
    held_same_account_routes = []
    hold_same_account_refresh = {"value": False}

    def hold_first_account_target(route) -> None:
        request_path = urlsplit(route.request.url).path
        if (
            route.request.method == "GET"
            and request_path == target_path
            and not held_initial_target["value"]
        ):
            held_initial_target["value"] = True
            held_target_routes.append(route)
            return
        if (
            route.request.method == "GET"
            and request_path == target_path
            and hold_same_account_refresh["value"]
            and not held_same_account_routes
        ):
            held_same_account_routes.append(route)
            return
        route.continue_()

    page.route("**/api/paper-trading/accounts/*/target", hold_first_account_target)
    try:
        wait_for_refresh_enabled()
        with page.expect_request(
            lambda request: request.method == "GET"
            and urlsplit(request.url).path == target_path,
            timeout=10000,
        ):
            refresh_account.click()
        _wait_for_held_route(
            page, held_target_routes, "The first account target refresh was not held"
        )
        account_select.locator(f'option[value="{second_account_id}"]').wait_for(
            state="attached", timeout=10000
        )
        page.wait_for_function(
            "() => !document.querySelector('#portfolio-paper-account')?.disabled",
            timeout=10000,
        )
        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == second_target_path,
            timeout=10000,
        ) as missing_target:
            account_select.select_option(second_account_id)
        if missing_target.value.status != 200 or missing_target.value.json() is not None:
            raise AssertionError("The empty synthetic account unexpectedly had a target")

        target_panel.get_by_text(
            "No supervised target snapshot for this account yet.", exact=True
        ).wait_for(timeout=10000)
        if account_select.input_value() != second_account_id:
            raise AssertionError("Portfolio did not select the second synthetic account")
        if target_weight("Cash") != "Unavailable":
            raise AssertionError("A missing target was shown as a cash target weight")

        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == target_path
            and item.status == 200,
            timeout=10000,
        ) as delayed_target:
            held_target_routes.pop().continue_()
        if delayed_target.value.json() != target:
            raise AssertionError("Delayed prior-account target response changed")
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame("
            "() => requestAnimationFrame(resolve)))"
        )
        target_panel.get_by_text(
            "No supervised target snapshot for this account yet.", exact=True
        ).wait_for(timeout=10000)
        if (
            account_select.input_value() != second_account_id
            or target_panel.get_by_text("Signal status · GENERATED", exact=True).count()
            or target_panel.get_by_text(
                "Synthetic-only target · not market evidence.", exact=True
            ).count()
        ):
            raise AssertionError("A delayed prior-account target appeared after account switch")

        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == target_path
            and item.status == 200,
            timeout=10000,
        ) as first_account_target:
            account_select.select_option(account_id)
        if first_account_target.value.json() != target:
            raise AssertionError("Portfolio did not restore the first account target")
        wait_for_refresh_enabled()

        hold_same_account_refresh["value"] = True
        with page.expect_request(
            lambda request: request.method == "GET"
            and urlsplit(request.url).path == target_path,
            timeout=10000,
        ):
            refresh_account.click()
        _wait_for_held_route(
            page, held_same_account_routes,
            "The older same-account target refresh was not held",
        )
        wait_for_refresh_enabled()
        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == target_path
            and item.status == 200,
            timeout=10000,
        ) as newer_same_account_target:
            refresh_account.click()
        if newer_same_account_target.value.json() != target:
            raise AssertionError("The newer same-account target refresh returned unexpected data")
        target_panel.get_by_text(
            f"Target signal session · {target['signal_session']}", exact=True
        ).wait_for(timeout=10000)

        stale_target = {**target, "signal_session": "2000-01-03"}
        with page.expect_response(
            lambda item: item.request.method == "GET"
            and urlsplit(item.url).path == target_path
            and item.status == 200,
            timeout=10000,
        ) as older_same_account_target:
            held_same_account_routes.pop().fulfill(status=200, json=stale_target)
        if older_same_account_target.value.json() != stale_target:
            raise AssertionError("Older same-account target response changed")
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame("
            "() => requestAnimationFrame(resolve)))"
        )
        target_panel.get_by_text(
            f"Target signal session · {target['signal_session']}", exact=True
        ).wait_for(timeout=10000)
        if target_panel.get_by_text(
            f"Target signal session · {stale_target['signal_session']}", exact=True
        ).count():
            raise AssertionError("An older same-account target replaced the newer refresh")
    finally:
        if held_target_routes:
            held_target_routes.pop().continue_()
        if held_same_account_routes:
            held_same_account_routes.pop().continue_()
        page.unroute("**/api/paper-trading/accounts/*/target", hold_first_account_target)

    wait_for_refresh_enabled()
    with page.expect_response(
        lambda item: item.request.method == "GET"
        and urlsplit(item.url).path == second_target_path
        and item.status == 200,
        timeout=10000,
    ) as restored_second_target:
        account_select.select_option(second_account_id)
    if restored_second_target.value.json() is not None:
        raise AssertionError("The second synthetic account unexpectedly had a target")
    target_panel.get_by_text(
        "No supervised target snapshot for this account yet.", exact=True
    ).wait_for(timeout=10000)

    return check_synthetic_mean_variance_target(page, base_url, second_account_id)


def assert_supervised_target_optimizer_diagnostics(
    target: dict[str, object], signal_session: str
) -> tuple[dict[str, object], dict[str, object]]:
    from math import fsum, isclose, isfinite

    diagnostics = target.get("optimizer_diagnostics")
    inputs = target.get("optimizer_inputs")
    if not isinstance(diagnostics, dict) or not isinstance(inputs, dict):
        raise AssertionError("Synthetic mean-variance target omitted optimizer details.")
    if not {
        "expected_return_5d",
        "expected_risk_5d",
        "turnover_fraction",
        "estimated_cost_fraction",
        "actual_sector_exposure",
        "target_sector_exposure",
        "sector_classifications",
    } <= diagnostics.keys():
        raise AssertionError("Synthetic target optimizer diagnostics are incomplete.")
    numeric_diagnostics = (
        diagnostics[name]
        for name in (
            "expected_return_5d",
            "expected_risk_5d",
            "turnover_fraction",
            "estimated_cost_fraction",
        )
    )
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        for value in numeric_diagnostics
    ):
        raise AssertionError("Synthetic target optimizer diagnostics are non-finite.")
    if any(
        diagnostics[name] < 0
        for name in ("expected_risk_5d", "turnover_fraction", "estimated_cost_fraction")
    ):
        raise AssertionError(
            "Synthetic target optimizer diagnostics contain negative risk or costs."
        )
    constraints = inputs.get("constraints")
    if (
        inputs.get("method") != "mean_variance"
        or inputs.get("scope") != "effective_optimizer_settings_only"
        or inputs.get("signal_session") != signal_session
        or inputs.get("horizon_sessions") != 5
        or not isinstance(constraints, dict)
    ):
        raise AssertionError("Synthetic target optimizer inputs do not match the signal.")
    weights = target.get("weights")
    current_weights = constraints.get("current_weights")
    cash_weight = target.get("cash_weight")
    if (
        not isinstance(weights, dict)
        or not weights
        or not isinstance(current_weights, dict)
        or current_weights.keys() != weights.keys()
        or isinstance(cash_weight, bool)
        or not isinstance(cash_weight, (int, float))
        or not isfinite(cash_weight)
        or cash_weight < 0
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or value < 0
            for mapping in (weights, current_weights)
            for value in mapping.values()
        )
        or not isclose(fsum(weights.values()) + cash_weight, 1.0, rel_tol=0, abs_tol=1e-6)
    ):
        raise AssertionError("Synthetic target optimizer inputs do not match its symbol universe.")
    turnover = fsum(
        abs(weights[symbol] - current_weights[symbol]) for symbol in weights
    )
    cost_model = constraints.get("transaction_cost_model")
    if (
        not isinstance(cost_model, dict)
        or cost_model.get("cost_basis") != "modeled_not_observed"
        or any(
            isinstance(cost_model.get(name), bool)
            or not isinstance(cost_model.get(name), (int, float))
            or not isfinite(cost_model[name])
            or cost_model[name] < 0
            for name in ("commission_bps", "slippage_bps")
        )
    ):
        raise AssertionError("Synthetic target cost inputs do not identify modeled costs.")
    expected_cost = turnover * (
        cost_model.get("commission_bps", 0) + cost_model.get("slippage_bps", 0)
    ) / 10_000
    if (
        not isclose(diagnostics["turnover_fraction"], turnover, rel_tol=1e-9, abs_tol=1e-12)
        or not isclose(
            diagnostics["estimated_cost_fraction"], expected_cost, rel_tol=1e-9, abs_tol=1e-12
        )
        or diagnostics["sector_classifications"] != constraints.get("sector_exposures")
    ):
        raise AssertionError(
            "Synthetic target diagnostics do not match their saved optimizer inputs."
        )
    if (
        constraints.get("average_daily_dollar_volume") is None
        or isinstance(constraints.get("portfolio_equity"), bool)
        or not isinstance(constraints.get("portfolio_equity"), (int, float))
        or not isfinite(constraints["portfolio_equity"])
        or constraints["portfolio_equity"] <= 0
    ):
        raise AssertionError("Synthetic target omitted its effective liquidity inputs.")
    return diagnostics, inputs


def check_synthetic_mean_variance_target(
    page, base_url: str, account_id: str
) -> dict[str, object]:
    from datetime import date, timedelta

    from quantlab_core import previous_xnys_session, xnys_sessions

    signal_session = date(2025, 1, 10)
    warmup_start = previous_xnys_session(signal_session) - timedelta(days=365)
    membership = {
        session.isoformat(): ["QLFLOW"]
        for session in xnys_sessions(warmup_start, signal_session)
    }
    strategy_response = page.request.post(
        f"{base_url}/api/strategies",
        data={
            "name": "Synthetic mean-variance diagnostics",
            "description": "Generated synthetic browser fixture only.",
            "config": {
                "eligibility_source": "synthetic browser fixture",
                "eligible_symbols_by_session": membership,
                "threshold": -1.0,
                "max_weight": 0.2,
                "allocation_method": "mean_variance",
                "risk_aversion": 1.0,
                "turnover_penalty": 0.0,
                "min_cash_weight": 0.1,
                "sector_exposures_by_session": {
                    signal_session.isoformat(): {"QLFLOW": {"Technology": 1.0}}
                },
                "max_sector_exposure": 0.8,
            },
        },
    )
    if strategy_response.status != 201:
        raise AssertionError(
            f"Synthetic mean-variance strategy returned HTTP {strategy_response.status}."
        )
    session_response = page.request.post(
        f"{base_url}/api/paper-trading/sessions",
        data={"account_id": account_id, "strategy_id": strategy_response.json()["id"]},
    )
    if session_response.status != 201:
        raise AssertionError(
            f"Synthetic mean-variance session returned HTTP {session_response.status}."
        )
    session_id = session_response.json()["id"]
    signal_response = page.request.post(
        f"{base_url}/api/paper-trading/sessions/{session_id}/signals",
        data={"signal_session": signal_session.isoformat()},
    )
    if signal_response.status != 202:
        raise AssertionError(
            f"Synthetic mean-variance signal returned HTTP {signal_response.status}."
        )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        sessions_response = page.request.get(
            f"{base_url}/api/paper-trading/sessions?account_id={account_id}"
        )
        if sessions_response.status != 200:
            raise AssertionError(
                f"Synthetic mean-variance session refresh returned HTTP {sessions_response.status}."
            )
        saved_session = next(
            row for row in sessions_response.json() if row["id"] == session_id
        )
        if saved_session["last_signal_status"] == "generated":
            break
        if saved_session["last_signal_status"] in {"blocked", "failed"}:
            raise AssertionError(
                "Synthetic mean-variance signal did not complete: "
                f"{saved_session.get('last_error')}"
            )
        time.sleep(0.1)
    else:
        raise AssertionError("Synthetic mean-variance signal did not complete within 30 seconds.")

    target_path = f"/api/paper-trading/accounts/{account_id}/target"
    target_response = page.request.get(f"{base_url}{target_path}")
    if target_response.status != 200:
        raise AssertionError(
            f"Synthetic mean-variance target returned HTTP {target_response.status}."
        )
    target = target_response.json()
    if (
        target.get("account_id") != account_id
        or target.get("session_id") != session_id
        or target.get("signal_session") != signal_session.isoformat()
        or target.get("status") != "generated"
        or target.get("rights_status") != "synthetic_only_not_market_evidence"
        or target.get("is_stale") is not False
    ):
        raise AssertionError("Synthetic mean-variance target provenance is invalid.")
    diagnostics, inputs = assert_supervised_target_optimizer_diagnostics(
        target, signal_session.isoformat()
    )
    account_path = f"/api/paper-trading/accounts/{account_id}"
    account_response = page.request.get(f"{base_url}{account_path}")
    if account_response.status != 200:
        raise AssertionError(
            f"Synthetic mean-variance account detail returned HTTP {account_response.status}."
        )
    account_detail = account_response.json()

    page.wait_for_function(
        "() => { const button = document.querySelector("
        "'#portfolio .portfolio-current-toolbar button'); "
        "return button && !button.disabled; }",
        timeout=10000,
    )
    with page.expect_response(
        lambda response: response.request.method == "GET"
        and urlsplit(response.url).path == account_path
        and response.status == 200,
        timeout=10000,
    ) as loaded_account:
        with page.expect_response(
            lambda response: response.request.method == "GET"
            and urlsplit(response.url).path == target_path
            and response.status == 200,
            timeout=10000,
        ) as loaded_target:
            page.locator("#portfolio").get_by_role(
                "button", name="Refresh account", exact=True
            ).click()
    if (
        loaded_account.value.json() != account_detail
        or loaded_target.value.json() != target
    ):
        raise AssertionError(
            "Portfolio did not render the mean-variance account and target API responses."
        )
    assert_portfolio_account_view(page, account_detail, target)

    if page.locator("#portfolio-paper-account").input_value() != account_id:
        raise AssertionError("Portfolio displayed optimizer details for the wrong account.")
    target_panel = page.locator("#portfolio .portfolio-target")
    metrics = target_panel.locator(".portfolio-target-diagnostics > div")
    metric_names = (
        "EXPECTED RETURN (5 SESSIONS)",
        "EXPECTED RISK (5 SESSIONS)",
        "GROSS TURNOVER",
        "MODELED COST",
    )
    metric_values = (
        diagnostics["expected_return_5d"],
        diagnostics["expected_risk_5d"],
        diagnostics["turnover_fraction"],
        diagnostics["estimated_cost_fraction"],
    )
    if metrics.count() != len(metric_names):
        raise AssertionError("Portfolio did not render all supervised optimizer diagnostics.")
    for index, (name, value) in enumerate(zip(metric_names, metric_values)):
        metric = metrics.nth(index)
        if (
            metric.locator("span").inner_text() != name
            or metric.locator("strong").inner_text() != f"{value * 100:.2f}%"
        ):
            raise AssertionError(f"Portfolio optimizer metric differs from the API: {name}.")

    def percent(value: float) -> str:
        return f"{value * 100:.2f}%"

    def decimal(value: float) -> str:
        return f"{value:g}"

    def exposure_text(exposure: dict[str, float] | None) -> str:
        return "Unavailable" if exposure is None else " · ".join(
            f"{sector}: {percent(weight)}" for sector, weight in sorted(exposure.items())
        ) or "None"

    constraints = inputs["constraints"]
    target_panel.get_by_text(
        f"Actual sector exposure · {exposure_text(diagnostics['actual_sector_exposure'])}",
        exact=True,
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        f"Target sector exposure · {exposure_text(diagnostics['target_sector_exposure'])}",
        exact=True,
    ).wait_for(timeout=10000)
    constraint_parts = [
        f"Risk aversion λ {decimal(inputs['risk_aversion'])}",
        f"Maximum position {percent(inputs['max_weight'])}",
        f"Minimum cash {percent(constraints['min_cash_weight'])}",
        f"Turnover penalty {decimal(constraints['turnover_penalty'])}",
        f"Liquidity limit {percent(constraints['participation_rate'])} of 20-session ADV / equity",
        f"Sector cap {percent(constraints['max_sector_exposure'])}",
    ]
    target_panel.get_by_text(
        "Applied constraints · " + " · ".join(constraint_parts), exact=True
    ).wait_for(timeout=10000)
    target_panel.get_by_text("Synthetic-only target · not market evidence.", exact=True).wait_for(
        timeout=10000
    )
    target_panel.get_by_text(
        "Expected risk is the unannualized standard deviation of five-session returns.",
        exact=False,
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        "Modeled cost is based on assumptions, not observed fills", exact=False
    ).wait_for(timeout=10000)
    target_panel.get_by_text(
        "They do not confirm that orders were accepted or filled.", exact=False
    ).wait_for(timeout=10000)

    failed_signal_session = date(2025, 1, 17)
    failed_signal_response = page.request.post(
        f"{base_url}/api/paper-trading/sessions/{session_id}/signals",
        data={"signal_session": failed_signal_session.isoformat()},
    )
    if failed_signal_response.status != 202:
        raise AssertionError(
            f"Synthetic failed latest signal returned HTTP {failed_signal_response.status}."
        )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        sessions_response = page.request.get(
            f"{base_url}/api/paper-trading/sessions?account_id={account_id}"
        )
        if sessions_response.status != 200:
            raise AssertionError(
                f"Synthetic failed signal refresh returned HTTP {sessions_response.status}."
            )
        saved_session = next(
            row for row in sessions_response.json() if row["id"] == session_id
        )
        if (
            saved_session["last_signal_session"] == failed_signal_session.isoformat()
            and saved_session["last_signal_status"] in {"blocked", "failed"}
        ):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("Synthetic latest signal did not fail within 30 seconds.")
    if (
        saved_session["status"] != "active"
        or saved_session["pending_signal_session"] is not None
        or saved_session["last_signal_status"] != "blocked"
        or saved_session["last_signal_order_ids"]
    ):
        raise AssertionError(
            "Synthetic latest signal did not fail without resuming or placing orders."
        )

    failed_target_response = page.request.get(f"{base_url}{target_path}")
    if failed_target_response.status != 200:
        raise AssertionError(
            f"Synthetic failed target returned HTTP {failed_target_response.status}."
        )
    target = failed_target_response.json()
    if (
        target.get("account_id") != account_id
        or target.get("session_id") != session_id
        or target.get("signal_session") != failed_signal_session.isoformat()
        or target.get("status") != "blocked"
        or target.get("weights") is not None
        or target.get("cash_weight") is not None
    ):
        raise AssertionError("The latest failed signal did not replace the earlier target.")
    failed_account_response = page.request.get(f"{base_url}{account_path}")
    if (
        failed_account_response.status != 200
        or failed_account_response.json() != account_detail
    ):
        raise AssertionError("The unsuccessful latest signal changed account holdings or cash.")

    with page.expect_response(
        lambda response: response.request.method == "GET"
        and urlsplit(response.url).path == account_path
        and response.status == 200,
        timeout=10000,
    ) as failed_account:
        with page.expect_response(
            lambda response: response.request.method == "GET"
            and urlsplit(response.url).path == target_path
            and response.status == 200,
            timeout=10000,
        ) as failed_target:
            page.locator("#portfolio").get_by_role(
                "button", name="Refresh account", exact=True
            ).click()
    if (
        failed_account.value.json() != account_detail
        or failed_target.value.json() != target
    ):
        raise AssertionError("Portfolio kept the earlier target after a later signal failed.")
    assert_portfolio_account_view(page, account_detail, target)
    target_panel.get_by_text("Signal status · BLOCKED", exact=True).wait_for(timeout=10000)
    target_panel.get_by_text(
        f"Target signal session · {failed_signal_session.isoformat()}", exact=True
    ).wait_for(timeout=10000)
    target_panel.get_by_text("Signal status · GENERATED", exact=True).wait_for(
        state="detached", timeout=10000
    )
    if target_panel.locator(".portfolio-target-diagnostics").count():
        raise AssertionError("The earlier optimizer diagnostics remained visible after failure.")

    return {
        "account_id": account_id,
        "session_id": session_id,
        "account_detail": account_detail,
        "target": target,
    }


def check_supervised_paper_lifecycle(
    page, base_url: str, uvicorn_log_path: Path
) -> dict[str, object]:
    """Exercise a local supervised paper session with deterministic synthetic bars."""
    from datetime import date, timedelta

    from quantlab_core import previous_xnys_session, xnys_sessions

    section = page.locator("#paper-trading")
    account_id = section.locator(".paper-toolbar label").filter(
        has_text="ACCOUNT"
    ).locator("select").input_value()
    if not account_id:
        raise AssertionError("Paper lifecycle requires the newly created simulated account")

    browser_poll_events: list[dict[str, object]] = []

    def is_supervised_session_poll(url: str, method: str) -> bool:
        parsed = urlsplit(url)
        return (
            method == "GET"
            and parsed.path == "/api/paper-trading/sessions"
        )

    def record_poll_event(event: dict[str, object]) -> None:
        browser_poll_events.append(event)
        del browser_poll_events[:-12]

    def record_session_poll_response(response) -> None:
        if is_supervised_session_poll(response.url, response.request.method):
            record_poll_event(
                {"method": response.request.method, "status": response.status}
            )

    def record_session_poll_failure(request) -> None:
        if is_supervised_session_poll(request.url, request.method):
            record_poll_event(
                {"method": request.method, "failure": request.failure or "failed"}
            )

    page.on("response", record_session_poll_response)
    page.on("requestfailed", record_session_poll_failure)

    signal_session = date(2025, 1, 3)
    warmup_start = previous_xnys_session(signal_session) - timedelta(days=365)
    sessions = xnys_sessions(warmup_start, signal_session)
    membership = {session.isoformat(): ["QLFLOW"] for session in sessions}
    strategy_response = page.request.post(
        f"{base_url}/api/strategies",
        data={
            "name": "Synthetic supervised lifecycle",
            "description": "Local browser fixture only.",
            "config": {
                "eligibility_source": "synthetic browser fixture",
                "eligible_symbols_by_session": membership,
                "threshold": 0.0,
                "max_weight": 0.2,
            },
        },
    )
    if strategy_response.status != 201:
        raise AssertionError(
            f"Synthetic strategy creation returned HTTP {strategy_response.status}"
        )
    strategy = strategy_response.json()

    # This strategy is a server-side fixture, so reload to refresh the shared page state.
    page.reload(wait_until="domcontentloaded")
    section = page.locator("#paper-trading")
    account_select = section.locator(".paper-toolbar label").filter(
        has_text="ACCOUNT"
    ).locator("select")
    account_select.locator(f'option[value="{account_id}"]').wait_for(
        state="attached", timeout=10000
    )
    account_select.select_option(account_id)
    section.get_by_text("ORDERS ENABLED", exact=True).wait_for(timeout=10000)

    strategy_select = section.locator("#supervised-paper-strategy")
    strategy_select.locator(f'option[value="{strategy["id"]}"]').wait_for(
        state="attached", timeout=10000
    )
    strategy_select.select_option(str(strategy["id"]))
    with page.expect_response(
        lambda response: response.url.endswith("/api/paper-trading/sessions")
        and response.request.method == "POST",
        timeout=10000,
    ) as started:
        section.get_by_role("button", name="Start session", exact=True).click()
    if started.value.status != 201:
        raise AssertionError(f"Supervised session start returned HTTP {started.value.status}")
    session_id = started.value.json()["id"]
    session_card = section.locator(".paper-state").filter(
        has_text="Synthetic supervised lifecycle"
    )
    try:
        session_card.get_by_text("ACTIVE · CONNECTED", exact=True).wait_for(timeout=10000)
    except Exception as error:
        try:
            session_card_text = "\n---\n".join(
                section.locator(".paper-state").all_inner_texts()
            )
        except Exception:
            session_card_text = ""
        diagnostics = collect_paper_lifecycle_diagnostics(
            page,
            base_url,
            account_id,
            session_id,
            uvicorn_log_path,
            browser_poll_events=browser_poll_events,
            session_card_text=session_card_text,
        )
        raise AssertionError(
            "Supervised session did not become ACTIVE · CONNECTED within 10 seconds; "
            f"diagnostics={json.dumps(diagnostics, sort_keys=True)}"
        ) from error
    signal_input = session_card.locator(f"#supervised-signal-session-{session_id}")
    signal_input.fill(signal_session.isoformat())
    with page.expect_response(
        lambda response: response.url.endswith(f"/sessions/{session_id}/signals")
        and response.request.method == "POST",
        timeout=10000,
    ) as generated:
        session_card.get_by_role("button", name="Generate signal", exact=True).click()
    if generated.value.status != 202:
        raise AssertionError(f"Signal queue returned HTTP {generated.value.status}")
    try:
        session_card.get_by_text("Last signal · generated", exact=False).wait_for(
            timeout=30000
        )
    except Exception as error:
        try:
            session_card_text = "\n---\n".join(
                section.locator(".paper-state").all_inner_texts()
            )
        except Exception:
            session_card_text = ""
        diagnostics = collect_paper_lifecycle_diagnostics(
            page,
            base_url,
            account_id,
            session_id,
            uvicorn_log_path,
            browser_poll_events=browser_poll_events,
            session_card_text=session_card_text,
        )
        diagnostics["signal_request_http_status"] = generated.value.status
        raise AssertionError(
            "Supervised signal did not reach generated UI status within 30 seconds; "
            f"diagnostics={json.dumps(diagnostics, sort_keys=True)}"
        ) from error
    session_payload = page.request.get(
        f"{base_url}/api/paper-trading/sessions?account_id={account_id}"
    )
    if session_payload.status != 200:
        raise AssertionError(f"Supervised session refresh returned HTTP {session_payload.status}")
    saved_session = next(
        row for row in session_payload.json() if row["id"] == session_id
    )
    if saved_session["last_signal_status"] != "generated" or not saved_session[
        "last_signal_order_ids"
    ]:
        raise AssertionError("Generated signal did not record its deterministic order ID")
    order_id = saved_session["last_signal_order_ids"][0]
    session_card.get_by_text(order_id, exact=False).wait_for(timeout=10000)
    order_history = section.locator(".paper-orders").filter(
        has=page.get_by_role("heading", name="Orders and history")
    )
    order_history.get_by_text("QLFLOW", exact=True).wait_for(timeout=10000)
    order_history.get_by_text(order_id, exact=True).wait_for(timeout=10000)
    order_row = order_history.locator("tbody tr").filter(has_text=order_id)
    order_row.get_by_text("filled", exact=True).wait_for(timeout=10000)
    fills = section.locator(".paper-orders").filter(
        has=page.get_by_role("heading", name="Recorded fills")
    )
    fills.get_by_text("QLFLOW", exact=True).wait_for(timeout=10000)

    with page.expect_response(
        lambda response: response.url.endswith(f"/sessions/{session_id}/stop")
        and response.request.method == "POST",
        timeout=10000,
    ) as stopped:
        session_card.get_by_role("button", name="Stop session", exact=True).click()
    if stopped.value.status != 200:
        raise AssertionError(f"Supervised session stop returned HTTP {stopped.value.status}")
    session_card.get_by_text("STOPPED · DISCONNECTED", exact=True).wait_for(timeout=10000)
    return check_portfolio_account_target(
        page, base_url, account_id, session_id, signal_session.isoformat()
    )


def hold_initial_strategy_list(page) -> None:
    page.add_init_script(
        """(() => {
          const originalFetch = window.fetch.bind(window);
          let held = false;
          window.fetch = async (input, init) => {
            const url = typeof input === "string" ? input : input.url;
            if (
              !held && url.endsWith("/api/strategies") &&
              (!init?.method || init.method === "GET")
            ) {
              held = true;
              const response = await originalFetch(input, init);
              const readJson = response.json.bind(response);
              Object.defineProperty(response, "json", { value: async () => {
                const value = await readJson();
                window.__quantlabStaleStrategiesParsed = true;
                window.__quantlabStaleStrategyRows = value;
                return value;
              }});
              window.__quantlabInitialStrategiesPending = true;
              return new Promise(resolve => {
                window.__quantlabReleaseInitialStrategies = () => resolve(response);
              });
            }
            return originalFetch(input, init);
          };
        })();"""
    )


def hold_initial_strategy_models(page) -> None:
    page.add_init_script(
        """(() => {
          const originalFetch = window.fetch.bind(window);
          let held = false;
          window.fetch = async (input, init) => {
            const url = typeof input === "string" ? input : input.url;
            if (
              !held && url.endsWith("/api/models") &&
              (!init?.method || init.method === "GET")
            ) {
              held = true;
              const response = await originalFetch(input, init);
              const readJson = response.json.bind(response);
              Object.defineProperty(response, "json", { value: async () => {
                const value = await readJson();
                window.__quantlabStaleModelsParsed = true;
                return value;
              }});
              window.__quantlabInitialModelsPending = true;
              return new Promise(resolve => {
                window.__quantlabReleaseInitialModels = () => resolve(response);
              });
            }
            return originalFetch(input, init);
          };
        })();"""
    )


def mock_strategy_models(page) -> tuple[str, dict[str, int | bool]]:
    artifact_id = "c" * 64
    model = {
        "artifact_id": artifact_id,
        "model_type": "ridge",
        "registry_version": 1,
        "target": "absolute_five_session_open_to_open_return",
        "bundle_version": 1,
        "validation_mse": 0.01,
        "feature_columns": [],
    }
    requests: dict[str, int | bool] = {"count": 0, "fail_next": False}

    def mock_models(route) -> None:
        requests["count"] += 1
        if requests["fail_next"]:
            requests["fail_next"] = False
            route.fulfill(status=503, json={"detail": "temporary model catalog failure"})
        else:
            route.fulfill(json=[] if requests["count"] == 1 else [model])

    page.route("**/api/models", mock_models)
    return artifact_id, requests


def check_strategy_model_list_race(page, artifact_id: str) -> None:
    page.wait_for_function("window.__quantlabInitialModelsPending === true", timeout=10000)
    nav = page.get_by_role("navigation", name="Main navigation")
    nav.get_by_role("link", name="Overview").click()
    nav.get_by_role("link", name="Strategies").click()

    model_select = page.locator("#strategy-model")
    registered_option = model_select.locator(f'option[value="{artifact_id}"]')
    registered_option.wait_for(state="attached", timeout=10000)
    model_select.select_option(artifact_id)
    registered_label = registered_option.inner_text()
    if model_select.input_value() != artifact_id or "Unlisted artifact" in registered_label:
        raise AssertionError("The newer registered strategy model was not selectable")

    page.evaluate("window.__quantlabReleaseInitialModels()")
    page.wait_for_function("window.__quantlabStaleModelsParsed === true", timeout=10000)
    page.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    registered_label = registered_option.inner_text()
    if model_select.input_value() != artifact_id or "Unlisted artifact" in registered_label:
        raise AssertionError("The stale model response replaced the newer registered model")


def check_strategy_model_error_retry(
    page, artifact_id: str, requests: dict[str, int | bool]
) -> None:
    requests["fail_next"] = True
    nav = page.get_by_role("navigation", name="Main navigation")
    nav.get_by_role("link", name="Overview").click()
    page.get_by_role("heading", name="Overview", exact=True, level=1).wait_for(
        timeout=10000
    )
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/models")
        and response.request.method == "GET"
        and response.status == 503,
        timeout=10000,
    ):
        nav.get_by_role("link", name="Strategies").click()

    alert = page.get_by_role("alert").filter(has_text="Could not load registered models.")
    alert.wait_for(timeout=10000)
    retry = alert.get_by_role("button", name="Retry model list")
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/models")
        and response.request.method == "GET"
        and response.status == 200,
        timeout=10000,
    ):
        retry.click()

    model_select = page.locator("#strategy-model")
    model_option = model_select.locator(f'option[value="{artifact_id}"]')
    model_option.wait_for(state="attached", timeout=10000)
    alert.wait_for(state="hidden", timeout=10000)


def check_strategy_list_race(page) -> None:
    page.wait_for_function("window.__quantlabInitialStrategiesPending === true", timeout=10000)
    market_data = page.get_by_role("region", name="Market data lookup")
    market_data.get_by_label("Instrument symbol", exact=True).fill("QLRACE")
    market_data.get_by_label("Start date").fill("2024-01-02")
    market_data.get_by_label("End date").fill("2024-02-02")
    with page.expect_response(
        lambda response: (
            response.url.split("?", 1)[0].endswith("/api/market-data/demo")
            and response.request.method == "POST"
        ),
        timeout=30000,
    ) as demo_response:
        market_data.get_by_role("button", name="Create synthetic demo").click()
    response = demo_response.value
    if not response.ok:
        raise AssertionError(f"Synthetic demo returned HTTP {response.status}")
    strategy = response.json()["strategy"]
    strategy_id = strategy["id"]
    strategy_list = page.get_by_role("region", name="Strategies list")
    strategy_list.get_by_text(strategy["name"], exact=True).wait_for(timeout=10000)
    backtest_strategy = page.locator("#bt-strategy")
    strategy_option = backtest_strategy.locator(f'option[value="{strategy_id}"]')
    strategy_option.wait_for(state="attached", timeout=10000)

    page.evaluate("window.__quantlabReleaseInitialStrategies()")
    page.wait_for_function("window.__quantlabStaleStrategiesParsed === true", timeout=10000)
    if page.evaluate("window.__quantlabStaleStrategyRows.length") != 0:
        raise AssertionError("The held initial strategy response was not the pre-demo snapshot")
    page.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    strategy_list.get_by_text(strategy["name"], exact=True).wait_for(timeout=10000)
    strategy_option.wait_for(state="attached", timeout=10000)
    backtest_strategy.select_option(str(strategy_id))
    if backtest_strategy.input_value() != str(strategy_id):
        raise AssertionError("The retained synthetic strategy is not selectable for backtesting")

    def is_archive_request(request) -> bool:
        path = request.url.split("?", 1)[0]
        return (
            request.method == "POST" and path.endswith(f"/api/strategies/{strategy_id}/archive")
        ) or (
            request.method == "DELETE" and path.endswith(f"/api/strategies/{strategy_id}")
        )

    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    try:
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_request(is_archive_request, timeout=1000):
            strategy_list.get_by_role("button", name=f"Archive {strategy['name']}").click()
    except PlaywrightTimeoutError:
        pass
    else:
        raise AssertionError("Canceling archive sent a strategy archive API request")
    strategy_list.get_by_text(strategy["name"], exact=True).wait_for(timeout=10000)


def check_strategy_create_refresh_failure(browser, base_url: str) -> None:
    existing = {
        "id": 987650,
        "version": 1,
        "name": "Targeted existing strategy",
        "description": "Synthetic browser fixture.",
        "config": {},
        "archived": False,
    }
    for initial_rows in ([], [existing]):
        strategy = {
            "id": 987651,
            "version": 1,
            "name": "Targeted create refresh failure",
            "description": "Synthetic browser fixture.",
            "config": {},
            "archived": False,
        }
        state = {"list_reads": 0}
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.route(
            "**/api/**",
            lambda route: route.fulfill(
                status=503,
                content_type="text/plain",
                body="Unexpected mocked API request.",
            ),
        )
        page.route(
            "**/api/health", lambda route: route.fulfill(json={"status": "ok"})
        )
        page.route("**/api/models", lambda route: route.fulfill(json=[]))

        def mock_strategies(route) -> None:
            if route.request.method == "GET":
                state["list_reads"] += 1
                if state["list_reads"] == 1:
                    route.fulfill(json=initial_rows)
                elif state["list_reads"] == 2:
                    route.fulfill(
                        status=503,
                        content_type="text/plain",
                        body="Synthetic strategy list refresh failed.",
                    )
                else:
                    route.fulfill(json=[*initial_rows, strategy])
                return
            if route.request.method == "POST":
                if route.request.post_data_json.get("name") != strategy["name"]:
                    raise AssertionError("Strategy creation sent an unexpected fixture")
                route.fulfill(status=201, json=strategy)
                return
            raise AssertionError(f"Unexpected strategy API method: {route.request.method}")

        page.route("**/api/strategies**", mock_strategies)
        try:
            page.goto(f"{base_url}/#strategies", wait_until="domcontentloaded")
            strategy_list = page.get_by_role("region", name="Strategies list")
            if initial_rows:
                strategy_list.get_by_text(existing["name"], exact=True).wait_for(
                    timeout=10000
                )
            else:
                strategy_list.get_by_text("No strategies yet", exact=True).wait_for(
                    timeout=10000
                )

            page.locator("#strategy-name").fill(strategy["name"])
            with page.expect_response(
                lambda response: response.url.endswith("/api/strategies")
                and response.request.method == "POST",
                timeout=10000,
            ) as created:
                page.get_by_role("button", name="Create strategy").click()
            if created.value.status != 201:
                raise AssertionError("Synthetic strategy creation did not succeed")

            error = page.get_by_role("alert").filter(
                has_text="Synthetic strategy list refresh failed."
            )
            error.wait_for(timeout=10000)
            error.get_by_role("button", name="Retry").wait_for(timeout=10000)
            if initial_rows:
                strategy_list.get_by_text(existing["name"], exact=True).wait_for(
                    timeout=10000
                )
            else:
                strategy_list.get_by_text(
                    "Strategies could not be loaded. Retry to check for saved strategies.",
                    exact=True,
                ).wait_for(timeout=10000)
                with page.expect_response(
                    lambda response: response.url.endswith("/api/strategies")
                    and response.request.method == "GET"
                    and response.status == 200,
                    timeout=10000,
                ):
                    error.get_by_role("button", name="Retry").click()
                strategy_list.get_by_text(strategy["name"], exact=True).wait_for(
                    timeout=10000
                )
        finally:
            page.close()


def check_strategy_membership_csv_import(page) -> None:
    strategy = {
        "id": 987654,
        "version": 1,
        "name": "Targeted membership CSV strategy",
        "description": "Synthetic browser fixture.",
        "config": {},
        "archived": False,
    }
    def mock_strategy_save(route) -> None:
        if route.request.method == "GET":
            response = route.fetch()
            rows = response.json()
            route.fulfill(response=response, json=[*rows, strategy])
            return
        payload = route.request.post_data_json
        if route.request.method == "POST" and route.request.url.endswith("/api/strategies"):
            expected = {
                "threshold": 0.15,
                "max_weight": 0.3,
                "eligibility_source": "Operator supplied CSV",
                "eligible_symbols_by_session": {
                    "2024-01-02": ["AAA", "BBB"],
                    "2024-01-03": ["CCC"],
                },
            }
            if payload["config"] != expected:
                raise AssertionError("Creating the imported strategy lost config or membership")
            strategy.update(payload)
            route.fulfill(status=201, json=strategy)
            return
        if route.request.method == "PATCH" and route.request.url.endswith(
            f"/api/strategies/{strategy['id']}"
        ):
            expected = {
                "threshold": 0.15,
                "max_weight": 0.3,
                "eligibility_source": "Operator supplied CSV",
                "eligible_symbols_by_session": {"2024-01-04": ["DDD"]},
            }
            if payload["config"] != expected:
                raise AssertionError("Updating the imported strategy lost config or membership")
            strategy.update(payload)
            strategy["version"] += 1
            route.fulfill(json=strategy)
            return
        raise AssertionError(f"Unexpected strategy membership request: {route.request.method}")

    page.route("**/api/strategies**", mock_strategy_save)
    page.locator("#strategy-name").fill(strategy["name"])
    page.locator("#strategy-config").fill(json.dumps({"threshold": 0.15, "max_weight": 0.3}))
    page.locator("#strategy-eligibility-csv").set_input_files(
        {
            "name": "membership.csv",
            "mimeType": "text/csv",
            "buffer": b"session,symbol\n2024-01-02,AAA\n2024-01-02,BBB\n2024-01-03,CCC\n",
        }
    )
    page.get_by_role("status").filter(
        has_text="Imported 3 memberships across 2 sessions into the unsaved draft."
    ).wait_for(timeout=10000)
    with page.expect_response(
        lambda response: response.url.endswith("/api/strategies")
        and response.request.method == "POST",
        timeout=10000,
    ) as created:
        page.get_by_role("button", name="Create strategy").click()
    if created.value.status != 201:
        raise AssertionError("The membership CSV strategy was not created")

    strategy_list = page.get_by_role("region", name="Strategies list")
    strategy_list.get_by_text(strategy["name"], exact=True).wait_for(timeout=10000)
    strategy_list.get_by_role("button", name=f"Edit {strategy['name']}").click()
    page.locator("#strategy-eligibility-csv").set_input_files(
        {
            "name": "membership-update.csv",
            "mimeType": "text/csv",
            "buffer": b"session,symbol\n2024-01-04,DDD\n",
        }
    )
    page.get_by_role("status").filter(
        has_text="Imported 1 memberships across 1 sessions into the unsaved draft."
    ).wait_for(timeout=10000)
    with page.expect_response(
        lambda response: response.url.endswith(f"/api/strategies/{strategy['id']}")
        and response.request.method == "PATCH",
        timeout=10000,
    ) as updated:
        page.get_by_role("button", name="Save changes").click()
    if updated.value.status != 200 or updated.value.json()["version"] != 2:
        raise AssertionError("The membership CSV strategy update did not create version 2")

    page.get_by_role("navigation", name="Main navigation").get_by_role(
        "link", name="Backtesting"
    ).click()
    backtest_strategy = page.locator("#bt-strategy")
    backtest_strategy.locator(f'option[value="{strategy["id"]}"]').wait_for(
        state="attached", timeout=10000
    )
    backtest_strategy.select_option(str(strategy["id"]))
    if backtest_strategy.input_value() != str(strategy["id"]):
        raise AssertionError("The imported membership strategy is not selectable for backtesting")


def check_market_data_ingestion(page, base_url: str, persisted_bar) -> None:
    section = page.get_by_role("region", name="Market data lookup")
    section.get_by_label("Historical data provider").select_option("alpaca")
    refresh = section.get_by_label("Refresh the full selected date range")
    if refresh.is_enabled():
        raise AssertionError("Alpaca's mandatory full-range refresh control must be disabled")
    section.get_by_text(
        "Alpaca always refetches the selected raw-bar range and action snapshot", exact=False
    ).wait_for(timeout=10000)
    section.get_by_label("Instrument symbol", exact=True).fill("QLPOLL")
    section.get_by_label("Start date").fill("2024-01-02")
    section.get_by_label("End date").fill("2024-01-02")
    check_market_data_persisted_readback(page, base_url, persisted_bar)

    section.get_by_role("textbox", name="Search stored symbols").fill("QL")
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/market-data/search")
        and response.request.method == "GET",
        timeout=10000,
    ):
        section.get_by_role("button", name="Search locally stored").click()
    stored_symbol = section.get_by_role("row").filter(has_text="QLPOLL")
    stored_symbol.get_by_role("button", name="Use QLPOLL as instrument symbol").click()
    if section.get_by_label("Instrument symbol", exact=True).input_value() != "QLPOLL":
        raise AssertionError("Stored-symbol selection did not update the instrument input")
    section.locator("svg.ohlcv-chart").wait_for(state="detached", timeout=10000)
    if (
        section.locator(".market-facts strong").all_text_contents() != ["Not loaded"] * 3
        or section.locator(".market-reports strong").all_text_contents()
        != ["Not loaded"] * 4
        + ["Unavailable — the API exposes a content fingerprint, not a dataset-version identifier."]
    ):
        raise AssertionError("Stored-symbol selection left previous query results visible")

    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith(
            "/api/market-data/QLPOLL/ingest"
        )
        and response.request.method == "POST",
        timeout=10000,
    ) as submit_response:
        section.get_by_role("button", name="Download / update").click()
    if parse_qs(urlsplit(submit_response.value.url).query).get("provider") != ["alpaca"]:
        raise AssertionError(
            "The default historical provider was not sent with the ingestion request"
        )
    if submit_response.value.status != 503:
        raise AssertionError("Unreviewed Alpaca ingestion did not fail closed")
    if submit_response.value.json().get("detail") != (
        "provider review must permit persistent market-data retention"
    ):
        raise AssertionError("Unreviewed Alpaca ingestion returned the wrong error")
    section.get_by_role("alert").filter(
        has_text="provider review must permit persistent market-data retention"
    ).wait_for(timeout=10000)
    no_job = page.request.get(f"{base_url}/api/market-data/ingestions/1")
    if no_job.status != 404:
        raise AssertionError("Rejected Alpaca ingestion created a durable job")


def check_market_data_persisted_readback(page, base_url: str, expected_bar) -> None:
    from quantlab_core import input_bars_sha256

    section = page.get_by_role("region", name="Market data lookup")
    fields = (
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
    )
    expected_values = [getattr(expected_bar, field) for field in fields]
    start = end = expected_bar.session.isoformat()
    bars_response = page.request.get(
        f"{base_url}/api/market-data/{expected_bar.symbol}?start={start}&end={end}"
    )
    if bars_response.status != 200:
        raise AssertionError(
            f"Persisted synthetic bars read returned HTTP {bars_response.status}"
        )
    persisted_bars = bars_response.json()
    if (
        len(persisted_bars) != 1
        or [persisted_bars[0].get(field) for field in fields] != expected_values
        or persisted_bars[0]["provider"] != expected_bar.provider
        or persisted_bars[0]["license"] != expected_bar.license
        or persisted_bars[0]["data_origin"] != "synthetic_generated"
        or persisted_bars[0]["corporate_actions_status"] != "verified"
        or not persisted_bars[0].get("synthetic_provenance_json")
        or persisted_bars[0]["operator_rights_attestation"] is not None
    ):
        raise AssertionError(
            "Persisted API raw/adjusted OHLCV differed from the synthetic store row"
        )

    quality_response = page.request.get(
        f"{base_url}/api/market-data/{expected_bar.symbol}/quality?start={start}&end={end}"
    )
    if quality_response.status != 200:
        raise AssertionError(
            f"Persisted synthetic quality read returned HTTP {quality_response.status}"
        )
    quality = quality_response.json()
    expected_fingerprint = input_bars_sha256([expected_bar])
    if (
        not quality["valid"]
        or quality["expected_sessions"] != 1
        or quality["observed_sessions"] != 1
        or quality["missing_sessions"]
        or quality["duplicate_sessions"]
        or quality["unexpected_sessions"]
        or quality["snapshot_sha256"] != expected_fingerprint
        or quality["corporate_actions_status_counts"]
        != {"unknown": 0, "snapshot": 0, "verified": 1}
    ):
        raise AssertionError("Persisted synthetic quality differed from the synthetic store row")

    with page.expect_response(
        lambda response: urlsplit(response.url).path
        == f"/api/market-data/{expected_bar.symbol}/quality"
        and response.request.method == "GET",
        timeout=10000,
    ) as ui_quality_response:
        with page.expect_response(
            lambda response: urlsplit(response.url).path
            == f"/api/market-data/{expected_bar.symbol}"
            and response.request.method == "GET",
            timeout=10000,
        ) as ui_bars_response:
            section.get_by_role("button", name="Retrieve history").click()
    if (
        ui_bars_response.value.status != 200
        or ui_bars_response.value.json() != persisted_bars
        or ui_quality_response.value.status != 200
        or ui_quality_response.value.json() != quality
    ):
        raise AssertionError("The Market Data UI did not receive the persisted API records")
    section.get_by_role(
        "img", name=f"Daily OHLC and volume for {expected_bar.symbol}"
    ).wait_for(timeout=10000)

    if section.locator(".market-facts strong").nth(1).inner_text().strip() != (
        f"{expected_bar.provider} / {expected_bar.license}"
    ):
        raise AssertionError("The UI provider/license label differed from persisted bars")
    reports = section.locator(".market-reports strong").all_text_contents()
    expected_fingerprint_label = (
        "SHA-256 fingerprint of bars currently stored in the requested range: "
        f"{expected_fingerprint}"
    )
    if (
        reports[0] != "Valid · 0 duplicate · 0 unexpected"
        or reports[1] != "0 missing · 1 observed / 1 expected"
        or reports[2] != "1 verified · 0 snapshot · 0 unknown rows"
        or reports[3] != expected_fingerprint_label
    ):
        raise AssertionError("The Market Data UI quality report differed from persisted data")

    section.get_by_text("View daily OHLCV records", exact=True).click()
    table = section.get_by_role("region", name="Daily OHLCV records")
    row = table.get_by_role("row").filter(has_text=start)
    cells = [cell.strip() for cell in row.get_by_role("cell").all_text_contents()]
    if len(cells) != 11 or cells[0] != start or [float(value) for value in cells[1:]] != [
        float(value) for value in expected_values
    ]:
        raise AssertionError("The expanded OHLCV table differed from the persisted synthetic row")
    for width in (390, 320):
        check_market_data_table_scrolling(page, width)
    page.set_viewport_size({"width": 1280, "height": 900})


def check_market_data_table_scrolling(page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 844})
    metrics = page.get_by_role("region", name="Daily OHLCV records").evaluate(
        """wrapper => {
          const rect = wrapper.getBoundingClientRect();
          const table = wrapper.querySelector('table');
          return {
            viewport: window.innerWidth,
            documentWidth: document.documentElement.scrollWidth,
            bodyWidth: document.body.scrollWidth,
            left: rect.left,
            right: rect.right,
            clientWidth: wrapper.clientWidth,
            scrollWidth: wrapper.scrollWidth,
            overflowX: getComputedStyle(wrapper).overflowX,
            tableWidth: table?.getBoundingClientRect().width ?? 0,
          };
        }"""
    )
    if (
        metrics["viewport"] != width
        or metrics["documentWidth"] > width
        or metrics["bodyWidth"] > width
        or metrics["left"] < 0
        or metrics["right"] > width
        or metrics["clientWidth"] <= 0
        or metrics["scrollWidth"] <= metrics["clientWidth"]
        or metrics["overflowX"] not in {"auto", "scroll"}
        or metrics["tableWidth"] <= metrics["clientWidth"]
    ):
        raise AssertionError(
            f"Populated OHLCV table does not scroll within its wrapper at {width}px: {metrics}"
        )


def check_market_data_csv_import(page, base_url: str) -> None:
    section = page.get_by_role("region", name="Market data lookup")
    symbol, start, end = "QLCSV", "2024-01-02", "2024-01-03"
    provider, license_label = "Alpaca", "Generated synthetic data; test only"
    csv_text = (
        "session,symbol,open,high,low,close,volume\n"
        "2024-01-02,QLCSV,10,12,9,11,100\n"
        "2024-01-03,QLCSV,11,13,10,12,120\n"
    )
    section.get_by_label("Instrument symbol", exact=True).fill(symbol)
    section.get_by_label("Start date").fill(start)
    section.get_by_label("End date").fill(end)
    section.get_by_label("Daily market data CSV").set_input_files(
        {"name": "synthetic-qlcsv.csv", "mimeType": "text/csv", "buffer": csv_text.encode()}
    )
    section.get_by_label("CSV provider").select_option("alpaca")
    section.get_by_label("Alpaca CSV feed").select_option("iex")
    section.get_by_label("CSV license label").fill(license_label)

    with page.expect_response(
        lambda response: "/api/market-data/QLCSV/import-csv" in response.url
        and response.request.method == "POST",
        timeout=10000,
    ) as upload_response:
        section.get_by_role("button", name="Import CSV locally").click()
    response = upload_response.value
    if response.status != 503:
        raise AssertionError(
            f"Synthetic CSV import returned HTTP {response.status}, expected fail-closed 503"
        )
    if response.request.headers.get("content-type") != "text/csv":
        raise AssertionError("CSV import did not send a text/csv request")
    if response.request.post_data != csv_text:
        raise AssertionError("CSV upload body differed from the synthetic fixture")
    upload_url = urlsplit(response.url)
    query = parse_qs(upload_url.query)
    if query != {
        "start": [start],
        "end": [end],
        "provider": [provider],
        "license": [license_label],
        "feed": ["iex"],
    }:
        raise AssertionError("CSV import request did not include the selected range and labels")
    if response.json().get("detail") != (
        "configured provider review must permit persistent market-data retention"
    ):
        raise AssertionError("CSV import did not fail closed for the missing provider review")
    section.get_by_role("alert").filter(
        has_text="configured provider review must permit persistent market-data retention"
    ).wait_for(timeout=10000)

    bars_response = page.request.get(
        f"{base_url}/api/market-data/{symbol}?start={start}&end={end}"
    )
    if bars_response.status != 200:
        raise AssertionError(f"Stored bars read returned HTTP {bars_response.status}")
    if bars_response.json() != []:
        raise AssertionError("Rejected CSV import persisted synthetic bars")


def mock_backtest_progress(page) -> dict[str, object]:
    strategy = {
        "id": 77,
        "version": 1,
        "name": "Targeted snapshot strategy",
        "description": "Synthetic browser fixture.",
        "config": {
            "eligibility_source": "synthetic-targeted",
            "eligible_symbols_by_session": {"2024-01-02": ["QLTEST"]},
            "threshold": 0.0,
            "max_weight": 0.2,
        },
        "archived": False,
    }
    state: dict[str, object] = {
        "status": "queued",
        "phase": "queued",
        "completed_sessions": 0,
        "total_sessions": None,
        "delay_next_history": False,
        "keep_polling_after_completion": False,
        "result_requests": 0,
        "history_failures_after_result": 0,
        "history_successes_after_result": 0,
        "retry_before_history_success": False,
        "export_requests": 0,
        "strategy": strategy,
        "submitted_snapshots": {},
    }

    def mock_result(route) -> None:
        overview_fixture = route.request.url.endswith("/api/backtests/900/result")
        if not overview_fixture:
            state["result_requests"] += 1
        if not overview_fixture and state["result_requests"] <= 2:
            route.fulfill(
                status=503,
                json={"detail": "Temporary result read failure."},
            )
            return
        if not overview_fixture and state["history_successes_after_result"] == 0:
            state["retry_before_history_success"] = True
        route.fulfill(
            json={
                "run_id": (
                    "targeted-synthetic-provenance"
                    if overview_fixture
                    else "targeted-chart-accessibility"
                ),
                "manifest": {
                    "data_origins": ["unspecified"],
                    "provider_labels": ["synthetic"],
                },
                "result": {
                    "daily": [
                        {
                            "session": "2024-01-02",
                            "equity": 100000,
                            "cash": 100000,
                            "positions": {},
                        },
                        {
                            "session": "2024-01-03",
                            "equity": 101250,
                            "cash": 101250,
                            "positions": {},
                        },
                    ],
                    "final_ledger": {
                        "cash": 101250,
                        "positions": {},
                        "fills": [
                            {
                                "fill": {
                                    "session": "2024-01-03",
                                    "symbol": "QLTEST",
                                    "side": "buy",
                                    "requested_quantity": 2.0,
                                    "filled_quantity": 2.0,
                                    "unfilled_quantity": 0.0,
                                    "fill_price": 101.25,
                                },
                                "fee": 0.02,
                            }
                        ],
                        "corporate_actions": [],
                    },
                },
                "performance": {
                    "strategy": {},
                    "benchmark": {},
                    "benchmark_equity": [
                        {"session": "2023-12-29", "equity": 99500},
                        {"session": "2024-01-02", "equity": 100500},
                        {"session": "2024-01-03", "equity": 100500},
                    ],
                    "benchmark_relative_return": None,
                    "tracking_error": None,
                    "information_ratio": None,
                },
            }
        )

    def mock_backtests(route) -> None:
        path = route.request.url.split("?", 1)[0]
        snapshots = state["submitted_snapshots"]
        if route.request.method == "GET" and path.endswith("/export"):
            state["export_requests"] += 1
            route.fulfill(
                json={
                    "run_id": "targeted-chart-accessibility",
                    "result": {
                        "daily": [
                            {"session": "2024-01-02", "equity": 100000},
                            {"session": "2024-01-03", "equity": 101250},
                        ]
                    },
                }
            )
            return
        if route.request.method == "POST" and path.endswith("/api/backtests"):
            payload = route.request.post_data_json
            if payload["strategy_id"] != strategy["id"]:
                raise AssertionError("The submitted backtest did not use the chosen strategy")
            job_id = 4 + len(snapshots)
            snapshots[job_id] = {
                "strategy_id": strategy["id"],
                "strategy_version": strategy["version"],
                "strategy_config": dict(strategy["config"]),
                "payload": payload,
            }
            route.fulfill(status=202, json={"id": job_id, "status": "queued"})
            return
        if route.request.url.split("?", 1)[0].endswith("/api/backtests/compare"):
            route.fulfill(status=503, json={"detail": "temporary comparison failure"})
            return
        if "status=completed" in route.request.url:
            route.fulfill(
                json=[
                    {
                        "id": 900,
                        "status": "completed",
                        "phase": "completed",
                        "completed_sessions": 2,
                        "total_sessions": 2,
                        "created_at": "2026-01-01T00:00:00Z",
                        "started_at": "2026-01-01T00:00:01Z",
                        "finished_at": "2026-01-01T00:00:02Z",
                        "error": None,
                        "artifact_id": "targeted-synthetic-provenance",
                        "strategy_id": strategy["id"],
                        "strategy_version": strategy["version"],
                    }
                ]
            )
            return
        if route.request.method == "GET" and state["result_requests"] in (1, 2):
            if (
                state["result_requests"] == 1
                and state["history_failures_after_result"] == 0
            ):
                state["history_failures_after_result"] += 1
                route.fulfill(
                    status=503,
                    json={"detail": "Temporary history refresh failure."},
                )
                return
            state["history_successes_after_result"] += 1
        if state["delay_next_history"]:
            state["delay_next_history"] = False
            time.sleep(2.2)
        rows = [
                {
                    "id": 1,
                    "status": state["status"],
                    "phase": state["phase"],
                    "completed_sessions": state["completed_sessions"],
                    "total_sessions": state["total_sessions"],
                    "created_at": "2026-01-01T00:00:00Z",
                    "started_at": None,
                    "finished_at": None,
                    "error": None,
                    "artifact_id": None,
                    "strategy_id": 1,
                    "strategy_version": 1,
                },
                {
                    "id": 2,
                    "status": "completed",
                    "phase": "completed",
                    "completed_sessions": 0,
                    "total_sessions": None,
                    "created_at": "2026-01-01T00:00:00Z",
                    "started_at": "2026-01-01T00:00:01Z",
                    "finished_at": "2026-01-01T00:00:02Z",
                    "error": None,
                    "artifact_id": "a" * 64,
                    "strategy_id": 2,
                    "strategy_version": 1,
                },
                {
                    "id": 3,
                    "status": "completed",
                    "phase": "completed",
                    "completed_sessions": 0,
                    "total_sessions": None,
                    "created_at": "2026-01-01T00:00:00Z",
                    "started_at": "2026-01-01T00:00:01Z",
                    "finished_at": "2026-01-01T00:00:02Z",
                    "error": None,
                    "artifact_id": "b" * 64,
                    "strategy_id": 3,
                    "strategy_version": 1,
                },
            ]
        rows.extend(
            {
                "id": job_id,
                "status": "queued",
                "phase": "queued",
                "completed_sessions": 0,
                "total_sessions": None,
                "created_at": "2026-01-01T00:00:03Z",
                "started_at": None,
                "finished_at": None,
                "error": None,
                "artifact_id": None,
                "strategy_id": snapshot["strategy_id"],
                "strategy_version": snapshot["strategy_version"],
            }
            for job_id, snapshot in snapshots.items()
        )
        if state["keep_polling_after_completion"]:
            rows.append(
                {
                    "id": 999,
                    "status": "running",
                    "phase": "simulating",
                    "completed_sessions": 3,
                    "total_sessions": 10,
                    "created_at": "2026-01-01T00:00:04Z",
                    "started_at": "2026-01-01T00:00:05Z",
                    "finished_at": None,
                    "error": None,
                    "artifact_id": None,
                    "strategy_id": strategy["id"],
                    "strategy_version": strategy["version"],
                }
            )
        route.fulfill(json=rows)

    page.route("**/api/backtests**", mock_backtests)
    page.route("**/api/backtests/*/result", mock_result)
    page.route("**/api/models", lambda route: route.fulfill(json=[]))

    def mock_strategies(route) -> None:
        if route.request.method == "GET":
            route.fulfill(json=[strategy])
            return
        if route.request.method == "PATCH" and route.request.url.endswith(
            f"/api/strategies/{strategy['id']}"
        ):
            payload = route.request.post_data_json
            strategy.update(payload)
            strategy["version"] += 1
            route.fulfill(json=strategy)
            return
        raise AssertionError(f"Unexpected targeted strategy request: {route.request.method}")

    page.route("**/api/strategies**", mock_strategies)
    return state


def mock_portfolio_result(page) -> dict[str, object]:
    artifact = {
        "run_id": "targeted-portfolio-diagnostics",
        "manifest": {
            "code_revision": "a" * 40,
            "shared_core_version": "0.1.0",
            "input_bars_sha256": "b" * 64,
            "provider_labels": ["synthetic"],
            "license_labels": ["generated"],
            "parameters": {
                "allocation_method": "mean_variance",
                "max_weight": 0.2,
                "min_cash_weight": 0.1,
                "max_sector_exposure": 0.35,
            },
            "events": [
                {
                    "signal_session": "2025-01-08",
                    "execution_session": "2025-01-09",
                    "signals": [],
                    "weights": {"SPY": 0.2},
                    "cash_weight": 0.8,
                },
                {
                    "signal_session": "2025-01-15",
                    "execution_session": "2025-01-16",
                    "signals": [],
                    "actual_weights": {"SPY": 0.25},
                    "actual_cash_weight": 0.75,
                    "weights": {"QQQ": 0.4},
                    "cash_weight": 0.6,
                    "optimizer_diagnostics": {
                        "expected_return_5d": 0.025,
                        "expected_risk_5d": 0.04,
                        "turnover_fraction": 0.55,
                        "estimated_cost_fraction": 0.001,
                        "actual_sector_exposure": {"Technology": 0.25},
                        "target_sector_exposure": {"Healthcare": 0.4},
                    },
                },
            ],
        },
        "result": {
            "daily": [
                {
                    "session": "2025-01-16",
                    "equity": 10250,
                    "cash": 6150,
                    "positions": {"QQQ": 10},
                }
            ],
            "final_ledger": {
                "cash": 6150,
                "positions": {"QQQ": 10},
                "fills": [],
                "corporate_actions": [],
            },
        },
        "performance": {
            "strategy": {},
            "benchmark": {},
            "benchmark_equity": [],
            "benchmark_relative_return": None,
            "tracking_error": None,
            "information_ratio": None,
        },
    }
    job = {
        "id": 906,
        "status": "completed",
        "phase": "completed",
        "completed_sessions": 0,
        "total_sessions": None,
        "created_at": "2025-01-16T22:00:00Z",
        "started_at": "2025-01-16T22:00:01Z",
        "finished_at": "2025-01-16T22:00:02Z",
        "error": None,
        "artifact_id": "c" * 64,
        "strategy_id": 7,
        "strategy_version": 1,
    }

    def backtests(route) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        if request.method != "GET":
            route.continue_()
        elif parsed.path == "/api/backtests/906/result":
            route.fulfill(json=artifact)
        elif parsed.path == "/api/backtests":
            status = parse_qs(parsed.query).get("status", [None])[0]
            if status == "failed":
                route.fulfill(json=[])
            elif status == "completed":
                route.fulfill(json=[job])
            else:
                route.continue_()
        else:
            route.continue_()

    page.route("**/api/backtests**", backtests)
    return artifact


def check_portfolio_diagnostics(page) -> None:
    section = page.locator("#portfolio")
    rows = section.locator('[aria-label="Historical allocation history"] tbody tr')
    rows.first.wait_for(state="visible", timeout=10000)
    if rows.count() != 2:
        raise AssertionError("Portfolio did not show both current and legacy artifact events")
    latest = rows.nth(0).locator("td").all_inner_texts()
    expected = [
        "2025-01-15",
        "2025-01-16",
        "QQQ: 0.00% · SPY: 25.00%",
        "75.00%",
        "QQQ: 40.00% · SPY: 0.00%",
        "60.00%",
        "2.50%",
        "4.00%",
        "55.00%",
        "0.10%",
        "Technology: 25.00%",
        "Healthcare: 40.00%",
    ]
    if latest != expected:
        raise AssertionError(f"Portfolio diagnostics differ from the artifact response: {latest}")
    legacy = rows.nth(1).locator("td").all_inner_texts()
    if legacy[2:4] != ["Unavailable", "Unavailable"] or legacy[6:] != [
        "Unavailable",
        "Unavailable",
        "Unavailable",
        "Unavailable",
        "Unavailable",
        "Unavailable",
    ]:
        raise AssertionError("Legacy portfolio fields were not shown as unavailable")
    for constraint in ("max_weight: 0.2", "min_cash_weight: 0.1", "max_sector_exposure: 0.35"):
        section.get_by_text(constraint, exact=False).wait_for(timeout=10000)
    section.get_by_text(
        "These are not live holdings or current portfolio weights", exact=False
    ).wait_for(timeout=10000)


def assert_portfolio_artifact_provenance(
    artifact: dict[str, object], bars, strategy_config: dict[str, object]
) -> None:
    import hashlib
    import json

    from quantlab_core import input_bars_sha256

    manifest = artifact.get("manifest", {})
    parameters = manifest.get("parameters", {})
    assert_portfolio_forecasts_finite(manifest.get("events", []))
    expected_config_sha256 = hashlib.sha256(
        json.dumps(
            strategy_config, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    if (
        manifest.get("input_bars_sha256") != input_bars_sha256(bars)
        or parameters.get("strategy_config_sha256") != expected_config_sha256
    ):
        raise AssertionError(
            "Persisted artifact does not match stored fixture bars and submitted strategy config."
        )


def assert_portfolio_forecasts_finite(events: list[dict[str, object]]) -> None:
    from math import isfinite

    if not events or any(
        not event.get("signals")
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            for value in (
                signal.get("expected_absolute_return_5d")
                for signal in event["signals"]
            )
        )
        for event in events
    ):
        raise AssertionError("Persisted Portfolio forecasts are missing or non-finite.")


def portfolio_artifact_input_bars(
    stored_bars, optimizer_symbols: set[str], events: list[dict[str, object]],
    feature_start, end, execution_end,
):
    from datetime import date

    from quantlab_core import ExpectedReturns, estimate_5d_covariance_with_inputs

    feature_bars = tuple(bar for bar in stored_bars if feature_start <= bar.session <= end)
    selected_bars = tuple(
        bar for bar in stored_bars if feature_start <= bar.session <= execution_end
    )
    optimizer_bars = tuple(
        bar for bar in stored_bars if bar.symbol in optimizer_symbols and bar.session <= end
    )
    covariance_input_bars = {}
    for event in events:
        if not event.get("optimizer_diagnostics"):
            continue
        expected = ExpectedReturns(
            date.fromisoformat(event["signal_session"]),
            {
                signal["symbol"]: signal["expected_absolute_return_5d"]
                for signal in event["signals"]
            },
        )
        _, used_bars = estimate_5d_covariance_with_inputs(optimizer_bars, expected)
        covariance_input_bars.update({(bar.symbol, bar.session): bar for bar in used_bars})
    return tuple(
        {
            (bar.symbol, bar.session): bar
            for bar in (*feature_bars, *selected_bars, *covariance_input_bars.values())
        }.values()
    )


def create_synthetic_portfolio_backtest(
    page, base_url: str, data_dir: Path
) -> tuple[int, dict[str, object]]:
    from datetime import date, timedelta
    from math import fsum, isclose, isfinite
    from urllib.parse import urlencode

    from colab_browser_smoke import checked_out_source_revision
    from quantlab_core import (
        ParquetMarketDataStore,
        next_xnys_session,
        previous_xnys_session,
        xnys_sessions,
    )

    data_start, data_end = date(2018, 1, 2), date(2025, 2, 28)
    start, end = date(2025, 1, 2), data_end
    demo_query = urlencode(
        {
            "symbol": "QLPORT",
            "start": data_start.isoformat(),
            "end": data_end.isoformat(),
        }
    )
    demo_response = page.request.post(
        f"{base_url}/api/market-data/demo?{demo_query}"
    )
    if demo_response.status != 200:
        raise AssertionError(f"Synthetic market-data API failed: HTTP {demo_response.status}.")
    strategy = demo_response.json()["strategy"]
    if demo_response.json().get("provider") != "synthetic":
        raise AssertionError("Portfolio fixture was not generated synthetic market data.")
    config = strategy["config"]
    config.update(
        {
            "threshold": -1,
            "allocation_method": "mean_variance",
            "risk_aversion": 1,
            "turnover_penalty": 0,
            "min_cash_weight": 0.1,
        }
    )
    strategy_response = page.request.patch(
        f"{base_url}/api/strategies/{strategy['id']}", data={"config": config}
    )
    if strategy_response.status != 200:
        raise AssertionError(
            f"Synthetic mean-variance strategy failed: HTTP {strategy_response.status}."
        )
    effective_config = strategy_response.json()["config"]
    effective_config.update(
        threshold=float(effective_config["threshold"]),
        max_weight=float(effective_config["max_weight"]),
        eligible_symbols_by_session={
            session: sorted(symbols)
            for session, symbols in effective_config["eligible_symbols_by_session"].items()
        },
        risk_aversion=float(effective_config["risk_aversion"]),
        turnover_penalty=float(effective_config["turnover_penalty"]),
        min_cash_weight=float(effective_config["min_cash_weight"]),
    )
    job_response = page.request.post(
        f"{base_url}/api/backtests",
        data={
            "strategy_id": strategy["id"],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "initial_cash": 100_000,
            "participation_rate": 0.01,
            "commission_bps": 0,
            "slippage_bps": 0,
        },
    )
    if job_response.status != 202:
        raise AssertionError(
            f"Synthetic Portfolio backtest failed to queue: HTTP {job_response.status}."
        )
    job_id = job_response.json()["id"]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        job = page.request.get(f"{base_url}/api/backtests/{job_id}").json()
        if job.get("status") == "completed":
            break
        if job.get("status") == "failed":
            raise AssertionError(f"Synthetic Portfolio backtest failed: {job.get('error')}")
        time.sleep(0.25)
    else:
        raise AssertionError("Synthetic Portfolio backtest did not complete within 120 seconds.")

    result = page.request.get(f"{base_url}/api/backtests/{job_id}/result")
    if result.status != 200:
        raise AssertionError(f"Persisted Portfolio result failed to load: HTTP {result.status}.")
    artifact = result.json()
    exported = page.request.get(f"{base_url}/api/backtests/{job_id}/export")
    manifest = artifact.get("manifest", {})
    events = artifact.get("manifest", {}).get("events", [])
    if not events:
        raise AssertionError("Synthetic Portfolio artifact contains no allocation events.")

    previous_session = previous_xnys_session(start)
    warmup_sessions = xnys_sessions(
        previous_session - timedelta(days=365),
        start - timedelta(days=1),
    )[-200:]
    feature_start = warmup_sessions[0]
    execution_end = max(date.fromisoformat(event["execution_session"]) for event in events)
    symbols = {
        symbol
        for members in effective_config["eligible_symbols_by_session"].values()
        for symbol in members
    } | {"SPY"}
    history_start = date(start.year - 7, 1, 1)
    with ParquetMarketDataStore(data_dir / "market-data" / "market.duckdb") as store:
        stored_bars = tuple(
            bar
            for symbol in sorted(symbols)
            for bar in store.get_daily(symbol, history_start, next_xnys_session(end))
        )
    artifact_bars = portfolio_artifact_input_bars(
        stored_bars, symbols - {"SPY"}, events, feature_start, end, execution_end
    )
    assert_portfolio_artifact_provenance(artifact, artifact_bars, effective_config)
    if (
        exported.status != 200
        or exported.json() != artifact
        or job.get("artifact_id") != artifact.get("run_id")
        or manifest.get("code_revision") != checked_out_source_revision()
        or not manifest.get("input_bars_sha256")
        or "synthetic" not in manifest.get("provider_labels", [])
        or manifest.get("corporate_actions_statuses") != ["verified"]
        or manifest.get("parameters", {}).get("allocation_method") != "mean_variance"
        or not any(event.get("actual_weights") for event in events)
        or not any(event.get("weights") for event in events)
        or not any(
            event.get("actual_weights")
            and event.get("weights")
            and event.get("optimizer_diagnostics")
            for event in events
        )
    ):
        raise AssertionError(
            "Persisted synthetic artifact failed run, provenance, allocation, or optimizer checks."
        )
    for event in events:
        if not event.get("optimizer_diagnostics"):
            continue
        weights = event["weights"]
        cash = event["cash_weight"]
        actual_weights = event["actual_weights"]
        actual_cash = event["actual_cash_weight"]
        diagnostics = event["optimizer_diagnostics"]
        if (
            event["execution_session"]
            != next_xnys_session(date.fromisoformat(event["signal_session"])).isoformat()
            or not all(isfinite(weight) and 0 <= weight <= 0.2 for weight in weights.values())
            or not isfinite(cash)
            or cash < 0.1
            or not isclose(fsum(weights.values()) + cash, 1, abs_tol=1e-6)
            or not all(isfinite(weight) and weight >= 0 for weight in actual_weights.values())
            or not isfinite(actual_cash)
            or actual_cash < 0
            or not isclose(fsum(actual_weights.values()) + actual_cash, 1, abs_tol=1e-6)
            or not all(
                isfinite(diagnostics[name])
                for name in (
                    "expected_return_5d",
                    "expected_risk_5d",
                    "turnover_fraction",
                    "estimated_cost_fraction",
                )
            )
        ):
            raise AssertionError(
                "Persisted optimizer targets or diagnostics violate fixture constraints."
            )
    return job_id, artifact


def check_persisted_portfolio_artifact(page, artifact: dict[str, object]) -> None:
    events = artifact["manifest"]["events"]
    event = next(
        row for row in reversed(events)
        if row.get("actual_weights") and row.get("weights") and row.get("optimizer_diagnostics")
    )
    diagnostics = event["optimizer_diagnostics"]

    def percent(value):
        return "Unavailable" if value is None else f"{value * 100:.2f}%"

    def allocation(weights, other):
        symbols = sorted(set(weights) | set(other))
        return " · ".join(f"{symbol}: {percent(weights.get(symbol, 0))}" for symbol in symbols)

    def exposure(value):
        if value is None:
            return "Unavailable"
        return " · ".join(
            f"{sector}: {percent(weight)}" for sector, weight in sorted(value.items())
        ) or "None"

    rows = page.locator("#portfolio [aria-label='Historical allocation history'] tbody tr")
    rows.first.wait_for(state="visible", timeout=30000)
    row = next(
        row for row in rows.all()
        if row.locator("td").nth(0).inner_text() == event["signal_session"]
    )
    displayed = row.locator("td").all_inner_texts()
    turnover = diagnostics.get("turnover_fraction")
    if turnover is None:
        turnover = sum(
            abs(event["weights"].get(symbol, 0) - event["actual_weights"].get(symbol, 0))
            for symbol in set(event["weights"]) | set(event["actual_weights"])
        )
    expected = [
        event["signal_session"],
        event["execution_session"],
        allocation(event["actual_weights"], event["weights"]),
        percent(event["actual_cash_weight"]),
        allocation(event["weights"], event["actual_weights"]),
        percent(event["cash_weight"]),
        percent(diagnostics.get("expected_return_5d")),
        percent(diagnostics.get("expected_risk_5d")),
        percent(turnover),
        percent(diagnostics.get("estimated_cost_fraction")),
        exposure(diagnostics.get("actual_sector_exposure")),
        exposure(diagnostics.get("target_sector_exposure")),
    ]
    if artifact.get("run_id") not in page.locator("#portfolio").inner_text():
        raise AssertionError("Portfolio did not display the persisted artifact run ID.")
    if displayed != expected:
        raise AssertionError(
            f"Portfolio values differ from the persisted API artifact: {displayed}"
        )


def check_persisted_paper_portfolio_snapshot(
    page, base_url: str, snapshot: dict[str, object]
) -> None:
    account_id = snapshot.get("account_id")
    session_id = snapshot.get("session_id")
    account_detail = snapshot.get("account_detail")
    target = snapshot.get("target")
    if (
        not isinstance(account_id, str)
        or not isinstance(session_id, str)
        or not isinstance(account_detail, dict)
        or not isinstance(target, dict)
    ):
        raise AssertionError("Portfolio paper snapshot is incomplete")
    account_path = f"/api/paper-trading/accounts/{account_id}"
    target_path = f"{account_path}/target"
    sessions_path = f"/api/paper-trading/sessions?account_id={account_id}"

    def assert_interrupted_session() -> dict[str, object]:
        response = page.request.get(f"{base_url}{sessions_path}")
        if response.status != 200:
            raise AssertionError(f"Supervised session read returned HTTP {response.status}")
        sessions = response.json()
        persisted = next((row for row in sessions if row["id"] == session_id), None)
        if (
            persisted is None
            or persisted["status"] != "interrupted"
            or persisted["connection_state"] != "disconnected"
            or persisted["process_id"] is not None
            or persisted["last_signal_status"] != target.get("status")
            or persisted["last_signal_session"] != target.get("signal_session")
            or any(row["status"] == "active" for row in sessions)
        ):
            raise AssertionError("API restart resumed an active supervised session")
        return persisted

    saved_account = page.request.get(f"{base_url}{account_path}")
    saved_target = page.request.get(f"{base_url}{target_path}")
    if (
        saved_account.status != 200
        or saved_account.json() != account_detail
        or saved_target.status != 200
        or saved_target.json() != target
    ):
        raise AssertionError("Portfolio account or target snapshot changed after API restart")
    persisted_session = assert_interrupted_session()

    def assert_interrupted_session_view() -> None:
        paper = page.locator("#paper-trading")
        account_select = paper.locator(".paper-toolbar label").filter(
            has_text="ACCOUNT"
        ).locator("select")
        account_select.locator(f'option[value="{account_id}"]').wait_for(
            state="attached", timeout=10000
        )
        if account_select.input_value() != account_id:
            account_select.select_option(account_id)
        card = paper.locator(".paper-state").filter(
            has_text=persisted_session["strategy_name"]
        )
        card.get_by_text("INTERRUPTED · DISCONNECTED", exact=True).wait_for(timeout=10000)
        card.get_by_text(
            f"Last signal · {target['status']} · {target['signal_session']}", exact=True
        ).wait_for(timeout=10000)
        if card.get_by_role("button", name="Generate signal", exact=True).count():
            raise AssertionError("Interrupted session exposed an active signal control")

    page.goto(f"{base_url}/#paper-trading", wait_until="domcontentloaded")
    page.reload(wait_until="domcontentloaded")
    assert_interrupted_session_view()
    page.reload(wait_until="domcontentloaded")
    assert_interrupted_session_view()
    assert_interrupted_session()

    page.goto(f"{base_url}/#portfolio", wait_until="domcontentloaded")
    portfolio = page.locator("#portfolio")
    portfolio.get_by_role("heading", name="Portfolio", exact=True).wait_for(timeout=10000)
    account_select = portfolio.locator("#portfolio-paper-account")
    account_select.locator(f'option[value="{account_id}"]').wait_for(
        state="attached", timeout=10000
    )
    page.wait_for_function(
        "() => !document.querySelector('#portfolio-paper-account')?.disabled",
        timeout=10000,
    )
    if account_select.input_value() != account_id:
        raise AssertionError(
            "Portfolio did not retain the selected account after API restart and reload"
        )
    account_button = portfolio.get_by_role("button", name="Refresh account", exact=True)
    page.wait_for_function(
        "() => { const button = document.querySelector("
        "'#portfolio .portfolio-current-toolbar button'); "
        "return button && !button.disabled; }",
        timeout=10000,
    )
    with page.expect_response(
        lambda response: response.request.method == "GET"
        and urlsplit(response.url).path == account_path
        and response.status == 200,
        timeout=10000,
    ) as loaded_account:
        with page.expect_response(
            lambda response: response.request.method == "GET"
            and urlsplit(response.url).path == target_path
            and response.status == 200,
            timeout=10000,
        ) as loaded_target:
            account_button.click()
    if (
        account_select.input_value() != account_id
        or loaded_account.value.json() != account_detail
        or loaded_target.value.json() != target
    ):
        raise AssertionError("Portfolio did not reload the persisted account and target")
    assert_portfolio_account_view(page, account_detail, target)


def restart_portfolio_api(
    page,
    base_url: str,
    process,
    env: dict[str, str],
    log_path: Path,
    job_id: int | None,
    artifact: dict[str, object] | None,
    *,
    paper_snapshot: dict[str, object] | None = None,
):
    if (job_id is None) != (artifact is None) or (job_id is None and paper_snapshot is None):
        raise ValueError("API restart requires a backtest artifact or a paper account snapshot")
    process.terminate()
    process.wait(timeout=10)
    port = urlsplit(base_url).port
    with log_path.open("ab") as log:
        server = open_server_socket(port)
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--fd", str(server.fileno())],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=(server.fileno(),),
            )
        finally:
            server.close()
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("QuantLab API exited during Portfolio restart.")
            try:
                with urlopen(f"{base_url}/api/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except (OSError, URLError):
                time.sleep(0.25)
        else:
            raise RuntimeError("QuantLab API did not recover after Portfolio restart.")

        if paper_snapshot is not None:
            check_persisted_paper_portfolio_snapshot(page, base_url, paper_snapshot)
        if job_id is not None and artifact is not None:
            job = page.request.get(f"{base_url}/api/backtests/{job_id}")
            result = page.request.get(f"{base_url}/api/backtests/{job_id}/result")
            exported = page.request.get(f"{base_url}/api/backtests/{job_id}/export")
            if (
                job.status != 200
                or job.json().get("status") != "completed"
                or job.json().get("artifact_id") != artifact.get("run_id")
                or result.status != 200
                or result.json() != artifact
                or exported.status != 200
                or exported.json() != artifact
            ):
                raise AssertionError("Portfolio job/result/export changed after API restart.")
            with page.expect_response(
                lambda response: response.request.method == "GET"
                and response.url.endswith(f"/api/backtests/{job_id}/result"),
                timeout=30000,
            ):
                page.reload(wait_until="domcontentloaded")
            check_persisted_portfolio_artifact(page, result.json())
            if result.json().get("run_id") != artifact.get("run_id"):
                raise AssertionError("Portfolio run ID did not persist after API restart.")
    except Exception:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        raise
    return process


def check_backtest_progress(page, state: dict[str, object]) -> None:
    section = page.get_by_role("region", name="Backtest jobs and results")
    page.get_by_role("region", name="Latest persisted backtest performance").get_by_text(
        "Synthetic / test input data; this run is not market-performance evidence.",
        exact=True,
    ).wait_for(timeout=10000)
    order_posts: list[str] = []
    page.on(
        "request",
        lambda request: order_posts.append(request.url)
        if request.method == "POST" and "/orders" in request.url
        else None,
    )
    status = page.get_by_role("status")
    job_status = page.locator(".bt-status")
    progress = page.get_by_role("progressbar", name="Simulation session progress")
    status.filter(has_text="Backtest queued; waiting to start.").wait_for(timeout=10000)
    if progress.count() != 0:
        raise AssertionError("Queued backtests must not show simulation progress")

    section.get_by_role("checkbox", name="Run #2").check()
    section.get_by_role("checkbox", name="Run #3").check()
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith(
            "/api/backtests/compare"
        )
        and response.request.method == "POST",
        timeout=10000,
    ) as compare_response:
        section.get_by_role("button", name="Compare runs").click()
    if compare_response.value.status != 503:
        raise AssertionError("The comparison failure was not injected")
    alert = section.get_by_role("alert")
    alert.get_by_text("temporary comparison failure", exact=False).wait_for(
        timeout=10000
    )
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/backtests")
        and response.request.method == "GET"
        and "status=completed" not in response.url
        and response.status == 200,
        timeout=10000,
    ):
        section.get_by_role("button", name="Refresh", exact=True).click()
    page.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    alert.get_by_text("temporary comparison failure", exact=False).wait_for(
        timeout=10000
    )

    state.update(status="running", phase="preparing")
    section.get_by_role("button", name="Refresh", exact=True).click()
    status.filter(has_text="Preparing market data and strategy inputs.").wait_for(timeout=10000)
    if progress.count() != 0:
        raise AssertionError("Backtest preparation must not claim measurable simulation progress")

    state.update(phase="simulating", completed_sessions=3, total_sessions=10)
    section.get_by_role("button", name="Refresh", exact=True).click()
    status.filter(has_text="Simulating 3 of 10 XNYS sessions.").wait_for(timeout=10000)
    if (
        progress.count() != 1
        or progress.get_attribute("value") != "3"
        or progress.get_attribute("max") != "10"
    ):
        raise AssertionError(
            "Simulation progress must report the persisted completed and total sessions"
        )

    state.update(phase="simulating", completed_sessions=None, total_sessions=None)
    section.get_by_role("button", name="Refresh", exact=True).click()
    status.filter(has_text="Simulation session progress is unavailable.").wait_for(
        timeout=10000
    )
    if progress.count() != 0:
        raise AssertionError("Unavailable simulation progress must not render a progress bar")

    state.update(phase="finalizing")
    section.get_by_role("button", name="Refresh", exact=True).click()
    status.filter(has_text="Finalizing results and saving the backtest.").wait_for(timeout=10000)
    if progress.count() != 0:
        raise AssertionError("Backtest finalization must not claim measurable simulation progress")

    page.wait_for_function(
        "window.__quantlabBacktestHistoryFetches.active === 0", timeout=10000
    )
    page.evaluate(
        "window.__quantlabBacktestHistoryFetches = { active: 0, maxActive: 0, total: 0 }"
    )
    state.update(
        status="completed",
        phase="completed",
        delay_next_history=True,
        keep_polling_after_completion=True,
    )
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/backtests")
        and response.request.method == "GET"
        and "status=completed" not in response.url,
        timeout=10000,
    ) as completed_history:
        page.wait_for_function(
            "window.__quantlabBacktestHistoryFetches.total > 0", timeout=10000
        )
        page.wait_for_function(
            "window.__quantlabBacktestHistoryFetches.active === 0", timeout=10000
        )
    if completed_history.value.status != 200:
        raise AssertionError("The delayed completed-job response was not successful")
    result_error = section.get_by_role("alert").filter(
        has_text="Temporary result read failure."
    )
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/backtests")
        and response.request.method == "GET"
        and response.status == 503,
        timeout=10000,
    ) as failed_history:
        result_error.wait_for(timeout=10000)
    if failed_history.value.status != 503 or state["result_requests"] != 1:
        raise AssertionError("A failed history refresh must not retry the result read")
    retry_button = section.get_by_role("button", name="Retry result", exact=True)
    page.evaluate("window.__quantlabHoldNextBacktestResult = true")
    with page.expect_response(
        lambda response: response.url.endswith("/api/backtests/1/result")
        and response.request.method == "GET"
        and response.status == 503,
        timeout=10000,
    ) as manual_retry:
        retry_button.click()
        page.wait_for_function(
            "window.__quantlabBacktestResultResponsePending", timeout=10000
        )
        status.filter(has_text="Loading saved backtest results…").wait_for(timeout=10000)
        if retry_button.count() != 0:
            page.evaluate("window.__quantlabReleaseBacktestResult()")
            raise AssertionError("Manual result retry stayed enabled while the request was pending")
        page.evaluate("window.__quantlabReleaseBacktestResult()")
    if manual_retry.value.status != 503 or state["result_requests"] != 2:
        raise AssertionError("Manual result retry did not issue exactly one request")
    result_error.wait_for(timeout=10000)
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/backtests")
        and response.request.method == "GET"
        and response.status == 200,
        timeout=10000,
    ) as recovered_history:
        with page.expect_response(
            lambda response: response.url.endswith("/api/backtests/1/result")
            and response.request.method == "GET"
            and response.status == 200,
            timeout=10000,
        ) as recovered_result:
            page.get_by_role("heading", name="Performance", exact=False).wait_for(
                timeout=10000
            )
    if (
        recovered_history.value.status != 200
        or recovered_result.value.status != 200
        or state["history_successes_after_result"] < 1
        or state["retry_before_history_success"]
        or state["result_requests"] != 3
    ):
        raise AssertionError(
            "A successful history poll must retry the failed result exactly once"
        )
    result_error.wait_for(state="hidden", timeout=10000)
    page.wait_for_function(
        "window.__quantlabBacktestHistoryFetches.active === 0", timeout=10000
    )
    history_fetches = page.evaluate("window.__quantlabBacktestHistoryFetches")
    if history_fetches["maxActive"] != 1 or history_fetches["total"] < 1:
        raise AssertionError(
            f"Backtest history polling overlapped a delayed request: {history_fetches}"
        )

    state["keep_polling_after_completion"] = False
    run_selector = section.get_by_label("SELECT RUN")
    result_request_baseline = state["result_requests"]
    submission_baseline = len(state["submitted_snapshots"])
    page.evaluate("window.__quantlabHoldNextBacktestResultUntilAbort = true")
    run_selector.select_option("2")
    job_status.locator("strong").filter(has_text="Run #2 · completed").wait_for(
        timeout=10000
    )
    loading_result = section.get_by_text(
        "Loading saved backtest results…", exact=True
    )
    loading_result.wait_for(timeout=10000)
    page.wait_for_function(
        "window.__quantlabBacktestResultResponsePending", timeout=10000
    )
    page.wait_for_function(
        "window.__quantlabBacktestResultAbortObserved === true", timeout=20000
    )
    timeout_error = section.get_by_role("alert").filter(
        has_text="Saved backtest results did not respond in time. Try again."
    )
    timeout_error.wait_for(timeout=10000)
    loading_result.wait_for(state="detached", timeout=10000)
    timeout_retry = timeout_error.get_by_role("button", name="Retry result", exact=True)
    timeout_retry.wait_for(state="visible", timeout=10000)
    if not timeout_retry.is_enabled():
        raise AssertionError("The result retry must be enabled after its timeout")
    if state["result_requests"] != result_request_baseline + 1:
        raise AssertionError("The held result request was not issued exactly once")

    with page.expect_response(
        lambda response: response.url.endswith("/api/backtests/2/result")
        and response.request.method == "GET"
        and response.status == 200,
        timeout=10000,
    ) as timeout_recovery:
        timeout_retry.click()
        page.get_by_role("heading", name="Performance", exact=False).wait_for(
            timeout=10000
        )
    if timeout_recovery.value.status != 200:
        raise AssertionError("Retry did not recover the saved completed result")
    export_link = section.get_by_role("link", name="Download JSON", exact=True)
    export_payload = page.evaluate(
        """async () => {
          const link = document.querySelector(".bt-export");
          const response = await fetch(link.href);
          return {status: response.status, artifact: await response.json()};
        }"""
    )
    if (
        export_payload["status"] != 200
        or export_payload["artifact"]["run_id"] != "targeted-chart-accessibility"
        or export_payload["artifact"]["result"]["daily"][-1]["equity"] != 101250
        or not export_link.is_visible()
        or state["export_requests"] != 1
        or order_posts
    ):
        raise AssertionError(
            "Recovered result export failed or the flow submitted a paper order"
        )
    if (
        state["result_requests"] != result_request_baseline + 2
        or len(state["submitted_snapshots"]) != submission_baseline
    ):
        raise AssertionError(
            "Timeout recovery issued another backtest submission or unexpected result request"
        )

    equity = page.locator(".bt-chart").filter(
        has=page.get_by_role("heading", name="Equity and SPY benchmark", exact=True)
    )
    equity.get_by_text("View Equity and SPY benchmark data", exact=True).click()
    equity_table = equity.get_by_role("table")
    equity_table.get_by_role("columnheader", name="Session").wait_for()
    equity_table.get_by_role("columnheader", name="Portfolio equity (USD)").wait_for()
    equity_table.get_by_role("columnheader", name="SPY benchmark equity (USD)").wait_for()
    equity_sessions = equity_table.locator("tbody tr th[scope='row']").all_inner_texts()
    if equity_sessions != ["2023-12-29", "2024-01-02", "2024-01-03"]:
        raise AssertionError(
            f"Equity data table sessions are not chronological: {equity_sessions}"
        )
    equity_row = equity_table.get_by_role("row").filter(has_text="2024-01-02")
    equity_values = equity_row.inner_text()
    if "$100000.00" not in equity_values or "$100500.00" not in equity_values:
        raise AssertionError("Equity data table does not expose the synthetic plotted values")
    equity_row_cells = equity_row.locator("th, td").all_inner_texts()
    equity_chart = equity.locator("svg.backtest-chart")
    equity_box = equity_chart.bounding_box()
    assert equity_box is not None
    equity_chart.hover(
        position={"x": equity_box["width"] / 2, "y": equity_box["height"] / 2}
    )
    equity_tooltip = equity_chart.locator(".chart-hover")
    equity_tooltip.wait_for(state="visible", timeout=10000)
    if equity_tooltip.locator("tspan").all_text_contents() != [
        equity_row_cells[0],
        f"Portfolio: {equity_row_cells[1]} · SPY: {equity_row_cells[2]}",
    ]:
        raise AssertionError("Equity chart hover does not match its accessible data row")

    drawdown = page.locator(".bt-chart").filter(
        has=page.get_by_role("heading", name="Drawdown", exact=True)
    )
    drawdown.get_by_text(
        "View Portfolio drawdown from previous peak data", exact=True
    ).click()
    drawdown_table = drawdown.get_by_role("table")
    drawdown_table.get_by_role("columnheader", name="Drawdown").wait_for()
    drawdown_row = drawdown_table.get_by_role("row").filter(has_text="2024-01-02")
    if "0.00%" not in drawdown_row.inner_text():
        raise AssertionError("Drawdown data table does not expose its synthetic plotted value")
    drawdown_row_cells = drawdown_row.locator("th, td").all_inner_texts()
    drawdown_chart = drawdown.locator("svg.backtest-chart")
    drawdown_box = drawdown_chart.bounding_box()
    assert drawdown_box is not None
    drawdown_chart.hover(
        position={"x": drawdown_box["width"] / 2, "y": drawdown_box["height"] / 2}
    )
    drawdown_tooltip = drawdown_chart.locator(".chart-hover")
    drawdown_tooltip.wait_for(state="visible", timeout=10000)
    if drawdown_tooltip.locator("tspan").all_text_contents() != [
        drawdown_row_cells[0],
        f"Drawdown: {drawdown_row_cells[1]}",
    ]:
        raise AssertionError("Drawdown chart hover does not match its accessible data row")

    fills = section.locator(".bt-chart").filter(
        has=page.get_by_role("heading", name="Order outcomes", exact=False)
    )
    fill_row = fills.get_by_role("row").filter(has_text="QLTEST")
    fills.get_by_role("region", name="Backtest order outcomes", exact=True).wait_for(
        timeout=30000
    )
    fill_cells = fill_row.locator("td").all_inner_texts()
    if fill_row.count() != 1 or fill_cells != [
        "2024-01-03",
        "QLTEST",
        "buy",
        "2.0000",
        "2.0000",
        "0.0000",
        "101.25",
        "0.02",
    ]:
        raise AssertionError("Order outcomes do not render their persisted synthetic trade")

    strategy_id = str(state["strategy"]["id"])
    page.locator("#bt-strategy").select_option(strategy_id)
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/backtests")
        and response.request.method == "POST",
        timeout=10000,
    ) as first_submit:
        page.get_by_role("button", name="Run backtest").click()
    if first_submit.value.status != 202:
        raise AssertionError("The original-version synthetic backtest was not queued")
    first_job_id = first_submit.value.json()["id"]
    job_status.locator("strong").filter(has_text=f"Run #{first_job_id} · queued").wait_for(
        timeout=10000
    )
    job_status.get_by_text("Strategy 77 · version 1", exact=True).wait_for(timeout=10000)

    page.get_by_role("navigation", name="Main navigation").get_by_role(
        "link", name="Strategies"
    ).click()
    page.get_by_role("button", name="Edit Targeted snapshot strategy").click()
    edited_config = {
        **state["strategy"]["config"],
        "threshold": 0.1,
        "max_weight": 0.3,
    }
    page.locator("#strategy-config").fill(json.dumps(edited_config, indent=2))
    with page.expect_response(
        lambda response: response.url.endswith("/api/strategies/77")
        and response.request.method == "PATCH",
        timeout=10000,
    ) as strategy_update:
        page.get_by_role("button", name="Save changes").click()
    if strategy_update.value.status != 200 or strategy_update.value.json()["version"] != 2:
        raise AssertionError("The strategy edit did not create version 2")
    page.get_by_text("v2 · #77", exact=True).wait_for(timeout=10000)

    page.get_by_role("navigation", name="Main navigation").get_by_role(
        "link", name="Backtesting"
    ).click()
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/api/backtests")
        and response.request.method == "POST",
        timeout=10000,
    ) as second_submit:
        page.get_by_role("button", name="Run backtest").click()
    if second_submit.value.status != 202:
        raise AssertionError("The edited-version synthetic backtest was not queued")
    second_job_id = second_submit.value.json()["id"]
    job_status.locator("strong").filter(has_text=f"Run #{second_job_id} · queued").wait_for(
        timeout=10000
    )
    job_status.get_by_text("Strategy 77 · version 2", exact=True).wait_for(timeout=10000)

    snapshots = state["submitted_snapshots"]
    if (
        snapshots[first_job_id]["strategy_version"] != 1
        or snapshots[first_job_id]["strategy_config"] != {
            "eligibility_source": "synthetic-targeted",
            "eligible_symbols_by_session": {"2024-01-02": ["QLTEST"]},
            "threshold": 0.0,
            "max_weight": 0.2,
        }
        or snapshots[second_job_id]["strategy_version"] != 2
        or snapshots[second_job_id]["strategy_config"] != edited_config
    ):
        raise AssertionError("Backtest submissions did not retain their strategy-version snapshots")
    run_selector = page.get_by_label("SELECT RUN")
    run_selector.select_option(str(first_job_id))
    job_status.get_by_text("Strategy 77 · version 1", exact=True).wait_for(timeout=10000)
    run_selector.select_option(str(second_job_id))
    job_status.get_by_text("Strategy 77 · version 2", exact=True).wait_for(timeout=10000)


def check_research_models(
    page, base_url: str, process, env: dict[str, str], log_path: Path, signal_date: str,
    comparison_directory: Path | None = None,
    synthetic_search_report: Path | None = None,
    synthetic_model_smoke_archive: Path | None = None,
):
    from datetime import date, timedelta
    from math import isclose, isfinite

    from colab_browser_smoke import checked_out_source_revision, synthetic_model_bundle
    from quantlab_core import (
        ParquetMarketDataStore,
        infer_five_session_returns,
        load_model_bundle,
        xnys_sessions,
    )

    section = page.locator("#research-models")
    with tempfile.TemporaryDirectory(prefix="quantlab-targeted-model-") as temporary:
        bundle_path = Path(temporary) / "synthetic.qmodel"
        comparison_manifest = None
        comparison_report = None
        training_result_bytes = None
        imported_training_result_payload = None
        synthetic_search_payload = None
        synthetic_search_path = None
        imported_search_payload = None
        synthetic_source_experiment_id = None
        source_revision = checked_out_source_revision()

        def assert_hyperparameter_search_eligibility(
            synthetic_artifact_id=None, expected_source_experiment_id=None
        ):
            provider_search = section.get_by_role(
                "region", name="Provider-backed hyperparameter search import"
            )
            synthetic_search = section.get_by_role(
                "region", name="Synthetic hyperparameter search import"
            )
            results_response = page.request.get(f"{base_url}/api/training-results")
            if results_response.status != 200:
                raise AssertionError(
                    "Could not verify Research / Models training-result eligibility"
                )
            training_results = results_response.json()
            if not isinstance(training_results, list):
                raise AssertionError("Research / Models training results are invalid")
            if any(
                result.get("data_provider") in {"tiingo", "alpaca"}
                for result in training_results
            ):
                raise AssertionError(
                    "Synthetic T061 data unexpectedly includes a provider-backed training result"
                )
            synthetic_results = [
                result
                for result in training_results
                if result.get("data_provider") == "synthetic"
            ]
            expected_synthetic_results = (
                [] if synthetic_artifact_id is None else [synthetic_artifact_id]
            )
            synthetic_artifact_ids = [
                result.get("artifact_id") for result in synthetic_results
            ]
            if synthetic_artifact_ids != expected_synthetic_results:
                raise AssertionError(
                    "Synthetic HPO must be scoped to the registered T061 training result"
                )
            if imported_training_result_payload is not None and synthetic_results != [
                imported_training_result_payload
            ]:
                raise AssertionError("Imported synthetic training result changed after persistence")

            source_runs = provider_search.locator("#search-source-experiment option")
            if (
                source_runs.count() != 1
                or source_runs.first.inner_text()
                != "Choose a provider-backed completed run"
            ):
                raise AssertionError(
                    "Provider-backed HPO became available without a provider training result"
                )
            if not provider_search.locator("#hyperparameter-search-report").is_disabled():
                raise AssertionError(
                    "HPO report input is enabled without a provider-backed training result"
                )

            synthetic_source = synthetic_search.locator("#synthetic-search-source-experiment")
            synthetic_source_options = synthetic_source.locator("option")
            synthetic_report = synthetic_search.locator(
                "#synthetic-hyperparameter-search-report"
            )
            if synthetic_artifact_id is None:
                if (
                    synthetic_source_options.count() != 1
                    or synthetic_source_options.first.inner_text()
                    != "Choose a generated synthetic completed run"
                    or not synthetic_report.is_disabled()
                ):
                    raise AssertionError(
                        "Synthetic HPO must remain unavailable before the synthetic result import"
                    )
                return

            synthetic_source_options.nth(1).wait_for(
                state="attached", timeout=30000
            )
            experiments_response = page.request.get(f"{base_url}/api/experiments")
            if experiments_response.status != 200:
                raise AssertionError("Could not verify the synthetic HPO source experiment")
            source_experiments = [
                run for run in experiments_response.json()
                if run.get("status") == "completed"
                and run.get("data_status") == "synthetic_only_not_market_evidence"
                and run.get("artifact_id") == synthetic_artifact_id
            ]
            if not source_experiments or (
                expected_source_experiment_id is None and len(source_experiments) != 1
            ):
                raise AssertionError("The T061 synthetic result did not register one source run")
            source_runs = [
                run for run in source_experiments
                if run.get("training_job_sha256") and run.get("artifact_id")
            ]
            if synthetic_source_options.first.inner_text() != (
                "Choose a generated synthetic completed run"
            ):
                raise AssertionError("Synthetic HPO source placeholder changed unexpectedly")
            option_ids = [
                synthetic_source_options.nth(index).get_attribute("value")
                for index in range(1, synthetic_source_options.count())
            ]
            if option_ids != [str(run["id"]) for run in source_runs]:
                raise AssertionError("Synthetic HPO source options do not match registered runs")
            source_run = next(
                (
                    run for run in source_runs
                    if expected_source_experiment_id is None
                    or run.get("id") == expected_source_experiment_id
                ),
                None,
            )
            if source_run is None:
                raise AssertionError("The registered T061 training run is not an HPO source")
            source_index = option_ids.index(str(source_run["id"])) + 1
            source_option = synthetic_source_options.nth(source_index)
            source_id = source_option.get_attribute("value")
            if source_id != str(source_run["id"]):
                raise AssertionError(
                    "Synthetic HPO source is not the registered T061 result run"
                )
            if not synthetic_report.is_disabled():
                raise AssertionError(
                    "Synthetic HPO report input is enabled before source selection"
                )
            synthetic_source.select_option(source_id)
            if synthetic_report.is_disabled():
                raise AssertionError(
                    "Selecting the registered synthetic run did not enable HPO input"
                )
            synthetic_source.select_option("")
            if not synthetic_report.is_disabled():
                raise AssertionError(
                    "Synthetic HPO report input stayed enabled after clearing source"
                )
            return source_run

        if synthetic_search_report is not None:
            if comparison_directory is None:
                raise ValueError(
                    "synthetic HPO report import requires the matching training output directory"
                )
            if synthetic_search_report.is_symlink() or not synthetic_search_report.is_file():
                raise ValueError("synthetic HPO report must be a regular file")
            if synthetic_search_report.stat().st_size > 64 * 1024:
                raise ValueError("synthetic HPO report must be nonempty and at most 64 KiB")
            report_bytes = synthetic_search_report.read_bytes()
            if not report_bytes or len(report_bytes) > 64 * 1024:
                raise ValueError("synthetic HPO report must be nonempty and at most 64 KiB")
            try:
                synthetic_search_payload = json.loads(report_bytes)
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
                raise ValueError("synthetic HPO report must be valid JSON") from error
            if (
                not isinstance(synthetic_search_payload, dict)
                or synthetic_search_payload.get("format")
                != "quantlab-hyperparameter-search-synthetic-v2"
                or synthetic_search_payload.get("data_status")
                != "synthetic_only_not_market_evidence"
                or "license_review" in synthetic_search_payload
            ):
                raise ValueError("synthetic HPO report has invalid generated-only provenance")
            candidates_path = comparison_directory / "hyperparameter-candidates.json"
            if candidates_path.exists() or candidates_path.is_symlink():
                if candidates_path.is_symlink() or not candidates_path.is_file():
                    raise ValueError("synthetic HPO candidates must be a regular file")
                if candidates_path.stat().st_size > 16 * 1024:
                    raise ValueError("synthetic HPO candidates must be at most 16 KiB")
                candidates_bytes = candidates_path.read_bytes()
                try:
                    candidates = json.loads(candidates_bytes)
                except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
                    raise ValueError("synthetic HPO candidates must be valid JSON") from error
                job_path = comparison_directory / "training-job.json"
                if job_path.is_symlink() or not job_path.is_file():
                    raise ValueError("synthetic HPO training job must be a regular file")
                try:
                    from quantlab_core import (
                        load_training_job_bundle,
                        normalize_hyperparameter_candidates,
                    )

                    comparison_job = load_training_job_bundle(job_path.read_bytes())
                except (OSError, UnicodeDecodeError, ValueError) as error:
                    raise ValueError("synthetic HPO training job is invalid") from error
                normalized_candidates = [
                    settings
                    for _, settings in normalize_hyperparameter_candidates(
                        candidates, comparison_job["model"]["type"]
                    )
                ]
                trials = synthetic_search_payload.get("trials")
                if (
                    not isinstance(trials, list)
                    or any(not isinstance(trial, dict) for trial in trials)
                    or [trial.get("settings") for trial in trials] != normalized_candidates
                    or synthetic_search_payload.get("best_settings")
                    not in normalized_candidates
                ):
                    raise ValueError("synthetic HPO candidates do not match the report trials")
            synthetic_search_path = Path(temporary) / "synthetic-hyperparameter-search.json"
            synthetic_search_path.write_bytes(report_bytes)

        if synthetic_model_smoke_archive is not None:
            bundle, comparison_manifest, training_result_bytes = (
                load_synthetic_model_smoke_archive(
                    synthetic_model_smoke_archive, source_revision
                )
            )
        elif comparison_directory is None:
            bundle = synthetic_model_bundle(source_revision)
        else:
            includes_search_report = (
                synthetic_search_report is not None
                and synthetic_search_report.absolute()
                == (comparison_directory / "hyperparameter-search.json").absolute()
            )
            bundle, comparison_manifest, training_result_bytes, comparison_report = (
                load_synthetic_model_comparison(
                    comparison_directory,
                    source_revision,
                    allow_hyperparameter_search=includes_search_report,
                )
            )
        bundle_path.write_bytes(bundle)
        imported = section.get_by_role("region", name="Model bundle import")
        smoke_import_payload = None
        if synthetic_model_smoke_archive is not None:
            # One ZIP registers the training result together with the model.
            assert_hyperparameter_search_eligibility()
            with page.expect_response(
                lambda response: response.url.endswith("/api/models/import-synthetic-smoke")
                and response.request.method == "POST"
            ) as imported_smoke:
                section.locator("#synthetic-model-smoke-archive").set_input_files(
                    str(synthetic_model_smoke_archive)
                )
            if imported_smoke.value.status != 201:
                raise AssertionError(
                    "Synthetic model smoke ZIP import failed: "
                    f"HTTP {imported_smoke.value.status}"
                )
            smoke_import_payload = imported_smoke.value.json()
            imported_model = smoke_import_payload.get("model", {})
            imported_training = smoke_import_payload.get("training_result", {})
            if (
                imported_model.get("artifact_id") != hashlib.sha256(bundle).hexdigest()
                or imported_model.get("rights_status")
                != "synthetic_only_not_market_evidence"
                or imported_training.get("artifact_id") != imported_model.get("artifact_id")
                or imported_training.get("data_provider") != "synthetic"
                or imported_training.get("dataset_manifest_sha256")
                != hashlib.sha256(comparison_manifest).hexdigest()
            ):
                raise AssertionError("Synthetic model smoke ZIP import provenance is invalid.")
        else:
            section.get_by_label("MODEL BUNDLE (.zip or .qmodel)").set_input_files(
                str(bundle_path)
            )
        imported.get_by_role("status").get_by_text(
            "Model bundle imported. Content integrity validated; provenance unverified.",
            exact=True,
        ).wait_for(timeout=30000)
        imported.get_by_text("Model metadata", exact=True).wait_for(timeout=30000)
        artifact_id = imported.locator("code").first.inner_text()
        if artifact_id != hashlib.sha256(bundle).hexdigest():
            raise AssertionError("Synthetic model import returned an invalid ID.")
        imported.get_by_text(f"Artifact ID: {artifact_id}", exact=True).wait_for(
            timeout=30000
        )
        with page.expect_response(
            lambda response: response.url.endswith(
                f"/api/models/{artifact_id}/register"
            )
            and response.request.method == "POST"
        ) as registered:
            imported.get_by_role("button", name="Register this artifact").click()
        if registered.value.status != 201:
            raise AssertionError(
                f"Synthetic model registration failed: HTTP {registered.value.status}"
            )
        registry = section.get_by_role("region", name="Registered models").filter(
            has_text=artifact_id
        )
        registry.get_by_role("button", name="Activate explicitly").click()
        section.get_by_role("region", name="Active models").filter(has_text=artifact_id).wait_for()
        if smoke_import_payload is None:
            assert_hyperparameter_search_eligibility()
        else:
            imported_training_result_payload = smoke_import_payload["training_result"]
            assert_hyperparameter_search_eligibility(artifact_id)
        inference = section.get_by_role("region", name="Local model inference")
        inference.get_by_label("REGISTERED MODEL").select_option(artifact_id)
        inference.get_by_label("SIGNAL SESSION (XNYS)").fill(signal_date)
        inference.get_by_label("ELIGIBLE SYMBOLS (comma or space separated)").fill("QLTARGET")
        inference.get_by_label("ELIGIBILITY SOURCE").fill("synthetic browser fixture")
        signal_session = date.fromisoformat(signal_date)
        history_sessions = xnys_sessions(signal_session - timedelta(days=365), signal_session)
        with ParquetMarketDataStore(
            Path(env["QUANTLAB_DATA_DIR"]) / "market-data" / "market.duckdb"
        ) as store:
            bars = store.get_daily("QLTARGET", history_sessions[-200], signal_session)
            bars += store.get_daily("SPY", history_sessions[-200], signal_session)
        model, _ = load_model_bundle(bundle)
        expected = infer_five_session_returns(
            model, bars, signal_session, ["QLTARGET"], "SPY"
        )["expected_absolute_return_5d"][0]

        def run_forecast():
            with page.expect_response(
                lambda response: response.url.endswith(
                    f"/api/models/{artifact_id}/predict"
                ) and response.request.method == "POST"
            ) as prediction_response:
                inference.get_by_role("button", name="Run local forecast").click()
            if prediction_response.value.status != 200:
                raise AssertionError(
                    f"Synthetic inference failed: HTTP {prediction_response.value.status}"
                )
            payload = prediction_response.value.json()
            if (
                payload.get("forecast_only") is not True
                or payload.get("orders_created") is not False
                or payload.get("provenance_verified") is not False
                or payload.get("data_freshness_verified") is not False
                or payload.get("eligibility_source_verified") is not False
                or "targets" in payload
                or "weights" in payload
                or len(payload.get("predictions", [])) != 1
                or payload["predictions"][0].get("symbol") != "QLTARGET"
            ):
                raise AssertionError("Forecast response violated the forecast-only contract")
            value = payload["predictions"][0].get("expected_absolute_return_5d")
            if not isinstance(value, (int, float)) or not isfinite(value):
                raise AssertionError("Synthetic forecast did not return a finite prediction")
            if not isclose(value, expected, rel_tol=1e-12, abs_tol=1e-12):
                raise AssertionError("API forecast differs from quantlab_core inference")
            inference.get_by_role("status").filter(has_text="Forecast ready ·").wait_for(
                timeout=30000
            )
            status_text = inference.get_by_role("status").inner_text()
            if not status_text.startswith("Forecast ready ·"):
                raise AssertionError("Synthetic forecast omitted the live status announcement")
            details = inference.locator(".bt-status")
            details.get_by_text(
                "Forecast only · provenance, eligibility, and freshness unverified",
                exact=True,
            ).wait_for(timeout=30000)
            details.get_by_text("no orders created", exact=False).wait_for()
            if details.get_by_role("row").nth(1).inner_text().split()[0] != "QLTARGET":
                raise AssertionError("Synthetic forecast did not return the eligible symbol")
            return value

        def assert_no_orders_or_targets():
            accounts = page.request.get(f"{base_url}/api/paper-trading/accounts")
            if accounts.status != 200 or accounts.json() != []:
                raise AssertionError("Synthetic model inference created a paper account or target")
            with sqlite3.connect(Path(env["QUANTLAB_DATA_DIR"]) / "quantlab.db") as database:
                counts = tuple(
                    database.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in (
                        "simulated_accounts",
                        "broker_order_intents",
                        "supervised_paper_target_snapshots",
                    )
                )
            if counts != (0, 0, 0):
                raise AssertionError(
                    "Synthetic model inference persisted paper accounts, orders, or targets"
                )

        first_prediction = run_forecast()
        assert_no_orders_or_targets()
        inference.get_by_label("ELIGIBILITY SOURCE").fill("changed synthetic browser fixture")
        inference.locator(".bt-status").wait_for(state="detached", timeout=30000)
        if (
            inference.get_by_role("status").count() != 1
            or inference.get_by_role("status").inner_text().strip()
            or inference.get_by_role("row").count()
        ):
            raise AssertionError("Editing inference input left a stale forecast visible")
        inference.get_by_label("ELIGIBILITY SOURCE").fill("synthetic browser fixture")

        comparison_artifact_id = None
        training_result_artifact_id = None
        if comparison_manifest is not None and training_result_bytes is not None:
            manifest_sha256 = hashlib.sha256(comparison_manifest).hexdigest()
            manifest_payload = json.loads(comparison_manifest)
            expected_availability = _expected_synthetic_availability(manifest_payload)
            manifest_files = manifest_payload.get("files")
            manifest_path = Path(temporary) / "dataset-manifest.json"
            training_result_path = Path(temporary) / "training-result.json"
            manifest_path.write_bytes(comparison_manifest)
            training_result_path.write_bytes(training_result_bytes)
            if comparison_report is not None:
                report_path = Path(temporary) / "model-comparison.json"
                report_path.write_bytes(comparison_report)

            if smoke_import_payload is not None:
                training_result_payload = smoke_import_payload["training_result"]
            else:
                training_manifest_section = section.get_by_role(
                    "region", name="Training manifest registration"
                )
                with page.expect_response(
                    lambda response: response.url.endswith(
                        "/api/training-dataset-manifests"
                    )
                    and response.request.method == "POST"
                ) as registered_manifest:
                    training_manifest_section.locator(
                        "#training-result-manifest"
                    ).set_input_files(str(manifest_path))
                    training_manifest_section.get_by_role(
                        "button", name="Register matching manifest"
                    ).click()
                if (
                    registered_manifest.value.status != 201
                    or registered_manifest.value.json().get("sha256") != manifest_sha256
                ):
                    raise AssertionError("Synthetic training manifest registration failed.")
                training_manifest_section.get_by_text(
                    "Manifest registered · unverified · SHA-256", exact=False
                ).filter(has_text=manifest_sha256).wait_for(timeout=30000)

                training_result_section = section.get_by_role(
                    "region", name="Training result import"
                )
                with page.expect_response(
                    lambda response: response.url.endswith("/api/training-results/import")
                    and response.request.method == "POST"
                ) as imported_training_result:
                    training_result_section.locator("#training-result").set_input_files(
                        str(training_result_path)
                    )
                if imported_training_result.value.status != 201:
                    raise AssertionError(
                        "Synthetic training result import failed: "
                        f"HTTP {imported_training_result.value.status}"
                    )
                training_result_payload = imported_training_result.value.json()
            imported_training_result_payload = training_result_payload
            training_result_artifact_id = training_result_payload.get("artifact_id")
            _validate_synthetic_output_availability(
                training_result_payload,
                expected_availability,
                "imported synthetic training result",
            )
            if (
                training_result_payload.get("verification_status") != "unverified"
                or training_result_payload.get("data_provider") != "synthetic"
                or training_result_artifact_id != artifact_id
                or training_result_payload.get("dataset_manifest_sha256")
                != manifest_sha256
                or training_result_payload.get("input_files_sha256") != manifest_files
            ):
                raise AssertionError(
                    "Imported synthetic training result linkage is invalid."
                )
            synthetic_source_run = assert_hyperparameter_search_eligibility(
                training_result_artifact_id
            )
            synthetic_source_experiment_id = synthetic_source_run["id"]

            def assert_training_result_visible():
                result_entry = section.get_by_role(
                    "region", name="Training result import"
                ).filter(has_text=training_result_artifact_id)
                result_entry.get_by_text(
                    "Experiment · unverified", exact=True
                ).wait_for(timeout=30000)
                result_entry.get_by_text(training_result_artifact_id, exact=True).wait_for(
                    timeout=30000
                )
                result_entry.get_by_text(
                    f"Dataset manifest: {manifest_sha256}", exact=True
                ).wait_for(timeout=30000)
                result_entry.get_by_text(
                    "source provenance unverified", exact=False
                ).wait_for(timeout=30000)

            assert_training_result_visible()

            if synthetic_search_payload is not None:
                expected_search_provenance = {
                    "job_id": training_result_payload["job_id"],
                    "training_job_sha256": synthetic_source_run["training_job_sha256"],
                    "dataset_manifest_sha256": manifest_sha256,
                    "input_files_sha256": manifest_files,
                    "seed": training_result_payload["seed"],
                    "source_revision": synthetic_source_run["code_revision"],
                    "shared_core_version": synthetic_source_run["shared_core_version"],
                }
                if any(
                    synthetic_search_payload.get(key) != value
                    for key, value in expected_search_provenance.items()
                ):
                    raise AssertionError(
                        "Synthetic HPO report does not match the registered training result"
                    )

                provider_history = section.get_by_role("region", name="Experiment history")
                synthetic_history = section.get_by_role(
                    "region", name="Generated synthetic diagnostics"
                )
                provider_count = provider_history.locator("article.bt-status").count()
                synthetic_count = synthetic_history.locator("article.bt-status").count()
                search_source = section.locator("#synthetic-search-source-experiment")
                search_source.select_option(str(synthetic_source_run["id"]))
                with page.expect_response(
                    lambda response: response.url.endswith(
                        f"/api/experiments/{synthetic_source_run['id']}"
                        "/hyperparameter-search/import"
                    )
                    and response.request.method == "POST"
                ) as imported_search:
                    section.locator("#synthetic-hyperparameter-search-report").set_input_files(
                        str(synthetic_search_path)
                    )
                if imported_search.value.status != 201:
                    raise AssertionError(
                        "Synthetic HPO report import failed: "
                        f"HTTP {imported_search.value.status}"
                    )
                imported_search_payload = imported_search.value.json()
                if (
                    imported_search_payload.get("verification_status") != "unverified"
                    or imported_search_payload.get("data_status")
                    != "synthetic_only_not_market_evidence"
                    or imported_search_payload.get("training_job_sha256")
                    != synthetic_source_run["training_job_sha256"]
                    or imported_search_payload.get("code_revision")
                    != synthetic_source_run["code_revision"]
                    or imported_search_payload.get("selected_validation_mse")
                    != synthetic_search_payload.get("best_validation_mse")
                    or imported_search_payload.get("model_settings")
                    != synthetic_search_payload.get("best_settings")
                ):
                    raise AssertionError("Imported synthetic HPO result linkage is invalid")

                def assert_synthetic_search_visible():
                    page.wait_for_function(
                        "(count) => document.querySelectorAll("
                        "'#research-models [aria-label=\"Generated synthetic diagnostics\"] "
                        "article.bt-status').length === count",
                        arg=synthetic_count + 1,
                        timeout=30000,
                    )
                    search_card = synthetic_history.locator("article.bt-status").first
                    search_card.get_by_text(
                        "Generated synthetic diagnostic · not market evidence", exact=True
                    ).wait_for(timeout=30000)
                    if provider_history.locator("article.bt-status").count() != provider_count:
                        raise AssertionError(
                            "Synthetic HPO result appeared in provider-backed experiment history"
                        )
                    experiments_response = page.request.get(f"{base_url}/api/experiments")
                    if experiments_response.status != 200:
                        raise AssertionError("Could not verify persisted synthetic HPO status")
                    persisted_search = next(
                        (
                            run for run in experiments_response.json()
                            if run.get("id") == imported_search_payload.get("id")
                        ),
                        None,
                    )
                    if (
                        persisted_search is None
                        or persisted_search.get("data_status")
                        != "synthetic_only_not_market_evidence"
                    ):
                        raise AssertionError("Synthetic HPO label did not persist after refresh")

                assert_synthetic_search_visible()

            if comparison_report is not None:
                comparison_section = section.get_by_role(
                    "region", name="Model comparison reports"
                )
                with page.expect_response(
                    lambda response: response.url.endswith("/api/model-comparisons/import")
                    and response.request.method == "POST"
                ) as imported_comparison:
                    comparison_section.locator("#model-comparison-report").set_input_files(
                        str(report_path)
                    )
                if imported_comparison.value.status != 201:
                    raise AssertionError(
                        "Synthetic comparison import failed: "
                        f"HTTP {imported_comparison.value.status}"
                    )
                imported_payload = imported_comparison.value.json()
                imported_report = imported_payload.get("report", {})
                if isinstance(imported_report, dict):
                    _validate_synthetic_output_availability(
                        imported_report,
                        expected_availability,
                        "imported synthetic model comparison",
                    )
                if (
                    imported_report.get("format") != "quantlab-model-comparison-synthetic-v2"
                    or imported_report.get("data_status")
                    != "synthetic_only_not_market_evidence"
                    or "license_review" in imported_report
                    or imported_report.get("dataset_manifest_sha256") != manifest_sha256
                    or imported_report.get("input_files_sha256")
                    != json.loads(comparison_manifest).get("files")
                ):
                    raise AssertionError("Imported synthetic comparison provenance is invalid.")
                comparison_artifact_id = imported_payload.get("artifact_id")
                if not isinstance(comparison_artifact_id, str) or not re.fullmatch(
                    r"[0-9a-f]{64}", comparison_artifact_id
                ):
                    raise AssertionError("Imported synthetic comparison ID is invalid.")
                comparison_section.get_by_text(
                    "Generated synthetic report · diagnostics only · not market evidence",
                    exact=True,
                ).wait_for(timeout=30000)

        page.reload(wait_until="domcontentloaded")
        section = page.locator("#research-models")
        section.get_by_role("region", name="Registered models").filter(
            has_text=artifact_id
        ).wait_for(timeout=30000)
        section.get_by_role("region", name="Active models").filter(
            has_text=artifact_id
        ).wait_for(timeout=30000)
        if training_result_artifact_id is not None:
            assert_training_result_visible()
        assert_hyperparameter_search_eligibility(
            training_result_artifact_id, synthetic_source_experiment_id
        )
        if imported_search_payload is not None:
            assert_synthetic_search_visible()
        if comparison_artifact_id is not None:
            section.get_by_role("region", name="Model comparison reports").filter(
                has_text=comparison_artifact_id
            ).get_by_text(
                "Generated synthetic report · diagnostics only · not market evidence",
                exact=True,
            ).wait_for(timeout=30000)

    process.terminate()
    process.wait(timeout=10)
    port = urlsplit(base_url).port
    with log_path.open("ab") as log:
        server = open_server_socket(port)
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--fd", str(server.fileno())],
                cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                pass_fds=(server.fileno(),),
            )
        finally:
            server.close()
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("QuantLab API exited during Research / Models restart")
            try:
                with urlopen(f"{base_url}/api/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except (OSError, URLError):
                time.sleep(0.25)
        else:
            raise RuntimeError("QuantLab API did not recover after Research / Models restart")
        page.reload(wait_until="domcontentloaded")
        section = page.locator("#research-models")
        section.get_by_role("region", name="Registered models").filter(
            has_text=artifact_id
        ).wait_for(timeout=30000)
        section.get_by_role("region", name="Active models").filter(
            has_text=artifact_id
        ).wait_for(timeout=30000)
        if training_result_artifact_id is not None:
            assert_training_result_visible()
        assert_hyperparameter_search_eligibility(
            training_result_artifact_id, synthetic_source_experiment_id
        )
        if imported_search_payload is not None:
            assert_synthetic_search_visible()
        if comparison_artifact_id is not None:
            section.get_by_role("region", name="Model comparison reports").filter(
                has_text=comparison_artifact_id
            ).get_by_text(
                "Generated synthetic report · diagnostics only · not market evidence",
                exact=True,
            ).wait_for(timeout=30000)
        inference = section.get_by_role("region", name="Local model inference")
        inference.get_by_label("REGISTERED MODEL").select_option(artifact_id)
        inference.get_by_label("SIGNAL SESSION (XNYS)").fill(signal_date)
        inference.get_by_label("ELIGIBLE SYMBOLS (comma or space separated)").fill("QLTARGET")
        inference.get_by_label("ELIGIBILITY SOURCE").fill("synthetic browser fixture")
        restarted_prediction = run_forecast()
        if not isclose(restarted_prediction, first_prediction, rel_tol=0, abs_tol=0):
            raise AssertionError("Forecast changed after API restart")
        assert_no_orders_or_targets()
    except Exception:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        raise
    return process


def load_synthetic_model_smoke_archive(
    archive_path: Path, source_revision: str
) -> tuple[bytes, bytes, bytes]:
    from math import isfinite

    from quantlab_core import load_model_bundle
    from quantlab_core.model_bundle import MAX_MODEL_BUNDLE_BYTES
    from quantlab_core.training_run import _load_dataset_manifest

    if not FULL_GIT_SHA.fullmatch(source_revision):
        raise ValueError("synthetic model smoke requires a full lowercase source SHA")
    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError("synthetic model smoke archive must be a regular non-symlink file")
    if archive_path.stat().st_size > MAX_MODEL_BUNDLE_BYTES + 4 * 64 * 1024:
        raise ValueError("synthetic model smoke archive exceeds the size limit")

    expected_members = {
        "dataset-manifest.json",
        "model.qmodel",
        "smoke-result.json",
        "training-result.json",
    }
    member_limits = {
        "dataset-manifest.json": 64 * 1024,
        "model.qmodel": MAX_MODEL_BUNDLE_BYTES,
        "smoke-result.json": 64 * 1024,
        "training-result.json": 64 * 1024,
    }
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or set(names) != expected_members:
                raise ValueError("synthetic model smoke archive members are invalid")
            if any(
                info.flag_bits & 1
                or not 0 < info.file_size <= member_limits[info.filename]
                for info in infos
            ):
                raise ValueError("synthetic model smoke archive member size is invalid")
            files = {info.filename: archive.read(info) for info in infos}
    except (OSError, zipfile.BadZipFile, RuntimeError) as error:
        raise ValueError("synthetic model smoke archive is invalid") from error

    def read_json_object(data: bytes, label: str) -> dict:
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result

        def reject_constant(value):
            raise ValueError(f"invalid JSON constant: {value}")

        try:
            value = json.loads(
                data,
                object_pairs_hook=unique_object,
                parse_constant=reject_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as error:
            raise ValueError(f"{label} must be a valid JSON object") from error
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be a valid JSON object")
        return value

    receipt = read_json_object(files["smoke-result.json"], "smoke receipt")
    expected_receipt_fields = {
        "format",
        "source_sha",
        "model_type",
        "target",
        "synthetic_only",
        "performance_claim",
        "training_result_import",
        "synthetic_fixture_manifest_sha256",
        "training_result_sha256",
        "model_bundle_sha256",
    }
    if (
        set(receipt) != expected_receipt_fields
        or receipt.get("format") != "quantlab-synthetic-model-smoke-v1"
        or receipt.get("source_sha") != source_revision
        or receipt.get("model_type") != "ridge"
        or receipt.get("synthetic_only") is not True
        or receipt.get("performance_claim") is not False
        or receipt.get("training_result_import")
        != (
            "not attempted by exporter; synthetic import remains unverified; "
            "provider-backed import remains rights-gated"
        )
    ):
        raise ValueError("synthetic model smoke receipt provenance is invalid")

    bundle = files["model.qmodel"]
    result_bytes = files["training-result.json"]
    manifest_bytes = files["dataset-manifest.json"]
    bundle_sha = hashlib.sha256(bundle).hexdigest()
    result_sha = hashlib.sha256(result_bytes).hexdigest()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    if (
        receipt.get("model_bundle_sha256") != bundle_sha
        or receipt.get("training_result_sha256") != result_sha
        or receipt.get("synthetic_fixture_manifest_sha256") != manifest_sha
    ):
        raise ValueError("synthetic model smoke archive digest mismatch")

    _, metadata = load_model_bundle(bundle)
    if (
        not isinstance(metadata, dict)
        or metadata.get("source_revision") != source_revision
        or metadata.get("model_type") != "ridge"
        or not isinstance(metadata.get("training_job"), dict)
    ):
        raise ValueError("synthetic Ridge bundle provenance does not match the checkout")
    job = metadata["training_job"]
    if (
        not isinstance(job.get("dataset"), dict)
        or job["dataset"].get("provider") != "synthetic"
        or not isinstance(job.get("model"), dict)
        or job["model"].get("type") != "ridge"
        or not isinstance(job.get("target"), dict)
        or receipt.get("target") != job["target"].get("name")
    ):
        raise ValueError("synthetic Ridge training job provenance is invalid")
    manifest = _load_dataset_manifest(manifest_bytes, job, allow_synthetic=True)
    if manifest_bytes != (
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8"):
        raise ValueError("synthetic dataset manifest must be canonical JSON")
    expected_availability = _expected_synthetic_availability(manifest)

    result = read_json_object(result_bytes, "training result")
    _validate_synthetic_output_availability(
        result, expected_availability, "synthetic training result"
    )
    mse = result.get("validation_mse")
    bundle_mse = metadata.get("validation_mse")
    if (
        result.get("job_id") != job.get("job_id")
        or result.get("model_type") != "ridge"
        or result.get("settings") != job["model"]
        or result.get("model_bundle_sha256") != bundle_sha
        or result.get("dataset_manifest_sha256") != manifest_sha
        or result.get("input_files_sha256") != manifest["files"]
        or any(
            isinstance(result.get(key), bool)
            or not isinstance(result.get(key), int)
            or result[key] < 1
            for key in ("train_rows", "validation_rows")
        )
        or isinstance(mse, bool)
        or not isinstance(mse, (int, float))
        or not isfinite(mse)
        or mse < 0
        or isinstance(bundle_mse, bool)
        or not isinstance(bundle_mse, (int, float))
        or not isfinite(bundle_mse)
        or mse != bundle_mse
    ):
        raise ValueError("synthetic training result does not match its bundle and manifest")
    return bundle, manifest_bytes, result_bytes


def load_synthetic_model_comparison(
    directory: Path, source_revision: str, *, allow_hyperparameter_search: bool = False
):
    from colab_workflows import _validate_training_outputs

    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("synthetic model comparison must be a regular directory")
    expected_entries = {
        "dataset", "dataset-manifest.json", "model-comparison.json", "model.qmodel",
        "source-revision.txt", "training-job.json", "training-result.json",
    }
    actual_entries = {entry.name for entry in directory.iterdir()}
    hpo_layouts = (
        {"hyperparameter-search.json"},
        {"hyperparameter-search.json", "hyperparameter-candidates.json"},
    )
    if actual_entries != expected_entries and not (
        allow_hyperparameter_search
        and any(actual_entries == expected_entries | extras for extras in hpo_layouts)
    ):
        raise ValueError("synthetic model comparison output has unexpected files")
    if any(path.is_symlink() for path in directory.rglob("*")):
        raise ValueError("synthetic model comparison output cannot contain symlinks")
    dataset_directory = directory / "dataset"
    if not dataset_directory.is_dir() or {
        path.name for path in dataset_directory.iterdir()
    } != {"bars.parquet", "eligibility.parquet"}:
        raise ValueError("synthetic model comparison dataset files are invalid")
    for path in dataset_directory.iterdir():
        if not path.is_file():
            raise ValueError("synthetic model comparison dataset files must be regular files")

    def read_file(name: str) -> bytes:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"synthetic model comparison output is missing {name}")
        return path.read_bytes()

    revision = read_file("source-revision.txt").decode("ascii").strip()
    if revision != source_revision:
        raise ValueError("synthetic model comparison source SHA does not match checkout HEAD")
    manifest_bytes = read_file("dataset-manifest.json")
    manifest = json.loads(manifest_bytes)
    expected_hashes = {
        name: hashlib.sha256((dataset_directory / name).read_bytes()).hexdigest()
        for name in ("bars.parquet", "eligibility.parquet")
    }
    if manifest.get("files") != expected_hashes:
        raise ValueError("synthetic model comparison parquet hashes do not match the manifest")
    job_bytes = read_file("training-job.json")
    job = json.loads(job_bytes)
    model_bundle = read_file("model.qmodel")
    result_bytes = read_file("training-result.json")
    comparison_bytes = read_file("model-comparison.json")
    _validate_training_outputs(
        manifest_bytes, job, model_bundle, result_bytes, comparison_bytes, source_revision
    )
    if "hyperparameter-candidates.json" in actual_entries:
        from quantlab_core import normalize_hyperparameter_candidates

        candidates_bytes = read_file("hyperparameter-candidates.json")
        if len(candidates_bytes) > 16 * 1024:
            raise ValueError("synthetic HPO candidates must be at most 16 KiB")
        try:
            candidates = json.loads(candidates_bytes)
            search_report = json.loads(read_file("hyperparameter-search.json"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise ValueError("synthetic HPO candidates and report must be valid JSON") from error
        normalized_candidates = [
            settings
            for _, settings in normalize_hyperparameter_candidates(
                candidates, job["model"]["type"]
            )
        ]
        trials = search_report.get("trials") if isinstance(search_report, dict) else None
        if (
            not isinstance(trials, list)
            or any(not isinstance(trial, dict) for trial in trials)
            or [trial.get("settings") for trial in trials] != normalized_candidates
            or search_report.get("best_settings") not in normalized_candidates
        ):
            raise ValueError("synthetic HPO candidates do not match the report trials")
    return model_bundle, manifest_bytes, result_bytes, comparison_bytes


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check one QuantLab section in the local static app with Playwright."
    )
    parser.add_argument("--section", required=True, choices=SECTIONS)
    parser.add_argument("--expect-text", help="Optional text that must appear in the page.")
    parser.add_argument(
        "--synthetic-model-comparison-directory",
        type=Path,
        help="Import the generated synthetic training bundle and comparison report.",
    )
    parser.add_argument(
        "--synthetic-model-smoke-archive",
        type=Path,
        help="Import one generated synthetic Ridge bundle and its matching result archive.",
    )
    parser.add_argument(
        "--synthetic-hyperparameter-search-report",
        type=Path,
        help="Optionally import a generated-only HPO report for that synthetic training run.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="Write one exact-source responsive acceptance entry after all checks pass.",
    )
    args = parser.parse_args()
    if args.synthetic_model_comparison_directory and args.section != "research-models":
        parser.error("--synthetic-model-comparison-directory requires --section research-models")
    if args.synthetic_model_smoke_archive and args.section != "research-models":
        parser.error("--synthetic-model-smoke-archive requires --section research-models")
    if args.synthetic_model_comparison_directory and args.synthetic_model_smoke_archive:
        parser.error("choose one synthetic model archive input")
    if args.synthetic_hyperparameter_search_report:
        if args.section != "research-models":
            parser.error(
                "--synthetic-hyperparameter-search-report requires --section research-models"
            )
        if args.synthetic_model_comparison_directory is None:
            parser.error(
                "--synthetic-hyperparameter-search-report requires "
                "--synthetic-model-comparison-directory"
            )

    if platform.system() not in {"Linux", "Darwin"}:
        raise SystemExit("This targeted browser check supports Linux/Colab and macOS.")

    static_dir = configured_static_dir()
    checked_out_sha = checked_out_source_sha()
    static_source_revision = require_static_export_bound_to_source(static_dir)
    require_static_export_compatible(static_source_revision, checked_out_sha)
    print(f"Static source revision: {static_source_revision}", flush=True)
    manifest_source_sha = None
    if args.manifest is not None:
        require_clean_tracked_worktree()
        manifest_source_sha = checked_out_sha
    responsive_metrics: dict[int, dict[str, object]] = {}
    mobile_navigation_checks: dict[str, object] = {}

    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="quantlab-targeted-browser-") as temporary:
        temporary_path = Path(temporary)
        env = isolated_server_environment(checked_out_sha)
        env["QUANTLAB_DATA_DIR"] = str(temporary_path / "data")
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            (
                str(ROOT / "apps" / "api"),
                str(ROOT / "packages" / "quantlab_core" / "src"),
            )
        )
        model_signal_date = None
        if args.section == "research-models":
            model_signal_date = seed_targeted_model_data(temporary_path / "data")
        market_data_seed = None
        if args.section == "market-data":
            market_data_seed = seed_targeted_market_data(temporary_path / "data")
        if args.section == "paper-trading":
            seed_targeted_paper_data(temporary_path / "data")
        uvicorn_log_path = temporary_path / "uvicorn.log"
        with uvicorn_log_path.open("wb") as log:
            server = open_server_socket()
            port = server.getsockname()[1]
            base_url = f"http://{HOST}:{port}"
            env["QUANTLAB_DEV_FRONTEND_ORIGIN"] = base_url
            try:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "app.main:app",
                        "--fd",
                        str(server.fileno()),
                    ],
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    pass_fds=(server.fileno(),),
                )
            finally:
                server.close()
            try:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("QuantLab API exited during startup; see uvicorn.log.")
                    try:
                        with urlopen(f"{base_url}/api/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except (OSError, URLError):
                        time.sleep(0.25)
                else:
                    raise RuntimeError("QuantLab API did not become healthy within 60 seconds.")

                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        headless=True, **browser_launch_options()
                    )
                    try:
                        page = browser.new_page(viewport={"width": 1280, "height": 900})
                        dashboard_backtest_network: list[str] = []
                        dashboard_backtest_error_responses: list = []
                        dashboard_backtest_result_path: str | None = None
                        if args.section == "overview":
                            def record_dashboard_backtest_event(
                                event: str,
                                request,
                                *,
                                status: int | None = None,
                                failure=None,
                                response=None,
                            ) -> None:
                                path = urlsplit(request.url).path
                                if request.method != "GET" or not (
                                    path == "/api/backtests"
                                    or path == dashboard_backtest_result_path
                                ):
                                    return
                                detail = f" HTTP {status}" if status is not None else ""
                                if failure:
                                    detail += f" failed: {failure}"
                                dashboard_backtest_network.append(
                                    f"{event} GET {request.url}{detail}"
                                )
                                if status is not None and status >= 400:
                                    dashboard_backtest_error_responses.append(response)

                            page.on(
                                "request",
                                lambda request: record_dashboard_backtest_event(
                                    "request", request
                                ),
                            )
                            page.on(
                                "response",
                                lambda response: record_dashboard_backtest_event(
                                    "response",
                                    response.request,
                                    status=response.status,
                                    response=response,
                                ),
                            )
                            page.on(
                                "requestfailed",
                                lambda request: record_dashboard_backtest_event(
                                    "requestfailed", request, failure=request.failure
                                ),
                            )
                        if args.section == "strategies":
                            hold_initial_strategy_list(page)
                            hold_initial_strategy_models(page)
                            (
                                strategy_model_artifact,
                                strategy_model_requests,
                            ) = mock_strategy_models(page)
                        backtest_state = (
                            mock_backtest_progress(page)
                            if args.section == "backtesting"
                            else None
                        )
                        if args.section == "backtesting":
                            page.add_init_script(
                                """
                                (() => {
                                  const nativeFetch = window.fetch.bind(window);
                                  window.__quantlabBacktestHistoryFetches = {
                                    active: 0, maxActive: 0, total: 0
                                  };
                                  window.__quantlabHoldNextBacktestResult = false;
                                  window.__quantlabHoldNextBacktestResultUntilAbort = false;
                                  window.__quantlabBacktestResultResponsePending = false;
                                  window.__quantlabBacktestResultAbortObserved = false;
                                  window.__quantlabReleaseBacktestResult = null;
                                  const holdBacktestResult = response => {
                                    window.__quantlabBacktestResultResponsePending = true;
                                    return new Promise(resolve => {
                                      window.__quantlabReleaseBacktestResult = () => {
                                        window.__quantlabBacktestResultResponsePending = false;
                                        window.__quantlabReleaseBacktestResult = null;
                                        resolve(response);
                                      };
                                    });
                                  };
                                  const holdBacktestResultUntilAbort = signal => {
                                    window.__quantlabBacktestResultResponsePending = true;
                                    return new Promise((_, reject) => {
                                      const onAbort = () => {
                                        window.__quantlabBacktestResultResponsePending = false;
                                        window.__quantlabBacktestResultAbortObserved = true;
                                        reject(new DOMException(
                                          "The operation was aborted.", "AbortError"
                                        ));
                                      };
                                      if (!signal) {
                                        reject(new Error(
                                          "The result request has no abort signal."
                                        ));
                                      } else if (signal.aborted) {
                                        onAbort();
                                      } else {
                                        signal.addEventListener("abort", onAbort, {once: true});
                                      }
                                    });
                                  };
                                  window.fetch = (input, init = {}) => {
                                    const requestUrl =
                                      typeof input === "string" ? input : input.url;
                                    const method = (
                                      init.method || input.method || "GET"
                                    ).toUpperCase();
                                    const url = new URL(requestUrl, window.location.href);
                                    const result = method === "GET"
                                      && url.pathname.includes("/api/backtests/")
                                      && url.pathname.endsWith("/result");
                                    if (
                                      result
                                      && window.__quantlabHoldNextBacktestResultUntilAbort
                                    ) {
                                      window.__quantlabHoldNextBacktestResultUntilAbort = false;
                                      return nativeFetch(input, init).then(() =>
                                        holdBacktestResultUntilAbort(init.signal)
                                      );
                                    }
                                    if (result && window.__quantlabHoldNextBacktestResult) {
                                      window.__quantlabHoldNextBacktestResult = false;
                                      return nativeFetch(input, init).then(holdBacktestResult);
                                    }
                                    const tracked = method === "GET"
                                      && url.pathname.endsWith("/api/backtests")
                                      && !url.searchParams.has("status");
                                    if (!tracked) return nativeFetch(input, init);
                                    const counts = window.__quantlabBacktestHistoryFetches;
                                    counts.total += 1;
                                    counts.active += 1;
                                    counts.maxActive = Math.max(counts.maxActive, counts.active);
                                    return nativeFetch(input, init).finally(() => {
                                      counts.active -= 1;
                                    });
                                  };
                                })();
                                """
                            )
                        dashboard_paper_state = None
                        dashboard_active_model = None
                        dashboard_backtest_fixture = None
                        if args.section == "overview":
                            mock_dashboard_alerts(page)
                            mock_dashboard_training_history(page)
                            dashboard_paper_state = mock_dashboard_paper_account_details(page)
                            dashboard_active_model = seed_dashboard_synthetic_active_model(
                                page, base_url
                            )
                            dashboard_backtest_fixture = create_synthetic_portfolio_backtest(
                                page, base_url, temporary_path / "data"
                            )
                            dashboard_backtest_result_path = (
                                f"/api/backtests/{dashboard_backtest_fixture[0]}/result"
                            )
                        portfolio_fixture = (
                            create_synthetic_portfolio_backtest(
                                page, base_url, temporary_path / "data"
                            )
                            if args.section == "portfolio"
                            else None
                        )
                        if args.section == "portfolio":
                            assert portfolio_fixture is not None
                            job_id, portfolio_artifact = portfolio_fixture
                            with page.expect_response(
                                lambda response: response.request.method == "GET"
                                and response.url.endswith(f"/api/backtests/{job_id}/result"),
                                timeout=30000,
                            ):
                                page.goto(
                                    f"{base_url}/#{args.section}",
                                    wait_until="domcontentloaded",
                                )
                        else:
                            page.goto(f"{base_url}/#{args.section}", wait_until="domcontentloaded")
                        check_navigation(page, args.section, SECTIONS[args.section], mobile=False)
                        desktop_navigation_checked = True
                        if args.section == "market-data":
                            assert market_data_seed is not None
                            check_market_data_ingestion(
                                page, base_url, market_data_seed
                            )
                            check_market_data_csv_import(page, base_url)
                        if args.section == "backtesting":
                            assert backtest_state is not None
                            check_backtest_progress(page, backtest_state)
                        if args.section == "portfolio":
                            assert portfolio_fixture is not None
                            check_persisted_portfolio_artifact(page, portfolio_artifact)
                            process = restart_portfolio_api(
                                page,
                                base_url,
                                process,
                                env,
                                uvicorn_log_path,
                                job_id,
                                portfolio_artifact,
                            )
                        if args.section == "strategies":
                            check_strategy_list_race(page)
                            check_strategy_membership_csv_import(page)
                            check_strategy_model_list_race(page, strategy_model_artifact)
                            check_strategy_model_error_retry(
                                page, strategy_model_artifact, strategy_model_requests
                            )
                            check_strategy_create_refresh_failure(browser, base_url)
                        if args.section == "research-models":
                            process = check_research_models(
                                page, base_url, process, env, uvicorn_log_path,
                                model_signal_date or "",
                                args.synthetic_model_comparison_directory,
                                args.synthetic_hyperparameter_search_report,
                                args.synthetic_model_smoke_archive,
                            )
                        if args.section == "overview":
                            check_dashboard_alerts(page)
                            assert dashboard_active_model is not None
                            check_dashboard_training_history(page, dashboard_active_model)
                            assert dashboard_paper_state is not None
                            check_dashboard_paper_account_loading(page, dashboard_paper_state)
                            assert dashboard_backtest_fixture is not None
                            try:
                                check_dashboard_completed_backtest(
                                    page, base_url, dashboard_backtest_fixture,
                                    dashboard_backtest_network,
                                )
                            except Exception as error:
                                try:
                                    dashboard_text = page.locator("#overview").inner_text(
                                        timeout=2000
                                    )
                                except Exception as diagnostic_error:
                                    dashboard_text = f"<unavailable: {diagnostic_error}>"
                                network_text = "\n".join(dashboard_backtest_network)
                                if not network_text:
                                    network_text = "(none observed)"
                                error_bodies = []
                                for response in dashboard_backtest_error_responses:
                                    try:
                                        body = response.text()[:500]
                                    except Exception as diagnostic_error:
                                        body = f"<unavailable: {diagnostic_error}>"
                                    error_bodies.append(
                                        f"{response.url} HTTP {response.status}: {body}"
                                    )
                                if error_bodies:
                                    network_text += "\nHTTP error response bodies:\n" + "\n".join(
                                        error_bodies
                                    )
                                raise AssertionError(
                                    f"{error}\n\nDashboard Overview rendered text:\n"
                                    f"{dashboard_text}\n\nRelevant backtest API events:\n"
                                    f"{network_text}"
                                ) from error
                        if args.section == "paper-trading":
                            check_paper_account_feedback_scope(page)
                            paper_snapshot = check_supervised_paper_lifecycle(
                                page, base_url, uvicorn_log_path
                            )
                            process = restart_portfolio_api(
                                page,
                                base_url,
                                process,
                                env,
                                uvicorn_log_path,
                                None,
                                None,
                                paper_snapshot=paper_snapshot,
                            )
                            page.goto(f"{base_url}/#paper-trading", wait_until="domcontentloaded")
                            check_paper_trading_mobile_layout(page)
                        if args.section == "settings":
                            check_settings_worker_liveness(page, base_url)
                        if args.expect_text:
                            page.get_by_text(args.expect_text, exact=False).first.wait_for(
                                timeout=10000
                            )

                        for width in (390, 320):
                            responsive_metrics[width] = check_populated_responsive_layout(
                                page, args.section, width
                            )
                            check_navigation(
                                page, args.section, SECTIONS[args.section], mobile=True
                            )
                            mobile_navigation_checks[str(width)] = {
                                "heading": SECTIONS[args.section],
                                "navigation": "Mobile navigation",
                                "passed": True,
                            }
                        if args.section == "market-data":
                            check_market_controls_single_column(page, 390)
                            check_market_controls_single_column(page, 320)
                        if args.manifest is None:
                            print(
                                f"Targeted browser check passed: #{args.section} heading and "
                                "desktop/mobile navigation are correct."
                            )
                    finally:
                        browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    if args.manifest is not None:
        require_clean_tracked_worktree()
        completed_source_sha = checked_out_source_sha()
        if completed_source_sha != manifest_source_sha:
            raise SystemExit("Checked-out source SHA changed during the browser check.")
        require_static_export_compatible(static_source_revision, completed_source_sha)
        manifest_path = write_section_manifest(
            args.manifest,
            section=args.section,
            source_sha=completed_source_sha,
            static_source_sha=static_source_revision,
            platform_name=platform.system(),
            architecture=platform.machine(),
            heading_navigation_checks={
                "desktop": {
                    "heading": SECTIONS[args.section],
                    "navigation": "Main navigation",
                    "passed": desktop_navigation_checked,
                },
                "mobile": mobile_navigation_checks,
            },
            responsive_metrics=responsive_metrics,
        )
        print(
            f"Targeted browser check passed: #{args.section} heading and "
            f"desktop/mobile navigation are correct; manifest={manifest_path}"
        )


if __name__ == "__main__":
    main()
