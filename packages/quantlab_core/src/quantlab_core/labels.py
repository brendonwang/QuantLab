"""Forward-return labels aligned to next-session execution."""

import numpy as np

LABEL_ENTRY_OFFSET_SESSIONS = 1
LABEL_END_OFFSET_SESSIONS = 6


def five_session_forward_return(open_prices: np.ndarray) -> np.ndarray:
    """Return open[t+6] / open[t+1] - 1 for every available signal session t.

    The entry is open[t+1], the label ends at open[t+6], and the last six
    input sessions cannot have a complete label.
    """
    prices = np.asarray(open_prices, dtype=float)
    if prices.ndim != 1:
        raise ValueError("open_prices must be one-dimensional")
    if prices.size <= LABEL_END_OFFSET_SESSIONS:
        raise ValueError("open_prices must contain at least 7 sessions")
    if not np.isfinite(prices).all():
        raise ValueError("open_prices must contain only finite values")
    if (prices <= 0).any():
        raise ValueError("open_prices must contain only positive values")
    entry_stop = prices.size - LABEL_END_OFFSET_SESSIONS + LABEL_ENTRY_OFFSET_SESSIONS
    return prices[LABEL_END_OFFSET_SESSIONS:] / prices[LABEL_ENTRY_OFFSET_SESSIONS:entry_stop] - 1.0
