from __future__ import annotations

import errno
import os
import shlex
import signal
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from app.config import Settings
from app.instance_lock import advisory_lock

HOST = "127.0.0.1"
PORT = 8765
# Lifecycle probes must go directly to the loopback listener.
urlopen = build_opener(ProxyHandler({})).open


def _configured_test_port() -> int:
    value = os.environ.get("QUANTLAB_TEST_PORT", "8765")
    if not value.isascii() or not value.isdecimal():
        raise ValueError("QUANTLAB_TEST_PORT must be an integer between 1 and 65535")
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("QUANTLAB_TEST_PORT must be an integer between 1 and 65535")
    return port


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


def _validate_pid_descriptor(descriptor: int) -> None:
    file_stat = os.fstat(descriptor)
    if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
        raise RuntimeError("refusing unsafe service PID file")


def _pid(path: Path) -> int | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise RuntimeError("refusing symlinked service PID file") from error
        raise
    with os.fdopen(descriptor, "r", encoding="utf-8") as pid_file:
        _validate_pid_descriptor(pid_file.fileno())
        try:
            return int(pid_file.read().strip())
        except ValueError:
            return None


def _write_pid(path: Path, pid: int) -> None:
    try:
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise RuntimeError("refusing symlinked service PID file") from error
        raise
    try:
        _validate_pid_descriptor(descriptor)
        os.ftruncate(descriptor, 0)
        with os.fdopen(descriptor, "w", encoding="utf-8") as pid_file:
            descriptor = -1
            pid_file.write(f"{pid}\n")
    finally:
        if descriptor >= 0:
            os.close(descriptor)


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
    try:
        arguments = shlex.split(command)
    except ValueError:
        return False
    launcher_arguments = ["-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(PORT)]
    if (
        len(arguments) <= len(launcher_arguments)
        or arguments[-len(launcher_arguments) :] != launcher_arguments
    ):
        return False
    # macOS ps can leave spaces in argv[0] unquoted; the fixed suffix lets us recover it.
    executable = " ".join(arguments[: -len(launcher_arguments)])
    return Path(executable).name.lower().startswith("python")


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
    try:
        _write_pid(pid_path, process.pid)
    except BaseException:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        raise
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
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"service PID {process.pid} did not stop after SIGKILL") from error
    pid_path.unlink(missing_ok=True)
    raise RuntimeError(f"service did not become healthy; see {log}")


def _status_details(settings: Settings) -> tuple[str, bool]:
    with _operation_lock(settings):
        state = backup_state(settings)
        if state == "unknown":
            return "unknown", False
        if state == "stopped":
            return "stopped", False
        if _healthy():
            return "running", True
        return "running (unhealthy or shutting down)", False


def status(settings: Settings) -> bool:
    return _status_details(settings)[1]


def backup_state(settings: Settings) -> str:
    pid_path = _pid_path(settings)
    try:
        pid = _pid(pid_path)
    except (OSError, RuntimeError):
        return "unknown"
    if pid is None:
        try:
            pid_path.lstat()
        except FileNotFoundError:
            return "unknown" if _healthy() else "stopped"
        except OSError:
            return "unknown"
        return "unknown"
    if not _alive(pid):
        return "unknown" if _healthy() else "stopped"
    return "running" if _owns_service(pid) else "unknown"


def _backup_when_stopped(settings: Settings, archive: Path) -> None:
    state = backup_state(settings)
    if state != "stopped":
        raise RuntimeError(f"refusing backup while service state is {state}")
    from app.backup import backup

    # backup() takes the operation and instance locks itself and rechecks that it is offline.
    backup(settings, archive)


def stop(settings: Settings) -> bool:
    with _operation_lock(settings):
        return _stop(settings)


def _stop(settings: Settings) -> bool:
    pid_path = _pid_path(settings)
    pid = _pid(pid_path)
    if not pid:
        if _healthy():
            raise RuntimeError(
                f"{HOST}:{PORT} is healthy but has no verifiable service PID; "
                "refusing to stop an unowned process"
            )
        return False
    if not _alive(pid):
        pid_path.unlink(missing_ok=True)
        if _healthy():
            raise RuntimeError(
                f"{HOST}:{PORT} is healthy but its service PID is not alive; "
                "refusing to stop an unowned process"
            )
        return False
    if not _owns_service(pid):
        raise RuntimeError(
            f"service PID {pid} is unrelated or cannot be verified; refusing to signal it"
        )
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pid_path.unlink(missing_ok=True)
        if _healthy():
            raise RuntimeError(
                f"{HOST}:{PORT} is healthy but its service PID is not alive; "
                "refusing to stop an unowned process"
            )
        return False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _alive(pid):
            pid_path.unlink(missing_ok=True)
            return True
        time.sleep(0.1)
    raise RuntimeError(f"service PID {pid} did not stop after SIGTERM")


def main() -> None:
    import argparse

    global PORT
    parser = argparse.ArgumentParser(description="Manage the local QuantLab API service")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "status", "backup-state", "stop"):
        commands.add_parser(name)
    backup_parser = commands.add_parser("backup", help="create an offline data archive")
    backup_parser.add_argument("archive", type=Path)
    restore_parser = commands.add_parser("restore", help="restore an archive to a new directory")
    restore_parser.add_argument("archive", type=Path)
    restore_parser.add_argument("destination", type=Path)
    commands.add_parser("reset-data", help="remove all managed local data after confirmation")
    arguments = parser.parse_args()
    try:
        PORT = _configured_test_port()
    except ValueError as error:
        parser.error(str(error))
    command = arguments.command
    settings = Settings.from_env()
    try:
        if command == "start":
            print("running" if start(settings) else "already running")
        elif command == "status":
            state, healthy = _status_details(settings)
            print(state)
            raise SystemExit(0 if healthy else 1)
        elif command == "backup-state":
            state = backup_state(settings)
            print(state)
            raise SystemExit({"running": 0, "stopped": 1, "unknown": 2}[state])
        elif command == "stop":
            print("stopped" if stop(settings) else "already stopped")
        elif command == "backup":
            _backup_when_stopped(settings, arguments.archive)
            print(f"backup created: {arguments.archive}")
        elif command == "restore":
            from app.backup import restore

            restore(settings, arguments.archive, arguments.destination)
            print(f"restored to {arguments.destination}; set QUANTLAB_DATA_DIR to this directory")
        else:
            from app.backup import DATA_DIRS, ROOT_FILES, reset_data

            def confirm_reset(preview) -> bool:
                print(f"Data directory: {preview.data_directory}")
                print("Will remove the managed database and data areas:")
                print(f"  {', '.join(sorted(ROOT_FILES))}")
                print(f"  {', '.join(DATA_DIRS)}")
                print(f"Stored files: {preview.file_count} ({preview.byte_count:,} bytes)")
                print("This also removes local paper accounts, orders, and fills.")
                print(
                    "The app installation, Keychain credentials, and backups outside this "
                    "directory remain."
                )
                print('Type exactly "DELETE QUANTLAB DATA" to continue.')
                try:
                    return input("> ") == "DELETE QUANTLAB DATA"
                except EOFError:
                    return False

            result = reset_data(settings, confirm_reset)
            if result is None:
                print("reset cancelled; no managed data was removed")
            elif result.file_count == 0:
                print("no managed data files found; nothing removed")
            else:
                print(
                    f"removed {result.file_count} files ({result.byte_count:,} bytes) "
                    "from managed storage"
                )
                print("External backups and macOS Keychain credentials were left intact.")
    except (RuntimeError, OSError, zipfile.BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
