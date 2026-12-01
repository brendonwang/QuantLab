"""Atomic, content-addressed persistence for completed backtests."""

import fcntl
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from dataclasses import fields
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Callable, Iterable, Mapping
from urllib.parse import urlsplit

from .backtest import HistoricalBacktestResult
from .calendar import is_xnys_session, next_xnys_session
from .events import OptimizerDiagnostics, RebalanceEvent
from .features import FEATURE_COLUMNS
from .market_data import DailyOHLCV, _symbol
from .performance import BacktestPerformance, analyze_backtest
from .synthetic import is_verified_synthetic_bar
from .universes import default_etf_universe_snapshot


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def _read_regular_artifact(path: Path) -> bytes:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow:
        raise RuntimeError("safe backtest artifact opening is unavailable on this platform")
    descriptor = os.open(path, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("backtest artifact must be a regular file")
        with os.fdopen(descriptor, "rb") as file:
            descriptor = -1
            return file.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _run_parameters(parameters: Mapping[str, object]) -> dict[str, object]:
    required = {
        "initial_cash",
        "participation_rate",
        "commission_bps",
        "slippage_bps",
    }
    model_fields = {
        "prediction_model",
        "model_artifact_id",
        "model_target",
        "model_type",
        "model_bundle_version",
        "model_feature_columns",
        "model_registry_version",
        "model_provenance_verified",
        "benchmark_forecast_model",
        "model_dataset_provider",
        "model_dataset_manifest_sha256",
        "model_dataset_manifest",
        "model_dataset_license_review",
    }
    optional = {
        "allocation_method",
        "threshold",
        "max_weight",
        "risk_aversion",
        "turnover_penalty",
        "min_cash_weight",
        "max_sector_exposure",
        "symbol_max_weights",
        "strategy_config_sha256",
        "universe_snapshot",
    } | model_fields
    if not required <= set(parameters) or set(parameters) - required - optional:
        raise ValueError("parameters must contain exactly the T037 backtest fields")
    if "universe_snapshot" in parameters:
        try:
            canonical_snapshot = _canonical(parameters["universe_snapshot"])
        except (TypeError, ValueError):
            raise ValueError("universe snapshot is invalid") from None
        if canonical_snapshot != _canonical(default_etf_universe_snapshot()):
            raise ValueError("universe snapshot is not a supported immutable universe")
        snapshot = json.loads(canonical_snapshot)
    else:
        snapshot = None
    output: dict[str, object] = {}
    for key in required:
        value = parameters[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} must be a finite number")
        try:
            value = float(value)
        except OverflowError as exc:
            raise ValueError(f"{key} must be a finite number") from exc
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"{key} must be finite and nonnegative")
        if key == "initial_cash" and value == 0:
            raise ValueError("initial_cash must be positive")
        if key == "participation_rate" and value > 1:
            raise ValueError("participation_rate must be at most one")
        output[key] = value
    selected_model_fields = set(parameters) & model_fields
    if selected_model_fields:
        if selected_model_fields != model_fields or (
            parameters["prediction_model"] != "registered"
            or not isinstance(parameters["model_artifact_id"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", parameters["model_artifact_id"])
            or parameters["model_target"] != "absolute_five_session_open_to_open_return"
            or not isinstance(parameters["model_type"], str)
            or parameters["model_type"] not in {"ridge", "lightgbm"}
            or not isinstance(parameters["model_bundle_version"], str)
            or not parameters["model_bundle_version"].strip()
            or len(parameters["model_bundle_version"]) > 128
            or parameters["model_feature_columns"] != list(FEATURE_COLUMNS)
            or isinstance(parameters["model_registry_version"], bool)
            or not isinstance(parameters["model_registry_version"], int)
            or parameters["model_registry_version"] < 1
            or parameters["model_provenance_verified"] is not False
            or parameters["benchmark_forecast_model"] != "momentum_baseline"
            or not isinstance(parameters["model_dataset_provider"], str)
            or parameters["model_dataset_provider"] not in {"tiingo", "alpaca", "synthetic"}
            or not isinstance(parameters["model_dataset_manifest_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", parameters["model_dataset_manifest_sha256"])
        ):
            raise ValueError("registered model provenance is invalid")
        output.update((key, parameters[key]) for key in model_fields)
        dataset_manifest = parameters["model_dataset_manifest"]
        if dataset_manifest is None:
            if parameters["model_dataset_provider"] != "synthetic":
                raise ValueError("registered model dataset manifest is invalid")
        else:
            if not isinstance(dataset_manifest, Mapping):
                raise ValueError("registered model dataset manifest is invalid")
            try:
                canonical_manifest = _canonical(dataset_manifest)
                normalized_manifest = json.loads(canonical_manifest)
            except (TypeError, ValueError):
                raise ValueError("registered model dataset manifest is invalid") from None
            if (
                not isinstance(normalized_manifest, dict)
                or not isinstance(normalized_manifest.get("provider"), str)
                or normalized_manifest["provider"].casefold()
                != parameters["model_dataset_provider"].casefold()
                or hashlib.sha256(canonical_manifest + b"\n").hexdigest()
                != parameters["model_dataset_manifest_sha256"]
            ):
                raise ValueError("registered model dataset manifest is invalid")
            output["model_dataset_manifest"] = normalized_manifest
        review = parameters["model_dataset_license_review"]
        review_fields_base = {
            "provider_plan",
            "terms_url",
            "reviewed_on",
        }
        review_permission_fields_v2 = {
            "source_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
            "personal_research_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        }
        review_fields_v2 = review_fields_base | review_permission_fields_v2 | {
            "rights_review_version",
        }
        if review is not None:
            review_is_v2 = isinstance(review, Mapping) and set(review) == review_fields_v2
            review_permissions_valid = (
                review_is_v2
                and type(review["rights_review_version"]) is int
                and review["rights_review_version"] == 2
                and all(
                    type(review[key]) is bool for key in review_permission_fields_v2
                )
                and all(
                    review[key] is True
                    for key in (
                        "source_retention_allowed",
                        "derived_artifacts_allowed",
                        "personal_research_allowed",
                        "local_visualization_allowed",
                    )
                )
            )
            if (
                parameters["model_dataset_provider"] == "synthetic"
                or not isinstance(review, Mapping)
                or not review_permissions_valid
                or not isinstance(review["provider_plan"], str)
                or not review["provider_plan"].strip()
                or len(review["provider_plan"]) > 256
                or "\n" in review["provider_plan"]
                or "\r" in review["provider_plan"]
                or (
                    parameters["model_dataset_provider"] == "tiingo"
                    and re.search(
                        r"\b(starter|trial)\b",
                        review["provider_plan"],
                        re.IGNORECASE,
                    )
                )
                or not isinstance(review["terms_url"], str)
                or len(review["terms_url"]) > 2048
                or any(character.isspace() for character in review["terms_url"])
                or not isinstance(review["reviewed_on"], str)
            ):
                raise ValueError("registered model dataset review is invalid")
            provider_domain = {
                "tiingo": "tiingo.com",
                "alpaca": "alpaca.markets",
            }[parameters["model_dataset_provider"]]
            try:
                parsed_url = urlsplit(review["terms_url"])
                parsed_url.port
                reviewed_on = date.fromisoformat(review["reviewed_on"])
            except ValueError as exc:
                raise ValueError("registered model dataset review is invalid") from exc
            if (
                reviewed_on.isoformat() != review["reviewed_on"]
                or reviewed_on > date.today()
                or parsed_url.scheme != "https"
                or not parsed_url.hostname
                or not (
                    parsed_url.hostname.casefold() == provider_domain
                    or parsed_url.hostname.casefold().endswith(f".{provider_domain}")
                )
                or parsed_url.username
                or parsed_url.password
            ):
                raise ValueError("registered model dataset review is invalid")
            output["model_dataset_license_review"] = dict(review)
        elif parameters["model_dataset_provider"] != "synthetic":
            raise ValueError("registered model dataset review is invalid")
        if dataset_manifest is not None and normalized_manifest.get("license_review") != review:
            raise ValueError("registered model dataset manifest review does not match")
    for key in sorted(set(parameters) & optional):
        if key in model_fields:
            continue
        value = parameters[key]
        if key == "allocation_method":
            if not isinstance(value, str) or value not in {"equal_weight", "mean_variance"}:
                raise ValueError("allocation_method is invalid")
            output[key] = value
        elif key == "strategy_config_sha256":
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError("strategy_config_sha256 must be a SHA-256 hex digest")
            output[key] = value
        elif key == "universe_snapshot":
            output[key] = snapshot
        elif key == "symbol_max_weights":
            if not isinstance(value, Mapping):
                raise ValueError("symbol_max_weights must be a mapping")
            caps = {}
            for raw_symbol, cap in value.items():
                if not isinstance(raw_symbol, str):
                    raise ValueError("symbol_max_weights must use ticker keys")
                symbol = _symbol(raw_symbol)
                raw_cap = cap
                try:
                    cap = float(cap)
                except (OverflowError, TypeError, ValueError) as exc:
                    raise ValueError("symbol_max_weights must be finite weights in [0, 1]") from exc
                if (
                    symbol in caps
                    or isinstance(raw_cap, bool)
                    or not math.isfinite(cap)
                    or not 0 <= cap <= 1
                ):
                    raise ValueError("symbol_max_weights must be finite weights in [0, 1]")
                caps[symbol] = cap
            output[key] = dict(sorted(caps.items()))
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} must be a finite number")
            try:
                value = float(value)
            except OverflowError as exc:
                raise ValueError(f"{key} must be a finite number") from exc
            if not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number")
            if (
                key in {"max_weight", "min_cash_weight", "max_sector_exposure"}
                and not 0 <= value <= 1
            ):
                raise ValueError(f"{key} must be in [0, 1]")
            if key == "max_weight" and value == 0:
                raise ValueError("max_weight must be positive")
            if key == "risk_aversion" and value <= 0:
                raise ValueError("risk_aversion must be positive")
            if key == "turnover_penalty" and value < 0:
                raise ValueError("turnover_penalty must be nonnegative")
            output[key] = value
    return output


def _safe_label(value: object, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9 ./_;=—-]{0,79}", value
    ):
        raise ValueError(f"{name} must be a short safe label")
    credential_text = re.sub(
        r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", value
    )
    if re.search(
        r"(?i)(?:^|[^a-z0-9])(?:token|secret|password|credential|key)(?:$|[^a-z0-9])",
        credential_text,
    ) or re.search(r"(?i)(?:token|secret|password|credential|key)\s*=", value):
        raise ValueError(f"{name} must not contain credential-like text")
    return value


def _is_aware_iso_datetime(value: str) -> bool:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _normalize_data_availability(
    value: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValueError("data_availability must be an object")
    allowed_fields = {
        "status",
        "basis",
        "signal_cutoff",
        "receipt_lineage_sha256",
        "assumption",
    }
    if not {"status", "basis"} <= set(value) or set(value) - allowed_fields:
        raise ValueError("data_availability fields are invalid")
    try:
        normalized = json.loads(_canonical(value))
    except (TypeError, ValueError):
        raise ValueError("data_availability is not valid JSON") from None
    if not isinstance(normalized, dict):
        raise ValueError("data_availability must be an object")

    statuses = {
        "observed_receipt",
        "reconstructed_assumption",
        "unknown",
        "synthetic_only_not_market_evidence",
    }
    status = normalized["status"]
    if not isinstance(status, str) or status not in statuses:
        raise ValueError("data_availability status is invalid")
    try:
        normalized["basis"] = _safe_label(normalized["basis"], "data availability basis")
    except ValueError:
        raise ValueError("data_availability basis is invalid") from None

    if "signal_cutoff" in normalized:
        cutoff = normalized["signal_cutoff"]
        is_local_time = isinstance(cutoff, str) and re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d America/New_York", cutoff
        )
        is_iso_datetime = isinstance(cutoff, str) and _is_aware_iso_datetime(
            cutoff[:-1] + "+00:00" if cutoff.endswith("Z") else cutoff
        )
        if not is_local_time and not is_iso_datetime:
            raise ValueError("data_availability signal_cutoff is invalid")
    elif status in {"observed_receipt", "reconstructed_assumption"}:
        raise ValueError("data_availability signal_cutoff is required")

    if "receipt_lineage_sha256" in normalized and (
        not isinstance(normalized["receipt_lineage_sha256"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", normalized["receipt_lineage_sha256"])
    ):
        raise ValueError("data_availability receipt_lineage_sha256 is invalid")
    if "assumption" in normalized:
        assumption = normalized["assumption"]
        if (
            not isinstance(assumption, str)
            or not assumption.strip()
            or len(assumption) > 256
            or "\n" in assumption
            or "\r" in assumption
        ):
            raise ValueError("data_availability assumption is invalid")
        normalized["assumption"] = assumption.strip()

    if status == "observed_receipt" and (
        "receipt_lineage_sha256" not in normalized or "assumption" in normalized
    ):
        raise ValueError("data_availability status policy is contradictory")
    if status == "reconstructed_assumption" and (
        "assumption" not in normalized or "receipt_lineage_sha256" in normalized
    ):
        raise ValueError("data_availability status policy is contradictory")
    if status == "unknown" and (
        "receipt_lineage_sha256" in normalized or "assumption" in normalized
    ):
        raise ValueError("data_availability status policy is contradictory")
    if status == "synthetic_only_not_market_evidence" and set(normalized) != {
        "status",
        "basis",
    }:
        raise ValueError("data_availability status policy is contradictory")
    return normalized


def _bar_data(bar: DailyOHLCV) -> dict[str, object]:
    result = {}
    for item in fields(DailyOHLCV):
        if item.name == "retrieved_at":
            continue
        value = getattr(bar, item.name)
        if item.name == "session":
            value = value.isoformat()
        elif item.name == "corporate_action_events":
            if not value:
                continue
            value = [
                {
                    "event_id": event.event_id,
                    "action_type": event.action_type,
                    "process_date": event.process_date.isoformat(),
                    "effective_date": event.effective_date.isoformat(),
                    "record_sha256": event.record_sha256,
                }
                for event in value
            ]
        elif (
            item.name
            in {
                "open",
                "high",
                "low",
                "close",
                "volume",
                "adjusted_open",
                "adjusted_high",
                "adjusted_low",
                "adjusted_close",
                "adjusted_volume",
                "dividend_cash",
                "split_factor",
            }
            and value is not None
        ):
            value = float(value)
        elif item.name == "synthetic_provenance_json" and value is None:
            continue
        result[item.name] = value
    return result


def input_bars_sha256(bars: Iterable[DailyOHLCV]) -> str:
    rows = []
    seen = set()
    for bar in bars:
        if not isinstance(bar, DailyOHLCV):
            raise TypeError("bars must contain DailyOHLCV records")
        key = (bar.session, bar.symbol)
        if key in seen:
            raise ValueError("input bars must have unique symbol/session pairs")
        seen.add(key)
        rows.append(_bar_data(bar))
    if not rows:
        raise ValueError("input bars must not be empty")
    rows.sort(key=lambda row: (row["session"], row["symbol"]))
    return hashlib.sha256(_canonical(rows)).hexdigest()


def _event_data(event: RebalanceEvent) -> dict[str, object]:
    output: dict[str, object] = {
        "signal_session": event.signal_session.isoformat(),
        "execution_session": event.execution_session.isoformat(),
        "signals": [
            {
                "symbol": signal.symbol,
                "expected_absolute_return_5d": signal.expected_absolute_return_5d,
                "expected_benchmark_return_5d": signal.expected_benchmark_return_5d,
                "expected_excess_return_5d": signal.expected_excess_return_5d,
            }
            for signal in sorted(event.signals, key=lambda item: item.symbol)
        ],
        "weights": dict(sorted(event.weights.items())),
        "cash_weight": event.cash_weight,
    }
    if event.actual_weights is not None:
        output["actual_weights"] = dict(sorted(event.actual_weights.items()))
        output["actual_cash_weight"] = event.actual_cash_weight
    if event.optimizer_diagnostics is not None:
        diagnostics = event.optimizer_diagnostics
        if not isinstance(diagnostics, OptimizerDiagnostics):
            raise ValueError("event optimizer diagnostics must be an OptimizerDiagnostics record")
        output["optimizer_diagnostics"] = {
            "expected_return_5d": diagnostics.expected_return_5d,
            "expected_risk_5d": diagnostics.expected_risk_5d,
            "turnover_fraction": diagnostics.turnover_fraction,
            "estimated_cost_fraction": diagnostics.estimated_cost_fraction,
            "actual_sector_exposure": (
                None
                if diagnostics.actual_sector_exposure is None
                else dict(diagnostics.actual_sector_exposure)
            ),
            "target_sector_exposure": (
                None
                if diagnostics.target_sector_exposure is None
                else dict(diagnostics.target_sector_exposure)
            ),
            "sector_classifications": (
                None
                if diagnostics.sector_classifications is None
                else {
                    symbol: dict(sectors)
                    for symbol, sectors in diagnostics.sector_classifications.items()
                }
            ),
        }
    return output


def _canonical_event_rows(events: Iterable[RebalanceEvent]) -> list[dict[str, object]]:
    rows = []
    signal_sessions = set()
    execution_sessions = set()
    for event in events:
        if not isinstance(event, RebalanceEvent):
            raise TypeError("events must contain RebalanceEvent records")
        if (
            not isinstance(event.signal_session, date)
            or isinstance(event.signal_session, datetime)
            or not is_xnys_session(event.signal_session)
            or not isinstance(event.execution_session, date)
            or isinstance(event.execution_session, datetime)
            or event.execution_session != next_xnys_session(event.signal_session)
        ):
            raise ValueError("events must use next-session XNYS dates")
        if event.signal_session in signal_sessions or event.execution_session in execution_sessions:
            raise ValueError("events must have unique signal and execution sessions")
        signal_sessions.add(event.signal_session)
        execution_sessions.add(event.execution_session)
        rows.append(_event_data(event))
    rows.sort(key=lambda row: (row["signal_session"], row["execution_session"]))
    return rows


def _result_data(result: HistoricalBacktestResult) -> dict[str, object]:
    ledger = result.final_ledger
    for entry in ledger.entries:
        fill = entry.fill
        if not isinstance(fill.order_id, str) or not re.fullmatch(
            rf"backtest:\d{{4}}-\d{{2}}-\d{{2}}:{re.escape(fill.symbol)}",
            fill.order_id,
        ):
            raise ValueError("fill order_id must match the T037 backtest format")
    return {
        "daily": [
            {
                "session": snapshot.session.isoformat(),
                "equity": snapshot.equity,
                "cash": snapshot.cash,
                "positions": dict(sorted(snapshot.positions.items())),
            }
            for snapshot in result.daily
        ],
        "final_ledger": {
            "cash": ledger.cash,
            "positions": dict(sorted(ledger.positions.items())),
            "fills": [
                {
                    "fill": {
                        "order_id": entry.fill.order_id,
                        "symbol": entry.fill.symbol,
                        "session": entry.fill.session.isoformat(),
                        "side": entry.fill.side,
                        "requested_quantity": entry.fill.requested_quantity,
                        "filled_quantity": entry.fill.filled_quantity,
                        "unfilled_quantity": entry.fill.unfilled_quantity,
                        "fill_price": entry.fill.fill_price,
                    },
                    "fee": entry.fee,
                    "cash_change": entry.cash_change,
                }
                for entry in ledger.entries
            ],
            "corporate_actions": [
                {
                    "symbol": action.symbol,
                    "session": action.session.isoformat(),
                    "split_factor": action.split_factor,
                    "dividend_cash": action.dividend_cash,
                    "shares_before": action.shares_before,
                    "shares_after": action.shares_after,
                    "cash_change": action.cash_change,
                }
                for action in ledger.corporate_actions
            ],
        },
    }


def _performance_data(performance: BacktestPerformance) -> dict[str, object]:
    def metrics_data(metrics):
        return {item.name: getattr(metrics, item.name) for item in fields(metrics)}

    return {
        "strategy": metrics_data(performance.strategy),
        "benchmark": metrics_data(performance.benchmark),
        "benchmark_relative_return": performance.benchmark_relative_return,
        "tracking_error": performance.tracking_error,
        "information_ratio": performance.information_ratio,
        "benchmark_equity": [
            {"session": point.session.isoformat(), "equity": point.equity}
            for point in performance.benchmark_equity
        ],
    }


class BacktestArtifactStore:
    """Store completed run artifacts below an app-supplied persistent directory."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def write(
        self,
        result: HistoricalBacktestResult,
        performance: BacktestPerformance,
        *,
        code_revision: str,
        parameters: Mapping[str, object],
        events: Iterable[RebalanceEvent],
        bars: Iterable[DailyOHLCV],
        data_availability: Mapping[str, object] | None = None,
        on_run_id: Callable[[str], None] | None = None,
    ) -> str:
        if not isinstance(result, HistoricalBacktestResult):
            raise TypeError("result must be a HistoricalBacktestResult")
        if not isinstance(performance, BacktestPerformance):
            raise TypeError("performance must be a BacktestPerformance")
        if not isinstance(code_revision, str) or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", code_revision.lower()
        ):
            raise ValueError("code_revision must be a full SHA-1 or SHA-256 hex revision")
        if not isinstance(parameters, Mapping):
            raise ValueError("parameters must be a mapping")
        parameters = _run_parameters(parameters)
        data_availability = _normalize_data_availability(data_availability)
        bars = tuple(bars)
        rights_reviews = sorted(
            {bar.rights_review_json for bar in bars if bar.rights_review_json is not None}
        )
        try:
            parsed_reviews = [json.loads(review) for review in rights_reviews]
        except (TypeError, ValueError):
            raise ValueError("data rights review is invalid") from None
        if any(not isinstance(review, dict) for review in parsed_reviews):
            raise ValueError("data rights review is invalid")
        if any(
            review.get("derived_artifacts_allowed") is False
            for review in parsed_reviews
        ):
            raise ValueError("data rights review disallows retained derived artifacts")
        review_by_json = dict(zip(rights_reviews, parsed_reviews, strict=True))
        review_fields_v2 = {
            "rights_review_version",
            "provider",
            "plan_tier",
            "terms_url",
            "reviewed_on",
            "local_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
            "personal_research_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        }
        review_permission_fields_v2 = {
            "local_retention_allowed",
            "derived_artifacts_allowed",
            "cloud_processing_allowed",
            "personal_research_allowed",
            "local_visualization_allowed",
            "redistribution_allowed",
        }
        alpaca_feeds = {"iex", "otc", "sip", "boats"}
        for bar in bars:
            if bar.provider == "synthetic" and bar.data_origin == "synthetic_generated":
                if not is_verified_synthetic_bar(bar):
                    raise ValueError("synthetic generated bar provenance is invalid")
                continue
            review = review_by_json.get(bar.rights_review_json)
            provider = review.get("provider") if isinstance(review, dict) else None
            is_alpaca = provider == "Alpaca"
            is_tiingo = provider == "Tiingo"
            alpaca_feed = review.get("feed") if isinstance(review, dict) else None
            bar_feed = None
            if is_alpaca and isinstance(bar.license, str):
                feed_match = re.fullmatch(
                    r"Alpaca historical bars feed=(iex|otc|sip|boats); "
                    r"adjustment=(?:raw|all); rights unverified",
                    bar.license,
                )
                if feed_match is not None:
                    bar_feed = feed_match.group(1)
            expected_review_fields = review_fields_v2 | ({"feed"} if is_alpaca else set())
            if (
                not isinstance(review, dict)
                or set(review) != expected_review_fields
                or type(review.get("rights_review_version")) is not int
                or review["rights_review_version"] != 2
                or not isinstance(provider, str)
                or not provider.strip()
                or provider not in {"Tiingo", "Alpaca"}
                or provider != bar.provider
                or not isinstance(review.get("plan_tier"), str)
                or not review["plan_tier"].strip()
                or (
                    is_tiingo
                    and re.search(r"\b(starter|trial)\b", review["plan_tier"], re.IGNORECASE)
                )
                or not isinstance(review.get("terms_url"), str)
                or not review["terms_url"].strip()
                or not isinstance(review.get("reviewed_on"), str)
                or not review["reviewed_on"].strip()
                or any(
                    type(review.get(key)) is not bool
                    for key in review_permission_fields_v2
                )
                or any(
                    review[key] is not True
                    for key in (
                        "local_retention_allowed",
                        "personal_research_allowed",
                        "derived_artifacts_allowed",
                        "local_visualization_allowed",
                    )
                )
                or (is_alpaca and not isinstance(alpaca_feed, str))
                or (is_alpaca and alpaca_feed not in alpaca_feeds)
                or (is_alpaca and bar_feed != alpaca_feed)
            ):
                raise ValueError("data rights review does not affirm required backtest uses")
            provider_domain = "alpaca.markets" if is_alpaca else "tiingo.com"
            try:
                parsed_terms_url = urlsplit(review["terms_url"])
                parsed_terms_url.port
                review_date = date.fromisoformat(review["reviewed_on"])
            except ValueError:
                raise ValueError("data rights review is invalid") from None
            if (
                parsed_terms_url.scheme != "https"
                or not parsed_terms_url.hostname
                or not (
                    parsed_terms_url.hostname.casefold() == provider_domain
                    or parsed_terms_url.hostname.casefold().endswith(f".{provider_domain}")
                )
                or parsed_terms_url.username
                or parsed_terms_url.password
                or any(character.isspace() for character in review["terms_url"])
                or review_date.isoformat() != review["reviewed_on"]
                or review_date > date.today()
            ):
                raise ValueError("data rights review is invalid")
        fingerprint = input_bars_sha256(bars)
        expected_performance = analyze_backtest(
            result, (bar for bar in bars if bar.symbol == "SPY")
        )

        expected_sessions = tuple(snapshot.session for snapshot in result.daily)
        if (
            not expected_sessions
            or tuple(point.session for point in performance.benchmark_equity) != expected_sessions
        ):
            raise ValueError("benchmark equity sessions must exactly match daily snapshots")
        if performance.strategy != expected_performance.strategy:
            raise ValueError("strategy metrics do not match backtest result")
        if (
            performance.benchmark != expected_performance.benchmark
            or performance.benchmark_equity != expected_performance.benchmark_equity
            or performance.benchmark_relative_return
            != expected_performance.benchmark_relative_return
            or performance.tracking_error != expected_performance.tracking_error
            or performance.information_ratio != expected_performance.information_ratio
        ):
            raise ValueError("benchmark metrics do not match SPY bars")

        event_rows = _canonical_event_rows(events)
        result_event_rows = _canonical_event_rows(result.events)
        if event_rows != result_event_rows:
            raise ValueError("events must match the effective events in the backtest result")
        provider_labels = sorted({_safe_label(bar.provider, "bar provider") for bar in bars})
        license_labels = sorted({_safe_label(bar.license, "bar license") for bar in bars})
        data_origins = sorted({bar.data_origin for bar in bars})
        corporate_actions_statuses = sorted(
            {bar.corporate_actions_status for bar in bars}
        )
        result_data = _result_data(result)
        performance_data = _performance_data(performance)
        manifest = {
            "code_revision": code_revision.lower(),
            "shared_core_version": version("quantlab-core"),
            "parameters": parameters,
            "events": result_event_rows,
            "input_bars_sha256": fingerprint,
            "provider_labels": provider_labels,
            "license_labels": license_labels,
            "data_origins": data_origins,
            "corporate_actions_statuses": corporate_actions_statuses,
            "operator_rights_attestations": [
                {"status": "unverified", "review": review} for review in parsed_reviews
            ],
            "result_payload_sha256": hashlib.sha256(
                _canonical({"result": result_data, "performance": performance_data})
            ).hexdigest(),
        }
        if data_availability is not None:
            manifest["data_availability"] = data_availability
        run_id = hashlib.sha256(_canonical(manifest)).hexdigest()
        if on_run_id is not None:
            on_run_id(run_id)
        payload = {
            "run_id": run_id,
            "manifest": manifest,
            "result": result_data,
            "performance": performance_data,
        }
        artifact_bytes = _canonical(payload)
        destination = self.root / f"{run_id}.json"

        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".store.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                existing = _read_regular_artifact(destination)
            except FileNotFoundError:
                existing = None
            if existing is not None:
                if existing == artifact_bytes:
                    return run_id
                raise ValueError("run ID already exists with different artifact contents")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=self.root, prefix=f".{run_id}.", delete=False
                ) as file:
                    temporary = Path(file.name)
                    file.write(artifact_bytes)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, destination)
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                if temporary is not None and temporary.exists():
                    temporary.unlink()
        return run_id

    def read(self, run_id: str, *, bars: Iterable[DailyOHLCV] | None = None) -> dict[str, object]:
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{64}", run_id):
            raise ValueError("run_id must be a lowercase SHA-256 hex digest")
        payload = json.loads(_read_regular_artifact(self.root / f"{run_id}.json").decode("utf-8"))
        if payload.get("run_id") != run_id:
            raise ValueError("artifact run ID does not match its filename")
        if hashlib.sha256(_canonical(payload["manifest"])).hexdigest() != run_id:
            raise ValueError("artifact manifest does not match its run ID")
        if "data_availability" in payload["manifest"]:
            _normalize_data_availability(payload["manifest"]["data_availability"])
        result_payload_sha256 = payload["manifest"].get("result_payload_sha256")
        if not isinstance(result_payload_sha256, str):
            raise ValueError("artifact manifest is missing its result payload digest")
        if (
            hashlib.sha256(
                _canonical({"result": payload["result"], "performance": payload["performance"]})
            ).hexdigest()
            != result_payload_sha256
        ):
            raise ValueError("artifact result and performance do not match their manifest digest")
        if bars is not None:
            actual = input_bars_sha256(bars)
            if actual != payload["manifest"].get("input_bars_sha256"):
                raise ValueError("local bars do not match the recorded input fingerprint")
        return payload
