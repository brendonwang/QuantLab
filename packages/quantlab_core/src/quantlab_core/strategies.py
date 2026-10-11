"""Baseline strategy forecasts."""

from math import isfinite

import polars as pl


def momentum_baseline_predictions(features: pl.DataFrame) -> pl.DataFrame:
    """Forecast five-session asset and SPY returns from 20-session momentum."""
    if not isinstance(features, pl.DataFrame):
        raise TypeError("features must be a Polars DataFrame")
    required = {"session", "symbol", "momentum_20", "spy_momentum_20"}
    missing = required - set(features.columns)
    if missing:
        raise ValueError(f"missing required feature columns: {', '.join(sorted(missing))}")

    for row in features.select("momentum_20", "spy_momentum_20").iter_rows():
        for value in row:
            try:
                valid = value is not None and isfinite(value) and value > -1
            except (TypeError, ValueError):
                valid = False
            if not valid:
                raise ValueError("momentum inputs must be finite and greater than -1")

    return (
        features.select(
            "session",
            "symbol",
            ((1 + pl.col("momentum_20")) ** 0.25 - 1).alias("expected_absolute_return_5d"),
            ((1 + pl.col("spy_momentum_20")) ** 0.25 - 1).alias("expected_benchmark_return_5d"),
        )
        .with_columns(
            (pl.col("expected_absolute_return_5d") - pl.col("expected_benchmark_return_5d")).alias(
                "expected_excess_return_5d"
            )
        )
        .sort(["session", "symbol"])
    )
