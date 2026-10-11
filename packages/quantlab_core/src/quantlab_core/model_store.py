"""Validated, content-addressed persistence for portable model bundles."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .lightgbm_regression import LightGBMRegressor
from .model_bundle import MAX_MODEL_BUNDLE_BYTES, load_model_bundle
from .ridge import RidgeRegressor


class ModelBundleStore:
    """Persist validated bundles and revalidate them when loaded."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def import_bundle(self, bundle: bytes) -> tuple[str, dict[str, Any]]:
        _, manifest = load_model_bundle(bundle)
        artifact_id = hashlib.sha256(bundle).hexdigest()
        destination = self.root / f"{artifact_id}.qmodel"
        self.root.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if destination.read_bytes() != bundle:
                raise ValueError("model artifact ID already exists with different contents")
            return artifact_id, manifest

        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=self.root, prefix=f".{artifact_id}.", delete=False
            ) as file:
                temporary = Path(file.name)
                file.write(bundle)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, destination)
            directory_fd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return artifact_id, manifest

    def load(self, artifact_id: str) -> tuple[RidgeRegressor | LightGBMRegressor, dict[str, Any]]:
        if not isinstance(artifact_id, str) or not re.fullmatch(r"[0-9a-f]{64}", artifact_id):
            raise ValueError("artifact ID must be a lowercase SHA-256 hex digest")
        with (self.root / f"{artifact_id}.qmodel").open("rb") as file:
            bundle = file.read(MAX_MODEL_BUNDLE_BYTES + 1)
        if len(bundle) > MAX_MODEL_BUNDLE_BYTES:
            raise ValueError("model artifact exceeds size limit")
        if hashlib.sha256(bundle).hexdigest() != artifact_id:
            raise ValueError("model artifact does not match its ID")
        return load_model_bundle(bundle)
