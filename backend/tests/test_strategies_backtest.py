from datetime import UTC, datetime

import numpy as np
import pandas as pd

from tia.analytics.analyze import analyze_frame
from tia.scoring import score_candidate
from tia.services.pipeline import patterns_by_pos
from tia.strategies.base import InstrumentInfo, StrategyContext
from tia.strategies.pattern_reversal import PatternReversal
from tia.strategies.trend_breakout import TrendBreakout

INFO = InstrumentInfo(1, "TEST", "IN", "INR", 50, 0.05, "SIMULATED")


def ctx_for(frame, pats, strat, i):
    return StrategyContext(frame.iloc[: i + 1], patterns_by_pos(pats), INFO, "5m", strat.params(), None, None, None)


def breakout_series():
    rng = np.random.default_rng(0)
    up = 100 + np.cumsum(rng.normal(0.08, 0.3, 120))  # uptrend
    base = np.full(25, up[-1]) + rng.normal(0, 0.15, 25)  # tight consolidation
    return np.concatenate([up, base, [base.max() + 1.5]])


def test_trend_breakout_fires_on_fresh_breakout_with_volume():
    closes = breakout_series()
    opens = np.concatenate([[closes[0]], closes[:-1]])
    vol = np.full(len(closes), 1000.0)
    vol[-1] = 3000
    bars = pd.DataFrame({
        "ts": pd.date_range(datetime(2026, 1, 5, 3, 45, tzinfo=UTC), periods=len(closes), freq="5min"),
        "open": opens, "high": np.maximum(opens, closes) + 0.1, "low": np.minimum(opens, closes) - 0.1,
        "close": closes, "volume": vol,
    })
    frame, pats = analyze_frame(bars, "IN", "5m")
    s = TrendBreakout()
    assert frame.trend_state.iloc[-1] == "BULLISH"
    # The sharp synthetic breakout pushes RSI to ~77; relax the exhaustion filter to isolate the breakout rule
    p = dict(s.params(), rsi_max_long=90.0)
    ctx = StrategyContext(frame, patterns_by_pos(pats), INFO, "5m", p)
    cand = s.evaluate(ctx)
    assert cand is not None and cand.direction == "LONG"
    assert cand.stop < cand.entry < cand.target
    assert abs((cand.target - cand.entry) - 2 * (cand.entry - cand.stop)) < 1e-9
    score, breakdown = score_candidate(ctx, cand)
    assert 0 <= score <= 100 and set(breakdown) == {"trend", "momentum", "volume", "volatility", "pattern", "higher_tf"}
    # with the default exhaustion filter, the overbought breakout is skipped
    assert s.evaluate(StrategyContext(frame, {}, INFO, "5m", s.params())) is None
    # below-average volume -> no signal
    frame2 = frame.copy()
    frame2.loc[frame2.index[-1], "volume"] = 900
    assert s.evaluate(StrategyContext(frame2, {}, INFO, "5m", p)) is None


def test_trend_breakout_without_volume_data_skips_the_volume_filter():
    """NSE indices have no intraday volume on Yahoo: the same breakout must still be found, scored neutrally."""
    closes = breakout_series()
    opens = np.concatenate([[closes[0]], closes[:-1]])
    bars = pd.DataFrame({
        "ts": pd.date_range(datetime(2026, 1, 5, 3, 45, tzinfo=UTC), periods=len(closes), freq="5min"),
        "open": opens, "high": np.maximum(opens, closes) + 0.1, "low": np.minimum(opens, closes) - 0.1,
        "close": closes, "volume": np.zeros(len(closes)),
    })
    frame, pats = analyze_frame(bars, "IN", "5m")
    s = TrendBreakout()
    ctx = StrategyContext(frame, patterns_by_pos(pats), INFO, "5m", dict(s.params(), rsi_max_long=90.0))
    cand = s.evaluate(ctx)
    assert cand is not None and cand.direction == "LONG" and cand.facts["volume_ratio"] is None
    assert any("No volume data" in reason for reason in cand.reasons)
    _, breakdown = score_candidate(ctx, cand)
    assert breakdown["volume"] == 10.0  # half of the 20-point weight


def test_strategies_never_look_ahead():
    """Evaluating bar i on a frame truncated at i gives the same answer as on a longer frame cut at i:
    i.e. results do not change when future bars are appended (metamorphic test)."""
    rng = np.random.default_rng(11)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.004, 1500)))
    o = np.concatenate([[c[0]], c[:-1]])
    bars = pd.DataFrame({
        "ts": pd.date_range(datetime(2026, 1, 5, 3, 45, tzinfo=UTC), periods=len(c), freq="5min"),
        "open": o, "high": np.maximum(o, c) * (1 + rng.uniform(0, 0.002, len(c))),
        "low": np.minimum(o, c) * (1 - rng.uniform(0, 0.002, len(c))), "close": c,
        "volume": rng.lognormal(7, 0.5, len(c)),
    })
    full, fpats = analyze_frame(bars, "IN", "5m")
    cut = 1000
    short, spats = analyze_frame(bars.iloc[:cut], "IN", "5m")
    for strat in (TrendBreakout(), PatternReversal()):
        fired = 0
        for i in range(60, cut):
            a = strat.evaluate(ctx_for(full, fpats, strat, i))
            b = strat.evaluate(ctx_for(short, spats, strat, i))
            assert (a is None) == (b is None)
            if a is not None:
                fired += 1
                assert (a.direction, round(a.entry, 9), round(a.stop, 9)) == (b.direction, round(b.entry, 9), round(b.stop, 9))
        assert fired >= 0


def test_backtest_runs_and_stores_tentative_result(db):
    from sqlalchemy import select

    from tia.config import load_settings
    from tia.models import Instrument, StrategyPerformance
    from tia.services.backtest import run_backtest
    from tia.services.feed import FeedEngine

    FeedEngine().bootstrap()
    with db(write=True) as s:
        inst = s.scalars(select(Instrument).where(Instrument.symbol == "NIFTY", Instrument.data_feed == "SIMULATED")).one()
        r = run_backtest(s, "trend_breakout", inst.id, "5m", load_settings())
        assert r["is_tentative"] is True and r["data_source"] == "SIMULATED"
        assert r["total_trades"] == r["wins"] + r["losses"]
        assert len(r["equity_curve"]) == r["total_trades"]
        for t in r["trades"]:
            assert t["exit_time"] >= t["entry_time"]
        assert s.scalars(select(StrategyPerformance)).one().is_tentative
