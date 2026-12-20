"""Yahoo provider and real-data sync, tested offline with a fake downloader shaped like yfinance's output."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import func, select

from tia import market_calendar as cal
from tia.catalog import spec_for
from tia.providers.base import RateLimiter
from tia.providers.yahoo import YahooProvider, bar_end, normalize, yahoo_ticker

IST = cal.SESSIONS["IN"][0]


class FakeYahoo:
    """Serves a deterministic NSE universe. `cut` hides rows that start after it, like Yahoo before they exist;
    the current daily bar and the forming intraday bar are returned, as Yahoo does during a session."""

    def __init__(self, days: list[date], intraday_volume: bool = False, gaps: dict[date, int] | None = None) -> None:
        self.days = days
        self.gaps = gaps or {}  # day -> number of intraday bars Yahoo "loses" after the first hour
        self.cut: datetime = datetime(2100, 1, 1, tzinfo=UTC)
        self.calls: list[dict] = []
        self.intraday_volume = intraday_volume

    def _frame(self, interval: str) -> pd.DataFrame:
        rng = np.random.default_rng(7)
        rows, idx = [], []
        price = 25000.0
        for d in self.days:
            if interval == "1d":
                stamps = [pd.Timestamp(d)]  # naive midnight, like yfinance daily data
            else:
                step = {"5m": 5, "1h": 60}[interval]
                n = {"5m": 75, "1h": 7}[interval]
                start = pd.Timestamp(datetime.combine(d, cal.SESSIONS["IN"][1]), tz=IST)
                stamps = [start + pd.Timedelta(minutes=step * i) for i in range(n)]
                lost = self.gaps.get(d, 0) if interval == "5m" else 0
                stamps = stamps[:12] + stamps[12 + lost:]
            for t in stamps:
                o = price
                c = o * (1 + rng.normal(0, 0.002))
                h, lo = max(o, c) * 1.001, min(o, c) * 0.999
                vol = 0 if interval != "1d" and not self.intraday_volume else 1000
                rows.append((c, c, h, lo, o, vol))
                idx.append(t)
                price = c
        df = pd.DataFrame(rows, columns=["Adj Close", "Close", "High", "Low", "Open", "Volume"])
        df.index = pd.DatetimeIndex(idx, name="Date" if interval == "1d" else "Datetime")
        return df

    def __call__(self, ticker: str, **kw) -> pd.DataFrame:
        self.calls.append({"ticker": ticker, **kw})
        df = self._frame(kw["interval"])
        local = df.index if df.index.tz is not None else df.index.tz_localize(IST)
        keep = local.tz_convert(UTC) <= self.cut
        if kw.get("start") is not None:
            keep &= local.date >= kw["start"]
        return df[keep]


def _provider(fake: FakeYahoo) -> YahooProvider:
    p = YahooProvider(downloader=fake, grace_s=0)
    p.limiter = RateLimiter(0)
    return p


def _days(n: int, skip: set[date] | None = None) -> list[date]:
    days = cal.trading_days("IN", date(2026, 10, 1), date(2026, 12, 18))[-n:]
    return [d for d in days if d not in (skip or set())]


def test_ticker_mapping():
    assert yahoo_ticker("NIFTY", "NSE") == "^NSEI"
    assert yahoo_ticker("BANKNIFTY", "NSE") == "^NSEBANK"
    assert yahoo_ticker("RELIANCE", "NSE") == "RELIANCE.NS"
    assert yahoo_ticker("AAPL", "NASDAQ") == "AAPL"


def test_normalize_intraday_drops_outside_session_invalid_and_forming_bars():
    d = date(2026, 12, 18)
    times = ["09:10", "09:15", "09:20", "09:25", "09:30", "18:00"]
    idx = pd.DatetimeIndex([pd.Timestamp(f"{d} {t}", tz=IST) for t in times])
    raw = pd.DataFrame({
        "Open":  [100, 100, 101, np.nan, 103, 104],
        "High":  [101, 101, 101.5, 103, 104, 105],
        "Low":   [99, 99.5, 100.5, 101, 102, 103],
        "Close": [100, 100.5, 102, 102, 103.5, 104],  # 09:20 close 102 > high 101.5 -> repaired
        "Volume": [5, 10, 20, 30, 40, 50],
    }, index=idx)
    now = pd.Timestamp(f"{d} 09:34", tz=IST).tz_convert(UTC).to_pydatetime()  # 09:30 bar still forming
    out, st = normalize(raw, "IN", "5m", now=now, grace_s=0)
    assert [t.tz_convert(IST).strftime("%H:%M") for t in out["ts"]] == ["09:15", "09:20"]
    assert st.dropped_outside_session == 2 and st.dropped_invalid == 1 and st.dropped_incomplete == 1
    assert st.repaired_high_low == 1 and out["high"].iloc[1] == 102
    assert str(out["ts"].dt.tz) == "UTC" and out["volume"].dtype == "int64"


def test_normalize_daily_stamps_session_open_and_flags_unscheduled_days():
    idx = pd.DatetimeIndex([pd.Timestamp("2026-12-17"), pd.Timestamp("2026-12-18"), pd.Timestamp("2026-12-20")], name="Date")
    raw = pd.DataFrame({"Open": [1, 2, 3], "High": [1, 2, 3], "Low": [1, 2, 3], "Close": [1, 2, 3], "Volume": [0, 0, 0]}, index=idx)
    out, st = normalize(raw, "IN", "1d")
    assert out["ts"].iloc[0].to_pydatetime() == cal.session_for("IN", date(2026, 12, 17)).open_utc
    assert st.unscheduled_days == ["2026-12-20"]  # a Sunday, e.g. a special session


def test_bar_end_of_last_hourly_bar_is_session_close():
    t = pd.Timestamp("2026-12-18 15:15", tz=IST).tz_convert(UTC).to_pydatetime()
    assert bar_end("IN", t, "1h") == cal.session_for("IN", date(2026, 12, 18)).close_utc


def test_sync_is_incremental_idempotent_and_never_stores_forming_bars(db):
    from tia.models import Instrument, MarketPrice, TechnicalIndicator
    from tia.services.market_data import live_instrument, sync_instrument

    days = _days(21)
    fake = FakeYahoo(days)
    prov = _provider(fake)
    with db(write=True) as s:
        iid = live_instrument(s, spec_for("NSE:NIFTY"), True).id

    day20_close = cal.session_for("IN", days[19]).close_utc
    now1 = day20_close + timedelta(hours=1)
    fake.cut = now1
    r1 = sync_instrument(prov, iid, now=now1)
    assert {tf: v["new"] for tf, v in r1["timeframes"].items()} == {"1d": 20, "1h": 140, "5m": 1500}
    assert [c.get("period") for c in fake.calls] == ["max", "730d", "60d"]

    fake.calls.clear()
    r2 = sync_instrument(prov, iid, now=now1)
    assert all(v["new"] == 0 for v in r2["timeframes"].values())
    assert all("start" in c and "period" not in c for c in fake.calls)

    open21 = cal.session_for("IN", days[20]).open_utc
    now2 = open21 + timedelta(minutes=62)  # 12 five-minute bars and 1 hourly bar have completed
    fake.cut = now2
    r3 = sync_instrument(prov, iid, now=now2)
    assert {tf: v["new"] for tf, v in r3["timeframes"].items()} == {"1d": 0, "1h": 1, "5m": 12}

    with db() as s:
        inst = s.get(Instrument, iid)
        assert inst.data_feed == "LIVE" and inst.has_intraday_volume is False
        n = lambda model, tf: s.scalar(select(func.count()).select_from(model).where(model.instrument_id == iid, model.timeframe == tf))  # noqa: E731
        assert n(MarketPrice, "15m") == 20 * 25 + 4
        assert n(TechnicalIndicator, "1d") == 20 and n(TechnicalIndicator, "5m") == 1512


def test_quality_report_flags_missing_sessions(db):
    import json

    from tia.config import data_dir
    from tia.models import Instrument
    from tia.services.market_data import data_quality, learn_closures, live_instrument, sync_instrument

    all_days = _days(15)
    holiday = all_days[7]  # e.g. a lunar holiday the built-in calendar does not know
    fake = FakeYahoo([d for d in all_days if d != holiday], intraday_volume=True)
    with db(write=True) as s:
        iid = live_instrument(s, spec_for("NSE:NIFTY"), True).id
    now = cal.session_for("IN", all_days[-1]).close_utc + timedelta(hours=1)
    sync_instrument(_provider(fake), iid, timeframes=("1d", "5m"), now=now)
    with db() as s:
        inst = s.get(Instrument, iid)
        q = data_quality(s, inst, "1d", now)
        assert q["missing_sessions"] == 1 and q["missing_recent"] == [holiday.isoformat()]
        assert q["status"] == "CHECK" and q["issues"][0]["level"] == "warn" and holiday.isoformat() in q["issues"][0]["text"]
        q5 = data_quality(s, inst, "5m", now)
        assert q5["bars"] == 14 * 75 and q5["short_sessions"] == 0 and q5["zero_volume_share"] == 0
        assert q5["last_bar_age_min"] == pytest.approx(60.0)
        assert inst.has_intraday_volume is True

        # The sync learns the closure; afterwards the calendar knows it and the report is clean
        learned = learn_closures(s)
        assert learned["IN"] == [holiday.isoformat()]
        assert json.loads((data_dir() / cal.OBSERVED_FILE).read_text())["IN"] == [holiday.isoformat()]
        assert cal.session_for("IN", holiday) is None
        assert data_quality(s, inst, "1d", now)["status"] == "OK"
        assert data_quality(s, inst, "5m", now)["status"] == "OK"


def test_closure_learning_uses_the_majority_of_instruments(db):
    from tia.services.market_data import learn_closures, live_instrument, sync_instrument

    days = _days(12)
    gap = days[5]
    now = cal.session_for("IN", days[-1]).close_utc + timedelta(hours=1)
    with db(write=True) as s:
        ids = [live_instrument(s, spec_for(k), True).id for k in ("NSE:NIFTY", "NSE:BANKNIFTY", "NSE:RELIANCE")]
    # Only RELIANCE lacks the day: a data gap, not a holiday
    for iid, ds in zip(ids, (days, days, [d for d in days if d != gap]), strict=True):
        sync_instrument(_provider(FakeYahoo(ds)), iid, timeframes=("1d",), now=now)
    with db() as s:
        assert learn_closures(s)["IN"] == []
        assert learn_closures(s)["US"] == []  # no US data: nothing learned, nothing lost


def test_backtest_on_real_data_is_not_tentative(db):
    from tia.config import load_settings
    from tia.services.backtest import run_backtest
    from tia.services.market_data import live_instrument, sync_instrument
    from tia.strategies.registry import sync_strategies

    fake = FakeYahoo(_days(20))
    with db(write=True) as s:
        sync_strategies(s)
        iid = live_instrument(s, spec_for("NSE:NIFTY"), True).id
    sync_instrument(_provider(fake), iid, timeframes=("1d", "5m"), now=datetime(2026, 12, 19, tzinfo=UTC))
    with db(write=True) as s:
        r = run_backtest(s, "trend_breakout", iid, "5m", load_settings())
    assert r["data_source"] == "LIVE" and r["is_tentative"] is False


def test_api_sync_and_quality(data_dir, monkeypatch):
    from fastapi.testclient import TestClient

    from tia.main import create_app
    from tia.services import market_data

    fake = FakeYahoo(_days(10))
    monkeypatch.setattr(market_data, "SYNC", market_data.SyncJob(provider_factory=lambda: _provider(fake)))
    with TestClient(create_app(start_feed=False)) as c:
        assert c.post("/api/data/sync", json={"timeframes": ["4h"]}).status_code == 400
        assert c.post("/api/data/sync", json={"keys": ["NSE:NOPE"]}).status_code == 400
        st = c.post("/api/data/sync", json={"keys": ["NSE:NIFTY"]}).json()
        assert st["state"] in ("RUNNING", "DONE")
        market_data.SYNC._thread.join(timeout=60)
        st = c.get("/api/data/sync").json()
        assert st["state"] == "DONE" and not st["errors"], st
        assert st["results"][0]["timeframes"]["5m"]["new"] == 750
        q = c.get("/api/data/quality").json()
        assert [r["key"] for r in q] == ["NSE:NIFTY"] and q[0]["timeframes"][0]["bars"] == 10
        live = c.get("/api/instruments", params={"feed": "LIVE"}).json()
        assert live[0]["has_intraday_volume"] is False


def test_isolated_source_gaps_are_notes_but_large_ones_are_warnings(db):
    from tia.models import Instrument
    from tia.services.market_data import data_quality, live_instrument, sync_instrument

    days = _days(10)
    now = cal.session_for("IN", days[-1]).close_utc + timedelta(hours=1)
    with db(write=True) as s:
        a = live_instrument(s, spec_for("NSE:NIFTY"), True).id
        b = live_instrument(s, spec_for("NSE:BANKNIFTY"), True).id
    sync_instrument(_provider(FakeYahoo(days, intraday_volume=True, gaps={days[3]: 10})), a, ("5m",), now=now)
    sync_instrument(_provider(FakeYahoo(days, intraday_volume=True, gaps={days[3]: 50})), b, ("5m",), now=now)
    with db() as s:
        qa = data_quality(s, s.get(Instrument, a), "5m", now)
        qb = data_quality(s, s.get(Instrument, b), "5m", now)
    assert qa["status"] == "OK" and qa["short_recent"] == [days[3].isoformat()]
    assert "10 of 75 bars missing" in qa["issues"][0]["text"] and qa["issues"][0]["level"] == "info"
    assert qb["status"] == "CHECK" and qb["issues"][0]["level"] == "warn"  # most of the session is gone
