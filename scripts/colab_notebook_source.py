"""Bind the active Colab workflow to one executable notebook in the pinned Git tree."""

import hashlib
import json
import re
import subprocess

NOTEBOOK_PATH_PATTERN = re.compile(r"colab/0[0-9]_[a-z0-9_-]+\.ipynb")


def _code_cells(notebook):
    cells = []
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            source = cell["source"]
            if isinstance(source, list):
                source = "".join(source)
            if not isinstance(source, str):
                raise ValueError("Invalid notebook code cell.")
            source = source.rstrip("\n")
            if source.strip():
                cells.append(source)
    if not cells:
        raise ValueError("Notebook has no executable cells.")
    return cells


def verify_notebook_source(checkout, source_sha, *, also_executed=()):
    if not isinstance(source_sha, str) or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", source_sha
    ):
        raise ValueError("Notebook verification requires a full lowercase Git SHA.")
    try:
        from google.colab import _message
        from IPython import get_ipython

        active = _message.blocking_request("get_ipynb", timeout_sec=30)["ipynb"]
        actual = _code_cells(active)
        active_name = active["metadata"]["colab"]["name"]
        if not isinstance(active_name, str) or not active_name:
            raise ValueError("Invalid active notebook name.")
        while active_name.startswith("Copy of "):
            active_name = active_name[len("Copy of ") :]
        executing = get_ipython().kernel.get_parent()["content"]["code"]
    except Exception:
        raise RuntimeError(
            "Active notebook source is unavailable or its Colab name is missing. "
            "Reopen the numbered "
            "Colab notebook from the requested commit and rerun its setup and recorder cells."
        ) from None

    paths = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", source_sha, "--", "colab"],
        cwd=checkout,
    ).decode("utf-8").splitlines()
    matches = []
    for path in paths:
        if not NOTEBOOK_PATH_PATTERN.fullmatch(path):
            continue
        pinned = subprocess.check_output(
            ["git", "show", f"{source_sha}:{path}"], cwd=checkout
        )
        try:
            expected = _code_cells(json.loads(pinned))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            continue
        if actual == expected:
            matches.append((path, pinned, expected))

    if not matches:
        raise RuntimeError(
            "No pinned numbered Colab notebook matches the active code; it differs from the "
            "pinned workflow. Open the exact 00–09 notebook from the requested commit and rerun "
            "its setup and recorder cells."
        )
    if len(matches) > 1:
        raise RuntimeError(
            "Multiple pinned numbered Colab notebooks match the active code. Rename or update "
            "the duplicate notebook source before recording verification."
        )
    path, pinned, expected = matches[0]
    if path.rsplit("/", 1)[-1] != active_name or any(
        not isinstance(source, str) or source.rstrip("\n") not in expected
        for source in (executing, *also_executed)
    ):
        raise RuntimeError(
            "Active notebook name or code differs from the pinned workflow. Open the exact "
            "numbered Colab notebook from the requested commit and rerun its setup and "
            "recorder cells."
        )
    return {
        "path": path,
        "source_sha": source_sha,
        "git_file_sha256": hashlib.sha256(pinned).hexdigest(),
        "code_cells_sha256": hashlib.sha256(
            json.dumps(actual, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }
