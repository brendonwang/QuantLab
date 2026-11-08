import copy
import hashlib
import importlib.util
import json
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "colab_browser_smoke.py"
SPEC = importlib.util.spec_from_file_location("colab_browser_smoke", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
SMOKE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SMOKE)


EXPECTED_MANIFEST = {
    "format": "quantlab-synthetic-training-dataset-v1",
    "provider": "synthetic",
    "eligibility_source": "all non-benchmark generated symbols per session",
    "generator": {
        "name": "quantlab_core.synthetic_daily_bars",
        "seed": 7,
        "symbols": ["SPY", "TEST"],
        "sessions": ["2024-01-02", "2024-01-03"],
        "eligibility_policy": "all_non_benchmark_symbols_each_session",
    },
    "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
}
CANONICAL_MANIFEST = (
    json.dumps(
        EXPECTED_MANIFEST,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    + "\n"
).encode("utf-8")
EXPECTED_MANIFEST_SHA256 = hashlib.sha256(CANONICAL_MANIFEST).hexdigest()


def valid_model_parameters():
    return {
        "model_dataset_provider": EXPECTED_MANIFEST["provider"],
        "model_dataset_manifest_sha256": EXPECTED_MANIFEST_SHA256,
        "model_dataset_manifest": copy.deepcopy(EXPECTED_MANIFEST),
        "model_dataset_license_review": copy.deepcopy(EXPECTED_MANIFEST.get("license_review")),
        "model_provenance_verified": False,
    }


def validate(parameters):
    return SMOKE.validate_model_dataset_lineage(
        parameters,
        expected_manifest=EXPECTED_MANIFEST,
        expected_manifest_sha256=EXPECTED_MANIFEST_SHA256,
    )


class ModelBacktestLineageTests(unittest.TestCase):
    def test_accepts_exact_model_dataset_lineage(self):
        validate(valid_model_parameters())

    def test_rejects_expected_manifest_with_wrong_digest(self):
        with self.assertRaises(RuntimeError):
            SMOKE.validate_model_dataset_lineage(
                valid_model_parameters(),
                expected_manifest=EXPECTED_MANIFEST,
                expected_manifest_sha256="0" * 64,
            )

    def test_rejects_model_dataset_lineage_mismatches(self):
        mutations = (
            (
                "wrong digest",
                lambda parameters: parameters.__setitem__(
                    "model_dataset_manifest_sha256", "0" * 64
                ),
            ),
            (
                "missing digest",
                lambda parameters: parameters.pop("model_dataset_manifest_sha256"),
            ),
            (
                "changed manifest",
                lambda parameters: parameters["model_dataset_manifest"]["files"].__setitem__(
                    "bars.parquet", "c" * 64
                ),
            ),
            (
                "missing manifest",
                lambda parameters: parameters.pop("model_dataset_manifest"),
            ),
            (
                "provider mismatch",
                lambda parameters: parameters.__setitem__("model_dataset_provider", "tiingo"),
            ),
            (
                "license-review mismatch",
                lambda parameters: parameters.__setitem__("model_dataset_license_review", {}),
            ),
            (
                "missing license-review field",
                lambda parameters: parameters.pop("model_dataset_license_review"),
            ),
            (
                "model provenance claimed verified",
                lambda parameters: parameters.__setitem__("model_provenance_verified", True),
            ),
        )

        for name, mutate in mutations:
            with self.subTest(mismatch=name):
                parameters = valid_model_parameters()
                mutate(parameters)
                with self.assertRaises(RuntimeError):
                    validate(parameters)
