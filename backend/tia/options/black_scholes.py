"""Black-Scholes(-Merton) pricing, Greeks and implied volatility for European options.

Units: T in years, rates and vol as decimals. theta is per calendar day, vega per 1 vol point (0.01).
Indian index options and US equity options are priced alike here; American early exercise is ignored
(a reasonable approximation for calls on non-dividend payers, and for a simulation).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

SQRT_2PI = math.sqrt(2 * math.pi)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT_2PI


@dataclass(frozen=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    theta: float
    vega: float


def _d1_d2(s: float, k: float, t: float, r: float, sigma: float, q: float) -> tuple[float, float]:
    vt = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r - q + 0.5 * sigma * sigma) * t) / vt
    return d1, d1 - vt


def price(s: float, k: float, t: float, r: float, sigma: float, is_call: bool, q: float = 0.0) -> float:
    if t <= 0 or sigma <= 0:
        intrinsic = max(0.0, s - k) if is_call else max(0.0, k - s)
        return intrinsic
    d1, d2 = _d1_d2(s, k, t, r, sigma, q)
    if is_call:
        return s * math.exp(-q * t) * norm_cdf(d1) - k * math.exp(-r * t) * norm_cdf(d2)
    return k * math.exp(-r * t) * norm_cdf(-d2) - s * math.exp(-q * t) * norm_cdf(-d1)


def greeks(s: float, k: float, t: float, r: float, sigma: float, is_call: bool, q: float = 0.0) -> Greeks:
    if t <= 0 or sigma <= 0:
        p = price(s, k, t, r, sigma, is_call, q)
        itm = (s > k) if is_call else (s < k)
        return Greeks(p, (1.0 if is_call else -1.0) if itm else 0.0, 0.0, 0.0, 0.0)
    d1, d2 = _d1_d2(s, k, t, r, sigma, q)
    sqt = math.sqrt(t)
    eq, er = math.exp(-q * t), math.exp(-r * t)
    pdf = norm_pdf(d1)
    gamma = eq * pdf / (s * sigma * sqt)
    vega = s * eq * pdf * sqt / 100.0
    if is_call:
        delta = eq * norm_cdf(d1)
        theta = -s * eq * pdf * sigma / (2 * sqt) - r * k * er * norm_cdf(d2) + q * s * eq * norm_cdf(d1)
    else:
        delta = -eq * norm_cdf(-d1)
        theta = -s * eq * pdf * sigma / (2 * sqt) + r * k * er * norm_cdf(-d2) - q * s * eq * norm_cdf(-d1)
    return Greeks(price(s, k, t, r, sigma, is_call, q), delta, gamma, theta / 365.0, vega)


def implied_vol(
    target: float, s: float, k: float, t: float, r: float, is_call: bool, q: float = 0.0,
    lo: float = 1e-4, hi: float = 5.0, tol: float = 1e-7,
) -> float | None:
    """Newton-Raphson with a bisection fallback. None if the price is outside no-arbitrage bounds."""
    if t <= 0:
        return None
    intrinsic = max(0.0, s * math.exp(-q * t) - k * math.exp(-r * t)) if is_call else max(
        0.0, k * math.exp(-r * t) - s * math.exp(-q * t)
    )
    upper = s * math.exp(-q * t) if is_call else k * math.exp(-r * t)
    if not (intrinsic - tol <= target <= upper + tol):
        return None
    sigma = 0.3
    for _ in range(50):
        p = price(s, k, t, r, sigma, is_call, q)
        diff = p - target
        if abs(diff) < tol:
            return sigma
        v = greeks(s, k, t, r, sigma, is_call, q).vega * 100
        if v < 1e-10:
            break
        nxt = sigma - diff / v
        if not lo < nxt < hi:
            break
        sigma = nxt
    a, b = lo, hi
    for _ in range(200):
        m = 0.5 * (a + b)
        if price(s, k, t, r, m, is_call, q) > target:
            b = m
        else:
            a = m
        if b - a < tol:
            break
    return 0.5 * (a + b)
