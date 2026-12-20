"""Simulation engine shared by research and backtests (and by paper trading from V2 Stage C).

* `prepare` turns stored bars into the analysed frame plus per-bar context: the higher-timeframe trend
  known before each session, bars left in the session, the last bar of each session, the local date.
* `entries` asks a strategy for its entry signals over the whole history without look-ahead: per-bar
  strategies see a frame truncated at each bar; vectorized strategies return causal arrays.
* `simulate` takes one position at a time and applies the rules in `execution.py` plus the strategy's
  exit policy. Results are in R: profit per unit divided by the planned risk per unit (signal close to
  initial stop), net of fees; slippage is already in the fill prices. Each trade carries its
  mark-to-market path, so daily equity, Sharpe ratio and drawdown can be computed properly for trades
  that last weeks.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.analytics.analyze import analyze_frame
from tia.config import Settings
from tia.execution import BarLike, check_exit, entry_fill, market_exit
from tia.models import Instrument
from tia.scoring import score_candidate
from tia.services.common import instrument_info, load_bars, to_utc
from tia.services.pipeline import patterns_by_pos
from tia.strategies.base import (
    EntrySignal,
    ExitPolicy,
    InstrumentInfo,
    SignalCandidate,
    Strategy,
    StrategyContext,
    VectorStrategy,
)

WARMUP = 60
TF_MINUTES = {"5m": 5, "15m": 15, "1h": 60, "1d": 1440}


# -- preparation -------------------------------------------------------------------------------------
@dataclass
class Prepared:
    inst_id: int
    key: str
    market: str
    currency: str
    data_feed: str
    lot_size: int
    timeframe: str
    frame: pd.DataFrame
    pbp: dict[int, list[dict[str, Any]]]
    info: InstrumentInfo
    ts: list[datetime]
    days: list[date]  # exchange-local date of each bar
    bars_left: np.ndarray  # bars remaining in the session after this one (huge for daily bars)
    last_of_session: np.ndarray  # bool
    htf_state: list[str | None]
    htf_score: np.ndarray

    @property
    def n(self) -> int:
        return len(self.frame)

    def arrays(self) -> Arrays:
        f = self.frame
        return Arrays(f["open"].to_numpy(float), f["high"].to_numpy(float), f["low"].to_numpy(float),
                      f["close"].to_numpy(float), f["atr14"].to_numpy(float), self.last_of_session)


@dataclass(frozen=True)
class Arrays:
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741 - OHLC naming
    c: np.ndarray
    atr: np.ndarray
    last_of_session: np.ndarray


def bars_left_array(market: str, ts: Sequence[datetime], timeframe: str) -> np.ndarray:
    """Bars remaining in the session after each bar. Ceil, because a session's last bar can be short."""
    if timeframe == "1d":
        return np.full(len(ts), 10**6)
    step = timedelta(minutes=TF_MINUTES[timeframe])
    out = np.zeros(len(ts), dtype=int)
    cache: dict[date, Any] = {}
    for i, t in enumerate(ts):
        d = cal.local_date(market, t)
        if d not in cache:
            cache[d] = cal.session_for(market, d)
        s = cache[d]
        out[i] = math.ceil((s.close_utc - t) / step) - 1 if s and s.open_utc <= t < s.close_utc else 0
    return out


def prepare(
    session: Session, inst: Instrument, timeframe: str, start: datetime | None = None, end: datetime | None = None,
) -> Prepared:
    bars = load_bars(session, inst.id, timeframe, start=start, end=end)
    if len(bars) < WARMUP + 10:
        raise ValueError(f"not enough {timeframe} bars for {inst.key} ({len(bars)})")
    frame, pats = analyze_frame(bars, inst.market, timeframe)
    ts = [to_utc(t) for t in frame["ts"]]
    days = [cal.local_date(inst.market, t) for t in ts]
    left = bars_left_array(inst.market, ts, timeframe)
    n = len(frame)
    htf_state: list[str | None] = [None] * n
    htf_score = np.full(n, np.nan)
    if timeframe != "1d":
        daily = load_bars(session, inst.id, "1d", end=end)
        if len(daily) > 5:
            dframe, _ = analyze_frame(daily, inst.market, "1d")
            d_days = [cal.local_date(inst.market, to_utc(t)) for t in dframe["ts"]]
            states, scores = dframe["trend_state"].to_numpy(), dframe["trend_score"].to_numpy(float)
            j = -1
            for i, d in enumerate(days):  # last daily bar strictly before this bar's session day
                while j + 1 < len(d_days) and d_days[j + 1] < d:
                    j += 1
                if j >= 0:
                    htf_state[i], htf_score[i] = str(states[j]), float(scores[j])
    return Prepared(
        inst_id=inst.id, key=inst.key, market=inst.market, currency=inst.currency, data_feed=inst.data_feed,
        lot_size=inst.lot_size, timeframe=timeframe, frame=frame, pbp=patterns_by_pos(pats),
        info=instrument_info(inst), ts=ts, days=days, bars_left=left,
        last_of_session=(left <= 0) if timeframe != "1d" else np.zeros(n, dtype=bool),
        htf_state=htf_state, htf_score=htf_score,
    )


