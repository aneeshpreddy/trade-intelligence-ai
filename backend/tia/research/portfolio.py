"""Trend Following as a companion to buy & hold (pre-registered in docs/PREREGISTRATION.md, Idea B).

Not a strategy study: it asks whether mixing a strategy's returns with holding improves the holding
portfolio, judged by four fixed tests. The result is written to a JSON file and the docs, not to
research_runs, so it never changes whether a strategy counts as proven.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select

from tia.config import Settings, load_settings
from tia.db import session_scope
from tia.enums import DataSource
from tia.models import Instrument
from tia.research import engine
from tia.research import metrics as M
from tia.research.study import DAILY_SPLIT, DAILY_START, _daily_closes
from tia.strategies.registry import get_strategy

STRATEGY_ID = "trend_following"
PARAMS = {"breakout_n": 50, "trend_n": 200, "trail_atr": 4.0}  # as research run 7 chose them; not re-tuned
KEYS = (  # the 12 instruments of research run 7
    "NSE:NIFTY", "NSE:BANKNIFTY", "NSE:RELIANCE", "NSE:HDFCBANK", "NSE:INFY", "NSE:TCS",
    "NYSE:SPY", "NASDAQ:QQQ", "NASDAQ:AAPL", "NASDAQ:NVDA", "NASDAQ:MSFT", "NASDAQ:TSLA",
)
HOLD_WEIGHT = 0.5
OTHER_MIXES = (0.7, 0.3)  # hold share, reported only
MAX_EXPOSURE = 1.0
DD_RATIO = 0.75
BOOT_DRAWS = 1000
BOOT_BLOCK = 20
BOOT_PASS = 0.95
SEED = 7

GATES = [
    ("oos_sharpe", "Out of sample: blend Sharpe ratio > buy & hold Sharpe ratio"),
    ("oos_drawdown", f"Out of sample: blend max drawdown ≤ {DD_RATIO:.0%} of buy & hold's"),
    ("bootstrap", f"Blend Sharpe > buy & hold Sharpe in ≥ {BOOT_PASS:.0%} of {BOOT_DRAWS:,} paired "
                  f"{BOOT_BLOCK}-day block bootstrap draws (out of sample)"),
    ("is_sharpe", "In sample: blend Sharpe ratio ≥ buy & hold Sharpe ratio"),
]


@dataclass
class Sleeve:
    ret: pd.Series  # daily return, by exchange-local date
    exposure: pd.Series  # summed position exposure before the cap


def strategy_sleeve(trades: dict[str, list[engine.SimTrade]], preps: dict[str, engine.Prepared],
                    risk: float = M.RISK_PER_TRADE, cap: float = MAX_EXPOSURE) -> Sleeve:
    """Daily return of trading every instrument at `risk` per trade, scaled down on days when the open
    positions' exposure (risk × entry price ÷ stop distance, fixed at entry) adds up to more than `cap`."""
    pnl: dict[date, float] = {}
    expo: dict[date, float] = {}
    for key, ts in trades.items():
        prep = preps[key]
        for t in ts:
            e = risk * t.entry_price / t.risk
            prev = 0.0
            for pos, cum in t.marks:
                d = prep.days[pos]
                pnl[d] = pnl.get(d, 0.0) + (cum - prev) * risk
                expo[d] = expo.get(d, 0.0) + e
                prev = cum
    raw = pd.Series(pnl, dtype=float).sort_index()
    exposure = pd.Series(expo, dtype=float).reindex(raw.index).fillna(0.0)
    scale = np.minimum(1.0, cap / exposure.where(exposure > 0, 1.0))
    return Sleeve(raw * scale, exposure)


