from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

UV_VERSION = "0.11.14"
SOURCE_REVISION_MARKER = "quantlab-source-revision.txt"
EXCLUDED_PARTS = {
    ".git",
    ".next",
    ".pnpm-store",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
}


def run(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def blocked_path(path: PurePosixPath) -> bool:
    return any(
        part in EXCLUDED_PARTS
        or (part.startswith(".env") and not (index == 0 and part == ".env.example"))
        for index, part in enumerate(path.parts)
    )


def add_file(archive: tarfile.TarFile, root: Path, path: Path, mtime: int) -> None:
    relative = path.relative_to(root).as_posix()
    info = tarfile.TarInfo(f"QuantLab/{relative}")
    info.size = path.stat().st_size
    info.mode = stat.S_IMODE(path.stat().st_mode)
    info.mtime = mtime
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    with path.open("rb") as source:
        archive.addfile(info, source)


def validate_package(stage: Path, package: Path) -> None:
    expected = {}
    for path in stage.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"staging directory contains a symlink: {path.relative_to(stage)}")
        relative = path.relative_to(stage).as_posix()
        if path.is_dir():
            expected[f"QuantLab/{relative}/"] = ("directory", 0, None)
        elif path.is_file():
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    digest.update(chunk)
            expected[f"QuantLab/{relative}"] = ("file", size, digest.digest())
        else:
            raise ValueError(f"staging directory contains an unsupported entry: {relative}")

    seen = set()
    with gzip.open(package, "rb") as compressed:
        with tarfile.open(fileobj=compressed, mode="r|") as archive:
            for member in archive:
                if member.isdir():
                    kind = "directory"
                elif member.isfile():
                    kind = "file"
                else:
                    raise ValueError(f"package contains an unsupported entry: {member.name}")

                if kind == "file" and member.name.endswith("/"):
                    raise ValueError(f"package entry has an invalid path: {member.name}")
                relative = (
                    member.name[:-1]
                    if kind == "directory" and member.name.endswith("/")
                    else member.name
                )
                path = PurePosixPath(relative)
                if (
                    path.is_absolute()
                    or path.as_posix() != relative
                    or len(path.parts) < 2
                    or path.parts[0] != "QuantLab"
                    or any(part in ("", ".", "..") for part in path.parts)
                ):
                    raise ValueError(f"package entry has an unsafe path: {member.name}")

                name = relative + ("/" if kind == "directory" else "")
                if name in seen:
                    raise ValueError(f"package contains a duplicate entry: {name}")
                seen.add(name)
                staged = expected.get(name)
                if staged is None or staged[0] != kind:
                    raise ValueError(f"package entry does not match staging directory: {name}")
                if member.size != staged[1]:
                    raise ValueError(f"package entry has an unexpected size: {name}")
                if kind == "file":
                    packaged_digest = hashlib.sha256()
                    packaged_size = 0
                    source = archive.extractfile(member)
                    if source is None:
                        raise ValueError(f"cannot read package entry: {name}")
                    with source:
                        while chunk := source.read(1024 * 1024):
                            packaged_size += len(chunk)
                            packaged_digest.update(chunk)
                    if packaged_size != staged[1] or packaged_digest.digest() != staged[2]:
                        raise ValueError(
                            f"package entry content differs from staging directory: {name}"
                        )

        while compressed.read(1024 * 1024):
            pass

    if seen != set(expected):
        raise ValueError("package entries do not match staged files and directories")


def write_package(stage: Path, output: Path, source_date: int) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=output.parent
    )
    temporary_output = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as compressed:
            with gzip.GzipFile(
                fileobj=compressed, filename="", mode="wb", mtime=0, compresslevel=9
            ) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as archive:
                    for path in sorted(stage.rglob("*")):
                        if path.is_dir():
                            relative = path.relative_to(stage).as_posix()
                            info = tarfile.TarInfo(f"QuantLab/{relative}/")
                            info.type = tarfile.DIRTYPE
                            info.mode = 0o755
                            info.mtime = source_date
                            info.uid = info.gid = 0
                            info.uname = info.gname = ""
                            archive.addfile(info)
                        else:
                            add_file(archive, stage, path, source_date)
        validate_package(stage, temporary_output)
        temporary_output.replace(output)
    finally:
        temporary_output.unlink(missing_ok=True)


def archive_source(root: Path, revision: str) -> bytes:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "archive",
            "--format=tar",
            revision,
            ".",
            ":(top,exclude)artifacts",
        ],
        check=True,
        capture_output=True,
    ).stdout


