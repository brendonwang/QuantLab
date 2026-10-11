"""Forward-return labels aligned to next-session execution."""

import numpy as np


def five_session_forward_return(open_prices: np.ndarray) -> np.ndarray:
    """Return open[t+6] / open[t+1] - 1 for every available signal session t.

    The last six input sessions cannot have a complete label and are omitted.
    """
    prices = np.asarray(open_prices, dtype=float)
    if prices.ndim != 1:
        raise ValueError("open_prices must be one-dimensional")
    if prices.size < 7:
        raise ValueError("open_prices must contain at least 7 sessions")
    if not np.isfinite(prices).all():
        raise ValueError("open_prices must contain only finite values")
    if (prices <= 0).any():
        raise ValueError("open_prices must contain only positive values")
    return prices[6:] / prices[1:-5] - 1.0