def context(prep: Prepared, params: dict[str, Any], i: int) -> StrategyContext:
    """What a strategy may see at the close of bar i (the frame ends at i)."""
    score = prep.htf_score[i]
    return StrategyContext(
        frame=prep.frame.iloc[: i + 1], patterns_by_pos=prep.pbp, instrument=prep.info, timeframe=prep.timeframe,
        params=params, htf_trend=prep.htf_state[i], htf_trend_score=None if np.isnan(score) else float(score),
        bars_left_in_session=int(prep.bars_left[i]) if prep.timeframe != "1d" else None,
    )


# -- entries -----------------------------------------------------------------------------------------
def entries(strat: Strategy, prep: Prepared, params: dict[str, Any]) -> list[EntrySignal]:
    n = prep.n
    atr = prep.frame["atr14"].to_numpy(float)
    out: list[EntrySignal] = []
    if isinstance(strat, VectorStrategy):
        sig = strat.signals(prep.frame, params)
        c = prep.frame["close"].to_numpy(float)
        for i in (int(x) for x in np.flatnonzero(sig.long | sig.short)):
            if i < WARMUP or i >= n - 1:
                continue
            dist = float(sig.stop_dist[i])
            if not math.isfinite(dist) or dist <= 0:
                continue
            direction = "LONG" if sig.long[i] else "SHORT"
            sign = 1 if direction == "LONG" else -1
            target = None
            if sig.target_dist is not None and math.isfinite(sig.target_dist[i]):
                target = float(c[i] + sign * sig.target_dist[i])
            out.append(EntrySignal(i, direction, float(c[i]), float(c[i] - sign * dist), target, float(atr[i])))
        return out
    for i in range(WARMUP, n - 1):
        cand = strat.evaluate(context(prep, params, i))
        if cand is not None:
            out.append(EntrySignal(i, cand.direction, cand.entry, cand.stop, cand.target, float(atr[i])))
    return out


def score_entries(strat: Strategy, prep: Prepared, params: dict[str, Any], sigs: list[EntrySignal]) -> list[EntrySignal]:
    """Attach the 0-100 score each entry would have had live (used for score-bucket calibration)."""
    out = []
    for e in sigs:
        ctx = context(prep, params, e.pos)
        cand = SignalCandidate(e.direction, e.ref_price, e.stop, e.target)
        score, _ = score_candidate(ctx, cand, strat.style)
        out.append(replace(e, score=score))
    return out


# -- simulation --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Costs:
    fee_bps: float  # fees and taxes per side, in basis points of turnover
    slippage_bps: float  # applied to market fills and stop exits

    def fee_per_unit(self, entry: float, exit_: float) -> float:
        return (abs(entry) + abs(exit_)) * self.fee_bps / 10_000


def costs_for(market: str, settings: Settings) -> Costs:
    """Per-side costs from the settings; a flat fee per order is converted to bps of a position the size of
    the paper equity (small: ₹20 on ₹10 lakh is 0.2 bps)."""
    f, r = settings.fees, settings.risk
    if market == "IN":
        fee = f.in_bps_turnover + f.in_flat_per_order / max(r.equity_inr, 1.0) * 10_000
    else:
        fee = f.us_bps_turnover + f.us_flat_per_order / max(r.equity_usd, 1.0) * 10_000
    return Costs(fee, f.slippage_bps)


@dataclass
class SimTrade:
    direction: str
    signal_pos: int
    entry_pos: int
    exit_pos: int
    entry_price: float
    exit_price: float
    ref_price: float
    stop0: float
    target: float | None
    exit_reason: str
    risk: float  # planned risk per unit
    gross_r: float  # after slippage, before fees
    fee_r: float
    slip_r: float  # estimated slippage cost, for the cost-stress check
    r: float  # net
    marks: list[tuple[int, float]] = field(default_factory=list)  # (bar, cumulative R) at each close held
    score: float | None = None


