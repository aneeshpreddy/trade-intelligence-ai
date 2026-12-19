"""Ingestion: instruments, idempotent bar storage, timeframe aggregation and historical imports.

Every fetch is recorded in `ingestion_runs`. Bars are inserted with ON CONFLICT DO NOTHING on
(instrument, timeframe, ts), so re-running an import or re-polling a provider never duplicates rows.
Higher timeframes (15m, 1h, 1d) are aggregated from 5m bars per exchange session and upserted, so a
partially formed bar is refreshed as new 5m bars arrive.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.catalog import CATALOG, InstrumentSpec, spec_for
from tia.config import Settings
from tia.enums import DataSource
from tia.models import IngestionRun, Instrument, MarketPrice
from tia.providers.base import Bar, MarketDataProvider
from tia.services.common import load_bars
from tia.types import to_decimal, utcnow

log = logging.getLogger(__name__)

AGG_MINUTES = {"15m": 15, "1h": 60}


# -- instruments -------------------------------------------------------------------------------------
def ensure_instruments(session: Session, settings: Settings) -> None:
    """Create simulated instruments for the catalog; active = on the watchlist."""
    existing = {
        (i.exchange, i.symbol): i
        for i in session.scalars(select(Instrument).where(Instrument.data_feed == DataSource.SIMULATED))
    }
    wl = set(settings.watchlist)
    for s in CATALOG:
        inst = existing.get((s.exchange, s.symbol))
        if inst is None:
            session.add(instrument_from_spec(s, DataSource.SIMULATED, s.key in wl))
        else:
            inst.is_active = s.key in wl
    session.flush()


def instrument_from_spec(s: InstrumentSpec, feed: str, active: bool) -> Instrument:
    return Instrument(
        symbol=s.symbol, name=s.name, exchange=s.exchange, market=s.market, instrument_type=s.instrument_type,
        currency=s.currency, timezone=s.timezone, lot_size=s.lot_size, tick_size=to_decimal(s.tick_size),
        has_derivatives=True, data_feed=feed, is_active=active,
    )


# -- bars --------------------------------------------------------------------------------------------
def upsert_bars(
    session: Session, instrument_id: int, timeframe: str, bars: Iterable[Bar], source: str,
    run_id: int | None = None, update: bool = False,
) -> int:
    rows = [
        {
            "instrument_id": instrument_id, "timeframe": timeframe, "ts": b.ts, "open": b.open, "high": b.high,
            "low": b.low, "close": b.close, "volume": int(b.volume), "source": source, "ingestion_run_id": run_id,
        }
        for b in bars
    ]
    if not rows:
        return 0
    before = _count(session, instrument_id, timeframe)
    stmt = sqlite_insert(MarketPrice)
    if update:
        stmt = stmt.on_conflict_do_update(
            index_elements=["instrument_id", "timeframe", "ts"],
            set_={k: getattr(stmt.excluded, k) for k in ("open", "high", "low", "close", "volume")},
        )
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=["instrument_id", "timeframe", "ts"])
    for i in range(0, len(rows), 5000):
        session.execute(stmt, rows[i : i + 5000])
    return _count(session, instrument_id, timeframe) - before


def _count(session: Session, instrument_id: int, timeframe: str) -> int:
    return session.scalar(
        select(func.count()).select_from(MarketPrice).where(
            MarketPrice.instrument_id == instrument_id, MarketPrice.timeframe == timeframe
        )
    ) or 0


def last_bar(session: Session, instrument_id: int, timeframe: str = "5m") -> Bar | None:
    row = session.scalars(
        select(MarketPrice).where(MarketPrice.instrument_id == instrument_id, MarketPrice.timeframe == timeframe)
        .order_by(MarketPrice.ts.desc()).limit(1)
    ).first()
    if row is None:
        return None
    return Bar(row.ts, float(row.open), float(row.high), float(row.low), float(row.close), int(row.volume))


def aggregate_bars(base: pd.DataFrame, market: str, timeframe: str) -> list[Bar]:
    """Aggregate 5m bars into 15m/1h buckets anchored at the session open, or into daily bars."""
    if base.empty:
        return []
    tz = cal.SESSIONS[market][0]
    local = base["ts"].dt.tz_convert(tz)
    day = local.dt.date
    df = base.assign(day=day)
    if timeframe == "1d":
        keys = ["day"]
    else:
        minutes = AGG_MINUTES[timeframe]
        open_t = cal.SESSIONS[market][1]
        since_open = (local.dt.hour * 60 + local.dt.minute) - (open_t.hour * 60 + open_t.minute)
        df = df.assign(bucket=(since_open // minutes).astype(int))
        keys = ["day", "bucket"]
    g = df.groupby(keys, sort=True)
    agg = g.agg(ts=("ts", "first"), open=("open", "first"), high=("high", "max"), low=("low", "min"),
                close=("close", "last"), volume=("volume", "sum"))
    if timeframe == "1d":
        # Daily bars are stamped at the session open (UTC)
        agg["ts"] = [
            (s.open_utc if (s := cal.session_for(market, d)) else t)
            for d, t in zip(agg.index, agg["ts"], strict=True)
        ]
    return [
        Bar(pd.Timestamp(r.ts).to_pydatetime(), r.open, r.high, r.low, r.close, int(r.volume))
        for r in agg.itertuples(index=False)
    ]


def refresh_aggregates(session: Session, inst: Instrument, since: datetime | None, source: str) -> None:
    """Re-aggregate higher timeframes from 5m bars for the sessions starting at `since` (all if None)."""
    start = None
    if since is not None:
        d = cal.local_date(inst.market, since)
        s = cal.session_for(inst.market, d)
        start = s.open_utc if s else since - timedelta(days=1)
    base = load_bars(session, inst.id, "5m", start=start)
    for tf in ("15m", "1h", "1d"):
        upsert_bars(session, inst.id, tf, aggregate_bars(base, inst.market, tf), source, update=True)


# -- history -----------------------------------------------------------------------------------------
def seed_history(
    session: Session, provider: MarketDataProvider, inst: Instrument, spec: InstrumentSpec, end_utc: datetime,
    days: int,
) -> int:
    """Load `days` trading days of 5m history ending at `end_utc` (only bars completed by then)."""
    run = IngestionRun(provider=provider.name, source=provider.source, kind="HISTORY", instrument_id=inst.id, timeframe="5m")
    session.add(run)
    session.flush()
    try:
        end_day = cal.local_date(spec.market, end_utc)
        days_list = cal.previous_trading_days(spec.market, end_day, days)
        provider.limiter.wait()
        bars = [b for b in provider.history(spec, days_list[0], days_list[-1]) if b.ts + timedelta(minutes=5) <= end_utc]
        run.rows_received = len(bars)
        run.rows_inserted = upsert_bars(session, inst.id, "5m", bars, provider.source, run.id)
        refresh_aggregates(session, inst, None, provider.source)
        run.status = "OK"
        return run.rows_inserted
    except Exception as e:
        run.status, run.error = "FAILED", repr(e)
        raise
    finally:
        run.finished_at = utcnow()


# -- historical imports (CSV / Yahoo) ----------------------------------------------------------------
def historical_instrument(session: Session, symbol: str, exchange: str) -> Instrument:
    """The HISTORICAL-feed twin of an instrument, created on first import."""
    inst = session.scalars(
        select(Instrument).where(Instrument.symbol == symbol, Instrument.exchange == exchange,
                                 Instrument.data_feed == DataSource.HISTORICAL)
    ).first()
    if inst:
        return inst
    spec = spec_for(f"{exchange}:{symbol}")
    if spec:
        inst = instrument_from_spec(spec, DataSource.HISTORICAL, False)
    else:
        market = "IN" if exchange in ("NSE", "BSE") else "US"
        inst = Instrument(
            symbol=symbol, name=symbol, exchange=exchange, market=market, instrument_type="STOCK",
            currency="INR" if market == "IN" else "USD", timezone=str(cal.SESSIONS[market][0]),
            lot_size=1 if market == "US" else 1, tick_size=to_decimal(0.05 if market == "IN" else 0.01),
            has_derivatives=False, data_feed=DataSource.HISTORICAL, is_active=False,
        )
    session.add(inst)
    session.flush()
    return inst


def parse_ohlcv_csv(content: bytes, tz_name: str) -> pd.DataFrame:
    """Accepts columns date|datetime|timestamp, open, high, low, close, volume (case-insensitive).
    Naive timestamps are interpreted in `tz_name` (the exchange timezone)."""
    df = pd.read_csv(io.BytesIO(content))
    df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]
    tcol = next((c for c in ("datetime", "timestamp", "date", "time") if c in df.columns), None)
    if tcol is None:
        raise ValueError("CSV needs a date/datetime/timestamp column")
    if "close" not in df.columns and "adj_close" in df.columns:
        df["close"] = df["adj_close"]
    missing = {"open", "high", "low", "close"} - set(df.columns)
    if missing:
        raise ValueError(f"CSV is missing columns: {sorted(missing)}")
    if "volume" not in df.columns:
        df["volume"] = 0
    ts = pd.to_datetime(df[tcol], utc=False)
    ts = ts.dt.tz_localize(ZoneInfo(tz_name)) if ts.dt.tz is None else ts
    out = pd.DataFrame({
        "ts": ts.dt.tz_convert("UTC"),
        **{k: pd.to_numeric(df[k], errors="coerce") for k in ("open", "high", "low", "close", "volume")},
    }).dropna(subset=["open", "high", "low", "close"])
    bad = (out["high"] < out[["open", "close"]].max(axis=1)) | (out["low"] > out[["open", "close"]].min(axis=1))
    if bad.any():
        raise ValueError(f"{int(bad.sum())} rows have high/low inconsistent with open/close")
    return out.sort_values("ts").drop_duplicates("ts").reset_index(drop=True)


def import_frame(
    session: Session, inst: Instrument, frame: pd.DataFrame, timeframe: str, provider: str, kind: str,
) -> IngestionRun:
    run = IngestionRun(provider=provider, source=DataSource.HISTORICAL, kind=kind, instrument_id=inst.id, timeframe=timeframe)
    session.add(run)
    session.flush()
    if timeframe == "1d":
        # Stamp daily bars at the session open so they line up with aggregated daily bars
        stamps = []
        for t in frame["ts"]:
            d = pd.Timestamp(t).tz_convert(cal.SESSIONS[inst.market][0]).date()
            s = cal.session_for(inst.market, d)
            stamps.append(s.open_utc if s else pd.Timestamp(t).to_pydatetime())
        frame = frame.assign(ts=stamps)
    bars = [
        Bar(pd.Timestamp(r.ts).to_pydatetime().astimezone(UTC), float(r.open), float(r.high), float(r.low),
            float(r.close), int(np.nan_to_num(r.volume)))
        for r in frame.itertuples(index=False)
    ]
    run.rows_received = len(bars)
    run.rows_inserted = upsert_bars(session, inst.id, timeframe, bars, DataSource.HISTORICAL, run.id)
    if timeframe == "5m":
        refresh_aggregates(session, inst, None, DataSource.HISTORICAL)
    run.status, run.finished_at = "OK", utcnow()
    return run


def fetch_yahoo(symbol: str, exchange: str, period: str, interval: str) -> pd.DataFrame:
    """Free Yahoo Finance download (optional `yfinance` extra). NSE symbols get the `.NS` suffix,
    NIFTY/BANKNIFTY map to ^NSEI/^NSEBANK."""
    try:
        import yfinance as yf
    except ImportError as e:  # pragma: no cover - optional dependency
        raise RuntimeError("Install the optional extra: `uv sync --extra yahoo`") from e
    special = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK"}
    ticker = special.get(symbol) or (f"{symbol}.NS" if exchange == "NSE" else symbol)
    raw = yf.download(ticker, period=period, interval=interval, auto_adjust=False, progress=False, multi_level_index=False)
    if raw is None or raw.empty:
        raise RuntimeError(f"Yahoo returned no data for {ticker}")
    raw = raw.reset_index()
    tcol = raw.columns[0]
    ts = pd.to_datetime(raw[tcol])
    tz = cal.SESSIONS["IN" if exchange == "NSE" else "US"][0]
    ts = ts.dt.tz_localize(tz) if ts.dt.tz is None else ts
    return pd.DataFrame({
        "ts": ts.dt.tz_convert("UTC"), "open": raw["Open"], "high": raw["High"], "low": raw["Low"],
        "close": raw["Close"], "volume": raw.get("Volume", 0),
    }).dropna()
