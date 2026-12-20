"""Backtest one strategy on one instrument with the shared research engine (tia/research/engine.py).

At bar i the strategy sees only frame rows 0..i. A signal at bar i is entered at bar i+1's open with
slippage; exits use the same rules as paper trading (execution.py) plus the strategy's exit policy
(trailing stop, exit signal, time limit). Fees and slippage come from settings. Sizing uses fixed
starting equity (no compounding). One position at a time.

Results from SIMULATED instruments are stored with is_tentative=True: they illustrate the mechanics
and must not be read as evidence that a strategy works. Use real data for official runs, and the
research report (tia/research/study.py) for the question "does this strategy have an edge?".
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from tia.config import Settings
from tia.enums import RunType, is_real
from tia.execution import gross_pnl
from tia.models import Instrument, StrategyPerformance
from tia.models import Strategy as StrategyRow
from tia.research import engine
from tia.risk import fees as calc_fees
from tia.risk import size_position, trade_unit
from tia.scoring import score_candidate
from tia.services.performance import TradeResult, compute_metrics
from tia.strategies.base import SignalCandidate
from tia.strategies.registry import get_strategy


def run_backtest(
    session: Session, strategy_id: str, instrument_id: int, timeframe: str, settings: Settings,
    params: dict[str, Any] | None = None, start: datetime | None = None, end: datetime | None = None,
    store: bool = True,
) -> dict[str, Any]:
    inst = session.get(Instrument, instrument_id)
    if inst is None:
        raise ValueError("unknown instrument")
    strat = get_strategy(strategy_id)
    allowed = set(strat.timeframes) | set(strat.research_timeframes)
    if timeframe not in allowed:
        raise ValueError(f"{strat.name} runs on {', '.join(sorted(allowed))}, not {timeframe}")
    row = session.get(StrategyRow, strategy_id)
    p = strat.params({**(row.parameters_json if row else {}), **(params or {})})
    prep = engine.prepare(session, inst, timeframe, start=start, end=end)

    equity = settings.risk.equity_inr if inst.currency == "INR" else settings.risk.equity_usd
    f = settings.fees
    unit = trade_unit(inst.market, inst.lot_size)

    def qty_for(e: Any) -> int:
        r = size_position(e.ref_price, e.stop, unit, equity, settings.risk.risk_per_trade_pct,
                          settings.risk.max_risk_per_trade_pct)
        return r.qty if r.ok else 0

    sigs = [e for e in engine.entries(strat, prep, p) if qty_for(e) > 0]
    costs = engine.Costs(0.0, f.slippage_bps)  # fees are charged in currency below
    flags = strat.exit_flags(prep.frame, p)
    square_off = timeframe != "1d" and settings.square_off_intraday
    sims = engine.simulate(prep.arrays(), sigs, strat.exit_policy(p), flags, costs, square_off)

    rows = []
    results = []
    for t in sims:
        qty = qty_for(engine.EntrySignal(t.signal_pos, t.direction, t.ref_price, t.stop0, t.target))
        cost = calc_fees(inst.market, t.entry_price, t.exit_price, qty, f.in_flat_per_order, f.in_bps_turnover,
                         f.us_flat_per_order, f.us_bps_turnover)
        net = gross_pnl(t.direction, t.entry_price, t.exit_price, qty) - cost
        ctx = engine.context(prep, p, t.signal_pos)
        score, _ = score_candidate(ctx, SignalCandidate(t.direction, t.ref_price, t.stop0, t.target), strat.style)
        exit_time = prep.ts[t.exit_pos]
        results.append(TradeResult(exit_time, net, net / (t.risk * qty), score))
        rows.append({
            "direction": t.direction, "entry_time": prep.ts[t.entry_pos].isoformat(),
            "entry_price": round(t.entry_price, 4), "exit_time": exit_time.isoformat(),
            "exit_price": round(t.exit_price, 4), "exit_reason": t.exit_reason, "qty": qty,
            "net_pnl": round(net, 2), "fees": round(cost, 2), "score": score,
        })

    m = compute_metrics(results, equity)
    tentative = not is_real(inst.data_feed)
    ts0, ts1 = prep.ts[0], prep.ts[-1]
    out = {
        "strategy_id": strategy_id, "instrument": inst.key, "instrument_id": inst.id, "timeframe": timeframe,
        "currency": inst.currency, "data_source": inst.data_feed, "is_tentative": tentative, "params": p,
        "exit_policy": strat.exit_policy(p).describe(),
        "period_start": ts0.isoformat(), "period_end": ts1.isoformat(), "bars": prep.n, **m, "trades": rows,
    }
    if store:
        perf = StrategyPerformance(
            strategy_id=strategy_id, strategy_version=row.version if row else strat.version, run_type=RunType.BACKTEST,
            instrument_id=inst.id, timeframe=timeframe, currency=inst.currency, period_start=ts0,
            period_end=ts1, total_trades=m["total_trades"], wins=m["wins"], losses=m["losses"],
            win_rate=m["win_rate"], net_pnl=m["net_pnl"], profit_factor=m["profit_factor"],
            max_drawdown=m["max_drawdown"], max_drawdown_pct=m["max_drawdown_pct"], avg_r=m["avg_r"],
            data_source=inst.data_feed, is_tentative=tentative, params=p,
            details={"equity_curve": m["equity_curve"], "score_buckets": m["score_buckets"], "trades": rows[-200:]},
        )
        session.add(perf)
        session.flush()
        out["id"] = perf.id
    return out
