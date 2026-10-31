#!/usr/bin/env python3
"""Focused synthetic-only macOS API acceptance for the source-bound T049 flow."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "packages" / "quantlab_core" / "src"))

from scripts.colab_browser_smoke import (  # noqa: E402
    SMOKE_BACKTEST_END,
    SMOKE_BACKTEST_START,
    source_bound_model_evidence_from_archive,
    validate_model_backtest_artifact,
)
from scripts.verify_macos_model_portability import _start_api, _stop, _wait_ready  # noqa: E402

SOURCE_SHA = "6342d83d303a02ad984ed01409fface1e3a1bb4a"
MODEL_SOURCE_SHA = "88f4ab40ec9db695decddba078e445b6270d23d4"
MODEL_BUNDLE_SHA256 = "7c56ff81efce59213ec87c44e71a3ecd5bc633bc777c111d58ba571f8d2d4053"
MODEL_ARCHIVE = (
    ROOT
    / "artifacts/colab/verification/t057-88f4ab40ec9db695decddba078e445b6270d23d4-"
    "20261029T230755Z-40796c48/quantlab-ridge-smoke-88f4ab40ec9db695decddba078e445b6270d23d4-"
    "7468c680d2ec.zip"
)
OUTPUT = Path(__file__).resolve().parent


def request(base_url: str, path: str, *, method: str = "GET", payload=None, content_type=None):
    body = None if payload is None else (
        payload if isinstance(payload, bytes) else json.dumps(payload, sort_keys=True).encode()
    )
    headers = {"Content-Type": content_type} if content_type else {}
    with urlopen(
        Request(base_url + path, data=body, headers=headers, method=method), timeout=30
    ) as r:
        return json.load(r)


def main() -> None:
    actual_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if actual_sha != SOURCE_SHA:
        raise RuntimeError(f"expected source SHA {SOURCE_SHA}, found {actual_sha}")
    (
        bundle,
        bundle_source_sha,
        holdout_start,
        holdout_end,
    ) = source_bound_model_evidence_from_archive(
        str(MODEL_ARCHIVE), MODEL_SOURCE_SHA, MODEL_BUNDLE_SHA256
    )
    bundle_sha = hashlib.sha256(bundle).hexdigest()
    if bundle_sha != MODEL_BUNDLE_SHA256:
        raise RuntimeError("model bundle checksum changed")

    with tempfile.TemporaryDirectory(prefix="quantlab-t049-macos-") as temporary:
        temp = Path(temporary)
        data_dir = temp / "data"
        static_dir = temp / "static"
        data_dir.mkdir(mode=0o700)
        static_dir.mkdir(mode=0o700)
        (static_dir / "index.html").write_text("QuantLab synthetic acceptance\n", encoding="utf-8")
        env = os.environ.copy()
        for key in (
            "TIINGO_API_TOKEN",
            "ALPACA_PAPER_API_KEY",
            "ALPACA_PAPER_SECRET_KEY",
            "TIINGO_RIGHTS_REVIEW_JSON",
            "ALPACA_MARKET_DATA_RIGHTS_REVIEW_JSON",
        ):
            env.pop(key, None)
        env.update(
            {
                "QUANTLAB_CODE_REVISION": SOURCE_SHA,
                "QUANTLAB_DATA_DIR": str(data_dir),
                "QUANTLAB_STATIC_DIR": str(static_dir),
                "PYTHONPATH": os.pathsep.join(
                    [str(ROOT / "apps/api"), str(ROOT / "packages/quantlab_core/src"), str(ROOT)]
                ),
            }
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        process = _start_api(port, env)
        try:
            _wait_ready(process, base_url)
            demo_query = urlencode(
                {
                    "symbol": "QLSMOKE",
                    "start": "2019-10-01",
                    "end": SMOKE_BACKTEST_END.isoformat(),
                }
            )
            demo = request(base_url, f"/api/market-data/demo?{demo_query}", method="POST")
            assert demo["provider"] == "synthetic" and demo["license"] == "generated"
            strategy_config = dict(demo["strategy"]["config"])

            imported = request(
                base_url,
                "/api/models/import",
                method="POST",
                payload=bundle,
                content_type="application/octet-stream",
            )
            assert imported["artifact_id"] == bundle_sha and imported["integrity_validated"] is True
            registered = request(
                base_url, f"/api/models/{bundle_sha}/register", method="POST", payload=b""
            )
            activated = request(
                base_url, f"/api/models/{bundle_sha}/activate", method="POST", payload=b""
            )
            assert registered["artifact_id"] == activated["artifact_id"] == bundle_sha
            assert registered["registry_version"] == activated["registry_version"]

            strategy_config.update(
                {
                    "threshold": -1.0,
                    "allocation_method": "mean_variance",
                    "risk_aversion": 1.0,
                    "turnover_penalty": 0.0,
                    "min_cash_weight": 0.25,
                    "symbol_max_weights": {"QLSMOKE": 0.1},
                    "model_artifact_id": bundle_sha,
                }
            )
            strategy = request(
                base_url,
                "/api/strategies",
                method="POST",
                payload={
                    "name": "Synthetic model optimized T049 Mac acceptance",
                    "description": "Generated inputs; not a performance claim.",
                    "config": strategy_config,
                },
                content_type="application/json",
            )
            assert strategy["config"]["model_artifact_id"] == bundle_sha
            assert strategy["config"]["allocation_method"] == "mean_variance"

            submitted = request(
                base_url,
                "/api/backtests",
                method="POST",
                payload={
                    "strategy_id": strategy["id"],
                    "start": SMOKE_BACKTEST_START.isoformat(),
                    "end": SMOKE_BACKTEST_END.isoformat(),
                    "initial_cash": 10000.0,
                    "participation_rate": 0.01,
                    "commission_bps": 0.0,
                    "slippage_bps": 0.0,
                },
                content_type="application/json",
            )
            assert submitted["status"] == "queued"
            job_id = submitted["id"]
            if not holdout_end < SMOKE_BACKTEST_START <= SMOKE_BACKTEST_END:
                raise RuntimeError("backtest is not after the source-bound model holdout")

            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                job = request(base_url, f"/api/backtests/{job_id}")
                if job["status"] == "completed":
                    break
                if job["status"] == "failed":
                    raise RuntimeError(f"synthetic T049 backtest failed: {job.get('error')}")
                time.sleep(0.2)
            else:
                raise TimeoutError("synthetic T049 backtest did not complete within 120 seconds")

            artifact = request(base_url, f"/api/backtests/{job_id}/export")
            data_end = date.fromisoformat(SMOKE_BACKTEST_END.isoformat())
            from quantlab_core import next_xnys_session

            bars = []
            for symbol in ("QLSMOKE", "SPY"):
                query = urlencode(
                    {
                        "start": SMOKE_BACKTEST_START.isoformat(),
                        "end": next_xnys_session(data_end).isoformat(),
                    }
                )
                bars.extend(request(base_url, f"/api/market-data/{symbol}?{query}"))
            validate_model_backtest_artifact(
                artifact,
                source_revision=SOURCE_SHA,
                model_id=bundle_sha,
                expected_bundle_version=registered["bundle_version"],
                start=SMOKE_BACKTEST_START,
                end=SMOKE_BACKTEST_END,
                holdout_start=holdout_start,
                holdout_end=holdout_end,
                require_post_holdout=True,
                eligible_symbols_by_session=strategy_config["eligible_symbols_by_session"],
                bars=bars,
            )
            run_id = artifact["run_id"]
            result_path = OUTPUT / "backtest-result.json"
            result_path.write_text(
                json.dumps(artifact, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )

            _stop(process)
            process = _start_api(port, env)
            _wait_ready(process, base_url)
            restart_job = request(base_url, f"/api/backtests/{job_id}")
            restarted_result = request(base_url, f"/api/backtests/{job_id}/result")
            restarted_export = request(base_url, f"/api/backtests/{job_id}/export")
            assert restart_job["status"] == "completed" and restart_job["artifact_id"] == run_id
            assert restarted_result == artifact and restarted_export == artifact
            assert request(base_url, "/api/paper-trading/accounts") == []
            record = {
                "format": "quantlab-macos-t049-api-acceptance-v1",
                "source_sha": SOURCE_SHA,
                "bundle_source_sha": bundle_source_sha,
                "bundle_sha256": bundle_sha,
                "backtest_job_id": job_id,
                "run_id": run_id,
                "input_bars_sha256": artifact["manifest"]["input_bars_sha256"],
                "synthetic_holdout_start": holdout_start.isoformat(),
                "synthetic_holdout_end": holdout_end.isoformat(),
                "backtest_start": SMOKE_BACKTEST_START.isoformat(),
                "backtest_end": SMOKE_BACKTEST_END.isoformat(),
                "restart_persistence": "passed",
                "model_artifact_and_strategy_persistence": "passed",
                "orders": 0,
                "synthetic_only": True,
                "performance_claim": False,
            }
            acceptance_path = OUTPUT / "t049-api-acceptance.json"
            acceptance_path.write_text(
                json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            print(json.dumps(record, sort_keys=True, separators=(",", ":")))
            print(f"BACKTEST_RESULT={result_path}")
            print(f"ACCEPTANCE={acceptance_path}")
        finally:
            _stop(process)


if __name__ == "__main__":
    main()
