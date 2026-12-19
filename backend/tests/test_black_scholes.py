import math

import pytest

from tia.options import black_scholes as bs


def test_textbook_values():
    # Hull: S=100, K=100, r=5%, sigma=20%, T=1 -> call 10.4506, put 5.5735
    assert bs.price(100, 100, 1, 0.05, 0.2, True) == pytest.approx(10.4506, abs=1e-4)
    assert bs.price(100, 100, 1, 0.05, 0.2, False) == pytest.approx(5.5735, abs=1e-4)


@pytest.mark.parametrize("k", [80, 100, 125])
def test_put_call_parity(k):
    s, t, r, v = 100, 0.5, 0.06, 0.3
    c, p = bs.price(s, k, t, r, v, True), bs.price(s, k, t, r, v, False)
    assert c - p == pytest.approx(s - k * math.exp(-r * t), abs=1e-9)


@pytest.mark.parametrize("is_call", [True, False])
def test_greeks_match_finite_differences(is_call):
    s, k, t, r, v = 105, 100, 0.25, 0.05, 0.25
    g = bs.greeks(s, k, t, r, v, is_call)
    h = 0.01
    up, dn = bs.price(s + h, k, t, r, v, is_call), bs.price(s - h, k, t, r, v, is_call)
    assert g.delta == pytest.approx((up - dn) / (2 * h), abs=1e-5)
    assert g.gamma == pytest.approx((up - 2 * g.price + dn) / h**2, rel=1e-3)
    dv = (bs.price(s, k, t, r, v + 1e-4, is_call) - bs.price(s, k, t, r, v - 1e-4, is_call)) / 2e-4
    assert g.vega == pytest.approx(dv / 100, rel=1e-4)
    dt = 1 / 365
    assert g.theta == pytest.approx(bs.price(s, k, t - dt, r, v, is_call) - g.price, rel=2e-2)


@pytest.mark.parametrize("k,is_call", [(90, True), (100, False), (120, True), (80, False)])
def test_implied_vol_round_trip(k, is_call):
    px = bs.price(100, k, 0.3, 0.04, 0.37, is_call)
    assert bs.implied_vol(px, 100, k, 0.3, 0.04, is_call) == pytest.approx(0.37, abs=1e-5)


def test_implied_vol_rejects_arbitrage_price():
    assert bs.implied_vol(0.0001, 100, 50, 1, 0.05, True) is None  # below intrinsic
