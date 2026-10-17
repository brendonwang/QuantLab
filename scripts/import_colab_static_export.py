from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

SOURCE_REVISION_MARKER = "quantlab-source-revision.txt"
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
MAX_STATIC_EXPORT_FILES = 10_000
MAX_STATIC_EXPORT_BYTES = 512 * 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_archive_limits(
    members: list[zipfile.ZipInfo],
    *,
    max_files: int = MAX_STATIC_EXPORT_FILES,
    max_bytes: int = MAX_STATIC_EXPORT_BYTES,
) -> None:
    if len(members) > max_files:
        raise ValueError("static export archive exceeds the file-count limit")
    if sum(member.file_size for member in members) > max_bytes:
        raise ValueError("static export archive exceeds the expanded-size limit")


def stage_export(
    archive_path: Path, archive_sha256: str, source_sha: str, destination: Path
) -> None:
    if not _FULL_SHA.fullmatch(source_sha):
        raise ValueError("source SHA must be a full lowercase 40-character Git SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", archive_sha256):
        raise ValueError("archive SHA-256 must be 64 lowercase hexadecimal characters")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"destination already exists: {destination}")
    if sha256_file(archive_path) != archive_sha256:
        raise ValueError("archive SHA-256 does not match")

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    try:
        seen: set[str] = set()
        with zipfile.ZipFile(archive_path) as bundle:
            members = bundle.infolist()
            _check_archive_limits(members)
            for member in members:
                name = member.filename
                path = PurePosixPath(name)
                mode = member.external_attr >> 16
                if (
                    not name
                    or "\\" in name
                    or path.is_absolute()
                    or any(part in {"", ".", ".."} for part in name.split("/"))
                    or path.as_posix() != name
                    or name in seen
                    or member.is_dir()
                    or (stat.S_IFMT(mode) and not stat.S_ISREG(mode))
                    or member.flag_bits & 0x1
                ):
                    raise ValueError(f"unsupported ZIP entry: {name!r}")
                seen.add(name)
                target = destination.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o755 if mode & 0o111 else 0o644)

        marker = destination / SOURCE_REVISION_MARKER
        if "index.html" not in seen or SOURCE_REVISION_MARKER not in seen:
            raise ValueError("archive is missing index.html or the source revision marker")
        if marker.read_bytes() != f"{source_sha}\n".encode("ascii"):
            raise ValueError("archive source revision does not match the supplied source SHA")
    except Exception:
        shutil.rmtree(destination)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify and stage a Colab static export ZIP")
    parser.add_argument("archive", type=Path)
    parser.add_argument("archive_sha256", help="SHA-256 printed by the Colab packaging cell")
    parser.add_argument("source_sha", help="Full lowercase Git SHA printed by the Colab cell")
    parser.add_argument("destination", type=Path, help="New directory for the static export")
    args = parser.parse_args()
    try:
        stage_export(args.archive, args.archive_sha256, args.source_sha, args.destination)
        validation = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("validate_static_export.py")),
                str(args.destination),
            ],
            capture_output=True,
            text=True,
        )
        if validation.returncode:
            shutil.rmtree(args.destination)
            parser.error(validation.stderr.strip() or "staged static export is invalid")
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.error(str(error))
    print(f"Staged verified static export at {args.destination} for {args.source_sha}")


if __name__ == "__main__":
    main()
