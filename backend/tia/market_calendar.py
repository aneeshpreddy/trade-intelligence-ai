"""Trading sessions and holidays for NSE (India) and NYSE/NASDAQ (US).

* NSE regular session: 09:15-15:30 Asia/Kolkata. US regular session: 09:30-16:00 America/New_York.
* US holidays follow the NYSE rules for each year (MLK Day from 1998, Juneteenth from 2022), with the
  regular 13:00 early closes (July 3, the day after Thanksgiving, Christmas Eve).
* India: fixed-date holidays and Good Friday are built in. NSE's lunar-calendar holidays (Holi, Diwali,
  Eid, ...) change every year: add upcoming ones to `data/holidays.json`, e.g. {"IN": ["2027-03-22"]}.
* Past closures are also learned from real data: `data/holidays_observed.json` is written by the
  market-data sync (days on which most instruments of a market have no daily bar), so past NSE
  holidays and one-off US closures need no manual entry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from tia.config import data_dir

SESSIONS = {
    "IN": (ZoneInfo("Asia/Kolkata"), time(9, 15), time(15, 30)),
    "US": (ZoneInfo("America/New_York"), time(9, 30), time(16, 0)),
}

BAR_MINUTES = 5
US_EARLY_CLOSE = time(13, 0)


@dataclass(frozen=True)
class Session:
    market: str
    day: date
    open_utc: datetime
    close_utc: datetime


def _easter(year: int) -> date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ll = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ll) // 451
    month, day = divmod(h + ll - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date | None:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def us_holidays(year: int) -> set[date]:
    hs: set[date] = set()
    ny = date(year, 1, 1)
    if ny.weekday() == 6:
        hs.add(ny + timedelta(days=1))
    elif ny.weekday() != 5:  # NYSE does not observe New Year's on the prior Friday
        hs.add(ny)
    if year >= 1998:
        hs.add(_nth_weekday(year, 1, 0, 3))  # MLK Day (NYSE closed from 1998)
    hs.add(_nth_weekday(year, 2, 0, 3))  # Washington's Birthday
    hs.add(_easter(year) - timedelta(days=2))  # Good Friday
    hs.add(_last_weekday(year, 5, 0))  # Memorial Day
    fixed = [(7, 4)] + ([(6, 19)] if year >= 2022 else [])  # Juneteenth from 2022
    for m, d in fixed:
        obs = _observed(date(year, m, d))
        if obs:
            hs.add(obs)
    hs.add(_nth_weekday(year, 9, 0, 1))  # Labor Day
    hs.add(_nth_weekday(year, 11, 3, 4))  # Thanksgiving
    obs = _observed(date(year, 12, 25))
    if obs:
        hs.add(obs)
    return hs


def us_early_closes(year: int) -> set[date]:
    """13:00 ET closes: July 3 (when July 4 falls Tuesday-Friday), the day after Thanksgiving, Christmas Eve."""
    out = {_nth_weekday(year, 11, 3, 4) + timedelta(days=1)}
    for d in (date(year, 7, 3), date(year, 12, 24)):
        if d.weekday() < 4:
            out.add(d)
    return out


def in_holidays(year: int) -> set[date]:
    # Republic Day, Ambedkar Jayanti, Maharashtra Day, Independence Day, Gandhi Jayanti, Christmas
    fixed = [(1, 26), (4, 14), (5, 1), (8, 15), (10, 2), (12, 25)]
    hs = {date(year, m, d) for m, d in fixed}
    hs.add(_easter(year) - timedelta(days=2))  # Good Friday
    return hs


OBSERVED_FILE = "holidays_observed.json"


def _read_dates(name: str) -> dict[str, frozenset[date]]:
    p = data_dir() / name
    out: dict[str, frozenset[date]] = {"IN": frozenset(), "US": frozenset()}
    if p.exists():
        raw = json.loads(p.read_text())
        for mkt in out:
            out[mkt] = frozenset(date.fromisoformat(s) for s in raw.get(mkt, []))
    return out


@lru_cache(maxsize=1)
def _extra_holidays() -> dict[str, frozenset[date]]:
    """Holidays entered by the user (data/holidays.json)."""
    return _read_dates("holidays.json")


@lru_cache(maxsize=1)
def _observed_closures() -> dict[str, frozenset[date]]:
    """Closures learned from real data (data/holidays_observed.json)."""
    return _read_dates(OBSERVED_FILE)


@lru_cache(maxsize=256)
def scheduled_holidays(market: str, year: int) -> frozenset[date]:
    """Rule-based and user-entered holidays, without the ones learned from data."""
    base = us_holidays(year) if market == "US" else in_holidays(year)
    extra = {d for d in _extra_holidays().get(market, frozenset()) if d.year == year}
    return frozenset(base | extra)


@lru_cache(maxsize=256)
def holidays(market: str, year: int) -> frozenset[date]:
    observed = {d for d in _observed_closures().get(market, frozenset()) if d.year == year}
    return frozenset(scheduled_holidays(market, year) | observed)


def reload_holidays() -> None:
    """Forget cached holiday files after they change."""
    for f in (_extra_holidays, _observed_closures, scheduled_holidays, holidays, _early_closes):
        f.cache_clear()


@lru_cache(maxsize=64)
def _early_closes(market: str, year: int) -> frozenset[date]:
    return frozenset(us_early_closes(year)) if market == "US" else frozenset()


def is_trading_day(market: str, d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(market, d.year)


def session_for(market: str, d: date) -> Session | None:
    if not is_trading_day(market, d):
        return None
    tz, o, c = SESSIONS[market]
    if d in _early_closes(market, d.year):
        c = US_EARLY_CLOSE
    return Session(
        market,
        d,
        datetime.combine(d, o, tz).astimezone(UTC),
        datetime.combine(d, c, tz).astimezone(UTC),
    )


def local_date(market: str, ts_utc: datetime) -> date:
    return ts_utc.astimezone(SESSIONS[market][0]).date()


def session_containing(market: str, ts_utc: datetime) -> Session | None:
    s = session_for(market, local_date(market, ts_utc))
    if s and s.open_utc <= ts_utc < s.close_utc:
        return s
    return None


def next_session(market: str, after_utc: datetime) -> Session:
    """The first session whose close is after `after_utc` (may be the one in progress)."""
    d = local_date(market, after_utc)
    for _ in range(30):
        s = session_for(market, d)
        if s and s.close_utc > after_utc:
            return s
        d += timedelta(days=1)
    raise RuntimeError("no trading session within 30 days")


def trading_days(market: str, start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if is_trading_day(market, d):
            out.append(d)
        d += timedelta(days=1)
    return out


def previous_trading_days(market: str, end: date, n: int) -> list[date]:
    """The n trading days ending at `end` (inclusive), oldest first."""
    out: list[date] = []
    d = end
    while len(out) < n:
        if is_trading_day(market, d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def bar_starts(session: Session, minutes: int = BAR_MINUTES) -> list[datetime]:
    out, t = [], session.open_utc
    step = timedelta(minutes=minutes)
    while t < session.close_utc:
        out.append(t)
        t += step
    return out


def is_last_bar_of_session(market: str, bar_start_utc: datetime, minutes: int = BAR_MINUTES) -> bool:
    s = session_containing(market, bar_start_utc)
    return bool(s and bar_start_utc + timedelta(minutes=minutes) >= s.close_utc)


def last_closed_session(market: str, now_utc: datetime) -> Session | None:
    """The most recent session that has closed by `now_utc`."""
    d = local_date(market, now_utc)
    for _ in range(30):
        s = session_for(market, d)
        if s and s.close_utc <= now_utc:
            return s
        d -= timedelta(days=1)
    return None


def latest_complete_bar(market: str, now_utc: datetime, minutes: int = BAR_MINUTES) -> datetime | None:
    """Start of the most recent bar whose period has ended by `now_utc` (the session's last bar may be short)."""
    step = timedelta(minutes=minutes)
    s = session_containing(market, now_utc)
    if s is not None:
        k = int((now_utc - s.open_utc) / step)  # bars fully ended in this session
        if k >= 1:
            return s.open_utc + (k - 1) * step
    prev = last_closed_session(market, now_utc)
    if prev is None:
        return None
    return bar_starts(prev, minutes)[-1]
