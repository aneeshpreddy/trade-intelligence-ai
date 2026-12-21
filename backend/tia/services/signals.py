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
from tia.enums import REAL_FEEDS, AlertLevel, DataSource, SignalStatus, TradeStatus, is_real
from tia.explain import explain_signal, fmt_money
from tia.models import Instrument, MarketState, PaperTrade, ResearchRun, Signal, TradeEvent
from tia.models import Strategy as StrategyRow
from tia.risk import RiskDecision, size_vehicles
from tia.scoring import score_candidate
from tia.services.common import add_alert, instrument_info, to_utc
from tia.services.options_service import spread_idea
from tia.services.pipeline import Analysis
from tia.strategies.base import ExitPolicy, StrategyContext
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


def same_data(feed: str) -> list[str]:
    """Sources sharing a paper account with `feed`: simulated and real-data trades are kept apart."""
    return sorted(REAL_FEEDS) if is_real(feed) else [DataSource.SIMULATED]


def realized_pnl_today(session: Session, currency: str, market: str, now: datetime, feed: str = DataSource.SIMULATED) -> float:
    day = session_day(market, now)
    s = cal.session_for(market, day)
    start = s.open_utc if s else now - timedelta(hours=12)
    total = session.scalar(
        select(func.sum(PaperTrade.net_pnl)).where(
            PaperTrade.status == TradeStatus.CLOSED, PaperTrade.currency == currency, PaperTrade.exit_time >= start,
            PaperTrade.exit_time <= now, PaperTrade.source.in_(same_data(feed)),
        )
    )
    return float(total or 0)


def portfolio_check(session: Session, inst: Instrument, settings: Settings, now: datetime) -> str | None:
    """Limits of the paper account the instrument's data belongs to (simulated or real)."""
    open_n = session.scalar(select(func.count()).select_from(PaperTrade).where(
        PaperTrade.status == TradeStatus.OPEN, PaperTrade.source.in_(same_data(inst.data_feed)))) or 0
    if open_n >= settings.risk.max_open_positions:
        return f"max open paper positions reached ({open_n}/{settings.risk.max_open_positions})"
    equity = equity_for(settings, inst.currency)
    pnl = realized_pnl_today(session, inst.currency, inst.market, now, inst.data_feed)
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
def is_proven(session: Session, strategy_id: str, timeframe: str, params: dict[str, Any]) -> bool:
    """True when the latest study of this strategy on this timeframe is APPROVED and the live parameters
    are the ones it approved."""
    run = session.scalars(
        select(ResearchRun).where(ResearchRun.strategy_id == strategy_id, ResearchRun.timeframe == timeframe)
        .order_by(ResearchRun.created_at.desc(), ResearchRun.id.desc()).limit(1)
    ).first()
    if run is None or run.verdict != "APPROVED":
        return False
    return all(params.get(k) == v for k, v in run.params.items())


def signal_valid_until(market: str, ts: datetime, timeframe: str, settings: Settings) -> datetime:
    """Intraday: a few bars. Daily (decided after the close, entered at the next open): until the next
    session closes."""
    if timeframe == "1d":
        today = cal.session_for(market, cal.local_date(market, ts))
        return cal.next_session(market, today.close_utc if today else ts).close_utc
    return ts + timedelta(minutes=TF_MINUTES[timeframe] * (settings.signal_valid_bars + 1))


def run_strategies(
    session: Session, inst: Instrument, analysis: Analysis, timeframe: str, settings: Settings,
    late_reason: str | None = None,
) -> list[Signal]:
    """`late_reason`: the bar arrived too late to act on; signals are stored as missed, without alerts."""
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
        if strat.universe is not None and inst.key not in strat.universe:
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
        sig = create_signal(session, inst, info, timeframe, ts, row, strat.name, strat.style, ctx, cand, settings,
                            exit_policy=strat.exit_policy(ctx.params), late_reason=late_reason)
        created.append(sig)
    return created


