"""The market feed loop, in one of two data modes (Settings → data_mode).

SIMULATED: one global clock advances 5 minutes per tick (every `seconds_per_bar` wall seconds), skipping
periods when no market is open, so Indian and US sessions follow each other as in reality. The clock is
persisted, so monitoring resumes where it stopped after a restart.

LIVE: the wall clock; the watchlist's real-data instruments are polled from Yahoo (services/live.py).

Either way each new bar goes through the same steps (services/bar_pipeline.py): store, paper fills and
exits, signal lifecycle, analysis, strategies; and at each session end the daily step. The simulated mode
also writes higher-timeframe aggregates and option-chain snapshots.
Failures are retried with exponential backoff and surfaced in the status as "retrying".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.catalog import InstrumentSpec, spec_for
from tia.config import Settings, load_settings
from tia.db import session_scope
from tia.enums import AlertLevel, DataSource
from tia.models import Instrument
from tia.providers.base import MarketDataProvider
from tia.providers.simulated import SimulatedProvider
from tia.services import bar_pipeline, ingestion, pipeline
from tia.services.common import add_alert, get_state, load_bars, set_state
from tia.services.live import LiveFeed
from tia.services.options_service import prune_snapshots, snapshot_options
from tia.strategies.registry import sync_strategies

log = logging.getLogger(__name__)

CLOCK_KEY = "sim_clock"
PAUSE_KEY = "feed_paused"
BAR = timedelta(minutes=cal.BAR_MINUTES)


@dataclass
class FeedStatus:
    state: str = "STARTING"  # STARTING, SEEDING, RUNNING, PAUSED, RETRYING, STALE
    message: str = "Starting…"
    mode: str = "SIMULATED"  # SIMULATED or LIVE
    live: dict[str, object] | None = None  # LIVE: freshness per market, last poll, errors
    sim_time: str | None = None
    open_markets: list[str] = field(default_factory=list)
    last_tick_at: str | None = None
    ticks: int = 0
    consecutive_failures: int = 0
    next_retry_in_s: float | None = None
    last_error: str | None = None
    seed_progress: str | None = None


def _floor_bar(dt: datetime) -> datetime:
    return dt.replace(minute=dt.minute - dt.minute % cal.BAR_MINUTES, second=0, microsecond=0)


def advance_clock(clock: datetime) -> datetime:
    """Move the clock to the end of the next 5-minute bar during which some market is open."""
    cand = clock + BAR
    if any(cal.session_containing(m, cand - BAR) for m in cal.SESSIONS):
        return cand
    nxt = min(cal.next_session(m, clock).open_utc for m in cal.SESSIONS)
    return max(nxt, clock) + BAR


class FeedEngine:
    def __init__(self, provider: MarketDataProvider | None = None, live: LiveFeed | None = None) -> None:
        settings = load_settings()
        self.provider = provider or SimulatedProvider(seed=settings.simulation.seed)
        self.live = live or LiveFeed()
        self.status = FeedStatus(mode=settings.data_mode)
        self._mode_ready: str | None = None  # the mode whose set-up has run
        self._lock = threading.Lock()  # one tick at a time
        self._task: asyncio.Task[None] | None = None
        self.ready = threading.Event()

    # -- state ---------------------------------------------------------------------------------------
    def clock(self, session: Session) -> datetime | None:
        v = get_state(session, CLOCK_KEY)
        return datetime.fromisoformat(v) if v else None

    def now(self, session: Session) -> datetime | None:
        """The feed's current time: the simulated clock, or the wall clock in LIVE mode."""
        if load_settings().data_mode == "LIVE":
            return datetime.now(UTC)
        return self.clock(session)

    def is_paused(self, session: Session) -> bool:
        return bool(get_state(session, PAUSE_KEY, False))

    def set_paused(self, paused: bool) -> None:
        with session_scope(write=True) as s:
            set_state(s, PAUSE_KEY, paused)
        self._set_running(paused)

    def _set_running(self, paused: bool) -> None:
        live = self.status.mode == "LIVE"
        self.status.state = "PAUSED" if paused else "RUNNING"
        if paused:
            self.status.message = "Real-data polling paused" if live else "Feed paused"
            return
        self.status.message = "Real market data (Yahoo, delayed)" if live else "Simulated feed running"
        if live and self.status.live:
            markets = self.status.live.get("markets")
            stale = [m for m, f in markets.items() if f.get("stale")] if isinstance(markets, dict) else []
            if stale:
                self.status.state = "STALE"
                self.status.message = (f"Data is late for {', '.join(stale)}: new signals there are recorded as missed, "
                                       "without alerts")

    def status_dict(self) -> dict[str, object]:
        return asdict(self.status)

    # -- bootstrap -----------------------------------------------------------------------------------
    def bootstrap(self) -> None:
        """Create instruments and strategies and init the clock; then set up the current data mode."""
        settings = load_settings()
        with session_scope(write=True) as s:
            ingestion.ensure_instruments(s, settings)
            sync_strategies(s)
            clock = self.clock(s)
            if clock is None:
                clock = _floor_bar(datetime.now(UTC))
                set_state(s, CLOCK_KEY, clock.isoformat())
        self.status.sim_time = clock.isoformat()
        self.prepare_mode(settings.data_mode)
        self.ready.set()
        with session_scope() as s:
            paused = self.is_paused(s)
        self._set_running(paused)

    def request_setup(self) -> None:
        """Run the current mode's set-up again before the next tick (e.g. after a watchlist change)."""
        self._mode_ready = None

    def prepare_mode(self, mode: str) -> None:
        """Seed simulated history, or activate the LIVE instruments and fetch their history."""
        self.status.mode = mode
        if mode == "LIVE":
            self.status.state = "SEEDING"

            def note(msg: str) -> None:
                self.status.message = msg

            note("Connecting to real market data…")
            self.live.bootstrap(note)
            self.status.sim_time = datetime.now(UTC).isoformat()
        else:
            with session_scope() as s:
                clock = self.clock(s) or _floor_bar(datetime.now(UTC))
            self.seed_missing(clock)
            self.status.sim_time = clock.isoformat()
        self._mode_ready = mode

    def seed_missing(self, clock: datetime) -> None:
        settings = load_settings()
        with session_scope() as s:
            todo = [
                i.id for i in s.scalars(select(Instrument).where(
                    Instrument.is_active.is_(True), Instrument.data_feed == DataSource.SIMULATED))
                if ingestion.last_bar(s, i.id) is None
            ]
        for n, inst_id in enumerate(todo, 1):
            self.status.state = "SEEDING"
            with session_scope(write=True) as s:
                inst = s.get(Instrument, inst_id)
                assert inst is not None
                spec = spec_for(inst.key)
                if spec is None:
                    continue
                self.status.message = f"Generating {settings.simulation.history_days} days of simulated history for {inst.symbol}…"
                self.status.seed_progress = f"{n}/{len(todo)}"
                rows = ingestion.seed_history(s, self.provider, inst, spec, clock, settings.simulation.history_days)
                for tf in ("5m", "1d"):
                    pipeline.analyze_and_store(s, inst, tf, full=True)
                bars = load_bars(s, inst.id, "5m", limit=500)
                if len(bars):
                    last = bars.iloc[-1]
                    snapshot_options(s, inst, spec, last["ts"].to_pydatetime() + BAR, float(last["close"]),
                                     bars["close"].to_numpy(float), settings)
                log.info("seeded %s with %d bars", inst.symbol, rows)
        self.status.seed_progress = None

    # -- tick ----------------------------------------------------------------------------------------
    def tick(self, force: bool = False) -> int:
        """One step of the current mode: a simulated bar, or a real-data poll. Returns bars processed."""
        settings = load_settings()
        if settings.data_mode != self._mode_ready:
            with self._lock:
                self.prepare_mode(settings.data_mode)
        if settings.data_mode == "LIVE":
            return self.live_tick(force)
        return self.sim_tick(force)

    def live_tick(self, force: bool = False) -> int:
        with self._lock:
            with session_scope() as s:
                if self.is_paused(s) and not force:
                    return 0
            st = self.live.poll()
            self.status.live = st.as_dict()
            self.status.sim_time = st.last_poll_at
            self.status.open_markets = [m for m, f in st.markets.items() if f.session_open]
            self.status.last_tick_at = datetime.now(UTC).isoformat()
            self.status.ticks += 1
            return st.bars_processed

    def sim_tick(self, force: bool = False) -> int:
        """Advance the simulated clock by one bar and process new bars. Returns bars processed."""
        with self._lock:
            settings = load_settings()
            with session_scope() as s:
                if self.is_paused(s) and not force:
                    return 0
                clock = self.clock(s) or _floor_bar(datetime.now(UTC))
            clock = advance_clock(clock)
            processed = 0
            with session_scope() as s:
                inst_ids = [i.id for i in s.scalars(select(Instrument).where(
                    Instrument.is_active.is_(True), Instrument.data_feed == DataSource.SIMULATED))]
            for inst_id in inst_ids:
                processed += self._process_instrument(inst_id, clock, settings)
            with session_scope(write=True) as s:
                set_state(s, CLOCK_KEY, clock.isoformat())
            self.status.sim_time = clock.isoformat()
            self.status.open_markets = [m for m in cal.SESSIONS if cal.session_containing(m, clock - BAR)]
            self.status.last_tick_at = datetime.now(UTC).isoformat()
            self.status.ticks += 1
            return processed

    def _process_instrument(self, inst_id: int, clock: datetime, settings: Settings) -> int:
        with session_scope(write=True) as s:
            inst = s.get(Instrument, inst_id)
            assert inst is not None
            spec = spec_for(inst.key)
            last = ingestion.last_bar(s, inst.id)
            if spec is None or last is None:
                return 0
            self.provider.limiter.wait()
            new = self.provider.bars_since(spec, last, clock)
            for b in new:
                bar_pipeline.process_5m_bar(s, inst, b, settings, self.provider.source)
                self._after_bar(s, inst, spec, b.ts, b.close, settings)
            return len(new)

    def _after_bar(
        self, s: Session, inst: Instrument, spec: InstrumentSpec, ts: datetime, close: float, settings: Settings
    ) -> None:
        ingestion.refresh_aggregates(s, inst, ts, self.provider.source)
        sess = cal.session_containing(inst.market, ts)
        if sess is None:
            return
        idx = int((ts - sess.open_utc) / BAR)
        last_of_session = ts + BAR >= sess.close_utc
        if last_of_session:
            bar_pipeline.daily_step(s, inst, settings, now=ts + BAR)
            prune_snapshots(s, inst.id, ts)
        if inst.has_derivatives and (idx % settings.simulation.options_every_n_bars == 0 or last_of_session):
            bars = load_bars(s, inst.id, "5m", limit=400)
            snapshot_options(s, inst, spec, ts + BAR, close, bars["close"].to_numpy(float), settings)

    # -- loop ----------------------------------------------------------------------------------------
    async def run(self) -> None:
        await asyncio.to_thread(self._safe_bootstrap)
        while True:
            settings = load_settings()
            live = settings.data_mode == "LIVE"
            delay = settings.simulation.seconds_per_bar
            if live:
                any_open = any(cal.session_containing(m, datetime.now(UTC) - timedelta(minutes=30)) or
                               cal.session_containing(m, datetime.now(UTC)) for m in cal.SESSIONS)
                delay = settings.live.poll_seconds if any_open else settings.live.idle_poll_seconds
            try:
                started = time.monotonic()
                await asyncio.to_thread(self.tick)
                if self.status.consecutive_failures:
                    with session_scope(write=True) as s:
                        add_alert(s, AlertLevel.INFO, "Data feed restored", "The data feed is running again.")
                self.status.consecutive_failures = 0
                self.status.next_retry_in_s = None
                with session_scope() as s:
                    paused = self.is_paused(s)
                self._set_running(paused)
                delay = max(0.05, delay - (time.monotonic() - started))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.status.consecutive_failures += 1
                delay = min(60.0, 2.0 ** self.status.consecutive_failures)
                self.status.state = "RETRYING"
                self.status.message = f"Data feed unavailable – retrying in {delay:.0f}s…"
                self.status.last_error = repr(e)[:300]
                self.status.next_retry_in_s = delay
                log.exception("feed tick failed (attempt %d)", self.status.consecutive_failures)
                if self.status.consecutive_failures == 1:
                    try:
                        with session_scope(write=True) as s:
                            add_alert(s, AlertLevel.ERROR, "Data feed unavailable – retrying…", repr(e)[:300], notify=True)
                    except Exception:
                        log.exception("could not record alert")
            await self._sleep(delay, settings.data_mode)

    async def _sleep(self, delay: float, mode: str) -> None:
        """Sleep, but wake early when the data mode is switched in Settings."""
        end = time.monotonic() + delay
        while time.monotonic() < end:
            await asyncio.sleep(min(1.0, max(0.0, end - time.monotonic())))
            if load_settings().data_mode != mode:
                return

    def _safe_bootstrap(self) -> None:
        attempt = 0
        while True:
            try:
                self.bootstrap()
                return
            except Exception as e:
                attempt += 1
                wait = min(60.0, 2.0**attempt)
                self.status.state, self.status.last_error = "RETRYING", repr(e)[:300]
                self.status.message = f"Startup failed – retrying in {wait:.0f}s…"
                log.exception("bootstrap failed")
                time.sleep(wait)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
