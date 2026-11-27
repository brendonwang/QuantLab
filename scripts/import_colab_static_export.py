from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

SOURCE_REVISION_MARKER = "quantlab-source-revision.txt"
_FULL_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
MAX_STATIC_EXPORT_FILES = 10_000
MAX_STATIC_EXPORT_BYTES = 512 * 1024 * 1024
_FULL_SHA256 = re.compile(r"[0-9a-f]{64}")
_RECEIPT_FIELDS = {
    "source_revision",
    "source_sha256",
    "archive",
    "archive_sha256",
    "file_count",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def static_export_fingerprint(root: Path) -> tuple[int, str]:
    """Return the content fingerprint used by the Colab export receipt."""
    paths = sorted(root.rglob("*"), key=lambda path: path.relative_to(root).as_posix())
    digest = hashlib.sha256()
    files = 0
    for path in paths:
        if path.is_symlink():
            raise ValueError("staged static export contains a symlink")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("staged static export contains a non-regular entry")
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        files += 1
        if files > MAX_STATIC_EXPORT_FILES:
            raise ValueError("static export archive exceeds the file-count limit")
    return files, digest.hexdigest()


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate receipt field: {key}")
        result[key] = value
    return result


def read_receipt(archive_path: Path, receipt_path: Path) -> dict[str, object]:
    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError("static export archive must be a regular file")
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise ValueError("Colab receipt must be a regular file")
    if receipt_path.stat().st_size > 1024 * 1024:
        raise ValueError("Colab receipt exceeds the size limit")
    try:
        receipt = json.loads(
            receipt_path.read_text(encoding="utf-8"), object_pairs_hook=_reject_duplicate_json_keys
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Colab receipt is not valid UTF-8 JSON") from error
    if not isinstance(receipt, dict) or set(receipt) != _RECEIPT_FIELDS:
        raise ValueError("Colab receipt fields do not match the expected schema")

    source_revision = receipt["source_revision"]
    source_digest = receipt["source_sha256"]
    archive_name = receipt["archive"]
    archive_digest = receipt["archive_sha256"]
    file_count = receipt["file_count"]
    if not isinstance(source_revision, str) or not _FULL_SHA.fullmatch(source_revision):
        raise ValueError("receipt source revision must be a full lowercase Git SHA")
    if not isinstance(source_digest, str) or not _FULL_SHA256.fullmatch(source_digest):
        raise ValueError("receipt source SHA-256 must be 64 lowercase hexadecimal characters")
    if not isinstance(archive_digest, str) or not _FULL_SHA256.fullmatch(archive_digest):
        raise ValueError("receipt archive SHA-256 must be 64 lowercase hexadecimal characters")
    if (
        not isinstance(archive_name, str)
        or not archive_name
        or "/" in archive_name
        or "\\" in archive_name
        or Path(archive_name).name != archive_name
        or archive_name in {".", ".."}
    ):
        raise ValueError("receipt archive must be a filename without a path")
    if archive_name != archive_path.name:
        raise ValueError("receipt archive filename does not match the supplied archive")
    if (
        isinstance(file_count, bool)
        or not isinstance(file_count, int)
        or not 2 <= file_count <= MAX_STATIC_EXPORT_FILES
    ):
        raise ValueError("receipt file count is outside the allowed range")
    if sha256_file(archive_path) != archive_digest:
        raise ValueError("receipt archive SHA-256 does not match")
    return receipt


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
    archive_path: Path,
    archive_sha256: str,
    source_sha: str,
    destination: Path,
    *,
    expected_export_sha256: str | None = None,
    expected_file_count: int | None = None,
) -> None:
    if not _FULL_SHA.fullmatch(source_sha):
        raise ValueError("source SHA must be a full lowercase Git SHA")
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
        if expected_export_sha256 is not None or expected_file_count is not None:
            count, export_digest = static_export_fingerprint(destination)
            if expected_file_count is not None and count != expected_file_count:
                raise ValueError("staged static export file count does not match the Colab receipt")
            if expected_export_sha256 is not None and export_digest != expected_export_sha256:
                raise ValueError(
                    "staged static export content SHA-256 does not match the Colab receipt"
                )
    except Exception:
        shutil.rmtree(destination)
        raise


def stage_from_receipt(archive_path: Path, receipt_path: Path, destination: Path) -> str:
    receipt = read_receipt(archive_path, receipt_path)
    source_revision = str(receipt["source_revision"])
    stage_export(
        archive_path,
        str(receipt["archive_sha256"]),
        source_revision,
        destination,
        expected_export_sha256=str(receipt["source_sha256"]),
        expected_file_count=int(receipt["file_count"]),
    )
    return source_revision


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify and stage a Colab static export ZIP and optional integrity receipt"
    )
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "values",
        nargs="+",
        help="With --receipt: destination. Without it: archive SHA-256, source SHA, destination.",
    )
    parser.add_argument(
        "--receipt",
        type=Path,
        help="Colab JSON receipt saved alongside the ZIP; validates archive and extracted contents",
    )
    args = parser.parse_args()
    try:
        if args.receipt:
            if len(args.values) != 1:
                parser.error("--receipt requires exactly one destination argument")
            destination = Path(args.values[0])
            source_sha = stage_from_receipt(args.archive, args.receipt, destination)
        else:
            if len(args.values) != 3:
                parser.error("legacy mode requires archive SHA-256, source SHA, and destination")
            archive_sha256, source_sha, destination_arg = args.values
            destination = Path(destination_arg)
            stage_export(args.archive, archive_sha256, source_sha, destination)
        validation = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("validate_static_export.py")),
                str(destination),
            ],
            capture_output=True,
            text=True,
        )
        if validation.returncode:
            shutil.rmtree(destination)
            parser.error(validation.stderr.strip() or "staged static export is invalid")
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.error(str(error))
    print(f"Staged verified static export at {destination} for {source_sha}")


if __name__ == "__main__":
    main()