def simulate_one(
    a: Arrays, e: EntrySignal, policy: ExitPolicy, flags: tuple[np.ndarray | None, np.ndarray | None],
    costs: Costs, square_off: bool,
) -> SimTrade | None:
    """Fill at the next open and manage the position until it closes. None if the open gaps through the
    stop (the setup is void) or the risk is undefined."""
    n = len(a.c)
    j = e.pos + 1
    risk = abs(e.ref_price - e.stop)
    if j >= n or not math.isfinite(risk) or risk <= 0:
        return None
    long = e.direction == "LONG"
    sign = 1 if long else -1
    if (long and a.o[j] <= e.stop) or (not long and a.o[j] >= e.stop):
        return None
    slip = costs.slippage_bps
    entry = entry_fill(e.direction, float(a.o[j]), slip)
    stop = e.stop
    target = e.target if policy.use_target and e.target is not None else (math.inf if long else -math.inf)
    flag = flags[0] if long else flags[1]
    pending: str | None = None
    marks: list[tuple[int, float]] = []
    k = j
    while True:
        if pending is not None:
            exit_price, reason = market_exit(e.direction, float(a.o[k]), slip), pending
            break
        hit = check_exit(e.direction, stop, target, BarLike(a.o[k], a.h[k], a.l[k], a.c[k]), slip)
        if hit:
            exit_price, reason = hit
            break
        if square_off and a.last_of_session[k]:
            exit_price, reason = market_exit(e.direction, float(a.c[k]), slip), "SESSION_END"
            break
        if k == n - 1:
            exit_price, reason = market_exit(e.direction, float(a.c[k]), slip), "END_OF_DATA"
            break
        marks.append((k, sign * (float(a.c[k]) - entry) / risk))
        if policy.trail_atr and math.isfinite(a.atr[k]):
            level = float(a.c[k]) - sign * policy.trail_atr * float(a.atr[k])
            stop = max(stop, level) if long else min(stop, level)
        if policy.exit_on_signal and flag is not None and bool(flag[k]):
            pending = "SIGNAL"
        elif policy.max_bars and k - j + 1 >= policy.max_bars:
            pending = "TIME"
        k += 1
    gross = sign * (exit_price - entry) / risk
    fee_r = costs.fee_per_unit(entry, exit_price) / risk
    slip_r = slip / 10_000 * (entry + (0.0 if reason == "TARGET" else exit_price)) / risk
    r = gross - fee_r
    marks.append((k, r))
    return SimTrade(e.direction, e.pos, j, k, entry, exit_price, e.ref_price, e.stop, e.target, reason, risk,
                    gross, fee_r, slip_r, r, marks, e.score)


def simulate(
    a: Arrays, sigs: list[EntrySignal], policy: ExitPolicy, flags: tuple[np.ndarray | None, np.ndarray | None],
    costs: Costs, square_off: bool,
) -> list[SimTrade]:
    """One position at a time: a signal is taken only when flat at its close. After an exit at bar x, a
    signal at bar x may be taken (the position closed during or at the start of that bar)."""
    trades: list[SimTrade] = []
    free_from = 0
    for e in sorted(sigs, key=lambda s: s.pos):
        if e.pos < free_from:
            continue
        t = simulate_one(a, e, policy, flags, costs, square_off)
        if t is None:
            free_from = e.pos + 1
            continue
        trades.append(t)
        free_from = t.exit_pos
    return trades


def outcome_table(
    a: Arrays, positions: np.ndarray, direction: str, stop_dist: np.ndarray, target_dist: np.ndarray | None,
    policy: ExitPolicy, flags: tuple[np.ndarray | None, np.ndarray | None], costs: Costs, square_off: bool,
) -> np.ndarray:
    """Net R of a trade entered after each given bar with the strategy's own stop and exit rules (NaN when it
    would not fill). The random-entry baseline samples from this table."""
    sign = 1 if direction == "LONG" else -1
    out = np.full(len(positions), np.nan)
    for n_, i in enumerate(int(x) for x in positions):
        dist = float(stop_dist[i])
        if not math.isfinite(dist) or dist <= 0:
            continue
        c = float(a.c[i])
        target = None
        if target_dist is not None and math.isfinite(target_dist[i]):
            target = c + sign * float(target_dist[i])
        t = simulate_one(a, EntrySignal(i, direction, c, c - sign * dist, target), policy, flags, costs, square_off)
        if t is not None:
            out[n_] = t.r
    return out


def daily_pnl(trades: list[SimTrade], prep: Prepared) -> pd.Series:
    """Mark-to-market P&L in R per exchange-local date (a trade's R change between consecutive closes)."""
    acc: dict[date, float] = {}
    for t in trades:
        prev = 0.0
        for pos, cum in t.marks:
            d = prep.days[pos]
            acc[d] = acc.get(d, 0.0) + cum - prev
            prev = cum
    return pd.Series(acc, dtype=float).sort_index()
