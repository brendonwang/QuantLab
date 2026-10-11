import unittest

import polars as pl
from quantlab_core import momentum_baseline_predictions


class MomentumBaselinePredictionTests(unittest.TestCase):
    def test_forecasts_are_exact_and_rows_are_sorted(self):
        features = pl.DataFrame(
            {
                "session": ["2024-01-03", "2024-01-02"],
                "symbol": ["BBB", "AAA"],
                "momentum_20": [0.21, 0.0],
                "spy_momentum_20": [0.1, 0.0],
            }
        )

        result = momentum_baseline_predictions(features)

        self.assertEqual(
            result.columns,
            [
                "session",
                "symbol",
                "expected_absolute_return_5d",
                "expected_benchmark_return_5d",
                "expected_excess_return_5d",
            ],
        )
        self.assertEqual(result["symbol"].to_list(), ["AAA", "BBB"])
        self.assertAlmostEqual(result["expected_absolute_return_5d"][1], 1.21**0.25 - 1)
        self.assertAlmostEqual(result["expected_benchmark_return_5d"][1], 1.1**0.25 - 1)
        self.assertAlmostEqual(
            result["expected_excess_return_5d"][1], (1.21**0.25 - 1) - (1.1**0.25 - 1)
        )

    def test_empty_input_keeps_output_schema(self):
        features = pl.DataFrame(
            schema={
                "session": pl.Date,
                "symbol": pl.String,
                "momentum_20": pl.Float64,
                "spy_momentum_20": pl.Float64,
            }
        )

        result = momentum_baseline_predictions(features)

        self.assertEqual(result.height, 0)
        self.assertEqual(
            result.columns,
            [
                "session",
                "symbol",
                "expected_absolute_return_5d",
                "expected_benchmark_return_5d",
                "expected_excess_return_5d",
            ],
        )

    def test_rejects_missing_or_invalid_momentum_inputs(self):
        with self.assertRaisesRegex(TypeError, "Polars DataFrame"):
            momentum_baseline_predictions([])

        with self.assertRaisesRegex(ValueError, "missing required"):
            momentum_baseline_predictions(pl.DataFrame({"session": [], "symbol": []}))

        for value in (None, float("nan"), float("inf"), -1.0):
            for column in ("momentum_20", "spy_momentum_20"):
                features = pl.DataFrame(
                    {
                        "session": ["2024-01-02"],
                        "symbol": ["AAA"],
                        "momentum_20": [0.0],
                        "spy_momentum_20": [0.0],
                    }
                ).with_columns(pl.lit(value, dtype=pl.Float64).alias(column))
                with self.subTest(value=value, column=column), self.assertRaisesRegex(
                    ValueError, "momentum inputs"
                ):
                    momentum_baseline_predictions(features)

        nonnumeric = pl.DataFrame(
            {
                "session": ["2024-01-02"],
                "symbol": ["AAA"],
                "momentum_20": pl.Series(["invalid"], dtype=pl.Object),
                "spy_momentum_20": [0.0],
            }
        )
        with self.assertRaisesRegex(ValueError, "momentum inputs"):
            momentum_baseline_predictions(nonnumeric)


if __name__ == "__main__":
    unittest.main()
