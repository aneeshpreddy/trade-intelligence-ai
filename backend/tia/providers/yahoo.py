"""Yahoo Finance provider (free, unofficial, no account) via the `yfinance` package.

What Yahoo serves (measured 2026-12): daily bars for decades, 1h for the last 730 days, 5m for the
last 60 days, US option chains (not Indian ones). NSE index bars have zero intraday volume.

Normalization rules, applied to every download:
* timestamps become UTC bar-open times; daily bars are stamped at the session open, like the rest of
  the app;
* intraday bars outside the regular session window (e.g. NSE Muhurat evening sessions) are dropped;
* high/low are widened to contain open/close when Yahoo reports inconsistent values (counted);
* bars whose period has not ended (+ a grace period) are dropped, so a forming bar is never stored.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd

from tia import market_calendar as cal
from tia.catalog import CATALOG, InstrumentSpec
from tia.enums import DataSource
from tia.providers.base import Bar, MarketDataProvider, ProviderError

log = logging.getLogger(__name__)

INTERVAL_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}
# How far back Yahoo serves each interval; the period string asks for the maximum.
FULL_PERIOD = {"1d": "max", "1h": "730d", "5m": "60d", "15m": "60d", "1m": "7d"}
MAX_LOOKBACK_DAYS = {"1h": 725, "5m": 58, "15m": 58, "1m": 6}

SPECIAL_TICKERS = {
    ("NSE", "NIFTY"): "^NSEI", ("NSE", "BANKNIFTY"): "^NSEBANK", ("NSE", "NIFTYNXT50"): "^NSMIDCP",
    ("NSE", "FINNIFTY"): "NIFTY_FIN_SERVICE.NS",
}

Downloader = Callable[..., pd.DataFrame]


def yahoo_ticker(symbol: str, exchange: str) -> str:
    """NSE stocks get `.NS`; NSE indices map to Yahoo's index tickers; US symbols are unchanged."""
    special = SPECIAL_TICKERS.get((exchange, symbol))
    if special:
        return special
    return f"{symbol}.NS" if exchange == "NSE" else symbol


def _default_downloader(ticker: str, **kwargs: Any) -> pd.DataFrame:
    try:
        import yfinance as yf
    except ImportError as e:  # pragma: no cover - optional dependency
        raise ProviderError("The yfinance package is missing: run `uv sync` in backend/") from e
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # it logs failures instead of raising
    out = yf.download(ticker, progress=False, auto_adjust=False, multi_level_index=False, threads=False, **kwargs)
    return out if out is not None else pd.DataFrame()


@dataclass
class FetchStats:
    received: int = 0
    dropped_outside_session: int = 0
    dropped_incomplete: int = 0
    dropped_invalid: int = 0
    repaired_high_low: int = 0
    unscheduled_days: list[str] = field(default_factory=list)  # daily bars on days our calendar calls closed

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v}


def _window(market: str, d: date) -> tuple[datetime, datetime]:
    """Regular-hours window of a local date in UTC, whether or not the calendar lists it as a session."""
    tz, o, c = cal.SESSIONS[market]
    return (datetime.combine(d, o, tz).astimezone(UTC), datetime.combine(d, c, tz).astimezone(UTC))


def bar_end(market: str, ts: datetime, interval: str) -> datetime:
    """When a bar's period ends: the session close for daily bars and for a session's last (short) bar."""
    d = cal.local_date(market, ts)
    close = _window(market, d)[1]
    s = cal.session_for(market, d)
    if s is not None:
        close = s.close_utc  # covers early closes
    if interval == "1d":
        return close
    return min(ts + timedelta(minutes=INTERVAL_MINUTES[interval]), close)


