"""Trend following on daily bars (time-series momentum, Donchian-style entry).

Long when the close makes a new N-day high while above its long-term average; managed with an ATR
trailing stop and closed when the close falls back below the long-term average. Trend following has
decades of documented results across markets (e.g. Moskowitz, Ooi & Pedersen 2012; Faber 2007), which
is why it is a research candidate; whether it works on these instruments after costs is for the
research report to say.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from tia.analytics.indicators import sma
from tia.strategies.base import ExitPolicy, VectorSignals, VectorStrategy


class TrendFollowing(VectorStrategy):
    id = "trend_following"
    name = "Trend Following"
    description = (
        "Daily, long only. Buys when the close makes a new N-day high while above its 200-day average. "
        "Exits on an ATR trailing stop, or at the next open after a close below the 200-day average. "
        "No fixed target: winners are allowed to run."
    )
    version = 1
    style = "trend"
    timeframes = ("1d",)
    research_timeframes = ("1d",)
    enabled_by_default = False
    paper_ready = False  # exits need the Stage C paper engine
    default_params = {"breakout_n": 50, "trend_n": 200, "trail_atr": 3.0}
    research_grid = {"breakout_n": [20, 50, 100], "trail_atr": [2.0, 3.0, 4.0]}

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> VectorSignals:
        c = frame["close"].to_numpy(float)
        atr = frame["atr14"].to_numpy(float)
        n, t = int(params["breakout_n"]), int(params["trend_n"])
        ma = sma(c, t)
        prior_high = pd.Series(c).shift(1).rolling(n, min_periods=n).max().to_numpy()
        with np.errstate(invalid="ignore"):
            long = (c > ma) & (c > prior_high) & np.isfinite(atr) & (atr > 0)
            exit_long = c < ma
        return VectorSignals(
            long=long, short=np.zeros(len(c), dtype=bool), stop_dist=float(params["trail_atr"]) * atr,
            exit_long=exit_long,
        )

    def exit_policy(self, params: dict[str, Any]) -> ExitPolicy:
        return ExitPolicy(use_target=False, trail_atr=float(params["trail_atr"]), exit_on_signal=True)

    def reasons(self, frame: pd.DataFrame, i: int, direction: str, params: dict[str, Any]) -> list[str]:
        c = frame["close"].to_numpy(float)
        t = int(params["trend_n"])
        ma = sma(c, t)[i]
        return [
            f"Close {c[i]:.2f} is a new {int(params['breakout_n'])}-day high",
            f"Above the {t}-day average ({ma:.2f})",
            f"Trailing stop {params['trail_atr']:g} ATR; exit if the close falls below the {t}-day average",
        ]
