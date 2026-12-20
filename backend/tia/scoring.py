"""Signal confidence score (0-100) from measurable factors.

The score is a *ranking* aid, not a probability. Backtests report win rate per score bucket so the
ranking can be checked (calibrated) against history; weights are changed offline, never automatically.

Factor                 max   what earns points
trend alignment         25   market-state trend score in the trade's direction
momentum                20   RSI in the trade's healthy zone (not exhausted) + MACD histogram agreeing
volume                  20   bar volume relative to its 20-bar average (half points when the data has no volume)
volatility regime       15   NORMAL best, LOW fair, HIGH penalized (stops get hit by noise)
pattern support         10   a confirmed supportive candlestick pattern in the last 3 bars
higher timeframe        10   daily trend agrees (5 if sideways, 0 if opposed)
"""

from __future__ import annotations

import math
from typing import Any

from tia.strategies.base import SignalCandidate, StrategyContext, has_volume

WEIGHTS = {"trend": 25, "momentum": 20, "volume": 20, "volatility": 15, "pattern": 10, "higher_tf": 10}


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def score_candidate(ctx: StrategyContext, cand: SignalCandidate, style: str = "trend") -> tuple[float, dict[str, float]]:
    """`style` is "trend" (wants healthy momentum) or "reversal" (wants a stretched RSI at entry)."""
    r = ctx.row()
    sign = 1 if cand.direction == "LONG" else -1

    aligned_trend = sign * _f(r.trend_score)
    if style == "reversal":  # reversals fade the recent move: reward "not strongly opposed" instead
        trend = (0.6 if aligned_trend > -40 else 0.2) * WEIGHTS["trend"]
    else:
        trend = max(0.0, min(1.0, aligned_trend / 80.0)) * WEIGHTS["trend"]

    rsi = _f(r.rsi14, 50)
    aligned = rsi if sign == 1 else 100 - rsi  # map shorts onto the long scale
    rsi_pts = 1.0 if 50 <= aligned <= 68 else 0.6 if 40 <= aligned < 50 or 68 < aligned <= 75 else 0.25
    if style == "reversal":
        rsi_pts = 1.0 if aligned <= 40 else 0.5
    macd_ok = 1.0 if sign * _f(r.macd_hist) > 0 else 0.3
    momentum = (0.6 * rsi_pts + 0.4 * macd_ok) * WEIGHTS["momentum"]

    if has_volume(r):
        vol_ratio = _f(r.volume) / max(_f(r.volume_sma20, 1.0), 1e-9)
        volume = max(0.0, min(1.0, (vol_ratio - 0.8) / 1.2)) * WEIGHTS["volume"]
    else:  # no volume data (NSE indices intraday): neutral, neither rewarded nor penalised
        volume = 0.5 * WEIGHTS["volume"]

    volatility = {"NORMAL": 1.0, "LOW": 0.6, "HIGH": 0.3}.get(str(r.volatility), 0.5) * WEIGHTS["volatility"]

    want = "BULLISH" if sign == 1 else "BEARISH"
    pattern = 0.0
    for pos in range(ctx.i - 2, ctx.i + 1):
        for d in ctx.patterns_at(pos):
            if d["direction"] == want and pos < ctx.i:  # a pattern needs a later bar to be confirmed
                nxt = ctx.frame.iloc[pos + 1]
                conf = nxt.close > ctx.frame.iloc[pos].high if sign == 1 else nxt.close < ctx.frame.iloc[pos].low
                if conf:
                    pattern = max(pattern, min(1.0, d["strength_score"] / 70.0) * WEIGHTS["pattern"])

    if ctx.htf_trend is None:
        htf = WEIGHTS["higher_tf"] * 0.5
    else:
        htf = WEIGHTS["higher_tf"] * (1.0 if ctx.htf_trend == want else 0.5 if ctx.htf_trend == "SIDEWAYS" else 0.0)

    breakdown = {
        "trend": round(trend, 1), "momentum": round(momentum, 1), "volume": round(volume, 1),
        "volatility": round(volatility, 1), "pattern": round(pattern, 1), "higher_tf": round(htf, 1),
    }
    return round(sum(breakdown.values()), 1), breakdown


def score_bucket(score: float) -> str:
    lo = int(score // 10) * 10
    return f"{lo}-{lo + 10}"
