"""Analysis pipeline: bars -> indicators, candlestick patterns and market state in the database.

Incremental mode (live): analyse only the most recent WINDOW bars (enough for EMA200 to converge) and
write rows from the last stored bar onwards. Full mode (seeding/imports): analyse and write everything.
Pattern confirmations are filled in once the following bar exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd
from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from tia.analytics.analyze import analyze_frame
from tia.analytics.indicators import CALC_VERSION, INDICATOR_COLUMNS
from tia.analytics.market_state import STATE_VERSION
from tia.analytics.patterns import PATTERN_VERSION, confirmation
from tia.models import CandlestickPattern, Instrument, MarketState, TechnicalIndicator
from tia.services.common import clean, load_bars, to_utc
from tia.types import utcnow

WINDOW = 1000
STATE_COLUMNS = ["trend_state", "momentum", "volatility", "trend_score", "momentum_score", "volatility_pct"]


@dataclass
class Analysis:
    frame: pd.DataFrame
    patterns: pd.DataFrame

    def patterns_by_pos(self) -> dict[int, list[dict[str, Any]]]:
        return patterns_by_pos(self.patterns)


def patterns_by_pos(patterns: pd.DataFrame) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    for rec in patterns.to_dict("records"):
        out.setdefault(int(rec["pos"]), []).append(rec)
    return out


def _last_stored_ts(session: Session, inst_id: int, tf: str) -> datetime | None:
    return session.scalar(
        select(TechnicalIndicator.ts).where(TechnicalIndicator.instrument_id == inst_id, TechnicalIndicator.timeframe == tf)
        .order_by(TechnicalIndicator.ts.desc()).limit(1)
    )


def analyze_and_store(session: Session, inst: Instrument, timeframe: str, full: bool = False) -> Analysis | None:
    bars = load_bars(session, inst.id, timeframe, limit=None if full else WINDOW)
    if len(bars) < 2:
        return None
    frame, pats = analyze_frame(bars, inst.market, timeframe)
    last = None if full else _last_stored_ts(session, inst.id, timeframe)
    start_pos = _start_pos(frame["ts"], last)
    new = frame.iloc[start_pos:]
    now = utcnow()

    ind_rows = []
    state_rows = []
    for rec in new.to_dict("records"):
        ts = to_utc(rec["ts"])
        ind_rows.append({
            "instrument_id": inst.id, "timeframe": timeframe, "ts": ts, "calc_version": CALC_VERSION,
            "calculated_at": now, **{c: clean(rec[c]) for c in INDICATOR_COLUMNS},
        })
        state_rows.append({
            "instrument_id": inst.id, "timeframe": timeframe, "ts": ts, "calc_version": STATE_VERSION,
            **{c: clean(rec[c]) for c in STATE_COLUMNS},
        })
    _upsert(session, TechnicalIndicator, ind_rows, [*INDICATOR_COLUMNS, "calc_version", "calculated_at"])
    _upsert(session, MarketState, state_rows, [*STATE_COLUMNS, "calc_version"])

    # Patterns detected on new bars
    new_pats = pats[pats["pos"] >= start_pos]
    highs, lows, closes = (frame[k].to_numpy(float) for k in ("high", "low", "close"))
    pat_rows = []
    for rec in new_pats.to_dict("records"):
        pos = int(rec["pos"])
        conf = confirmation(rec["direction"], highs[pos], lows[pos], closes[pos + 1]) if pos + 1 < len(frame) else None
        pat_rows.append({
            "instrument_id": inst.id, "timeframe": timeframe, "ts": to_utc(frame["ts"].iloc[pos]),
            "pattern_name": rec["pattern_name"], "direction": rec["direction"],
            "strength_score": float(rec["strength_score"]), "confirmed": conf, "calc_version": PATTERN_VERSION,
        })
    _upsert(session, CandlestickPattern, pat_rows, ["direction", "strength_score", "confirmed", "calc_version"],
            keys=["instrument_id", "timeframe", "ts", "pattern_name"])

    # Confirm patterns that were waiting for this bar
    if not full and start_pos > 0:
        _confirm_pending(session, inst.id, timeframe, frame)
    return Analysis(frame, pats)


def _start_pos(ts: pd.Series, last: datetime | None) -> int:
    if last is None:
        return 0
    last_ts = pd.Timestamp(last)
    last_ts = last_ts.tz_convert("UTC") if last_ts.tzinfo else last_ts.tz_localize("UTC")
    # Rewrite the last stored bar too (it may have been a partial aggregate)
    return int((ts < last_ts).sum())


def _confirm_pending(session: Session, inst_id: int, tf: str, frame: pd.DataFrame) -> None:
    pending = session.scalars(
        select(CandlestickPattern).where(
            CandlestickPattern.instrument_id == inst_id, CandlestickPattern.timeframe == tf,
            CandlestickPattern.confirmed.is_(None), CandlestickPattern.direction != "NEUTRAL",
        )
    ).all()
    if not pending:
        return
    pos_of = {pd.Timestamp(t): i for i, t in enumerate(frame["ts"])}
    for p in pending:
        i = pos_of.get(pd.Timestamp(p.ts))
        if i is None or i + 1 >= len(frame):
            continue
        r, nxt = frame.iloc[i], frame.iloc[i + 1]
        session.execute(
            update(CandlestickPattern).where(CandlestickPattern.id == p.id)
            .values(confirmed=confirmation(p.direction, float(r.high), float(r.low), float(nxt.close)))
        )


def _upsert(session: Session, model: Any, rows: list[dict[str, Any]], update_cols: list[str],
            keys: list[str] | None = None) -> None:
    if not rows:
        return
    keys = keys or ["instrument_id", "timeframe", "ts"]
    stmt = sqlite_insert(model)
    stmt = stmt.on_conflict_do_update(index_elements=keys, set_={c: getattr(stmt.excluded, c) for c in update_cols})
    for i in range(0, len(rows), 3000):
        session.execute(stmt, rows[i : i + 3000])
