from datetime import UTC, date, datetime

from tia import market_calendar as cal


def test_nyse_2026_holidays():
    expected = {
        date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
        date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    }
    assert cal.us_holidays(2026) == expected


def test_new_year_on_saturday_not_observed_on_friday():
    # 2022-01-01 was a Saturday: NYSE stayed open on Friday 2021-12-31
    assert date(2021, 12, 31) not in cal.us_holidays(2021)
    assert cal.is_trading_day("US", date(2021, 12, 31))


def test_india_fixed_holidays_and_weekends():
    assert not cal.is_trading_day("IN", date(2026, 1, 26))
    assert not cal.is_trading_day("IN", date(2026, 12, 19))  # Saturday
    assert cal.is_trading_day("IN", date(2026, 12, 21))


def test_session_times_follow_dst():
    winter = cal.session_for("US", date(2026, 12, 21))
    summer = cal.session_for("US", date(2026, 7, 7))
    assert winter.open_utc == datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
    assert summer.open_utc == datetime(2026, 7, 7, 13, 30, tzinfo=UTC)
    nse = cal.session_for("IN", date(2026, 12, 21))
    assert nse.open_utc == datetime(2026, 12, 21, 3, 45, tzinfo=UTC)
    assert len(cal.bar_starts(nse)) == 75 and len(cal.bar_starts(winter)) == 78


def test_next_session_skips_weekend():
    s = cal.next_session("IN", datetime(2026, 12, 18, 11, 0, tzinfo=UTC))  # Friday after close
    assert s.day == date(2026, 12, 21)


def test_last_bar_of_session():
    assert cal.is_last_bar_of_session("IN", datetime(2026, 12, 21, 9, 55, tzinfo=UTC))
    assert not cal.is_last_bar_of_session("IN", datetime(2026, 12, 21, 9, 50, tzinfo=UTC))


def test_us_early_closes():
    for d in (date(2026, 11, 27), date(2026, 12, 24), date(2025, 7, 3)):
        s = cal.session_for("US", d)
        assert s is not None and s.close_utc.astimezone(cal.SESSIONS["US"][0]).hour == 13, d
    # July 4 2026 is a Saturday: observed Friday July 3, and Thursday July 2 is a full day
    assert cal.session_for("US", date(2026, 7, 3)) is None
    assert cal.session_for("US", date(2026, 7, 2)).close_utc.astimezone(cal.SESSIONS["US"][0]).hour == 16


def test_us_holiday_rules_follow_history():
    assert cal.session_for("US", date(2021, 6, 18)) is not None  # Juneteenth not yet a market holiday
    assert cal.session_for("US", date(2025, 6, 19)) is None
    assert cal.session_for("US", date(1997, 1, 20)) is not None  # MLK Day closures began in 1998
    assert cal.session_for("US", date(1998, 1, 19)) is None


def test_india_ambedkar_jayanti():
    assert cal.session_for("IN", date(2026, 4, 14)) is None
