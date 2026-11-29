import hashlib
import io
import json
import lzma
import tempfile
import unittest
import zipfile
from datetime import date
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np
import polars as pl
from quantlab_core import (
    FEATURE_COLUMNS,
    LightGBMRegressor,
    ModelBundleStore,
    RidgeRegressor,
    load_model_bundle,
    make_training_job_bundle,
)
from quantlab_core import export_model_bundle as _export_model_bundle
from quantlab_core.calendar import xnys_sessions

export_model_bundle = partial(_export_model_bundle, source_revision="a" * 40)


def features(rows: int = 12) -> pl.DataFrame:
    return pl.DataFrame(
        [[float(i + j) for j in range(len(FEATURE_COLUMNS))] for i in range(rows)],
        schema=FEATURE_COLUMNS,
        orient="row",
    )


def rewrite(bundle: bytes, change) -> bytes:
    with zipfile.ZipFile(io.BytesIO(bundle)) as source:
        members = {name: source.read(name) for name in source.namelist()}
    change(members)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in members.items():
            target.writestr(name, data)
    return output.getvalue()


def unsupported_compression(bundle: bytes, member_name: str) -> bytes:
    raw = bytearray(bundle)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        member = archive.getinfo(member_name)
        raw[member.header_offset + 8 : member.header_offset + 10] = (99).to_bytes(2, "little")
        offset = archive.start_dir
        while raw[offset : offset + 4] == b"PK\x01\x02":
            name_length = int.from_bytes(raw[offset + 28 : offset + 30], "little")
            extra_length = int.from_bytes(raw[offset + 30 : offset + 32], "little")
            comment_length = int.from_bytes(raw[offset + 32 : offset + 34], "little")
            name_start = offset + 46
            name = bytes(raw[name_start : name_start + name_length]).decode()
            if name == member_name:
                raw[offset + 10 : offset + 12] = (99).to_bytes(2, "little")
                return bytes(raw)
            offset = name_start + name_length + extra_length + comment_length
    raise AssertionError(f"missing ZIP member: {member_name}")


def corrupt_deflate_stream(bundle: bytes, member_name: str) -> bytes:
    raw = bytearray(bundle)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        member = archive.getinfo(member_name)
        if member.compress_type != zipfile.ZIP_DEFLATED:
            raise AssertionError(f"ZIP member is not DEFLATED: {member_name}")
        offset = member.header_offset
        name_length = int.from_bytes(raw[offset + 26 : offset + 28], "little")
        extra_length = int.from_bytes(raw[offset + 28 : offset + 30], "little")
        compressed_data = offset + 30 + name_length + extra_length
        raw[compressed_data] = 0x06
    return bytes(raw)


def corrupt_lzma_stream(bundle: bytes, member_name: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(bundle)) as source:
        members = {name: source.read(name) for name in source.namelist()}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for name, data in members.items():
            target.writestr(
                name,
                data,
                compress_type=zipfile.ZIP_LZMA if name == member_name else zipfile.ZIP_DEFLATED,
            )
    raw = bytearray(output.getvalue())
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        member = archive.getinfo(member_name)
        offset = member.header_offset
        name_length = int.from_bytes(raw[offset + 26 : offset + 28], "little")
        extra_length = int.from_bytes(raw[offset + 28 : offset + 30], "little")
        compressed_data = offset + 30 + name_length + extra_length
        raw[compressed_data + 9] = 0xFF
    return bytes(raw)


def training_job(model_config: dict) -> bytes:
    purge = xnys_sessions(date(2024, 6, 28), date(2024, 7, 17))
    return make_training_job_bundle(
        {
            "format": "quantlab-training-job-v1",
            "job_id": "bundle-test",
            "strategy": {"name": "momentum_baseline", "market_symbol": "SPY"},
            "features": list(FEATURE_COLUMNS),
            "target": {
                "name": "absolute_five_session_open_to_open_return",
                "horizon_sessions": 5,
                "entry": "next_open",
                "exit": "open_after_five_sessions",
            },
            "dataset": {
                "provider": "tiingo",
                "manifest_sha256": "a" * 64,
                "retrieval": (
                    "Tiingo adjusted daily OHLCV from immutable Parquet inputs; "
                    "no live retrieval or provider credential."
                ),
                "development_start": "2024-01-02",
                "development_end": "2024-12-31",
                "holdout_start": "2025-01-10",
                "holdout_end": "2025-06-30",
            },
            "split": {
                "train_start": "2024-01-02",
                "train_end": purge[0].isoformat(),
                "validation_start": purge[12].isoformat(),
                "validation_end": "2024-12-20",
                "purge_sessions": 6,
            },
            "seed": 42,
            "model": model_config,
            "output_schema": {
                "format": "quantlab-training-result-v1",
                "required": [
                    "job_id",
                    "model_type",
                    "settings",
                    "train_rows",
                    "validation_rows",
                    "validation_mse",
                    "model_bundle_sha256",
                    "dataset_manifest_sha256",
                    "input_files_sha256",
                ],
            },
        }
    )


class ModelBundleTests(unittest.TestCase):
    def test_export_requires_a_source_revision(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(-0.02, 0.03, 12))
        with self.assertRaisesRegex(TypeError, "source_revision"):
            _export_model_bundle(
                model,
                features().tail(2),
                training_job=training_job({"type": "ridge", "alpha": 1.0}),
                validation_mse=0.0,
            )

    def test_rejects_excess_zip_members_before_zipfile_parsing(self) -> None:
        zip64_end = bytearray(56)
        zip64_end[:4] = b"PK\x06\x06"
        zip64_end[4:12] = (44).to_bytes(8, "little")
        zip64_end[32:40] = (1_000_000).to_bytes(8, "little")
        locator = b"PK\x06\x07" + bytes(4) + bytes(8) + (1).to_bytes(4, "little")
        eocd = bytearray(22)
        eocd[:4] = b"PK\x05\x06"
        eocd[10:12] = (0xFFFF).to_bytes(2, "little")
        with patch("quantlab_core.model_bundle.zipfile.ZipFile") as open_zip:
            with self.assertRaisesRegex(ValueError, "exactly four members"):
                load_model_bundle(bytes(zip64_end) + locator + bytes(eocd))
        open_zip.assert_not_called()

    def test_rejects_zip64_sentinel_without_locator_before_zipfile_parsing(self) -> None:
        eocd = bytearray(22)
        eocd[:4] = b"PK\x05\x06"
        eocd[10:12] = (0xFFFF).to_bytes(2, "little")
        with patch("quantlab_core.model_bundle.zipfile.ZipFile") as open_zip:
            with self.assertRaisesRegex(ValueError, "exactly four members"):
                load_model_bundle(bytes(eocd))
        open_zip.assert_not_called()

    def test_rejects_excess_prefixed_zip64_members_before_zipfile_parsing(self) -> None:
        prefix = b"stub"
        zip64_end = bytearray(56)
        zip64_end[:4] = b"PK\x06\x06"
        zip64_end[4:12] = (44).to_bytes(8, "little")
        zip64_end[32:40] = (1_000_000).to_bytes(8, "little")
        locator = b"PK\x06\x07" + bytes(4) + bytes(8) + (1).to_bytes(4, "little")
        eocd = bytearray(22)
        eocd[:4] = b"PK\x05\x06"
        eocd[10:12] = (0xFFFF).to_bytes(2, "little")
        with patch("quantlab_core.model_bundle.zipfile.ZipFile") as open_zip:
            with self.assertRaisesRegex(ValueError, "exactly four members"):
                load_model_bundle(prefix + bytes(zip64_end) + locator + bytes(eocd))
        open_zip.assert_not_called()

    def test_rejects_unreported_excess_directory_members_before_zipfile_parsing(self) -> None:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name in ("one", "two", "three", "four", "five"):
                archive.writestr(name, b"")
        malformed = bytearray(output.getvalue())
        eocd = malformed.rfind(b"PK\x05\x06")
        malformed[eocd + 8 : eocd + 12] = (4).to_bytes(2, "little") * 2
        with patch("quantlab_core.model_bundle.zipfile.ZipFile") as open_zip:
            with self.assertRaisesRegex(ValueError, "exactly four members"):
                load_model_bundle(bytes(malformed))
        open_zip.assert_not_called()

    def test_unsupported_zip_compression_is_reported_as_invalid_bundle(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(-0.02, 0.03, 12))
        bundle = export_model_bundle(
            model,
            features().tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )
        malformed = unsupported_compression(bundle, "manifest.json")
        with self.assertRaisesRegex(ValueError, "invalid model bundle"):
            load_model_bundle(malformed)

    def test_corrupt_deflate_stream_is_reported_as_invalid_bundle(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(-0.02, 0.03, 12))
        bundle = export_model_bundle(
            model,
            features().tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )
        malformed = corrupt_deflate_stream(
            rewrite(bundle, lambda members: None), "manifest.json"
        )
        with self.assertRaisesRegex(ValueError, "invalid model bundle"):
            load_model_bundle(malformed)

    def test_corrupt_lzma_stream_is_reported_as_invalid_bundle(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(-0.02, 0.03, 12))
        bundle = export_model_bundle(
            model,
            features().tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )
        malformed = corrupt_lzma_stream(bundle, "manifest.json")
        with self.assertRaisesRegex(ValueError, "invalid model bundle") as raised:
            load_model_bundle(malformed)
        self.assertIsInstance(raised.exception.__cause__, lzma.LZMAError)

    def test_deeply_nested_json_is_reported_as_invalid_bundle(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(-0.02, 0.03, 12))
        bundle = export_model_bundle(
            model,
            features().tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )

        def replace_manifest(members):
            members["manifest.json"] = (
                b'{"format":"quantlab-model-bundle-v1","nested":'
                + b"[" * 10000
                + b"0"
                + b"]" * 10000
                + b"}"
            )

        malformed = rewrite(bundle, replace_manifest)
        with self.assertRaisesRegex(ValueError, "invalid bundle JSON"):
            load_model_bundle(malformed)

    def test_export_rejects_empty_reference_sample(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(-0.02, 0.03, 12))
        with self.assertRaisesRegex(ValueError, "features must contain at least one row"):
            export_model_bundle(
                model,
                features(0),
                training_job=training_job({"type": "ridge", "alpha": 1.0}),
                validation_mse=0.0025,
            )

    def test_ridge_parameters_reject_boolean_and_string_numbers(self) -> None:
        x = features()
        model = RidgeRegressor().fit(x, np.zeros(x.height))
        bundle = export_model_bundle(
            model,
            x.tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )

        for field, malformed_value in (
            ("coefficients", False),
            ("coefficients", "0"),
            ("scale", float("inf")),
            ("intercept", False),
            ("intercept", "0"),
            ("intercept", float("inf")),
        ):
            def replace_parameter(members):
                parameters = json.loads(members["ridge.json"])
                if field in {"coefficients", "scale"}:
                    parameters[field][0] = malformed_value
                else:
                    parameters[field] = malformed_value
                members["ridge.json"] = json.dumps(parameters).encode()
                manifest = json.loads(members["manifest.json"])
                manifest["checksums"]["ridge.json"] = hashlib.sha256(
                    members["ridge.json"]
                ).hexdigest()
                members["manifest.json"] = json.dumps(manifest).encode()

            with (
                self.subTest(field=field, value=malformed_value),
                self.assertRaisesRegex(ValueError, "invalid Ridge parameters"),
            ):
                load_model_bundle(rewrite(bundle, replace_parameter))

    def test_ridge_round_trip_includes_train_only_preprocessing_and_metadata(self) -> None:
        x = features()
        model = RidgeRegressor(alpha=0.5).fit(x, np.linspace(-0.02, 0.03, x.height))
        sample = x.tail(3)
        bundle = export_model_bundle(
            model,
            sample,
            training_job=training_job({"type": "ridge", "alpha": 0.5}),
            validation_mse=0.0025,
        )
        restored, manifest = load_model_bundle(bundle)
        np.testing.assert_allclose(
            restored.predict(sample),
            [0.02086776859504132, 0.025401416765053125, 0.029935064935064936],
            rtol=0,
            atol=1e-10,
        )
        self.assertEqual(manifest["feature_columns"], list(FEATURE_COLUMNS))
        self.assertEqual(manifest["target"], "absolute_five_session_open_to_open_return")
        self.assertEqual(manifest["format"], "quantlab-model-bundle-v2")
        self.assertNotIn("created_at", manifest)
        self.assertEqual(manifest["model_type"], "ridge")
        self.assertEqual(manifest["validation_mse"], 0.0025)
        self.assertEqual(manifest["training_job"]["job_id"], "bundle-test")
        np.testing.assert_array_equal(restored._standardizer._mean, model._standardizer._mean)

    def test_export_is_deterministic_and_binds_job_and_source_revision(self) -> None:
        x = features()
        model = RidgeRegressor(alpha=0.5).fit(x, np.linspace(-0.02, 0.03, x.height))
        job = training_job({"type": "ridge", "alpha": 0.5})
        source_revision = "a" * 40
        options = {
            "training_job": job,
            "validation_mse": 0.0025,
            "source_revision": source_revision,
        }

        first = export_model_bundle(model, x.tail(3), **options)
        second = export_model_bundle(model, x.tail(3), **options)
        restored, metadata = load_model_bundle(first)

        self.assertEqual(first, second)
        self.assertEqual(hashlib.sha256(first).hexdigest(), hashlib.sha256(second).hexdigest())
        np.testing.assert_array_equal(restored.predict(x.tail(3)), model.predict(x.tail(3)))
        self.assertEqual(metadata["source_revision"], source_revision)
        self.assertNotIn("created_at", metadata)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            self.assertEqual(
                archive.namelist(),
                ["references.json", "training.json", "ridge.json", "manifest.json"],
            )
            self.assertTrue(
                all(info.compress_type == zipfile.ZIP_STORED for info in archive.infolist())
            )
            self.assertTrue(
                all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())
            )
            self.assertTrue(all(info.create_system == 3 for info in archive.infolist()))
            self.assertTrue(
                all(info.external_attr == 0o100644 << 16 for info in archive.infolist())
            )

        changed_revision = export_model_bundle(
            model, x.tail(3), **{**options, "source_revision": "b" * 40}
        )
        changed_job_payload = json.loads(job)
        changed_job_payload["job_id"] = "changed-bundle-test"
        changed_job = make_training_job_bundle(changed_job_payload)
        changed_job_bundle = export_model_bundle(
            model, x.tail(3), **{**options, "training_job": changed_job}
        )
        self.assertNotEqual(first, changed_revision)
        self.assertNotEqual(first, changed_job_bundle)

    def test_source_revision_is_validated_and_embedded_in_bundle(self) -> None:
        x = features()
        model = RidgeRegressor(alpha=0.5).fit(x, np.linspace(-0.02, 0.03, x.height))
        job = training_job({"type": "ridge", "alpha": 0.5})
        for revision in ("a" * 40, "b" * 64):
            with self.subTest(length=len(revision)):
                bundle = export_model_bundle(
                    model,
                    x.tail(2),
                    training_job=job,
                    validation_mse=0.0025,
                    source_revision=revision,
                )
                _, metadata = load_model_bundle(bundle)
                self.assertEqual(metadata["source_revision"], revision)

        for invalid in ("a" * 39, "A" * 40, "z" * 40, "", 123):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(ValueError, "full lowercase Git SHA"),
            ):
                export_model_bundle(
                    model,
                    x.tail(2),
                    training_job=job,
                    validation_mse=0.0025,
                    source_revision=invalid,
                )

        def corrupt_revision(members):
            manifest = json.loads(members["manifest.json"])
            manifest["source_revision"] = "not-a-full-sha"
            members["manifest.json"] = json.dumps(manifest).encode()

        with self.assertRaisesRegex(ValueError, "bundle source revision is invalid"):
            load_model_bundle(rewrite(bundle, corrupt_revision))

    def test_manifest_binds_the_canonical_training_job_hash_and_reads_legacy_bundles(self) -> None:
        x = features()
        model = RidgeRegressor().fit(x, np.linspace(-0.02, 0.03, x.height))
        job = training_job({"type": "ridge", "alpha": 1.0})
        bundle = export_model_bundle(
            model,
            x.tail(2),
            training_job=job,
            validation_mse=0.0025,
        )

        _, metadata = load_model_bundle(bundle)
        self.assertEqual(metadata["training_job_sha256"], hashlib.sha256(job).hexdigest())

        def change_job_hash(members):
            manifest = json.loads(members["manifest.json"])
            manifest["training_job_sha256"] = "0" * 64
            members["manifest.json"] = json.dumps(manifest).encode()

        with self.assertRaisesRegex(ValueError, "training job digest does not match"):
            load_model_bundle(rewrite(bundle, change_job_hash))

        def remove_v2_job_hash(members):
            manifest = json.loads(members["manifest.json"])
            manifest.pop("training_job_sha256")
            members["manifest.json"] = json.dumps(manifest).encode()

        with self.assertRaisesRegex(ValueError, "bundle metadata fields are invalid"):
            load_model_bundle(rewrite(bundle, remove_v2_job_hash))

        def remove_job_hash(members):
            manifest = json.loads(members["manifest.json"])
            manifest["format"] = "quantlab-model-bundle-v1"
            manifest["created_at"] = "2024-01-02T00:00:00+00:00"
            manifest.pop("training_job_sha256")
            members["manifest.json"] = json.dumps(manifest).encode()

        legacy_bundle = rewrite(bundle, remove_job_hash)
        _, legacy_metadata = load_model_bundle(legacy_bundle)
        self.assertEqual(legacy_metadata["format"], "quantlab-model-bundle-v1")
        self.assertEqual(legacy_metadata["created_at"], "2024-01-02T00:00:00+00:00")
        self.assertNotIn("training_job_sha256", legacy_metadata)
        self.assertEqual(legacy_metadata["training_job"]["job_id"], "bundle-test")

        def remove_legacy_created_at(members):
            manifest = json.loads(members["manifest.json"])
            manifest["format"] = "quantlab-model-bundle-v1"
            manifest.pop("created_at", None)
            members["manifest.json"] = json.dumps(manifest).encode()

        with self.assertRaisesRegex(ValueError, "bundle metadata fields are invalid"):
            load_model_bundle(rewrite(bundle, remove_legacy_created_at))

        def add_created_at_to_v2(members):
            manifest = json.loads(members["manifest.json"])
            manifest["created_at"] = "2024-01-02T00:00:00+00:00"
            members["manifest.json"] = json.dumps(manifest).encode()

        with self.assertRaisesRegex(ValueError, "bundle metadata fields are invalid"):
            load_model_bundle(rewrite(bundle, add_created_at_to_v2))

    def test_model_store_imports_atomically_and_revalidates_content_address(self) -> None:
        x = features()
        model = RidgeRegressor().fit(x, np.linspace(-0.02, 0.03, x.height))
        bundle = export_model_bundle(
            model,
            x.tail(3),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0025,
        )
        with tempfile.TemporaryDirectory() as directory:
            store = ModelBundleStore(directory)
            artifact_id, metadata = store.import_bundle(bundle)
            self.assertEqual(artifact_id, hashlib.sha256(bundle).hexdigest())
            self.assertTrue((Path(directory) / f"{artifact_id}.qmodel").is_file())
            self.assertEqual(metadata["model_type"], "ridge")
            loaded, _ = store.load(artifact_id)
            np.testing.assert_allclose(loaded.predict(x.tail(3)), model.predict(x.tail(3)))
            duplicate_id, _ = store.import_bundle(bundle)
            self.assertEqual(duplicate_id, artifact_id)
            with self.assertRaisesRegex(ValueError, "lowercase SHA-256"):
                store.load("../model")
            artifact = Path(directory) / f"{artifact_id}.qmodel"
            outside = Path(directory) / "matching-model.qmodel"
            outside.write_bytes(bundle)
            artifact.unlink()
            artifact.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "must be a regular file"):
                store.import_bundle(bundle)
            with self.assertRaisesRegex(ValueError, "must be a regular file"):
                store.load(artifact_id)
            artifact.unlink()
            artifact.mkdir()
            with self.assertRaisesRegex(ValueError, "must be a regular file"):
                store.import_bundle(bundle)
            with self.assertRaisesRegex(ValueError, "must be a regular file"):
                store.load(artifact_id)
            artifact.rmdir()
            artifact.write_bytes(b"corrupted")
            with self.assertRaisesRegex(ValueError, "does not match its ID"):
                store.load(artifact_id)
            with patch("quantlab_core.model_store.MAX_MODEL_BUNDLE_BYTES", 4):
                artifact.write_bytes(b"12345")
                with self.assertRaisesRegex(ValueError, "size limit"):
                    store.load(artifact_id)

    def test_lightgbm_text_round_trip(self) -> None:
        x = features()
        config = {
            "type": "lightgbm",
            "learning_rate": 0.2,
            "num_leaves": 7,
            "num_boost_round": 5,
        }
        model = LightGBMRegressor(
            learning_rate=config["learning_rate"],
            num_leaves=config["num_leaves"],
            num_boost_round=config["num_boost_round"],
            seed=42,
        ).fit(x, np.linspace(-0.02, 0.03, x.height))
        bundle = export_model_bundle(
            model,
            x.tail(3),
            training_job=training_job(config),
            validation_mse=0.0025,
        )
        restored, manifest = load_model_bundle(bundle)
        np.testing.assert_allclose(
            restored.predict(x.tail(3)), model.predict(x.tail(3)), rtol=0, atol=1e-12
        )
        self.assertEqual(manifest["model_type"], "lightgbm")

    def test_rejects_schema_checksum_and_reference_mismatch(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(0, 0.1, 12))
        bundle = export_model_bundle(
            model,
            features().tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )

        def bad_schema(members):
            manifest = json.loads(members["manifest.json"])
            manifest["feature_columns"][0] = "unexpected"
            members["manifest.json"] = json.dumps(manifest).encode()

        def bad_checksum(members):
            data = json.loads(members["ridge.json"])
            data["intercept"] += 1
            members["ridge.json"] = json.dumps(data).encode()

        def bad_reference(members):
            references = json.loads(members["references.json"])
            references["predictions"][0] += 1
            members["references.json"] = json.dumps(references).encode()
            manifest = json.loads(members["manifest.json"])
            import hashlib

            manifest["checksums"]["references.json"] = hashlib.sha256(
                members["references.json"]
            ).hexdigest()
            members["manifest.json"] = json.dumps(manifest).encode()

        def bad_training_checksum(members):
            training = json.loads(members["training.json"])
            training["validation_mse"] = 0.5
            members["training.json"] = json.dumps(training).encode()

        def mismatch_training_model(members):
            training = json.loads(members["training.json"])
            training["training_job"]["model"]["alpha"] = 2.0
            data = json.dumps(training).encode()
            members["training.json"] = data
            manifest = json.loads(members["manifest.json"])
            manifest["checksums"]["training.json"] = hashlib.sha256(data).hexdigest()
            manifest["training_job_sha256"] = hashlib.sha256(
                make_training_job_bundle(training["training_job"])
            ).hexdigest()
            members["manifest.json"] = json.dumps(manifest).encode()

        def extra_member(members):
            members["unexpected.bin"] = b"extra"

        for malformed, message in (
            (rewrite(bundle, extra_member), "exactly four members"),
            (rewrite(bundle, bad_schema), "feature schema"),
            (rewrite(bundle, bad_checksum), "checksum"),
            (rewrite(bundle, bad_reference), "parity"),
            (rewrite(bundle, bad_training_checksum), "checksum"),
            (rewrite(bundle, mismatch_training_model), "configuration"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                load_model_bundle(malformed)

    def test_rejects_invalid_or_timezone_naive_creation_timestamp(self) -> None:
        model = RidgeRegressor().fit(features(), np.linspace(0, 0.1, 12))
        bundle = export_model_bundle(
            model,
            features().tail(2),
            training_job=training_job({"type": "ridge", "alpha": 1.0}),
            validation_mse=0.0,
        )
        for value in ("not-a-timestamp", "2026-10-13T12:00:00"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "bundle model metadata is invalid"),
            ):
                load_model_bundle(
                    rewrite(
                        bundle,
                        lambda members: members.update(
                            {
                                "manifest.json": json.dumps(
                                    dict(
                                        json.loads(members["manifest.json"]),
                                        format="quantlab-model-bundle-v1",
                                        created_at=value,
                                    )
                                ).encode()
                            }
                        ),
                    )
                )

    def test_export_requires_matching_training_config_and_validation_score(self) -> None:
        model = RidgeRegressor(alpha=0.5).fit(
            features(), np.linspace(-0.02, 0.03, features().height)
        )
        with self.assertRaisesRegex(ValueError, "configuration"):
            export_model_bundle(
                model,
                features().tail(2),
                training_job=training_job({"type": "ridge", "alpha": 1.0}),
                validation_mse=0.01,
            )
        for score in (-0.1, np.nan, True):
            with self.subTest(score=score), self.assertRaisesRegex(ValueError, "validation_mse"):
                export_model_bundle(
                    model,
                    features().tail(2),
                    training_job=training_job({"type": "ridge", "alpha": 0.5}),
                    validation_mse=score,
                )


if __name__ == "__main__":
    unittest.main()
