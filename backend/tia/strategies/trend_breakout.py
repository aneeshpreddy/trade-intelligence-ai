"""Trend breakout: a fresh close beyond the N-bar range, in the direction of an established trend,
on above-average volume and with ADX showing a directional market."""

from __future__ import annotations

from tia.strategies.base import SignalCandidate, Strategy, StrategyContext, finite, has_volume


class TrendBreakout(Strategy):
    id = "trend_breakout"
    name = "Trend Breakout"
    description = (
        "Enters when price closes beyond the highest high (or lowest low) of the previous N bars for the first "
        "time, provided the market-state trend agrees, ADX is above a threshold and volume is above its "
        "20-bar average. Stop is a multiple of ATR; target is a fixed reward:risk multiple."
    )
    version = 1
    research_grid = {"lookback": [10, 20, 40], "atr_stop_mult": [1.0, 1.5, 2.0]}
    default_params = {
        "lookback": 20,
        "adx_min": 20.0,
        "volume_mult": 1.3,
        "rsi_max_long": 75.0,
        "rsi_min_short": 25.0,
        "atr_stop_mult": 1.5,
        "reward_risk": 2.0,
        "allow_short": True,
        "min_bars_left_in_session": 4,
    }

    def evaluate(self, ctx: StrategyContext) -> SignalCandidate | None:
        p = ctx.params
        n = int(p["lookback"])
        f = ctx.frame
        if len(f) < n + 3:
            return None
        if ctx.bars_left_in_session is not None and ctx.bars_left_in_session < p["min_bars_left_in_session"]:
            return None
        r = ctx.row()
        close, atr, adx, rsi = float(r.close), r.atr14, r.adx14, r.rsi14
        if not finite(atr, adx, rsi) or atr <= 0:
            return None
        with_volume = has_volume(r)  # NSE indices report no intraday volume: the volume filter is skipped
        highs, lows, closes = f["high"].to_numpy(float), f["low"].to_numpy(float), f["close"].to_numpy(float)
        i = ctx.i
        range_high = highs[i - n : i].max()
        range_low = lows[i - n : i].min()
        prev_range_high = highs[i - n - 1 : i - 1].max()
        prev_range_low = lows[i - n - 1 : i - 1].min()
        vol_ratio = float(r.volume) / float(r.volume_sma20) if with_volume else None
        facts = {
            "range_high": range_high, "range_low": range_low, "lookback": n, "volume_ratio": vol_ratio,
            "adx": float(adx), "rsi": float(rsi), "atr": float(atr), "trend_state": r.trend_state,
            "trend_score": float(r.trend_score),
        }

        if adx < p["adx_min"] or (vol_ratio is not None and vol_ratio < p["volume_mult"]):
            return None
        vol_reason = (f"Volume {vol_ratio:.1f}x its 20-bar average" if vol_ratio is not None
                      else "No volume data for this instrument: volume filter skipped")

        if close > range_high and closes[i - 1] <= prev_range_high and r.trend_state == "BULLISH" and rsi <= p["rsi_max_long"]:
            stop = close - p["atr_stop_mult"] * atr
            target = close + p["reward_risk"] * (close - stop)
            return SignalCandidate("LONG", close, stop, target, facts, [
                f"Closed above the {n}-bar high ({range_high:.2f})",
                vol_reason,
                f"Trend BULLISH (score {r.trend_score:.0f}), ADX {adx:.0f}",
            ])
        if (
            p["allow_short"] and close < range_low and closes[i - 1] >= prev_range_low
            and r.trend_state == "BEARISH" and rsi >= p["rsi_min_short"]
        ):
            stop = close + p["atr_stop_mult"] * atr
            target = close - p["reward_risk"] * (stop - close)
            return SignalCandidate("SHORT", close, stop, target, facts, [
                f"Closed below the {n}-bar low ({range_low:.2f})",
                vol_reason,
                f"Trend BEARISH (score {r.trend_score:.0f}), ADX {adx:.0f}",
            ])
        return None
