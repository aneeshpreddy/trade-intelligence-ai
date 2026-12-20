"""Live mode: exit policies in the paper engine, and the real-data poll loop against an offline fake Yahoo."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from tests.test_yahoo import FakeYahoo, _days, _provider
from tia import market_calendar as cal
from tia.strategies.base import ExitPolicy

D = date(2026, 12, 18)  # a Friday NSE session: 03:45-10:00 UTC


def utc(h: int, m: int, d: date = D) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=UTC)


# -- paper engine: exit policies ---------------------------------------------------------------------
def _daily_trade(db, policy: ExitPolicy, strategy_id: str = "trend_following", params=None):
    """A LIVE SPY daily signal from the close of 2026-12-16, paper-ordered; returns (inst_id, signal_id)."""
    from tia.catalog import spec_for
    from tia.config import load_settings
    from tia.models import Signal
    from tia.services import paper
    from tia.services.market_data import live_instrument
    from tia.strategies.registry import sync_strategies

    day = cal.session_for("US", date(2026, 12, 16))
    with db(write=True) as s:
        sync_strategies(s)
        inst = live_instrument(s, spec_for("NYSE:SPY"), True)
        sig = Signal(
            instrument_id=inst.id, strategy_id=strategy_id, strategy_version=1, timeframe="1d", ts=day.open_utc,
            direction="LONG", entry_price=100, stop_loss=95, target_price=None, suggested_qty=10, risk_amount=50,
            score=60, score_breakdown={}, explanation="test", status="ACTIVE", valid_until=day.open_utc + timedelta(days=3),
            source="LIVE", exit_policy=policy.to_dict(), params=params,
        )
        s.add(sig)
        s.flush()
        paper.place_order_from_signal(s, sig, load_settings())
        return inst.id, sig.id


def _bar(ts, o, h, lo, c):
    return {"ts": ts, "open": o, "high": h, "low": lo, "close": c}


def _frame(ts, closes, atr):
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({"ts": pd.to_datetime([ts] * len(closes), utc=True), "close": closes, "atr14": atr})


def _trade(s, inst_id):
    from tia.models import PaperTrade

    return s.scalars(select(PaperTrade).where(PaperTrade.instrument_id == inst_id)).one()


def test_daily_trade_trails_its_stop_and_is_held_overnight(db):
    from tia.config import load_settings
    from tia.models import Instrument, TradeEvent
    from tia.services import paper

    settings = load_settings()
    inst_id, _ = _daily_trade(db, ExitPolicy(use_target=False, trail_atr=2.0))
    d2 = cal.session_for("US", date(2026, 12, 17))
    last_bar = d2.close_utc - timedelta(minutes=5)
    with db(write=True) as s:
        inst = s.get(Instrument, inst_id)
        paper.process_bar(s, inst, _bar(d2.open_utc, 100, 101, 99, 100.5), settings)  # fills at the open
        t = _trade(s, inst_id)
        assert t.status == "OPEN" and t.timeframe == "1d" and t.target is None and float(t.initial_stop) == 95
        paper.process_bar(s, inst, _bar(last_bar, 104, 110, 103, 109), settings)  # session end: no square-off
        assert _trade(s, inst_id).status == "OPEN"
        paper.on_bar_close(s, inst, "1d", _frame(d2.open_utc, [109.0], 2.0), d2.open_utc)
        t = _trade(s, inst_id)
        assert float(t.stop_loss) == pytest.approx(105) and t.bars_held == 1
        paper.on_bar_close(s, inst, "5m", _frame(last_bar, [90.0], 2.0), last_bar)  # other timeframes: ignored
        assert float(_trade(s, inst_id).stop_loss) == pytest.approx(105)
        d3 = cal.session_for("US", date(2026, 12, 18))
        paper.process_bar(s, inst, _bar(d3.open_utc, 107, 108, 104, 104.5), settings)
        t = _trade(s, inst_id)
        assert t.status == "CLOSED" and t.exit_reason == "STOP"
        assert float(t.exit_price) == pytest.approx(105 * (1 - settings.fees.slippage_bps / 10_000))
        events = [e.event_type for e in s.scalars(select(TradeEvent).where(TradeEvent.trade_id == t.id))]
        assert "STOP_MOVED" in events and "EXIT_STOP" in events


def test_holding_time_exit_fills_at_the_next_open(db):
    from tia.config import load_settings
    from tia.models import Instrument
    from tia.services import paper

    settings = load_settings()
    inst_id, _ = _daily_trade(db, ExitPolicy(use_target=False, max_bars=1), strategy_id="pullback_uptrend")
    d2 = cal.session_for("US", date(2026, 12, 17))
    d3 = cal.session_for("US", date(2026, 12, 18))
    with db(write=True) as s:
        inst = s.get(Instrument, inst_id)
        paper.process_bar(s, inst, _bar(d2.open_utc, 100, 101, 99, 100.5), settings)
        paper.on_bar_close(s, inst, "1d", _frame(d2.open_utc, [101.0], 2.0), d2.open_utc)
        assert _trade(s, inst_id).pending_exit == "TIME"
        paper.process_bar(s, inst, _bar(d3.open_utc, 102, 103, 101, 102.5), settings)
        t = _trade(s, inst_id)
        assert t.status == "CLOSED" and t.exit_reason == "TIME"
        assert float(t.exit_price) == pytest.approx(102 * (1 - settings.fees.slippage_bps / 10_000))


def test_exit_condition_uses_the_strategy_rule(db):
    from tia.config import load_settings
    from tia.models import Instrument
    from tia.services import paper

    settings = load_settings()
    params = {"breakout_n": 50, "trend_n": 20, "trail_atr": 3.0}
    inst_id, _ = _daily_trade(db, ExitPolicy(use_target=False, trail_atr=3.0, exit_on_signal=True), params=params)
    d2 = cal.session_for("US", date(2026, 12, 17))
    with db(write=True) as s:
        inst = s.get(Instrument, inst_id)
        paper.process_bar(s, inst, _bar(d2.open_utc, 100, 101, 99, 100.5), settings)
        above = [100.0] * 30  # flat: close not below its 20-day average
        paper.on_bar_close(s, inst, "1d", _frame(d2.open_utc, above, 1.0), d2.open_utc)
        assert _trade(s, inst_id).pending_exit is None
        below = [100.0] * 29 + [98.0]  # the close falls below the 20-day average (the signal's own trend_n)
        paper.on_bar_close(s, inst, "1d", _frame(d2.open_utc, below, 1.0), d2.open_utc)
        assert _trade(s, inst_id).pending_exit == "SIGNAL"


# -- live poll loop ----------------------------------------------------------------------------------
@pytest.fixture()
def live_env(db, monkeypatch):
    from tia import config
    from tia.services import signals
    from tia.services.live import LiveFeed

    s = config.load_settings()
    s.watchlist, s.data_mode = ["NSE:NIFTY"], "LIVE"
    s.live.catchup_max_bars = 10
    config.save_settings(s)
    calls: list[tuple[str, str | None]] = []
    real = signals.run_strategies

    def spy(session, inst, analysis, timeframe, settings, late_reason=None):
        calls.append((timeframe, late_reason))
        return real(session, inst, analysis, timeframe, settings, late_reason=late_reason)

    monkeypatch.setattr(signals, "run_strategies", spy)
    fake = FakeYahoo(_days(40))
    feed = LiveFeed(provider_factory=lambda: _provider(fake))
    return feed, fake, calls


def _progress(db, feed):
    from tia.models import Instrument
    from tia.services.common import get_state
    from tia.services.live import progress_key

    with db() as s:
        inst = s.scalars(select(Instrument).where(Instrument.data_feed == "LIVE")).one()
        return datetime.fromisoformat(get_state(s, progress_key(inst.id)))


def test_live_poll_processes_new_bars_and_reports_freshness(db, live_env):
    feed, fake, calls = live_env
    fake.cut = utc(5, 0)
    feed.bootstrap(now=utc(5, 0))
    assert _progress(db, feed) == utc(4, 55)

    fake.cut = utc(5, 15)
    st = feed.poll(now=utc(5, 15))
    assert st.bars_processed == 3 and _progress(db, feed) == utc(5, 10)
    assert [c for c in calls if c[0] == "5m"] == [("5m", None)] * 3
    f = st.markets["IN"]
    assert f.session_open and f.missing_bars == 0 and not f.stale

    st = feed.poll(now=utc(5, 16))  # nothing new has completed: no fetch
    assert st.bars_processed == 0 and len(fake.calls) == 4  # 3 bootstrap timeframes + 1 poll

    # Yahoo lags: at 05:40 only the 05:15 bar exists
    calls.clear()
    st = feed.poll(now=utc(5, 40))
    assert st.bars_processed == 1 and st.markets["IN"].stale and st.markets["IN"].missing_bars == 4
    assert calls[0][1] is not None and "arrived 20 minutes" in calls[0][1]  # its signals would be missed


def test_live_poll_catches_up_in_bulk_then_runs_the_daily_step(db, live_env):
    from tia.models import Alert, Instrument
    from tia.services.bar_pipeline import daily_key
    from tia.services.common import get_state

    feed, fake, calls = live_env
    fake.cut = utc(5, 0)
    feed.bootstrap(now=utc(5, 0))

    fake.cut = utc(7, 0)  # 24 bars at once (more than catchup_max_bars): stored without signals
    st = feed.poll(now=utc(7, 1))
    assert st.bars_processed == 24 and _progress(db, feed) == utc(6, 55) and not calls
    with db() as s:
        assert any(a.title.startswith("Caught up NIFTY") for a in s.scalars(select(Alert)))

    fake.cut = utc(10, 30)  # after the close: the rest of the session, then the daily bar
    feed.poll(now=utc(10, 30))
    assert _progress(db, feed) == utc(9, 55)
    assert ("1d", None) in calls
    with db() as s:
        inst = s.scalars(select(Instrument).where(Instrument.data_feed == "LIVE")).one()
        assert get_state(s, daily_key(inst.id)) == cal.session_for("IN", D).open_utc.isoformat()
    calls.clear()
    feed.poll(now=utc(10, 45))  # once per session
    assert not calls


def test_feed_engine_switches_to_live_mode(db, live_env, monkeypatch):
    from tia.services.feed import FeedEngine

    feed, fake, _ = live_env
    engine = FeedEngine(live=feed)
    engine.bootstrap()
    assert engine.status.mode == "LIVE" and engine.live.ready
    engine.tick(force=True)
    assert engine.status.live is not None and "IN" in engine.status.live["markets"]
    assert engine.status.state in ("RUNNING", "STALE")


# -- real US option chains ---------------------------------------------------------------------------
class FakeChainTicker:
    """Shaped like yfinance.Ticker for options: `.options` and `.option_chain(expiry)`."""

    def __init__(self, spot: float = 500.0) -> None:
        self.spot = spot
        self.options = ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-30", "2027-01-15", "2027-03-19")
        self.requested: list[str] = []

    def option_chain(self, expiry: str):
        from types import SimpleNamespace

        self.requested.append(expiry)
        strikes = np.arange(300.0, 705.0, 5.0)
        def frame(call: bool) -> pd.DataFrame:
            intrinsic = np.maximum(strikes - self.spot, 0) if not call else np.maximum(self.spot - strikes, 0)
            mid = intrinsic + 4.0
            return pd.DataFrame({"strike": strikes, "lastPrice": mid, "bid": mid - 0.1, "ask": mid + 0.1,
                                 "volume": np.full(len(strikes), 10.0), "openInterest": np.full(len(strikes), 100.0),
                                 "impliedVolatility": np.full(len(strikes), 0.2)})
        return SimpleNamespace(calls=frame(True), puts=frame(False), underlying={"regularMarketPrice": self.spot})


def test_fetch_us_chain_selects_expiries_and_strikes():
    from tia.providers.yahoo_options import fetch_us_chain

    tk = FakeChainTicker()
    spot, quotes = fetch_us_chain("SPY", date(2026, 12, 20), lambda _: tk)
    # the two nearest, the first >= 7 days out (Dec 30), the first >= 28 days out (Mar 19)
    assert tk.requested == ["2026-12-21", "2026-12-22", "2026-12-30", "2027-03-19"]
    assert spot == 500.0 and {q.option_type for q in quotes} == {"CE", "PE"}
    assert min(q.strike for q in quotes) == 425.0 and max(q.strike for q in quotes) == 575.0  # ±15%
    assert quotes[0].price == pytest.approx((quotes[0].bid + quotes[0].ask) / 2)


def test_real_chain_snapshot_and_spread_idea(db):
    from tia.catalog import spec_for
    from tia.config import load_settings
    from tia.providers.yahoo_options import fetch_us_chain
    from tia.services.market_data import live_instrument
    from tia.services.options_service import latest_chain, prune_keep_daily, snapshot_real_chain, spread_idea

    now = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    spot, quotes = fetch_us_chain("SPY", now.date(), lambda _: FakeChainTicker())
    with db(write=True) as s:
        inst = live_instrument(s, spec_for("NYSE:SPY"), True)
        n = snapshot_real_chain(s, inst, now, spot, quotes, load_settings())
        assert n == len(quotes)
        chain = latest_chain(s, inst.id)
        assert chain["simulated"] is False and chain["spot"] == 500.0
        atm = next(r for r in chain["rows"] if r["strike"] == 500.0)
        assert 0.45 < atm["CE"]["delta"] < 0.6 and -0.55 < atm["PE"]["delta"] < -0.4
        idea = spread_idea(s, inst, "LONG", 520.0, now)
        assert idea is not None and idea["simulated"] is False and "Yahoo prices" in idea["summary"]
        # a second snapshot later the same day; after 3 days only the day's last one is kept
        later = now + timedelta(minutes=15)
        snapshot_real_chain(s, inst, later, spot, quotes, load_settings())
        prune_keep_daily(s, inst.id, now + timedelta(days=5), "US")
        from tia.models import OptionSnapshot

        stamps = {t.replace(tzinfo=UTC) if t.tzinfo is None else t for t in s.scalars(select(OptionSnapshot.ts).distinct())}
        assert stamps == {later}


# -- simulated and real paper results are kept apart ---------------------------------------------------
def test_real_paper_results_are_kept_apart_from_simulated(db):
    from fastapi.testclient import TestClient

    from tia.config import load_settings
    from tia.main import create_app
    from tia.models import Instrument, StrategyPerformance
    from tia.services import paper
    from tia.services.performance import refresh_paper_performance

    settings = load_settings()
    inst_id, _ = _daily_trade(db, ExitPolicy(use_target=False, max_bars=1), strategy_id="pullback_uptrend")
    d2 = cal.session_for("US", date(2026, 12, 17))
    d3 = cal.session_for("US", date(2026, 12, 18))
    with db(write=True) as s:
        inst = s.get(Instrument, inst_id)
        paper.process_bar(s, inst, _bar(d2.open_utc, 100, 101, 99, 100.5), settings)
        paper.on_bar_close(s, inst, "1d", _frame(d2.open_utc, [101.0], 2.0), d2.open_utc)
        paper.process_bar(s, inst, _bar(d3.open_utc, 102, 103, 101, 102.5), settings)
        assert _trade(s, inst_id).status == "CLOSED"
        # A later simulated refresh must not wipe the real-data row
        refresh_paper_performance(s, "pullback_uptrend", "USD", settings, real=False)
    with db() as s:
        rows = s.scalars(select(StrategyPerformance).where(StrategyPerformance.strategy_id == "pullback_uptrend")).all()
        assert [(r.is_tentative, r.data_source, r.total_trades) for r in rows] == [(False, "LIVE", 1)]

    with TestClient(create_app(start_feed=False)) as c:
        cards = {(p["data"], p["currency"]): p for p in c.get("/api/performance").json()["paper"]}
        assert cards[("REAL", "USD")]["closed_trades"] == 1
        assert cards[("SIMULATED", "USD")]["closed_trades"] == 0
        assert len(c.get("/api/trades?data=real").json()) == 1
        assert c.get("/api/trades?data=simulated").json() == []
        assert len(c.get("/api/signals?data=real").json()) == 1
        assert c.get("/api/signals?data=bogus").status_code == 400


def test_real_data_signals_are_flagged_unproven_sized_by_vehicle_and_missed_when_late(db, monkeypatch):
    from tia.catalog import spec_for
    from tia.config import load_settings
    from tia.models import Alert, ResearchRun
    from tia.models import Strategy as StrategyRow
    from tia.services import signals
    from tia.services.common import instrument_info
    from tia.services.market_data import live_instrument
    from tia.strategies.base import SignalCandidate, StrategyContext
    from tia.strategies.registry import sync_strategies

    monkeypatch.setattr(signals, "score_candidate", lambda ctx, cand, style: (80.0, {}))
    monkeypatch.setattr(signals, "spread_idea", lambda *a, **k: None)
    settings = load_settings()
    params = {"breakout_n": 50, "trend_n": 20, "trail_atr": 3.0}
    policy = ExitPolicy(use_target=False, trail_atr=3.0, exit_on_signal=True)
    day = cal.session_for("IN", date(2026, 12, 17))
    ts = day.close_utc - timedelta(minutes=5)

    def make(s, inst, late=None, entry=1500.0):
        row = s.get(StrategyRow, "trend_following")
        info = instrument_info(inst)
        ctx = StrategyContext(frame=pd.DataFrame(), patterns_by_pos={}, instrument=info, timeframe="1d", params=params)
        cand = SignalCandidate("LONG", entry, entry * 0.96, None, reasons=["test"])
        return signals.create_signal(s, inst, info, "1d", ts, row, "Trend Following", "swing", ctx, cand, settings,
                                     exit_policy=policy, late_reason=late)

    with db(write=True) as s:
        sync_strategies(s)
        inst = live_instrument(s, spec_for("NSE:RELIANCE"), True)
        sig = make(s, inst)
        assert sig.status == "ACTIVE" and sig.proven is False and sig.target_price is None
        assert "Unproven" in sig.explanation and "Exit rules:" in sig.explanation
        assert sig.vehicle in {v["vehicle"] for v in sig.vehicles if v["ok"]}
        alert = s.scalars(select(Alert).where(Alert.ref_id == sig.id)).one()
        assert alert.notify is False and "(unproven)" in alert.title and "trailing exit" in alert.body
        sig.status = "EXPIRED"  # make room for the next one

        s.add(ResearchRun(strategy_id="trend_following", strategy_version=1, timeframe="1d", verdict="APPROVED",
                          params=params, summary={}, report={}))
        s.flush()
        sig2 = make(s, inst)
        assert sig2.proven is True and "Unproven" not in sig2.explanation
        alert2 = s.scalars(select(Alert).where(Alert.ref_id == sig2.id)).one()
        assert alert2.notify is True and "(unproven)" not in alert2.title
        sig2.status = "EXPIRED"

        n_alerts = len(s.scalars(select(Alert)).all())
        late = make(s, inst, late="the bar arrived 20 minutes after it ended")
        assert late.status == "EXPIRED" and late.status_reason.startswith("missed: the bar arrived")
        assert len(s.scalars(select(Alert)).all()) == n_alerts  # no alert for a missed signal


def test_simulated_losses_do_not_block_real_data_signals(db):
    from tia.catalog import spec_for
    from tia.config import load_settings
    from tia.models import Instrument, PaperTrade
    from tia.services.ingestion import ensure_instruments
    from tia.services.market_data import live_instrument
    from tia.services.signals import portfolio_check

    settings = load_settings()
    day = cal.session_for("US", date(2026, 12, 17))
    now = day.open_utc + timedelta(hours=3)
    with db(write=True) as s:
        ensure_instruments(s, settings)
        sim = s.scalars(select(Instrument).where(Instrument.symbol == "SPY", Instrument.data_feed == "SIMULATED")).one()
        real = live_instrument(s, spec_for("NYSE:SPY"), True)
        loss = -settings.risk.equity_usd * settings.risk.daily_loss_limit_pct / 100 - 1
        for exit_time in (now - timedelta(hours=1), now + timedelta(days=5)):  # one today, one on a clock ahead of real time
            s.add(PaperTrade(instrument_id=sim.id, direction="LONG", status="CLOSED", entry_time=exit_time - timedelta(hours=1),
                             exit_time=exit_time, entry_price=100, exit_price=90, quantity=10, stop_loss=95, net_pnl=loss,
                             currency="USD", source="SIMULATED"))
        s.flush()
        assert "daily loss limit" in (portfolio_check(s, sim, settings, now) or "")
        assert portfolio_check(s, real, settings, now) is None
        s.add(PaperTrade(instrument_id=real.id, direction="LONG", status="CLOSED", entry_time=now - timedelta(hours=2),
                         exit_time=now - timedelta(hours=1), entry_price=100, exit_price=90, quantity=10, stop_loss=95,
                         net_pnl=loss, currency="USD", source="LIVE"))
        s.flush()
        assert "daily loss limit" in (portfolio_check(s, real, settings, now) or "")
