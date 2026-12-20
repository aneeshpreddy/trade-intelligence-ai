"""Position sizing and per-trade risk checks (pure functions; portfolio checks live in services)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tia.config import FeeSettings


@dataclass(frozen=True)
class RiskDecision:
    ok: bool
    qty: int = 0
    lots: int = 0
    risk_amount: float = 0.0
    risk_pct: float = 0.0
    reason: str = ""


def trade_unit(market: str, lot_size: int) -> int:
    """Quantity step for the paper trade: one futures lot in India, one share in the US."""
    return lot_size if market == "IN" else 1


def size_position(
    entry: float, stop: float, unit: int, equity: float, risk_pct: float, max_risk_pct: float
) -> RiskDecision:
    per_unit = abs(entry - stop)
    if per_unit <= 0 or not math.isfinite(per_unit):
        return RiskDecision(False, reason="stop equals entry")
    per_lot = per_unit * unit
    budget = equity * risk_pct / 100.0
    lots = int(budget // per_lot)
    if lots < 1:
        one_lot_pct = per_lot / equity * 100
        if one_lot_pct <= max_risk_pct:
            lots = 1
        else:
            return RiskDecision(
                False, risk_amount=per_lot, risk_pct=one_lot_pct,
                reason=f"one lot risks {one_lot_pct:.2f}% of equity, above the {max_risk_pct:.1f}% cap",
            )
    risk_amount = lots * per_lot
    return RiskDecision(True, lots * unit, lots, round(risk_amount, 2), round(risk_amount / equity * 100, 3))


def fees(market: str, entry: float, exit_: float, qty: int, flat_in: float, bps_in: float, flat_us: float, bps_us: float) -> float:
    turnover = (abs(entry) + abs(exit_)) * qty
    flat, bps = (flat_in, bps_in) if market == "IN" else (flat_us, bps_us)
    return round(2 * flat + turnover * bps / 10_000, 2)


# -- vehicles ----------------------------------------------------------------------------------------
VEHICLE_LABELS = {
    "FUTURES": "Futures", "CASH_INTRADAY": "Shares (intraday)", "CASH_DELIVERY": "Shares (delivery)", "SHARES": "Shares",
}


def vehicles_for(market: str, instrument_type: str, has_derivatives: bool, timeframe: str) -> list[str]:
    """Ways to take the trade, in order of preference. India: futures, then cash shares for stocks (an index has
    no cash vehicle here; its option spread is suggested separately). Daily trades are held overnight, so
    cash shares are delivery trades. US: shares."""
    if market != "IN":
        return ["SHARES"]
    out = ["FUTURES"] if has_derivatives else []
    if instrument_type != "INDEX":
        out.append("CASH_DELIVERY" if timeframe == "1d" else "CASH_INTRADAY")
    return out


def vehicle_unit(vehicle: str, lot_size: int) -> int:
    return lot_size if vehicle == "FUTURES" else 1


def trade_costs(
    market: str, vehicle: str | None, direction: str, entry: float, exit_: float, qty: int, f: FeeSettings,
) -> float:
    """Round-trip costs of a trade in its currency."""
    if market != "IN" or vehicle is None:
        return fees(market, entry, exit_, qty, f.in_flat_per_order, f.in_bps_turnover, f.us_flat_per_order, f.us_bps_turnover)
    buy, sell = (entry, exit_) if direction == "LONG" else (exit_, entry)
    bv, sv = abs(buy) * qty, abs(sell) * qty
    ch = f.india
    brokerage = 2 * f.in_flat_per_order
    if vehicle == "FUTURES":
        stt, txn, stamp = sv * ch.futures_stt_sell_pct, (bv + sv) * ch.futures_txn_pct, bv * ch.futures_stamp_buy_pct
    elif vehicle == "CASH_INTRADAY":
        stt, txn, stamp = sv * ch.intraday_stt_sell_pct, (bv + sv) * ch.cash_txn_pct, bv * ch.intraday_stamp_buy_pct
    else:
        stt, txn, stamp = (bv + sv) * ch.delivery_stt_pct, (bv + sv) * ch.cash_txn_pct, bv * ch.delivery_stamp_buy_pct
    stt, txn, stamp = stt / 100, txn / 100, stamp / 100
    sebi = (bv + sv) * ch.sebi_pct / 100
    gst = (brokerage + txn + sebi) * ch.gst_pct / 100
    return round(brokerage + stt + txn + stamp + sebi + gst, 2)


def size_vehicles(
    market: str, instrument_type: str, has_derivatives: bool, lot_size: int, timeframe: str, direction: str,
    entry: float, stop: float, yardstick: float, equity: float, risk_pct: float, max_risk_pct: float, f: FeeSettings,
) -> list[dict[str, Any]]:
    """Sizing and estimated round-trip costs (entry to `yardstick`) for each vehicle."""
    out = []
    for v in vehicles_for(market, instrument_type, has_derivatives, timeframe):
        unit = vehicle_unit(v, lot_size)
        d = size_position(entry, stop, unit, equity, risk_pct, max_risk_pct)
        cost = trade_costs(market, v, direction, entry, yardstick, d.qty if d.ok else unit, f)
        label = VEHICLE_LABELS[v] + (f" (lot of {lot_size})" if v == "FUTURES" else "")
        out.append({
            "vehicle": v, "label": label, "unit": unit, "ok": d.ok, "qty": d.qty, "lots": d.lots if v == "FUTURES" else None,
            "risk_amount": d.risk_amount, "risk_pct": d.risk_pct, "reason": d.reason or None, "est_costs": cost,
            "cost_r": round(cost / d.risk_amount, 3) if d.ok and d.risk_amount else None,
        })
    return out
