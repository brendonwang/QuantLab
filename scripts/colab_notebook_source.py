"""Bind the active Colab workflow to one executable notebook in the pinned Git tree."""

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import subprocess
from pathlib import Path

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


def _kernel_session_notebook_name():
    from ipykernel.connect import get_connection_file

    connection_name = Path(get_connection_file()).name
    if not connection_name.endswith(".json"):
        raise ValueError("Invalid kernel connection file.")
    kernel_id = connection_name.removeprefix("kernel-").removesuffix(".json")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", kernel_id):
        raise ValueError("Invalid kernel identifier.")
    host = socket.gethostbyname(socket.gethostname())
    address = ipaddress.ip_address(host)
    if (
        not isinstance(address, ipaddress.IPv4Address)
        or not address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_reserved
    ):
        raise ValueError("Invalid local runtime address.")
    local_probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        local_probe.bind((host, 0))
    finally:
        local_probe.close()
    connection = http.client.HTTPConnection(host, 9000, timeout=3)
    try:
        connection.request("GET", "/api/sessions", headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Runtime session metadata is unavailable.")
        payload = response.read(1024 * 1024 + 1)
        if len(payload) > 1024 * 1024:
            raise ValueError("Runtime session metadata is too large.")
        sessions = json.loads(payload)
    finally:
        connection.close()
    if not isinstance(sessions, list):
        raise ValueError("Invalid runtime session metadata.")
    matches = [
        session
        for session in sessions
        if isinstance(session, dict)
        and isinstance(session.get("kernel"), dict)
        and session["kernel"].get("id") == kernel_id
    ]
    if len(matches) != 1:
        raise ValueError("Current kernel does not have a unique notebook session.")
    return matches[0].get("name")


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
        colab_metadata = active["metadata"]["colab"]
        if not isinstance(colab_metadata, dict):
            raise ValueError("Invalid Colab metadata.")
        if "name" in colab_metadata:
            active_name = colab_metadata["name"]
            name_source = "colab_metadata"
        else:
            active_name = _kernel_session_notebook_name()
            name_source = "kernel_session"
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
        "notebook_name_source": name_source,
        "git_file_sha256": hashlib.sha256(pinned).hexdigest(),
        "code_cells_sha256": hashlib.sha256(
            json.dumps(actual, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }


def verify_cli_cell(checkout, source_sha, *, notebook_sha256, also_executed=()):
    if not isinstance(source_sha, str) or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", source_sha
    ):
        raise ValueError("Notebook verification requires a full lowercase Git SHA.")
    if not isinstance(notebook_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", notebook_sha256
    ):
        raise ValueError("Notebook verification requires a full lowercase notebook SHA-256.")
    try:
        pinned = subprocess.check_output(
            ["git", "show", f"{source_sha}:colab/00_setup.ipynb"], cwd=checkout
        )
    except subprocess.CalledProcessError:
        raise ValueError("Pinned setup notebook is unavailable at the requested Git SHA.") from None
    file_sha256 = hashlib.sha256(pinned).hexdigest()
    if file_sha256 != notebook_sha256:
        raise ValueError("Pinned setup notebook SHA-256 does not match the supplied digest.")
    try:
        expected = _code_cells(json.loads(pinned))
        from IPython import get_ipython

        executing = get_ipython().kernel.get_parent()["content"]["code"]
        executed_sources = (executing, *also_executed)
    except Exception:
        raise RuntimeError(
            "Pinned notebook code or the current CLI cell is unavailable."
        ) from None
    if any(
        not isinstance(source, str) or source.rstrip("\n") not in expected
        for source in executed_sources
    ):
        raise RuntimeError("Current CLI cell differs from the pinned workflow.")
    return {
        "path": "colab/00_setup.ipynb",
        "source_sha": source_sha,
        "notebook_name_source": "cli_pinned_cells",
        "git_file_sha256": file_sha256,
        "code_cells_sha256": hashlib.sha256(
            json.dumps(expected, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }
