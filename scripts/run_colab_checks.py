#!/usr/bin/env python3
"""Run selected canonical QuantLab notebook cells in an existing Colab session."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = "colab/00_setup.ipynb"
RECORDER = "0371f3240d314d0e"
ADVANCE = "a1f58cdbff034a5f"
EVIDENCE = "persist-verification-evidence"
STAGES = {
    "clean-setup": (
        "acae54e37e7d407bbb7b55eff062a284",
        "clean-runtime-preflight",
        "8dd0d8092fe74a7c96281538738b07e2",
        "d2d63d9e26d14d938bf74d785b9c3410",
        RECORDER,
        "clean-runtime-setup-check-code",
    ),
    "setup": (
        "acae54e37e7d407bbb7b55eff062a284",
        "8dd0d8092fe74a7c96281538738b07e2",
        "d2d63d9e26d14d938bf74d785b9c3410",
        RECORDER,
    ),
    "plan": ("f1a3e14f65c64d3f8515003d9c4ac276",),
    "focused": ("3b59fc543b9f4f6a",),
    "integration": ("e1b74e19b60344c09f839cf2dcda095c",),
    "node": ("focused-frontend-node-tests",),
    "suite": ("8ddddd25ce6b4ec9a3bb55c26ee643a1",),
    "ruff": ("release-ruff-gate",),
    "typecheck": ("f855f79caee64737bb22817e09c683d9",),
    "build": ("f09d9790c35946a5ba5c1c5f5d0888fd",),
    "browser": ("d84ff21375444fd3",),
    "alpaca": ("07f1e8e0a62a42e1",),
    "alpaca-training": ("alpaca-training-inference-vertical-check",),
    "ridge": ("ridge-model-portability-check",),
    "comparison": ("t061-synthetic-model-comparison-check",),
    "hpo": ("t061-hpo-browser-gate",),
    "lightgbm": ("41d21edf5719474b8451f4c435c6b2ed",),
    "backtest": ("e470daee1bce42d6a936b3bb4c7d94fe",),
    "smoke": ("ef886762760247e68165a61b9a45327e",),
    "dashboard": ("t042-dashboard-persistence",),
    "lifecycle": ("t048-backtest-job-lifecycle",),
    "registered": ("t090-registered-model-backtest-code",),
    "handoff": ("frontend-export-handoff",),
    "benchmark": ("synthetic-frozen-holdout",),
    "train": (
        "f39e763a4b9142039e3a5a04f0cf7101",
        "5e5fa166801a41c9963e1bf004a2aa18",
    ),
    "search": ("cc934f0d8a044bf8bb019580b4e3a2ba",),
}
ENV_ALLOWLIST = (
    "QUANTLAB_BASE_SHA",
    "QUANTLAB_FOCUSED_PYTEST",
    "QUANTLAB_FOCUSED_INTEGRATION_PYTEST",
    "QUANTLAB_FOCUSED_NODE_TESTS",
    "QUANTLAB_BROWSER_SECTIONS",
)
ARTIFACT_PREFIXES = {
    "ridge": "quantlab-ridge-smoke-{sha}-",
    "comparison": "quantlab-t061-{sha}.zip",
    "lightgbm": "quantlab-t061-lightgbm-hpo-{sha}.zip",
    "backtest": "quantlab-backtest-{sha}-",
    "benchmark": "quantlab-holdout-",
    "handoff": "quantlab-static-export-",
    "train": "quantlab-training-output-{sha}-",
    "search": "quantlab-training-search-{sha}-",
}
TRAINING_CHECKS = {
    "train": {
        "f39e763a4b9142039e3a5a04f0cf7101": ("t058-validate-training",),
        "5e5fa166801a41c9963e1bf004a2aa18": (
            "t058-training-export",
            "t058-training-output-archive",
        ),
    },
    "search": {
        "cc934f0d8a044bf8bb019580b4e3a2ba": ("t058-bounded-search",),
    },
}


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)


def _canonical_notebook(sha: str) -> tuple[dict, str]:
    result = subprocess.run(
        ["git", "show", f"{sha}:{NOTEBOOK}"],
        cwd=ROOT,
        capture_output=True,
        text=False,
        check=False,
    )
    if result.returncode:
        raise ValueError(f"Cannot read {NOTEBOOK} at the requested SHA.")
    notebook = json.loads(result.stdout)
    if not isinstance(notebook.get("cells"), list):
        raise ValueError("Canonical notebook has no cell list.")
    return notebook, hashlib.sha256(result.stdout).hexdigest()


def _verify_local_head(sha: str) -> None:
    result = _run(["git", "rev-parse", "HEAD"])
    if result.returncode or result.stdout.strip() != sha:
        raise ValueError("Training input staging requires local HEAD to match --sha.")


def _free_session(session: str) -> None:
    usage = _run(["colab", "--auth", "adc", "usage"])
    status = _run(["colab", "--auth", "adc", "status", "--session", session])
    balance = re.search(r"^Current balance: ([0-9]+\.[0-9]{2}) compute units$", usage.stdout, re.M)
    session_line = next(
        (line for line in status.stdout.splitlines() if line.startswith(f"[{session}] ")), ""
    )
    if usage.returncode or status.returncode or not balance or balance.group(1) != "0.00":
        raise ValueError("Could not verify zero-balance Colab usage and the named session.")
    if not all(
        token in session_line
        for token in ("Hardware: CPU", "Shape: Standard", "Variant: DEFAULT", "Status: IDLE")
    ):
        raise ValueError("The named Colab session must be idle on the standard CPU variant.")


def _prelude(
    sha: str,
    separate: bool,
    env: dict[str, str],
    *,
    notebook_sha256: str,
    active: bool,
    comparison: bool,
    training_dir: str | None,
) -> str:
    assignments = "\n".join(f"os.environ[{name!r}] = {value!r}" for name, value in env.items())
    active_check = (
        ""
        if not active
        else f"""
from pathlib import Path
_cli_checkout = Path('/content/QuantLab')
if not _cli_checkout.is_dir() or _cli_checkout.is_symlink():
    raise RuntimeError('Active Colab checkout is missing or unsafe.')
_cli_head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=_cli_checkout,
                           capture_output=True, text=True, check=False)
if _cli_head.returncode or _cli_head.stdout.strip() != {sha!r}:
    raise RuntimeError('Active checkout SHA does not match the requested SHA.')
DEST = _cli_checkout
SOURCE_REVISION = {sha!r}
os.environ['QUANTLAB_SOURCE_REVISION'] = _QUANTLAB_CLI_SHA
os.chdir(_cli_checkout)
"""
    )
    if active and comparison:
        active_check += "node = Path('/content/nodeenv/bin/node')\n"
    training_assignment = f"_QUANTLAB_CLI_TRAINING_DIR = {training_dir!r}\n" if training_dir else ""
    return f"""import os, subprocess
_QUANTLAB_CLI_SHA = {sha!r}
_QUANTLAB_CLI_NOTEBOOK_SHA256 = {notebook_sha256!r}
_QUANTLAB_CLI_TIER = 'FREE'
_QUANTLAB_CLI_SEPARATION = {"SEPARATE" if separate else ""!r}
os.environ['QUANTLAB_REF'] = _QUANTLAB_CLI_SHA
{assignments}
{active_check}
{training_assignment}
"""


def _selected_cells(notebook: dict, stages: list[str]) -> tuple[list[dict], bool]:
    by_id = {cell.get("id"): cell for cell in notebook["cells"]}
    wanted: list[str] = []
    has_setup = "setup" in stages
    has_advance = "advance" in stages
    if "clean-setup" in stages:
        wanted.extend(STAGES["clean-setup"])
    elif has_setup:
        wanted.extend(STAGES["setup"])
    elif has_advance:
        wanted.append(RECORDER)
        wanted.append(ADVANCE)
        wanted.append(RECORDER)
    elif any(stage != "evidence" for stage in stages):
        wanted.append(RECORDER)

    for stage in stages:
        if stage in ("clean-setup", "setup", "advance", "evidence"):
            continue
        wanted.extend(STAGES[stage])
    wanted.append(EVIDENCE)

    cells = []
    for stable_id in wanted:
        cell = by_id.get(stable_id)
        if cell is None or cell.get("cell_type") != "code":
            raise ValueError(
                f"Canonical notebook at the requested SHA is missing code cell {stable_id!r}."
            )
        selected = dict(cell)
        if stable_id == RECORDER and any(c.get("id") == RECORDER for c in cells):
            selected["id"] = f"{RECORDER}-after-advance"
        selected["outputs"] = []
        selected["execution_count"] = None
        cells.append(selected)
    return cells, has_setup or has_advance or "clean-setup" in stages


def _check_cell_errors(notebook: dict) -> bool:
    return any(
        output.get("output_type") == "error"
        for cell in notebook.get("cells", [])
        for output in cell.get("outputs", [])
    )


def _cell_stdout(cell: dict) -> str:
    parts = []
    for output in cell.get("outputs", []):
        value = output.get("text", "")
        if isinstance(value, list):
            value = "".join(value)
        if value:
            parts.append(str(value))
        data = output.get("data", {})
        value = data.get("text/plain", "") if isinstance(data, dict) else ""
        if isinstance(value, list):
            value = "".join(value)
        if value:
            parts.append(str(value))
    return "\n".join(parts)


def _has_successful_check(cell: dict, sha: str, check: str) -> bool:
    marker = f"COLAB_CHECK_SOURCE_SHA={sha} CHECK={check} STATUS=PASSED EXIT_CODE=0"
    return marker in _cell_stdout(cell)


def _all_checks_passed(cell: dict, sha: str) -> bool:
    result_markers = re.findall(
        rf"(?m)^COLAB_CHECK_SOURCE_SHA={re.escape(sha)} CHECK=[^\s]+ "
        r"STATUS=([A-Z]+) EXIT_CODE=(-?\d+)(?:\s|$)",
        _cell_stdout(cell),
    )
    return bool(result_markers) and all(
        status == "PASSED" and exit_code == "0" for status, exit_code in result_markers
    )


def _run_directory(sha: str) -> Path:
    parent = ROOT / ".quantlab-tools" / "colab" / sha
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for _ in range(5):
        directory = parent / f"run-{stamp}-{uuid.uuid4().hex[:8]}"
        try:
            directory.mkdir()
            return directory
        except FileExistsError:
            continue
    raise FileExistsError("Could not create a unique Colab run directory.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument(
        "--free", action="store_true", help="Attest this run uses the Colab Free tier."
    )
    parser.add_argument(
        "--separate", action="store_true", help="Attest clean-setup uses a separate new runtime."
    )
    parser.add_argument("--training-inputs", type=Path)
    parser.add_argument("stages", nargs="+", choices=(*STAGES, "advance", "evidence"))
    args = parser.parse_args(argv)
    sha = args.sha
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
        parser.error("--sha must be a full lowercase 40- or 64-character commit SHA")
    if not args.free:
        parser.error("--free is required as the operator's explicit tier attestation")
    if len(set(args.stages)) != len(args.stages):
        parser.error("stage names must not repeat")
    training_run = "train" in args.stages or "search" in args.stages
    if training_run and args.stages not in (["train"], ["train", "search"]):
        parser.error("training accepts only `train` or `train search`, in that order")
    if training_run and args.training_inputs is None:
        parser.error("train requires --training-inputs PATH")
    if not training_run and args.training_inputs is not None:
        parser.error("--training-inputs is only valid with `train [search]`")
    if "clean-setup" in args.stages and (args.stages != ["clean-setup"] or not args.separate):
        parser.error("clean-setup must run alone and requires --separate")
    if args.separate and "clean-setup" not in args.stages:
        parser.error("--separate is only valid with clean-setup")
    if "setup" in args.stages and args.stages[0] != "setup":
        parser.error("setup must be the first stage")
    if "advance" in args.stages and args.stages[0] != "advance":
        parser.error("advance must be the first stage")
    if "setup" in args.stages and "advance" in args.stages:
        parser.error("setup and advance cannot share one invocation")
    recorded_stages = set(STAGES) - {"clean-setup", "setup", "handoff"}
    if "advance" in args.stages and not any(stage in recorded_stages for stage in args.stages[1:]):
        parser.error("advance requires a following recorded check at the requested SHA")
    if "plan" in args.stages and not os.environ.get("QUANTLAB_BASE_SHA", "").strip():
        parser.error("plan requires QUANTLAB_BASE_SHA to avoid an interactive prompt")
    if "focused" in args.stages and not os.environ.get("QUANTLAB_FOCUSED_PYTEST", "").strip():
        parser.error("focused requires QUANTLAB_FOCUSED_PYTEST to avoid an interactive prompt")
    required_env = {
        "integration": "QUANTLAB_FOCUSED_INTEGRATION_PYTEST",
        "node": "QUANTLAB_FOCUSED_NODE_TESTS",
        "browser": "QUANTLAB_BROWSER_SECTIONS",
    }
    for stage, name in required_env.items():
        if stage in args.stages and not os.environ.get(name, "").strip():
            parser.error(f"{stage} requires {name} to avoid an empty or stale check")
    for dependent in ("hpo", "lightgbm"):
        if (
            dependent in args.stages
            and "comparison" not in args.stages[: args.stages.index(dependent)]
        ):
            parser.error(f"{dependent} requires comparison earlier in the same invocation")

    try:
        _free_session(args.session)
        source, notebook_sha256 = _canonical_notebook(sha)
        training_dir = None
        if training_run:
            _verify_local_head(sha)
            if Path(sys.executable).resolve() != (ROOT / ".venv" / "bin" / "python").resolve():
                raise ValueError("Training input staging requires .venv/bin/python.")
            sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
            from colab_training_inputs import stage_training_inputs

            try:
                training_dir = stage_training_inputs(
                    root=args.training_inputs,
                    sha=sha,
                    search="search" in args.stages,
                    session=args.session,
                    cli=["colab", "--auth", "adc"],
                )
            except Exception as error:
                raise RuntimeError(
                    "Training input staging failed; the Colab session may contain "
                    "a partial input directory."
                ) from error
            if not isinstance(training_dir, str) or not training_dir.startswith("/content/"):
                raise RuntimeError("Input staging did not return an anchored Colab path.")
        cells, _ = _selected_cells(source, args.stages)
        active = not args.separate and "setup" not in args.stages and "advance" not in args.stages
        env = {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}
        if args.stages != ["evidence"]:
            cells.insert(
                0,
                {
                    "cell_type": "code",
                    "id": "quantlab-cli-prelude",
                    "metadata": {},
                    "execution_count": None,
                    "outputs": [],
                    "source": [],
                },
            )
        if cells and cells[0].get("id") == "quantlab-cli-prelude":
            cells[0]["source"] = _prelude(
                sha,
                args.separate,
                env,
                notebook_sha256=notebook_sha256,
                active=active,
                comparison="comparison" in args.stages,
                training_dir=training_dir,
            )
        output_notebook = {
            "cells": cells,
            "metadata": source.get("metadata", {}),
            "nbformat": source.get("nbformat", 4),
            "nbformat_minor": source.get("nbformat_minor", 5),
        }
        run_dir = _run_directory(sha)
        input_notebook = run_dir / "run.ipynb"
        notebook_path = run_dir / "run_output.ipynb"
        input_notebook.write_text(json.dumps(output_notebook, indent=1) + "\n", encoding="utf-8")
        command = [
            "colab",
            "--auth",
            "adc",
            "exec",
            "-s",
            args.session,
            "--timeout",
            "0",
            "-f",
            str(input_notebook),
        ]
        with subprocess.Popen(
            command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        ) as process:
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end="", flush=True)
            returncode = process.wait()
        try:
            executed = json.loads(notebook_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            executed = None

        artifacts = []
        if notebook_path.exists():
            try:
                from colab_cli_artifacts import collect_artifacts

                artifacts = collect_artifacts(
                    executed or output_notebook,
                    sha=sha,
                    directory=run_dir,
                    cli=["colab", "--auth", "adc"],
                    session=args.session,
                )
            except Exception as error:
                print(f"artifact collection pending: {error}", file=sys.stderr)
        errors = returncode != 0 or executed is None or _check_cell_errors(executed)
        if not errors and executed is not None:
            cells_by_id = {cell.get("id"): cell for cell in executed.get("cells", [])}
            for stage in args.stages:
                if stage in ("setup", "clean-setup"):
                    source_ok = f"QUANTLAB_SOURCE_REVISION={sha}" in _cell_stdout(
                        cells_by_id.get(STAGES[stage][0], {})
                    )
                    if stage == "clean-setup":
                        setup_ok = (
                            f"COLAB_CLEAN_RUNTIME_SETUP=PASS SOURCE_SHA={sha}"
                            in _cell_stdout(cells_by_id.get(STAGES[stage][-1], {}))
                        )
                    else:
                        setup_ok = (
                            f"COLAB_SETUP_SOURCE_SHA={sha} STEP=locked-environment"
                            in _cell_stdout(cells_by_id.get(STAGES[stage][1], {}))
                        )
                    success = source_ok and setup_ok
                elif stage == "advance":
                    success = f"QUANTLAB_SOURCE_REVISION={sha}" in _cell_stdout(
                        cells_by_id.get(ADVANCE, {})
                    )
                elif stage == "evidence":
                    success = f"COLAB_EVIDENCE_SOURCE_SHA={sha}" in _cell_stdout(
                        cells_by_id.get(EVIDENCE, {})
                    )
                elif stage == "handoff":
                    success = any(
                        path.name.startswith("quantlab-static-export-")
                        and path.name.endswith("-handoff.zip")
                        for path in artifacts
                    )
                elif stage in TRAINING_CHECKS:
                    success = all(
                        _has_successful_check(cells_by_id.get(stable_id, {}), sha, check)
                        for stable_id, checks in TRAINING_CHECKS[stage].items()
                        for check in checks
                    )
                else:
                    success = all(
                        _all_checks_passed(cells_by_id.get(stable_id, {}), sha)
                        for stable_id in STAGES[stage]
                    )
                if not success:
                    errors = True
                    print(
                        f"required {stage} success output is missing; evidence remains pending",
                        file=sys.stderr,
                    )
            if not any(
                path.name.startswith("quantlab-verification-evidence-") for path in artifacts
            ):
                errors = True
                print(
                    "required verification evidence ZIP is missing; evidence remains pending",
                    file=sys.stderr,
                )
            for stage in args.stages:
                prefix = ARTIFACT_PREFIXES.get(stage)
                if prefix and not any(
                    path.name.startswith(prefix.format(sha=sha)) for path in artifacts
                ):
                    errors = True
                    print(
                        f"required {stage} artifact is missing; evidence remains pending",
                        file=sys.stderr,
                    )
                if stage == "handoff" and not any(
                    path.name.startswith("quantlab-static-export-")
                    and path.name.endswith("-handoff.zip")
                    for path in artifacts
                ):
                    errors = True
                    print(
                        "required handoff ZIP is missing; evidence remains pending", file=sys.stderr
                    )
        if errors:
            print(
                f"Colab run failed or is incomplete; evidence pending in {run_dir}", file=sys.stderr
            )
            return 1
        if not artifacts:
            print(f"checks completed; evidence pending in {run_dir}", file=sys.stderr)
        else:
            print(f"validated evidence artifacts: {len(artifacts)} in {run_dir}")
        return 0
    except (
        OSError,
        ValueError,
        RuntimeError,
        ImportError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
    ) as error:
        print(f"Colab run not started: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
