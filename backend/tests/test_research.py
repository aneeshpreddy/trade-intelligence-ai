"""Research engine, metrics and the strategy study: exit rules, no look-ahead, statistics, end to end."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pandas as pd
import pytest

from tia import market_calendar as cal
from tia.research import engine
from tia.research import metrics as M
from tia.strategies.base import EntrySignal, ExitPolicy

NO_COSTS = engine.Costs(0.0, 0.0)
NOFLAGS = (None, None)


def arrays(rows, atr=1.0, last=None) -> engine.Arrays:
    a = np.asarray(rows, dtype=float)
    n = len(a)
    los = np.zeros(n, dtype=bool)
    for i in last or []:
        los[i] = True
    return engine.Arrays(a[:, 0], a[:, 1], a[:, 2], a[:, 3], np.full(n, atr), los)


def sim(a, e, policy=ExitPolicy(), flags=NOFLAGS, costs=NO_COSTS, square_off=False):
    return engine.simulate_one(a, e, policy, flags, costs, square_off)


# -- exit rules --------------------------------------------------------------------------------------
def test_gap_through_stop_voids_the_entry():
    a = arrays([(100, 101, 99, 100), (94, 95, 93, 94), (94, 95, 93, 94)])
    assert sim(a, EntrySignal(0, "LONG", 100, 95, 110)) is None
    assert sim(a, EntrySignal(0, "LONG", 100, 90, 110)) is not None


def test_stop_assumed_first_when_a_bar_touches_both():
    a = arrays([(100, 101, 99, 100), (100, 111, 94, 105), (105, 106, 104, 105)])
    t = sim(a, EntrySignal(0, "LONG", 100, 95, 110))
    assert t.exit_reason == "STOP" and t.exit_price == 95 and t.r == pytest.approx(-1.0)


def test_target_exit_and_r_multiple():
    a = arrays([(100, 101, 99, 100), (100, 103, 99, 102), (102, 111, 101, 109)])
    t = sim(a, EntrySignal(0, "LONG", 100, 95, 110))
    assert (t.exit_reason, t.exit_pos, t.exit_price) == ("TARGET", 2, 110)
    assert t.r == pytest.approx(2.0)


def test_trailing_stop_ratchets_and_never_loosens():
    rows = [(100, 101, 99, 100), (100, 103, 99, 103), (103, 106, 102, 106), (106, 106, 104.5, 105), (105, 105, 100, 101)]
    t = sim(arrays(rows, atr=1.0), EntrySignal(0, "LONG", 100, 97, None), ExitPolicy(use_target=False, trail_atr=2.0))
    # stop: 97 -> 101 (103-2) -> 104 (106-2) -> stays 104 after the close at 105 (103 is lower) -> hit at bar 4
    assert t.exit_reason == "STOP" and t.exit_pos == 4 and t.exit_price == 104
    assert t.r == pytest.approx(4 / 3)


def test_exit_flag_closes_at_the_next_open():
    rows = [(100, 101, 99, 100), (100, 102, 99, 101), (101, 103, 100, 102), (105, 106, 104, 105), (105, 105, 105, 105)]
    flag = np.array([False, False, True, False, False])
    t = sim(arrays(rows), EntrySignal(0, "LONG", 100, 90, None), ExitPolicy(use_target=False, exit_on_signal=True),
            flags=(flag, None))
    assert (t.exit_reason, t.exit_pos, t.exit_price) == ("SIGNAL", 3, 105)


def test_time_exit_after_max_bars():
    rows = [(100, 101, 99, 100)] + [(100, 101, 99, 100)] * 6
    t = sim(arrays(rows), EntrySignal(0, "LONG", 100, 90, None), ExitPolicy(use_target=False, max_bars=3))
    assert (t.exit_reason, t.exit_pos) == ("TIME", 4)  # held bars 1..3, out at bar 4's open


def test_session_end_and_end_of_data():
    rows = [(100, 101, 99, 100), (100, 101, 99, 100.5), (100, 101, 99, 101), (101, 101, 99, 100)]
    a = arrays(rows, last=[2])
    t = sim(a, EntrySignal(0, "LONG", 100, 90, 120), square_off=True)
    assert (t.exit_reason, t.exit_pos, t.exit_price) == ("SESSION_END", 2, 101)
    t = sim(a, EntrySignal(0, "LONG", 100, 90, 120), square_off=False)
    assert (t.exit_reason, t.exit_pos) == ("END_OF_DATA", 3)


def test_short_trade_and_costs():
    rows = [(100, 101, 99, 100), (100, 101, 95, 96), (96, 97, 89, 90)]
    costs = engine.Costs(fee_bps=10.0, slippage_bps=0.0)
    t = sim(arrays(rows), EntrySignal(0, "SHORT", 100, 105, 90), costs=costs)
    assert t.exit_reason == "TARGET" and t.gross_r == pytest.approx(2.0)
    assert t.fee_r == pytest.approx((100 + 90) * 0.001 / 5) and t.r == pytest.approx(t.gross_r - t.fee_r)


def test_marks_follow_the_close_and_end_at_the_net_result():
    rows = [(100, 101, 99, 100), (100, 103, 99, 102), (102, 104, 101, 103), (103, 111, 102, 110)]
    t = sim(arrays(rows), EntrySignal(0, "LONG", 100, 95, 110))
    assert t.marks == [(1, pytest.approx(0.4)), (2, pytest.approx(0.6)), (3, pytest.approx(2.0))]


def test_one_position_at_a_time():
    rows = [(100, 101, 99, 100)] * 3 + [(100, 111, 99, 110)] + [(110, 111, 109, 110)] * 4
    a = arrays(rows)
    sigs = [EntrySignal(0, "LONG", 100, 90, 110), EntrySignal(1, "LONG", 100, 90, 110),
            EntrySignal(3, "LONG", 110, 100, 130), EntrySignal(5, "LONG", 110, 100, 130)]
    trades = engine.simulate(a, sigs, ExitPolicy(), NOFLAGS, NO_COSTS, False)
    # first trade fills at bar 1, exits at bar 3 (target); the signal at bar 1 is skipped, the one at bar 3 is taken
    assert [(t.signal_pos, t.exit_pos) for t in trades] == [(0, 3), (3, 7)]


# -- no look-ahead -----------------------------------------------------------------------------------
def _daily_frame(n=900, seed=3) -> pd.DataFrame:
    from tia.analytics.analyze import analyze_frame

    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.012, n)))
    o = np.concatenate([[c[0]], c[:-1]]) * (1 + rng.normal(0, 0.002, n))
    days = cal.trading_days("US", date(2020, 1, 1), date(2026, 1, 1))[:n]
    bars = pd.DataFrame({
        "ts": [cal.session_for("US", d).open_utc for d in days], "open": o,
        "high": np.maximum(o, c) * 1.004, "low": np.minimum(o, c) * 0.996, "close": c, "volume": 1e6,
    })
    bars["ts"] = pd.to_datetime(bars["ts"], utc=True)
    frame, _ = analyze_frame(bars, "US", "1d")
    return frame


@pytest.mark.parametrize("sid", ["trend_following", "pullback_uptrend", "index_trend"])
def test_vector_signals_are_causal_and_match_evaluate(sid):
    from tia.strategies.base import InstrumentInfo, StrategyContext
    from tia.strategies.registry import get_strategy

    strat = get_strategy(sid)
    frame = _daily_frame()
    p = strat.params()
    full = strat.signals(frame, p)
    info = InstrumentInfo(1, "X", "US", "USD", 1, 0.01, "LIVE")
    hits = 0
    for k in range(250, len(frame), 7):
        part = strat.signals(frame.iloc[: k + 1], p)
        assert part.long[-1] == full.long[k] and part.short[-1] == full.short[k]
        assert np.allclose(part.stop_dist[-1], full.stop_dist[k], equal_nan=True)
        exit_part, exit_full = strat.exit_flags(frame.iloc[: k + 1], p)[0], strat.exit_flags(frame, p)[0]
        assert exit_part[-1] == exit_full[k]
        cand = strat.evaluate(StrategyContext(frame.iloc[: k + 1], {}, info, "1d", p))
        assert (cand is not None) == bool(full.long[k] or full.short[k])
        if cand is not None:
            hits += 1
            assert cand.target is None and cand.stop < cand.entry
    assert hits > 0


def test_bars_left_counts_the_short_last_bar():
    d = date(2026, 12, 18)  # Friday, NSE open 09:15-15:30 IST: hourly bars 09:15 .. 15:15 (the last one is 15 minutes)
    tz = cal.SESSIONS["IN"][0]
    ts = [datetime.combine(d, time(h, 15), tzinfo=tz).astimezone(UTC) for h in range(9, 16)]
    left = engine.bars_left_array("IN", ts, "1h")
    assert list(left) == [6, 5, 4, 3, 2, 1, 0]
    from tia.services.signals import bars_left_in_session

    assert [bars_left_in_session("IN", t, "1h") for t in ts] == [6, 5, 4, 3, 2, 1, 0]


# -- metrics -----------------------------------------------------------------------------------------
def test_trade_stats_and_series():
    s = M.trade_stats([2.0, -1.0, -1.0, 3.0])
    assert s["trades"] == 4 and s["win_rate"] == 0.5 and s["profit_factor"] == 2.5 and s["avg_r"] == 0.75
    assert M.trade_stats([])["trades"] == 0
    ret = pd.Series([0.01, -0.02, 0.01, 0.03])
    assert M.max_drawdown(ret) == pytest.approx(0.02)
    assert M.sharpe(pd.Series([0.001] * 30)) is None  # no variance
    rng = np.random.default_rng(1)
    x = pd.Series(rng.normal(0.001, 0.01, 2520))
    assert M.sharpe(x) == pytest.approx(x.mean() / x.std() * np.sqrt(252))


def test_permutation_separates_skill_from_luck():
    rng = np.random.default_rng(0)
    table = rng.normal(0, 1, 2000)
    good = np.sort(table)[-100:]  # picks the best entries
    lucky = rng.choice(table, 100)
    assert M.permutation_p({("A", "LONG"): good}, {("A", "LONG"): table}) < 0.01
    assert M.permutation_p({("A", "LONG"): lucky}, {("A", "LONG"): table}) > 0.05


def test_deflated_sharpe_penalises_many_trials():
    rng = np.random.default_rng(5)
    ret = pd.Series(rng.normal(0.0008, 0.01, 1500))  # Sharpe about 1.3
    one = M.deflated_sharpe(ret, [M.sharpe(ret)])
    many = M.deflated_sharpe(ret, list(rng.normal(0, 0.8, 50)) + [M.sharpe(ret)])
    assert one is not None and many is not None
    assert one > 0.95 and many < one
    noise = pd.Series(rng.normal(0, 0.01, 1500))
    assert M.deflated_sharpe(noise, [M.sharpe(noise)]) < 0.95


def test_buy_and_hold_is_equal_weight():
    a = pd.Series([100.0, 110.0, 99.0], index=[date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3)])
    b = pd.Series([50.0, 50.0, 55.0], index=a.index)
    bh = M.buy_and_hold({"A": a, "B": b})
    assert list(bh.round(4)) == [0.05, 0.0]


# -- study end to end --------------------------------------------------------------------------------
def _seed_daily(session_scope, key: str, start: date, end: date, seed: int, drift: float) -> None:
    from tia.catalog import spec_for
    from tia.enums import DataSource
    from tia.providers.base import Bar
    from tia.services.ingestion import upsert_bars
    from tia.services.market_data import live_instrument

    spec = spec_for(key)
    days = cal.trading_days(spec.market, start, end)
    rng = np.random.default_rng(seed)
    c = 1000 * np.exp(np.cumsum(rng.normal(drift, 0.012, len(days))))
    o = np.concatenate([[c[0]], c[:-1]])
    bars = [Bar(cal.session_for(spec.market, d).open_utc, float(o[i]), float(max(o[i], c[i]) * 1.004),
                float(min(o[i], c[i]) * 0.996), float(c[i]), 100000) for i, d in enumerate(days)]
    with session_scope(write=True) as s:
        inst = live_instrument(s, spec, True)
        upsert_bars(s, inst.id, "1d", bars, DataSource.LIVE)


@pytest.fixture()
def research_db(db):
    _seed_daily(db, "NSE:NIFTY", date(2012, 1, 1), date(2024, 6, 30), seed=11, drift=0.0004)
    _seed_daily(db, "NYSE:SPY", date(2012, 1, 1), date(2024, 6, 30), seed=12, drift=0.0003)
    return db


def test_study_end_to_end(research_db, monkeypatch):
    from tia.research import study

    monkeypatch.setattr(study, "PERM_ITERS", 200)
    rep = study.run_study("trend_following", "1d")
    assert rep["instruments"] == 2 and rep["split_date"] == "2019-01-01"
    assert rep["verdict"] in ("APPROVED", "NOT_APPROVED", "INSUFFICIENT")
    assert [g["id"] for g in rep["gates"]] == [g[0] for g in study.GATES]
    assert len(rep["grid"]) == 9 and sum(r["chosen"] for r in rep["grid"]) == 1
    chosen = next(r for r in rep["grid"] if r["chosen"])
    assert chosen["is_sharpe"] == max(r["is_sharpe"] for r in rep["grid"] if r["is_sharpe"] is not None)
    assert rep["oos"]["trades"] == sum(p["oos"]["trades"] for p in rep["per_instrument"])
    assert rep["is"]["trades"] > 0 and rep["oos"]["trades"] > 0
    assert 0 < rep["permutation_p"] <= 1
    # Random walks: the strategy has no real edge to find, so it must not be approved
    assert rep["verdict"] != "APPROVED"
    run_id = study.save(rep)
    assert run_id > 0


def test_study_rejects_wrong_timeframe_and_missing_data(db):
    from tia.research import study

    with pytest.raises(ValueError):
        study.run_study("trend_following", "1h")
    with pytest.raises(ValueError, match="sync real data"):
        study.run_study("trend_following", "1d")


def test_research_api(research_db, monkeypatch):
    from fastapi.testclient import TestClient

    from tia.main import create_app
    from tia.research import study

    monkeypatch.setattr(study, "PERM_ITERS", 100)
    monkeypatch.setattr(study, "RESEARCH", study.ResearchJob())
    with TestClient(create_app(start_feed=False)) as c:
        assert c.post("/api/research", json={"strategy_id": "nope"}).status_code == 404
        assert c.post("/api/research", json={"strategy_id": "trend_following", "timeframe": "5m"}).status_code == 400
        r = c.post("/api/research", json={"strategy_id": "pullback_uptrend", "timeframe": "1d"})
        assert r.status_code == 200 and r.json()["state"] == "RUNNING"
        study.RESEARCH._thread.join(timeout=120)
        st = c.get("/api/research/status").json()
        assert st["state"] == "DONE", st
        runs = c.get("/api/research/runs").json()
        assert len(runs) == 1 and runs[0]["id"] == st["run_id"] and runs[0]["gates_total"] == 6
        full = c.get(f"/api/research/runs/{st['run_id']}").json()
        assert full["report"]["strategy_id"] == "pullback_uptrend" and full["report"]["equity"]["strategy"]
        strategies = {s["id"]: s for s in c.get("/api/strategies").json()}
        assert strategies["pullback_uptrend"]["research"]["verdict"] == st["verdict"]
        assert strategies["trend_breakout"]["research"] is None
        assert c.get("/api/research/runs/999").status_code == 404
        # daily strategies start disabled; the paper engine can run their exit rules, so they can be enabled
        assert strategies["trend_following"]["paper_ready"] is True and strategies["trend_following"]["enabled"] is False
        assert c.patch("/api/strategies/trend_following", json={"enabled": True}).status_code == 200


def test_backtest_rejects_timeframes_the_strategy_does_not_use(research_db):
    from sqlalchemy import select

    from tia.config import load_settings
    from tia.models import Instrument
    from tia.services.backtest import run_backtest

    with research_db(write=True) as s:
        inst = s.scalars(select(Instrument).where(Instrument.symbol == "SPY", Instrument.data_feed == "LIVE")).one()
        with pytest.raises(ValueError, match="runs on"):
            run_backtest(s, "trend_following", inst.id, "5m", load_settings(), store=False)
        r = run_backtest(s, "trend_following", inst.id, "1d", load_settings(), store=False)
        assert r["total_trades"] > 0 and not r["is_tentative"] and "trailing stop" in r["exit_policy"]
        assert all(t["exit_reason"] in ("STOP", "SIGNAL", "END_OF_DATA") for t in r["trades"])


def test_daily_pnl_sums_marks_by_local_date():
    prep = engine.Prepared.__new__(engine.Prepared)
    prep.days = [date(2020, 1, 1) + timedelta(days=i) for i in range(5)]
    t = engine.SimTrade("LONG", 0, 1, 3, 100, 103, 100, 95, None, "STOP", 5, 0.6, 0, 0, 0.6, [(1, 0.2), (2, 0.5), (3, 0.6)])
    s = engine.daily_pnl([t], prep)
    assert list(s.round(6)) == [0.2, 0.3, 0.1]


# -- index trend (pre-registered Idea A) ---------------------------------------------------------------
def test_index_trend_volatility_filter_flags_the_turbulent_stretch():
    from tia.strategies.index_trend import high_vol

    rng = np.random.default_rng(5)
    rets = np.concatenate([rng.normal(0, 0.005, 400), rng.normal(0, 0.03, 40), rng.normal(0, 0.005, 100)])
    c = 100 * np.exp(np.cumsum(rets))
    hv = high_vol(c)
    assert hv[:271].all()  # no year of volatility readings yet: no entries
    assert hv[420:440].all()  # the turbulent stretch is in the top 20% of its year
    assert not hv[300:400].all() and hv[300:400].mean() < 0.4


def test_index_trend_needs_the_six_month_momentum_and_the_filter_only_removes_entries():
    from tia.strategies.registry import get_strategy

    strat = get_strategy("index_trend")
    frame = _daily_frame()
    on, off = strat.signals(frame, strat.params()), strat.signals(frame, strat.params({"vol_filter": False}))
    assert not (on.long & ~off.long).any() and off.long.sum() > on.long.sum() > 0
    c = frame["close"].to_numpy(float)
    assert (c[126:][off.long[126:]] > c[:-126][off.long[126:]]).all()
    assert len(strat.grid()) == 8


def test_index_trend_is_researched_and_run_only_on_its_index_universe(research_db, monkeypatch):
    from tia.catalog import spec_for
    from tia.config import load_settings
    from tia.models import Instrument
    from tia.models import Strategy as StrategyRow
    from tia.research import study
    from tia.services.market_data import live_instrument
    from tia.services.pipeline import Analysis
    from tia.services.signals import run_strategies
    from tia.strategies.registry import get_strategy, sync_strategies

    _seed_daily(research_db, "NASDAQ:AAPL", date(2012, 1, 1), date(2024, 6, 30), seed=13, drift=0.0004)
    monkeypatch.setattr(study, "PERM_ITERS", 50)
    rep = study.run_study("index_trend", "1d")
    assert rep["instruments"] == 2 and {p["instrument"] for p in rep["per_instrument"]} == {"NSE:NIFTY", "NYSE:SPY"}
    assert len(rep["grid"]) == 8
    assert study.save(rep) > 0  # a new strategy's row is written before the run that references it

    strat = get_strategy("index_trend")
    frame = _daily_frame()
    k = int(np.flatnonzero(strat.signals(frame, strat.params()).long)[-1])
    analysis = Analysis(frame.iloc[: k + 1].reset_index(drop=True), pd.DataFrame(columns=["pos"]))
    with research_db(write=True) as s:
        sync_strategies(s)
        s.get(StrategyRow, "index_trend").enabled = True
        made = {}
        for key in ("NYSE:SPY", "NASDAQ:AAPL"):
            inst: Instrument = live_instrument(s, spec_for(key), True)
            made[key] = [x for x in run_strategies(s, inst, analysis, "1d", load_settings()) if x.strategy_id == "index_trend"]
    assert len(made["NYSE:SPY"]) == 1 and made["NASDAQ:AAPL"] == []


# -- trend following as a companion to buy & hold (pre-registered Idea B) ---------------------------
def _fake_trade(entry_pos, marks, entry=100.0, risk=5.0):
    return engine.SimTrade("LONG", entry_pos - 1, entry_pos, marks[-1][0], entry, entry, entry, entry - risk, None,
                           "STOP", risk, 0.0, 0.0, 0.0, marks[-1][1], marks)


class _FakePrep:
    def __init__(self, days):
        self.days = days


def test_strategy_sleeve_caps_total_exposure():
    from tia.research.portfolio import strategy_sleeve

    days = [date(2024, 1, d) for d in range(1, 6)]
    # each position: 1% risk x 100 / 2 = 50% exposure; three open on day 2 -> 150%, scaled by 1/1.5
    trades = {k: [_fake_trade(1, [(1, 1.0), (2, 2.0)], risk=2.0)] for k in ("A", "B", "C")}
    trades["A"].append(_fake_trade(3, [(3, -1.0)], risk=2.0))
    sl = strategy_sleeve(trades, {k: _FakePrep(days) for k in trades})
    assert sl.exposure[days[1]] == pytest.approx(1.5) and sl.exposure[days[3]] == pytest.approx(0.5)
    assert sl.ret[days[1]] == pytest.approx(3 * 0.01 / 1.5) and sl.ret[days[2]] == pytest.approx(3 * 0.01 / 1.5)
    assert sl.ret[days[3]] == pytest.approx(-0.01)


def test_blend_rebalances_monthly_and_weights_drift_in_between():
    from tia.research.portfolio import blend

    idx = [date(2024, 1, 30), date(2024, 1, 31), date(2024, 2, 1)]
    hold = pd.Series([0.10, 0.10, 0.10], index=idx)
    strat = pd.Series([0.0, 0.0, 0.0], index=idx)
    mix = blend(hold, strat, 0.5)
    assert mix.iloc[0] == pytest.approx(0.05)
    assert mix.iloc[1] == pytest.approx(0.055 / 1.05 * 1.0)  # hold has drifted to 0.55 of 1.05
    assert mix.iloc[2] == pytest.approx(0.05)  # back to 50/50 on the month's first day
    assert np.allclose(blend(hold, strat, 1.0), hold)


def test_paired_block_bootstrap_share():
    from tia.research.portfolio import block_bootstrap_share

    rng = np.random.default_rng(1)
    b = rng.normal(0.0003, 0.01, 1500)
    assert block_bootstrap_share(b, b, draws=200) == 0.0  # strictly better is required
    assert block_bootstrap_share(b + 0.002, b, draws=200) == 1.0
    assert block_bootstrap_share(b[:30], b[:30]) is None


def test_portfolio_test_end_to_end(research_db):
    from tia.research import portfolio

    rep = portfolio.run(keys=("NSE:NIFTY", "NYSE:SPY"))
    assert rep["verdict"] in ("PASSED", "FAILED") and [g["id"] for g in rep["gates"]] == [g[0] for g in portfolio.GATES]
    assert rep["instruments"] == ["NSE:NIFTY", "NYSE:SPY"] and rep["split_date"] == "2019-01-01"
    assert rep["trades"]["in_sample"] > 0 and rep["trades"]["out_of_sample"] > 0
    assert 0.0 <= rep["gates"][2]["value"] <= 1.0
    assert set(rep["by_market"]) == {"IN", "US"} and len(rep["other_mixes"]) == 2
    assert rep["exposure_oos"]["max"] > 0
    with pytest.raises(ValueError, match="no real daily data"):
        portfolio.run(keys=("NSE:NIFTY", "NASDAQ:TSLA"))
