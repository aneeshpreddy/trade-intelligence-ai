from datetime import UTC, date, datetime, timedelta

from tia import market_calendar as cal
from tia.catalog import spec_for
from tia.providers.simulated import SimulatedProvider


def test_history_is_deterministic_and_inside_sessions():
    spec = spec_for("NSE:NIFTY")
    a = SimulatedProvider(7).history(spec, date(2026, 12, 14), date(2026, 12, 18))
    b = SimulatedProvider(7).history(spec, date(2026, 12, 14), date(2026, 12, 18))
    assert a == b and len(a) == 5 * 75
    for bar in a:
        assert cal.session_containing("IN", bar.ts) is not None
        assert bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
        assert bar.volume > 0


def test_different_seed_differs():
    spec = spec_for("NASDAQ:AAPL")
    a = SimulatedProvider(1).history(spec, date(2026, 12, 14), date(2026, 12, 14))
    b = SimulatedProvider(2).history(spec, date(2026, 12, 14), date(2026, 12, 14))
    assert a != b


def test_bars_since_continues_and_skips_closed_hours():
    spec = spec_for("NSE:NIFTY")
    p = SimulatedProvider(3)
    hist = p.history(spec, date(2026, 12, 18), date(2026, 12, 18))
    last = hist[-1]
    # Friday close -> next bars only on Monday
    new = p.bars_since(spec, last, datetime(2026, 12, 21, 4, 0, tzinfo=UTC))
    # bars completed by 04:00 UTC on Monday (NSE opened 03:45 UTC): 03:45, 03:50, 03:55
    assert [b.ts.minute for b in new] == [45, 50, 55] and all(b.ts.day == 21 for b in new)
    assert p.bars_since(spec, new[-1], new[-1].ts + timedelta(minutes=9)) == []
