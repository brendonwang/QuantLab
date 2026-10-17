from __future__ import annotations

import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8765"


def build_environment(home: Path, data: Path, static: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "TMPDIR": str(home),
        "PYTHONPATH": os.pathsep.join(
            (str(ROOT / "apps/api"), str(ROOT / "packages/quantlab_core/src"))
        ),
        "QUANTLAB_DATA_DIR": str(data),
        "QUANTLAB_STATIC_DIR": str(static),
    }
    return env


def run_cli(command: str, env: dict[str, str], *, expected: int = 0) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "app.service", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=75,
    )
    if result.returncode != expected:
        raise RuntimeError(
            f"service {command} returned {result.returncode}, expected {expected}: "
            f"{result.stdout}{result.stderr}"
        )
    return result.stdout.strip()


def wait_stopped(env: dict[str, str]) -> None:
    run_cli("stop", env)
    run_cli("status", env, expected=1)
    if run_cli("backup-state", env, expected=1) != "stopped":
        raise RuntimeError("service did not reach the stopped state")


@contextmanager
def running_service(env: dict[str, str]):
    run_cli("start", env)
    try:
        yield
    finally:
        run_cli("stop", env)


def main() -> None:
    if platform.system() != "Linux":
        raise SystemExit("This check must run on Linux.")
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8765))
        except OSError as error:
            raise SystemExit("Port 8765 must be free for the isolated lifecycle check.") from error

    with tempfile.TemporaryDirectory(prefix="quantlab-linux-lifecycle-") as temporary:
        root = Path(temporary)
        home, data, static = (root / name for name in ("home", "data", "static"))
        for directory in (home, data, static):
            directory.mkdir(mode=0o700)
        (static / "index.html").write_text(
            "<!doctype html><title>QuantLab lifecycle check</title>", encoding="utf-8"
        )
        env = build_environment(home, data, static)
        with running_service(env):
            with urlopen(f"{API}/api/health", timeout=5) as response:
                if response.status != 200:
                    raise RuntimeError(f"health returned HTTP {response.status}")
            request = Request(
                f"{API}/api/strategies",
                data=json.dumps({"name": "Linux lifecycle persistence"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                strategy_id = json.load(response)["id"]
            wait_stopped(env)

        with running_service(env):
            with urlopen(f"{API}/api/strategies", timeout=5) as response:
                strategies = json.load(response)
            if not any(strategy["id"] == strategy_id for strategy in strategies):
                raise RuntimeError("strategy did not persist across service restart")
            wait_stopped(env)

    print("PASS: Linux API readiness, SQLite persistence across restart, and clean shutdown")


if __name__ == "__main__":
    main()
