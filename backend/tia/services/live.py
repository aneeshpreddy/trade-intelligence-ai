"""Live mode: the watchlist's real-data (LIVE) instruments, polled from Yahoo on the wall clock.

Each poll, per instrument:
* If a 5-minute bar has completed since the last one processed, fetch the new bars (network outside the
  write lock) and run each through the same per-bar pipeline as the simulated market.
* A bar that arrives more than `stale_bars` bars after it ended is processed but its signals are stored as
  missed, without alerts. A gap longer than `catchup_max_bars` (the Mac slept, the app was closed) is
  filled in bulk: bars are stored and open paper trades are checked against them, but no signals are
  generated for that period, and one alert says so.
* Some minutes after a session closes, the official daily and hourly bars are fetched and the daily step
  runs (daily trades, daily strategies).
* Option chains every 15 minutes in session: real ones for US underlyings (Yahoo) and, with a Zerodha
  session, for NSE underlyings (Kite); otherwise NSE chains are modelled around the real spot.

NSE instruments use Zerodha (Kite Connect) when it is chosen in settings and logged in; otherwise Yahoo.
A Zerodha session that expires mid-day drops back to Yahoo at the next poll, with one alert a day.

Freshness per market: how many completed bars are missing. While a market is open and more than
`stale_bars` bars are missing, the feed is STALE.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from tia import market_calendar as cal
from tia.catalog import spec_for
from tia.config import Settings, load_settings
from tia.db import session_scope
from tia.enums import AlertLevel, DataSource
from tia.models import Instrument
from tia.providers.base import Bar, ProviderError
from tia.providers.kite import KiteError, KiteProvider, KiteSessionExpired
from tia.providers.yahoo import YahooProvider, bar_end
from tia.providers.yahoo_options import TickerFactory, fetch_us_chain
from tia.services import bar_pipeline, broker, ingestion, market_data, paper, pipeline, signals
from tia.services.common import add_alert, get_state, load_bars, set_state
from tia.services.options_service import (
    last_snapshot_ts,
    prune_keep_daily,
    prune_snapshots,
    snapshot_options,
    snapshot_real_chain,
)

log = logging.getLogger(__name__)

BAR = timedelta(minutes=cal.BAR_MINUTES)
DAILY_GIVE_UP = timedelta(hours=8)
OPTIONS_EVERY = timedelta(minutes=15)  # a session with no daily bar this long after its close is skipped


def progress_key(inst_id: int) -> str:
    return f"live_5m_done:{inst_id}"


@dataclass
class MarketFreshness:
    market: str
    session_open: bool
    latest_expected: str | None = None  # start of the newest bar that should exist by now
    last_bar: str | None = None  # start of the oldest "newest bar" across the market's instruments
    missing_bars: int = 0
    stale: bool = False


@dataclass
class LiveStatus:
    markets: dict[str, MarketFreshness] = field(default_factory=dict)
    last_poll_at: str | None = None
    bars_processed: int = 0
    errors: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)  # market -> "yahoo" / "zerodha"
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def bars_between(market: str, after: datetime, upto: datetime) -> int:
    """Number of 5-minute bar starts in (after, upto]."""
    if upto <= after:
        return 0
    n = 0
    d = cal.local_date(market, after)
    end = cal.local_date(market, upto)
    while d <= end:
        s = cal.session_for(market, d)
        if s is not None:
            n += sum(1 for t in cal.bar_starts(s) if after < t <= upto)
        d += timedelta(days=1)
    return n


Provider = YahooProvider | KiteProvider


class LiveFeed:
    def __init__(self, provider_factory: Callable[[], YahooProvider] = YahooProvider,
                 chain_ticker: TickerFactory | None = None,
                 india: Callable[[datetime], KiteProvider | None] = broker.active_provider) -> None:
        self.provider = provider_factory()
        self.chain_ticker = chain_ticker
        self.india = india
        self._india_now: KiteProvider | None = None  # resolved once per poll
        self.status = LiveStatus()
        self.ready = False

    def provider_for(self, market: str) -> Provider:
        if market == "IN" and self._india_now is not None:
            return self._india_now
        return self.provider

    # -- set-up --------------------------------------------------------------------------------------
    def bootstrap(self, note: Callable[[str], None] = lambda m: None, now: datetime | None = None) -> None:
        """Make the watchlist's LIVE instruments active (others inactive) and fetch history where missing."""
        settings = load_settings()
        now = now or datetime.now(UTC)
        with session_scope(write=True) as s:
            wanted = set(settings.watchlist)
            for inst in s.scalars(select(Instrument).where(Instrument.data_feed == DataSource.LIVE)):
                inst.is_active = inst.key in wanted
            ids = []
            for key in settings.watchlist:
                spec = spec_for(key)
                if spec is not None:
                    ids.append(market_data.live_instrument(s, spec, True).id)
        self._india_now = self.india(now)
        for n, inst_id in enumerate(ids, 1):
            with session_scope() as s:
                row = s.get(Instrument, inst_id)
                assert row is not None
                label, market = row.key, row.market
                missing = [tf for tf in market_data.SYNC_TIMEFRAMES if ingestion.last_bar(s, inst_id, tf) is None]
            if missing:
                note(f"Fetching real history for {label} ({n}/{len(ids)})…")
                market_data.sync_instrument(self.provider_for(market), inst_id, missing, now=now)
            with session_scope(write=True) as s:
                if get_state(s, progress_key(inst_id)) is None:  # start live processing after the stored history
                    last = ingestion.last_bar(s, inst_id, "5m")
                    if last is not None:
                        set_state(s, progress_key(inst_id), last.ts.isoformat())
                if get_state(s, bar_pipeline.daily_key(inst_id)) is None:
                    last_d = ingestion.last_bar(s, inst_id, "1d")
                    if last_d is not None:
                        set_state(s, bar_pipeline.daily_key(inst_id), last_d.ts.isoformat())
        self.ready = True

    # -- poll ----------------------------------------------------------------------------------------
    def poll(self, now: datetime | None = None, settings: Settings | None = None) -> LiveStatus:
        settings = settings or load_settings()
        now = now or datetime.now(UTC)
        st = LiveStatus(last_poll_at=now.isoformat())
        self._india_now = self.india(now)
        if settings.broker.india_data == "ZERODHA" and self._india_now is None:
            self._login_needed(st, now)
        st.sources = {"IN": "zerodha" if self._india_now is not None else "yahoo", "US": "yahoo"}
        with session_scope() as s:
            ids = [i.id for i in s.scalars(select(Instrument).where(
                Instrument.is_active.is_(True), Instrument.data_feed == DataSource.LIVE).order_by(Instrument.id))]
        failures = 0
        for inst_id in ids:
            try:
                try:
                    st.bars_processed += self._poll_instrument(inst_id, now, settings)
                    self._daily(inst_id, now, settings)
                except KiteSessionExpired:  # ended mid-day: NSE continues on Yahoo from this poll on
                    self._india_now = None
                    st.sources["IN"] = "yahoo"
                    self._login_needed(st, now)
                    st.bars_processed += self._poll_instrument(inst_id, now, settings)
                    self._daily(inst_id, now, settings)
            except ProviderError as e:
                failures += 1
                st.errors.append(str(e)[:200])
                log.warning("live poll failed for instrument %s: %s", inst_id, e)
                continue
            try:
                self._options(inst_id, now, settings)
            except ProviderError as e:  # a missing chain must not hold up prices
                st.errors.append(str(e)[:200])
                log.warning("option chain failed for instrument %s: %s", inst_id, e)
        if ids and failures == len(ids):
            raise ProviderError(f"Market data unavailable for every instrument: {st.errors[0]}")
        st.markets = self._freshness(ids, now, settings)
        self.status = st
        return st

    def _login_needed(self, st: LiveStatus, now: datetime) -> None:
        note = "Zerodha is not logged in: NSE data comes from Yahoo until you log in (Settings)."
        if note not in st.notes:
            st.notes.append(note)
        self._alert_once(now, "zerodha_login", "Zerodha: log in to use its data",
                         "NSE prices come from Yahoo (delayed) until you log in to Zerodha in Settings. "
                         "Kite sessions end at 6 AM IST every day.")

    def _alert_once(self, now: datetime, key: str, title: str, body: str) -> None:
        """One alert per key and day."""
        day_key = f"alerted:{key}:{now.date().isoformat()}"
        with session_scope(write=True) as s:
            if get_state(s, day_key):
                return
            set_state(s, day_key, True)
            add_alert(s, AlertLevel.WARNING, title, body, notify=True)

    def _poll_instrument(self, inst_id: int, now: datetime, settings: Settings) -> int:
        with session_scope() as s:
            inst = s.get(Instrument, inst_id)
            assert inst is not None
            spec = spec_for(inst.key)
            done_iso = get_state(s, progress_key(inst_id))
        if spec is None:
            return 0
        provider = self.provider_for(spec.market)
        grace = timedelta(seconds=provider.grace_s)
        done = datetime.fromisoformat(done_iso) if done_iso else None
        expected = cal.latest_complete_bar(spec.market, now - grace)
        if expected is None or (done is not None and done >= expected):
            return 0
        last = Bar(done, 0, 0, 0, 0, 0) if done else None
        new = provider.bars_since(spec, last, now)  # network, outside the write lock
        if not new:
            return 0
        if len(new) > settings.live.catchup_max_bars:
            self._catch_up(inst_id, new, settings)
        else:
            for b in new:
                ended = bar_end(spec.market, b.ts, "5m")
                lag = now - ended
                late = None
                if lag > settings.live.stale_bars * BAR + grace:
                    late = f"the bar arrived {lag.total_seconds() / 60:.0f} minutes after it ended"
                with session_scope(write=True) as s:
                    inst = s.get(Instrument, inst_id)
                    assert inst is not None
                    bar_pipeline.process_5m_bar(s, inst, b, settings, DataSource.LIVE, late_reason=late)
                    ingestion.refresh_aggregates(s, inst, b.ts, DataSource.LIVE, timeframes=("15m",))
                    set_state(s, progress_key(inst_id), b.ts.isoformat())
        return len(new)

    def _catch_up(self, inst_id: int, new: list[Bar], settings: Settings) -> None:
        """A long gap: store the bars and settle open paper trades, without generating signals."""
        with session_scope(write=True) as s:
            inst = s.get(Instrument, inst_id)
            assert inst is not None
            ingestion.upsert_bars(s, inst.id, "5m", new, DataSource.LIVE)
            for b in new:
                bar = {"ts": b.ts, "open": b.open, "high": b.high, "low": b.low, "close": b.close}
                paper.process_bar(s, inst, bar, settings)
                signals.update_lifecycle(s, inst, bar, None)
            ingestion.refresh_aggregates(s, inst, new[0].ts, DataSource.LIVE, timeframes=("15m",))
            pipeline.analyze_and_store(s, inst, "5m")
            set_state(s, progress_key(inst_id), new[-1].ts.isoformat())
            add_alert(s, AlertLevel.INFO, f"Caught up {inst.symbol}: {len(new)} bars",
                      f"Real data from {new[0].ts:%d %b %H:%M} to {new[-1].ts:%d %b %H:%M} UTC was filled in. Open paper "
                      "trades were checked against it; no signals were generated for that period.")

    def _daily(self, inst_id: int, now: datetime, settings: Settings) -> None:
        with session_scope() as s:
            inst = s.get(Instrument, inst_id)
            assert inst is not None
            market = inst.market
            done_iso = get_state(s, bar_pipeline.daily_key(inst_id))
            progress = get_state(s, progress_key(inst_id))
        sess = cal.last_closed_session(market, now - timedelta(minutes=settings.live.daily_delay_min))
        if sess is None:
            return
        done = datetime.fromisoformat(done_iso) if done_iso else None
        if done is not None and done >= sess.open_utc:
            return  # this session's daily bar has been processed
        behind = progress is None or datetime.fromisoformat(progress) < sess.close_utc - BAR
        if behind and now - sess.close_utc < timedelta(hours=1):
            return  # intraday bars of that session first (so daily trades see every stop); Yahoo may skip one
        market_data.sync_instrument(self.provider_for(market), inst_id, ("1d", "1h"), now=now)
        with session_scope(write=True) as s:
            inst = s.get(Instrument, inst_id)
            assert inst is not None
            bar_pipeline.daily_step(s, inst, settings, now)
            last_d = ingestion.last_bar(s, inst_id, "1d")
            if (last_d is None or last_d.ts < sess.open_utc) and now - sess.close_utc > DAILY_GIVE_UP:
                log.warning("no daily bar for %s on %s; skipping it", inst.key, sess.day)
                set_state(s, bar_pipeline.daily_key(inst_id), sess.open_utc.isoformat())

    def _options(self, inst_id: int, now: datetime, settings: Settings) -> None:
        with session_scope() as s:
            inst = s.get(Instrument, inst_id)
            assert inst is not None
            if not inst.has_derivatives:
                return
            market, symbol, key = inst.market, inst.symbol, inst.key
            last = last_snapshot_ts(s, inst_id)
            bars = load_bars(s, inst_id, "5m", limit=400)
        if len(bars) == 0:
            return
        in_session = cal.session_containing(market, now) is not None
        if last is not None and (not in_session or now - last < OPTIONS_EVERY):
            return
        spot_bar = float(bars["close"].iloc[-1])
        if market == "US":
            spot, quotes = fetch_us_chain(symbol, cal.local_date(market, now), self.chain_ticker)  # network
            if not quotes:
                return
            with session_scope(write=True) as s:
                inst = s.get(Instrument, inst_id)
                assert inst is not None
                snapshot_real_chain(s, inst, now, spot or spot_bar, quotes, settings)
                prune_keep_daily(s, inst_id, now, market)
        elif self._india_now is not None:
            rate = settings.risk_free_rate_in
            try:
                spot, lot, nse = self._india_now.option_chain(symbol, now, rate, spot_bar)  # network
            except KiteError as e:
                raise ProviderError(f"Zerodha option chain for {symbol}: {e}") from e
            if not nse:
                return
            with session_scope(write=True) as s:
                inst = s.get(Instrument, inst_id)
                assert inst is not None
                if lot and lot != inst.lot_size:
                    log.info("lot size of %s is %d on Zerodha (was %d)", symbol, lot, inst.lot_size)
                    inst.lot_size = lot
                snapshot_real_chain(s, inst, now, spot, nse, settings)
                prune_keep_daily(s, inst_id, now, market)
        else:
            spec = spec_for(key)
            if spec is None:
                return
            with session_scope(write=True) as s:
                inst = s.get(Instrument, inst_id)
                assert inst is not None
                snapshot_options(s, inst, spec, now, spot_bar, bars["close"].to_numpy(float), settings)
                prune_snapshots(s, inst_id, now)

    def _freshness(self, ids: list[int], now: datetime, settings: Settings) -> dict[str, MarketFreshness]:
        out: dict[str, MarketFreshness] = {}
        with session_scope() as s:
            for inst_id in ids:
                inst = s.get(Instrument, inst_id)
                assert inst is not None
                m = inst.market
                if m not in out:
                    exp = cal.latest_complete_bar(m, now - timedelta(seconds=self.provider_for(m).grace_s))
                    out[m] = MarketFreshness(m, cal.session_containing(m, now) is not None,
                                             exp.isoformat() if exp else None)
                f = out[m]
                done_iso = get_state(s, progress_key(inst_id))
                if f.latest_expected is None:
                    continue
                exp = datetime.fromisoformat(f.latest_expected)
                missing = bars_between(m, datetime.fromisoformat(done_iso), exp) if done_iso else 0
                if missing >= f.missing_bars:
                    f.missing_bars, f.last_bar = missing, done_iso
                f.stale = f.session_open and f.missing_bars > settings.live.stale_bars
        return out
