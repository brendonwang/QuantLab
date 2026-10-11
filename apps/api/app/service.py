from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from app.config import Settings
from app.instance_lock import advisory_lock

HOST = "127.0.0.1"
PORT = 8765


def _pid_path(settings: Settings) -> Path:
    return settings.config_dir / "service.pid"


def _operation_lock(settings: Settings):
    return advisory_lock(settings.config_dir / "service-operation.lock")


def _healthy() -> bool:
    try:
        with urlopen(f"http://{HOST}:{PORT}/api/health", timeout=1) as response:
            return response.status == 200
    except (OSError, URLError):
        return False


def _pid(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _owns_service(pid: int) -> bool:
    try:
        command = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return (
        "uvicorn" in command
        and "app.main:app" in command
        and "--host 127.0.0.1" in command
        and "--port 8765" in command
    )


def start(settings: Settings) -> bool:
    settings.ensure_directories()
    with _operation_lock(settings):
        return _start(settings)


def _start(settings: Settings) -> bool:
    pid_path = _pid_path(settings)
    pid = _pid(pid_path)
    if pid and _alive(pid) and _owns_service(pid) and _healthy():
        return False
    if _healthy():
        raise RuntimeError(f"{HOST}:{PORT} is serving another QuantLab process")
    if pid and _alive(pid):
        raise RuntimeError(
            f"service PID {pid} is unrelated or cannot be verified; refusing to signal it"
        )

    log = settings.logs_dir / "service.log"
    with log.open("ab") as output:
        api_path = Path(__file__).resolve().parents[1]
        core_path = api_path.parents[1] / "packages" / "quantlab_core" / "src"
        pythonpath = os.pathsep.join((str(api_path), str(core_path)))
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(PORT)],
            cwd=Path(__file__).resolve().parents[3],
            env={
                **os.environ,
                "QUANTLAB_DATA_DIR": str(settings.data_dir),
                "PYTHONPATH": os.pathsep.join(
                    filter(None, (pythonpath, os.environ.get("PYTHONPATH")))
                ),
            },
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    pid_path.write_text(f"{process.pid}\n")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pid_path.unlink(missing_ok=True)
            raise RuntimeError(f"service exited; see {log}")
        if _healthy():
            return True
        time.sleep(0.1)
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"service PID {process.pid} did not stop after SIGTERM") from error
    pid_path.unlink(missing_ok=True)
    raise RuntimeError(f"service did not become healthy; see {log}")


def status(settings: Settings) -> bool:
    pid = _pid(_pid_path(settings))
    return bool(pid and _alive(pid) and _owns_service(pid) and _healthy())


def stop(settings: Settings) -> bool:
    with _operation_lock(settings):
        return _stop(settings)


def _stop(settings: Settings) -> bool:
    pid_path = _pid_path(settings)
    pid = _pid(pid_path)
    if not pid or not _alive(pid):
        pid_path.unlink(missing_ok=True)
        return False
    if not _owns_service(pid):
        raise RuntimeError(
            f"service PID {pid} is unrelated or cannot be verified; refusing to signal it"
        )
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _alive(pid):
            pid_path.unlink(missing_ok=True)
            return True
        time.sleep(0.1)
    raise RuntimeError(f"service PID {pid} did not stop after SIGTERM")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Manage the local QuantLab API service")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "status", "stop"):
        commands.add_parser(name)
    backup_parser = commands.add_parser("backup", help="create an offline data archive")
    backup_parser.add_argument("archive", type=Path)
    restore_parser = commands.add_parser("restore", help="restore an archive to a new directory")
    restore_parser.add_argument("archive", type=Path)
    restore_parser.add_argument("destination", type=Path)
    arguments = parser.parse_args()
    command = arguments.command
    settings = Settings.from_env()
    try:
        if command == "start":
            print("running" if start(settings) else "already running")
        elif command == "status":
            running = status(settings)
            print("running" if running else "stopped")
            raise SystemExit(0 if running else 1)
        elif command == "stop":
            print("stopped" if stop(settings) else "already stopped")
        elif command == "backup":
            from app.backup import backup

            backup(settings, arguments.archive)
            print(f"backup created: {arguments.archive}")
        else:
            from app.backup import restore

            restore(arguments.archive, arguments.destination)
            print(f"restored to {arguments.destination}; set QUANTLAB_DATA_DIR to this directory")
    except (RuntimeError, OSError, zipfile.BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
