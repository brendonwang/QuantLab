"""Portable, checksummed model bundles for local inference."""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import json
import lzma
import math
import re
import zipfile
import zlib
from datetime import datetime
from typing import Any

import lightgbm as lgb
import numpy as np
import polars as pl

from .features import FEATURE_COLUMNS
from .lightgbm_regression import LightGBMRegressor
from .preprocessing import FeatureStandardizer
from .ridge import RidgeRegressor
from .training_job import load_training_job_bundle, make_training_job_bundle

MAX_MODEL_BUNDLE_BYTES = 20 * 1024 * 1024
_MAX_MEMBER = 16 * 1024 * 1024
_MAX_REFERENCES = 32
_TARGET = "absolute_five_session_open_to_open_return"
_MANIFEST = "manifest.json"
_REFERENCES = "references.json"
_TRAINING = "training.json"
_MANIFEST_V1 = "quantlab-model-bundle-v1"
_MANIFEST_V2 = "quantlab-model-bundle-v2"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SOURCE_REVISION = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def validate_source_revision(source_revision: str | None) -> str | None:
    """Validate an optional full Git object ID supplied by the execution wrapper."""
    if source_revision is None:
        return None
    if not isinstance(source_revision, str) or not _SOURCE_REVISION.fullmatch(source_revision):
        raise ValueError("source_revision must be a full lowercase Git SHA")
    return source_revision


def _check_zip_member_count(bundle: bytes) -> None:
    # Reject excess entries from the small end record before ZipFile builds ZipInfo objects.
    start = max(0, len(bundle) - (22 + 0xFFFF))
    end = len(bundle)
    while True:
        eocd = bundle.rfind(b"PK\x05\x06", start, end)
        if eocd < 0:
            return
        if (
            eocd + 22 <= len(bundle)
            and eocd + 22 + int.from_bytes(bundle[eocd + 20 : eocd + 22], "little")
            == len(bundle)
        ):
            break
        end = eocd
    count = int.from_bytes(bundle[eocd + 10 : eocd + 12], "little")
    directory_size = int.from_bytes(bundle[eocd + 12 : eocd + 16], "little")
    directory_end = eocd
    if count == 0xFFFF:
        locator = eocd - 20
        if locator < 0 or bundle[locator : locator + 4] != b"PK\x06\x07":
            raise ValueError("bundle must contain exactly four members")
        # Match ZipFile's ZIP64 handling: it locates the fixed-size record immediately
        # before the locator, which also accounts for prepended self-extracting stubs.
        record = locator - 56
        if record < 0 or bundle[record : record + 4] != b"PK\x06\x06":
            raise ValueError("bundle must contain exactly four members")
        count = int.from_bytes(bundle[record + 32 : record + 40], "little")
        directory_size = int.from_bytes(bundle[record + 40 : record + 48], "little")
        directory_end = record
    if count != 4:
        raise ValueError("bundle must contain exactly four members")
    offset = directory_end - directory_size
    end = directory_end
    entries = 0
    while offset < end:
        if offset + 46 > end or bundle[offset : offset + 4] != b"PK\x01\x02":
            return
        name_length = int.from_bytes(bundle[offset + 28 : offset + 30], "little")
        extra_length = int.from_bytes(bundle[offset + 30 : offset + 32], "little")
        comment_length = int.from_bytes(bundle[offset + 32 : offset + 34], "little")
        offset += 46 + name_length + extra_length + comment_length
        entries += 1
        if entries > 4:
            raise ValueError("bundle must contain exactly four members")


