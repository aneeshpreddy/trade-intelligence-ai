"""Index trend with a volatility filter (pre-registered in docs/PREREGISTRATION.md, Idea A).

Daily, long only, broad indices and index funds only. Buys a new N-day closing high while the index is in
an uptrend (above its 200-day average and above where it was 126 trading days ago), optionally skipping
entries when 20-day realized volatility is unusually high for the past year. Managed with an ATR trailing
stop and closed after a close below the 200-day average. Time-series momentum (Moskowitz, Ooi & Pedersen
2012) and volatility-managed portfolios (Moreira & Muir 2017) are the documented ideas behind it; whether
it works on these instruments after costs is for the research report to say.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from tia.analytics.indicators import sma
from tia.strategies.base import ExitPolicy, VectorSignals, VectorStrategy

TREND_N = 200
MOMENTUM_N = 126
VOL_N = 20
VOL_LOOKBACK = 252
VOL_PCTL = 0.80

INDEX_UNIVERSE = (
    "NSE:NIFTY", "NSE:BANKNIFTY", "NSE:NIFTYNXT50", "NSE:FINNIFTY",
    "NYSE:SPY", "NASDAQ:QQQ", "NYSE:IWM", "NYSE:DIA",
)


def realized_vol(close: np.ndarray, n: int = VOL_N) -> np.ndarray:
    """Standard deviation of daily log returns over the last n days (not annualised)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        lr = np.log(close / np.roll(close, 1))
    lr[0] = np.nan
    return pd.Series(lr).rolling(n, min_periods=n).std(ddof=1).to_numpy()


def high_vol(close: np.ndarray) -> np.ndarray:
    """True where 20-day realized vol is above the 80th percentile of its last 252 readings (today
    included). Also True while there is not yet a year of readings: no entries without the filter's view."""
    vol = realized_vol(close)
    q = pd.Series(vol).rolling(VOL_LOOKBACK, min_periods=VOL_LOOKBACK).quantile(VOL_PCTL).to_numpy()
    with np.errstate(invalid="ignore"):
        return ~(vol <= q)


class IndexTrend(VectorStrategy):
    id = "index_trend"
    name = "Index Trend"
    description = (
        "Daily, long only, broad indices only. Buys a new N-day closing high while the index is above its "
        "200-day average and above its level 6 months ago; optionally skips entries when volatility is in the "
        "top 20% of the past year. Exits on an ATR trailing stop, or at the next open after a close below the "
        "200-day average."
    )
    version = 1
    style = "trend"
    timeframes = ("1d",)
    research_timeframes = ("1d",)
    enabled_by_default = False
    universe = INDEX_UNIVERSE
    default_params = {"breakout_n": 50, "trail_atr": 4.0, "vol_filter": True}
    research_grid = {"breakout_n": [20, 50], "trail_atr": [3.0, 4.0], "vol_filter": [True, False]}

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> VectorSignals:
        c = frame["close"].to_numpy(float)
        atr = frame["atr14"].to_numpy(float)
        n = int(params["breakout_n"])
        ma = sma(c, TREND_N)
        past = pd.Series(c).shift(MOMENTUM_N).to_numpy()
        prior_high = pd.Series(c).shift(1).rolling(n, min_periods=n).max().to_numpy()
        with np.errstate(invalid="ignore"):
            long = (c > ma) & (c > past) & (c > prior_high) & np.isfinite(atr) & (atr > 0)
            if params["vol_filter"]:
                long &= ~high_vol(c)
            exit_long = c < ma
        return VectorSignals(
            long=long, short=np.zeros(len(c), dtype=bool), stop_dist=float(params["trail_atr"]) * atr,
            exit_long=exit_long,
        )

    def exit_policy(self, params: dict[str, Any]) -> ExitPolicy:
        return ExitPolicy(use_target=False, trail_atr=float(params["trail_atr"]), exit_on_signal=True)

    def reasons(self, frame: pd.DataFrame, i: int, direction: str, params: dict[str, Any]) -> list[str]:
        c = frame["close"].to_numpy(float)
        ma = sma(c, TREND_N)[i]
        out = [
            f"Close {c[i]:.2f} is a new {int(params['breakout_n'])}-day high",
            f"Above the {TREND_N}-day average ({ma:.2f}) and above its level {MOMENTUM_N} days ago "
            f"({c[i - MOMENTUM_N]:.2f})" if i >= MOMENTUM_N else f"Above the {TREND_N}-day average ({ma:.2f})",
        ]
        if params["vol_filter"]:
            out.append("Volatility is not in the top 20% of the past year")
        out.append(f"Trailing stop {params['trail_atr']:g} ATR; exit if the close falls below the {TREND_N}-day average")
        return out
