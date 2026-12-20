"""Zerodha (Kite Connect) as the NSE data source, against an offline fake Kite: credentials in the secret
store only, the login flow, candles through the shared normalizer, the live poll with fallback to Yahoo,
and real NSE option chains."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pandas as pd
import pytest
from sqlalchemy import select

from tests.test_yahoo import FakeYahoo, _days, _provider
from tia import market_calendar as cal

IST = cal.SESSIONS["IN"][0]
KEY, SECRET = "kitekey123", "kitesecret456"
D = date(2026, 12, 18)
TOKENS = {"NIFTY 50": 256265, "NIFTY BANK": 260105, "RELIANCE": 738561}
EXPIRIES = [date(2026, 12, 22), date(2026, 12, 29), date(2027, 1, 27)]


def utc(h: int, m: int, d: date = D) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=UTC)


class FakeKite:
    """Serves the Kite endpoints the app uses. `cut` hides candles that start after it (the forming one is
    served, as Kite does); `expired` / `no_data` simulate a revoked token and the Personal plan."""

    def __init__(self, days: list[date]) -> None:
        self.days = days
        self.cut = datetime(2100, 1, 1, tzinfo=UTC)
        self.expired = False
        self.no_data = False
        self.calls: list[str] = []

    def _err(self, status: int, kind: str, msg: str) -> httpx.Response:
        return httpx.Response(status, json={"status": "error", "error_type": kind, "message": msg})

    def _ok(self, data) -> httpx.Response:
        return httpx.Response(200, json={"status": "success", "data": data})

    @staticmethod
    def price(ts: pd.Timestamp, token: int) -> float:
        base = {256265: 30000.0, 260105: 60000.0}.get(token, 1500.0)
        return base + (int(ts.timestamp()) // 300) % 40

    def candles(self, token: int, interval: str, start: datetime, end: datetime) -> list[list]:
        out = []
        for d in self.days:
            if interval == "day":
                stamps = [pd.Timestamp(datetime.combine(d, datetime.min.time()), tz=IST)]
            else:
                step = {"5minute": 5, "60minute": 60}[interval]
                n = {"5minute": 75, "60minute": 7}[interval]
                first = pd.Timestamp(datetime.combine(d, cal.SESSIONS["IN"][1]), tz=IST)
                stamps = [first + pd.Timedelta(minutes=step * i) for i in range(n)]
            for t in stamps:
                if not (pd.Timestamp(start) <= t <= pd.Timestamp(end)) or t > pd.Timestamp(self.cut):
                    continue
                p = self.price(t, token)
                out.append([t.strftime("%Y-%m-%dT%H:%M:%S%z"), p, p + 5, p - 5, p + 1, 0])
        return out

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append(path)
        if path == "/session/token":
            form = parse_qs(req.content.decode())
            rt = form["request_token"][0]
            if form["checksum"][0] != hashlib.sha256((KEY + rt + SECRET).encode()).hexdigest():
                return self._err(403, "TokenException", "Invalid checksum")
            return self._ok({"access_token": "acc-token-1", "user_id": "AB1234"})
        if req.headers.get("Authorization") != f"token {KEY}:acc-token-1" or self.expired:
            return self._err(403, "TokenException", "Incorrect api_key or access_token")
        if path == "/user/profile":
            return self._ok({"user_id": "AB1234"})
        if path == "/instruments/NSE":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["instrument_token", "tradingsymbol", "name", "expiry", "strike", "lot_size", "instrument_type",
                        "segment", "exchange"])
            for sym, tok in TOKENS.items():
                w.writerow([tok, sym, sym, "", "0", "1", "EQ", "NSE" if sym == "RELIANCE" else "INDICES", "NSE"])
            return httpx.Response(200, text=buf.getvalue())
        if path == "/instruments/NFO":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["instrument_token", "tradingsymbol", "name", "expiry", "strike", "lot_size", "instrument_type",
                        "segment", "exchange"])
            n = 1
            for exp in EXPIRIES:
                for k in range(27000, 33001, 100):
                    for typ in ("CE", "PE"):
                        w.writerow([n, f"NIFTY{exp:%y%m%d}{k}{typ}", "NIFTY", exp.isoformat(), k, 65, typ, "NFO-OPT", "NFO"])
                        n += 1
            return httpx.Response(200, text=buf.getvalue())
        if path.startswith("/instruments/historical/"):
            if self.no_data:
                return self._err(403, "PermissionException", "Insufficient permission for that call.")
            _, _, _, token, interval = path.split("/")
            start = datetime.strptime(req.url.params["from"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
            end = datetime.strptime(req.url.params["to"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
            return self._ok({"candles": self.candles(int(token), interval, start, end)})
        if path == "/quote":
            if self.no_data:
                return self._err(403, "PermissionException", "Insufficient permission for that call.")
            data = {}
            for key in req.url.params.get_list("i"):
                if key == "NSE:NIFTY 50":
                    data[key] = {"last_price": 30000.0}
                    continue
                sym = key.split(":")[1]
                strike, typ = float(sym[11:-2]), sym[-2:]
                intrinsic = max(0.0, 30000 - strike) if typ == "CE" else max(0.0, strike - 30000)
                px = intrinsic + 80
                data[key] = {"last_price": px, "volume": 1000, "oi": 5000,
                             "depth": {"buy": [{"price": px - 1}], "sell": [{"price": px + 1}]}}
            return self._ok(data)
        return httpx.Response(404, json={"status": "error", "message": "no route"})


@pytest.fixture()
def kite(monkeypatch):
    from tia.providers import kite as kite_mod
    from tia.services import broker

    monkeypatch.setattr(kite_mod, "RATE_LIMITS", {"historical": 0, "quote": 0, "other": 0})
    fake = FakeKite(_days(40))
    broker.set_transport(httpx.MockTransport(fake))
    return fake


def _login(now: datetime) -> None:
    from tia.services import broker

    broker.set_credentials(KEY, SECRET)
    url = broker.start_login(now)
    state = parse_qs(parse_qs(urlparse(url).query)["redirect_params"][0])["state"][0]
    assert broker.complete_login("reqtok789", state, now) == "AB1234"


def _use_zerodha(on: bool = True) -> None:
    from tia import config

    s = config.load_settings()
    s.broker.india_data = "ZERODHA" if on else "YAHOO"
    config.save_settings(s)


# -- credentials and login ---------------------------------------------------------------------------
def test_credentials_stay_in_the_secret_store_and_login_works(data_dir, kite, memory_secrets):
    from fastapi.testclient import TestClient

    from tia.config import settings_path
    from tia.main import create_app
    from tia.providers.kite import token_expiry
    from tia.services import broker

    with TestClient(create_app(start_feed=False)) as c:
        assert c.put("/api/broker/zerodha/credentials", json={"api_key": "bad key!", "api_secret": SECRET}).status_code == 400
        st = c.put("/api/broker/zerodha/credentials", json={"api_key": KEY, "api_secret": SECRET}).json()
        assert st["configured"] and st["api_key_hint"] == "…y123" and not st["logged_in"]
        assert SECRET not in json.dumps(st) and KEY not in json.dumps(st)
        assert memory_secrets.items[broker.KEY] == KEY and memory_secrets.items[broker.SECRET] == SECRET
        assert SECRET not in settings_path().read_text()

        # a callback nobody started is refused
        r = c.get("/api/broker/zerodha/callback", params={"request_token": "abc123x", "status": "success"})
        assert r.status_code == 400 and "No login in progress" in r.text

        url = c.post("/api/broker/zerodha/login", json={"open_browser": False}).json()["login_url"]
        q = parse_qs(urlparse(url).query)
        assert url.startswith("https://kite.zerodha.com/connect/login?") and q["api_key"] == [KEY] and q["v"] == ["3"]
        state = parse_qs(q["redirect_params"][0])["state"][0]
        bad = c.get("/api/broker/zerodha/callback", params={"request_token": "abc123x", "status": "success", "state": "x"})
        assert bad.status_code == 400 and "not started by the app" in bad.text
        ok = c.get("/api/broker/zerodha/callback", params={"request_token": "abc123x", "status": "success", "state": state})
        assert ok.status_code == 200 and "AB1234" in ok.text
        st = c.get("/api/broker/zerodha").json()
        assert st["logged_in"] and st["user_id"] == "AB1234" and not st["in_use"]  # Yahoo is still the chosen source
        assert "acc-token-1" not in json.dumps(st)
        sess = json.loads(memory_secrets.items[broker.SESSION])
        assert sess["access_token"] == "acc-token-1"

        assert c.post("/api/broker/zerodha/test").json()["ok"]
        kite.no_data = True
        t = c.post("/api/broker/zerodha/test").json()
        assert not t["ok"] and "paid Kite Connect plan" in t["message"]

        assert not c.delete("/api/broker/zerodha").json()["configured"]
        assert memory_secrets.items == {}

    # Tokens last until 6 AM IST the next morning
    assert token_expiry(datetime(2026, 12, 18, 3, 0, tzinfo=UTC)) == datetime(2026, 12, 19, 0, 30, tzinfo=UTC)
    assert token_expiry(datetime(2026, 12, 18, 0, 0, tzinfo=UTC)) == datetime(2026, 12, 18, 0, 30, tzinfo=UTC)


def test_kite_candles_go_through_the_shared_normalizer(data_dir, kite):
    from tia.services import broker

    now = utc(5, 2)  # 10:32 IST: the 10:30 bar is forming
    _login(now)
    p = broker.kite_provider(now)
    assert p is not None
    frame, _ = p.fetch("NIFTY", "NSE", "IN", "5m", since=utc(4, 30), now=now)
    assert frame["ts"].iloc[0] == pd.Timestamp(utc(4, 30)) and frame["ts"].iloc[-1] == pd.Timestamp(utc(4, 55))
    assert frame["close"].iloc[-1] == FakeKite.price(pd.Timestamp(utc(4, 55)), 256265) + 1
    daily, _ = p.fetch("NIFTY", "NSE", "IN", "1d", since=utc(0, 0, date(2026, 12, 15)), now=now)
    s17 = cal.session_for("IN", date(2026, 12, 17))
    assert s17 is not None and daily["ts"].iloc[-1] == pd.Timestamp(s17.open_utc)  # today's day candle is not done
    n = len([c for c in kite.calls if c.startswith("/instruments/historical")])
    p.fetch("NIFTY", "NSE", "IN", "5m", since=now - timedelta(days=150), now=now)  # chunks of 60 days
    assert len([c for c in kite.calls if c.startswith("/instruments/historical")]) - n == 3
    with pytest.raises(Exception, match="NSE instruments only"):
        p.fetch("SPY", "NYSE", "US", "5m", now=now)


# -- live poll ---------------------------------------------------------------------------------------
@pytest.fixture()
def zerodha_live(db, kite):
    from tia import config
    from tia.services.live import LiveFeed

    s = config.load_settings()
    s.watchlist, s.data_mode = ["NSE:NIFTY"], "LIVE"
    config.save_settings(s)
    yahoo = FakeYahoo(_days(40))
    return LiveFeed(provider_factory=lambda: _provider(yahoo)), yahoo


def _last_close(db) -> float:
    from tia.models import Instrument
    from tia.services.common import load_bars

    with db() as s:
        inst = s.scalars(select(Instrument).where(Instrument.data_feed == "LIVE")).one()
        return float(load_bars(s, inst.id, "5m", limit=1)["close"].iloc[-1])


def test_live_poll_uses_zerodha_and_falls_back_to_yahoo_when_the_session_ends(db, zerodha_live, kite):
    from tia.models import Alert

    feed, yahoo = zerodha_live
    yahoo.cut = kite.cut = utc(5, 0)
    feed.bootstrap(now=utc(5, 0))  # Yahoo history (Zerodha not chosen yet)
    _login(utc(5, 0))
    _use_zerodha()

    kite.cut = utc(5, 15)
    st = feed.poll(now=utc(5, 16))  # Kite bars get a 20 s grace period
    assert st.sources["IN"] == "zerodha" and st.bars_processed == 3 and not st.errors
    assert _last_close(db) == FakeKite.price(pd.Timestamp(utc(5, 10)), 256265) + 1  # Kite's bar, not Yahoo's

    kite.expired = True  # revoked mid-day: this very poll continues on Yahoo
    kite.cut = yahoo.cut = utc(5, 25)
    st = feed.poll(now=utc(5, 26))
    assert st.sources["IN"] == "yahoo" and st.bars_processed == 2 and st.notes and not st.errors
    assert feed.poll(now=utc(5, 27)).sources["IN"] == "yahoo"
    from tia.services import broker

    assert not broker.status(utc(5, 27))["logged_in"] and "expired" in (broker.status(utc(5, 27))["last_error"] or "")
    with db() as s:
        titles = [a.title for a in s.scalars(select(Alert))]
    assert titles.count("Zerodha: log in to use its data") == 1
    feed.poll(now=utc(5, 31))
    with db() as s:
        assert [a.title for a in s.scalars(select(Alert))].count("Zerodha: log in to use its data") == 1  # once a day


def test_nse_option_chain_from_zerodha(db, zerodha_live, kite):
    from tia.models import Instrument, OptionContract
    from tia.services.options_service import latest_chain

    feed, yahoo = zerodha_live
    yahoo.cut = kite.cut = utc(5, 0)
    feed.bootstrap(now=utc(5, 0))
    _login(utc(5, 0))
    _use_zerodha()
    feed.poll(now=utc(5, 5))
    with db() as s:
        inst = s.scalars(select(Instrument).where(Instrument.data_feed == "LIVE")).one()
        assert inst.lot_size == 65  # taken from Zerodha's contract list
        contracts = s.scalars(select(OptionContract).where(OptionContract.underlying_id == inst.id)).all()
        assert contracts and not any(c.is_simulated for c in contracts)
        assert {c.expiry_date for c in contracts} == set(EXPIRIES)
        assert all(abs(float(c.strike_price) / 30000 - 1) <= 0.07 + 1e-9 for c in contracts)
        chain = latest_chain(s, inst.id)
        assert chain is not None and not chain["simulated"] and chain["spot"] == 30000.0
        atm = next(r for r in chain["rows"] if r["strike"] == 30000.0)
        assert atm["CE"]["bid"] == 79 and atm["CE"]["ask"] == 81 and 0.01 < atm["CE"]["iv"] < 1
