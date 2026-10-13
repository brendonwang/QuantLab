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


def wait_for_completed_status(page, job_id: int) -> None:
    status = page.locator(".bt-status strong")
    status.wait_for(timeout=30000)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status_text = status.inner_text(timeout=10000)
        if status_text == f"Run #{job_id} · completed":
            return
        if status_text == f"Run #{job_id} · failed":
            raise RuntimeError(f"Synthetic backtest #{job_id} failed in the UI.")
        time.sleep(1)
    raise RuntimeError(f"Synthetic backtest #{job_id} did not complete in 120 seconds.")


def wait_for_completed_run(page, job_id: int) -> None:
    wait_for_completed_status(page, job_id)
    page.get_by_role("heading", name="Performance").wait_for(timeout=30000)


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

                        page.get_by_role("link", name="Research / Models").click()
                        colab_link = page.get_by_role(
                            "link", name="Open the QuantLab notebook in Colab"
                        )
                        colab_link.wait_for(state="visible")
                        if (
                            colab_link.get_attribute("href")
                            != "https://colab.research.google.com/drive/1uuvooi6l0jEm1BcWuCzEKaiFlkFiM6-c"
                            or colab_link.get_attribute("target") != "_blank"
                            or colab_link.get_attribute("rel") != "noopener noreferrer"
                        ):
                            raise RuntimeError("Research / Models has no safe QuantLab Colab link.")

                        page.get_by_role("link", name="Market Data").click()
                        page.get_by_role("heading", name="Market Data", exact=True).wait_for()
                        page.get_by_label("Instrument symbol").fill("QLSMOKE")
                        page.get_by_label("Start date").fill("2024-01-02")
                        page.get_by_label("End date").fill("2024-02-02")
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
                        demo_strategy = demo_response.value.json()["strategy"]
                        page.get_by_text(
                            re.compile(
                                r"Generated \d+ synthetic bars\. This is not real market history\."
                            )
                        ).wait_for(timeout=30000)
                        page.get_by_text("Synthetic / test data", exact=True).wait_for(
                            timeout=30000
                        )
                        page.get_by_text(
                            "Synthetic momentum demo QLSMOKE 2024-01-02 to 2024-02-02"
                        ).wait_for(
                            timeout=30000
                        )
                        page.get_by_label("Search stored symbols").fill("QL")
                        page.get_by_role("button", name="Search locally stored").click()
                        stored_symbol = page.get_by_role("row").filter(has_text="QLSMOKE")
                        stored_symbol.wait_for(timeout=10000)
                        stored_symbol.get_by_role("button", name="Use symbol").click()
                        if page.get_by_label("Instrument symbol").input_value() != "QLSMOKE":
                            raise RuntimeError(
                                "Stored-instrument search did not select the symbol."
                            )

                        page.get_by_role("link", name="Backtesting").click()
                        page.get_by_role("heading", name="Backtesting").wait_for()
                        if page.locator("#bt-strategy").input_value() != str(demo_strategy["id"]):
                            raise RuntimeError(
                                "Synthetic demo did not select its strategy for backtesting."
                            )
                        date_inputs = page.locator('.bt-fields input[type="date"]')
                        date_inputs.nth(0).fill("2024-01-02")
                        date_inputs.nth(1).fill("2024-02-02")
                        number_inputs = page.locator('.bt-fields input[type="number"]')
                        for index, value in enumerate(("100000", "0.01", "1", "5")):
                            number_inputs.nth(index).fill(value)
                        with page.expect_response(
                            lambda response: response.url.endswith("/api/backtests")
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as backtest_response:
                            page.get_by_role("button", name="Run backtest").click()
                        if backtest_response.value.status != 202:
                            raise RuntimeError(
                                "Backtest submission failed: "
                                f"HTTP {backtest_response.value.status}."
                            )
                        job = backtest_response.value.json()
                        job_id = job["id"]
                        result_route = f"**/api/backtests/{job_id}/result"
                        result_requests = 0

                        def fail_first_result_read(route) -> None:
                            nonlocal result_requests
                            result_requests += 1
                            if result_requests == 1:
                                route.fulfill(
                                    status=503,
                                    content_type="application/json",
                                    body='{"detail":"Temporary result read failure."}',
                                )
                            else:
                                route.continue_()

                        page.route(result_route, fail_first_result_read)
                        wait_for_completed_status(page, job_id)
                        result_error = page.locator(".bt-results").get_by_role("alert").filter(
                            has_text="Temporary result read failure."
                        )
                        result_error.wait_for(timeout=30000)
                        page.get_by_role("button", name="Refresh", exact=True).click()
                        page.get_by_role("heading", name="Performance").wait_for(timeout=30000)
                        if result_requests != 2:
                            raise RuntimeError(
                                "A completed result fetch was not retried exactly once by the UI."
                            )
                        page.unroute(result_route, fail_first_result_read)
                        export_link = page.get_by_role("link", name="Download JSON")
                        export_path = export_link.get_attribute("href")
                        if export_path is None or not export_path.endswith(
                            f"/api/backtests/{job_id}/export"
                        ):
                            raise RuntimeError("Completed backtest has no persisted export link.")
                        export_url = (
                            export_path
                            if export_path.startswith("http")
                            else BASE_URL + export_path
                        )
                        exported = page.request.get(export_url, timeout=30000)
                        if exported.status != 200:
                            raise RuntimeError(f"Backtest export failed: HTTP {exported.status}.")
                        artifact = exported.json()
                        if not isinstance(artifact, dict) or not {
                            "result", "performance", "manifest"
                        }.issubset(artifact):
                            raise RuntimeError(
                                "Backtest export did not contain the persisted result."
                            )
                        listed_jobs = page.request.get(
                            f"{BASE_URL}/api/backtests?limit=100", timeout=30000
                        ).json()
                        listed_job = next(row for row in listed_jobs if row["id"] == job_id)
                        if listed_job["strategy_id"] != demo_strategy["id"]:
                            raise RuntimeError(
                                "Backtest did not use the synthetic demo strategy."
                            )

                        second_config = dict(demo_strategy["config"])
                        second_config["threshold"] = 0.0001
                        second_strategy_response = page.request.post(
                            f"{BASE_URL}/api/strategies",
                            data={
                                "name": f"{demo_strategy['name']} comparison variant",
                                "description": "Synthetic browser comparison variant.",
                                "config": second_config,
                            },
                            timeout=30000,
                        )
                        if second_strategy_response.status != 201:
                            raise RuntimeError(
                                "Comparison strategy creation failed: "
                                f"HTTP {second_strategy_response.status}."
                            )
                        second_strategy = second_strategy_response.json()
                        page.reload(wait_until="domcontentloaded", timeout=30000)
                        page.get_by_text("Connected", exact=True).wait_for(timeout=10000)
                        page.get_by_role("link", name="Backtesting").click()
                        page.get_by_role("heading", name="Backtesting").wait_for()
                        page.locator("#bt-strategy").locator(
                            f'option[value="{second_strategy["id"]}"]'
                        ).wait_for(timeout=30000)
                        page.locator("#bt-strategy").select_option(str(second_strategy["id"]))
                        date_inputs = page.locator('.bt-fields input[type="date"]')
                        date_inputs.nth(0).fill("2024-01-02")
                        date_inputs.nth(1).fill("2024-02-02")
                        number_inputs = page.locator('.bt-fields input[type="number"]')
                        for index, value in enumerate(("200000", "0.01", "1", "5")):
                            number_inputs.nth(index).fill(value)
                        with page.expect_response(
                            lambda response: response.url.endswith("/api/backtests")
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as second_backtest_response:
                            page.get_by_role("button", name="Run backtest").click()
                        if second_backtest_response.value.status != 202:
                            raise RuntimeError(
                                "Comparison backtest submission failed: "
                                f"HTTP {second_backtest_response.value.status}."
                            )
                        second_job_id = second_backtest_response.value.json()["id"]
                        wait_for_completed_run(page, second_job_id)
                        second_export = page.request.get(
                            f"{BASE_URL}/api/backtests/{second_job_id}/export",
                            timeout=30000,
                        )
                        if second_export.status != 200:
                            raise RuntimeError(
                                f"Second backtest export failed: HTTP {second_export.status}."
                            )
                        second_artifact = second_export.json()
                        listed_jobs = page.request.get(
                            f"{BASE_URL}/api/backtests?limit=100", timeout=30000
                        ).json()
                        listed_job = next(
                            row for row in listed_jobs if row["id"] == second_job_id
                        )
                        if listed_job["strategy_id"] != second_strategy["id"]:
                            raise RuntimeError(
                                "Comparison backtest did not use its selected strategy."
                            )
                        final_equity = second_artifact["result"]["daily"][-1]["equity"]
                        formatted_equity = f"${final_equity:,.2f}"
                        page.get_by_text(
                            f"Latest completed backtest · run {second_artifact['run_id'][:10]}",
                            exact=True,
                        ).wait_for(timeout=30000)
                        page.get_by_text(
                            "FINAL SIMULATED TOTAL EQUITY", exact=True
                        ).locator("xpath=..").get_by_text(
                            formatted_equity, exact=True
                        ).wait_for(timeout=30000)

                        compare_labels = page.locator(".bt-compare label")
                        compare_labels.filter(has_text=f"Run #{job_id}").locator("input").check()
                        compare_labels.filter(has_text=f"Run #{second_job_id}").locator(
                            "input"
                        ).check()
                        with page.expect_response(
                            lambda response: response.url.endswith("/api/backtests/compare")
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as comparison_response:
                            page.get_by_role("button", name="Compare runs").click()
                        if comparison_response.value.status != 200:
                            raise RuntimeError(
                                "Backtest comparison failed: "
                                f"HTTP {comparison_response.value.status}."
                            )
                        comparison = comparison_response.value.json()
                        comparison_ids = {row["job_id"] for row in comparison["rows"]}
                        if comparison_ids != {job_id, second_job_id}:
                            raise RuntimeError(
                                "Comparison response did not contain both selected runs."
                            )
                        page.get_by_role("heading", name="Descriptive comparison").wait_for(
                            timeout=30000
                        )
                        comparison_rows = page.locator(".bt-chart").filter(
                            has_text="Descriptive comparison"
                        ).locator("tbody tr")
                        if comparison_rows.count() != 2:
                            raise RuntimeError(
                                "Comparison table did not render both selected runs."
                            )
                        expected_thresholds = {
                            job_id: "0.0",
                            second_job_id: "0.0001",
                        }
                        for row in comparison_rows.all():
                            row_text = row.inner_text()
                            matched_id = next(
                                (
                                    run_id
                                    for run_id in expected_thresholds
                                    if f"#{run_id}" in row_text
                                ),
                                None,
                            )
                            if matched_id is None:
                                raise RuntimeError(
                                    "Comparison table is missing a selected run row."
                                )
                            row.locator("summary").click()
                            if (
                                "threshold" not in row.inner_text()
                                or expected_thresholds[matched_id] not in row.inner_text()
                            ):
                                raise RuntimeError(
                                    "Comparison table did not show each strategy setting."
                                )

                        page.get_by_role("link", name="Portfolio").click()
                        page.get_by_role("heading", name="Portfolio").wait_for(timeout=30000)
                        page.get_by_role("heading", name="Allocation history").wait_for(
                            timeout=30000
                        )
                        allocation_rows = page.locator(
                            '[aria-label="Historical allocation history"] tbody tr'
                        )
                        if allocation_rows.count() < 1:
                            raise RuntimeError(
                                "Portfolio allocation history did not render any rebalance rows."
                            )

                        page.get_by_role("link", name="Paper Trading").click()
                        page.get_by_role("heading", name="Paper Trading").wait_for(timeout=30000)
                        page.locator("#paper-initial-cash").fill("10000")
                        with page.expect_response(
                            lambda response: response.url.endswith("/api/paper-trading/accounts")
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as account_response:
                            page.get_by_role("button", name="Create account").click()
                        if account_response.value.status != 201:
                            raise RuntimeError(
                                "Local simulated account creation failed: "
                                f"HTTP {account_response.value.status}."
                            )
                        account_id = account_response.value.json()["id"]
                        order_box = page.locator(".paper-layout .paper-box").filter(
                            has=page.get_by_role("heading", name="Submit market order")
                        )
                        order_inputs = order_box.locator("input")
                        order_inputs.nth(0).fill("QLSMOKE")
                        order_box.locator("select").select_option("buy")
                        order_inputs.nth(1).fill("1")
                        order_inputs.nth(2).fill("2024-01-02")
                        with page.expect_response(
                            lambda response: response.url.endswith(
                                f"/api/paper-trading/accounts/{account_id}/orders"
                            )
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as order_response:
                            order_box.get_by_role("button", name="Submit order").click()
                        if order_response.value.status != 200:
                            raise RuntimeError(
                                "Local simulated order submission failed: "
                                f"HTTP {order_response.value.status}."
                            )
                        submitted_order = order_response.value.json()
                        if (
                            submitted_order["status"] != "accepted"
                            or submitted_order["eligible_session"] != "2024-01-03"
                        ):
                            raise RuntimeError(
                                "Local simulated order was not accepted for the next session."
                            )
                        with page.expect_response(
                            lambda response: response.url.endswith(
                                f"/api/paper-trading/accounts/{account_id}/process"
                            )
                            and response.request.method == "POST",
                            timeout=30000,
                        ) as process_response:
                            page.get_by_role("button", name="Process due orders").click()
                        if process_response.value.status != 200:
                            raise RuntimeError(
                                "Local simulated order processing failed: "
                                f"HTTP {process_response.value.status}."
                            )
                        processed = process_response.value.json()
                        filled_order = next(
                            row
                            for row in processed["orders"]
                            if row["client_order_id"] == submitted_order["client_order_id"]
                        )
                        position = next(
                            row
                            for row in processed["account"]["positions"]
                            if row["symbol"] == "QLSMOKE"
                        )
                        if (
                            filled_order["status"] != "filled"
                            or filled_order["filled_quantity"] != 1
                            or not filled_order["average_fill_price_usd"]
                            or position["quantity"] != 1
                        ):
                            raise RuntimeError(
                                "Local simulated order did not produce the expected fill "
                                "and position."
                            )
                        page.get_by_role("heading", name="Recorded fills").wait_for(
                            timeout=30000
                        )
                        fill_row = page.locator(".paper-orders").filter(
                            has=page.get_by_role("heading", name="Recorded fills")
                        ).get_by_role("row").filter(has_text="QLSMOKE")
                        fill_row.wait_for(timeout=30000)
                        if fill_row.locator("td").nth(3).inner_text().strip() != "1":
                            raise RuntimeError("Paper Trading did not render the completed fill.")
                        position_box = page.locator(".paper-layout .paper-box").filter(
                            has=page.get_by_role("heading", name="Current positions")
                        )
                        position_box.get_by_role("row").filter(has_text="QLSMOKE").wait_for(
                            timeout=30000
                        )
                        page.locator(".paper-orders").filter(
                            has=page.get_by_role("heading", name="Orders and history")
                        ).get_by_role("row").filter(has_text="filled").wait_for(timeout=30000)

                        page.get_by_role("link", name="Settings").click()
                        page.get_by_role("heading", name="Settings").wait_for()
                        page.get_by_text(str(data_dir), exact=True).wait_for(timeout=15000)
                        page.get_by_text("API TOKEN", exact=True).wait_for()
                        page.get_by_text("Not configured", exact=True).wait_for()
                        page.evaluate(
                            "Object.defineProperty(navigator, 'clipboard', {configurable: true, "
                            "value: {writeText: async text => {window.quantlabClipboard = text}}})"
                        )
                        page.get_by_role("button", name="Copy backup commands").click()
                        app_command = (
                            'APP="$HOME/Library/Application Support/QuantLab/'
                            'app/scripts/quantlab"'
                        )
                        backup_commands = "\n".join(
                            (
                                app_command,
                                '"$APP" stop',
                                '"$APP" backup "$HOME/QuantLab-backup.zip"',
                            )
                        )
                        if page.evaluate("window.quantlabClipboard") != backup_commands:
                            raise RuntimeError(
                                "Backup command copy did not match the CLI sequence."
                            )

                        restore_button = page.get_by_role(
                            "button", name="Copy restore commands…"
                        )
                        dialog_messages = []

                        def dismiss_restore_confirmation(dialog) -> None:
                            dialog_messages.append(dialog.message)
                            dialog.dismiss()

                        page.once("dialog", dismiss_restore_confirmation)
                        restore_button.click()
                        if (
                            not dialog_messages
                            or "Copy restore commands" not in dialog_messages[0]
                            or page.evaluate("window.quantlabClipboard") != backup_commands
                        ):
                            raise RuntimeError(
                                "Dismissing restore confirmation changed the clipboard."
                            )

                        page.once("dialog", lambda dialog: dialog.accept())
                        restore_button.click()
                        restore_commands = "\n".join(
                            (
                                app_command,
                                '"$APP" stop',
                                '"$APP" restore "$HOME/QuantLab-backup.zip" '
                                '"$HOME/Library/Application Support/QuantLab-restored"',
                                'QUANTLAB_DATA_DIR="$HOME/Library/Application Support/'
                                'QuantLab-restored" "$APP" start',
                            )
                        )
                        if page.evaluate("window.quantlabClipboard") != restore_commands:
                            raise RuntimeError(
                                "Restore command copy did not target a new data directory."
                            )

                        reset_button = page.get_by_role(
                            "button", name="Copy reset commands…"
                        )
                        dialog_messages = []

                        def dismiss_reset_confirmation(dialog) -> None:
                            dialog_messages.append(dialog.message)
                            dialog.dismiss()

                        page.once("dialog", dismiss_reset_confirmation)
                        reset_button.click()
                        if (
                            not dialog_messages
                            or "irreversibly delete" not in dialog_messages[0]
                            or page.evaluate("window.quantlabClipboard") != restore_commands
                        ):
                            raise RuntimeError(
                                "Dismissing reset confirmation changed the clipboard."
                            )

                        page.once("dialog", lambda dialog: dialog.accept())
                        reset_button.click()
                        reset_commands = "\n".join(
                            (app_command, '"$APP" stop', '"$APP" reset-data')
                        )
                        if page.evaluate("window.quantlabClipboard") != reset_commands:
                            raise RuntimeError(
                                "Reset command copy did not match the CLI sequence."
                            )
                        print(
                            "Colab browser smoke passed: health, synthetic demo, two completed "
                            "backtests, descriptive comparison table, historical allocation "
                            "rows, local simulated paper fill, persisted export, isolated "
                            "Settings data directory, and backup/restore/reset command copying."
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
