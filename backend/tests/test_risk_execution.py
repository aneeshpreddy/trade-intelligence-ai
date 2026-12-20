import pytest

from tia.execution import BarLike, check_exit, entry_fill, gross_pnl
from tia.risk import fees, size_position, trade_unit


def test_size_position_rounds_down_to_lots():
    d = size_position(entry=100, stop=98, unit=50, equity=100_000, risk_pct=1.0, max_risk_pct=2.0)
    # budget 1000, per lot 100 -> 10 lots
    assert d.ok and d.lots == 10 and d.qty == 500 and d.risk_amount == 1000


def test_one_lot_allowed_up_to_cap_then_rejected():
    ok = size_position(100, 97, unit=500, equity=100_000, risk_pct=1.0, max_risk_pct=2.0)  # 1 lot = 1500 = 1.5%
    assert ok.ok and ok.lots == 1
    bad = size_position(100, 95, unit=500, equity=100_000, risk_pct=1.0, max_risk_pct=2.0)  # 2500 = 2.5%
    assert not bad.ok and "cap" in bad.reason


def test_trade_unit():
    assert trade_unit("IN", 75) == 75 and trade_unit("US", 100) == 1


def test_fees():
    assert fees("IN", 100, 110, 10, 20, 3, 0, 0.5) == pytest.approx(40 + 2100 * 3 / 10_000)
    assert fees("US", 100, 110, 10, 20, 3, 0, 0.5) == pytest.approx(2100 * 0.5 / 10_000, abs=0.01)


def test_exits_long():
    assert check_exit("LONG", 95, 110, BarLike(100, 111, 99, 105), 0) == (110, "TARGET")
    assert check_exit("LONG", 95, 110, BarLike(100, 101, 94, 96), 0) == (95, "STOP")
    assert check_exit("LONG", 95, 110, BarLike(100, 101, 96, 100), 0) is None


def test_both_touched_assumes_stop_first():
    assert check_exit("LONG", 95, 110, BarLike(100, 112, 94, 105), 0)[1] == "STOP"
    assert check_exit("SHORT", 105, 90, BarLike(100, 106, 89, 95), 0)[1] == "STOP"


def test_gap_through_stop_fills_at_open_with_slippage():
    price, reason = check_exit("LONG", 95, 110, BarLike(90, 92, 88, 91), 10)
    assert reason == "STOP" and price == pytest.approx(90 * (1 - 0.001))


def test_entry_slippage_and_pnl():
    assert entry_fill("LONG", 100, 10) == pytest.approx(100.1)
    assert entry_fill("SHORT", 100, 10) == pytest.approx(99.9)
    assert gross_pnl("SHORT", 100, 90, 3) == 30


def test_india_futures_costs_are_itemised():
    from tia.config import FeeSettings
    from tia.risk import trade_costs

    f = FeeSettings()
    # one NIFTY lot (75) bought at 26,000, sold at 26,000: ₹19.5 lakh each way
    cost = trade_costs("IN", "FUTURES", "LONG", 26_000, 26_000, 75, f)
    bv = sv = 26_000 * 75
    stt = sv * 0.05 / 100  # 975: STT on the sale since the 2026 budget
    txn = (bv + sv) * 0.00173 / 100
    stamp = bv * 0.002 / 100
    sebi = (bv + sv) * 0.0001 / 100
    gst = (40 + txn + sebi) * 0.18
    assert cost == pytest.approx(40 + stt + txn + stamp + sebi + gst, abs=0.01)
    # a short pays STT on its entry (the sale)
    assert trade_costs("IN", "FUTURES", "SHORT", 26_000, 25_000, 75, f) == trade_costs("IN", "FUTURES", "LONG", 25_000, 26_000, 75, f)
    # delivery pays STT on both sides: much dearer than intraday
    assert trade_costs("IN", "CASH_DELIVERY", "LONG", 1500, 1500, 100, f) > 3 * trade_costs("IN", "CASH_INTRADAY", "LONG", 1500, 1500, 100, f)
    # no vehicle (older trades): the bundled rate
    assert trade_costs("IN", None, "LONG", 100, 100, 10, f) == pytest.approx(40 + 2000 * 2 / 10_000)


def test_vehicle_sizing_falls_back_to_shares_when_a_lot_is_too_big():
    from tia.config import FeeSettings
    from tia.risk import size_vehicles

    v = size_vehicles("IN", "STOCK", True, 500, "1d", "LONG", 1500, 1440, 1620, 1_000_000, 1.0, 2.0, FeeSettings())
    assert [x["vehicle"] for x in v] == ["FUTURES", "CASH_DELIVERY"]
    fut, cash = v
    assert not fut["ok"] and "3.00%" in fut["reason"]  # one lot risks 500 x 60 = ₹30,000 = 3%
    assert cash["ok"] and cash["qty"] == 166 and cash["cost_r"] > 0
    assert [x["vehicle"] for x in size_vehicles("IN", "INDEX", True, 75, "5m", "LONG", 1, 0.5, 2, 1e6, 1, 2, FeeSettings())] == ["FUTURES"]
    assert [x["vehicle"] for x in size_vehicles("IN", "STOCK", True, 500, "5m", "LONG", 1, 0.5, 2, 1e6, 1, 2, FeeSettings())][-1] == "CASH_INTRADAY"
    assert [x["vehicle"] for x in size_vehicles("US", "ETF", True, 100, "1d", "LONG", 1, 0.5, 2, 1e6, 1, 2, FeeSettings())] == ["SHARES"]
