from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path


def refuse(message: str) -> None:
    raise SystemExit(f"Refusing to update app: {message}")


def main() -> None:
    if len(sys.argv) != 6 or sys.argv[5] not in {"0", "1"}:
        raise SystemExit(
            "usage: install_macos_copy.py SOURCE APP_DIR APPLICATIONS_DIR UV REQUIRE_MANIFEST"
        )
    source, app_dir, applications_dir = map(Path, sys.argv[1:4])
    uv_bin = sys.argv[4]
    release_manifest_required = sys.argv[5] == "1"
    source = source.resolve(strict=True)
    app_dir = Path(os.path.abspath(app_dir))
    applications_dir = Path(os.path.abspath(applications_dir))

    configured_data_dir = os.environ.get("QUANTLAB_DATA_DIR")
    if configured_data_dir and not Path(configured_data_dir).expanduser().is_absolute():
        refuse("QUANTLAB_DATA_DIR must be an absolute path")

    sys.path.insert(0, str(source / "apps/api"))
    from app.instance_lock import LockUnavailableError, advisory_lock

    try:
        home = Path(os.environ.get("HOME", str(Path.home()))).expanduser()
        if not home.is_absolute() or home.is_symlink():
            refuse(f"unsafe home directory: {home}")
        if configured_data_dir:
            data_dir = Path(os.path.abspath(Path(configured_data_dir).expanduser()))
        else:
            data_dir = Path(os.path.abspath(home / "Library/Application Support/QuantLab"))
        resolved_app_dir = app_dir.resolve()
        resolved_data_dir = data_dir.resolve()
        if resolved_data_dir == resolved_app_dir or resolved_data_dir.is_relative_to(
            resolved_app_dir
        ):
            refuse("service data directory must be outside the installed app directory")
        symlink = data_dir if data_dir.is_symlink() else None
        if data_dir.is_relative_to(home):
            current = home
            for component in data_dir.relative_to(home).parts:
                current /= component
                if current.is_symlink():
                    if (
                        sys.platform == "darwin"
                        and current in (Path("/var"), Path("/tmp"))
                        and current.resolve() == Path("/private") / current.name
                    ):
                        current = current.resolve()
                        continue
                    symlink = current
                    break
        else:
            current = Path(data_dir.anchor)
            for component in data_dir.parts[1:]:
                current /= component
                if current.is_symlink():
                    if (
                        sys.platform == "darwin"
                        and current in (Path("/var"), Path("/tmp"))
                        and current.resolve() == Path("/private") / current.name
                    ):
                        current = current.resolve()
                        continue
                    symlink = current
                    break
        if symlink:
            refuse(f"refusing symlinked data directory: {symlink}")
        config_dir = data_dir / "config"
        if config_dir.is_symlink():
            refuse(f"unsafe service configuration directory: {config_dir}")
        config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    except (OSError, RuntimeError) as error:
        refuse(f"cannot access service configuration: {error}")

    home = Path(os.environ.get("HOME", str(Path.home()))).expanduser().absolute()
    if (
        home.is_symlink()
        or not app_dir.is_relative_to(home)
        or not applications_dir.is_relative_to(home)
    ):
        refuse(f"unsafe app destination: {app_dir}")
    for destination in (app_dir, applications_dir):
        current = destination
        while current != home:
            if current.is_symlink():
                refuse(f"unsafe app destination: {current}")
            current = current.parent

    pid_file = config_dir / "service.pid"
    operation_lock = config_dir / "service-operation.lock"
    instance_lock = config_dir / "instance.lock"
    try:
        with advisory_lock(operation_lock), ExitStack() as locks:
            try:
                locks.enter_context(advisory_lock(instance_lock, blocking=False))
            except LockUnavailableError:
                refuse("the service is running; stop QuantLab first")

            if pid_file.is_symlink():
                refuse(f"unsafe service PID file: {pid_file}")
            if pid_file.exists():
                metadata = pid_file.stat()
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    refuse(f"indeterminate service PID file: {pid_file}")
                contents = pid_file.read_text(encoding="ascii").splitlines()
                if len(contents) != 1 or not contents[0].isdigit() or int(contents[0]) <= 0:
                    refuse(f"indeterminate service PID file: {pid_file}")
                try:
                    process_ids = subprocess.run(
                        ["ps", "-axo", "pid="],
                        check=True,
                        capture_output=True,
                        text=True,
                    ).stdout.split()
                except (OSError, subprocess.CalledProcessError) as error:
                    refuse(f"cannot verify service PID {contents[0]}: {error}")
                if contents[0] in process_ids:
                    refuse(f"service PID {contents[0]} is running; stop QuantLab first")

            app_dir.parent.mkdir(parents=True, exist_ok=True)
            if app_dir.exists() and not app_dir.is_dir():
                refuse(f"unsafe app destination: {app_dir}")
            backup_dir = app_dir.with_name(f".{app_dir.name}-previous-{os.getpid()}")
            if backup_dir.exists() or backup_dir.is_symlink():
                refuse(f"unsafe app backup destination: {backup_dir}")
            stage_dir = Path(tempfile.mkdtemp(prefix=".app-install-", dir=app_dir.parent))
            applications_dir_existed = applications_dir.exists()
            launcher_backup_dir = None
            launcher_snapshots = []
            publication_started = False
            app_published = False
            try:
                uv_environment = os.environ.copy()
                uv_environment.pop("UV_PROJECT_ENVIRONMENT", None)
                subprocess.run(
                    [
                        "rsync",
                        "-a",
                        "--delete",
                        "--exclude",
                        ".git",
                        "--exclude",
                        ".env",
                        "--exclude",
                        ".env.*",
                        "--exclude",
                        "/tools/uv",
                        "--exclude",
                        ".venv",
                        "--exclude",
                        "node_modules",
                        "--exclude",
                        ".next",
                        "--exclude",
                        ".pnpm-store",
                        "--exclude",
                        ".pytest_cache",
                        "--exclude",
                        ".ruff_cache",
                        "--exclude",
                        "__pycache__",
                        f"{source}/",
                        f"{stage_dir}/",
                    ],
                    check=True,
                )
                subprocess.run(
                    [uv_bin, "sync", "--locked", "--all-packages", "--no-dev"],
                    cwd=stage_dir,
                    check=True,
                    env=uv_environment,
                )
                if release_manifest_required:
                    subprocess.run(
                        [
                            str(stage_dir / ".venv/bin/python"),
                            "scripts/validate_macos_release_manifest.py",
                            "--installed-app",
                            ".",
                        ],
                        cwd=stage_dir,
                        check=True,
                    )
                elif (source / ".git").exists():
                    revision = subprocess.run(
                        ["git", "-C", str(source), "rev-parse", "HEAD"],
                        check=True,
                        capture_output=True,
                        text=True,
                    ).stdout.strip()
                    marker = stage_dir / "apps/web/out/quantlab-source-revision.txt"
                    if (
                        marker.is_symlink()
                        or not marker.is_file()
                        or marker.read_text() != f"{revision}\n"
                    ):
                        refuse("staged static frontend source revision does not match checkout")
                subprocess.run(
                    [
                        str(stage_dir / ".venv/bin/python"),
                        "scripts/validate_static_export.py",
                        "apps/web/out",
                    ],
                    cwd=stage_dir,
                    check=True,
                )
                applications_dir.mkdir(parents=True, exist_ok=True)
                launcher_targets = (
                    applications_dir / "QuantLab.command",
                    applications_dir / "QuantLab Stop.command",
                )
                for target in launcher_targets:
                    if target.is_symlink() or (target.exists() and not target.is_file()):
                        refuse(f"unsafe launcher destination: {target}")
                launcher_backup_dir = Path(
                    tempfile.mkdtemp(prefix=".quantlab-launcher-rollback-", dir=applications_dir)
                )
                for index, target in enumerate(launcher_targets):
                    snapshot = None
                    if target.exists():
                        snapshot = launcher_backup_dir / f"launcher-{index}"
                        shutil.copy2(target, snapshot)
                    launcher_snapshots.append((target, snapshot))

                publication_started = True
                if app_dir.exists():
                    os.replace(app_dir, backup_dir)
                try:
                    os.replace(stage_dir, app_dir)
                except BaseException:
                    if backup_dir.exists():
                        os.replace(backup_dir, app_dir)
                    raise
                app_published = True
                subprocess.run(
                    [
                        "install",
                        "-m",
                        "755",
                        str(app_dir / "scripts/QuantLab.command"),
                        str(launcher_targets[0]),
                    ],
                    check=True,
                )
                subprocess.run(
                    [
                        "install",
                        "-m",
                        "755",
                        str(app_dir / "scripts/QuantLab Stop.command"),
                        str(launcher_targets[1]),
                    ],
                    check=True,
                )
            except BaseException:
                if publication_started and backup_dir.exists():
                    if app_dir.exists():
                        os.replace(app_dir, stage_dir)
                    os.replace(backup_dir, app_dir)
                elif publication_started and app_published and app_dir.exists():
                    os.replace(app_dir, stage_dir)
                if publication_started:
                    for target, snapshot in reversed(launcher_snapshots):
                        if snapshot is None:
                            target.unlink(missing_ok=True)
                        elif snapshot.exists():
                            os.replace(snapshot, target)
                raise
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)
                if launcher_backup_dir is not None:
                    shutil.rmtree(launcher_backup_dir, ignore_errors=True)
                if not applications_dir_existed:
                    try:
                        applications_dir.rmdir()
                    except OSError:
                        pass
            if backup_dir.exists():
                try:
                    shutil.rmtree(backup_dir)
                except OSError as error:
                    print(
                        f"Installed QuantLab, but could not remove previous app backup "
                        f"{backup_dir}: {error}",
                        file=sys.stderr,
                    )
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        refuse(f"could not safely copy app files: {error}")


if __name__ == "__main__":
    main()