def normalize(
    raw: pd.DataFrame, market: str, interval: str, now: datetime | None = None, grace_s: float = 30.0,
) -> tuple[pd.DataFrame, FetchStats]:
    """yfinance frame -> DataFrame(ts UTC, open, high, low, close, volume) of completed, in-session bars."""
    stats = FetchStats()
    cols = ["ts", "open", "high", "low", "close", "volume"]
    if raw is None or raw.empty:
        return pd.DataFrame(columns=cols), stats
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(-1)
    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    stats.received = len(df)
    tz = cal.SESSIONS[market][0]
    idx = pd.DatetimeIndex(df.index)

    if interval == "1d":
        days = [pd.Timestamp(t).date() for t in (idx.tz_convert(tz) if idx.tz is not None else idx)]
        stamps = []
        for d in days:
            s = cal.session_for(market, d)
            if s is None:
                stats.unscheduled_days.append(d.isoformat())
                stamps.append(_window(market, d)[0])
            else:
                stamps.append(s.open_utc)
        ts = pd.DatetimeIndex(stamps)
    else:
        local = idx.tz_localize(tz) if idx.tz is None else idx.tz_convert(tz)
        ts = local.tz_convert(UTC)

    out = pd.DataFrame({
        "ts": ts,
        "open": pd.to_numeric(df.get("open"), errors="coerce").to_numpy(float),
        "high": pd.to_numeric(df.get("high"), errors="coerce").to_numpy(float),
        "low": pd.to_numeric(df.get("low"), errors="coerce").to_numpy(float),
        "close": pd.to_numeric(df.get("close"), errors="coerce").to_numpy(float),
        "volume": pd.to_numeric(df["volume"], errors="coerce").fillna(0).to_numpy(float) if "volume" in df else 0.0,
    })
    ohlc = out[["open", "high", "low", "close"]]
    invalid = ohlc.isna().any(axis=1) | (ohlc <= 0).any(axis=1)
    stats.dropped_invalid = int(invalid.sum())
    out = out[~invalid]

    if interval != "1d":
        tz_open, tz_close = cal.SESSIONS[market][1], cal.SESSIONS[market][2]
        lt = out["ts"].dt.tz_convert(tz)
        minutes = lt.dt.hour * 60 + lt.dt.minute
        inside = (minutes >= _minutes(tz_open)) & (minutes < _minutes(tz_close))
        stats.dropped_outside_session = int((~inside).sum())
        out = out[inside]

    hi = out[["open", "high", "low", "close"]].max(axis=1)
    lo = out[["open", "high", "low", "close"]].min(axis=1)
    repaired = (hi > out["high"] + 1e-9) | (lo < out["low"] - 1e-9)
    stats.repaired_high_low = int(repaired.sum())
    out = out.assign(high=hi, low=lo)

    if now is not None:
        ends = [bar_end(market, t.to_pydatetime(), interval) for t in out["ts"]]
        done = np.array([e + timedelta(seconds=grace_s) <= now for e in ends], dtype=bool)
        stats.dropped_incomplete = int((~done).sum())
        out = out[done]

    out = out.sort_values("ts").drop_duplicates("ts", keep="last").reset_index(drop=True)
    out["volume"] = out["volume"].round().astype("int64")
    return out, stats


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def to_bars(frame: pd.DataFrame) -> list[Bar]:
    return [
        Bar(pd.Timestamp(r.ts).to_pydatetime(), float(r.open), float(r.high), float(r.low), float(r.close), int(r.volume))
        for r in frame.itertuples(index=False)
    ]


class YahooProvider(MarketDataProvider):
    name = "yahoo"
    source = DataSource.LIVE
    min_interval_s = 0.5  # be polite: Yahoo throttles bursts

    def __init__(self, downloader: Downloader | None = None, grace_s: float = 30.0) -> None:
        super().__init__()
        self.download = downloader or _default_downloader
        self.grace_s = grace_s

    def instruments(self) -> list[InstrumentSpec]:
        return list(CATALOG)

    def fetch(
        self, symbol: str, exchange: str, market: str, interval: str, *, since: datetime | None = None,
        now: datetime | None = None,
    ) -> tuple[pd.DataFrame, FetchStats]:
        """Completed bars of `interval`. With `since`, only what is needed to cover the gap (re-fetching the
        last stored bar so a late correction is picked up); without it, the longest history Yahoo serves."""
        now = now or datetime.now(UTC)
        kwargs: dict[str, Any] = {"interval": interval}
        lookback = MAX_LOOKBACK_DAYS.get(interval)
        if since is None or (lookback is not None and (now - since).days >= lookback):
            kwargs["period"] = FULL_PERIOD[interval]
        else:
            kwargs["start"] = (since - timedelta(days=1)).date()
        ticker = yahoo_ticker(symbol, exchange)
        self.limiter.wait()
        try:
            raw = self.download(ticker, **kwargs)
        except ProviderError:
            raise
        except Exception as e:  # network, JSON, rate limit: all retryable
            raise ProviderError(f"Yahoo download failed for {ticker} {interval}: {e!r}"[:300]) from e
        frame, stats = normalize(raw, market, interval, now=now, grace_s=self.grace_s)
        if since is not None:
            frame = frame[frame["ts"] >= pd.Timestamp(since)].reset_index(drop=True)
        return frame, stats

    # -- MarketDataProvider interface (5m base timeframe) ---------------------------------------------
    def history(self, spec: InstrumentSpec, start: date, end: date) -> list[Bar]:
        frame, _ = self.fetch(spec.symbol, spec.exchange, spec.market, "5m")
        lo = _window(spec.market, start)[0]
        hi = _window(spec.market, end)[1]
        return to_bars(frame[(frame["ts"] >= pd.Timestamp(lo)) & (frame["ts"] < pd.Timestamp(hi))])

    def bars_since(self, spec: InstrumentSpec, last_bar: Bar | None, until_utc: datetime) -> list[Bar]:
        since = last_bar.ts if last_bar else None
        frame, _ = self.fetch(spec.symbol, spec.exchange, spec.market, "5m", since=since, now=until_utc)
        if last_bar is not None:
            frame = frame[frame["ts"] > pd.Timestamp(last_bar.ts)]
        return to_bars(frame)
