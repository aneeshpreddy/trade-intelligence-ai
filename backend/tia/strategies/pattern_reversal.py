"""Confirmed candlestick reversal: a reversal pattern on the previous bar at a stretched level
(RSI extreme and a Bollinger Band touch), confirmed by the current bar closing beyond the pattern.
The pattern alone never triggers a signal."""

from __future__ import annotations

from tia.analytics.patterns import confirmation
from tia.strategies.base import SignalCandidate, Strategy, StrategyContext, finite

BULLISH = ["Bullish Engulfing", "Hammer", "Morning Star", "Piercing Line", "Inverted Hammer"]
BEARISH = ["Bearish Engulfing", "Shooting Star", "Evening Star", "Dark Cloud Cover", "Hanging Man"]


class PatternReversal(Strategy):
    id = "pattern_reversal"
    name = "Confirmed Pattern Reversal"
    description = (
        "Looks for a bullish (bearish) reversal candlestick on the previous bar while RSI is oversold "
        "(overbought) and price touched the lower (upper) Bollinger Band. Signals only when the current bar "
        "confirms by closing above the pattern's high (below its low), and not against a strong trend."
    )
    version = 1
    style = "reversal"
    research_grid = {"min_strength": [35.0, 45.0, 55.0], "reward_risk": [1.5, 2.0, 3.0]}
    default_params = {
        "min_strength": 45.0,
        "rsi_long_max": 38.0,
        "rsi_short_min": 62.0,
        "band_tolerance_atr": 0.25,
        "max_counter_trend": 60.0,
        "atr_stop_buffer": 0.25,
        "reward_risk": 2.0,
        "allow_short": True,
        "min_bars_left_in_session": 4,
    }

    def evaluate(self, ctx: StrategyContext) -> SignalCandidate | None:
        p = ctx.params
        if len(ctx.frame) < 30:
            return None
        if ctx.bars_left_in_session is not None and ctx.bars_left_in_session < p["min_bars_left_in_session"]:
            return None
        cur, prev = ctx.row(), ctx.row(-1)
        atr = cur.atr14
        if not finite(atr, prev.rsi14, prev.bb_lower, prev.bb_upper) or atr <= 0:
            return None
        candidates = [d for d in ctx.patterns_at(ctx.i - 1) if d["strength_score"] >= p["min_strength"]]
        candidates.sort(key=lambda d: -d["strength_score"])
        for d in candidates:
            name, direction = d["pattern_name"], d["direction"]
            ok = confirmation(direction, float(prev.high), float(prev.low), float(cur.close))
            if not ok:
                continue
            tol = p["band_tolerance_atr"] * atr
            facts = {
                "pattern": name, "pattern_strength": d["strength_score"], "rsi_at_pattern": float(prev.rsi14),
                "trend_state": cur.trend_state, "trend_score": float(cur.trend_score), "atr": float(atr),
            }
            if (
                name in BULLISH and prev.rsi14 <= p["rsi_long_max"] and prev.low <= prev.bb_lower + tol
                and cur.trend_score > -p["max_counter_trend"]
            ):
                entry = float(cur.close)
                stop = min(float(prev.low), float(cur.low)) - p["atr_stop_buffer"] * atr
                target = entry + p["reward_risk"] * (entry - stop)
                return SignalCandidate("LONG", entry, stop, target, facts, [
                    f"{name} (strength {d['strength_score']:.0f}) confirmed: close above pattern high {prev.high:.2f}",
                    f"RSI {prev.rsi14:.0f} at the pattern, lower Bollinger Band touched",
                ])
            if (
                p["allow_short"] and name in BEARISH and prev.rsi14 >= p["rsi_short_min"]
                and prev.high >= prev.bb_upper - tol and cur.trend_score < p["max_counter_trend"]
            ):
                entry = float(cur.close)
                stop = max(float(prev.high), float(cur.high)) + p["atr_stop_buffer"] * atr
                target = entry - p["reward_risk"] * (stop - entry)
                return SignalCandidate("SHORT", entry, stop, target, facts, [
                    f"{name} (strength {d['strength_score']:.0f}) confirmed: close below pattern low {prev.low:.2f}",
                    f"RSI {prev.rsi14:.0f} at the pattern, upper Bollinger Band touched",
                ])
        return None