def create_signal(
    session: Session, inst: Instrument, info: Any, timeframe: str, ts: datetime, row: StrategyRow, strat_name: str,
    style: str, ctx: StrategyContext, cand: Any, settings: Settings, exit_policy: ExitPolicy | None = None,
    late_reason: str | None = None,
) -> Signal:
    policy = exit_policy or ExitPolicy()
    score, breakdown = score_candidate(ctx, cand, style)
    equity = equity_for(settings, inst.currency)
    # Without a fixed target, the option idea and the cost estimate use a 2R move as a yardstick
    yardstick = cand.target if cand.target is not None else cand.entry + 2 * (cand.entry - cand.stop)
    vehicles = size_vehicles(
        inst.market, inst.instrument_type, inst.has_derivatives, inst.lot_size, timeframe, cand.direction,
        cand.entry, cand.stop, yardstick, equity, settings.risk.risk_per_trade_pct, settings.risk.max_risk_per_trade_pct,
        settings.fees,
    )
    chosen = next((v for v in vehicles if v["ok"]), vehicles[0] if vehicles else None)
    if chosen is None:
        risk = RiskDecision(False, reason="no tradable vehicle")
    elif chosen["ok"]:
        risk = RiskDecision(True, chosen["qty"], chosen["lots"] or 0, chosen["risk_amount"], chosen["risk_pct"])
    else:
        risk = RiskDecision(False, risk_amount=chosen["risk_amount"], risk_pct=chosen["risk_pct"],
                            reason=f"{chosen['label']}: {chosen['reason']}")
    port = portfolio_check(session, inst, settings, ts)
    if risk.ok and port:
        risk = RiskDecision(False, risk.qty, risk.lots, risk.risk_amount, risk.risk_pct, port)
    idea = spread_idea(session, inst, cand.direction, yardstick, ts) if inst.has_derivatives else None
    est_costs = chosen["est_costs"] if risk.ok and chosen else None
    size_text = None
    if chosen and risk.ok:
        size_text = (f"{chosen['label']}, {chosen['lots']} lot{'s' if chosen['lots'] != 1 else ''} ({chosen['qty']} qty)"
                     if chosen["vehicle"] == "FUTURES" else f"{chosen['label']}, {chosen['qty']} shares")
    text = explain_signal(strat_name, info, timeframe, cand, score, breakdown, risk, ctx.htf_trend, idea, est_costs,
                          size_text=size_text)
    skipped = [v for v in vehicles if not v["ok"] and v is not chosen]
    if risk.ok and skipped:
        text += " " + " ".join(f"{v['label']} does not fit: {v['reason']}." for v in skipped)
    if cand.target is None or not policy.use_target or policy.trail_atr or policy.exit_on_signal or policy.max_bars:
        text += f" Exit rules: {policy.describe()}."
    proven = is_proven(session, row.id, timeframe, ctx.params)
    real = inst.data_feed != DataSource.SIMULATED
    if real and not proven:
        text += " Unproven: this strategy has not passed the research tests on real data (Research tab)."
    status = SignalStatus.ACTIVE if risk.ok else SignalStatus.REJECTED
    reason = None if risk.ok else risk.reason
    if late_reason and risk.ok:
        status, reason = SignalStatus.EXPIRED, f"missed: {late_reason}"
    valid_until = signal_valid_until(inst.market, ts, timeframe, settings)
    sig = Signal(
        instrument_id=inst.id, strategy_id=row.id, strategy_version=row.version, timeframe=timeframe, ts=ts,
        direction=cand.direction, entry_price=cand.entry, stop_loss=cand.stop,
        target_price=cand.target if policy.use_target else None,
        suggested_qty=risk.qty if risk.ok else 0, risk_amount=risk.risk_amount, score=score,
        score_breakdown={**breakdown, "facts": {k: _jsonable(v) for k, v in cand.facts.items()}},
        explanation=text, options_idea=idea, status=status, status_reason=reason,
        valid_until=valid_until, source=inst.data_feed, created_at=ts, updated_at=ts,
        params=dict(ctx.params), exit_policy=policy.to_dict(), proven=proven,
        vehicle=chosen["vehicle"] if chosen and risk.ok else None, vehicles=vehicles,
    )
    session.add(sig)
    session.flush()
    session.add(TradeEvent(signal_id=sig.id, ts=ts, event_type=f"SIGNAL_{status}", message=text[:500]))
    if status == SignalStatus.EXPIRED:  # missed: recorded for the history, no alert
        return sig
    notify = (risk.ok and settings.alerts.notify_new_signals and score >= settings.alerts.min_score
              and (proven or not real or settings.alerts.notify_unproven))
    label = "" if proven or not real else " (unproven)"
    title = (f"{cand.direction} {inst.symbol} · {strat_name}{label}" if risk.ok
             else f"Rejected {cand.direction} {inst.symbol}")
    tgt = f"TGT {cand.target:.2f}" if sig.target_price is not None else "trailing exit"
    body = (
        f"Entry {cand.entry:.2f} · SL {cand.stop:.2f} · {tgt} · score {score:.0f}"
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
