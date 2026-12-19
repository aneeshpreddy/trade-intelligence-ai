"""Paper-trading engine. No real orders exist anywhere in this codebase: orders here are database rows.

Order flow: ACTIVE signal -> paper order (PENDING) -> filled at the next bar's open (with slippage)
-> paper trade OPEN -> exits on stop / target / session end / manual close -> CLOSED with P&L and fees.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.config import Settings
from tia.enums import AlertLevel, OrderSide, OrderStatus, SignalStatus, TradeStatus
from tia.execution import BarLike, check_exit, entry_fill, gross_pnl, market_exit
from tia.explain import fmt_money
from tia.models import Instrument, PaperOrder, PaperTrade, Signal, TradeEvent
from tia.risk import fees as calc_fees
from tia.services.common import add_alert, to_utc
from tia.services.signals import portfolio_check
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
        stop, target = float(sig.stop_loss), float(sig.target_price)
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
            quantity=order.quantity, stop_loss=to_decimal(stop), target=to_decimal(target), currency=inst.currency, source=sig.source,
        )
        session.add(trade)
        sig.status, sig.status_reason, sig.updated_at = SignalStatus.FILLED, f"paper order {order.id} filled", ts
        session.flush()
        session.add(TradeEvent(trade_id=trade.id, signal_id=sig.id, ts=ts, event_type="ENTRY_FILLED",
                               message=f"{sig.direction} {order.quantity} {inst.symbol} filled at {price:.2f}"))
        add_alert(session, AlertLevel.TRADE, f"Paper entry: {sig.direction} {inst.symbol}",
                  f"{order.quantity} @ {price:.2f} · SL {stop:.2f} · TGT {target:.2f}", "trade", trade.id,
                  settings.alerts.notify_trades)

    last_of_session = cal.is_last_bar_of_session(inst.market, ts)
    for trade in session.scalars(
        select(PaperTrade).where(PaperTrade.instrument_id == inst.id, PaperTrade.status == TradeStatus.OPEN)
    ):
        hit = check_exit(trade.direction, float(trade.stop_loss), float(trade.target), b, slip)
        if hit:
            close_trade(session, inst, trade, hit[0], hit[1], ts, settings)
        elif last_of_session and settings.square_off_intraday:
            close_trade(session, inst, trade, market_exit(trade.direction, b.close, slip), "SESSION_END", ts, settings)


def close_trade(
    session: Session, inst: Instrument, trade: PaperTrade, price: float, reason: str, ts: datetime, settings: Settings,
) -> None:
    entry = float(trade.entry_price)
    gross = gross_pnl(trade.direction, entry, price, trade.quantity)
    f = settings.fees
    cost = calc_fees(inst.market, entry, price, trade.quantity, f.in_flat_per_order, f.in_bps_turnover,
                     f.us_flat_per_order, f.us_bps_turnover)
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
        refresh_paper_performance(session, trade.strategy_id, trade.currency, settings)
