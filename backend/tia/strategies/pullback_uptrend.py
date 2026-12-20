"""Buying short pullbacks in an uptrend (2-day RSI), on daily bars.

Long when a very short-term oscillator is deeply oversold while the close is above its 200-day average;
sold when the close recovers above a short moving average or after a few days. Short-term reversal in
equity indices is a well-known effect, popular with practitioners (e.g. Connors & Alvarez); it may have
weakened as it became known, which the research report tests.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from tia.analytics.indicators import rsi, sma
from tia.strategies.base import ExitPolicy, VectorSignals, VectorStrategy


class PullbackUptrend(VectorStrategy):
    id = "pullback_uptrend"
    name = "Pullback in Uptrend"
    description = (
        "Daily, long only. Buys at the next open when the 2-day RSI drops below a threshold while the "
        "close is above its 200-day average. Sells at the next open after the close recovers above a short "
        "moving average, or after a maximum number of days. A protective stop of a few ATRs caps the loss."
    )
    version = 1
    style = "reversal"
    timeframes = ("1d",)
    research_timeframes = ("1d",)
    enabled_by_default = False
    paper_ready = False  # exits need the Stage C paper engine
    default_params = {"rsi_n": 2, "rsi_entry": 10.0, "trend_n": 200, "exit_ma": 5, "stop_atr": 3.0, "max_bars": 10}
    research_grid = {"rsi_entry": [5.0, 10.0, 15.0], "exit_ma": [3, 5, 10]}

    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> VectorSignals:
        c = frame["close"].to_numpy(float)
        atr = frame["atr14"].to_numpy(float)
        osc = rsi(c, int(params["rsi_n"]))
        ma = sma(c, int(params["trend_n"]))
        exit_ma = sma(c, int(params["exit_ma"]))
        with np.errstate(invalid="ignore"):
            long = (c > ma) & (osc < float(params["rsi_entry"])) & np.isfinite(atr) & (atr > 0)
            exit_long = c > exit_ma
        return VectorSignals(
            long=long, short=np.zeros(len(c), dtype=bool), stop_dist=float(params["stop_atr"]) * atr,
            exit_long=exit_long,
        )

    def exit_policy(self, params: dict[str, Any]) -> ExitPolicy:
        return ExitPolicy(use_target=False, exit_on_signal=True, max_bars=int(params["max_bars"]))

    def reasons(self, frame: pd.DataFrame, i: int, direction: str, params: dict[str, Any]) -> list[str]:
        c = frame["close"].to_numpy(float)
        osc = rsi(c, int(params["rsi_n"]))[i]
        return [
            f"{int(params['rsi_n'])}-day RSI {osc:.0f}, below {params['rsi_entry']:g}: a sharp short-term dip",
            f"Above the {int(params['trend_n'])}-day average: the longer trend is up",
            f"Exit when the close recovers above the {int(params['exit_ma'])}-day average, or after "
            f"{int(params['max_bars'])} days; stop {params['stop_atr']:g} ATR",
        ]
