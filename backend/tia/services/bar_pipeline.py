"""What happens when a bar closes, the same for the simulated market and for real data.

Per 5-minute bar (`process_5m_bar`), in this order:
  1. store the bar (idempotent)
  2. paper engine: fill pending orders at the bar's open, pending exits, stops/targets, session square-off
  3. signal lifecycle: expire / invalidate ACTIVE signals
  4. incremental analysis (indicators, patterns, market state)
  5. at the close: trailing stops, exit conditions and holding time of intraday trades
  6. strategies on the just-closed bar -> new signals (and opt-in auto paper orders)

Per session (`daily_step`, after the daily bar is complete): daily analysis, the at-close update of daily
trades, and the daily strategies, whose signals are entered at the next session's open.

A bar that arrives too late to act on (the app was asleep, the source lagged) is still processed, so paper
trades and analysis stay correct, but its signals are stored as missed and raise no alert.
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.config import Settings
from tia.enums import AlertLevel, SignalStatus
from tia.models import Instrument, Signal
from tia.providers.base import Bar
from tia.services import ingestion, paper, pipeline, signals
from tia.services.common import add_alert, get_state, set_state, to_utc
from tia.services.pipeline import Analysis

log = logging.getLogger(__name__)


def auto_paper(session: Session, created: list[Signal], settings: Settings, inst: Instrument) -> None:
    if not settings.auto_paper_trade:
        return
    for sig in created:
        if sig.status == SignalStatus.ACTIVE:
            try:
                paper.place_order_from_signal(session, sig, settings, note="auto")
            except paper.PaperError as e:
                add_alert(session, AlertLevel.WARNING, f"Auto paper order skipped: {inst.symbol}", str(e))


def process_5m_bar(
    session: Session, inst: Instrument, b: Bar, settings: Settings, source: str, late_reason: str | None = None,
) -> Analysis | None:
    bar = {"ts": b.ts, "open": b.open, "high": b.high, "low": b.low, "close": b.close}
    ingestion.upsert_bars(session, inst.id, "5m", [b], source)
    paper.process_bar(session, inst, bar, settings)
    analysis = pipeline.analyze_and_store(session, inst, "5m")
    signals.update_lifecycle(session, inst, bar, analysis.frame.iloc[-1]["trend_state"] if analysis else None)
    if analysis is not None:
        paper.on_bar_close(session, inst, "5m", analysis.frame, b.ts)
        created = signals.run_strategies(session, inst, analysis, "5m", settings, late_reason=late_reason)
        auto_paper(session, created, settings, inst)
    return analysis


def daily_key(inst_id: int) -> str:
    return f"daily_done:{inst_id}"


def daily_step(session: Session, inst: Instrument, settings: Settings, now: datetime) -> int:
    """Process daily bars not yet seen: update daily trades at each close, and run the daily strategies on
    the latest one. Returns the number of signals created."""
    analysis = pipeline.analyze_and_store(session, inst, "1d")
    if analysis is None or analysis.frame.empty:
        return 0
    frame = analysis.frame
    stamps = [to_utc(t) for t in frame["ts"]]
    done_iso = get_state(session, daily_key(inst.id))
    done = datetime.fromisoformat(done_iso) if done_iso else None
    new = [i for i, t in enumerate(stamps) if done is None or t > done]
    if done is None:
        new = new[-1:]  # first run: only the latest close matters
    if not new:
        return 0
    for i in new:
        paper.on_bar_close(session, inst, "1d", frame.iloc[: i + 1], stamps[i])
    created: list[Signal] = []
    if new[-1] == len(frame) - 1:
        day = cal.session_for(inst.market, cal.local_date(inst.market, stamps[-1]))
        late = None
        if day is not None and now >= cal.next_session(inst.market, day.close_utc).open_utc:
            late = "the daily bar was read after the next session had opened"
        created = signals.run_strategies(session, inst, analysis, "1d", settings, late_reason=late)
        auto_paper(session, created, settings, inst)
    set_state(session, daily_key(inst.id), stamps[new[-1]].isoformat())
    return len(created)
