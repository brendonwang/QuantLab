from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import secrets
import shutil
import stat
import struct
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterator

from app.config import Settings
from app.instance_lock import LockUnavailableError, advisory_lock

MANIFEST = "__quantlab_manifest__.json"
MAX_ARCHIVE_MEMBERS = 100_000
# shortcut: cap at 128 MiB; raise after larger archives pass compatibility tests.
MAX_CENTRAL_DIRECTORY_BYTES = 128 * 1024**2
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
CENTRAL_DIRECTORY_HEADER = struct.Struct("<4s4B4HL2L5H2L")
# shortcut: cap restores at 100 GiB; raise after larger archives get disk-space testing.
MAX_RESTORE_BYTES = 100 * 1024**3
DATA_DIRS = (
    "market-data",
    "models",
    "datasets",
    "experiments",
    "backtests",
    "reports",
    "exports",
    "imports",
    "logs",
)
ROOT_FILES = {"quantlab.db", "quantlab.db-wal", "quantlab.db-shm"}


@dataclass(frozen=True)
class ResetPreview:
    data_directory: Path
    file_count: int
    byte_count: int


@contextmanager
def _offline(settings: Settings) -> Iterator[None]:
    try:
        with advisory_lock(settings.config_dir / "service-operation.lock", blocking=False):
            with advisory_lock(settings.config_dir / "instance.lock", blocking=False):
                yield
    except LockUnavailableError as error:
        raise RuntimeError("QuantLab must be stopped and idle before this operation") from error


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _directory_flags() -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory_flag = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory_flag:
        raise RuntimeError("safe backup file opening is unavailable on this platform")
    return os.O_RDONLY | directory_flag | nofollow


def _open_absolute_directory(path: Path) -> int:
    if not path.is_absolute():
        raise ValueError("data directory must be absolute")
    flags = _directory_flags()
    directory_fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        return directory_fd
    except BaseException:
        os.close(directory_fd)
        raise


@contextmanager
def _data_root(path: Path) -> Iterator[int]:
    directory_fd = _open_absolute_directory(path)
    try:
        yield directory_fd
    finally:
        os.close(directory_fd)


def _filesystem_identity(descriptor: int) -> tuple[int, str | None]:
    device = os.fstat(descriptor).st_dev
    if not sys.platform.startswith("linux"):
        return device, None
    try:
        details = Path(f"/proc/self/fdinfo/{descriptor}").read_text(encoding="ascii")
    except OSError as error:
        raise RuntimeError("cannot verify mounted data boundaries") from error
    for line in details.splitlines():
        if line.startswith("mnt_id:"):
            return device, line.partition(":")[2].strip()
    raise RuntimeError("cannot verify mounted data boundaries")


def _require_same_filesystem(
    root_identity: tuple[int, str | None], descriptor: int, name: str
) -> None:
    identity = _filesystem_identity(descriptor)
    same_filesystem = (
        identity[1] == root_identity[1]
        if identity[1] is not None and root_identity[1] is not None
        else identity == root_identity
    )
    if not same_filesystem:
        raise RuntimeError(f"managed data crosses a mounted filesystem: {name}")


def _source_entries(
    root_fd: int,
    *,
    mount_identity: tuple[int, str | None] | None = None,
) -> tuple[list[str], list[str]]:
    files: list[str] = []
    directories: list[str] = []
    names: set[str] = set()
    directory_flags = _directory_flags()

    def register(name: str) -> None:
        key = name.casefold()
        if key in names:
            raise RuntimeError(f"duplicate or case-colliding source path: {name}")
        names.add(key)
        if len(names) + 1 > MAX_ARCHIVE_MEMBERS:
            raise RuntimeError("backup contains too many files and directories")

    def walk(directory_fd: int, name: str) -> None:
        name = _validate_name(name, directory=False)
        register(name)
        for child in sorted(os.listdir(directory_fd)):
            child_name = _validate_name(f"{name}/{child}", directory=False)
            info = os.stat(child, dir_fd=directory_fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child_fd = os.open(
                    child,
                    directory_flags,
                    dir_fd=directory_fd,
                )
                try:
                    opened = os.fstat(child_fd)
                    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        raise RuntimeError(f"source changed during backup: {child_name}")
                    if mount_identity is not None:
                        _require_same_filesystem(mount_identity, child_fd, child_name)
                    directories.append(child_name)
                    walk(child_fd, child_name)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(info.st_mode):
                register(child_name)
                files.append(child_name)
            else:
                raise RuntimeError(f"cannot back up non-regular data: {child_name}")

    for name in sorted(ROOT_FILES):
        try:
            info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f"expected a regular database file: {name}")
        files.append(name)
        register(name)
    for name in DATA_DIRS:
        try:
            info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise RuntimeError(f"expected a storage directory: {name}")
        directory_fd = os.open(name, directory_flags, dir_fd=root_fd)
        try:
            opened = os.fstat(directory_fd)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                raise RuntimeError(f"source changed during backup: {name}")
            if mount_identity is not None:
                _require_same_filesystem(mount_identity, directory_fd, name)
            directories.append(name)
            walk(directory_fd, name)
        finally:
            os.close(directory_fd)
    return sorted(files), sorted(directories)


