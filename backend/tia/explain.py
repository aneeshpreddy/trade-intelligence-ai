"""Human-readable signal explanations, built from fixed templates over the numbers that produced the
signal. No language model is involved in V1: every sentence can be traced to a stored value.
(An LLM could later rephrase this text, but it must never change the numbers or the decision.)
"""

from __future__ import annotations

from typing import Any

from tia.catalog import CATALOG
from tia.enums import is_real
from tia.risk import RiskDecision
from tia.strategies.base import InstrumentInfo, SignalCandidate

NSE_INDICES = {s.symbol for s in CATALOG if s.exchange == "NSE" and s.instrument_type == "INDEX"}

CCY = {"INR": "₹", "USD": "$"}


def fmt_money(v: float, currency: str) -> str:
    return f"{CCY.get(currency, '')}{v:,.2f}"


def explain_signal(
    strategy_name: str,
    inst: InstrumentInfo,
    timeframe: str,
    cand: SignalCandidate,
    score: float,
    breakdown: dict[str, float],
    risk: RiskDecision,
    htf_trend: str | None,
    options_idea: dict[str, Any] | None,
    est_costs: float | None = None,
    size_text: str | None = None,
) -> str:
    c = inst.currency
    if cand.target is not None:
        rr = abs(cand.target - cand.entry) / cand.risk_per_unit if cand.risk_per_unit else 0
        plan = f"Plan: stop {fmt_money(cand.stop, c)}, target {fmt_money(cand.target, c)} ({rr:.1f}R)."
    else:
        plan = f"Plan: initial stop {fmt_money(cand.stop, c)}, no fixed target (the exit rules manage the trade)."
    lines = [
        f"{cand.direction} {inst.symbol} near {fmt_money(cand.entry, c)} on the {timeframe} chart ({strategy_name}).",
        "Why: " + "; ".join(cand.reasons) + ".",
        plan,
    ]
    if risk.ok:
        unit = "lots" if inst.market == "IN" else "shares"
        size = f"{risk.lots} {unit} ({risk.qty} qty)" if inst.market == "IN" else f"{risk.qty} {unit}"
        size = size_text or size
        lines.append(
            f"Size: {size}, risking {fmt_money(risk.risk_amount, c)} ({risk.risk_pct:.2f}% of paper equity)."
        )
        if est_costs is not None and risk.risk_amount > 0:
            lines.append(
                f"Estimated round-trip costs {fmt_money(est_costs, c)} ({est_costs / risk.risk_amount * 100:.0f}% of the risk)."
            )
    else:
        lines.append(f"Not tradable: {risk.reason}.")
    top = sorted(breakdown.items(), key=lambda kv: -kv[1])[:3]
    lines.append(
        f"Score {score:.0f}/100 (a ranking, not a probability); strongest factors: "
        + ", ".join(f"{k.replace('_', ' ')} {v:.0f}" for k, v in top) + "."
    )
    if htf_trend:
        lines.append(f"Daily trend: {htf_trend}.")
    if options_idea:
        lines.append(f"Options idea: {options_idea['summary']}")
    if inst.market == "IN" and inst.symbol in NSE_INDICES:
        lines.append("Index signals are paper-traded on a futures proxy at the index price (basis ignored).")
    if not is_real(inst.data_feed):
        lines.append("Data is SIMULATED: treat this as a tentative illustration, not evidence of an edge.")
    return " ".join(lines)
