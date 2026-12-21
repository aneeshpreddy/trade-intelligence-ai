"""Strategy research: does a strategy have an edge on real data, after costs, out of sample?

1. Universe: every instrument with real (LIVE) data on the timeframe.
2. Every parameter set in the strategy's research grid is simulated on every instrument with the shared
   engine (next-open fills, slippage, fees, one position per instrument at a time).
3. History is split once by date. In-sample (IS) chooses the parameter set with the best IS Sharpe ratio;
   out-of-sample (OOS) is then read once, for that set only. Daily: IS before 2019; hourly: the first half.
4. The chosen set passes only if every gate holds (see GATES). The verdict is APPROVED, NOT_APPROVED,
   or INSUFFICIENT when the OOS has too few trades to judge.

APPROVED means "this survived honest tests on past data", not "this will make money": markets change,
and costs in real F&O trading (spreads, rollovers, margin) are higher than modelled here.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.config import Settings, load_settings
from tia.db import session_scope
from tia.enums import DataSource
from tia.models import Instrument, ResearchRun
from tia.research import engine
from tia.research import metrics as M
from tia.services.common import load_bars, to_utc
from tia.strategies.base import Strategy, VectorStrategy
from tia.strategies.registry import get_strategy, sync_strategies

log = logging.getLogger(__name__)

DAILY_START = datetime(2000, 1, 1, tzinfo=UTC)
DAILY_SPLIT = date(2019, 1, 1)
MIN_OOS_TRADES = 100
INSUFFICIENT_TRADES = 30
PERM_ITERS = 1000

GATES = [
    ("oos_trades", f"At least {MIN_OOS_TRADES} out-of-sample trades"),
    ("oos_edge", "Out-of-sample profit factor ≥ 1.2 and average R > 0, after costs"),
    ("random_entry", "Beats random entries with the same exits (p ≤ 0.05)"),
    ("beats_hold", "Out-of-sample Sharpe ratio ≥ equal-weight buy & hold"),
    ("robust", "At least 2/3 of parameter sets profitable out of sample (profit factor > 1)"),
    ("deflated_sharpe", "In-sample deflated Sharpe ratio ≥ 0.95 (allows for the sets tried)"),
]


@dataclass
class Variant:
    params: dict[str, Any]
    trades: dict[str, list[engine.SimTrade]]  # by instrument key
    is_r: list[float] = field(default_factory=list)
    oos_r: list[float] = field(default_factory=list)
    is_ret: pd.Series | None = None
    oos_ret: pd.Series | None = None


def _seg_series(variant: Variant, preps: dict[str, engine.Prepared], split: date, oos: bool,
                calendar: list[date]) -> pd.Series:
    parts = []
    for key, trades in variant.trades.items():
        prep = preps[key]
        seg = [t for t in trades if (prep.days[t.signal_pos] >= split) == oos]
        parts.append(engine.daily_pnl(seg, prep))
    total = pd.concat(parts, axis=1).sum(axis=1) if parts else pd.Series(dtype=float)
    days = [d for d in calendar if (d >= split) == oos]
    idx = sorted(set(days) | set(total.index))
    return M.returns(total.reindex(idx, fill_value=0.0).fillna(0.0))


def _perm_tables(strat: Strategy, p: dict[str, Any], variant: Variant, preps: dict[str, engine.Prepared],
                 settings: Settings, split: date, square_off: bool) -> tuple[dict, dict]:
    """Strategy OOS trade R and random-entry outcome tables per (instrument, direction)."""
    policy = strat.exit_policy(p)
    all_trades = [t for ts in variant.trades.values() for t in ts]
    actual: dict[tuple[str, str], np.ndarray] = {}
    tables: dict[tuple[str, str], np.ndarray] = {}
    if not all_trades:
        return actual, tables
    # Per-bar strategies: stop and target at the strategy's typical distance, in ATRs and R.
    ratios = []
    for key, trades in variant.trades.items():
        atr = preps[key].frame["atr14"].to_numpy(float)
        ratios += [t.risk / atr[t.signal_pos] for t in trades if np.isfinite(atr[t.signal_pos]) and atr[t.signal_pos] > 0]
    stop_atr = float(np.median(ratios)) if ratios else float("nan")
    tgt_r = [abs(t.target - t.ref_price) / t.risk for t in all_trades if t.target is not None]
    target_r = float(np.median(tgt_r)) if tgt_r and policy.use_target else None
    for key, trades in variant.trades.items():
        prep = preps[key]
        a = prep.arrays()
        oos_trades = [t for t in trades if prep.days[t.signal_pos] >= split]
        if not oos_trades:
            continue
        flags = strat.exit_flags(prep.frame, p)
        costs = engine.costs_for(prep.market, settings)
        positions = np.array([i for i in range(engine.WARMUP, prep.n - 1) if prep.days[i] >= split])
        if isinstance(strat, VectorStrategy):
            sig = strat.signals(prep.frame, p)
            stop_dist, target_dist = sig.stop_dist, sig.target_dist
        else:
            stop_dist = a.atr * stop_atr
            target_dist = stop_dist * target_r if target_r is not None else None
        for direction in ("LONG", "SHORT"):
            rs = [t.r for t in oos_trades if t.direction == direction]
            if not rs:
                continue
            actual[(key, direction)] = np.asarray(rs)
            tables[(key, direction)] = engine.outcome_table(a, positions, direction, stop_dist, target_dist, policy,
                                                            flags, costs, square_off)
    return actual, tables


def run_study(
    strategy_id: str, timeframe: str, settings: Settings | None = None,
    progress: Any = None, keys: list[str] | None = None,
) -> dict[str, Any]:
    settings = settings or load_settings()
    strat = get_strategy(strategy_id)
    if timeframe not in strat.research_timeframes:
        raise ValueError(f"{strat.name} is researched on {', '.join(strat.research_timeframes)}, not {timeframe}")

    def note(msg: str) -> None:
        if progress:
            progress(msg)

    if keys is None and strat.universe is not None:
        keys = list(strat.universe)
    start = DAILY_START if timeframe == "1d" else None
    preps: dict[str, engine.Prepared] = {}
    skipped: list[str] = []
    closes: dict[str, pd.Series] = {}
    with session_scope() as s:
        insts = list(s.scalars(select(Instrument).where(Instrument.data_feed == DataSource.LIVE).order_by(Instrument.id)))
        insts = [i for i in insts if keys is None or i.key in keys or i.symbol in keys]
        for n, inst in enumerate(insts, 1):
            note(f"Preparing {inst.key} ({n}/{len(insts)})…")
            try:
                preps[inst.key] = engine.prepare(s, inst, timeframe, start=start)
            except ValueError as e:
                skipped.append(f"{inst.key}: {e}")
                continue
            closes[inst.key] = _daily_closes(s, inst, start)
    if not preps:
        raise ValueError(f"no instrument has enough real {timeframe} data: sync real data first")

    calendar = sorted({d for p in preps.values() for d in p.days[engine.WARMUP:]})
    split = DAILY_SPLIT if timeframe == "1d" else calendar[len(calendar) // 2]
    if not calendar[0] < split <= calendar[-1]:
        raise ValueError("the data does not span the in-sample / out-of-sample split")
    square_off = timeframe != "1d" and settings.square_off_intraday

    grid = strat.grid()
    variants: list[Variant] = []
    for vn, p in enumerate(grid, 1):
        p = strat.params(p)
        v = Variant(p, {})
        for key, prep in preps.items():
            note(f"Parameter set {vn}/{len(grid)}: {key}…")
            sigs = engine.entries(strat, prep, p)
            v.trades[key] = engine.simulate(prep.arrays(), sigs, strat.exit_policy(p), strat.exit_flags(prep.frame, p),
                                            engine.costs_for(prep.market, settings), square_off)
            for t in v.trades[key]:
                (v.oos_r if prep.days[t.signal_pos] >= split else v.is_r).append(t.r)
        v.is_ret = _seg_series(v, preps, split, False, calendar)
        v.oos_ret = _seg_series(v, preps, split, True, calendar)
        variants.append(v)

    is_sharpes = [M.sharpe(v.is_ret) if v.is_ret is not None else None for v in variants]
    ranked = [-np.inf if x is None else float(x) for x in is_sharpes]
    best = int(np.argmax(ranked))
    chosen = variants[best]
    assert chosen.is_ret is not None and chosen.oos_ret is not None

    note("Random-entry test…")
    actual, tables = _perm_tables(strat, chosen.params, chosen, preps, settings, split, square_off)
    perm_p = M.permutation_p(actual, tables, iters=PERM_ITERS)
    dsr = M.deflated_sharpe(chosen.is_ret, [s for s in is_sharpes if s is not None])

    bh = M.buy_and_hold(closes)
    bh_is, bh_oos = bh[bh.index < split], bh[bh.index >= split]
    oos_stats = M.trade_stats(chosen.oos_r)
    is_stats = M.trade_stats(chosen.is_r)
    oos_series = M.series_stats(chosen.oos_ret)
    is_series = M.series_stats(chosen.is_ret)
    bh_oos_stats, bh_is_stats = M.series_stats(bh_oos), M.series_stats(bh_is)
    oos_pfs = [M.trade_stats(v.oos_r)["profit_factor"] for v in variants]
    robust_share = sum(1 for pf in oos_pfs if pf is not None and pf > 1) / len(variants)

    oos_trades = [t for key, ts in chosen.trades.items() for t in ts if preps[key].days[t.signal_pos] >= split]
    stress = M.trade_stats([t.r - t.fee_r - t.slip_r for t in oos_trades])

    def num(x: Any) -> float:
        return float(x) if x is not None else float("nan")

    n_oos = int(oos_stats["trades"] or 0)
    checks = {
        "oos_trades": (n_oos >= MIN_OOS_TRADES, n_oos),
        "oos_edge": (num(oos_stats["profit_factor"]) >= 1.2 and num(oos_stats["avg_r"]) > 0,
                     {"profit_factor": oos_stats["profit_factor"], "avg_r": oos_stats["avg_r"]}),
        "random_entry": (perm_p is not None and perm_p <= 0.05, perm_p),
        "beats_hold": (oos_series["sharpe"] is not None and bh_oos_stats["sharpe"] is not None
                       and num(oos_series["sharpe"]) >= num(bh_oos_stats["sharpe"]),
                       {"strategy": oos_series["sharpe"], "buy_hold": bh_oos_stats["sharpe"]}),
        "robust": (robust_share >= 2 / 3, round(robust_share, 3)),
        "deflated_sharpe": (dsr is not None and dsr >= 0.95, None if dsr is None else round(dsr, 3)),
    }
    gates = [{"id": gid, "label": label, "passed": bool(checks[gid][0]), "value": checks[gid][1]} for gid, label in GATES]
    if n_oos < INSUFFICIENT_TRADES:
        verdict = "INSUFFICIENT"
    else:
        verdict = "APPROVED" if all(g["passed"] for g in gates) else "NOT_APPROVED"

    # Charts and tables
    full = pd.concat([chosen.is_ret[chosen.is_ret.index < split], chosen.oos_ret]).groupby(level=0).sum().sort_index()
    bh_full = bh.reindex(full.index).fillna(0.0)
    scale = (full.std() / bh_full.std()) if bh_full.std() > 0 else 1.0
    per_inst = []
    for key, ts in chosen.trades.items():
        prep = preps[key]
        is_r = [t.r for t in ts if prep.days[t.signal_pos] < split]
        oo_r = [t.r for t in ts if prep.days[t.signal_pos] >= split]
        per_inst.append({"instrument": key, "market": prep.market, "bars": prep.n,
                         "from": prep.ts[0].date().isoformat(), "to": prep.ts[-1].date().isoformat(),
                         "is": M.trade_stats(is_r), "oos": M.trade_stats(oo_r),
                         "exits": dict(_count(t.exit_reason for t in ts if prep.days[t.signal_pos] >= split))})
    grid_rows = [{"params": v.params, "chosen": i == best, "is_sharpe": M._f(is_sharpes[i]),
                  "is": M.trade_stats(v.is_r), "oos": M.trade_stats(v.oos_r),
                  "oos_sharpe": M._f(M.sharpe(v.oos_ret)) if v.oos_ret is not None else None}
                 for i, v in enumerate(variants)]
    f = settings.fees
    report = {
        "strategy_id": strat.id, "strategy_name": strat.name, "strategy_version": strat.version, "timeframe": timeframe,
        "verdict": verdict, "params": chosen.params, "exit_policy": strat.exit_policy(chosen.params).describe(),
        "split_date": split.isoformat(), "period": {"from": calendar[0].isoformat(), "to": calendar[-1].isoformat()},
        "instruments": len(preps), "skipped": skipped, "gates": gates,
        "is": {**is_stats, **is_series}, "oos": {**oos_stats, **oos_series},
        "buy_hold": {"is": bh_is_stats, "oos": bh_oos_stats},
        "correlation_to_buy_hold": _corr(chosen.oos_ret, bh_oos),
        "permutation_p": None if perm_p is None else round(perm_p, 4), "deflated_sharpe": checks["deflated_sharpe"][1],
        "cost_stress": {"avg_r": stress["avg_r"], "profit_factor": stress["profit_factor"]},
        "equity": {"strategy": M.curve(full), "buy_hold": M.curve(bh_full * scale), "buy_hold_scale": round(float(scale), 3)},
        "per_instrument": per_inst, "grid": grid_rows,
        "assumptions": [
            "Signals at a bar's close are entered at the next bar's open; a gap through the stop voids the setup.",
            f"Slippage {f.slippage_bps:g} bps on entries, stops and market exits; target exits are limit orders.",
            f"Fees per side: India {f.in_bps_turnover:g} bps of turnover + ₹{f.in_flat_per_order:g}; "
            f"US {f.us_bps_turnover:g} bps + ${f.us_flat_per_order:g} (flat fees converted at the paper equity).",
            "Results are in R (profit ÷ planned risk). Portfolio figures assume 1% of equity risked per trade, "
            "one position per instrument, no compounding.",
            "Prices are cash/index prices from Yahoo Finance, not futures or options: rollovers, basis, option "
            "premiums and spreads are not modelled. Real F&O costs are higher.",
            f"Parameter sets are chosen on data before {split.isoformat()} only; the out-of-sample period is read once.",
            "Buy & hold: equal weight across the same instruments, rebalanced daily. The chart scales it to the "
            "strategy's volatility so the curves are comparable.",
            "Research uses the strategy's research grid, not the parameters edited in the Strategies tab.",
        ],
        "created_at": datetime.now(UTC).isoformat(),
    }
    return report


def _corr(a: pd.Series, b: pd.Series) -> float | None:
    """Correlation of daily returns on the days both have (informational, not a gate)."""
    both = pd.concat([a, b], axis=1, join="inner").dropna()
    if len(both) < 60 or both.iloc[:, 0].std() <= 1e-12 or both.iloc[:, 1].std() <= 1e-12:
        return None
    return round(float(both.corr().iloc[0, 1]), 3)


def _count(items: Any) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for x in items:
        out[x] += 1
    return out


def _daily_closes(session: Session, inst: Instrument, start: datetime | None) -> pd.Series:
    bars = load_bars(session, inst.id, "1d", start=start)
    if bars.empty:
        return pd.Series(dtype=float)
    idx = [cal.local_date(inst.market, to_utc(t)) for t in bars["ts"]]
    return pd.Series(bars["close"].to_numpy(float), index=idx)


def save(report: dict[str, Any]) -> int:
    with session_scope(write=True) as s:
        sync_strategies(s)  # the run references the strategy row
        s.flush()  # a new strategy's row first: the unit of work does not order unrelated inserts
        row = ResearchRun(
            strategy_id=report["strategy_id"], strategy_version=report["strategy_version"],
            timeframe=report["timeframe"], verdict=report["verdict"], params=report["params"],
            summary={k: report[k] for k in ("gates", "oos", "is", "buy_hold", "permutation_p", "deflated_sharpe",
                                             "split_date", "period", "instruments", "exit_policy", "cost_stress")},
            report=report,
        )
        s.add(row)
        s.flush()
        return row.id


# -- background job ----------------------------------------------------------------------------------
@dataclass
class ResearchStatus:
    state: str = "IDLE"  # IDLE, RUNNING, DONE, FAILED
    message: str = "No research has run in this session."
    strategy_id: str | None = None
    timeframe: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    run_id: int | None = None
    verdict: str | None = None


class ResearchJob:
    """One study at a time, in a background thread."""

    def __init__(self) -> None:
        self.status = ResearchStatus()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, strategy_id: str, timeframe: str) -> bool:
        strat = get_strategy(strategy_id)  # raises KeyError for an unknown id
        if timeframe not in strat.research_timeframes:
            raise ValueError(f"{strat.name} is researched on {', '.join(strat.research_timeframes)}, not {timeframe}")
        with self._lock:
            if self.running():
                return False
            self.status = ResearchStatus(state="RUNNING", message="Starting…", strategy_id=strategy_id,
                                         timeframe=timeframe, started_at=datetime.now(UTC).isoformat())
            self._thread = threading.Thread(target=self.run, args=(strategy_id, timeframe), daemon=True,
                                            name="tia-research")
            self._thread.start()
            return True

    def run(self, strategy_id: str, timeframe: str) -> ResearchStatus:
        if self.status.state != "RUNNING":
            self.status = ResearchStatus(state="RUNNING", message="Starting…", strategy_id=strategy_id,
                                         timeframe=timeframe, started_at=datetime.now(UTC).isoformat())

        def progress(msg: str) -> None:
            self.status.message = msg

        try:
            report = run_study(strategy_id, timeframe, progress=progress)
            self.status.run_id = save(report)
            self.status.verdict = report["verdict"]
            self.status.state = "DONE"
            self.status.message = f"Research finished: {report['verdict'].replace('_', ' ').lower()}."
        except Exception as e:
            log.exception("research failed")
            self.status.state, self.status.message = "FAILED", f"Research failed: {e}"[:300]
        finally:
            self.status.finished_at = datetime.now(UTC).isoformat()
        return self.status

    def status_dict(self) -> dict[str, Any]:
        return asdict(self.status)


RESEARCH = ResearchJob()
