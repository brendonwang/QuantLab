"""Preflight and stage a hash-bound training input directory with the Colab CLI."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Sequence

from quantlab_core import normalize_hyperparameter_candidates

if __package__:
    from .colab_workflows import validate_training
else:
    from colab_workflows import validate_training

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_DATA_FILES = {"bars.parquet", "eligibility.parquet", "observation_history.parquet"}
_INPUT_FILES = _DATA_FILES | {
    "training-job.json",
    "dataset-manifest.json",
    "hyperparameter-candidates.json",
}
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _clean_source_sha(sha: str) -> None:
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError("source revision must be a full Git SHA")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=_REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if head != sha:
        raise ValueError("source HEAD does not match requested SHA")
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=_REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if dirty:
        raise ValueError("tracked source files must be clean before staging inputs")


def _directory_entries(root: Path) -> dict[str, Path]:
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("training input root must be an absolute existing non-symlink directory")
    resolved = root.resolve(strict=True)
    entries = {}
    for path in root.iterdir():
        if path.name in entries:
            raise ValueError("training input directory contains duplicate names")
        try:
            info = path.lstat()
        except OSError as exc:
            raise ValueError("training input files must be regular non-symlink files") from exc
        if not stat.S_ISREG(info.st_mode) or path.is_symlink():
            raise ValueError("training input files must be regular non-symlink files")
        if path.resolve(strict=True).parent != resolved:
            raise ValueError("training input files must be direct children of the input root")
        entries[path.name] = path
    return entries


def _copy_regular_file(source: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    try:
        descriptor = os.open(
            source,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
        )
    except OSError as exc:
        raise ValueError("training input files must be regular non-symlink files") from exc
    with os.fdopen(descriptor, "rb") as reader:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("training input files must be regular non-symlink files")
        with destination.open("xb") as writer:
            for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
    destination.chmod(0o400)
    return digest.hexdigest()


def _read_json(path: Path) -> object:
    try:
        return json.loads(
            path.read_bytes(),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"{path.name} must be valid JSON") from exc


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _preflight_snapshot(root: Path, snapshot: Path, *, search: bool) -> dict[str, str]:
    entries = _directory_entries(root)
    base = {"training-job.json", "dataset-manifest.json", "bars.parquet", "eligibility.parquet"}
    if not base <= entries.keys() or set(entries) - _INPUT_FILES:
        raise ValueError("training input directory does not match the exact input allowlist")

    staged_hashes = {}
    for name in ("training-job.json", "dataset-manifest.json"):
        staged_hashes[name] = _copy_regular_file(entries[name], snapshot / name)

    job = validate_training(
        argparse.Namespace(
            job_bundle=snapshot / "training-job.json",
            dataset_manifest=snapshot / "dataset-manifest.json",
        )
    )
    manifest = _read_json(snapshot / "dataset-manifest.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise ValueError("dataset manifest file hashes are invalid")
    declared_data = set(manifest["files"])
    if not declared_data <= _DATA_FILES or not {
        "bars.parquet",
        "eligibility.parquet",
    } <= declared_data:
        raise ValueError("dataset manifest input file allowlist is invalid")
    expected = base | declared_data
    if search:
        expected.add("hyperparameter-candidates.json")
    if set(entries) != expected:
        raise ValueError("training input directory does not match the exact input allowlist")

    for name in sorted(declared_data):
        digest = _copy_regular_file(entries[name], snapshot / name)
        if digest != manifest["files"][name]:
            raise ValueError(f"training input hash mismatch: {name}")
        staged_hashes[name] = digest

    if search:
        candidate_path = snapshot / "hyperparameter-candidates.json"
        candidate_digest = _copy_regular_file(entries[candidate_path.name], candidate_path)
        candidate_bytes = candidate_path.read_bytes()
        if len(candidate_bytes) > 16 * 1024:
            raise ValueError("candidate settings file must be at most 16 KiB")
        candidates = _read_json(candidate_path)
        if not isinstance(candidates, list):
            raise ValueError("candidates must be a JSON array")
        normalize_hyperparameter_candidates(candidates, job["model"]["type"])
        staged_hashes[candidate_path.name] = candidate_digest
    return staged_hashes


def _remote_create_code(sha: str, remote_name: str) -> str:
    return (
        "import subprocess\n"
        "from pathlib import Path\n"
        "checkout = Path('/content/QuantLab')\n"
        "head = subprocess.run(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], "
        "check=True, capture_output=True, text=True).stdout.strip()\n"
        f"if head != '{sha}':\n    raise RuntimeError('remote source SHA mismatch')\n"
        "status = subprocess.run(['git', '-C', str(checkout), 'status', '--porcelain', "
        "'--untracked-files=no'], check=True, capture_output=True, text=True).stdout\n"
        "if status:\n    raise RuntimeError('remote tracked source files are dirty')\n"
        "destination = Path('/content') / '"
        + remote_name
        + "'\n"
        "destination.mkdir(mode=0o700, exist_ok=False)\n"
        "print('QUANTLAB_INPUT_DIR=' + str(destination))\n"
    )


def _cli_prefix(cli: Sequence[str]) -> list[str]:
    if not isinstance(cli, (list, tuple)) or not cli or any(
        not isinstance(value, str) or not value or "\0" in value for value in cli
    ):
        raise ValueError("Colab CLI command must be a nonempty argument list")
    return list(cli)


def stage_training_inputs(
    root: Path, *, sha: str, search: bool, session: str, cli: list[str]
) -> str:
    """Validate, snapshot, and upload only an exact manifest-bound input set."""
    _clean_source_sha(sha)
    if type(search) is not bool:
        raise ValueError("search must be a boolean")
    if not isinstance(session, str) or not _SESSION.fullmatch(session):
        raise ValueError("Colab session name is invalid")
    command = _cli_prefix(cli)
    root = Path(root)
    remote_name = f"quantlab-inputs-{uuid.uuid4().hex}"
    remote_directory = f"/content/{remote_name}"

    with tempfile.TemporaryDirectory(prefix="quantlab-training-inputs-") as temporary:
        snapshot = Path(temporary)
        staged_hashes = _preflight_snapshot(root, snapshot, search=search)
        try:
            snapshot.chmod(0o500)
            created = subprocess.run(
                [*command, "exec", "-s", session],
                input=_remote_create_code(sha, remote_name),
                text=True,
                capture_output=True,
                check=True,
            )
            marker = f"QUANTLAB_INPUT_DIR={remote_directory}"
            if created.stdout.splitlines().count(marker) != 1:
                raise RuntimeError("Colab did not confirm the exclusive input directory")

            for name, expected_hash in sorted(staged_hashes.items()):
                path = snapshot / name
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != expected_hash:
                    raise RuntimeError("verified input snapshot changed before upload")
                subprocess.run(
                    [*command, "upload", "-s", session, str(path), f"{remote_directory}/{name}"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
        finally:
            snapshot.chmod(0o700)
    return remote_directory
