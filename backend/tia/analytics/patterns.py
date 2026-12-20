"""Candlestick pattern detection.

Detection at bar i uses bars <= i only. A detected pattern is a *candidate*: it is confirmed when the
next bar closes beyond it (above the pattern high for bullish patterns, below the low for bearish).
Strategies must check that confirmation themselves and never trade a pattern alone.

Strength (0-100) blends the pattern's base reliability, body size relative to recent bodies, volume
relative to its 20-bar average and whether the preceding trend gives the pattern context.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PATTERN_VERSION = "pat-1.0"

BASE_STRENGTH = {
    "Doji": 25,
    "Hammer": 45,
    "Hanging Man": 40,
    "Inverted Hammer": 38,
    "Shooting Star": 45,
    "Bullish Engulfing": 55,
    "Bearish Engulfing": 55,
    "Bullish Harami": 35,
    "Bearish Harami": 35,
    "Piercing Line": 48,
    "Dark Cloud Cover": 48,
    "Morning Star": 60,
    "Evening Star": 60,
    "Three White Soldiers": 58,
    "Three Black Crows": 58,
    "Bullish Marubozu": 40,
    "Bearish Marubozu": 40,
}

DIRECTION = {
    "Doji": "NEUTRAL",
    "Hammer": "BULLISH",
    "Inverted Hammer": "BULLISH",
    "Bullish Engulfing": "BULLISH",
    "Bullish Harami": "BULLISH",
    "Piercing Line": "BULLISH",
    "Morning Star": "BULLISH",
    "Three White Soldiers": "BULLISH",
    "Bullish Marubozu": "BULLISH",
    "Hanging Man": "BEARISH",
    "Shooting Star": "BEARISH",
    "Bearish Engulfing": "BEARISH",
    "Bearish Harami": "BEARISH",
    "Dark Cloud Cover": "BEARISH",
    "Evening Star": "BEARISH",
    "Three Black Crows": "BEARISH",
    "Bearish Marubozu": "BEARISH",
}


def _shift(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(x.shape, np.nan)
    if k < len(x):
        out[k:] = x[: len(x) - k]
    return out


def detect_patterns(bars: pd.DataFrame) -> pd.DataFrame:
    """Return long-format detections: columns [pos, pattern_name, direction, strength_score].

    `pos` is the integer position of the bar within `bars`.
    """
    o = bars["open"].to_numpy(float)
    h = bars["high"].to_numpy(float)
    lo = bars["low"].to_numpy(float)
    c = bars["close"].to_numpy(float)
    v = bars["volume"].to_numpy(float)

    body = np.abs(c - o)
    rng = h - lo
    upper = h - np.maximum(o, c)
    lower = np.minimum(o, c) - lo
    bull = c > o
    bear = c < o
    avg_body = _shift(pd.Series(body).rolling(10, min_periods=5).mean().to_numpy(), 1)
    vol_avg = _shift(pd.Series(v).rolling(20, min_periods=5).mean().to_numpy(), 1)

    # Preceding trend over the 5 bars before this one
    c1, c5 = _shift(c, 1), _shift(c, 6)
    down_before = c1 < c5
    up_before = c1 > c5

    o1, _h1, _l1, cl1, b1 = _shift(o, 1), _shift(h, 1), _shift(lo, 1), _shift(c, 1), _shift(body, 1)
    o2, cl2, b2 = _shift(o, 2), _shift(c, 2), _shift(body, 2)
    bull1, bear1 = cl1 > o1, cl1 < o1
    bull2, bear2 = cl2 > o2, cl2 < o2
    long_body = body > avg_body
    long1 = b1 > avg_body
    long2 = b2 > _shift(avg_body, 2)

    with np.errstate(invalid="ignore"):
        hammer_shape = (rng > 0) & (body >= 0.05 * rng) & (lower >= 2 * body) & (upper <= 0.15 * rng)
        inv_shape = (rng > 0) & (body >= 0.05 * rng) & (upper >= 2 * body) & (lower <= 0.15 * rng)
        mid1 = (o1 + cl1) / 2
        mid2 = (o2 + cl2) / 2
        masks: dict[str, np.ndarray] = {
            "Doji": (rng > 0) & (body <= 0.08 * rng),
            "Hammer": hammer_shape & down_before,
            "Hanging Man": hammer_shape & up_before,
            "Inverted Hammer": inv_shape & down_before,
            "Shooting Star": inv_shape & up_before,
            "Bullish Engulfing": bear1 & bull & (o <= cl1) & (c >= o1) & (body > b1),
            "Bearish Engulfing": bull1 & bear & (o >= cl1) & (c <= o1) & (body > b1),
            "Bullish Harami": bear1 & long1 & bull & (o >= cl1) & (c <= o1) & (body < 0.6 * b1),
            "Bearish Harami": bull1 & long1 & bear & (o <= cl1) & (c >= o1) & (body < 0.6 * b1),
            "Piercing Line": bear1 & long1 & bull & (o < cl1) & (c > mid1) & (c < o1),
            "Dark Cloud Cover": bull1 & long1 & bear & (o > cl1) & (c < mid1) & (c > o1),
            "Morning Star": bear2 & long2 & (b1 < 0.35 * b2) & bull & (c > mid2),
            "Evening Star": bull2 & long2 & (b1 < 0.35 * b2) & bear & (c < mid2),
            "Three White Soldiers": bull & bull1 & bull2 & long_body & long1 & (c > cl1) & (cl1 > cl2)
            & (o > o1) & (o < cl1) & (upper < 0.25 * body),
            "Three Black Crows": bear & bear1 & bear2 & long_body & long1 & (c < cl1) & (cl1 < cl2)
            & (o < o1) & (o > cl1) & (lower < 0.25 * body),
            "Bullish Marubozu": bull & (body >= 0.95 * rng) & (body > 1.5 * avg_body),
            "Bearish Marubozu": bear & (body >= 0.95 * rng) & (body > 1.5 * avg_body),
        }

    with np.errstate(divide="ignore", invalid="ignore"):  # flat bars / no volume: neutral ratio of 1
        body_ratio = np.nan_to_num(body / avg_body, nan=1.0, posinf=1.0)
        vol_ratio = np.nan_to_num(v / vol_avg, nan=1.0, posinf=1.0)
    rows: list[tuple[int, str, str, float]] = []
    for name, mask in masks.items():
        idx = np.flatnonzero(np.nan_to_num(mask, nan=0).astype(bool))
        if not len(idx):
            continue
        direction = DIRECTION[name]
        context = down_before if direction == "BULLISH" else up_before if direction == "BEARISH" else None
        for i in idx:
            score = float(BASE_STRENGTH[name])
            score += float(np.clip(10 * (body_ratio[i] - 1), -10, 20)) if name != "Doji" else 0
            score += float(np.clip(15 * (vol_ratio[i] - 1), -10, 15))
            if context is not None and bool(context[i]):
                score += 10
            rows.append((int(i), name, direction, round(float(np.clip(score, 0, 100)), 1)))
    return pd.DataFrame(rows, columns=["pos", "pattern_name", "direction", "strength_score"])


def confirmation(direction: str, pattern_high: float, pattern_low: float, next_close: float) -> bool | None:
    if direction == "BULLISH":
        return bool(next_close > pattern_high)
    if direction == "BEARISH":
        return bool(next_close < pattern_low)
    return None
