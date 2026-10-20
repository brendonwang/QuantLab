from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_macos_model_portability.py"
SPEC = importlib.util.spec_from_file_location("verify_macos_model_portability", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
SOURCE_SHA = MODULE.SOURCE_SHA
_check_forecast = MODULE._check_forecast


def test_model_portability_requires_full_lowercase_sha() -> None:
    assert SOURCE_SHA.fullmatch("a" * 40)
    assert SOURCE_SHA.fullmatch("a" * 64)
    assert not SOURCE_SHA.fullmatch("A" * 40)
    assert not SOURCE_SHA.fullmatch("abc")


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
