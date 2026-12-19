"""Simulated option chains. Everything here is synthetic and tagged SIMULATED.

* Expiries: India monthly = last Tuesday of the month (NIFTY also has weekly Tuesday expiries);
  US monthly = third Friday, weeklies every Friday. A holiday moves expiry to the previous trading day.
* Implied vol: the underlying's recent realized vol plus a modest premium, with a smile/skew:
  iv = base * (1 + 1.6 m^2 - 0.35 m) where m = ln(K/S) / sqrt(T).
* Open interest: concentrated at the money and on round strikes, puts heavier below spot and calls
  above. OI drifts between snapshots and moves with the underlying.
* Premiums and Greeks: Black-Scholes at the simulated IV. Bid/ask: a spread around the model price.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from tia import market_calendar as cal
from tia.catalog import InstrumentSpec
from tia.options import black_scholes as bs

N_STRIKES_EACH_SIDE = 10


@dataclass(frozen=True)
class OptionQuote:
    expiry: date
    strike: float
    option_type: str  # CE / PE
    price: float
    bid: float
    ask: float
    volume: int
    open_interest: int
    iv: float
    delta: float
    gamma: float
    theta: float
    vega: float


def _adjust_for_holiday(market: str, d: date) -> date:
    while not cal.is_trading_day(market, d):
        d -= timedelta(days=1)
    return d


def monthly_expiry(market: str, year: int, month: int) -> date:
    if market == "IN":
        d = cal._last_weekday(year, month, 1)  # last Tuesday
    else:
        d = cal._nth_weekday(year, month, 4, 3)  # third Friday
    return _adjust_for_holiday(market, d)


def expiries(spec: InstrumentSpec, today: date, n_monthly: int = 2) -> list[date]:
    out: set[date] = set()
    y, m = today.year, today.month
    while len(out) < n_monthly:
        e = monthly_expiry(spec.market, y, m)
        if e >= today:
            out.add(e)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if spec.weekly_options:
        wd = 1 if spec.market == "IN" else 4
        d = today + timedelta(days=(wd - today.weekday()) % 7)
        out.add(_adjust_for_holiday(spec.market, d) if d >= today else d)
    return sorted(e for e in out if e >= today)


def strikes_around(spot: float, step: float, n: int = N_STRIKES_EACH_SIDE) -> list[float]:
    atm = round(spot / step) * step
    return [round(atm + i * step, 4) for i in range(-n, n + 1) if atm + i * step > 0]


def time_to_expiry(now: datetime, expiry: date, market: str) -> float:
    s = cal.session_for(market, expiry)
    close = s.close_utc if s else datetime.combine(expiry, datetime.min.time(), now.tzinfo)
    return max((close - now).total_seconds(), 60.0) / (365.0 * 24 * 3600)


def smile_iv(base_iv: float, spot: float, strike: float, t: float) -> float:
    m = math.log(strike / spot) / math.sqrt(max(t, 1 / 365))
    return float(np.clip(base_iv * (1 + 1.6 * m * m - 0.35 * m), 0.05, 2.5))


def generate_chain(
    spec: InstrumentSpec,
    now: datetime,
    spot: float,
    realized_vol: float,
    rate: float,
    prev_oi: dict[tuple[date, float, str], int],
    seed: int = 42,
) -> list[OptionQuote]:
    rng = np.random.default_rng([seed, zlib.crc32(spec.key.encode()), int(now.timestamp()) & 0xFFFFFFFF])
    base_iv = float(np.clip(realized_vol * 1.1 + 0.02, 0.08, 1.2))
    today = cal.local_date(spec.market, now)
    tick = spec.tick_size
    quotes: list[OptionQuote] = []
    for exp in expiries(spec, today):
        t = time_to_expiry(now, exp, spec.market)
        near = 1.0 / (1.0 + 20 * t)  # near expiries trade more
        for k in strikes_around(spot, spec.strike_step):
            for ot in ("CE", "PE"):
                is_call = ot == "CE"
                iv = smile_iv(base_iv, spot, k, t)
                g = bs.greeks(spot, k, t, rate, iv, is_call)
                px = max(tick, round(g.price / tick) * tick)
                spread = max(tick, round(px * 0.006 / tick) * tick)
                dist = (k - spot) / (spot * max(base_iv, 0.05) * math.sqrt(max(t, 1 / 365)))
                otm_side = (k >= spot) if is_call else (k <= spot)
                shape = math.exp(-0.5 * dist * dist) * (1.4 if otm_side else 0.6)
                round_bonus = 1.6 if abs(k / (spec.strike_step * 5) - round(k / (spec.strike_step * 5))) < 1e-9 else 1.0
                target_oi = spec.base_volume * 4 * shape * round_bonus * (0.4 + near)
                key = (exp, k, ot)
                prev = prev_oi.get(key)
                oi = target_oi * math.exp(rng.normal(0, 0.05)) if prev is None else prev + 0.15 * (target_oi - prev) + rng.normal(0, 0.01 * target_oi + 1)
                oi_i = max(0, int(oi / spec.lot_size) * spec.lot_size)
                vol = max(0, int(abs(rng.normal(0.25, 0.15)) * target_oi * (0.5 + near)))
                quotes.append(
                    OptionQuote(
                        exp, k, ot, px, max(tick, px - spread / 2), px + spread / 2, vol, oi_i, round(iv, 4),
                        round(g.delta, 4), round(g.gamma, 6), round(g.theta, 4), round(g.vega, 4),
                    )
                )
    return quotes


def realized_vol(closes: np.ndarray, bars_per_day: int) -> float:
    """Annualized close-to-close vol from intraday bars."""
    if len(closes) < 20:
        return 0.2
    r = np.diff(np.log(closes[-400:]))
    return float(np.std(r) * math.sqrt(252 * bars_per_day))
