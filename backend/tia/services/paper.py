"""Paper-trading engine. No real orders exist anywhere in this codebase: orders here are database rows.

Order flow: ACTIVE signal -> paper order (PENDING) -> filled at the next bar's open (with slippage)
-> paper trade OPEN -> exits -> CLOSED with P&L and fees.

Exits follow the signal's exit policy, in the same order as the research engine (tia/research/engine.py):
on each 5-minute bar, a pending exit fills at the open, then the stop and target (if any) are checked, then
intraday trades are squared off at the session end. At the close of a bar of the trade's own timeframe
(`on_bar_close`), the trailing stop is tightened, and the exit condition or the holding-time limit may
schedule an exit at the next open. Daily trades are held overnight.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.config import Settings
from tia.enums import AlertLevel, OrderSide, OrderStatus, SignalStatus, TradeStatus, is_real
from tia.execution import BarLike, check_exit, entry_fill, gross_pnl, market_exit
from tia.explain import fmt_money
from tia.models import Instrument, PaperOrder, PaperTrade, Signal, TradeEvent
from tia.risk import trade_costs
from tia.services.common import add_alert, to_utc
from tia.services.signals import portfolio_check
from tia.strategies.base import ExitPolicy
from tia.strategies.registry import STRATEGIES
from tia.types import to_decimal


class PaperError(ValueError):
    pass


def place_order_from_signal(session: Session, sig: Signal, settings: Settings, note: str = "user") -> PaperOrder:
    if sig.status != SignalStatus.ACTIVE:
        raise PaperError(f"signal {sig.id} is {sig.status}, not ACTIVE")
    if sig.suggested_qty <= 0:
        raise PaperError("signal has no tradable size")
    existing = session.scalars(
        select(PaperOrder).where(PaperOrder.signal_id == sig.id, PaperOrder.status == OrderStatus.PENDING)
    ).first()
    if existing:
        return existing
    inst = session.get(Instrument, sig.instrument_id)
    assert inst is not None
    blocked = portfolio_check(session, inst, settings, sig.ts)
    if blocked:
        raise PaperError(blocked)
    order = PaperOrder(
        signal_id=sig.id, instrument_id=sig.instrument_id, side=OrderSide.BUY if sig.direction == "LONG" else OrderSide.SELL,
        order_type="MARKET", quantity=sig.suggested_qty, status=OrderStatus.PENDING, note=note,
    )
    session.add(order)
    session.flush()
    session.add(TradeEvent(signal_id=sig.id, ts=sig.ts, event_type="ORDER_PLACED",
                           message=f"Paper {order.side} {order.quantity} {inst.symbol} at market (next bar open), by {note}"))
    return order


def process_bar(session: Session, inst: Instrument, bar: Mapping[str, Any], settings: Settings) -> None:
    """Fill pending orders at this bar's open, then check exits on this bar."""
    ts = to_utc(bar["ts"])
    b = BarLike(float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"]))
    slip = settings.fees.slippage_bps

    for order in session.scalars(
        select(PaperOrder).where(PaperOrder.instrument_id == inst.id, PaperOrder.status == OrderStatus.PENDING)
    ):
        sig = session.get(Signal, order.signal_id) if order.signal_id else None
        if sig is None:
            order.status, order.note = OrderStatus.REJECTED, "no signal"
            continue
        if sig.status != SignalStatus.ACTIVE:
            order.status, order.note = OrderStatus.CANCELED, f"signal became {sig.status} before the fill"
            continue
        stop = float(sig.stop_loss)
        target = float(sig.target_price) if sig.target_price is not None else None
        gapped = (b.open <= stop) if sig.direction == "LONG" else (b.open >= stop)
        if gapped:
            order.status, order.note = OrderStatus.CANCELED, "opened beyond the stop; entry skipped"
            sig.status, sig.status_reason, sig.updated_at = SignalStatus.CANCELED, "gapped through stop before fill", ts
            session.add(TradeEvent(signal_id=sig.id, ts=ts, event_type="ORDER_CANCELED", message=order.note))
            continue
        price = entry_fill(sig.direction, b.open, slip)
        order.status, order.fill_price, order.filled_at = OrderStatus.FILLED, to_decimal(price), ts
        trade = PaperTrade(
            signal_id=sig.id, order_id=order.id, instrument_id=inst.id, strategy_id=sig.strategy_id,
            direction=sig.direction, status=TradeStatus.OPEN, entry_time=ts, entry_price=to_decimal(price),
            quantity=order.quantity, stop_loss=to_decimal(stop), initial_stop=to_decimal(stop),
            target=to_decimal(target) if target is not None else None, currency=inst.currency, source=sig.source,
            timeframe=sig.timeframe, exit_policy=sig.exit_policy, vehicle=sig.vehicle,
        )
        session.add(trade)
        sig.status, sig.status_reason, sig.updated_at = SignalStatus.FILLED, f"paper order {order.id} filled", ts
        session.flush()
        session.add(TradeEvent(trade_id=trade.id, signal_id=sig.id, ts=ts, event_type="ENTRY_FILLED",
                               message=f"{sig.direction} {order.quantity} {inst.symbol} filled at {price:.2f}"))
        add_alert(session, AlertLevel.TRADE, f"Paper entry: {sig.direction} {inst.symbol}",
                  f"{order.quantity} @ {price:.2f} · SL {stop:.2f} · "
                  + (f"TGT {target:.2f}" if target is not None else ExitPolicy.from_dict(sig.exit_policy).describe()),
                  "trade", trade.id,
                  settings.alerts.notify_trades)

    last_of_session = cal.is_last_bar_of_session(inst.market, ts)
    for trade in session.scalars(
        select(PaperTrade).where(PaperTrade.instrument_id == inst.id, PaperTrade.status == TradeStatus.OPEN)
    ):
        if trade.pending_exit:
            close_trade(session, inst, trade, market_exit(trade.direction, b.open, slip), trade.pending_exit, ts, settings)
            continue
        hit = check_exit(trade.direction, float(trade.stop_loss), _target(trade), b, slip)
        if hit:
            close_trade(session, inst, trade, hit[0], hit[1], ts, settings)
        elif last_of_session and settings.square_off_intraday and trade.timeframe != "1d":
            close_trade(session, inst, trade, market_exit(trade.direction, b.close, slip), "SESSION_END", ts, settings)


def _target(trade: PaperTrade) -> float:
    policy = ExitPolicy.from_dict(trade.exit_policy)
    if trade.target is not None and policy.use_target:
        return float(trade.target)
    return math.inf if trade.direction == "LONG" else -math.inf


def on_bar_close(session: Session, inst: Instrument, timeframe: str, frame: pd.DataFrame, ts: datetime) -> None:
    """At the close of a `timeframe` bar (the last row of `frame`): count it, tighten trailing stops and
    schedule exits from the exit condition or the holding-time limit for trades on this timeframe."""
    if frame.empty:
        return
    last = frame.iloc[-1]
    close, atr = float(last["close"]), float(last.get("atr14", math.nan))
    for trade in session.scalars(select(PaperTrade).where(
        PaperTrade.instrument_id == inst.id, PaperTrade.status == TradeStatus.OPEN,
    )):
        if (trade.timeframe or "5m") != timeframe or trade.pending_exit or to_utc(last["ts"]) < trade.entry_time:
            continue
        policy = ExitPolicy.from_dict(trade.exit_policy)
        trade.bars_held += 1
        long = trade.direction == "LONG"
        if policy.trail_atr and math.isfinite(atr) and atr > 0:
            level = close - policy.trail_atr * atr if long else close + policy.trail_atr * atr
            old = float(trade.stop_loss)
            new = max(old, level) if long else min(old, level)
            if abs(new - old) > 1e-9:
                trade.stop_loss = to_decimal(new)
                session.add(TradeEvent(trade_id=trade.id, signal_id=trade.signal_id, ts=ts, event_type="STOP_MOVED",
                                       message=f"Trailing stop moved to {new:.2f} ({policy.trail_atr:g} ATR below the close)"
                                       if long else f"Trailing stop moved to {new:.2f}"))
        reason = None
        if policy.exit_on_signal:
            sig = session.get(Signal, trade.signal_id) if trade.signal_id else None
            strat = STRATEGIES.get(trade.strategy_id or "")
            if strat is not None:
                params = strat.params(sig.params if sig and sig.params else None)
                flags = strat.exit_flags(frame, params)[0 if long else 1]
                if flags is not None and len(flags) and bool(flags[-1]):
                    reason = "SIGNAL"
        if reason is None and policy.max_bars and trade.bars_held >= policy.max_bars:
            reason = "TIME"
        if reason:
            trade.pending_exit = reason
            what = "exit condition met" if reason == "SIGNAL" else f"held {trade.bars_held} bars"
            session.add(TradeEvent(trade_id=trade.id, signal_id=trade.signal_id, ts=ts, event_type="EXIT_SCHEDULED",
                                   message=f"{what}: exit at the next open"))


def close_trade(
    session: Session, inst: Instrument, trade: PaperTrade, price: float, reason: str, ts: datetime, settings: Settings,
) -> None:
    entry = float(trade.entry_price)
    gross = gross_pnl(trade.direction, entry, price, trade.quantity)
    cost = trade_costs(inst.market, trade.vehicle, trade.direction, entry, price, trade.quantity, settings.fees)
    trade.exit_price, trade.exit_time, trade.exit_reason = to_decimal(price), ts, reason
    trade.gross_pnl, trade.fees, trade.net_pnl = to_decimal(gross), to_decimal(cost), to_decimal(gross - cost)
    trade.status = TradeStatus.CLOSED
    net = gross - cost
    msg = f"{reason.replace('_', ' ').lower()} at {price:.2f}: net {fmt_money(net, inst.currency)} (fees {fmt_money(cost, inst.currency)})"
    session.add(TradeEvent(trade_id=trade.id, signal_id=trade.signal_id, ts=ts, event_type=f"EXIT_{reason}", message=msg))
    add_alert(session, AlertLevel.TRADE, f"Paper exit: {inst.symbol} {reason.replace('_', ' ').title()}", msg, "trade",
              trade.id, settings.alerts.notify_trades)
    session.flush()
    from tia.services.performance import refresh_paper_performance

    if trade.strategy_id:
        refresh_paper_performance(session, trade.strategy_id, trade.currency, settings, real=is_real(trade.source))
