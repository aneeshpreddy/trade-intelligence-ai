"""One entry point that turns OHLCV bars into the analysed frame used by the pipeline, strategies,
backtester and chart API. Because every component is causal, row i of the result only depends on
bars <= i, so the same function serves live (point-in-time) and historical replay.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from tia import market_calendar as cal
from tia.analytics.indicators import compute_indicators
from tia.analytics.market_state import compute_market_state
from tia.analytics.patterns import detect_patterns


def session_keys(ts: pd.Series, market: str) -> np.ndarray:
    tz = cal.SESSIONS[market][0]
    return pd.to_datetime(ts, utc=True).dt.tz_convert(tz).dt.date.astype(str).to_numpy()


def analyze_frame(bars: pd.DataFrame, market: str, timeframe: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """`bars`: columns ts (UTC), open, high, low, close, volume, sorted by ts, RangeIndex.

    Returns (frame, patterns): frame = bars + indicator + market-state columns;
    patterns = long-format detections with `pos` referencing frame rows.
    """
    bars = bars.reset_index(drop=True)
    intraday = timeframe != "1d"
    keys = session_keys(bars["ts"], market) if intraday else None
    ind = compute_indicators(bars, keys)
    state = compute_market_state(bars["close"].to_numpy(float), ind)
    frame = pd.concat([bars, ind, state], axis=1)
    if intraday:
        frame["session"] = keys
    patterns = detect_patterns(bars)
    return frame, patterns
