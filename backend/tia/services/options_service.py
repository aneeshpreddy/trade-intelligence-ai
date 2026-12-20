"""Option-chain snapshots (simulated, or real US chains from Yahoo) and the options idea attached to signals."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.catalog import InstrumentSpec
from tia.config import Settings
from tia.models import Instrument, OptionContract, OptionSnapshot
from tia.options.black_scholes import greeks
from tia.options.chain import generate_chain, realized_vol, time_to_expiry
from tia.providers.simulated import bars_per_session
from tia.providers.yahoo_options import RealQuote
from tia.types import to_decimal


def _rate(settings: Settings, market: str) -> float:
    return settings.risk_free_rate_in if market == "IN" else settings.risk_free_rate_us


def snapshot_options(
    session: Session, inst: Instrument, spec: InstrumentSpec, ts: datetime, spot: float, closes: np.ndarray,
    settings: Settings,
) -> int:
    contracts = {
        (c.expiry_date, float(c.strike_price), c.option_type): c
        for c in session.scalars(select(OptionContract).where(OptionContract.underlying_id == inst.id))
    }
    # previous open interest per contract (latest snapshot)
    prev_oi: dict[tuple[date, float, str], int] = {}
    last_ts = session.scalar(
        select(func.max(OptionSnapshot.ts)).join(OptionContract).where(OptionContract.underlying_id == inst.id)
    )
    if last_ts is not None:
        by_id = {c.id: k for k, c in contracts.items()}
        for cid, oi in session.execute(
            select(OptionSnapshot.contract_id, OptionSnapshot.open_interest).join(OptionContract)
            .where(OptionContract.underlying_id == inst.id, OptionSnapshot.ts == last_ts)
        ):
            if cid in by_id:
                prev_oi[by_id[cid]] = int(oi)

    rv = realized_vol(closes, bars_per_session(inst.market))
    quotes = generate_chain(spec, ts, spot, rv, _rate(settings, inst.market), prev_oi, settings.simulation.seed)
    rows = []
    for q in quotes:
        key = (q.expiry, float(to_decimal(q.strike)), q.option_type)
        c = contracts.get(key)
        if c is None:
            c = OptionContract(
                underlying_id=inst.id, expiry_date=q.expiry, strike_price=to_decimal(q.strike), option_type=q.option_type,
                multiplier=inst.lot_size, currency=inst.currency, is_simulated=True, is_active=True,
            )
            session.add(c)
            session.flush()
            contracts[key] = c
        prev = prev_oi.get(key)
        rows.append(OptionSnapshot(
            contract_id=c.id, ts=ts, underlying_price=to_decimal(spot), option_price=to_decimal(q.price),
            bid=to_decimal(q.bid), ask=to_decimal(q.ask), volume=q.volume, open_interest=q.open_interest,
            oi_change=q.open_interest - prev if prev is not None else 0, implied_vol=q.iv, delta=q.delta,
            gamma=q.gamma, theta=q.theta, vega=q.vega, source="SIMULATED",
        ))
    session.add_all(rows)
    today = cal.local_date(inst.market, ts)
    session.execute(
        update(OptionContract).where(OptionContract.underlying_id == inst.id, OptionContract.expiry_date < today)
        .values(is_active=False)
    )
    return len(rows)


def snapshot_real_chain(
    session: Session, inst: Instrument, ts: datetime, spot: float, quotes: list[RealQuote], settings: Settings,
) -> int:
    """Store a real chain (Yahoo, delayed) as one snapshot at `ts`; Greeks from Yahoo's implied volatility."""
    contracts = {
        (c.expiry_date, float(c.strike_price), c.option_type): c
        for c in session.scalars(select(OptionContract).where(OptionContract.underlying_id == inst.id))
    }
    prev_oi: dict[int, int] = {}
    last_ts = session.scalar(
        select(func.max(OptionSnapshot.ts)).join(OptionContract).where(OptionContract.underlying_id == inst.id)
    )
    if last_ts is not None:
        prev_oi = dict(session.execute(
            select(OptionSnapshot.contract_id, OptionSnapshot.open_interest).join(OptionContract)
            .where(OptionContract.underlying_id == inst.id, OptionSnapshot.ts == last_ts)
        ).all())
    r = _rate(settings, inst.market)
    rows = []
    for q in quotes:
        key = (q.expiry, float(to_decimal(q.strike)), q.option_type)
        c = contracts.get(key)
        if c is None:
            c = OptionContract(
                underlying_id=inst.id, expiry_date=q.expiry, strike_price=to_decimal(q.strike), option_type=q.option_type,
                multiplier=inst.lot_size, currency=inst.currency, is_simulated=False, is_active=True,
            )
            session.add(c)
            session.flush()
            contracts[key] = c
        iv = min(max(q.iv, 0.01), 3.0)
        g = greeks(spot, q.strike, time_to_expiry(ts, q.expiry, inst.market), r, iv, q.option_type == "CE")
        prev = prev_oi.get(c.id)
        rows.append(OptionSnapshot(
            contract_id=c.id, ts=ts, underlying_price=to_decimal(spot), option_price=to_decimal(q.price),
            bid=to_decimal(q.bid), ask=to_decimal(q.ask), volume=q.volume, open_interest=q.open_interest,
            oi_change=q.open_interest - prev if prev is not None else 0, implied_vol=q.iv, delta=g.delta,
            gamma=g.gamma, theta=g.theta, vega=g.vega, source="LIVE",
        ))
    session.add_all(rows)
    today = cal.local_date(inst.market, ts)
    session.execute(
        update(OptionContract).where(OptionContract.underlying_id == inst.id, OptionContract.expiry_date < today)
        .values(is_active=False)
    )
    return len(rows)


