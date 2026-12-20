"""Signal generation and lifecycle.

New bar -> (1) expire or invalidate ACTIVE signals that no longer hold, (2) run every enabled strategy
on the just-closed bar, (3) score, size and risk-check each candidate, (4) store it as ACTIVE (or
REJECTED with the reason) and raise an alert. Signals stay hypothetical until the user (or the opt-in
auto-paper setting) places a paper order.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.config import Settings
from tia.enums import AlertLevel, SignalStatus, TradeStatus
from tia.explain import explain_signal, fmt_money
from tia.models import Instrument, MarketState, PaperTrade, Signal, TradeEvent
from tia.models import Strategy as StrategyRow
from tia.risk import RiskDecision, size_position, trade_unit
from tia.risk import fees as calc_fees
from tia.scoring import score_candidate
from tia.services.common import add_alert, instrument_info, to_utc
from tia.services.options_service import spread_idea
from tia.services.pipeline import Analysis
from tia.strategies.base import StrategyContext
from tia.strategies.registry import STRATEGIES

log = logging.getLogger(__name__)

TF_MINUTES = {"5m": 5, "15m": 15, "1h": 60, "1d": 1440}


def equity_for(settings: Settings, currency: str) -> float:
    return settings.risk.equity_inr if currency == "INR" else settings.risk.equity_usd


def bars_left_in_session(market: str, ts: datetime, timeframe: str) -> int | None:
    if timeframe == "1d":
        return None
    s = cal.session_containing(market, ts)
    if s is None:
        return 0
    # ceil: the last bar of a session can be shorter than the timeframe (NSE's 15:15 hourly bar is 15 min)
    return math.ceil((s.close_utc - ts) / timedelta(minutes=TF_MINUTES[timeframe])) - 1


def htf_trend(session: Session, inst_id: int, market: str, ts: datetime) -> tuple[str | None, float | None]:
    """Daily trend from the last *completed* session before the bar at `ts` (no look-ahead)."""
    day = cal.local_date(market, ts)
    s = cal.session_for(market, day)
    cutoff = s.open_utc if s else ts
    row = session.scalars(
        select(MarketState).where(MarketState.instrument_id == inst_id, MarketState.timeframe == "1d", MarketState.ts < cutoff)
        .order_by(MarketState.ts.desc()).limit(1)
    ).first()
    return (row.trend_state, row.trend_score) if row else (None, None)


def session_day(market: str, ts: datetime) -> date:
    return cal.local_date(market, ts)


def realized_pnl_today(session: Session, currency: str, market: str, now: datetime) -> float:
    day = session_day(market, now)
    s = cal.session_for(market, day)
    start = s.open_utc if s else now - timedelta(hours=12)
    total = session.scalar(
        select(func.sum(PaperTrade.net_pnl)).where(
            PaperTrade.status == TradeStatus.CLOSED, PaperTrade.currency == currency, PaperTrade.exit_time >= start
        )
    )
    return float(total or 0)


def portfolio_check(session: Session, inst: Instrument, settings: Settings, now: datetime) -> str | None:
    open_n = session.scalar(select(func.count()).select_from(PaperTrade).where(PaperTrade.status == TradeStatus.OPEN)) or 0
    if open_n >= settings.risk.max_open_positions:
        return f"max open paper positions reached ({open_n}/{settings.risk.max_open_positions})"
    equity = equity_for(settings, inst.currency)
    pnl = realized_pnl_today(session, inst.currency, inst.market, now)
    limit = equity * settings.risk.daily_loss_limit_pct / 100
    if pnl <= -limit:
        return f"daily loss limit hit ({fmt_money(pnl, inst.currency)} vs limit -{fmt_money(limit, inst.currency)})"
    return None


# -- lifecycle ---------------------------------------------------------------------------------------
def update_lifecycle(session: Session, inst: Instrument, bar: Mapping[str, Any], trend_state: str | None) -> None:
    """Called for each new bar before strategies run."""
    ts = to_utc(bar["ts"])
    for sig in session.scalars(
        select(Signal).where(Signal.instrument_id == inst.id, Signal.status == SignalStatus.ACTIVE)
    ):
        reason = None
        status = SignalStatus.CANCELED
        stop = float(sig.stop_loss)
        if sig.direction == "LONG" and float(bar["low"]) <= stop or sig.direction == "SHORT" and float(bar["high"]) >= stop:
            reason = f"invalidated: price traded through the stop {stop:.2f} before entry"
        elif trend_state and sig.strategy_id == "trend_breakout" and (
            (sig.direction == "LONG" and trend_state == "BEARISH") or (sig.direction == "SHORT" and trend_state == "BULLISH")
        ):
            reason = f"invalidated: trend flipped to {trend_state}"
        elif ts >= sig.valid_until:
            reason, status = "expired: no entry within the validity window", SignalStatus.EXPIRED
        elif bars_left_in_session(inst.market, ts, sig.timeframe) == 0 and sig.timeframe != "1d":
            reason, status = "expired: session ended", SignalStatus.EXPIRED
        if reason:
            set_signal_status(session, sig, status, reason, ts)


def set_signal_status(session: Session, sig: Signal, status: str, reason: str, ts: datetime) -> None:
    sig.status, sig.status_reason, sig.updated_at = status, reason, ts
    session.add(TradeEvent(signal_id=sig.id, ts=ts, event_type=f"SIGNAL_{status}", message=reason))


# -- generation --------------------------------------------------------------------------------------
def run_strategies(
    session: Session, inst: Instrument, analysis: Analysis, timeframe: str, settings: Settings,
) -> list[Signal]:
    frame = analysis.frame
    if frame.empty:
        return []
    cur = frame.iloc[-1]
    ts = to_utc(cur["ts"])
    info = instrument_info(inst)
    htf_state, htf_score = htf_trend(session, inst.id, inst.market, ts) if timeframe != "1d" else (None, None)
    pbp = analysis.patterns_by_pos()
    created: list[Signal] = []
    for row in session.scalars(select(StrategyRow).where(StrategyRow.enabled.is_(True))):
        strat = STRATEGIES.get(row.id)
        if strat is None or not strat.paper_ready or timeframe not in strat.timeframes:
            continue
        ctx = StrategyContext(
            frame=frame, patterns_by_pos=pbp, instrument=info, timeframe=timeframe,
            params=strat.params(row.parameters_json), htf_trend=htf_state, htf_trend_score=htf_score,
            bars_left_in_session=bars_left_in_session(inst.market, ts, timeframe),
        )
        try:
            cand = strat.evaluate(ctx)
        except Exception:  # a broken strategy must not stop the feed
            log.exception("strategy %s failed on %s", row.id, inst.symbol)
            continue
        if cand is None:
            continue
        dup = session.scalar(
            select(func.count()).select_from(Signal).where(
                Signal.instrument_id == inst.id, Signal.strategy_id == row.id, Signal.direction == cand.direction,
                Signal.status == SignalStatus.ACTIVE,
            )
        )
        open_same = session.scalar(
            select(func.count()).select_from(PaperTrade).where(
                PaperTrade.instrument_id == inst.id, PaperTrade.status == TradeStatus.OPEN,
            )
        )
        if dup or open_same:
            continue
        sig = create_signal(session, inst, info, timeframe, ts, row, strat.name, strat.style, ctx, cand, settings)
        created.append(sig)
    return created


def create_signal(
    session: Session, inst: Instrument, info: Any, timeframe: str, ts: datetime, row: StrategyRow, strat_name: str,
    style: str, ctx: StrategyContext, cand: Any, settings: Settings,
) -> Signal:
    if cand.target is None:
        # Signals, paper trades and the UI store a fixed target; strategies managed by trailing stops or exit
        # conditions only run in research until live mode supports their exit policies (V2 Stage C).
        raise ValueError(f"{row.id} has no fixed target and cannot create live signals yet")
    score, breakdown = score_candidate(ctx, cand, style)
    equity = equity_for(settings, inst.currency)
    risk = size_position(
        cand.entry, cand.stop, trade_unit(inst.market, inst.lot_size), equity,
        settings.risk.risk_per_trade_pct, settings.risk.max_risk_per_trade_pct,
    )
    port = portfolio_check(session, inst, settings, ts)
    if risk.ok and port:
        risk = RiskDecision(False, risk.qty, risk.lots, risk.risk_amount, risk.risk_pct, port)
    idea = spread_idea(session, inst, cand.direction, cand.target, ts) if inst.has_derivatives else None
    f = settings.fees
    est_costs = calc_fees(inst.market, cand.entry, cand.target, risk.qty, f.in_flat_per_order, f.in_bps_turnover,
                          f.us_flat_per_order, f.us_bps_turnover) if risk.ok else None
    text = explain_signal(strat_name, info, timeframe, cand, score, breakdown, risk, ctx.htf_trend, idea, est_costs)
    status = SignalStatus.ACTIVE if risk.ok else SignalStatus.REJECTED
    valid_until = ts + timedelta(minutes=TF_MINUTES[timeframe] * (settings.signal_valid_bars + 1))
    sig = Signal(
        instrument_id=inst.id, strategy_id=row.id, strategy_version=row.version, timeframe=timeframe, ts=ts,
        direction=cand.direction, entry_price=cand.entry, stop_loss=cand.stop, target_price=cand.target,
        suggested_qty=risk.qty if risk.ok else 0, risk_amount=risk.risk_amount, score=score,
        score_breakdown={**breakdown, "facts": {k: _jsonable(v) for k, v in cand.facts.items()}},
        explanation=text, options_idea=idea, status=status, status_reason=None if risk.ok else risk.reason,
        valid_until=valid_until, source=inst.data_feed, created_at=ts, updated_at=ts,
    )
    session.add(sig)
    session.flush()
    session.add(TradeEvent(signal_id=sig.id, ts=ts, event_type=f"SIGNAL_{status}", message=text[:500]))
    notify = risk.ok and settings.alerts.notify_new_signals and score >= settings.alerts.min_score
    title = f"{cand.direction} {inst.symbol} · {strat_name}" if risk.ok else f"Rejected {cand.direction} {inst.symbol}"
    body = (
        f"Entry {cand.entry:.2f} · SL {cand.stop:.2f} · TGT {cand.target:.2f} · score {score:.0f}"
        if risk.ok else (risk.reason or "risk check failed")
    )
    add_alert(session, AlertLevel.SIGNAL if risk.ok else AlertLevel.WARNING, title, body, "signal", sig.id, notify)
    return sig


def _jsonable(v: Any) -> Any:
    try:
        f = float(v)
        return round(f, 4)
    except (TypeError, ValueError):
        return str(v)