def export_model_bundle(
    model: RidgeRegressor | LightGBMRegressor,
    reference_features: pl.DataFrame,
    *,
    training_job: bytes,
    validation_mse: float,
    model_version: str = "1",
    source_revision: str | None = None,
) -> bytes:
    """Serialize a fitted model and a small prediction-parity sample."""
    if not isinstance(model, (RidgeRegressor, LightGBMRegressor)):
        raise TypeError("only supported Ridge and LightGBM models can be exported")
    job = load_training_job_bundle(training_job)
    _validate_model_matches_job(model, job)
    if (
        isinstance(validation_mse, (bool, np.bool_))
        or not isinstance(validation_mse, (int, float, np.integer, np.floating))
        or not np.isfinite(validation_mse)
        or validation_mse < 0
    ):
        raise ValueError("validation_mse must be finite and nonnegative")
    values = FeatureStandardizer._values(reference_features)
    if len(values) > _MAX_REFERENCES:
        raise ValueError(f"reference rows must not exceed {_MAX_REFERENCES}")
    if not isinstance(model_version, str) or not model_version.strip() or len(model_version) > 128:
        raise ValueError("model_version must be a non-empty string of at most 128 characters")
    source_revision = validate_source_revision(source_revision)
    predictions = model.predict(reference_features)
    members: dict[str, bytes] = {
        _REFERENCES: _json_bytes({"rows": values.tolist(), "predictions": predictions.tolist()}),
        _TRAINING: _json_bytes({"training_job": job, "validation_mse": float(validation_mse)}),
    }
    if isinstance(model, RidgeRegressor):
        if model._coefficients is None or model._intercept is None:
            raise RuntimeError("fit must be called before export")
        members["ridge.json"] = _json_bytes(
            {
                "alpha": model.alpha,
                "coefficients": model._coefficients.tolist(),
                "intercept": model._intercept,
                "mean": model._standardizer._mean.tolist(),
                "scale": model._standardizer._scale.tolist(),
            }
        )
        model_type = "ridge"
    else:
        if model._model is None:
            raise RuntimeError("fit must be called before export")
        members["model.txt"] = model._model.model_to_string().encode("utf-8")
        model_type = "lightgbm"
    manifest = {
        "format": _MANIFEST_V2,
        "model_type": model_type,
        "model_version": model_version,
        "training_job_sha256": hashlib.sha256(make_training_job_bundle(job)).hexdigest(),
        "feature_columns": list(FEATURE_COLUMNS),
        "target": _TARGET,
        "software": {
            package: importlib.metadata.version(package)
            for package in ("quantlab-core", "numpy", "polars", "lightgbm")
        },
        "checksums": {name: hashlib.sha256(data).hexdigest() for name, data in members.items()},
    }
    if source_revision is not None:
        manifest["source_revision"] = source_revision
    members[_MANIFEST] = _json_bytes(manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_STORED)
    result = output.getvalue()
    if len(result) > MAX_MODEL_BUNDLE_BYTES:
        raise ValueError("model bundle exceeds size limit")
    return result


