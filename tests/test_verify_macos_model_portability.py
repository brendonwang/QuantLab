from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from urllib import request as urllib_request
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from quantlab_core import is_verified_synthetic_bar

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


def write_installed_release_fixture(root: Path, revision: str) -> None:
    export = root / "apps/web/out"
    export.mkdir(parents=True)
    (export / "index.html").write_text("<html>fixture</html>", encoding="utf-8")
    (export / "quantlab-source-revision.txt").write_text(revision + "\n", encoding="ascii")
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/python").write_text("generated interpreter fixture", encoding="utf-8")

    digest = hashlib.sha256()
    for path in sorted(export.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(export).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    manifest = {
        "format": "quantlab-macos-arm64-v1",
        "source_commit": revision,
        "static_export_sha256": digest.hexdigest(),
        "uv_version": "0.11.14",
    }
    (root / "release-manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )


def test_model_portability_market_bars_have_verified_synthetic_provenance() -> None:
    bars = MODULE._market_bars(MODULE.date.fromisoformat("2024-01-02"), "SPY")

    assert bars
    assert all(is_verified_synthetic_bar(bar) for bar in bars)
    assert all(
        (
            bar.adjusted_open,
            bar.adjusted_high,
            bar.adjusted_low,
            bar.adjusted_close,
            bar.adjusted_volume,
        )
        == (bar.open, bar.high, bar.low, bar.close, bar.volume)
        for bar in bars
    )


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
    assert MODULE._synthetic_model_bundle_source_sha(metadata) == bundle_source_sha
    assert ARM64_MODULE._bundle_source_sha(metadata) == bundle_source_sha
    assert bundle_source_sha != app_source_sha
    assert (
        ARM64_MODULE._bundle_source_sha(
            {"source_revision": app_source_sha}, expected_source_sha=app_source_sha
        )
        == app_source_sha
    )

    with pytest.raises(ValueError, match="checked-out HEAD"):
        MODULE._require_checkout_source_sha(bundle_source_sha, app_source_sha)
    with pytest.raises(ValueError, match="checked-out HEAD"):
        ARM64_MODULE._bundle_source_sha(metadata, expected_source_sha=app_source_sha)


def test_packaged_verifier_accepts_source_bound_synthetic_lightgbm_metadata() -> None:
    source_sha = "b" * 40
    metadata = {
        "source_revision": source_sha,
        "model_type": "lightgbm",
        "training_job": {
            "dataset": {"provider": "synthetic"},
            "model": {"type": "lightgbm"},
        },
    }

    assert MODULE._synthetic_model_bundle_source_sha(metadata) == source_sha


@pytest.mark.parametrize(
    "provider,metadata_type,job_type",
    [
        ("alpaca", "ridge", "ridge"),
        ("synthetic", "ridge", "lightgbm"),
        ("synthetic", "xgboost", "xgboost"),
    ],
    ids=["non-synthetic", "mismatched-type", "unsupported-type"],
)
def test_packaged_verifier_rejects_non_synthetic_or_unsupported_model_metadata(
    provider: str, metadata_type: str, job_type: str
) -> None:
    metadata = {
        "source_revision": "a" * 40,
        "model_type": metadata_type,
        "training_job": {
            "dataset": {"provider": provider},
            "model": {"type": job_type},
        },
    }

    with pytest.raises(ValueError):
        MODULE._synthetic_model_bundle_source_sha(metadata)


def test_arm64_verifier_generates_source_bound_synthetic_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ARM64_SCRIPT.parent))
    source_sha = "c" * 40

    model, metadata = ARM64_MODULE.load_model_bundle(
        ARM64_MODULE._synthetic_model_bundle(source_sha)
    )
    repeated_model, repeated_metadata = ARM64_MODULE.load_model_bundle(
        ARM64_MODULE._synthetic_model_bundle(source_sha)
    )
    features = ARM64_MODULE.pl.DataFrame(
        [[float(index) for index in range(len(ARM64_MODULE.FEATURE_COLUMNS))]],
        schema=ARM64_MODULE.FEATURE_COLUMNS,
        orient="row",
    )
    assert ARM64_MODULE._bundle_source_sha(metadata) == source_sha
    assert metadata["training_job"]["dataset"]["provider"] == "synthetic"
    assert metadata["training_job"] == repeated_metadata["training_job"]
    assert model.predict(features).tolist() == repeated_model.predict(features).tolist()


