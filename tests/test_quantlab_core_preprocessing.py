import unittest

import polars as pl
from quantlab_core import FEATURE_COLUMNS, FeatureStandardizer


def frame(rows):
    return pl.DataFrame(rows, schema=FEATURE_COLUMNS, orient="row")


class FeatureStandardizerTests(unittest.TestCase):
    def test_uses_training_statistics_and_scales_constant_columns_safely(self):
        constant_index = FEATURE_COLUMNS.index("dollar_volume")
        train_rows = [[1.0] * len(FEATURE_COLUMNS), [3.0] * len(FEATURE_COLUMNS)]
        for row in train_rows:
            row[constant_index] = 7.0
        validation_row = [5.0] * len(FEATURE_COLUMNS)
        validation_row[constant_index] = 7.0
        training = frame(train_rows)
        validation = frame([validation_row])
        scaler = FeatureStandardizer().fit(training)
        scaled_training = scaler.transform(training)
        scaled_validation = scaler.transform(validation)

        self.assertEqual(scaled_training["momentum_5"].to_list(), [-1.0, 1.0])
        self.assertEqual(scaled_validation["momentum_5"][0], 3.0)
        self.assertEqual(scaled_training["dollar_volume"].to_list(), [0.0, 0.0])
        self.assertEqual(scaled_validation["dollar_volume"][0], 0.0)

    def test_requires_explicit_fit_exact_schema_and_finite_values(self):
        valid = frame([[1.0] * len(FEATURE_COLUMNS)])
        with self.assertRaisesRegex(RuntimeError, "fit"):
            FeatureStandardizer().transform(valid)
        with self.assertRaisesRegex(ValueError, "ordered feature schema"):
            FeatureStandardizer().fit(valid.with_columns(pl.lit("AAA").alias("symbol")))
        with self.assertRaisesRegex(ValueError, "null, NaN, or infinite"):
            FeatureStandardizer().fit(frame([[float("nan")] + [1.0] * (len(FEATURE_COLUMNS) - 1)]))

    def test_rejects_finite_values_that_overflow_preprocessing_statistics(self):
        rows = [[1.0] * len(FEATURE_COLUMNS), [1.0] * len(FEATURE_COLUMNS)]
        rows[0][0] = rows[1][0] = 1e308
        with self.assertRaisesRegex(ValueError, "non-finite preprocessing statistics"):
            FeatureStandardizer().fit(frame(rows))


if __name__ == "__main__":
    unittest.main()
