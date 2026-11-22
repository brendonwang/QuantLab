"""Bind the active Colab workflow to the executable cells in the pinned Git blob."""

import hashlib
import json
import re
import subprocess

NOTEBOOK_PATH = "colab/00_setup.ipynb"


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
    pinned = subprocess.check_output(
        ["git", "show", f"{source_sha}:{NOTEBOOK_PATH}"], cwd=checkout
    )
    expected = _code_cells(json.loads(pinned))
    try:
        from google.colab import _message
        from IPython import get_ipython

        active = _message.blocking_request("get_ipynb", timeout_sec=30)["ipynb"]
        actual = _code_cells(active)
        executing = get_ipython().kernel.get_parent()["content"]["code"]
    except Exception:
        raise RuntimeError(
            "Active notebook source is unavailable. Reopen colab/00_setup.ipynb "
            "from the requested commit and rerun its setup and recorder cells."
        ) from None
    if actual != expected or any(
        not isinstance(source, str) or source.rstrip("\n") not in expected
        for source in (executing, *also_executed)
    ):
        raise RuntimeError(
            "Notebook code differs from the pinned workflow. Open colab/00_setup.ipynb "
            "from the requested commit and rerun its setup and recorder cells."
        )
    return {
        "path": NOTEBOOK_PATH,
        "source_sha": source_sha,
        "git_file_sha256": hashlib.sha256(pinned).hexdigest(),
        "code_cells_sha256": hashlib.sha256(
            json.dumps(actual, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }
