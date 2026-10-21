from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_macos_model_portability.py"
SPEC = importlib.util.spec_from_file_location("verify_macos_model_portability", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
ARM64_SCRIPT = SCRIPT.with_name("verify_macos_arm64.py")
ARM64_SPEC = importlib.util.spec_from_file_location("verify_macos_arm64", ARM64_SCRIPT)
assert ARM64_SPEC is not None and ARM64_SPEC.loader is not None
ARM64_MODULE = importlib.util.module_from_spec(ARM64_SPEC)
ARM64_SPEC.loader.exec_module(ARM64_MODULE)
SOURCE_SHA = MODULE.SOURCE_SHA
_check_forecast = MODULE._check_forecast


def test_model_portability_requires_full_lowercase_sha() -> None:
    assert SOURCE_SHA.fullmatch("a" * 40)
    assert SOURCE_SHA.fullmatch("a" * 64)
    assert not SOURCE_SHA.fullmatch("A" * 40)
    assert not SOURCE_SHA.fullmatch("abc")


def test_model_portability_separates_app_and_bundle_source_revisions() -> None:
    app_source_sha = "a" * 40
    bundle_source_sha = "b" * 40
    metadata = {
        "source_revision": bundle_source_sha,
        "model_type": "ridge",
        "training_job": {"dataset": {"provider": "synthetic"}, "model": {"type": "ridge"}},
    }

    MODULE._require_checkout_source_sha(app_source_sha, app_source_sha)
    assert MODULE._synthetic_ridge_bundle_source_sha(metadata) == bundle_source_sha
    assert ARM64_MODULE._bundle_source_sha(metadata) == bundle_source_sha

    with pytest.raises(ValueError, match="checked-out HEAD"):
        MODULE._require_checkout_source_sha(bundle_source_sha, app_source_sha)


@pytest.mark.parametrize("source_revision", [None, "abc", "A" * 40])
def test_arm64_model_verifier_requires_a_full_bundle_source_revision(source_revision) -> None:
    with pytest.raises(ValueError, match="full lowercase Git SHA"):
        ARM64_MODULE._bundle_source_sha({"source_revision": source_revision})


@pytest.mark.parametrize("module", [MODULE, ARM64_MODULE])
def test_model_verifiers_require_requested_source_sha_to_match_checkout(module) -> None:
    module._require_checkout_source_sha("a" * 40, "a" * 40)
    with pytest.raises(ValueError, match="checked-out HEAD"):
        module._require_checkout_source_sha("a" * 40, "b" * 40)


def test_model_portability_checks_forecast_and_no_order_flow() -> None:
    forecast = {
        "artifact_id": "a" * 64,
        "forecast_only": True,
        "orders_created": False,
        "predictions": [{"symbol": "QLSMOKE", "expected_absolute_return_5d": 0.05}],
    }
    assert _check_forecast(forecast, "a" * 64, 0.05) == 0.05
    forecast["orders_created"] = True
    with pytest.raises(AssertionError):
        _check_forecast(forecast, "a" * 64, 0.05)
    forecast["orders_created"] = False
    forecast["weights"] = {}
    with pytest.raises(AssertionError):
        _check_forecast(forecast, "a" * 64, 0.05)
    forecast.pop("weights")
    forecast["predictions"][0]["expected_absolute_return_5d"] = 0.06
    with pytest.raises(AssertionError):
        _check_forecast(forecast, "a" * 64, 0.05)


def test_packaged_source_sha_requires_a_manifest_without_git_metadata(tmp_path: Path) -> None:
    revision = "b" * 40
    manifest = tmp_path / "release-manifest.json"
    manifest.write_text(json.dumps({"source_commit": revision}), encoding="utf-8")
    assert MODULE._packaged_source_sha(tmp_path) == revision
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="without Git metadata"):
        MODULE._packaged_source_sha(tmp_path)


def test_packaged_model_verifier_accepts_only_loopback_http() -> None:
    assert MODULE._local_base_url("http://127.0.0.1:8765/") == "http://127.0.0.1:8765"
    with pytest.raises(ValueError, match="local HTTP URL"):
        MODULE._local_base_url("https://example.com")


def test_restart_receipt_must_match_the_bundle_and_hold_a_finite_forecast(tmp_path: Path) -> None:
    receipt = tmp_path / "model.json"
    bundle_sha = "c" * 64
    receipt.write_text(json.dumps({"artifact_id": bundle_sha, "forecast": 0.05}), encoding="utf-8")
    assert MODULE._read_receipt(receipt, bundle_sha) == (bundle_sha, 0.05)
    receipt.write_text(json.dumps({"artifact_id": bundle_sha, "forecast": True}), encoding="utf-8")
    with pytest.raises(ValueError, match="does not match this bundle"):
        MODULE._read_receipt(receipt, bundle_sha)


def test_synthetic_market_seed_refuses_an_existing_database(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    market_db = data_dir / "market-data" / "market.duckdb"
    market_db.parent.mkdir(parents=True)
    market_db.touch()
    with pytest.raises(ValueError, match="refuses to replace existing market data"):
        MODULE._seed_market_data(data_dir, ())


def test_synthetic_market_seed_refuses_an_existing_parquet_snapshot(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    snapshot = data_dir / "market-data" / "market.parquet"
    snapshot.parent.mkdir(parents=True)
    snapshot.touch()

    with pytest.raises(ValueError, match="refuses to replace existing market data"):
        MODULE._seed_market_data(data_dir, ())


def test_synthetic_market_seed_refuses_a_symlinked_market_data_directory(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (data_dir / "market-data").symlink_to(external, target_is_directory=True)

    with pytest.raises(ValueError, match="real market-data directory"):
        MODULE._seed_market_data(data_dir, ())
