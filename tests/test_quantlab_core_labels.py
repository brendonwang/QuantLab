import unittest

import numpy as np
from quantlab_core import five_session_forward_return


class FiveSessionForwardReturnTests(unittest.TestCase):
    def test_uses_next_open_through_sixth_open(self):
        prices = np.array([100, 101, 102, 103, 104, 105, 107, 108, 109])
        np.testing.assert_allclose(
            five_session_forward_return(prices),
            [107 / 101 - 1, 108 / 102 - 1, 109 / 103 - 1],
        )

    def test_rejects_invalid_shape_nonfinite_and_nonpositive_prices(self):
        for prices, message in [
            (np.ones((7, 1)), "one-dimensional"),
            (np.ones(6), "at least 7"),
            (np.array([1, 1, 1, 1, 1, np.nan, 1]), "finite"),
            (np.array([1, 1, 1, 1, 1, 0, 1]), "positive"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                five_session_forward_return(prices)


if __name__ == "__main__":
    unittest.main()
