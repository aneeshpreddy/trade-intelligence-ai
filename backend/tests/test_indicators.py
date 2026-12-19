import numpy as np
import pandas as pd

from tia.analytics import indicators as ind

# Wilder's RSI example data (as used by StockCharts). Expected values are TA-Lib's output; StockCharts'
# spreadsheet rounds intermediate averages and shows ~0.07 higher.
WILDER = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28,
          46.28, 46.00, 46.03, 46.41, 46.22, 45.64]


def test_rsi_matches_reference_values():
    r = ind.rsi(np.array(WILDER), 14)
    assert np.isnan(r[:14]).all()
    np.testing.assert_allclose(r[14:20], [70.46, 66.25, 66.48, 69.35, 66.29, 57.92], atol=0.01)


def test_rsi_extremes_and_bounds():
    assert ind.rsi(np.arange(1, 40, dtype=float))[-1] == 100.0
    assert ind.rsi(np.arange(40, 1, -1, dtype=float))[-1] == 0.0
    x = np.random.default_rng(1).normal(0, 1, 500).cumsum() + 100
    r = ind.rsi(x)
    assert np.nanmin(r) >= 0 and np.nanmax(r) <= 100


def test_ema_seeded_with_sma_then_recursive():
    x = np.array([1, 2, 3, 4, 5, 6, 7, 8], dtype=float)
    e = ind.ema(x, 3)
    assert np.isnan(e[:2]).all()
    assert e[2] == 2.0  # SMA of first 3
    alpha = 0.5
    expected = 2.0
    for v in x[3:]:
        expected = expected + alpha * (v - expected)
    assert abs(e[-1] - expected) < 1e-12


def test_macd_is_difference_of_emas():
    x = np.random.default_rng(2).normal(0, 1, 300).cumsum() + 50
    line, sig, hist = ind.macd(x)
    np.testing.assert_allclose(line, ind.ema(x, 12) - ind.ema(x, 26), equal_nan=True)
    np.testing.assert_allclose(hist, line - sig, equal_nan=True)
    assert np.isfinite(sig[-1])


def test_atr_constant_range():
    n = 50
    close = np.full(n, 100.0)
    high, low = close + 1, close - 1
    a = ind.atr(high, low, close, 14)
    assert np.isnan(a[:14]).all()
    np.testing.assert_allclose(a[14:], 2.0)


def test_adx_strong_trend_high_and_di_order():
    x = np.linspace(100, 200, 200)
    adx, pdi, mdi = ind.adx(x + 0.5, x - 0.5, x, 14)
    assert adx[-1] > 50 and pdi[-1] > mdi[-1]


def test_vwap_resets_each_session():
    h = np.array([11, 11, 21, 21.0])
    lo = np.array([9, 9, 19, 19.0])
    c = np.array([10, 10, 20, 20.0])
    v = np.array([1, 3, 2, 2.0])
    vw = ind.session_vwap(h, lo, c, v, np.array(["d1", "d1", "d2", "d2"]))
    np.testing.assert_allclose(vw, [10, 10, 20, 20])


def test_indicators_are_causal():
    """Values on a prefix of the data equal the values computed on the full series."""
    rng = np.random.default_rng(3)
    c = rng.normal(0, 1, 600).cumsum() + 200
    bars = pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": rng.integers(100, 1000, 600)})
    keys = np.repeat(np.arange(8), 75)
    full = ind.compute_indicators(bars, keys)
    part = ind.compute_indicators(bars.iloc[:400], keys[:400])
    pd.testing.assert_frame_equal(full.iloc[:400], part)
