#!/usr/bin/env python3
"""Print the change-based checks required for a pinned QuantLab revision."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

_FULL_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DOC_SUFFIXES = {".md", ".mdx", ".rst", ".txt"}
_VERIFICATION_EVIDENCE_DIRS = {"colab", "macos", "ci"}
_VERIFICATION_EVIDENCE_SUFFIXES = {".json", ".zip", ".log", ".txt", ".md"}
_FRONTEND_ROOT_FILES = {"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml"}
_TIER_ORDER = ("docs", "frontend", "backend", "quant-core")
_RELEASE_GATES = [
    "serial full Python suite with pytest --durations=20",
    "Ruff",
    "full browser smoke",
    "deterministic synthetic historical backtest",
    "setup in a separate clean Colab runtime",
    "macOS ARM64 acceptance",
]


def _validate_sha(value: str, label: str) -> str:
    normalized = value.lower()
    if not _FULL_SHA.fullmatch(normalized):
        raise ValueError(f"{label} must be a full 40- or 64-character Git SHA.")
    return normalized


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def changed_paths(repo: Path, base_sha: str, source_sha: str) -> list[str]:
    base = _validate_sha(base_sha, "base SHA")
    source = _validate_sha(source_sha, "source SHA")
    for sha, label in ((base, "base"), (source, "source")):
        try:
            _run_git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"{label} SHA is not available in this checkout.") from exc
    ancestor = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", base, source],
        capture_output=True,
        text=True,
        check=False,
    )
    if ancestor.returncode != 0:
        raise ValueError("base SHA must be an ancestor of source SHA.")
    result = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-status", "-z", f"{base}...{source}"],
        capture_output=True,
        check=True,
    )
    fields = iter(result.stdout.split(b"\0")[:-1])
    paths = set()
    for status in fields:
        paths.add(os.fsdecode(next(fields)))
        if status.startswith((b"R", b"C")):
            paths.add(os.fsdecode(next(fields)))
    return sorted(paths)


def tier_for_path(path: str) -> str:
    normalized = PurePosixPath(path)
    if normalized.parts and normalized.parts[0] == "tests" and normalized.name.startswith(
        "test_quantlab_core_"
    ):
        return "quant-core"
    if normalized.name.startswith("requirements") and normalized.suffix.lower() == ".txt":
        return "backend"
    parts = normalized.parts
    if (
        len(parts) >= 4
        and parts[0] == "artifacts"
        and parts[1] in _VERIFICATION_EVIDENCE_DIRS
        and parts[2] == "verification"
        and normalized.suffix.lower() in _VERIFICATION_EVIDENCE_SUFFIXES
    ):
        return "docs"
    if normalized.suffix.lower() in _DOC_SUFFIXES:
        return "docs"
    if path in _FRONTEND_ROOT_FILES or normalized.parts[:2] == ("apps", "web"):
        return "frontend"
    if normalized.parts[:2] == ("packages", "quantlab_core"):
        return "quant-core"
    return "backend"


def make_plan(base_sha: str, source_sha: str, paths: list[str]) -> dict[str, Any]:
    base_sha = _validate_sha(base_sha, "base SHA")
    source_sha = _validate_sha(source_sha, "source SHA")
    tiers = {tier_for_path(path) for path in paths}
    checks: list[str] = []
    if "docs" in tiers:
        checks.append(f"Local: git diff --check {base_sha}...{source_sha}")
    if "frontend" in tiers:
        checks.extend(
            [
                "Colab: applicable .mjs unit tests via Node 22.14 --experimental-strip-types",
                "Colab: pnpm web:typecheck",
                "Colab: pnpm web:build and scripts/validate_static_export.py",
                "Colab: targeted browser check for each changed section",
            ]
        )
    if "backend" in tiers:
        checks.extend(
            [
                "Colab: focused backend pytest files or node IDs",
            ]
        )
    if any(
        path.startswith(("colab/", "scripts/colab_", "tests/test_colab_"))
        and tier_for_path(path) != "docs"
        for path in paths
    ):
        checks.append(
            "Colab: focused workflow regressions, including tests/test_colab_notebook_setup.py "
            "for notebook changes and tests/test_colab_verification_plan.py plus "
            "tests/test_colab_verification_plan_git.py for plan changes"
        )
    if "quant-core" in tiers:
        checks.append("Colab: focused quantlab_core pytest files or node IDs")
    if tiers & {"backend", "quant-core"}:
        checks.append(
            "Colab: relevant integration test or browser flow for the changed boundary"
        )
    if not paths:
        checks.append("No committed paths differ from the selected base SHA.")
    if "docs" in tiers and tiers == {"docs"}:
        tier_names = ["docs-only"]
    else:
        tier_names = [name for name in _TIER_ORDER if name in tiers]
    return {
        "base_sha": base_sha,
        "source_sha": source_sha,
        "changed_paths": paths,
        "tiers": tier_names,
        "checks": checks,
        "release_gates": _RELEASE_GATES.copy(),
        "skipped_checks_status": "pending",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-sha", required=True, help="Full commit SHA before this change.")
    parser.add_argument("--source-sha", help="Full source SHA; defaults to checkout HEAD.")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true", help="Print the machine-readable plan.")
    args = parser.parse_args()
    try:
        source_sha = args.source_sha or _run_git(args.repo, "rev-parse", "HEAD")
        paths = changed_paths(args.repo, args.base_sha, source_sha)
        plan = make_plan(args.base_sha, source_sha, paths)
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(plan, indent=2))
        return
    print(f"VERIFICATION_BASE_SHA={plan['base_sha']}")
    print(f"VERIFICATION_SOURCE_SHA={plan['source_sha']}")
    print("VERIFICATION_TIERS=" + (", ".join(plan["tiers"]) or "none"))
    print("CHANGED_PATHS:")
    for path in plan["changed_paths"]:
        print(f"  {path}")
    print("CHANGE_BASED_CHECKS:")
    for check in plan["checks"]:
        print(f"  {check}")
    print("RELEASE_GATES (not replaced by focused checks):")
    for gate in plan["release_gates"]:
        print(f"  {gate}")
    print("SKIPPED_CHECKS_STATUS=pending")


if __name__ == "__main__":
    main()