def last_snapshot_ts(session: Session, inst_id: int) -> datetime | None:
    return session.scalar(
        select(func.max(OptionSnapshot.ts)).join(OptionContract).where(OptionContract.underlying_id == inst_id)
    )


def prune_keep_daily(session: Session, inst_id: int, now: datetime, market: str, keep_days: int = 3) -> None:
    """Real chains: intraday snapshots are kept for `keep_days`; the last snapshot of each day is kept for
    good, building a history for later option research."""
    cutoff = now - timedelta(days=keep_days)
    ids = select(OptionContract.id).where(OptionContract.underlying_id == inst_id)
    stamps = session.scalars(
        select(OptionSnapshot.ts).where(OptionSnapshot.contract_id.in_(ids), OptionSnapshot.ts < cutoff).distinct()
    ).all()
    last_per_day: dict[date, datetime] = {}
    for t in stamps:
        d = cal.local_date(market, t)
        if d not in last_per_day or t > last_per_day[d]:
            last_per_day[d] = t
    drop = [t for t in stamps if t not in set(last_per_day.values())]
    if drop:
        session.execute(delete(OptionSnapshot).where(OptionSnapshot.contract_id.in_(ids), OptionSnapshot.ts.in_(drop)))


def prune_snapshots(session: Session, inst_id: int, now: datetime, keep_days: int = 3) -> None:
    """Keep the chain history small: snapshots older than `keep_days` (market time) are removed."""
    cutoff = now - timedelta(days=keep_days)
    ids = select(OptionContract.id).where(OptionContract.underlying_id == inst_id)
    session.execute(delete(OptionSnapshot).where(OptionSnapshot.contract_id.in_(ids), OptionSnapshot.ts < cutoff))


def latest_chain(session: Session, inst_id: int, expiry: date | None = None) -> dict[str, Any] | None:
    last_ts = session.scalar(
        select(func.max(OptionSnapshot.ts)).join(OptionContract).where(OptionContract.underlying_id == inst_id)
    )
    if last_ts is None:
        return None
    rows = session.execute(
        select(OptionContract, OptionSnapshot).join(OptionSnapshot, OptionSnapshot.contract_id == OptionContract.id)
        .where(OptionContract.underlying_id == inst_id, OptionSnapshot.ts == last_ts)
    ).all()
    simulated = any(c.is_simulated for c, _ in rows)
    expiries = sorted({c.expiry_date for c, _ in rows})
    if not expiries:
        return None
    exp = expiry if expiry in expiries else expiries[0]
    strikes: dict[Decimal, dict[str, Any]] = {}
    spot = None
    for c, s in rows:
        if c.expiry_date != exp:
            continue
        spot = float(s.underlying_price)
        leg = {
            "contract_id": c.id, "price": float(s.option_price), "bid": float(s.bid), "ask": float(s.ask),
            "volume": s.volume, "oi": s.open_interest, "oi_change": s.oi_change, "iv": s.implied_vol,
            "delta": s.delta, "gamma": s.gamma, "theta": s.theta, "vega": s.vega,
        }
        strikes.setdefault(c.strike_price, {"strike": float(c.strike_price)})[c.option_type] = leg
    table = [strikes[k] for k in sorted(strikes)]
    ce_oi = sum(r.get("CE", {}).get("oi", 0) for r in table)
    pe_oi = sum(r.get("PE", {}).get("oi", 0) for r in table)
    return {
        "ts": last_ts, "expiry": exp, "expiries": expiries, "spot": spot, "rows": table,
        "pcr": round(pe_oi / ce_oi, 3) if ce_oi else None, "max_pain": _max_pain(table), "simulated": simulated,
    }


