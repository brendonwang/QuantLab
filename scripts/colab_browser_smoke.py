from __future__ import annotations

import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = 8765
BASE_URL = f"http://{HOST}:{PORT}"


def main() -> None:
    if platform.system() != "Linux":
        raise SystemExit(
            "This browser smoke is restricted to Linux/Colab; "
            "refusing to inspect local credentials."
        )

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

    with tempfile.TemporaryDirectory(prefix="quantlab-browser-smoke-") as temporary:
        data_dir = Path(temporary) / "data"
        log_path = Path(temporary) / "uvicorn.log"
        env = os.environ.copy()
        for name in ("TIINGO_API_TOKEN", "ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY"):
            env.pop(name, None)
        env["QUANTLAB_DATA_DIR"] = str(data_dir)
        env["QUANTLAB_STATIC_DIR"] = str(static_dir)
        env["PYTHONPATH"] = os.pathsep.join(
            (str(ROOT / "apps" / "api"), str(ROOT / "packages" / "quantlab_core" / "src"))
        )
        with log_path.open("wb") as log:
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
                        raise RuntimeError(f"QuantLab API exited during startup; see {log_path}.")
                    try:
                        with urlopen(f"{BASE_URL}/api/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except (OSError, URLError):
                        time.sleep(0.25)
                else:
                    raise RuntimeError(f"QuantLab API did not become healthy; see {log_path}.")

                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    try:
                        page = browser.new_page()
                        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30000)
                        page.get_by_text("Connected", exact=True).wait_for(timeout=10000)
                        page.get_by_role("heading", name="Overview").wait_for()

                        page.get_by_role("link", name="Market Data").click()
                        page.get_by_role("heading", name="Market Data").wait_for()
                        page.get_by_label("Instrument symbol").fill("QLSMOKE")
                        page.get_by_label("Start date").fill("2024-01-02")
                        page.get_by_label("End date").fill("2024-01-05")
                        with page.expect_response(
                            lambda response: response.url.endswith("/api/market-data/demo")
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as demo_response:
                            page.get_by_role("button", name="Create synthetic demo").click()
                        if not demo_response.value.ok:
                            raise RuntimeError(
                                f"Synthetic demo failed: HTTP {demo_response.value.status}."
                            )
                        page.get_by_text(
                            re.compile(
                                r"Generated \d+ synthetic bars\. This is not real market history\."
                            )
                        ).wait_for(timeout=30000)
                        page.get_by_text("Synthetic / test data", exact=True).wait_for(
                            timeout=30000
                        )
                        page.get_by_text(
                            "Synthetic momentum demo QLSMOKE 2024-01-02 to 2024-01-05"
                        ).wait_for(
                            timeout=30000
                        )

                        page.get_by_role("link", name="Backtesting").click()
                        page.get_by_role("heading", name="Backtesting").wait_for()
                        with page.expect_response(
                            lambda response: response.url.endswith("/api/backtests")
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as backtest_response:
                            page.get_by_role("button", name="Run backtest").click()
                        if backtest_response.value.status != 202:
                            raise RuntimeError(
                                f"Backtest submission failed: HTTP {backtest_response.value.status}."
                            )
                        job = backtest_response.value.json()
                        job_id = job["id"]
                        status = page.locator(".bt-status strong")
                        status.wait_for(timeout=30000)
                        deadline = time.monotonic() + 120
                        while time.monotonic() < deadline:
                            status_text = status.inner_text(timeout=10000)
                            if status_text == f"Run #{job_id} · completed":
                                break
                            if status_text == f"Run #{job_id} · failed":
                                raise RuntimeError(f"Synthetic backtest #{job_id} failed in the UI.")
                            time.sleep(1)
                        else:
                            raise RuntimeError(f"Synthetic backtest #{job_id} did not complete in 120 seconds.")
                        page.get_by_role("heading", name="Performance").wait_for(timeout=30000)
                        export_link = page.get_by_role("link", name="Download JSON")
                        export_path = export_link.get_attribute("href")
                        if export_path is None or not export_path.endswith(
                            f"/api/backtests/{job_id}/export"
                        ):
                            raise RuntimeError("Completed backtest has no persisted export link.")
                        export_url = export_path if export_path.startswith("http") else BASE_URL + export_path
                        exported = page.request.get(export_url, timeout=30000)
                        if exported.status != 200:
                            raise RuntimeError(f"Backtest export failed: HTTP {exported.status}.")
                        artifact = exported.json()
                        if not isinstance(artifact, dict) or not {
                            "result", "performance", "manifest"
                        }.issubset(artifact):
                            raise RuntimeError("Backtest export did not contain the persisted result.")

                        page.get_by_role("link", name="Settings").click()
                        page.get_by_role("heading", name="Settings").wait_for()
                        page.get_by_text(str(data_dir), exact=True).wait_for(timeout=15000)
                        page.get_by_text("API TOKEN", exact=True).wait_for()
                        page.get_by_text("Not configured", exact=True).wait_for()
                        print(
                            "Colab browser smoke passed: health, synthetic demo, completed "
                            "backtest with persisted export, and isolated Settings data directory."
                        )
                    finally:
                        browser.close()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


if __name__ == "__main__":
    main()
