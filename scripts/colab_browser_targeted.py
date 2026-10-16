from __future__ import annotations

import argparse
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = 8766
BASE_URL = f"http://{HOST}:{PORT}"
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


def check_navigation(page, section: str, heading: str, *, mobile: bool) -> None:
    nav_name = "Mobile navigation" if mobile else "Main navigation"
    nav = page.get_by_role("navigation", name=nav_name)
    nav.wait_for(state="visible", timeout=10000)
    active = nav.locator('a[aria-current="location"]')
    active.wait_for(state="visible", timeout=10000)
    if active.count() != 1 or active.get_attribute("href") != f"#{section}":
        raise AssertionError(f"{nav_name} does not mark #{section} as current")
    page.get_by_role("heading", name=heading, exact=True, level=1).wait_for(timeout=10000)


def mock_backtest_progress(page) -> dict[str, str]:
    state = {"status": "queued"}

    def mock_backtests(route) -> None:
        if "status=completed" in route.request.url:
            route.fulfill(json=[])
            return
        route.fulfill(
            json=[
                {
                    "id": 1,
                    "status": state["status"],
                    "created_at": "2026-01-01T00:00:00Z",
                    "started_at": None,
                    "finished_at": None,
                    "error": None,
                    "artifact_id": None,
                    "strategy_id": 1,
                    "strategy_version": 1,
                }
            ]
        )

    page.route("**/api/backtests**", mock_backtests)
    return state


def check_backtest_progress(page, state: dict[str, str]) -> None:
    status = page.get_by_role("status")
    progress = page.get_by_role(
        "progressbar", name="Backtest progress; amount completed is unavailable"
    )
    status.filter(has_text="Backtest queued; waiting to start.").wait_for(timeout=10000)
    progress.wait_for(timeout=10000)
    if progress.count() != 1 or progress.get_attribute("value") is not None:
        raise AssertionError("Queued backtest progress must be accessible and indeterminate")

    state["status"] = "running"
    page.get_by_role("region", name="Backtest jobs and results").get_by_role(
        "button", name="Refresh", exact=True
    ).click()
    status.filter(has_text="Backtest running; exact progress is unavailable.").wait_for(
        timeout=10000
    )
    if progress.count() != 1 or progress.get_attribute("value") is not None:
        raise AssertionError("Running backtest progress must remain accessible and indeterminate")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check one QuantLab section in the Linux static app with Playwright."
    )
    parser.add_argument("--section", required=True, choices=SECTIONS)
    parser.add_argument("--expect-text", help="Optional text that must appear in the page.")
    args = parser.parse_args()

    if platform.system() != "Linux":
        raise SystemExit("This targeted browser check is restricted to Linux/Colab.")

    static_dir = ROOT / "apps" / "web" / "out"
    if not (static_dir / "index.html").is_file():
        raise SystemExit("Build the static frontend first; apps/web/out/index.html is missing.")

    with socket.socket() as check:
        try:
            check.bind((HOST, PORT))
        except OSError as error:
            raise SystemExit(
                f"{HOST}:{PORT} is already in use; refusing to start another service."
            ) from error

    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="quantlab-targeted-browser-") as temporary:
        temporary_path = Path(temporary)
        env = os.environ.copy()
        for name in (
            "TIINGO_API_TOKEN",
            "TIINGO_RIGHTS_REVIEW_JSON",
            "ALPACA_PAPER_API_KEY",
            "ALPACA_PAPER_SECRET_KEY",
            "QUANTLAB_GITHUB_TOKEN",
            "GITHUB_TOKEN",
            "GH_TOKEN",
        ):
            env.pop(name, None)
        env["QUANTLAB_DATA_DIR"] = str(temporary_path / "data")
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            (
                str(ROOT / "apps" / "api"),
                str(ROOT / "packages" / "quantlab_core" / "src"),
            )
        )
        with (temporary_path / "uvicorn.log").open("wb") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    HOST,
                    "--port",
                    str(PORT),
                ],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("QuantLab API exited during startup; see uvicorn.log.")
                    try:
                        with urlopen(f"{BASE_URL}/api/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except (OSError, URLError):
                        time.sleep(0.25)
                else:
                    raise RuntimeError("QuantLab API did not become healthy within 60 seconds.")

                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    try:
                        page = browser.new_page(viewport={"width": 1280, "height": 900})
                        backtest_state = (
                            mock_backtest_progress(page)
                            if args.section == "backtesting"
                            else None
                        )
                        page.goto(f"{BASE_URL}/#{args.section}", wait_until="domcontentloaded")
                        check_navigation(page, args.section, SECTIONS[args.section], mobile=False)
                        if args.section == "backtesting":
                            assert backtest_state is not None
                            check_backtest_progress(page, backtest_state)
                        if args.expect_text:
                            page.get_by_text(args.expect_text, exact=False).first.wait_for(
                                timeout=10000
                            )

                        page.set_viewport_size({"width": 390, "height": 844})
                        check_navigation(page, args.section, SECTIONS[args.section], mobile=True)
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


if __name__ == "__main__":
    main()
