from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import Settings
from app.instance_lock import LockUnavailableError, advisory_lock

MANIFEST = "__quantlab_manifest__.json"
MAX_ARCHIVE_MEMBERS = 100_000
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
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


@contextmanager
def _offline(settings: Settings) -> Iterator[None]:
    try:
        with advisory_lock(settings.config_dir / "service-operation.lock", blocking=False):
            with advisory_lock(settings.config_dir / "instance.lock", blocking=False):
                yield
    except LockUnavailableError as error:
        raise RuntimeError("QuantLab must be stopped and idle before backup") from error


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


def _source_entries(root_fd: int) -> tuple[list[str], list[str]]:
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


def backup(settings: Settings, archive: Path) -> None:
    archive = archive.expanduser().resolve()
    data_dir = settings.data_dir.resolve()
    if _inside(archive, data_dir):
        raise RuntimeError("backup archive cannot be inside QUANTLAB_DATA_DIR")
    if archive.exists():
        raise FileExistsError(archive)
    if not archive.parent.is_dir():
        raise FileNotFoundError(archive.parent)

    with _offline(settings), _data_root(data_dir) as root_fd:
        files, directories = _source_entries(root_fd)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{archive.name}.", suffix=".tmp", dir=archive.parent
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                for directory in directories:
                    bundle.writestr(_zip_info(directory + "/", directory=True), b"")
                records: list[dict[str, object]] = []
                total_size = 0
                for name in files:
                    file_fd = _open_data_file(root_fd, name)
                    with os.fdopen(file_fd, "rb") as source:
                        before = os.fstat(source.fileno())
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
                manifest = json.dumps(
                    {"version": 1, "directories": directories, "files": records},
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
                if len(manifest) > MAX_MANIFEST_BYTES:
                    raise RuntimeError("backup manifest exceeds the 32 MiB limit")
                bundle.writestr(MANIFEST, manifest)
            os.link(temporary, archive)
        finally:
            temporary.unlink(missing_ok=True)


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


def restore(archive: Path, destination: Path) -> None:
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
    with zipfile.ZipFile(archive, "r") as bundle:
        files, directories = _validate_archive(bundle, shutil.disk_usage(parent).free)
        stage = Path(tempfile.mkdtemp(prefix=f".{destination.name}.restore-", dir=parent))
        try:
            for name in directories:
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
                            raise RuntimeError(f"archive member exceeds its declared size: {name}")
                        actual.update(chunk)
                        output.write(chunk)
                if actual_size != info.file_size or actual.hexdigest() != digest:
                    raise RuntimeError(f"SHA-256 or size mismatch for {name}")
            _rename_noreplace(stage, destination)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