def test_arm64_verifier_does_not_pass_colab_sync_token_to_api(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QUANTLAB_GITHUB_TOKEN", "must-not-reach-api")
    monkeypatch.setenv("TIINGO_API_TOKEN", "must-not-reach-api")

    environment = ARM64_MODULE._api_environment(str(tmp_path), tmp_path / "static")

    assert "QUANTLAB_GITHUB_TOKEN" not in environment
    assert "TIINGO_API_TOKEN" not in environment
    assert environment["QUANTLAB_DATA_DIR"] == str(tmp_path)
    assert environment["QUANTLAB_STATIC_DIR"] == str(tmp_path / "static")


def test_macos_verifiers_keep_loopback_requests_out_of_environment_proxies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:8080")
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:8080")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setattr(urllib_request, "proxy_bypass", lambda *_args: False)
    monkeypatch.setattr(urllib_request, "_opener", None)

    class ConnectionAttempt(Exception):
        pass

    connection_hosts = []

    def stop_before_connect(connection: http.client.HTTPConnection) -> None:
        connection_hosts.append(connection.host)
        raise ConnectionAttempt

    monkeypatch.setattr(http.client.HTTPConnection, "connect", stop_before_connect)
    request = Request("http://127.0.0.1:4321/api/health")
    for verifier in (ARM64_MODULE, MODULE):
        with pytest.raises(ConnectionAttempt):
            verifier.urlopen(request, timeout=1)
        assert connection_hosts.pop() == "127.0.0.1"


def test_prepare_data_rejects_a_mismatched_bundle_before_seeding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_sha, bundle_sha = "a" * 40, "b" * 40
    app_root = tmp_path / "packaged-app"
    app_root.mkdir()
    write_installed_release_fixture(app_root, app_sha)
    bundle = tmp_path / "model.qmodel"
    bundle.write_bytes(b"synthetic Ridge bundle fixture")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    metadata = {
        "source_revision": bundle_sha,
        "model_type": "ridge",
        "training_job": {
            "dataset": {"provider": "synthetic"},
            "model": {"type": "ridge"},
        },
    }
    seeded = []
    monkeypatch.setattr(MODULE, "ROOT", app_root)
    monkeypatch.setattr(MODULE.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(MODULE.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(MODULE, "load_model_bundle", lambda _bundle: (object(), metadata))
    monkeypatch.setattr(MODULE, "_seed_market_data", lambda *args: seeded.append(args))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            "--model-bundle",
            str(bundle),
            "--source-sha",
            app_sha,
            "--packaged-app",
            "--mode",
            "prepare-data",
            "--data-dir",
            str(data_dir),
        ],
    )

    with pytest.raises(ValueError, match="model bundle source SHA"):
        MODULE.main()
    assert seeded == []


@pytest.mark.parametrize("source_revision", [None, "abc", "A" * 40])
def test_arm64_model_verifier_requires_a_full_bundle_source_revision(source_revision) -> None:
    with pytest.raises(ValueError, match="full lowercase Git SHA"):
        ARM64_MODULE._bundle_source_sha({"source_revision": source_revision})


@pytest.mark.parametrize("module", [MODULE, ARM64_MODULE])
def test_model_verifiers_require_requested_source_sha_to_match_checkout(module) -> None:
    module._require_checkout_source_sha("a" * 40, "a" * 40)
    with pytest.raises(ValueError, match="checked-out HEAD"):
        module._require_checkout_source_sha("a" * 40, "b" * 40)


def test_arm64_restart_stops_new_process_when_health_check_fails(monkeypatch) -> None:
    previous = Mock()
    previous.poll.return_value = None
    restarted = Mock()
    restarted.poll.return_value = None
    monkeypatch.setattr(ARM64_MODULE, "_start_api_process", lambda _port, _env: restarted)

    def fail_health_check(_process, _base_url, _stage):
        raise RuntimeError("API server did not recover during restart.")

    monkeypatch.setattr(ARM64_MODULE, "_wait_for_api_recovery", fail_health_check)
    with pytest.raises(RuntimeError, match="did not recover"):
        ARM64_MODULE._restart_api(previous, "restart", "http://127.0.0.1:8765", 8765, {})

    previous.terminate.assert_called_once_with()
    previous.wait.assert_called_once_with(timeout=5)
    restarted.terminate.assert_called_once_with()
    restarted.wait.assert_called_once_with(timeout=5)


def test_arm64_health_timeout_includes_last_http_error_and_child_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = Mock()
    process.poll.return_value = None
    process.stdout.read.return_value = "uvicorn health failure\n"
    health_error = HTTPError(
        "http://127.0.0.1:8765/api/health",
        503,
        "Service Unavailable",
        {},
        BytesIO(),
    )
    clock = Mock(monotonic=Mock(side_effect=[0, 15]), sleep=Mock())
    monkeypatch.setattr(ARM64_MODULE, "time", clock)
    monkeypatch.setattr(ARM64_MODULE, "urlopen", Mock(side_effect=health_error))

    with pytest.raises(RuntimeError) as error:
        ARM64_MODULE._wait_for_api_recovery(process, "http://127.0.0.1:8765", "restart")

    assert "HTTP 503 Service Unavailable" in str(error.value)
    assert "uvicorn health failure" in str(error.value)
    process.terminate.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=5)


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


