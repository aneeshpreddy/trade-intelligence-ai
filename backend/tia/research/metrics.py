"""Statistics for the research report. Everything is in R (profit divided by planned risk), so instruments
in different currencies and price levels can be pooled. A portfolio risking 1% of equity per trade earns
0.01 x R per trade; daily returns are the day's summed mark-to-market R x 0.01.

* Sharpe ratio: mean / std of daily returns x sqrt(252), with days without a position counted as 0.
* Random-entry test: the same number of trades per instrument and direction, entered at random bars with
  the same stops and exit rules. p = share of random draws whose average R is at least the strategy's.
  A small p says the entry timing adds something beyond the exits and the market's drift.
* Deflated Sharpe ratio (Bailey & López de Prado, 2014): the probability that the true Sharpe ratio is
  above zero after allowing for the number of parameter sets tried and for fat tails.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import NormalDist

import numpy as np
import pandas as pd

RISK_PER_TRADE = 0.01
DAYS_PER_YEAR = 252
_N = NormalDist()


def _f(x: float | None, nd: int = 3) -> float | None:
    if x is None or not math.isfinite(x):
        return None
    return round(float(x), nd)


def trade_stats(r: Sequence[float]) -> dict[str, float | int | None]:
    a = np.asarray(r, dtype=float)
    if len(a) == 0:
        return {"trades": 0, "win_rate": None, "avg_r": None, "total_r": 0.0, "profit_factor": None,
                "avg_win_r": None, "avg_loss_r": None}
    wins, losses = a[a > 0], a[a <= 0]
    gross_loss = -losses.sum()
    pf = wins.sum() / gross_loss if gross_loss > 0 else (math.inf if len(wins) else None)
    return {
        "trades": int(len(a)), "win_rate": _f(len(wins) / len(a)), "avg_r": _f(a.mean()), "total_r": _f(a.sum(), 2),
        "profit_factor": _f(pf) if pf is not None and math.isfinite(pf) else (None if pf is None else 99.0),
        "avg_win_r": _f(wins.mean()) if len(wins) else None, "avg_loss_r": _f(losses.mean()) if len(losses) else None,
    }


def returns(daily_r: pd.Series) -> pd.Series:
    return daily_r * RISK_PER_TRADE


def sharpe(ret: pd.Series | np.ndarray) -> float | None:
    a = np.asarray(ret, dtype=float)
    if len(a) < 20:
        return None
    sd = a.std(ddof=1)
    return float(a.mean() / sd * math.sqrt(DAYS_PER_YEAR)) if sd > 1e-12 else None  # constant: undefined


def max_drawdown(ret: pd.Series) -> float:
    """Largest fall of the (non-compounded) equity curve, as a fraction of starting equity."""
    eq = ret.cumsum()
    return float((eq.cummax().clip(lower=0) - eq).max()) if len(eq) else 0.0


def annual_return(ret: pd.Series) -> float | None:
    return float(ret.mean() * DAYS_PER_YEAR) if len(ret) >= 20 else None


def series_stats(ret: pd.Series) -> dict[str, float | None]:
    return {"sharpe": _f(sharpe(ret)), "annual_return": _f(annual_return(ret), 4), "max_drawdown": _f(max_drawdown(ret), 4),
            "volatility": _f(float(ret.std(ddof=1) * math.sqrt(DAYS_PER_YEAR)), 4) if len(ret) > 2 else None}


def permutation_p(actual: dict[tuple[str, str], np.ndarray], tables: dict[tuple[str, str], np.ndarray],
                  iters: int = 1000, seed: int = 7) -> float | None:
    """`actual`: R of the strategy's trades per (instrument, direction); `tables`: R of a trade entered at
    each eligible bar of the same period (NaN where it would not fill)."""
    rng = np.random.default_rng(seed)
    total = sum(len(v) for v in actual.values())
    if total == 0:
        return None
    observed = sum(float(v.sum()) for v in actual.values()) / total
    sums = np.zeros(iters)
    for key, trades in actual.items():
        k = len(trades)
        pool = tables.get(key, np.array([]))
        pool = pool[np.isfinite(pool)]
        if k == 0:
            continue
        if len(pool) == 0:
            return None
        sums += rng.choice(pool, size=(iters, k), replace=True).sum(axis=1)
    count = int(np.sum(sums / total >= observed - 1e-12))
    return (1 + count) / (1 + iters)


def deflated_sharpe(ret: pd.Series, trial_sharpes: Sequence[float]) -> float | None:
    """`ret`: daily returns of the chosen variant; `trial_sharpes`: annualized Sharpe of every variant tried."""
    a = np.asarray(ret, dtype=float)
    t = len(a)
    if t < 60 or a.std(ddof=1) <= 1e-12:
        return None
    sr = a.mean() / a.std(ddof=1)  # per day
    trials = np.asarray([s for s in trial_sharpes if s is not None and math.isfinite(s)]) / math.sqrt(DAYS_PER_YEAR)
    n = len(trials)
    sr0 = 0.0
    if n > 1 and trials.var(ddof=1) > 0:
        gamma = 0.5772156649
        e = math.e
        sr0 = math.sqrt(trials.var(ddof=1)) * ((1 - gamma) * _N.inv_cdf(1 - 1 / n) + gamma * _N.inv_cdf(1 - 1 / (n * e)))
    z = (a - a.mean()) / a.std(ddof=0)
    skew, kurt = float((z**3).mean()), float((z**4).mean())
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    if denom <= 0:
        return None
    return float(_N.cdf((sr - sr0) * math.sqrt(t - 1) / math.sqrt(denom)))


def buy_and_hold(closes: dict[str, pd.Series]) -> pd.Series:
    """Equal-weight daily returns of holding every instrument (closes indexed by local date)."""
    rets = pd.DataFrame({k: c.pct_change() for k, c in closes.items()})
    return rets.mean(axis=1, skipna=True).dropna()


def curve(ret: pd.Series, points: int = 400) -> list[dict[str, float | str]]:
    """Cumulative return, thinned for the chart."""
    eq = ret.cumsum()
    if len(eq) > points:
        eq = eq.iloc[np.linspace(0, len(eq) - 1, points).astype(int)]
    return [{"date": str(d), "value": round(float(v), 4)} for d, v in eq.items()]
