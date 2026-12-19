"""Fill and exit rules shared by the paper-trading engine and the backtester, so both behave identically.

* Market entries fill at the next bar's open, moved against the trade by the slippage.
* Exits are checked on each later bar. A gap through the stop or target fills at the open. When a bar
  touches both stop and target, the stop is assumed to have been hit first (conservative).
* Stop exits pay slippage; target exits are treated as resting limit orders and do not.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BarLike:
    open: float
    high: float
    low: float
    close: float


def entry_fill(direction: str, open_price: float, slippage_bps: float) -> float:
    s = slippage_bps / 10_000
    return open_price * (1 + s) if direction == "LONG" else open_price * (1 - s)


def check_exit(direction: str, stop: float, target: float, bar: BarLike, slippage_bps: float) -> tuple[float, str] | None:
    s = slippage_bps / 10_000
    if direction == "LONG":
        if bar.open <= stop:
            return bar.open * (1 - s), "STOP"
        if bar.open >= target:
            return bar.open, "TARGET"
        if bar.low <= stop:
            return stop * (1 - s), "STOP"
        if bar.high >= target:
            return target, "TARGET"
    else:
        if bar.open >= stop:
            return bar.open * (1 + s), "STOP"
        if bar.open <= target:
            return bar.open, "TARGET"
        if bar.high >= stop:
            return stop * (1 + s), "STOP"
        if bar.low <= target:
            return target, "TARGET"
    return None


def market_exit(direction: str, price: float, slippage_bps: float) -> float:
    s = slippage_bps / 10_000
    return price * (1 - s) if direction == "LONG" else price * (1 + s)


def gross_pnl(direction: str, entry: float, exit_: float, qty: int) -> float:
    return (exit_ - entry) * qty if direction == "LONG" else (entry - exit_) * qty
