"""Download and validate explicitly marked artifacts from an executed Colab notebook."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

_SHA = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
_RUN = r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}"
_EVIDENCE_NAME = re.compile(rf"quantlab-verification-evidence-{_RUN}\.zip\Z")
_ALLOWED_NAMES = (
    _EVIDENCE_NAME,
    re.compile(rf"quantlab-t061-{_SHA}\.zip\Z"),
    re.compile(rf"quantlab-ridge-smoke-{_SHA}-[0-9a-f]{{12}}\.zip\Z"),
    re.compile(rf"quantlab-static-export-{_RUN}(?:-handoff)?\.zip\Z"),
    re.compile(rf"quantlab-t061-lightgbm-hpo-{_SHA}\.zip\Z"),
    re.compile(rf"quantlab-holdout-{_SHA}-{_RUN}\.zip\Z"),
    re.compile(rf"quantlab-backtest-{_SHA}-{_RUN}\.zip\Z"),
    re.compile(rf"quantlab-training-output-{_SHA}-[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}\.zip\Z"),
    re.compile(rf"quantlab-training-search-{_SHA}-{_RUN}\.zip\Z"),
)
_PINNED_SHA = re.compile(
    rf"quantlab-(?:t061-lightgbm-hpo|t061|ridge-smoke|holdout|backtest|training-output|training-search)-({_SHA})(?:-|\.zip)"
)
_MARKER = re.compile(
    r"(COLAB_EVIDENCE_ARCHIVE|QUANTLAB_CLI_ARTIFACT)=([^\s]+) SHA256=([0-9a-f]{64})\Z"
)


def _markers(notebook: dict) -> list[tuple[str, str, str]]:
    found = []
    for cell in notebook.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        for output in cell.get("outputs", []):
            if output.get("output_type") != "stream" or output.get("name") != "stdout":
                continue
            value = output.get("text", "")
            for line in ("".join(value) if isinstance(value, list) else value).splitlines():
                if not line.startswith(("COLAB_EVIDENCE_ARCHIVE=", "QUANTLAB_CLI_ARTIFACT=")):
                    continue
                match = _MARKER.fullmatch(line)
                if not match:
                    raise ValueError("Malformed Colab artifact marker.")
                marker, remote, digest = match.groups()
                if not remote.startswith("/content/"):
                    raise ValueError("Colab artifacts must use anchored /content paths.")
                name = remote.removeprefix("/content/")
                if "/" in name or name in {"", ".", ".."} or not any(
                    pattern.fullmatch(name) for pattern in _ALLOWED_NAMES
                ):
                    raise ValueError(f"Unapproved Colab artifact path: {remote}")
                is_evidence = _EVIDENCE_NAME.fullmatch(name) is not None
                if marker == "COLAB_EVIDENCE_ARCHIVE" and not is_evidence:
                    raise ValueError(
                        "COLAB_EVIDENCE_ARCHIVE must name a verification evidence ZIP."
                    )
                if is_evidence and marker != "COLAB_EVIDENCE_ARCHIVE":
                    raise ValueError(
                        "Verification evidence ZIP requires COLAB_EVIDENCE_ARCHIVE marker."
                    )
                found.append((marker, remote, digest))
    if len({remote for _, remote, _ in found}) != len(found):
        raise ValueError("Duplicate Colab artifact marker.")
    return found


def _validate_zip(path: Path, *, evidence: bool, sha: str) -> None:
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise ValueError("Colab artifact ZIP has duplicate members.")
        if archive.testzip() is not None:
            raise ValueError("Colab artifact ZIP failed CRC validation.")
        if not evidence:
            return
        if "index.json" not in names:
            raise ValueError("Verification evidence ZIP is missing index.json.")
        try:
            index = json.loads(archive.read("index.json"))
            records = index["records"]
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Verification evidence index is invalid.") from exc
        if not isinstance(records, list) or not records:
            raise ValueError("Verification evidence index has no records.")
        indexed, found_sha = set(), False
        for record in records:
            if not isinstance(record, dict) or set(record) != {"source_sha", "file", "sha256"}:
                raise ValueError("Verification evidence record has invalid fields.")
            source_sha, filename, digest = record["source_sha"], record["file"], record["sha256"]
            if not isinstance(source_sha, str) or not re.fullmatch(_SHA, source_sha):
                raise ValueError("Verification evidence record has invalid source SHA.")
            if (
                not isinstance(filename, str)
                or PurePosixPath(filename).name != filename
                or filename in {"", ".", ".."}
            ):
                raise ValueError("Verification evidence record has unsafe filename.")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Verification evidence record has invalid SHA-256.")
            member = f"{source_sha}/{filename}"
            if member in indexed or member not in names:
                raise ValueError("Verification evidence index has duplicate or missing records.")
            indexed.add(member)
            if hashlib.sha256(archive.read(member)).hexdigest() != digest:
                raise ValueError(f"Verification evidence hash mismatch: {member}")
            found_sha |= source_sha == sha
        if set(names) != indexed | {"index.json"} or not found_sha:
            raise ValueError(
                "Verification evidence index does not exactly cover the archive or requested SHA."
            )


def collect_artifacts(
    notebook: dict, *, sha: str, directory: Path, cli: list[str], session: str
) -> list[Path]:
    """Download marked Colab ZIPs, validate them, and persist without overwriting."""
    if not isinstance(sha, str) or not re.fullmatch(_SHA, sha):
        raise ValueError("sha must be a lowercase 40- or 64-character Git SHA.")
    markers = _markers(notebook)
    if not markers:
        return []
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    targets = []
    for marker, remote, expected_hash in markers:
        name = remote.removeprefix("/content/")
        pinned = _PINNED_SHA.match(name)
        if pinned and pinned.group(1) != sha:
            raise ValueError(
                f"Colab artifact filename is pinned to a different source SHA: {remote}"
            )
        target = directory / name
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        targets.append(target)
    persisted = []
    with tempfile.TemporaryDirectory(prefix=".colab-cli-", dir=directory) as temporary:
        for (marker, remote, expected_hash), target in zip(markers, targets):
            local = Path(temporary) / target.name
            subprocess.run([*cli, "download", "-s", session, remote, str(local)], check=True)
            if (
                not local.is_file()
                or hashlib.sha256(local.read_bytes()).hexdigest() != expected_hash
            ):
                raise ValueError(f"Colab artifact SHA-256 mismatch: {remote}")
            _validate_zip(
                local, evidence=_EVIDENCE_NAME.fullmatch(target.name) is not None, sha=sha
            )
        try:
            for target in targets:
                local = Path(temporary) / target.name
                os.link(local, target)
                persisted.append(target)
        except BaseException:
            for target in persisted:
                target.unlink()
            raise
    return persisted
