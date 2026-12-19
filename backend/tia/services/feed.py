"""The market feed loop.

Simulated time: one global clock advances 5 minutes per tick (every `seconds_per_bar` wall seconds),
skipping periods when no market is open, so Indian and US sessions follow each other as in reality.
The clock is persisted, so monitoring resumes where it stopped after a restart or sleep.

Per tick, for each active instrument with a new bar, in this order:
  1. store the bar (idempotent)
  2. paper engine: fill pending orders at the bar's open, check stops/targets, session square-off
  3. signal lifecycle: expire / invalidate ACTIVE signals
  4. incremental analysis (indicators, patterns, market state) for 5m
  5. strategies on the just-closed bar -> new signals (and opt-in auto paper orders)
  6. higher-timeframe aggregation; at session end, daily analysis
  7. every N bars, a simulated option-chain snapshot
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
from tia.services import ingestion, paper, pipeline, signals
from tia.services.common import add_alert, get_state, load_bars, set_state
from tia.services.options_service import prune_snapshots, snapshot_options
from tia.strategies.registry import sync_strategies

log = logging.getLogger(__name__)

CLOCK_KEY = "sim_clock"
PAUSE_KEY = "feed_paused"
BAR = timedelta(minutes=cal.BAR_MINUTES)


@dataclass
class FeedStatus:
    state: str = "STARTING"  # STARTING, SEEDING, RUNNING, PAUSED, RETRYING
    message: str = "Starting…"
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
    def __init__(self, provider: MarketDataProvider | None = None) -> None:
        settings = load_settings()
        self.provider = provider or SimulatedProvider(seed=settings.simulation.seed)
        self.status = FeedStatus()
        self._lock = threading.Lock()  # one tick at a time
        self._task: asyncio.Task[None] | None = None
        self.ready = threading.Event()

    # -- state ---------------------------------------------------------------------------------------
    def clock(self, session: Session) -> datetime | None:
        v = get_state(session, CLOCK_KEY)
        return datetime.fromisoformat(v) if v else None

    def is_paused(self, session: Session) -> bool:
        return bool(get_state(session, PAUSE_KEY, False))

    def set_paused(self, paused: bool) -> None:
        with session_scope(write=True) as s:
            set_state(s, PAUSE_KEY, paused)
        self.status.state = "PAUSED" if paused else "RUNNING"
        self.status.message = "Feed paused" if paused else "Simulated feed running"

    def status_dict(self) -> dict[str, object]:
        return asdict(self.status)

    # -- bootstrap -----------------------------------------------------------------------------------
    def bootstrap(self) -> None:
        """Create instruments and strategies, seed history for watchlist instruments, init the clock."""
        settings = load_settings()
        with session_scope(write=True) as s:
            ingestion.ensure_instruments(s, settings)
            sync_strategies(s)
            clock = self.clock(s)
            if clock is None:
                clock = _floor_bar(datetime.now(UTC))
                set_state(s, CLOCK_KEY, clock.isoformat())
        self.status.sim_time = clock.isoformat()
        self.seed_missing(clock)
        self.ready.set()
        with session_scope() as s:
            paused = self.is_paused(s)
        self.status.state = "PAUSED" if paused else "RUNNING"
        self.status.message = "Feed paused" if paused else "Simulated feed running"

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
                bar = {"ts": b.ts, "open": b.open, "high": b.high, "low": b.low, "close": b.close}
                ingestion.upsert_bars(s, inst.id, "5m", [b], self.provider.source)
                paper.process_bar(s, inst, bar, settings)
                analysis = pipeline.analyze_and_store(s, inst, "5m")
                signals.update_lifecycle(s, inst, bar, analysis.frame.iloc[-1]["trend_state"] if analysis else None)
                if analysis is not None:
                    created = signals.run_strategies(s, inst, analysis, "5m", settings)
                    if settings.auto_paper_trade:
                        for sig in created:
                            if sig.status == "ACTIVE":
                                try:
                                    paper.place_order_from_signal(s, sig, settings, note="auto")
                                except paper.PaperError as e:
                                    add_alert(s, AlertLevel.WARNING, f"Auto paper order skipped: {inst.symbol}", str(e))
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
            pipeline.analyze_and_store(s, inst, "1d")
            prune_snapshots(s, inst.id, ts)
        if inst.has_derivatives and (idx % settings.simulation.options_every_n_bars == 0 or last_of_session):
            bars = load_bars(s, inst.id, "5m", limit=400)
            snapshot_options(s, inst, spec, ts + BAR, close, bars["close"].to_numpy(float), settings)

    # -- loop ----------------------------------------------------------------------------------------
    async def run(self) -> None:
        await asyncio.to_thread(self._safe_bootstrap)
        while True:
            settings = load_settings()
            delay = settings.simulation.seconds_per_bar
            try:
                started = time.monotonic()
                await asyncio.to_thread(self.tick)
                if self.status.consecutive_failures:
                    with session_scope(write=True) as s:
                        add_alert(s, AlertLevel.INFO, "Data feed restored", "The simulated feed is running again.")
                self.status.consecutive_failures = 0
                self.status.next_retry_in_s = None
                with session_scope() as s:
                    paused = self.is_paused(s)
                self.status.state = "PAUSED" if paused else "RUNNING"
                self.status.message = "Feed paused" if paused else "Simulated feed running"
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
            await asyncio.sleep(delay)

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
