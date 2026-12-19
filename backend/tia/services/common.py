"""Small helpers shared by the services: alerts, runtime state, instrument info, bar loading."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import BigInteger, DateTime, select, type_coerce
from sqlalchemy.orm import Session

from tia.models import Alert, AppState, Instrument, MarketPrice
from tia.strategies.base import InstrumentInfo
from tia.types import SCALE, utcnow


def add_alert(
    session: Session, level: str, title: str, body: str, ref_type: str | None = None, ref_id: int | None = None,
    notify: bool = False,
) -> Alert:
    a = Alert(level=level, title=title, body=body, ref_type=ref_type, ref_id=ref_id, notify=notify)
    session.add(a)
    return a


def get_state(session: Session, key: str, default: Any = None) -> Any:
    row = session.get(AppState, key)
    return row.value if row else default


def set_state(session: Session, key: str, value: Any) -> None:
    row = session.get(AppState, key)
    if row is None:
        session.add(AppState(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()


def instrument_info(inst: Instrument) -> InstrumentInfo:
    return InstrumentInfo(
        id=inst.id, symbol=inst.symbol, market=inst.market, currency=inst.currency, lot_size=inst.lot_size,
        tick_size=float(inst.tick_size), data_feed=inst.data_feed,
    )


def load_bars(
    session: Session, instrument_id: int, timeframe: str, limit: int | None = None,
    start: datetime | None = None, end: datetime | None = None,
) -> pd.DataFrame:
    """Bars as floats, oldest first. Reads the raw scaled integers for speed (no Decimal per value)."""
    t = MarketPrice.__table__.c
    cols: list[Any] = [
        type_coerce(t.ts, DateTime).label("ts"),
        *(type_coerce(getattr(t, k), BigInteger).label(k) for k in ("open", "high", "low", "close")),
        t.volume,
    ]
    q = select(*cols).where(t.instrument_id == instrument_id, t.timeframe == timeframe)
    if start is not None:
        q = q.where(t.ts >= to_utc(start))  # the column type converts aware UTC to stored naive
    if end is not None:
        q = q.where(t.ts <= to_utc(end))
    q = q.order_by(t.ts.desc()).limit(limit) if limit else q.order_by(t.ts)
    rows = session.execute(q).all()
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    if limit:
        df = df.iloc[::-1].reset_index(drop=True)
    df["ts"] = pd.to_datetime(df["ts"]).dt.tz_localize("UTC") if len(df) else pd.Series([], dtype="datetime64[ns, UTC]")
    for k in ("open", "high", "low", "close"):
        df[k] = df[k].astype(float) / SCALE
    df["volume"] = df["volume"].astype(float)
    return df


def _naive(dt: datetime) -> datetime:
    """Aware -> naive UTC (the DB stores naive UTC). Naive input is assumed to be UTC already."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).replace(tzinfo=None)


def clean(v: Any) -> Any:
    """NaN/inf -> None and NumPy scalars -> Python, for DB rows and JSON."""
    if isinstance(v, (np.floating, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, np.bool_):
        return bool(v)
    return v


def to_utc(ts: Any) -> datetime:
    t = pd.Timestamp(ts)
    t = t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")
    return t.to_pydatetime()
