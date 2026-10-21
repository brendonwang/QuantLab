from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import subprocess
import sys
from pathlib import Path

FORMAT = "quantlab-macos-arm64-v1"
UV_VERSION = "0.11.14"
MANIFEST_FIELDS = {"format", "source_commit", "static_export_sha256", "uv_version"}
SOURCE_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ManifestValidationError(ValueError):
    pass


def _regular_file(path: Path, description: str) -> bytes:
    try:
        mode = path.lstat().st_mode
    except OSError as error:
        raise ManifestValidationError(f"{description} is missing or unreadable: {path}") from error
    if not stat.S_ISREG(mode):
        raise ManifestValidationError(f"{description} must be a regular non-symlink file: {path}")
    try:
        return path.read_bytes()
    except OSError as error:
        raise ManifestValidationError(f"{description} is unreadable: {path}") from error


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ManifestValidationError(f"duplicate manifest field: {key}")
        result[key] = value
    return result


def _validate_bundled_uv(path: Path, expected_version: str) -> None:
    try:
        mode = path.lstat().st_mode
    except OSError as error:
        raise ManifestValidationError(f"bundled uv is missing or unreadable: {path}") from error
    if not stat.S_ISREG(mode) or not mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
        raise ManifestValidationError(f"bundled uv must be a regular executable: {path}")
    try:
        result = subprocess.run(
            [str(path), "--version"], check=True, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ManifestValidationError(f"cannot verify bundled uv version: {path}") from error
    output = result.stdout.strip()
    expected = f"uv {expected_version}"
    if output != expected and not output.startswith(expected + " "):
        raise ManifestValidationError(
            f"bundled uv version does not match manifest {expected_version}: {output!r}"
        )


def _static_export_digest(export: Path) -> str:
    try:
        if not stat.S_ISDIR(export.lstat().st_mode):
            raise ManifestValidationError(f"static export must be a regular directory: {export}")
    except OSError as error:
        raise ManifestValidationError(
            f"static export is missing or unreadable: {export}"
        ) from error

    digest = hashlib.sha256()
    try:
        paths = sorted(export.rglob("*"))
    except OSError as error:
        raise ManifestValidationError(f"cannot enumerate static export: {export}") from error
    for path in paths:
        try:
            mode = path.lstat().st_mode
        except OSError as error:
            raise ManifestValidationError(f"cannot inspect static export entry: {path}") from error
        if stat.S_ISLNK(mode):
            raise ManifestValidationError(f"static export contains a symlink: {path}")
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ManifestValidationError(f"static export contains an unsupported entry: {path}")
        relative = path.relative_to(export).as_posix()
        digest.update(relative.encode() + b"\0")
        digest.update(hashlib.sha256(_regular_file(path, "static export file")).digest())
    return digest.hexdigest()


def validate_release_manifest(package_root: Path, *, installed_app: bool = False) -> dict[str, str]:
    package_root = Path(package_root)
    try:
        if not stat.S_ISDIR(package_root.lstat().st_mode):
            raise ManifestValidationError(
                f"package root must be a regular directory: {package_root}"
            )
    except OSError as error:
        raise ManifestValidationError(
            f"package root is missing or unreadable: {package_root}"
        ) from error

    raw_manifest = _regular_file(package_root / "release-manifest.json", "release manifest")
    try:
        manifest = json.loads(raw_manifest, object_pairs_hook=_reject_duplicate_json_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ManifestValidationError("release manifest is not valid UTF-8 JSON") from error
    if not isinstance(manifest, dict) or set(manifest) != MANIFEST_FIELDS:
        raise ManifestValidationError("release manifest fields do not match format v1")
    if manifest["format"] != FORMAT:
        raise ManifestValidationError(
            f"unsupported release manifest format: {manifest['format']!r}"
        )
    if not isinstance(manifest["source_commit"], str) or not SOURCE_COMMIT.fullmatch(
        manifest["source_commit"]
    ):
        raise ManifestValidationError(
            "source_commit must be a full lowercase 40- or 64-character SHA"
        )
    if manifest["uv_version"] != UV_VERSION:
        raise ManifestValidationError(f"uv_version must be {UV_VERSION}")
    if not installed_app:
        _validate_bundled_uv(package_root / "tools" / "uv", manifest["uv_version"])
    if not isinstance(manifest["static_export_sha256"], str) or not SHA256.fullmatch(
        manifest["static_export_sha256"]
    ):
        raise ManifestValidationError(
            "static_export_sha256 must be a full lowercase SHA-256 digest"
        )

    export = package_root / "apps" / "web" / "out"
    for directory in (package_root / "apps", package_root / "apps" / "web", export):
        try:
            mode = directory.lstat().st_mode
        except OSError as error:
            raise ManifestValidationError(
                f"static export directory is missing or unreadable: {directory}"
            ) from error
        if not stat.S_ISDIR(mode):
            raise ManifestValidationError(
                f"static export directory must be regular and non-symlink: {directory}"
            )
    marker = _regular_file(export / "quantlab-source-revision.txt", "source revision marker")
    if marker != f"{manifest['source_commit']}\n".encode("ascii"):
        raise ManifestValidationError("source revision marker does not match source_commit")
    actual_digest = _static_export_digest(export)
    if actual_digest != manifest["static_export_sha256"]:
        raise ManifestValidationError("static export SHA-256 does not match release manifest")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a QuantLab macOS package manifest")
    parser.add_argument("package_root", type=Path, help="extracted QuantLab package root")
    parser.add_argument(
        "--installed-app",
        action="store_true",
        help="validate the installed app tree, where the package installer removed tools/uv",
    )
    args = parser.parse_args()
    try:
        manifest = validate_release_manifest(args.package_root, installed_app=args.installed_app)
    except ManifestValidationError as error:
        print(f"Invalid QuantLab release package: {error}", file=sys.stderr)
        return 1
    print(f"Validated {manifest['format']} package from {manifest['source_commit']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
