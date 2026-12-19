import numpy as np

from tests.conftest import make_bars
from tia.analytics.analyze import analyze_frame


def test_uptrend_is_bullish_and_downtrend_is_bearish():
    up = make_bars(np.linspace(100, 160, 300) + np.sin(np.arange(300)) * 0.3)
    f, _ = analyze_frame(up, "IN", "5m")
    assert f.trend_state.iloc[-1] == "BULLISH" and f.trend_score.iloc[-1] > 50
    down = make_bars(np.linspace(160, 100, 300) + np.sin(np.arange(300)) * 0.3)
    f, _ = analyze_frame(down, "IN", "5m")
    assert f.trend_state.iloc[-1] == "BEARISH" and f.trend_score.iloc[-1] < -50


def test_flat_market_is_sideways():
    flat = make_bars(100 + np.sin(np.arange(300) / 3) * 0.8)
    f, _ = analyze_frame(flat, "IN", "5m")
    assert f.trend_state.iloc[-1] == "SIDEWAYS"
    assert f.trend_score.between(-100, 100).all() and f.momentum_score.between(-100, 100).all()