def blend(hold: pd.Series, strat: pd.Series, hold_weight: float) -> pd.Series:
    """Daily return of a hold/strategy mix rebalanced to `hold_weight` on the first trading day of each
    month; weights drift with each sleeve's returns in between."""
    idx = hold.index.union(strat.index)
    h, s = hold.reindex(idx, fill_value=0.0).to_numpy(float), strat.reindex(idx, fill_value=0.0).to_numpy(float)
    out = np.empty(len(idx))
    hv, sv = hold_weight, 1.0 - hold_weight
    month = None
    for i, d in enumerate(idx):
        if (d.year, d.month) != month:
            month = (d.year, d.month)
            total = hv + sv
            hv, sv = total * hold_weight, total * (1.0 - hold_weight)
        before = hv + sv
        hv *= 1.0 + h[i]
        sv *= 1.0 + s[i]
        out[i] = (hv + sv) / before - 1.0
    return pd.Series(out, index=idx)


def block_bootstrap_share(a: np.ndarray, b: np.ndarray, draws: int = BOOT_DRAWS, block: int = BOOT_BLOCK,
                          seed: int = SEED) -> float | None:
    """Share of paired moving-block resamples (the same days for both series) in which Sharpe(a) > Sharpe(b)."""
    n = len(a)
    if n < block * 2 or len(b) != n:
        return None
    rng = np.random.default_rng(seed)
    blocks = math.ceil(n / block)
    offsets = np.arange(block)
    wins = 0
    for _ in range(draws):
        idx = (rng.integers(0, n - block + 1, size=blocks)[:, None] + offsets).ravel()[:n]
        sa, sb = M.sharpe(a[idx]), M.sharpe(b[idx])
        if sa is not None and sb is not None and sa > sb:
            wins += 1
    return wins / draws


def _stats(ret: pd.Series) -> dict[str, Any]:
    out: dict[str, Any] = dict(M.series_stats(ret))
    out["total_return"] = round(float(np.prod(1.0 + ret.to_numpy(float)) - 1.0), 4) if len(ret) else None
    out["days"] = int(len(ret))
    return out


def _split(ret: pd.Series, split: date) -> tuple[pd.Series, pd.Series]:
    return ret[ret.index < split], ret[ret.index >= split]


def _compare(hold: pd.Series, strat: pd.Series, split: date, hold_weight: float) -> dict[str, Any]:
    mix = blend(hold, strat, hold_weight)
    hold_full = hold.reindex(mix.index, fill_value=0.0)
    strat_full = strat.reindex(mix.index, fill_value=0.0)
    out: dict[str, Any] = {"hold_weight": hold_weight}
    for name, (a, b, c) in {"is": tuple(_split(x, split)[0] for x in (mix, hold_full, strat_full)),
                            "oos": tuple(_split(x, split)[1] for x in (mix, hold_full, strat_full))}.items():
        out[name] = {"blend": _stats(a), "buy_hold": _stats(b), "strategy": _stats(c)}
    return out


