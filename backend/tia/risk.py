"""Position sizing and per-trade risk checks (pure functions; portfolio checks live in services)."""

from __future__ import annotations

import math
from dataclasses import dataclass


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
