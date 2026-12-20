"""Real market data: fetch, archive and check bars for the watchlist (data_feed = LIVE).

* `sync_instrument` fetches each timeframe Yahoo serves natively (1d, 1h, 5m). The first sync takes
  the longest history available; later syncs only fill the gap since the last stored bar. Bars are
  never deleted, so the 5m archive keeps growing past Yahoo's 60-day window as long as the app syncs
  at least once every ~2 months.
* 15m bars are aggregated from 5m. 1h and 1d come from the provider itself (they cover far more
  history than the 5m archive).
* Network fetches happen outside the database write lock; each timeframe is stored in its own short
  transaction and recorded in `ingestion_runs`.
* `data_quality` reports gaps, short sessions, missing volume and staleness in plain language.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.catalog import InstrumentSpec, spec_for
from tia.config import data_dir, load_settings
from tia.db import session_scope
from tia.enums import DataSource
from tia.models import IngestionRun, Instrument, MarketPrice
from tia.providers.base import ProviderError
from tia.providers.kite import KiteProvider
from tia.providers.yahoo import INTERVAL_MINUTES, YahooProvider, bar_end, to_bars
from tia.services import ingestion, pipeline
from tia.services.common import load_bars
from tia.types import utcnow

log = logging.getLogger(__name__)

SYNC_TIMEFRAMES = ("1d", "1h", "5m")
ANALYZE_TIMEFRAMES = ("1d", "1h", "5m")
NO_VOLUME_SHARE = 0.9  # an instrument whose recent 5m bars are >90% zero-volume has no intraday volume


# -- instruments -------------------------------------------------------------------------------------
def live_instrument(session: Session, spec: InstrumentSpec, active: bool) -> Instrument:
    """The real-data (LIVE) twin of a catalog instrument, created on first use."""
    inst = session.scalars(select(Instrument).where(
        Instrument.symbol == spec.symbol, Instrument.exchange == spec.exchange, Instrument.data_feed == DataSource.LIVE,
    )).first()
    if inst is None:
        inst = ingestion.instrument_from_spec(spec, DataSource.LIVE, active)
        session.add(inst)
        session.flush()
    else:
        inst.is_active = active
    return inst


# -- sync --------------------------------------------------------------------------------------------
def sync_instrument(
    provider: YahooProvider | KiteProvider, inst_id: int, timeframes: Iterable[str] = SYNC_TIMEFRAMES, now: datetime | None = None,
    full: bool = False,
) -> dict[str, Any]:
    """Fetch and store new bars for one instrument, then analyze what changed. Returns a summary.
    `full` re-fetches the whole window Yahoo serves, so gaps the source has filled since are repaired."""
    now = now or datetime.now(UTC)
    summary: dict[str, Any] = {"instrument_id": inst_id, "timeframes": {}, "errors": []}
    first_new_5m: datetime | None = None
    analyze_full: dict[str, bool] = {}
    with session_scope() as s:
        inst = s.get(Instrument, inst_id)
        if inst is None:
            raise ValueError(f"unknown instrument {inst_id}")
        symbol, exchange, market, key = inst.symbol, inst.exchange, inst.market, inst.key
        last = {tf: ingestion.last_bar(s, inst_id, tf) for tf in timeframes}
    summary["instrument"] = key

    for tf in timeframes:
        prev = last[tf]
        since = prev.ts if prev is not None and not full else None
        with session_scope(write=True) as s:
            run = IngestionRun(provider=provider.name, source=DataSource.LIVE, kind="SYNC", instrument_id=inst_id, timeframe=tf)
            s.add(run)
            s.flush()
            run_id = run.id
        try:
            frame, stats = provider.fetch(symbol, exchange, market, tf, since=since, now=now)
        except ProviderError as e:
            with session_scope(write=True) as s:
                r = s.get(IngestionRun, run_id)
                assert r is not None
                r.status, r.error, r.finished_at = "FAILED", str(e)[:1000], utcnow()
            summary["errors"].append(f"{tf}: {e}")
            log.warning("sync %s %s failed: %s", key, tf, e)
            continue
        bars = to_bars(frame)
        with session_scope(write=True) as s:
            inserted = ingestion.upsert_bars(s, inst_id, tf, bars, DataSource.LIVE, run_id, update=True)
            r = s.get(IngestionRun, run_id)
            assert r is not None
            r.rows_received, r.rows_inserted, r.status, r.finished_at = len(bars), inserted, "OK", utcnow()
        summary["timeframes"][tf] = {"received": len(bars), "new": inserted, **stats.as_dict()}
        analyze_full[tf] = since is None
        if tf == "5m" and bars:
            first_new_5m = bars[0].ts

    with session_scope(write=True) as s:
        inst = s.get(Instrument, inst_id)
        assert inst is not None
        if first_new_5m is not None:
            ingestion.refresh_aggregates(s, inst, first_new_5m, DataSource.LIVE, timeframes=("15m",))
            recent = load_bars(s, inst_id, "5m", limit=500)
            if len(recent) >= 50:
                inst.has_intraday_volume = float((recent["volume"] <= 0).mean()) < NO_VOLUME_SHARE
        for tf in ANALYZE_TIMEFRAMES:
            if tf in analyze_full:
                pipeline.analyze_and_store(s, inst, tf, full=analyze_full[tf])
    return summary


@dataclass
class SyncStatus:
    state: str = "IDLE"  # IDLE, RUNNING, DONE, FAILED
    message: str = "Real market data has not been fetched in this session."
    progress: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    results: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    learned_closures: dict[str, int] = field(default_factory=dict)


class SyncJob:
    """Runs a watchlist sync in a background thread; one at a time."""

    def __init__(self, provider_factory: Callable[[], YahooProvider] = YahooProvider,
                 india: Callable[[], KiteProvider | None] | None = None) -> None:
        self.provider_factory = provider_factory
        self.india = india  # None: the Zerodha provider when chosen and logged in
        self.status = SyncStatus()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, keys: list[str] | None = None, timeframes: Iterable[str] = SYNC_TIMEFRAMES, full: bool = False) -> bool:
        with self._lock:
            if self.running():
                return False
            self._thread = threading.Thread(target=self.run, args=(keys, tuple(timeframes), full), daemon=True, name="tia-sync")
            self._thread.start()
            return True

    def run(self, keys: list[str] | None = None, timeframes: Iterable[str] = SYNC_TIMEFRAMES, full: bool = False) -> SyncStatus:
        tfs = tuple(timeframes)
        settings = load_settings()
        wanted = keys or list(settings.watchlist)
        self.status = SyncStatus(state="RUNNING", message="Fetching real market data…",
                                 started_at=datetime.now(UTC).isoformat())
        try:
            with session_scope(write=True) as s:
                ids = []
                for key in wanted:
                    spec = spec_for(key)
                    if spec is None:
                        self.status.errors.append(f"{key}: not in the instrument catalog")
                        continue
                    ids.append(live_instrument(s, spec, key in settings.watchlist).id)
            provider = self.provider_factory()
            if self.india is not None:
                kite = self.india()
            else:
                from tia.services import broker

                kite = broker.active_provider()
            for n, inst_id in enumerate(ids, 1):
                self.status.progress = f"{n}/{len(ids)}"
                with session_scope() as s:
                    inst = s.get(Instrument, inst_id)
                    label = inst.key if inst else str(inst_id)
                    market = inst.market if inst else ""
                self.status.message = f"Fetching {label} ({', '.join(tfs)})…"
                try:
                    res = sync_instrument(kite if kite is not None and market == "IN" else provider, inst_id, tfs, full=full)
                except Exception as e:  # one bad instrument must not stop the rest
                    log.exception("sync of %s failed", label)
                    res = {"instrument": label, "timeframes": {}, "errors": [repr(e)[:300]]}
                self.status.results.append(res)
                self.status.errors.extend(f"{label} {err}" for err in res["errors"])
            self.status.message = "Learning exchange closures from the data…"
            with session_scope() as s:
                learned = learn_closures(s)
            self.status.learned_closures = {m: len(v) for m, v in learned.items()}
            new = sum(t.get("new", 0) for r in self.status.results for t in r["timeframes"].values())
            self.status.state = "DONE"
            self.status.message = (f"Real data updated: {new:,} new bars for {len(ids)} instruments"
                                   + (f", {len(self.status.errors)} problem(s)." if self.status.errors else "."))
        except Exception as e:
            log.exception("sync failed")
            self.status.state, self.status.message = "FAILED", f"Sync failed: {e!r}"[:300]
            self.status.errors.append(repr(e)[:300])
        finally:
            self.status.progress = None
            self.status.finished_at = datetime.now(UTC).isoformat()
        return self.status

    def status_dict(self) -> dict[str, Any]:
        return asdict(self.status)


SYNC = SyncJob()


# -- learned closures --------------------------------------------------------------------------------
def learn_closures(session: Session) -> dict[str, list[str]]:
    """Find past weekdays on which most instruments of a market have no daily bar although the calendar
    expected a session, and save them to data/holidays_observed.json for the trading calendar.

    Majority rule: one instrument missing a day is a data gap, not a holiday. Markets without real data
    keep whatever was learned before."""
    path = data_dir() / cal.OBSERVED_FILE
    saved: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
    learned: dict[str, list[str]] = {}
    for market in ("IN", "US"):
        ranges: list[tuple[date, date, set[date]]] = []
        for inst in session.scalars(select(Instrument).where(Instrument.data_feed == DataSource.LIVE, Instrument.market == market)):
            stamps = session.scalars(select(MarketPrice.ts).where(MarketPrice.instrument_id == inst.id, MarketPrice.timeframe == "1d"))
            days = {cal.local_date(market, t) for t in stamps}
            if days:
                ranges.append((min(days), max(days), days))
        if not ranges:
            learned[market] = list(saved.get(market, []))
            continue
        closures: list[str] = []
        d, end = min(r[0] for r in ranges), max(r[1] for r in ranges)
        while d <= end:
            if d.weekday() < 5 and d not in cal.scheduled_holidays(market, d.year):
                covering = [r for r in ranges if r[0] <= d <= r[1]]
                if covering and 2 * sum(d in r[2] for r in covering) < len(covering):
                    closures.append(d.isoformat())
            d += timedelta(days=1)
        learned[market] = closures
    path.write_text(json.dumps({
        **learned, "updated": datetime.now(UTC).isoformat(),
        "note": "Written by the market-data sync: past weekdays on which most instruments had no daily bar. "
                "Do not edit; add upcoming holidays to holidays.json instead.",
    }, indent=1))
    cal.reload_holidays()
    return learned


# -- quality -----------------------------------------------------------------------------------------
RECENT_DAYS = 365
GAP_BARS = 3  # a session missing this many bars or more has a gap (fewer: the source skipped a bar)
GAP_WARN_SESSIONS = 3  # recent gapped sessions before it becomes a warning


def _expected_bars(market: str, d: date, tf: str) -> int:
    s = cal.session_for(market, d)
    if s is None:
        return 0
    return math.ceil((s.close_utc - s.open_utc) / timedelta(minutes=INTERVAL_MINUTES[tf]))


def _dates(ds: list[date], limit: int = 8) -> str:
    shown = ", ".join(d.isoformat() for d in ds[-limit:])
    return shown if len(ds) <= limit else f"…, {shown}"


def data_quality(session: Session, inst: Instrument, tf: str, now: datetime | None = None) -> dict[str, Any]:
    """Coverage and integrity of one instrument/timeframe. Issues are `warn` (recent problems that can affect
    analysis) or `info` (expected quirks, e.g. old holiday-rule differences or a single skipped bar)."""
    now = now or datetime.now(UTC)
    bars = load_bars(session, inst.id, tf)
    out: dict[str, Any] = {"timeframe": tf, "bars": len(bars), "issues": []}

    def issue(level: str, text: str) -> None:
        out["issues"].append({"level": level, "text": text})

    if bars.empty:
        issue("warn", "No bars stored yet.")
        out["status"] = "EMPTY"
        return out
    market = inst.market
    first, last = bars["ts"].iloc[0].to_pydatetime(), bars["ts"].iloc[-1].to_pydatetime()
    out["first"], out["last"] = first.isoformat(), last.isoformat()
    out["last_bar_age_min"] = round(max(0.0, (now - bar_end(market, last, tf)).total_seconds() / 60), 1)

    days = [cal.local_date(market, t.to_pydatetime()) for t in bars["ts"]]
    have = set(days)
    expected = set(cal.trading_days(market, days[0], days[-1]))
    since = days[-1] - timedelta(days=RECENT_DAYS)
    missing = sorted(expected - have)
    unscheduled = sorted(have - expected)
    recent_missing = [d for d in missing if d >= since]
    recent_unscheduled = [d for d in unscheduled if d >= since]
    out["missing_sessions"], out["missing_recent"] = len(missing), [d.isoformat() for d in recent_missing]
    out["unscheduled_days"], out["unscheduled_recent"] = len(unscheduled), [d.isoformat() for d in recent_unscheduled]
    if recent_missing:
        issue("warn", f"{len(recent_missing)} recent trading day(s) have no bars: {_dates(recent_missing)}. "
                      "If the exchange was closed, it is learned on the next sync; otherwise the source has a gap.")
    if len(missing) > len(recent_missing):
        issue("info", f"{len(missing) - len(recent_missing)} older weekday(s) without bars (closures the calendar "
                      "rules do not cover; normal for long histories).")
    if recent_unscheduled:
        issue("warn", f"{len(recent_unscheduled)} recent day(s) have bars although the calendar says closed: "
                      f"{_dates(recent_unscheduled)} (a special session, or a holiday entered by mistake).")
    if len(unscheduled) > len(recent_unscheduled):
        issue("info", f"{len(unscheduled) - len(recent_unscheduled)} older day(s) traded although today's rules "
                      "would mark them closed (holiday rules changed over the years).")

    if tf != "1d":
        today = cal.local_date(market, now)
        expected_n = {d: _expected_bars(market, d, tf) for d in set(days) if d != today}
        deficit = {d: expected_n[d] - n for d, n in Counter(days).items() if d != today}
        big = sorted(d for d, k in deficit.items() if k >= GAP_BARS and d >= since)
        small = sorted(d for d, k in deficit.items() if 0 < k < GAP_BARS)
        out["short_sessions"], out["short_recent"] = len(big) + len(small), [d.isoformat() for d in big]
        if big:
            detail = ", ".join(f"{d.isoformat()} ({deficit[d]} of {expected_n[d]} bars missing)" for d in big[-4:])
            severe = len(big) >= GAP_WARN_SESSIONS or any(deficit[d] * 2 > expected_n[d] for d in big)
            issue("warn" if severe else "info",
                  f"{len(big)} recent session(s) have a gap in the source data: {detail}. A full refresh repairs it if "
                  "Yahoo has since filled it in.")
        if small:
            issue("info", f"{len(small)} session(s) are missing 1–{GAP_BARS - 1} bars (the source occasionally skips a bar).")
    zero = float((bars["volume"] <= 0).mean())
    out["zero_volume_share"] = round(zero, 3)
    if zero > NO_VOLUME_SHARE:
        issue("info", "No volume reported (normal for NSE indices intraday on Yahoo); volume-based rules adapt.")
    out["status"] = "CHECK" if any(i["level"] == "warn" for i in out["issues"]) else "OK"
    return out


def quality_overview(session: Session, feed: str = DataSource.LIVE, now: datetime | None = None) -> list[dict[str, Any]]:
    rows = []
    for inst in session.scalars(select(Instrument).where(Instrument.data_feed == feed).order_by(Instrument.market, Instrument.symbol)):
        rows.append({
            "instrument_id": inst.id, "key": inst.key, "symbol": inst.symbol, "market": inst.market,
            "is_active": inst.is_active, "has_intraday_volume": inst.has_intraday_volume,
            "timeframes": [data_quality(session, inst, tf, now) for tf in ("1d", "1h", "5m")],
        })
    return rows