def run(settings: Settings | None = None, keys: tuple[str, ...] = KEYS, progress: Any = None) -> dict[str, Any]:
    settings = settings or load_settings()
    strat = get_strategy(STRATEGY_ID)
    p = strat.params(PARAMS)
    split = DAILY_SPLIT
    preps: dict[str, engine.Prepared] = {}
    closes: dict[str, pd.Series] = {}
    trades: dict[str, list[engine.SimTrade]] = {}
    with session_scope() as s:
        insts = [i for i in s.scalars(select(Instrument).where(Instrument.data_feed == DataSource.LIVE)
                                      .order_by(Instrument.id)) if i.key in keys]
        missing = sorted(set(keys) - {i.key for i in insts})
        if missing:
            raise ValueError(f"no real daily data for {', '.join(missing)}: run `tia sync` first")
        for inst in insts:
            if progress:
                progress(f"Simulating {inst.key}…")
            prep = engine.prepare(s, inst, "1d", start=DAILY_START)
            preps[inst.key] = prep
            closes[inst.key] = _daily_closes(s, inst, DAILY_START)
            trades[inst.key] = engine.simulate(prep.arrays(), engine.entries(strat, prep, p), strat.exit_policy(p),
                                               strat.exit_flags(prep.frame, p), engine.costs_for(prep.market, settings),
                                               square_off=False)

    sleeve = strategy_sleeve(trades, preps)
    hold = M.buy_and_hold(closes)
    main = _compare(hold, sleeve.ret, split, HOLD_WEIGHT)
    mix = blend(hold, sleeve.ret, HOLD_WEIGHT)
    _, mix_oos = _split(mix, split)
    _, hold_oos = _split(hold.reindex(mix.index, fill_value=0.0), split)
    share = block_bootstrap_share(mix_oos.to_numpy(float), hold_oos.to_numpy(float))

    o, i_ = main["oos"], main["is"]
    def sh(x: dict[str, Any]) -> float:
        return -math.inf if x["sharpe"] is None else float(x["sharpe"])
    passed = {
        "oos_sharpe": sh(o["blend"]) > sh(o["buy_hold"]),
        "oos_drawdown": o["blend"]["max_drawdown"] <= DD_RATIO * o["buy_hold"]["max_drawdown"],
        "bootstrap": share is not None and share >= BOOT_PASS,
        "is_sharpe": sh(i_["blend"]) >= sh(i_["buy_hold"]),
    }
    values: dict[str, Any] = {
        "oos_sharpe": {"blend": o["blend"]["sharpe"], "buy_hold": o["buy_hold"]["sharpe"]},
        "oos_drawdown": {"blend": o["blend"]["max_drawdown"], "buy_hold": o["buy_hold"]["max_drawdown"],
                         "limit": round(DD_RATIO * o["buy_hold"]["max_drawdown"], 4)},
        "bootstrap": share,
        "is_sharpe": {"blend": i_["blend"]["sharpe"], "buy_hold": i_["buy_hold"]["sharpe"]},
    }
    gates = [{"id": gid, "label": label, "passed": bool(passed[gid]), "value": values[gid]} for gid, label in GATES]

    by_market = {}
    for market in ("IN", "US"):
        mk = [k for k in preps if preps[k].market == market]
        sl = strategy_sleeve({k: trades[k] for k in mk}, {k: preps[k] for k in mk})
        by_market[market] = _compare(M.buy_and_hold({k: closes[k] for k in mk}), sl.ret, split, HOLD_WEIGHT)

    exp_oos = sleeve.exposure[sleeve.exposure.index >= split]
    oos_trades = sum(1 for k, ts in trades.items() for t in ts if preps[k].days[t.signal_pos] >= split)
    return {
        "test": "trend_following_companion",
        "verdict": "PASSED" if all(passed.values()) else "FAILED",
        "gates": gates,
        "strategy_id": STRATEGY_ID, "params": p, "instruments": sorted(preps), "split_date": split.isoformat(),
        "period": {"from": min(mix.index).isoformat(), "to": max(mix.index).isoformat()},
        "main": main,
        "other_mixes": [_compare(hold, sleeve.ret, split, w) for w in OTHER_MIXES],
        "by_market": by_market,
        "trades": {"in_sample": sum(len(ts) for ts in trades.values()) - oos_trades, "out_of_sample": oos_trades},
        "exposure_oos": {"mean": round(float(exp_oos.mean()), 3) if len(exp_oos) else None,
                         "max": round(float(exp_oos.max()), 3) if len(exp_oos) else None,
                         "share_of_days_capped": round(float((exp_oos > MAX_EXPOSURE).mean()), 3) if len(exp_oos) else None},
        "bootstrap": {"draws": BOOT_DRAWS, "block_days": BOOT_BLOCK, "seed": SEED},
        "assumptions": [
            "Hold sleeve: equal-weight average of the instruments' daily returns (the research gates' benchmark).",
            f"Strategy sleeve: {M.RISK_PER_TRADE:.0%} risk per trade; exposure capped at {MAX_EXPOSURE:.0%} by scaling "
            "each day's return down when open positions add up to more.",
            "Mix rebalanced on the first trading day of each month. Markets in different currencies are combined "
            "as returns, ignoring exchange-rate moves.",
            "Max drawdown is measured as in the research reports (on the summed daily returns).",
        ],
    }
