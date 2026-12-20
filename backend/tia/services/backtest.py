"""Bar-by-bar backtester without look-ahead.

At bar i the strategy sees only frame rows 0..i (indicators are causal, and the frame is truncated
before each call). A signal at bar i is entered at bar i+1's open with slippage; exits use the same
rules as paper trading (execution.py). Fees and slippage come from settings. Sizing uses fixed
starting equity (no compounding). One position at a time.

Results from SIMULATED instruments are stored with is_tentative=True: they illustrate the mechanics
and must not be read as evidence that a strategy works. Use real data (fetched or imported) for official runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.analytics.analyze import analyze_frame
from tia.config import Settings
from tia.enums import RunType, is_real
from tia.execution import BarLike, check_exit, entry_fill, gross_pnl, market_exit
from tia.models import Instrument, StrategyPerformance
from tia.models import Strategy as StrategyRow
from tia.risk import fees as calc_fees
from tia.risk import size_position, trade_unit
from tia.scoring import score_candidate
from tia.services.common import instrument_info, load_bars, to_utc
from tia.services.performance import TradeResult, compute_metrics
from tia.services.pipeline import patterns_by_pos
from tia.services.signals import TF_MINUTES
from tia.strategies.base import StrategyContext
from tia.strategies.registry import get_strategy

WARMUP = 60


@dataclass
class BTTrade:
    direction: str
    entry_time: datetime
    entry_price: float
    stop: float
    target: float
    qty: int
    score: float
    exit_time: datetime | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    net_pnl: float | None = None
    fees: float | None = None


def _daily_trend_lookup(daily: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    naive = daily["ts"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy()
    return naive, daily["trend_state"].to_numpy(), daily["trend_score"].to_numpy(float)


def _bars_left(market: str, ts: pd.Series, tf: str) -> np.ndarray:
    if tf == "1d":
        return np.full(len(ts), 10**6)
    out = np.zeros(len(ts), dtype=int)
    cache: dict[Any, Any] = {}
    for i, t in enumerate(ts):
        pt = pd.Timestamp(t).to_pydatetime()
        d = cal.local_date(market, pt)
        if d not in cache:
            cache[d] = cal.session_for(market, d)
        s = cache[d]
        out[i] = int((s.close_utc - pt) / timedelta(minutes=TF_MINUTES[tf])) - 1 if s else 0
    return out


def run_backtest(
    session: Session, strategy_id: str, instrument_id: int, timeframe: str, settings: Settings,
    params: dict[str, Any] | None = None, start: datetime | None = None, end: datetime | None = None,
    store: bool = True,
) -> dict[str, Any]:
    inst = session.get(Instrument, instrument_id)
    if inst is None:
        raise ValueError("unknown instrument")
    strat = get_strategy(strategy_id)
    row = session.get(StrategyRow, strategy_id)
    p = strat.params({**(row.parameters_json if row else {}), **(params or {})})
    bars = load_bars(session, inst.id, timeframe, start=start, end=end)
    if len(bars) < WARMUP + 10:
        raise ValueError(f"not enough {timeframe} bars for a backtest ({len(bars)})")
    frame, pats = analyze_frame(bars, inst.market, timeframe)
    pbp = patterns_by_pos(pats)
    info = instrument_info(inst)

    # Higher-timeframe trend: the last daily state strictly before each bar's session
    d_ts = d_state = d_score = None
    if timeframe != "1d":
        daily = load_bars(session, inst.id, "1d", end=end)
        if len(daily) > 5:
            dframe, _ = analyze_frame(daily, inst.market, "1d")
            d_ts, d_state, d_score = _daily_trend_lookup(dframe)
    session_open = None
    if timeframe != "1d":
        keys = frame["session"].to_numpy()
        session_open = {}
        for k in pd.unique(keys):
            s = cal.session_for(inst.market, pd.Timestamp(k).date())
            session_open[k] = pd.Timestamp(s.open_utc).tz_convert(None).to_datetime64() if s else None

    bars_left = _bars_left(inst.market, frame["ts"], timeframe)
    o, h, lo, c = (frame[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    ts_list = [to_utc(t) for t in frame["ts"]]
    equity = settings.risk.equity_inr if inst.currency == "INR" else settings.risk.equity_usd
    f = settings.fees
    slip = f.slippage_bps
    unit = trade_unit(inst.market, inst.lot_size)

    trades: list[BTTrade] = []
    pos: BTTrade | None = None
    pending: BTTrade | None = None

    def close(t: BTTrade, price: float, reason: str, when: datetime) -> None:
        cost = calc_fees(inst.market, t.entry_price, price, t.qty, f.in_flat_per_order, f.in_bps_turnover,
                         f.us_flat_per_order, f.us_bps_turnover)
        t.exit_price, t.exit_reason, t.exit_time = price, reason, when
        t.fees = cost
        t.net_pnl = gross_pnl(t.direction, t.entry_price, price, t.qty) - cost
        trades.append(t)

    n = len(frame)
    for i in range(WARMUP, n):
        bar = BarLike(o[i], h[i], lo[i], c[i])
        if pending is not None:
            gapped = (o[i] <= pending.stop) if pending.direction == "LONG" else (o[i] >= pending.stop)
            if not gapped:
                pending.entry_price = entry_fill(pending.direction, o[i], slip)
                pending.entry_time = ts_list[i]
                pos = pending
            pending = None
        if pos is not None:
            hit = check_exit(pos.direction, pos.stop, pos.target, bar, slip)
            if hit:
                close(pos, hit[0], hit[1], ts_list[i])
                pos = None
            elif timeframe != "1d" and bars_left[i] <= 0 and settings.square_off_intraday:
                close(pos, market_exit(pos.direction, c[i], slip), "SESSION_END", ts_list[i])
                pos = None
        if pos is None and i < n - 1:
            htf = htf_score = None
            if d_ts is not None and d_state is not None and d_score is not None and session_open is not None:
                so = session_open.get(frame["session"].iat[i])
                if so is not None:
                    j = int(np.searchsorted(d_ts, so, side="left")) - 1
                    if j >= 0:
                        htf, htf_score = str(d_state[j]), float(d_score[j])
            ctx = StrategyContext(
                frame=frame.iloc[: i + 1], patterns_by_pos=pbp, instrument=info, timeframe=timeframe, params=p,
                htf_trend=htf, htf_trend_score=htf_score, bars_left_in_session=int(bars_left[i]) if timeframe != "1d" else None,
            )
            cand = strat.evaluate(ctx)
            if cand is not None:
                risk = size_position(cand.entry, cand.stop, unit, equity, settings.risk.risk_per_trade_pct,
                                     settings.risk.max_risk_per_trade_pct)
                if risk.ok:
                    score, _ = score_candidate(ctx, cand, strat.style)
                    pending = BTTrade(cand.direction, ts_list[i], cand.entry, cand.stop, cand.target, risk.qty, score)
    if pos is not None:
        close(pos, market_exit(pos.direction, c[-1], slip), "END_OF_DATA", ts_list[-1])

    results = [
        TradeResult(t.exit_time, t.net_pnl, t.net_pnl / (abs(t.entry_price - t.stop) * t.qty), t.score)  # type: ignore[arg-type,operator]
        for t in trades
    ]
    m = compute_metrics(results, equity)
    tentative = not is_real(inst.data_feed)
    out = {
        "strategy_id": strategy_id, "instrument": inst.key, "instrument_id": inst.id, "timeframe": timeframe,
        "currency": inst.currency, "data_source": inst.data_feed, "is_tentative": tentative, "params": p,
        "period_start": ts_list[0].isoformat(), "period_end": ts_list[-1].isoformat(), "bars": n, **m,
        "trades": [
            {
                "direction": t.direction, "entry_time": t.entry_time.isoformat(), "entry_price": round(t.entry_price, 4),
                "exit_time": t.exit_time.isoformat() if t.exit_time else None, "exit_price": round(t.exit_price or 0, 4),
                "exit_reason": t.exit_reason, "qty": t.qty, "net_pnl": round(t.net_pnl or 0, 2),
                "fees": round(t.fees or 0, 2), "score": t.score,
            }
            for t in trades
        ],
    }
    if store:
        perf = StrategyPerformance(
            strategy_id=strategy_id, strategy_version=row.version if row else strat.version, run_type=RunType.BACKTEST,
            instrument_id=inst.id, timeframe=timeframe, currency=inst.currency, period_start=ts_list[0],
            period_end=ts_list[-1], total_trades=m["total_trades"], wins=m["wins"], losses=m["losses"],
            win_rate=m["win_rate"], net_pnl=m["net_pnl"], profit_factor=m["profit_factor"],
            max_drawdown=m["max_drawdown"], max_drawdown_pct=m["max_drawdown_pct"], avg_r=m["avg_r"],
            data_source=inst.data_feed, is_tentative=tentative, params=p,
            details={"equity_curve": m["equity_curve"], "score_buckets": m["score_buckets"], "trades": out["trades"][-200:]},
        )
        session.add(perf)
        session.flush()
        out["id"] = perf.id
    return out