def _open_data_file(root_fd: int, name: str) -> int:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory_flag = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory_flag:
        raise RuntimeError("safe backup file opening is unavailable on this platform")
    directory_fd = os.dup(root_fd)
    try:
        parts = name.split("/")
        for part in parts[:-1]:
            next_fd = os.open(
                part,
                os.O_RDONLY | directory_flag | nofollow,
                dir_fd=directory_fd,
            )
            os.close(directory_fd)
            directory_fd = next_fd
        file_fd = os.open(parts[-1], os.O_RDONLY | nofollow, dir_fd=directory_fd)
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            os.close(file_fd)
            raise RuntimeError(f"cannot back up non-regular data: {name}")
        return file_fd
    finally:
        os.close(directory_fd)


def _open_data_directory(root_fd: int, name: str) -> int:
    directory_fd = os.dup(root_fd)
    try:
        for part in name.split("/"):
            next_fd = os.open(part, _directory_flags(), dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        result_fd = directory_fd
        directory_fd = -1
        return result_fd
    finally:
        if directory_fd >= 0:
            os.close(directory_fd)


def _sync_restored_tree(stage: Path, directories: list[str]) -> None:
    root_fd = _open_absolute_directory(stage)
    try:
        for name in sorted(directories, key=lambda path: path.count("/"), reverse=True):
            directory_fd = _open_data_directory(root_fd, name)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        os.fsync(root_fd)
    finally:
        os.close(root_fd)


def _snapshot_managed_entries(
    root_fd: int, root_identity: tuple[int, str | None]
) -> tuple[list[str], list[str], tuple[tuple[object, ...], ...]]:
    files, directories = _source_entries(root_fd, mount_identity=root_identity)
    snapshots: list[tuple[object, ...]] = []
    for name in directories:
        directory_fd = _open_data_directory(root_fd, name)
        try:
            info = os.fstat(directory_fd)
            _require_same_filesystem(root_identity, directory_fd, name)
            snapshots.append(
                (
                    "directory",
                    name,
                    info.st_dev,
                    info.st_ino,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
            )
        finally:
            os.close(directory_fd)
    for name in files:
        file_fd = _open_data_file(root_fd, name)
        try:
            info = os.fstat(file_fd)
            if info.st_nlink != 1:
                raise RuntimeError(f"managed data file is hard-linked: {name}")
            _require_same_filesystem(root_identity, file_fd, name)
            snapshots.append(
                (
                    "file",
                    name,
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_nlink,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
            )
        finally:
            os.close(file_fd)
    return files, directories, tuple(snapshots)


def _assert_root_unchanged(path: Path, root_fd: int, root_identity: tuple[int, str | None]) -> None:
    reopened_fd = _open_absolute_directory(path)
    try:
        original = os.fstat(root_fd)
        reopened = os.fstat(reopened_fd)
        if (original.st_dev, original.st_ino) != (
            reopened.st_dev,
            reopened.st_ino,
        ) or _filesystem_identity(reopened_fd) != root_identity:
            raise RuntimeError("managed data directory changed during reset confirmation")
    finally:
        os.close(reopened_fd)


def _remove_directory_contents(
    directory_fd: int, prefix: str, root_identity: tuple[int, str | None]
) -> None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow:
        raise RuntimeError("safe data removal is unavailable on this platform")
    for name in sorted(os.listdir(directory_fd)):
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        entry = f"{prefix}/{name}"
        if stat.S_ISDIR(info.st_mode):
            child_fd = os.open(name, _directory_flags(), dir_fd=directory_fd)
            try:
                opened = os.fstat(child_fd)
                if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                    raise RuntimeError(f"managed data changed during reset: {entry}")
                _require_same_filesystem(root_identity, child_fd, entry)
                _remove_directory_contents(child_fd, entry, root_identity)
            finally:
                os.close(child_fd)
            current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise RuntimeError(f"managed data changed during reset: {entry}")
            os.rmdir(name, dir_fd=directory_fd)
            continue

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f"managed data contains a non-regular file: {entry}")
        file_fd = os.open(name, os.O_RDONLY | nofollow, dir_fd=directory_fd)
        try:
            opened = os.fstat(file_fd)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or opened.st_nlink != 1:
                raise RuntimeError(f"managed data changed or is hard-linked: {entry}")
            _require_same_filesystem(root_identity, file_fd, entry)
        finally:
            os.close(file_fd)
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or current.st_nlink != 1:
            raise RuntimeError(f"managed data changed or is hard-linked: {entry}")
        os.unlink(name, dir_fd=directory_fd)


def _remove_managed_directory(
    root_fd: int, name: str, root_identity: tuple[int, str | None]
) -> None:
    try:
        info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode):
        raise RuntimeError(f"managed storage path is not a directory: {name}")
    directory_fd = os.open(name, _directory_flags(), dir_fd=root_fd)
    try:
        opened = os.fstat(directory_fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise RuntimeError(f"managed data changed during reset: {name}")
        _require_same_filesystem(root_identity, directory_fd, name)
        _remove_directory_contents(directory_fd, name, root_identity)
    finally:
        os.close(directory_fd)
    current = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
        raise RuntimeError(f"managed data changed during reset: {name}")
    os.rmdir(name, dir_fd=root_fd)


def _remove_managed_file(root_fd: int, name: str, root_identity: tuple[int, str | None]) -> None:
    try:
        info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"managed database path is not a regular file: {name}")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow:
        raise RuntimeError("safe data removal is unavailable on this platform")
    file_fd = os.open(name, os.O_RDONLY | nofollow, dir_fd=root_fd)
    try:
        opened = os.fstat(file_fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or opened.st_nlink != 1:
            raise RuntimeError(f"managed database file changed or is hard-linked: {name}")
        _require_same_filesystem(root_identity, file_fd, name)
    finally:
        os.close(file_fd)
    current = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or current.st_nlink != 1:
        raise RuntimeError(f"managed database file changed or is hard-linked: {name}")
    os.unlink(name, dir_fd=root_fd)


def reset_data(settings: Settings, confirm: Callable[[ResetPreview], bool]) -> ResetPreview | None:
    """Remove every app-managed data area after offline validation and explicit confirmation."""
    configured_directory = settings.configured_data_dir or settings.data_dir
    if configured_directory.is_symlink():
        raise RuntimeError("configured data directory cannot be a symlink")
    settings.validate_data_dir_path()
    data_directory = settings.data_dir.resolve()
    try:
        root_fd = _open_absolute_directory(data_directory)
    except FileNotFoundError:
        return ResetPreview(data_directory, 0, 0)
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise RuntimeError(
                "configured data path contains a symlink or non-directory"
            ) from error
        raise
    try:
        root_identity = _filesystem_identity(root_fd)
        with _offline(settings):
            files, directories, snapshot = _snapshot_managed_entries(root_fd, root_identity)
            total_bytes = 0
            for entry in snapshot:
                if entry[0] == "file":
                    total_bytes += int(entry[4])
            preview = ResetPreview(data_directory, len(files), total_bytes)
            if not files or not confirm(preview):
                return None if files else preview
            _assert_root_unchanged(data_directory, root_fd, root_identity)
            if _snapshot_managed_entries(root_fd, root_identity) != (
                files,
                directories,
                snapshot,
            ):
                raise RuntimeError("managed data changed during reset confirmation")

            for name in DATA_DIRS:
                if name in directories:
                    _remove_managed_directory(root_fd, name, root_identity)
            for name in ("quantlab.db-wal", "quantlab.db-shm", "quantlab.db"):
                if name in files:
                    _remove_managed_file(root_fd, name, root_identity)
            return preview
    finally:
        os.close(root_fd)


def backup(settings: Settings, archive: Path) -> None:
    configured_data_dir = settings.configured_data_dir or settings.data_dir
    if configured_data_dir.is_symlink():
        raise RuntimeError("configured data directory cannot be a symlink")
    settings.validate_data_dir_path()
    archive = archive.expanduser().absolute()
    if archive.is_symlink():
        raise RuntimeError("backup archive cannot be a symlink")
    archive = archive.parent.resolve() / archive.name
    data_dir = settings.data_dir.resolve()
    if _inside(archive, data_dir):
        raise RuntimeError("backup archive cannot be inside QUANTLAB_DATA_DIR")
    if archive.exists():
        raise FileExistsError(archive)
    if not archive.parent.is_dir():
        raise FileNotFoundError(archive.parent)

    with _offline(settings), _data_root(data_dir) as root_fd:
        root_identity = _filesystem_identity(root_fd)
        files, directories, source_snapshot = _snapshot_managed_entries(root_fd, root_identity)
        parent_fd = _open_absolute_directory(archive.parent)
        staging_directory = None
        staging_created = False
        staging_fd = None
        try:
            while True:
                staging_directory = f".{archive.name}.{secrets.token_hex(8)}.tmp"
                try:
                    os.mkdir(staging_directory, 0o700, dir_fd=parent_fd)
                    staging_created = True
                    break
                except FileExistsError:
                    continue
            staging_fd = os.open(staging_directory, _directory_flags(), dir_fd=parent_fd)
            os.fchmod(staging_fd, 0o700)
            fd = os.open(
                "archive.zip",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=staging_fd,
            )
            with os.fdopen(fd, "w+b") as archive_file:
                original = os.fstat(archive_file.fileno())
                with zipfile.ZipFile(archive_file, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                    for directory in directories:
                        bundle.writestr(_zip_info(directory + "/", directory=True), b"")
                    records: list[dict[str, object]] = []
                    total_size = 0
                    for name in files:
                        file_fd = _open_data_file(root_fd, name)
                        with os.fdopen(file_fd, "rb") as source:
                            before = os.fstat(source.fileno())
                            if before.st_nlink != 1:
                                raise RuntimeError(f"managed data file is hard-linked: {name}")
                            _require_same_filesystem(root_identity, source.fileno(), name)
                            digest = hashlib.sha256()
                            size = 0
                            with bundle.open(_zip_info(name), "w") as output:
                                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                                    size += len(chunk)
                                    total_size += len(chunk)
                                    if total_size > MAX_RESTORE_BYTES:
                                        raise RuntimeError(
                                            "backup data exceeds the 100 GiB restore limit"
                                        )
                                    digest.update(chunk)
                                    output.write(chunk)
                            after = os.fstat(source.fileno())
                        if (
                            size != before.st_size
                            or before.st_ino != after.st_ino
                            or before.st_size != after.st_size
                            or before.st_mtime_ns != after.st_mtime_ns
                            or before.st_ctime_ns != after.st_ctime_ns
                        ):
                            raise RuntimeError(f"source changed during backup: {name}")
                        records.append({"path": name, "sha256": digest.hexdigest(), "size": size})
                    if _snapshot_managed_entries(root_fd, root_identity) != (
                        files,
                        directories,
                        source_snapshot,
                    ):
                        raise RuntimeError("managed data changed during backup")
                    manifest = json.dumps(
                        {"version": 1, "directories": directories, "files": records},
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                    if len(manifest) > MAX_MANIFEST_BYTES:
                        raise RuntimeError("backup manifest exceeds the 32 MiB limit")
                    bundle.writestr(MANIFEST, manifest)
                archive_file.flush()
                os.fsync(archive_file.fileno())
                staged = os.stat("archive.zip", dir_fd=staging_fd, follow_symlinks=False)
                current = os.fstat(archive_file.fileno())
                if (staged.st_dev, staged.st_ino) != (original.st_dev, original.st_ino) or (
                    current.st_dev,
                    current.st_ino,
                ) != (original.st_dev, original.st_ino):
                    raise RuntimeError("backup staging file changed before publication")
            os.link(
                "archive.zip",
                archive.name,
                src_dir_fd=staging_fd,
                dst_dir_fd=parent_fd,
                follow_symlinks=False,
            )
            os.fsync(parent_fd)
        finally:
            try:
                if staging_fd is not None:
                    try:
                        os.unlink("archive.zip", dir_fd=staging_fd)
                    except FileNotFoundError:
                        pass
                    finally:
                        os.close(staging_fd)
                if staging_created:
                    os.rmdir(staging_directory, dir_fd=parent_fd)
            finally:
                os.close(parent_fd)


def _zip_info(name: str, *, directory: bool = False) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.external_attr = ((stat.S_IFDIR if directory else stat.S_IFREG) | 0o755) << 16
    info.compress_type = zipfile.ZIP_STORED if directory else zipfile.ZIP_DEFLATED
    if directory:
        info.external_attr |= 0x10
    return info


def _regular_or_directory(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    kind = stat.S_IFMT(mode)
    return kind in (0, stat.S_IFREG if not info.is_dir() else stat.S_IFDIR)


def _validate_name(name: str, *, directory: bool) -> str:
    if "\\" in name or name.startswith("/") or "\x00" in name:
        raise RuntimeError(f"unsafe archive member: {name!r}")
    normalized = name[:-1] if directory and name.endswith("/") else name
    parts = normalized.split("/")
    if not normalized or any(part in ("", ".", "..") for part in parts):
        raise RuntimeError(f"unsafe archive member: {name!r}")
    if parts[0] not in ROOT_FILES and parts[0] not in DATA_DIRS:
        raise RuntimeError(f"unexpected archive member: {name!r}")
    if parts[0] in ROOT_FILES and len(parts) != 1:
        raise RuntimeError(f"unexpected archive member: {name!r}")
    return normalized


def _manifest_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError(f"duplicate manifest key: {key}")
        result[key] = value
    return result


def _validate_archive(
    bundle: zipfile.ZipFile,
    available_bytes: int,
) -> tuple[list[tuple[zipfile.ZipInfo, str, str]], list[str]]:
    infos = bundle.infolist()
    if len(infos) > MAX_ARCHIVE_MEMBERS:
        raise RuntimeError("archive contains too many files and directories")
    names: dict[str, zipfile.ZipInfo] = {}
    folded: set[str] = set()
    manifest_info = None
    for info in infos:
        if info.filename == MANIFEST:
            if manifest_info is not None:
                raise RuntimeError("duplicate archive manifest")
            manifest_info = info
            continue
        name = _validate_name(info.filename, directory=info.is_dir())
        if not _regular_or_directory(info):
            raise RuntimeError(f"archive member is not a regular file or directory: {name}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise RuntimeError(f"unsupported archive compression for: {name}")
        if info.is_dir() and (info.file_size != 0 or info.compress_size != 0):
            raise RuntimeError(f"archive directory contains data: {name}")
        if len(name.split("/")) == 1 and (
            (name in ROOT_FILES and info.is_dir()) or (name in DATA_DIRS and not info.is_dir())
        ):
            raise RuntimeError(f"archive member has the wrong storage type: {name}")
        key = name.casefold()
        if key in folded:
            raise RuntimeError(f"duplicate or case-colliding archive member: {name}")
        folded.add(key)
        names[name] = info
    if manifest_info is None or manifest_info.is_dir() or not _regular_or_directory(manifest_info):
        raise RuntimeError("archive manifest is missing or invalid")
    if manifest_info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise RuntimeError("unsupported archive compression for manifest")
    if manifest_info.file_size > MAX_MANIFEST_BYTES:
        raise RuntimeError("archive manifest exceeds the 32 MiB limit")
    try:
        with bundle.open(manifest_info) as stream:
            manifest_bytes = stream.read(MAX_MANIFEST_BYTES + 1)
        if (
            len(manifest_bytes) > MAX_MANIFEST_BYTES
            or len(manifest_bytes) != manifest_info.file_size
        ):
            raise RuntimeError("archive manifest exceeds the 32 MiB limit")
        manifest = json.loads(manifest_bytes, object_pairs_hook=_manifest_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("archive manifest is invalid") from error
    if (
        not isinstance(manifest, dict)
        or manifest.keys() != {"version", "directories", "files"}
        or not isinstance(manifest["version"], int)
        or isinstance(manifest["version"], bool)
        or manifest["version"] != 1
    ):
        raise RuntimeError("archive manifest has an unsupported format")
    if not isinstance(manifest["directories"], list) or not isinstance(manifest["files"], list):
        raise RuntimeError("archive manifest is invalid")

    declared_dirs: set[str] = set()
    declared_folded: set[str] = set()
    for name in manifest["directories"]:
        if not isinstance(name, str):
            raise RuntimeError("archive manifest contains an invalid directory")
        normalized = _validate_name(name, directory=False)
        folded_name = normalized.casefold()
        if folded_name in declared_folded:
            raise RuntimeError(f"duplicate or case-colliding manifest path: {normalized}")
        declared_dirs.add(normalized)
        declared_folded.add(folded_name)
        info = names.get(normalized)
        if info is None or not info.is_dir():
            raise RuntimeError(f"manifest directory is missing: {normalized}")

    declared_files: list[tuple[zipfile.ZipInfo, str, str]] = []
    declared_names = set(declared_dirs)
    total_size = 0
    for record in manifest["files"]:
        if not isinstance(record, dict) or record.keys() != {"path", "sha256", "size"}:
            raise RuntimeError("archive manifest contains an invalid file record")
        name, digest, size = record["path"], record["sha256"], record["size"]
        if (
            not isinstance(name, str)
            or not isinstance(digest, str)
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
        ):
            raise RuntimeError("archive manifest contains an invalid file record")
        normalized = _validate_name(name, directory=False)
        folded_name = normalized.casefold()
        if folded_name in declared_folded:
            raise RuntimeError(f"duplicate or case-colliding manifest path: {normalized}")
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise RuntimeError(f"invalid SHA-256 digest for {normalized}")
        info = names.get(normalized)
        if info is None or info.is_dir() or info.file_size != size:
            raise RuntimeError(f"manifest file is missing or has the wrong size: {normalized}")
        total_size += size
        if size > MAX_RESTORE_BYTES or total_size > MAX_RESTORE_BYTES:
            raise RuntimeError("archive data exceeds the 100 GiB restore limit")
        declared_names.add(normalized)
        declared_folded.add(folded_name)
        declared_files.append((info, normalized, digest))
    if declared_names != set(names):
        raise RuntimeError("archive contains members not listed in its manifest")
    if total_size > available_bytes:
        raise RuntimeError("not enough free disk space to restore this archive")
    for info, name, digest in declared_files:
        actual = hashlib.sha256()
        actual_size = 0
        with bundle.open(info) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                actual_size += len(chunk)
                if actual_size > info.file_size or actual_size > MAX_RESTORE_BYTES:
                    raise RuntimeError(f"archive member exceeds its declared size: {name}")
                actual.update(chunk)
        if actual_size != info.file_size or actual.hexdigest() != digest:
            raise RuntimeError(f"SHA-256 or size mismatch for {name}")
    return declared_files, sorted(declared_dirs, key=lambda path: path.count("/"))


def _zip64_directory(stream: BinaryIO, end_offset: int, standard: tuple) -> tuple | None:
    locator_offset = end_offset - 20
    if locator_offset < 56:
        return None
    stream.seek(locator_offset)
    locator = stream.read(20)
    if len(locator) != 20 or not locator.startswith(b"PK\x06\x07"):
        return None

    zip64_end_offset = locator_offset - 56
    stream.seek(zip64_end_offset)
    record = stream.read(56)
    if len(record) != 56 or not record.startswith(b"PK\x06\x06"):
        return None
    _, locator_disk, zip64_offset, disk_count = struct.unpack("<4sIQI", locator)
    if locator_disk or disk_count != 1:
        return None
    (
        _,
        record_size,
        _,
        _,
        disk_number,
        directory_disk,
        disk_entries,
        total_entries,
        directory_size,
        directory_offset,
    ) = struct.unpack("<4sQ2H2I4Q", record)
    if record_size != 44:
        return None
    if disk_number or directory_disk or disk_entries != total_entries:
        return None

    standard_sentinels = (0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    zip64_values = (disk_entries, total_entries, directory_size, directory_offset)
    if any(
        value != sentinel and value != actual
        for value, sentinel, actual in zip(standard, standard_sentinels, zip64_values)
    ):
        return None
    concat = zip64_end_offset - directory_size - directory_offset
    if concat < 0 or zip64_offset + concat != zip64_end_offset:
        return None
    return total_entries, directory_size, directory_offset, concat, zip64_end_offset


def _count_central_directory_entries(stream: BinaryIO, start: int, size: int) -> int:
    end = start + size
    stream.seek(start)
    count = 0
    while stream.tell() < end:
        if end - stream.tell() < CENTRAL_DIRECTORY_HEADER.size:
            raise RuntimeError("backup archive has an invalid central directory")
        header = stream.read(CENTRAL_DIRECTORY_HEADER.size)
        if len(header) != CENTRAL_DIRECTORY_HEADER.size:
            raise RuntimeError("backup archive has an invalid central directory")
        fields = CENTRAL_DIRECTORY_HEADER.unpack(header)
        if fields[0] != b"PK\x01\x02":
            raise RuntimeError("backup archive has an invalid central directory")
        if fields[15]:
            raise RuntimeError("multi-disk backup archives are not supported")
        variable_size = sum(fields[12:15])
        if stream.tell() + variable_size > end:
            raise RuntimeError("backup archive has invalid central-directory offsets")
        stream.seek(variable_size, os.SEEK_CUR)
        count += 1
        if count > MAX_ARCHIVE_MEMBERS:
            raise RuntimeError("archive contains too many files and directories")
    return count


def _preflight_archive(stream: BinaryIO) -> int | None:
    file_size = stream.seek(0, os.SEEK_END)
    tail_size = min(file_size, 22 + 0xFFFF)
    stream.seek(file_size - tail_size)
    tail = stream.read(tail_size)
    tail_offset = tail.rfind(b"PK\x05\x06")
    if tail_offset < 0 or tail_offset + 22 > len(tail):
        raise RuntimeError("backup archive has no valid end record")
    comment_size = struct.unpack_from("<H", tail, tail_offset + 20)[0]
    if tail_offset + 22 + comment_size != len(tail):
        raise RuntimeError("backup archive has no valid end record")

    end_offset = file_size - tail_size + tail_offset
    (
        _,
        disk_number,
        directory_disk,
        disk_entries,
        total_entries,
        directory_size,
        directory_offset,
        _,
    ) = struct.unpack_from("<4s4H2IH", tail, tail_offset)
    if disk_number or directory_disk or (
        disk_entries != total_entries and not (disk_entries == total_entries == 0xFFFF)
    ):
        raise RuntimeError("multi-disk backup archives are not supported")

    locator_offset = end_offset - 20
    has_locator = False
    if locator_offset >= 0:
        stream.seek(locator_offset)
        has_locator = stream.read(4) == b"PK\x06\x07"
    zip64 = _zip64_directory(
        stream,
        end_offset,
        (disk_entries, total_entries, directory_size, directory_offset),
    )
    needs_zip64 = any(
        (value == sentinel)
        for value, sentinel in zip(
            (disk_entries, total_entries, directory_size, directory_offset),
            (0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
        )
    )
    if needs_zip64 and zip64 is None:
        raise RuntimeError("backup archive has invalid or missing ZIP64 metadata")
    hide_locator_offset = locator_offset if zip64 is None and has_locator else None
    if zip64 is None:
        total_entries = disk_entries
        concat = end_offset - directory_size - directory_offset
        if concat < 0:
            raise RuntimeError("backup archive has invalid central-directory offsets")
        directory_start = directory_offset + concat
        metadata_offset = end_offset
    else:
        total_entries, directory_size, directory_offset, concat, metadata_offset = zip64
        directory_start = directory_offset + concat

    if total_entries > MAX_ARCHIVE_MEMBERS:
        raise RuntimeError("archive contains too many files and directories")
    if directory_size > MAX_CENTRAL_DIRECTORY_BYTES:
        raise RuntimeError("archive central directory exceeds its size limit")
    if directory_start < 0 or directory_start + directory_size != metadata_offset:
        raise RuntimeError("backup archive has invalid central-directory offsets")
    if _count_central_directory_entries(stream, directory_start, directory_size) != total_entries:
        raise RuntimeError("archive entry count does not match its end record")
    return hide_locator_offset


class _ClassicZipStream:
    def __init__(self, stream: BinaryIO, locator_offset: int) -> None:
        self._stream = stream
        self._locator_offset = locator_offset
        self.name = getattr(stream, "name", None)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self._stream.seek(offset, whence)

    def tell(self) -> int:
        return self._stream.tell()

    def seekable(self) -> bool:
        return self._stream.seekable()

    def read(self, size: int = -1) -> bytes:
        start = self._stream.tell()
        data = bytearray(self._stream.read(size))
        if start == self._locator_offset and size == 20 and data.startswith(b"PK\x06\x07"):
            data[:4] = b"\0" * 4
        return bytes(data)


@contextmanager
def _open_backup_archive(path: Path) -> Iterator[zipfile.ZipFile]:
    with path.open("rb") as stream:
        hide_locator_offset = _preflight_archive(stream)
        stream.seek(0)
        archive_stream = (
            _ClassicZipStream(stream, hide_locator_offset)
            if hide_locator_offset is not None
            else stream
        )
        with zipfile.ZipFile(archive_stream, "r") as bundle:
            yield bundle


def _rename_noreplace(source: Path, destination: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if hasattr(libc, "renameat2"):
        rename = libc.renameat2
        flags = 1  # RENAME_NOREPLACE
        old_dir = new_dir = -100  # AT_FDCWD
    elif hasattr(libc, "renameatx_np"):
        rename = libc.renameatx_np
        flags = 4  # RENAME_EXCL
        old_dir = new_dir = -2  # AT_FDCWD
    else:
        raise RuntimeError("atomic no-overwrite directory publication is unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    result = rename(old_dir, os.fsencode(source), new_dir, os.fsencode(destination), flags)
    if result != 0:
        error = ctypes.get_errno()
        if error == errno.EEXIST:
            raise FileExistsError(destination)
        raise OSError(error, os.strerror(error), destination)


def restore(settings: Settings, archive: Path, destination: Path) -> None:
    with _offline(settings):
        archive = archive.expanduser().absolute()
        destination = destination.expanduser().absolute()
        if destination.exists():
            raise FileExistsError(destination)
        parent = destination.parent.resolve(strict=True)
        if not parent.is_dir():
            raise NotADirectoryError(parent)
        destination = parent / destination.name
        if not stat.S_ISREG(archive.lstat().st_mode):
            raise RuntimeError("backup archive must be a regular file")
        with _open_backup_archive(archive) as bundle:
            files, directories = _validate_archive(bundle, shutil.disk_usage(parent).free)
            stage = Path(tempfile.mkdtemp(prefix=f".{destination.name}.restore-", dir=parent))
            try:
                restore_directories = set(directories)
                for name in directories:
                    parent_name = name.rpartition("/")[0]
                    while parent_name:
                        restore_directories.add(parent_name)
                        parent_name = parent_name.rpartition("/")[0]
                for _, name, _ in files:
                    parent_name = name.rpartition("/")[0]
                    while parent_name:
                        restore_directories.add(parent_name)
                        parent_name = parent_name.rpartition("/")[0]
                ordered_directories = sorted(restore_directories, key=lambda path: path.count("/"))
                for name in ordered_directories:
                    (stage / name).mkdir(parents=True, exist_ok=True)
                for info, name, digest in files:
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(info) as source, target.open("xb") as output:
                        actual = hashlib.sha256()
                        actual_size = 0
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            actual_size += len(chunk)
                            if actual_size > info.file_size or actual_size > MAX_RESTORE_BYTES:
                                raise RuntimeError(
                                    f"archive member exceeds its declared size: {name}"
                                )
                            actual.update(chunk)
                            output.write(chunk)
                        if actual_size != info.file_size or actual.hexdigest() != digest:
                            raise RuntimeError(f"SHA-256 or size mismatch for {name}")
                        output.flush()
                        os.fsync(output.fileno())
                _sync_restored_tree(stage, ordered_directories)
                _rename_noreplace(stage, destination)
                parent_fd = _open_absolute_directory(parent)
                try:
                    try:
                        os.fsync(parent_fd)
                    except OSError as error:
                        raise RuntimeError(
                            "restore was published, but the destination directory could not "
                            "be synced; inspect it before retrying"
                        ) from error
                finally:
                    os.close(parent_fd)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