def load_model_bundle(bundle: bytes) -> tuple[RidgeRegressor | LightGBMRegressor, dict[str, Any]]:
    """Validate and load a portable model bundle without extracting its members."""
    if not isinstance(bundle, bytes):
        raise TypeError("bundle must be bytes")
    if not bundle or len(bundle) > MAX_MODEL_BUNDLE_BYTES:
        raise ValueError("bundle is empty or exceeds size limit")
    _check_zip_member_count(bundle)
    try:
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            infos = archive.infolist()
            if len(infos) != 4:
                raise ValueError("bundle must contain exactly four members")
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or any(
                name.startswith(("/", "\\")) or ".." in name.split("/") for name in names
            ):
                raise ValueError("bundle has duplicate or unsafe member names")
            if any(info.flag_bits & 1 or info.file_size > _MAX_MEMBER for info in infos):
                raise ValueError("bundle member is encrypted or exceeds size limit")
            if _MANIFEST not in names or _REFERENCES not in names or _TRAINING not in names:
                raise ValueError("bundle is missing required members")
            manifest = _decode_json(archive.read(_MANIFEST))
            if (
                not isinstance(manifest, dict)
                or manifest.get("format") not in (_MANIFEST_V1, _MANIFEST_V2)
            ):
                raise ValueError("unsupported model bundle format")
            manifest_format = manifest["format"]
            required_manifest_fields = {
                "format",
                "model_type",
                "model_version",
                "feature_columns",
                "target",
                "software",
                "checksums",
            }
            if manifest_format == _MANIFEST_V1:
                required_manifest_fields.add("created_at")
            else:
                required_manifest_fields.add("training_job_sha256")
            optional_manifest_fields = set(manifest) - required_manifest_fields
            if not required_manifest_fields <= set(manifest) or optional_manifest_fields - {
                "source_revision",
                "training_job_sha256",
            }:
                raise ValueError("bundle metadata fields are invalid")
            if "source_revision" in manifest and (
                not isinstance(manifest["source_revision"], str)
                or not _SOURCE_REVISION.fullmatch(manifest["source_revision"])
            ):
                raise ValueError("bundle source revision is invalid")
            if "training_job_sha256" in manifest and (
                not isinstance(manifest["training_job_sha256"], str)
                or not _SHA256.fullmatch(manifest["training_job_sha256"])
            ):
                raise ValueError("bundle training job digest is invalid")
            if (
                not isinstance(manifest["model_version"], str)
                or not manifest["model_version"].strip()
                or len(manifest["model_version"]) > 128
            ):
                raise ValueError("bundle model metadata is invalid")
            if manifest_format == _MANIFEST_V1:
                if not isinstance(manifest["created_at"], str):
                    raise ValueError("bundle model metadata is invalid")
                try:
                    created_at = datetime.fromisoformat(manifest["created_at"])
                except ValueError as exc:
                    raise ValueError("bundle model metadata is invalid") from exc
                if created_at.utcoffset() is None:
                    raise ValueError("bundle model metadata is invalid")
            software = manifest["software"]
            if (
                not isinstance(software, dict)
                or set(software) != {"quantlab-core", "numpy", "polars", "lightgbm"}
                or any(not isinstance(version, str) or not version for version in software.values())
            ):
                raise ValueError("bundle software metadata is invalid")
            model_type = manifest.get("model_type")
            model_member = "ridge.json" if model_type == "ridge" else "model.txt"
            expected_names = {_MANIFEST, _REFERENCES, _TRAINING, model_member}
            if model_type not in ("ridge", "lightgbm") or set(names) != expected_names:
                raise ValueError("bundle members do not match model type")
            if manifest.get("feature_columns") != list(FEATURE_COLUMNS):
                raise ValueError("bundle feature schema does not match supported columns")
            if manifest.get("target") != _TARGET:
                raise ValueError("bundle target is unsupported")
            checksums = manifest.get("checksums")
            if not isinstance(checksums, dict) or set(checksums) != expected_names - {_MANIFEST}:
                raise ValueError("bundle checksum list is invalid")
            payload = {name: archive.read(name) for name in expected_names - {_MANIFEST}}
            for name, data in payload.items():
                if checksums[name] != hashlib.sha256(data).hexdigest():
                    raise ValueError(f"bundle checksum mismatch: {name}")
    except (
        EOFError,
        KeyError,
        NotImplementedError,
        OSError,
        RuntimeError,
        lzma.LZMAError,
        zlib.error,
        zipfile.BadZipFile,
    ) as exc:
        raise ValueError("invalid model bundle") from exc

    if model_type == "ridge":
        model = _load_ridge(payload[model_member])
    else:
        try:
            text = payload[model_member].decode("utf-8")
            booster = lgb.Booster(model_str=text)
        except (UnicodeDecodeError, lgb.basic.LightGBMError) as exc:
            raise ValueError("invalid LightGBM text model") from exc
        if booster.feature_name() != list(FEATURE_COLUMNS):
            raise ValueError("model feature schema does not match supported columns")
        model = LightGBMRegressor()
        model._model = booster
        model._params = booster.params
        model._num_boost_round = int(
            booster.params.get("num_iterations", booster.current_iteration())
        )

    training = _decode_json(payload[_TRAINING])
    if not isinstance(training, dict) or set(training) != {"training_job", "validation_mse"}:
        raise ValueError("bundle training metadata is invalid")
    try:
        job = load_training_job_bundle(_json_bytes(training["training_job"]))
    except (TypeError, ValueError) as exc:
        raise ValueError("bundle training job is invalid") from exc
    if "training_job_sha256" in manifest and manifest["training_job_sha256"] != hashlib.sha256(
        make_training_job_bundle(job)
    ).hexdigest():
        raise ValueError("bundle training job digest does not match its metadata")
    score = training["validation_mse"]
    if (
        isinstance(score, bool)
        or not isinstance(score, (int, float))
        or not math.isfinite(score)
        or score < 0
    ):
        raise ValueError("bundle validation MSE is invalid")
    _validate_model_matches_job(model, job)
    manifest["training_job"] = job
    manifest["validation_mse"] = float(score)

    references = _decode_json(payload[_REFERENCES])
    if not isinstance(references, dict) or set(references) != {"rows", "predictions"}:
        raise ValueError("bundle reference sample is invalid")
    rows, expected = references["rows"], references["predictions"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_REFERENCES:
        raise ValueError("bundle reference row count is invalid")
    if not isinstance(expected, list) or len(expected) != len(rows):
        raise ValueError("bundle reference predictions are invalid")
    try:
        values = np.asarray(rows, dtype=np.float64)
        expected_values = np.asarray(expected, dtype=np.float64)
        if values.shape != (len(rows), len(FEATURE_COLUMNS)) or not np.isfinite(values).all():
            raise ValueError("bundle reference features are invalid")
        if expected_values.shape != (len(rows),) or not np.isfinite(expected_values).all():
            raise ValueError("bundle reference predictions are invalid")
        frame = pl.DataFrame(values, schema=FEATURE_COLUMNS, orient="row")
        actual = model.predict(frame)
        if not np.allclose(actual, expected_values, rtol=1e-10, atol=1e-12):
            raise ValueError("bundle reference prediction parity check failed")
    except (TypeError, ValueError, OverflowError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("bundle reference"):
            raise
        raise ValueError("bundle reference sample is invalid") from exc
    return model, manifest


def _validate_model_matches_job(
    model: RidgeRegressor | LightGBMRegressor, job: dict[str, Any]
) -> None:
    configuration = job["model"]
    if isinstance(model, RidgeRegressor):
        actual = {"type": "ridge", "alpha": model.alpha}
    else:
        actual = {
            "type": "lightgbm",
            "learning_rate": model._params["learning_rate"],
            "num_leaves": model._params["num_leaves"],
            "num_boost_round": model._num_boost_round,
        }
        if model._params.get("seed") != job["seed"]:
            raise ValueError("model seed does not match training job")
    if actual != configuration:
        raise ValueError("model configuration does not match training job")


def _load_ridge(data: bytes) -> RidgeRegressor:
    value = _decode_json(data)
    if not isinstance(value, dict) or set(value) != {
        "alpha",
        "coefficients",
        "intercept",
        "mean",
        "scale",
    }:
        raise ValueError("invalid Ridge parameters")
    try:
        model = RidgeRegressor(value["alpha"])
        arrays = {}
        for name in ("coefficients", "mean", "scale"):
            raw = value[name]
            if not isinstance(raw, list) or any(
                isinstance(item, bool) or not isinstance(item, (int, float)) for item in raw
            ):
                raise ValueError("invalid Ridge parameter arrays")
            arrays[name] = np.asarray(raw, dtype=np.float64)
        if any(
            array.shape != (len(FEATURE_COLUMNS),) or not np.isfinite(array).all()
            for array in arrays.values()
        ):
            raise ValueError("invalid Ridge parameter arrays")
        if (
            np.any(arrays["scale"] <= 0)
            or isinstance(value["intercept"], bool)
            or not isinstance(value["intercept"], (int, float))
        ):
            raise ValueError("invalid Ridge preprocessing or intercept")
        intercept = float(value["intercept"])
        if not math.isfinite(intercept):
            raise ValueError("invalid Ridge intercept")
        model._coefficients = arrays["coefficients"]
        model._intercept = intercept
        model._standardizer._mean = arrays["mean"]
        model._standardizer._scale = arrays["scale"]
        return model
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid Ridge parameters") from exc


def _decode_json(data: bytes) -> Any:
    if len(data) > _MAX_MEMBER:
        raise ValueError("bundle JSON member exceeds size limit")
    try:
        return json.loads(data, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid bundle JSON") from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