def matches_source_revision(static_export: Path, revision: str) -> bool:
    marker = static_export / SOURCE_REVISION_MARKER
    return (
        not marker.is_symlink()
        and marker.is_file()
        and marker.read_bytes() == f"{revision}\n".encode("ascii")
    )


def resolve_output_path(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError("output archive must not be a symlink")
    if path.exists() and not path.is_file():
        raise ValueError("output archive must be a regular file when it already exists")
    return path.resolve()


def copy_export_file(source: Path, target: Path, relative: str, digest) -> None:
    data = source.read_bytes()
    target.write_bytes(data)
    target.chmod(0o755 if source.stat().st_mode & 0o111 else 0o644)
    digest.update(relative.encode() + b"\0")
    digest.update(hashlib.sha256(data).digest())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Package committed QuantLab source for macOS ARM64"
    )
    parser.add_argument("static_export", type=Path, help="Supplied Next.js static export directory")
    parser.add_argument(
        "output", type=Path, nargs="?", help="Output .tar.gz path (defaults to dist/)"
    )
    args = parser.parse_args()

    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.error("must run on macOS ARM64")
    root = Path(__file__).resolve().parents[1]
    if run("git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"):
        parser.error("tracked source is dirty; commit it before packaging")
    revision = run("git", "-C", str(root), "rev-parse", "HEAD")
    source_date = int(run("git", "-C", str(root), "show", "-s", "--format=%ct", revision))
    uv = os.environ.get("UV_BIN") or shutil.which("uv")
    if not uv or not Path(uv).is_file() or not os.access(uv, os.X_OK):
        parser.error("uv 0.11.14 is required to create the release package")
    uv_version = run(uv, "--version").split()[1]
    if uv_version != UV_VERSION:
        parser.error(f"expected uv {UV_VERSION}, found {uv_version}")
    if "arm64" not in run("file", "-b", uv).lower():
        parser.error("bundled uv executable is not an ARM64 macOS binary")

    if args.static_export.is_symlink():
        parser.error("static export must not be a symlink")
    try:
        static_export = args.static_export.resolve(strict=True)
    except OSError as error:
        parser.error(f"cannot read static export: {error}")
    if not static_export.is_dir():
        parser.error("static export must be a directory")
    if not matches_source_revision(static_export, revision):
        parser.error("static export source revision does not match the packaged source commit")
    subprocess.run(
        [sys.executable, str(root / "scripts/validate_static_export.py"), str(static_export)],
        check=True,
    )
    try:
        output = resolve_output_path(
            args.output or root / "dist" / f"QuantLab-macos-arm64-{revision[:12]}.tar.gz"
        )
    except ValueError as error:
        parser.error(str(error))
    if output.is_relative_to(static_export):
        parser.error("output archive must be outside the static export directory")
    output.parent.mkdir(parents=True, exist_ok=True)

    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="quantlab-package-") as temporary:
        stage = Path(temporary) / "QuantLab"
        stage.mkdir()
        source_tar = archive_source(root, revision)
        with tarfile.open(fileobj=io.BytesIO(source_tar), mode="r:") as source:
            for member in source:
                path = PurePosixPath(member.name)
                if blocked_path(path):
                    continue
                if not (member.isfile() or member.isdir()):
                    parser.error(f"source contains unsupported non-file entry: {path}")
                target = stage.joinpath(*path.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = source.extractfile(member)
                    if data is None:
                        parser.error(f"cannot read committed source file: {path}")
                    target.write_bytes(data.read())
                    target.chmod(member.mode)

        export_root = stage / "apps/web/out"
        for item in sorted(static_export.rglob("*")):
            relative = item.relative_to(static_export)
            target = export_root / relative
            if item.is_symlink():
                parser.error(f"static export contains a symlink: {relative}")
            if blocked_path(PurePosixPath(relative.as_posix())):
                parser.error(f"static export contains a forbidden path: {relative}")
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif item.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                copy_export_file(item, target, relative.as_posix(), digest)
            else:
                parser.error(f"static export contains an unsupported entry: {relative}")

        tools = stage / "tools"
        tools.mkdir()
        shutil.copyfile(uv, tools / "uv")
        (tools / "uv").chmod(0o755)
        manifest = {
            "format": "quantlab-macos-arm64-v1",
            "source_commit": revision,
            "static_export_sha256": digest.hexdigest(),
            "uv_version": uv_version,
        }
        (stage / "release-manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )

        write_package(stage, output, source_date)
    print(f"Packaged {output} from {revision} with uv {uv_version}")


if __name__ == "__main__":
    main()
