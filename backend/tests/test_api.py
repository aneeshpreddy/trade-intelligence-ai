from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select


@pytest.fixture()
def client(data_dir):
    from tia.main import create_app

    with TestClient(create_app(start_feed=False)) as c:
        yield c


def test_health_and_status(client):
    assert client.get("/api/health").json()["real_orders"] is False
    st = client.get("/api/status").json()
    assert st["feed"]["state"] in ("RUNNING", "PAUSED") and st["counts"]["bars"] > 0


def test_watchlist_chart_analysis_options(client):
    wl = client.get("/api/watchlist").json()
    assert [w["key"] for w in wl] == ["NSE:NIFTY", "NASDAQ:AAPL"]
    nifty = wl[0]
    assert nifty["price"] > 0 and nifty["trend_state"] in ("BULLISH", "BEARISH", "SIDEWAYS")
    for tf in ("5m", "15m", "1h", "1d"):
        ch = client.get(f"/api/instruments/{nifty['id']}/chart", params={"timeframe": tf, "limit": 200}).json()
        assert ch["bars"], tf
        times = [b["time"] for b in ch["bars"]]
        assert times == sorted(times) and len(set(times)) == len(times)
    an = client.get(f"/api/instruments/{nifty['id']}/analysis").json()
    assert an["indicators"]["calc_version"].startswith("ind-") and an["state"]["trend_state"]
    oc = client.get(f"/api/instruments/{nifty['id']}/options").json()
    assert oc["simulated"] is True and oc["rows"] and oc["pcr"] > 0
    atm = min(oc["rows"], key=lambda r: abs(r["strike"] - oc["spot"]))
    assert 0 < atm["CE"]["delta"] < 1 and -1 < atm["PE"]["delta"] < 0
    assert client.get("/api/instruments/9999/chart").status_code == 404


def test_feed_step_advances_clock(client):
    before = client.get("/api/status").json()["feed"]["sim_time"]
    client.post("/api/feed/pause")
    after = client.post("/api/feed/step").json()["sim_time"]
    assert after > before
    assert client.post("/api/feed/bogus").status_code == 400


def test_signal_to_paper_trade_to_close(client):
    from tia.db import session_scope
    from tia.models import Instrument, Signal
    from tia.services import ingestion

    with session_scope(write=True) as s:
        inst = s.scalars(select(Instrument).where(Instrument.symbol == "NIFTY", Instrument.data_feed == "SIMULATED")).one()
        last = ingestion.last_bar(s, inst.id)
        sig = Signal(
            instrument_id=inst.id, strategy_id="trend_breakout", strategy_version=1, timeframe="5m", ts=last.ts,
            direction="LONG", entry_price=last.close, stop_loss=last.close * 0.9, target_price=last.close * 1.1,
            suggested_qty=75, risk_amount=1000, score=60, score_breakdown={}, explanation="test", status="ACTIVE",
            valid_until=last.ts + timedelta(days=5), source="SIMULATED",
        )
        s.add(sig)
        s.flush()
        sig_id = sig.id
    r = client.post(f"/api/signals/{sig_id}/paper-trade")
    assert r.status_code == 200 and r.json()["status"] == "PENDING"
    # step until the NSE session produces the next bar
    for _ in range(300):
        client.post("/api/feed/step")
        if client.get("/api/trades", params={"status": "OPEN"}).json():
            break
    open_trades = client.get("/api/trades", params={"status": "OPEN"}).json()
    assert len(open_trades) == 1 and open_trades[0]["quantity"] == 75
    assert client.get(f"/api/signals/{sig_id}").json()["status"] == "FILLED"
    # a filled signal cannot be traded again
    assert client.post(f"/api/signals/{sig_id}/paper-trade").status_code == 409
    tid = open_trades[0]["id"]
    closed = client.post(f"/api/trades/{tid}/close").json()
    assert closed["status"] == "CLOSED" and closed["exit_reason"] == "MANUAL"
    assert closed["net_pnl"] == pytest.approx(closed["gross_pnl"] - closed["fees"], abs=0.01)
    events = [e["type"] for e in client.get(f"/api/trades/{tid}/events").json()]
    assert "ENTRY_FILLED" in events and "EXIT_MANUAL" in events
    perf = client.get("/api/performance").json()
    inr = next(p for p in perf["paper"] if p["currency"] == "INR")
    assert inr["closed_trades"] == 1
    assert any(r["run_type"] == "PAPER" and r["is_tentative"] for r in perf["runs"])


def test_strategies_settings_backtest(client):
    strats = client.get("/api/strategies").json()
    assert {s["id"] for s in strats} == {"trend_breakout", "pattern_reversal", "trend_following", "pullback_uptrend",
                                         "index_trend"}
    assert {s["id"] for s in strats if s["enabled"]} == {"trend_breakout", "pattern_reversal"}
    r = client.patch("/api/strategies/trend_breakout", json={"parameters": {"lookback": 30}}).json()
    assert r["parameters"]["lookback"] == 30 and r["version"] == 2
    assert client.patch("/api/strategies/trend_breakout", json={"parameters": {"nope": 1}}).status_code == 400
    assert client.patch("/api/strategies/trend_breakout", json={"enabled": False}).json()["enabled"] is False

    s = client.get("/api/settings").json()
    s["risk"]["risk_per_trade_pct"] = 0.5
    assert client.put("/api/settings", json=s).json()["risk"]["risk_per_trade_pct"] == 0.5
    s["risk"]["risk_per_trade_pct"] = 50
    assert client.put("/api/settings", json=s).status_code == 422

    nifty = client.get("/api/watchlist").json()[0]
    bt = client.post("/api/backtests", json={"strategy_id": "trend_breakout", "instrument_id": nifty["id"]}).json()
    assert bt["is_tentative"] and "id" in bt
    detail = client.get(f"/api/performance/{bt['id']}").json()
    assert "equity_curve" in detail["details"]
    assert client.post("/api/backtests", json={"strategy_id": "x", "instrument_id": nifty["id"]}).status_code == 400


def test_csv_import_endpoint(client):
    rows = ["Date,Open,High,Low,Close,Volume"] + [
        f"2026-{m:02d}-{d:02d},{100 + i},{102 + i},{99 + i},{101 + i},1000"
        for i, (m, d) in enumerate((m, d) for m in range(1, 13) for d in (5, 12, 19, 26))
    ]
    r = client.post("/api/import/csv", files={"file": ("x.csv", "\n".join(rows).encode())},
                    data={"symbol": "infy", "exchange": "NSE", "timeframe": "1d"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["instrument"]["data_feed"] == "HISTORICAL" and body["rows_inserted"] == 48
    hist = client.get("/api/instruments", params={"feed": "HISTORICAL"}).json()
    assert hist[0]["symbol"] == "INFY" and hist[0]["bars"] == 48
    bad = client.post("/api/import/csv", files={"file": ("x.csv", b"foo,bar\n1,2\n")}, data={"symbol": "X"})
    assert bad.status_code == 400


def test_watchlist_update_rejects_unknown(client):
    assert client.put("/api/watchlist", json={"symbols": ["NSE:NOPE"]}).status_code == 400