def test_packaged_source_sha_requires_a_valid_installed_manifest_without_git_metadata(
    tmp_path: Path,
) -> None:
    revision = "b" * 40
    write_installed_release_fixture(tmp_path, revision)
    assert not (tmp_path / "tools/uv").exists()
    assert (tmp_path / ".venv/bin/python").is_file()
    assert MODULE._packaged_source_sha(tmp_path) == revision
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="without Git metadata"):
        MODULE._packaged_source_sha(tmp_path)


@pytest.mark.parametrize("tamper", ["source-only", "marker", "static-export"])
def test_packaged_source_sha_rejects_invalid_installed_manifest(
    tmp_path: Path, tamper: str
) -> None:
    revision = "c" * 40
    write_installed_release_fixture(tmp_path, revision)
    if tamper == "source-only":
        (tmp_path / "release-manifest.json").write_text(
            json.dumps({"source_commit": revision}), encoding="utf-8"
        )
    elif tamper == "marker":
        (tmp_path / "apps/web/out/quantlab-source-revision.txt").write_text(
            "d" * 40 + "\n", encoding="ascii"
        )
        manifest_path = tmp_path / "release-manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        export = tmp_path / "apps/web/out"
        digest = hashlib.sha256()
        for path in sorted(export.rglob("*")):
            if path.is_file():
                digest.update(path.relative_to(export).as_posix().encode() + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        manifest["static_export_sha256"] = digest.hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    else:
        (tmp_path / "apps/web/out/index.html").write_text(
            "<html>tampered</html>", encoding="utf-8"
        )

    expected_error = "source revision marker" if tamper == "marker" else None
    with pytest.raises(ValueError, match=expected_error):
        MODULE._packaged_source_sha(tmp_path)


def test_packaged_model_verifier_accepts_only_loopback_http() -> None:
    assert MODULE._local_base_url("http://127.0.0.1:8765/") == "http://127.0.0.1:8765"
    with pytest.raises(ValueError, match="local HTTP URL"):
        MODULE._local_base_url("https://example.com")


def test_full_model_verification_requires_matching_training_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = tmp_path / "model.qmodel"
    bundle.write_bytes(b"synthetic model fixture")
    monkeypatch.setattr(
        sys,
        "argv",
        [str(SCRIPT), "--model-bundle", str(bundle), "--source-sha", "a" * 40],
    )

    with pytest.raises(SystemExit) as error:
        MODULE.main()

    assert error.value.code == 2
    assert (
        "--mode full requires --training-result and --dataset-manifest"
        in capsys.readouterr().err
    )


def test_restart_receipt_must_match_the_bundle_and_hold_a_finite_forecast(tmp_path: Path) -> None:
    receipt = tmp_path / "model.json"
    bundle_sha = "c" * 64
    manifest_sha = "d" * 64
    source_revision = "f" * 40
    training_result = {
        "artifact_id": bundle_sha,
        "data_provider": "synthetic",
        "dataset_manifest_sha256": manifest_sha,
        "result_sha256": "e" * 64,
        "verification_status": "unverified",
        "source_revision": source_revision,
        "rights_status": "synthetic_only_not_market_evidence",
    }
    MODULE._write_receipt(receipt, bundle_sha, 0.05, training_result)
    assert MODULE._read_receipt(receipt, bundle_sha, manifest_sha, source_revision) == (
        bundle_sha,
        0.05,
        training_result,
    )
    receipt.write_text(
        json.dumps(
            {"artifact_id": bundle_sha, "forecast": True, "training_result": training_result}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="does not match this bundle"):
        MODULE._read_receipt(receipt, bundle_sha, manifest_sha, source_revision)


def test_restart_receipt_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    receipt = tmp_path / "model.json"
    bundle_sha = "c" * 64
    manifest_sha = "d" * 64
    source_revision = "f" * 40
    receipt.write_text(
        '{"artifact_id":"wrong","artifact_id":"'
        + bundle_sha
        + '","forecast":0.05,"training_result":{'
        + '"artifact_id":"'
        + bundle_sha
        + '","dataset_manifest_sha256":"'
        + manifest_sha
        + '","source_revision":"'
        + source_revision
        + '","data_provider":"synthetic",'
        + '"rights_status":"synthetic_only_not_market_evidence",'
        + '"verification_status":"unverified","result_sha256":"'
        + "e" * 64
        + '"}}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="valid JSON without duplicate keys"):
        MODULE._read_receipt(receipt, bundle_sha, manifest_sha, source_revision)


@pytest.mark.parametrize("mismatch", [None, "import_revision", "restart_manifest"])
def test_packaged_import_and_restart_import_and_verify_receipted_training_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mismatch: str | None
) -> None:
    app_sha = "a" * 40
    bundle = tmp_path / "model.qmodel"
    bundle_bytes = b"synthetic Ridge bundle fixture"
    bundle.write_bytes(bundle_bytes)
    bundle_sha = hashlib.sha256(bundle_bytes).hexdigest()
    manifest = {
        "provider": "synthetic",
        "files": {"bars.parquet": "b" * 64, "eligibility.parquet": "c" * 64},
    }
    manifest_bytes = (
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    manifest_path = tmp_path / "dataset-manifest.json"
    manifest_path.write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    result_bytes = json.dumps(
        {
            "model_bundle_sha256": bundle_sha,
            "dataset_manifest_sha256": manifest_sha,
            "input_files_sha256": manifest["files"],
        }
    ).encode()
    result_path = tmp_path / "training-result.json"
    result_path.write_bytes(result_bytes)
    receipt_path = tmp_path / "receipt.json"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    app_root = tmp_path / "packaged-app"
    app_root.mkdir()
    write_installed_release_fixture(app_root, app_sha)
    metadata = {
        "source_revision": app_sha,
        "model_type": "ridge",
        "training_job": {
            "dataset": {"provider": "synthetic", "manifest_sha256": manifest_sha},
            "model": {"type": "ridge"},
            "strategy": {"market_symbol": "SPY"},
        },
    }
    imported = {
        "artifact_id": bundle_sha,
        "data_provider": "synthetic",
        "dataset_manifest_sha256": manifest_sha,
        "result_sha256": "d" * 64,
        "verification_status": "unverified",
        "source_revision": app_sha,
        "rights_status": "synthetic_only_not_market_evidence",
    }
    forecast = {
        "artifact_id": bundle_sha,
        "forecast_only": True,
        "orders_created": False,
        "predictions": [{"symbol": "QLSMOKE", "expected_absolute_return_5d": 0.05}],
    }
    predict_body = json.dumps(
        {
            "as_of": "2024-01-02",
            "eligible_symbols": ["QLSMOKE"],
            "eligibility_source": "synthetic ARM64 portability fixture",
        }
    ).encode()
    calls = []

    def request(_base_url, path, *, body=None, content_type="application/json"):
        calls.append((path, body, content_type))
        if path == "/api/training-dataset-manifests":
            return {"sha256": manifest_sha, "verification_status": "unverified"}
        if path == "/api/training-results/import":
            return imported
        if path == "/api/training-results":
            return [imported]
        if path == f"/api/models/{bundle_sha}/predict":
            return forecast
        raise AssertionError(f"unexpected API path: {path}")

    monkeypatch.setattr(MODULE, "ROOT", app_root)
    monkeypatch.setattr(MODULE.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(MODULE.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(MODULE, "load_model_bundle", lambda _bundle: (object(), metadata))
    monkeypatch.setattr(MODULE, "_market_bars", lambda *_args: ())
    monkeypatch.setattr(MODULE, "_reference_value", lambda *_args: 0.05)
    monkeypatch.setattr(MODULE, "_request", request)
    monkeypatch.setattr(MODULE, "_import_activate", lambda *_args: None)
    monkeypatch.setattr(MODULE, "_check_registered_model", lambda *_args: None)
    monkeypatch.setattr(MODULE, "_check_no_orders", lambda *_args: None)

    common = [
        "--model-bundle",
        str(bundle),
        "--source-sha",
        app_sha,
        "--packaged-app",
        "--base-url",
        "http://127.0.0.1:8765",
        "--data-dir",
        str(data_dir),
        "--receipt-file",
        str(receipt_path),
    ]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(SCRIPT),
            *common,
            "--mode",
            "import",
            "--training-result",
            str(result_path),
            "--dataset-manifest",
            str(manifest_path),
        ],
    )
    if mismatch == "import_revision":
        imported["source_revision"] = "b" * 40
        with pytest.raises(ValueError, match="training result does not match the model bundle"):
            MODULE.main()
        assert not receipt_path.exists()
        return
    MODULE.main()
    assert MODULE._read_receipt(receipt_path, bundle_sha, manifest_sha, app_sha) == (
        bundle_sha,
        0.05,
        imported,
    )

    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *common, "--mode", "restart"])
    if mismatch == "restart_manifest":
        imported["dataset_manifest_sha256"] = "e" * 64
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["training_result"] = imported
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        with pytest.raises(ValueError, match="training result does not match the model bundle"):
            MODULE.main()
        return
    MODULE.main()
    assert calls == [
        ("/api/training-dataset-manifests", manifest_bytes, "application/json"),
        ("/api/training-results/import", result_bytes, "application/json"),
        (f"/api/models/{bundle_sha}/predict", predict_body, "application/json"),
        ("/api/training-results", None, "application/json"),
        (f"/api/models/{bundle_sha}/predict", predict_body, "application/json"),
    ]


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


def test_matching_training_artifacts_import_and_persist_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "provider": "synthetic",
        "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
    }
    manifest_bytes = (
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    bundle_sha = "c" * 64
    result = {
        "model_bundle_sha256": bundle_sha,
        "dataset_manifest_sha256": manifest_sha,
        "input_files_sha256": manifest["files"],
    }
    result_bytes = json.dumps(result).encode()
    result_path = tmp_path / "training-result.json"
    manifest_path = tmp_path / "dataset-manifest.json"
    result_path.write_bytes(result_bytes)
    manifest_path.write_bytes(manifest_bytes)

    loaded_result, loaded_manifest, loaded_sha = MODULE._read_matching_training_artifacts(
        result_path,
        manifest_path,
        bundle_sha,
        {"training_job": {"dataset": {"manifest_sha256": manifest_sha}}},
    )
    assert (loaded_result, loaded_manifest, loaded_sha) == (
        result_bytes,
        manifest_bytes,
        manifest_sha,
    )

    source_revision = "d" * 40
    expected = {
        "artifact_id": bundle_sha,
        "dataset_manifest_sha256": manifest_sha,
        "data_provider": "synthetic",
        "verification_status": "unverified",
        "result_sha256": "e" * 64,
        "source_revision": source_revision,
        "rights_status": "synthetic_only_not_market_evidence",
        "imported_at": "2026-11-03T12:00:00Z",
    }
    calls = []

    def request(_base_url, path, *, body=None, content_type="application/json"):
        calls.append((path, body, content_type))
        if path == "/api/training-dataset-manifests":
            return {"sha256": manifest_sha, "verification_status": "unverified"}
        if path == "/api/training-results/import":
            return expected
        if path == "/api/training-results":
            return [expected]
        raise AssertionError(f"unexpected API path: {path}")

    monkeypatch.setattr(MODULE, "_request", request)
    imported = MODULE._import_training_result(
        "http://127.0.0.1:8765",
        loaded_manifest,
        loaded_result,
        bundle_sha,
        manifest_sha,
        source_revision,
    )
    MODULE._check_training_result_persisted("http://127.0.0.1:8765", imported)
    assert calls == [
        ("/api/training-dataset-manifests", manifest_bytes, "application/json"),
        ("/api/training-results/import", result_bytes, "application/json"),
        ("/api/training-results", None, "application/json"),
    ]


def test_training_result_verifier_rejects_mismatched_bundle_and_manifest(
    tmp_path: Path,
) -> None:
    manifest = {
        "provider": "synthetic",
        "files": {"bars.parquet": "a" * 64, "eligibility.parquet": "b" * 64},
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    result_path = tmp_path / "training-result.json"
    manifest_path = tmp_path / "dataset-manifest.json"
    result_path.write_text(
        json.dumps(
            {
                "model_bundle_sha256": "d" * 64,
                "dataset_manifest_sha256": "e" * 64,
                "input_files_sha256": manifest["files"],
            }
        ),
        encoding="utf-8",
    )
    manifest_path.write_bytes(manifest_bytes)

    with pytest.raises(ValueError, match="does not match the model bundle"):
        MODULE._read_matching_training_artifacts(
            result_path,
            manifest_path,
            "c" * 64,
            {"training_job": {"dataset": {"manifest_sha256": manifest_sha}}},
        )


def test_training_artifact_json_rejects_deep_nesting_as_invalid(tmp_path: Path) -> None:
    path = tmp_path / "training-result.json"
    path.write_bytes(b'{"nested":' + b"[" * 10_000 + b"0" + b"]" * 10_000 + b"}")

    with pytest.raises(ValueError, match="must be valid JSON"):
        MODULE._read_json_object(path, "training result")