def _max_pain(table: list[dict[str, Any]]) -> float | None:
    if not table:
        return None
    best, best_loss = None, float("inf")
    for r in table:
        s = r["strike"]
        loss = sum(
            q.get("CE", {}).get("oi", 0) * max(0.0, s - q["strike"]) + q.get("PE", {}).get("oi", 0) * max(0.0, q["strike"] - s)
            for q in table
        )
        if loss < best_loss:
            best, best_loss = s, loss
    return best


def spread_idea(session: Session, inst: Instrument, direction: str, target: float, now: datetime) -> dict[str, Any] | None:
    """A defined-risk vertical spread in the signal's direction from the latest chain (real or simulated):
    LONG -> bull call spread (buy ATM call, sell the call nearest the target);
    SHORT -> bear put spread (buy ATM put, sell the put nearest the target).
    Uses the nearest expiry at least 5 days out. Returns None if no chain is available."""
    chain_any = latest_chain(session, inst.id)
    if not chain_any:
        return None
    today = cal.local_date(inst.market, now)
    exp = next((e for e in chain_any["expiries"] if (e - today).days >= 5), None)
    if exp is None:
        return None
    chain = latest_chain(session, inst.id, exp)
    assert chain is not None
    spot = chain["spot"]
    leg_type = "CE" if direction == "LONG" else "PE"
    rows = [r for r in chain["rows"] if leg_type in r]
    if len(rows) < 2:
        return None
    atm = min(rows, key=lambda r: abs(r["strike"] - spot))
    if direction == "LONG":
        far = [r for r in rows if r["strike"] > atm["strike"]]
    else:
        far = [r for r in rows if r["strike"] < atm["strike"]]
    if not far:
        return None
    short = min(far, key=lambda r: abs(r["strike"] - target))
    debit = atm[leg_type]["ask"] - short[leg_type]["bid"]
    width = abs(short["strike"] - atm["strike"])
    if debit <= 0 or debit >= width:
        return None
    mult = inst.lot_size
    be = atm["strike"] + debit if direction == "LONG" else atm["strike"] - debit
    name = "Bull call spread" if direction == "LONG" else "Bear put spread"
    t = "C" if inst.market == "US" else "CE"
    if leg_type == "PE":
        t = "P" if inst.market == "US" else "PE"
    summary = (
        f"{name} {exp.isoformat()}: buy {atm['strike']:g}{t} / sell {short['strike']:g}{t} for a net debit of "
        f"{debit:.2f} ({debit * mult:,.0f} per lot of {mult}); max loss {debit * mult:,.0f}, max profit "
        f"{(width - debit) * mult:,.0f}, breakeven {be:.2f}. "
        + ("Simulated prices." if chain["simulated"] else "Yahoo prices, delayed; check live quotes before trading.")
    )
    return {
        "structure": name, "expiry": exp.isoformat(), "long_strike": atm["strike"], "short_strike": short["strike"],
        "option_type": leg_type, "net_debit": round(debit, 2), "multiplier": mult,
        "max_loss": round(debit * mult, 2), "max_profit": round((width - debit) * mult, 2),
        "breakeven": round(be, 2), "long_delta": atm[leg_type]["delta"], "short_delta": short[leg_type]["delta"],
        "summary": summary, "simulated": chain["simulated"],
    }
