"""Market state: a compact, explainable summary of trend, momentum and volatility per bar.

trend_score (-100..100) sums, with every distance measured in ATRs so tiny gaps earn few points:
  close vs EMA20 (+-15, full at 1 ATR), EMA20 vs EMA50 (+-20, full at 1 ATR),
  EMA50 vs EMA200 (+-15, full at 2 ATRs),
  EMA20 slope over 5 bars in ATRs (+-20), and directional movement (+DI vs -DI, +-30, scaled by ADX/25).
momentum_score (-100..100) = 60% RSI distance from 50 + 40% MACD histogram measured in ATRs.
volatility = percentile of ATR% over the last 100 bars: LOW < 30th, HIGH > 70th.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

STATE_VERSION = "state-1.1"


def _gap(a: np.ndarray, b: np.ndarray, atr: np.ndarray, full_at: float) -> np.ndarray:
    """(a - b) in ATRs, scaled so `full_at` ATRs = 1, clipped to [-1, 1]; 0 where undefined."""
    with np.errstate(divide="ignore", invalid="ignore"):
        g = (a - b) / (atr * full_at)
    return np.clip(np.nan_to_num(g, nan=0.0, posinf=0.0, neginf=0.0), -1, 1)


def compute_market_state(close: np.ndarray, ind: pd.DataFrame) -> pd.DataFrame:
    close = np.asarray(close, dtype=float)
    e20, e50, e200 = (ind[k].to_numpy(float) for k in ("ema20", "ema50", "ema200"))
    atr = ind["atr14"].to_numpy(float)
    adx = np.nan_to_num(ind["adx14"].to_numpy(float), nan=0.0)
    pdi = np.nan_to_num(ind["plus_di"].to_numpy(float), nan=0.0)
    mdi = np.nan_to_num(ind["minus_di"].to_numpy(float), nan=0.0)

    slope = np.full(close.shape, np.nan)
    slope[5:] = e20[5:] - e20[:-5]
    with np.errstate(divide="ignore", invalid="ignore"):
        slope_atr = np.nan_to_num(slope / atr, nan=0.0, posinf=0.0, neginf=0.0)
        di = np.where(pdi + mdi > 0, (pdi - mdi) / (pdi + mdi), 0.0)

    trend = (
        15 * _gap(close, e20, atr, 1.0)
        + 20 * _gap(e20, e50, atr, 1.0)
        + 15 * _gap(e50, e200, atr, 2.0)
        + np.clip(slope_atr * 20, -20, 20)
        + 30 * di * np.minimum(1.0, adx / 25.0)
    )
    trend = np.clip(trend, -100, 100)
    trend = np.where(np.isfinite(e50), trend, 0.0)  # not enough history yet

    rsi = ind["rsi14"].to_numpy(float)
    hist = ind["macd_hist"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        hist_atr = np.nan_to_num(hist / atr, nan=0.0, posinf=0.0, neginf=0.0)
    momentum = 0.6 * np.nan_to_num((rsi - 50) * 2, nan=0.0) + 0.4 * np.clip(hist_atr * 200, -100, 100)
    momentum = np.clip(momentum, -100, 100)

    with np.errstate(divide="ignore", invalid="ignore"):
        atr_pct = atr / close * 100
    pct_rank = pd.Series(atr_pct).rolling(100, min_periods=20).rank(pct=True).to_numpy()

    out = pd.DataFrame(index=ind.index)
    out["trend_score"] = np.round(trend, 1)
    out["momentum_score"] = np.round(momentum, 1)
    out["volatility_pct"] = atr_pct
    out["trend_state"] = np.select([trend >= 25, trend <= -25], ["BULLISH", "BEARISH"], "SIDEWAYS")
    out["momentum"] = np.select(
        [momentum >= 50, momentum >= 15, momentum <= -50, momentum <= -15],
        ["STRONG_UP", "UP", "STRONG_DOWN", "DOWN"],
        "NEUTRAL",
    )
    out["volatility"] = np.select(
        [pct_rank < 0.3, pct_rank > 0.7], ["LOW", "HIGH"], "NORMAL"
    )
    return out
