"""Zerodha Kite Connect: real NSE prices and option chains through the user's own API key (read-only).

Kite Connect's market data (historical candles, quotes) needs the paid Connect plan; the free Personal
plan has none. No order is ever sent: this module only calls the session, profile, instruments,
historical and quote endpoints.

Login (once a day; Kite access tokens expire at 6 AM IST): the user opens `login_url`, logs in on Zerodha's
site, and Kite redirects to the app's local callback with a `request_token`, which `create_session`
exchanges, signed with the API secret, for an access token.

Bars go through the same `normalize` as Yahoo's: UTC bar-open times, daily bars at the session open,
in-session bars only, and no bar whose period has not ended.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import pandas as pd

from tia import market_calendar as cal
from tia.catalog import CATALOG, InstrumentSpec
from tia.enums import DataSource
from tia.options.black_scholes import implied_vol
from tia.options.chain import time_to_expiry
from tia.providers.base import Bar, MarketDataProvider, ProviderError, RateLimiter
from tia.providers.yahoo import FetchStats, _window, normalize, to_bars
from tia.providers.yahoo_options import RealQuote, select_expiries

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)  # request lines would add noise to the log

API = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"

KITE_INTERVAL = {"5m": "5minute", "15m": "15minute", "1h": "60minute", "1d": "day"}
CHUNK_DAYS = {"5m": 60, "15m": 60, "1h": 365, "1d": 2000}  # per request, inside Kite's caps
FULL_DAYS = {"5m": 60, "15m": 60, "1h": 365, "1d": 2000}  # a first fetch (the archive keeps older bars)
INDEX_SYMBOLS = {  # Kite's trading symbols for the indices
    "NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK", "NIFTYNXT50": "NIFTY NEXT 50", "FINNIFTY": "NIFTY FIN SERVICE",
}
STRIKE_BAND = 0.07  # NSE chains: strikes within ±7% of spot (NIFTY strikes are 50 points apart)
QUOTE_CHUNK = 200
IST = cal.SESSIONS["IN"][0]
# Seconds between calls: historical 3/s, quote 1/s (Kite's limits); tests set them to zero
RATE_LIMITS = {"historical": 0.35, "quote": 1.05, "other": 0.12}


class KiteError(ProviderError):
    """A Kite Connect call failed (network, rate limit, upstream error)."""


class KiteSessionExpired(KiteError):
    """The access token is missing, expired or revoked: log in again."""


class KitePermissionError(KiteError):
    """The API key has no access to this data (e.g. the Personal plan has no market data)."""


def login_url(api_key: str, state: str | None = None) -> str:
    params = {"v": "3", "api_key": api_key}
    if state:
        params["redirect_params"] = urlencode({"state": state})
    return f"{LOGIN}?{urlencode(params)}"


def checksum(api_key: str, request_token: str, api_secret: str) -> str:
    return hashlib.sha256((api_key + request_token + api_secret).encode()).hexdigest()


def token_expiry(login_at: datetime) -> datetime:
    """Kite access tokens are valid until 6 AM IST the next morning."""
    local = login_at.astimezone(IST)
    six = local.replace(hour=6, minute=0, second=0, microsecond=0)
    if local >= six:
        six += timedelta(days=1)
    return six.astimezone(UTC)


class KiteClient:
    def __init__(self, api_key: str, access_token: str | None = None, transport: httpx.BaseTransport | None = None,
                 on_expired: Callable[[], None] | None = None) -> None:
        self.api_key = api_key
        self.access_token = access_token
        self.on_expired = on_expired
        self.http = httpx.Client(base_url=API, timeout=20.0, transport=transport, headers={"X-Kite-Version": "3"})
        self.hist_limit = RateLimiter(RATE_LIMITS["historical"])
        self.quote_limit = RateLimiter(RATE_LIMITS["quote"])
        self.other_limit = RateLimiter(RATE_LIMITS["other"])

    def _auth(self) -> dict[str, str]:
        if not self.access_token:
            raise KiteSessionExpired("Not logged in to Zerodha")
        return {"Authorization": f"token {self.api_key}:{self.access_token}"}

    def _call(self, method: str, path: str, limiter: RateLimiter, auth: bool = True, **kw: Any) -> httpx.Response:
        headers = self._auth() if auth else {}
        limiter.wait()
        try:
            res = self.http.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise KiteError(f"Zerodha unreachable: {type(e).__name__}") from e
        if res.status_code < 400:
            return res
        try:
            body = res.json()
        except ValueError:
            body = {}
        kind, msg = body.get("error_type", ""), body.get("message") or res.reason_phrase
        if kind == "TokenException" or (res.status_code == 403 and not kind):
            self.access_token = None
            if self.on_expired:
                self.on_expired()
            raise KiteSessionExpired(f"Zerodha session expired: {msg}")
        if kind == "PermissionException":
            raise KitePermissionError(f"Zerodha refused: {msg}")
        if res.status_code == 429:
            raise KiteError("Zerodha rate limit hit")
        raise KiteError(f"Zerodha error {res.status_code} {kind}: {msg}"[:300])

    def _data(self, res: httpx.Response) -> Any:
        try:
            body = res.json()
        except ValueError as e:
            raise KiteError("Zerodha sent an unreadable response") from e
        if body.get("status") != "success":
            raise KiteError(f"Zerodha error: {body.get('message')}"[:300])
        return body.get("data")

    # -- session -------------------------------------------------------------------------------------
    def create_session(self, request_token: str, api_secret: str) -> dict[str, Any]:
        res = self._call("POST", "/session/token", self.other_limit, auth=False, data={
            "api_key": self.api_key, "request_token": request_token,
            "checksum": checksum(self.api_key, request_token, api_secret),
        })
        data = self._data(res)
        self.access_token = data["access_token"]
        return dict(data)

    def profile(self) -> dict[str, Any]:
        return dict(self._data(self._call("GET", "/user/profile", self.other_limit)))

    # -- market data ---------------------------------------------------------------------------------
    def instruments(self, exchange: str) -> list[dict[str, str]]:
        res = self._call("GET", f"/instruments/{exchange}", self.other_limit)
        return list(csv.DictReader(io.StringIO(res.text)))

    def historical(self, token: int, interval: str, start: datetime, end: datetime) -> list[list[Any]]:
        fmt = "%Y-%m-%d %H:%M:%S"
        res = self._call("GET", f"/instruments/historical/{token}/{interval}", self.hist_limit, params={
            "from": start.astimezone(IST).strftime(fmt), "to": end.astimezone(IST).strftime(fmt),
        })
        return list(self._data(res).get("candles") or [])

    def quote(self, keys: list[str]) -> dict[str, Any]:
        if not keys:
            return {}
        return dict(self._data(self._call("GET", "/quote", self.quote_limit, params=[("i", k) for k in keys])) or {})


def candles_frame(candles: list[list[Any]]) -> pd.DataFrame:
    """Kite candles [ts, open, high, low, close, volume(, oi)] -> a frame indexed by aware timestamps."""
    if not candles:
        return pd.DataFrame()
    idx = pd.to_datetime([c[0] for c in candles], utc=True, format="ISO8601")
    return pd.DataFrame(
        {"open": [c[1] for c in candles], "high": [c[2] for c in candles], "low": [c[3] for c in candles],
         "close": [c[4] for c in candles], "volume": [c[5] if len(c) > 5 else 0 for c in candles]},
        index=idx,
    )


class KiteProvider(MarketDataProvider):
    """Same interface as YahooProvider (`fetch`, `bars_since`, `history`, `grace_s`), for NSE instruments."""

    name = "zerodha"
    source = DataSource.LIVE

    def __init__(self, client: KiteClient, grace_s: float = 20.0) -> None:
        super().__init__()
        self.client = client
        self.grace_s = grace_s
        self._lock = threading.Lock()
        self._dumps: dict[str, tuple[date, list[dict[str, str]]]] = {}

    def instruments(self) -> list[InstrumentSpec]:
        return [s for s in CATALOG if s.exchange == "NSE"]

    def dump(self, exchange: str, today: date) -> list[dict[str, str]]:
        """Kite's instrument list for an exchange, fetched once a day."""
        with self._lock:
            cached = self._dumps.get(exchange)
            if cached and cached[0] == today:
                return cached[1]
        rows = self.client.instruments(exchange)
        with self._lock:
            self._dumps[exchange] = (today, rows)
        return rows

    def token_for(self, symbol: str, today: date) -> int:
        trading = INDEX_SYMBOLS.get(symbol, symbol)
        for r in self.dump("NSE", today):
            if r.get("tradingsymbol") == trading and r.get("exchange", "NSE") == "NSE":
                return int(r["instrument_token"])
        raise KiteError(f"{symbol} is not in Zerodha's NSE instrument list")

    def fetch(
        self, symbol: str, exchange: str, market: str, interval: str, *, since: datetime | None = None,
        now: datetime | None = None,
    ) -> tuple[pd.DataFrame, FetchStats]:
        if market != "IN":
            raise KiteError("Zerodha serves NSE instruments only here")
        now = now or datetime.now(UTC)
        token = self.token_for(symbol, cal.local_date("IN", now))
        start = since - timedelta(days=1) if since is not None else now - timedelta(days=FULL_DAYS[interval])
        candles: list[list[Any]] = []
        cur = start
        while cur < now:
            end = min(cur + timedelta(days=CHUNK_DAYS[interval]), now)
            candles += self.client.historical(token, KITE_INTERVAL[interval], cur, end)
            cur = end
        frame, stats = normalize(candles_frame(candles), market, interval, now=now, grace_s=self.grace_s)
        if since is not None:
            frame = frame[frame["ts"] >= pd.Timestamp(since)].reset_index(drop=True)
        return frame, stats

    def history(self, spec: InstrumentSpec, start: date, end: date) -> list[Bar]:
        frame, _ = self.fetch(spec.symbol, spec.exchange, spec.market, "5m")
        lo, hi = _window(spec.market, start)[0], _window(spec.market, end)[1]
        return to_bars(frame[(frame["ts"] >= pd.Timestamp(lo)) & (frame["ts"] < pd.Timestamp(hi))])

    def bars_since(self, spec: InstrumentSpec, last_bar: Bar | None, until_utc: datetime) -> list[Bar]:
        since = last_bar.ts if last_bar else None
        frame, _ = self.fetch(spec.symbol, spec.exchange, spec.market, "5m", since=since, now=until_utc)
        if last_bar is not None:
            frame = frame[frame["ts"] > pd.Timestamp(last_bar.ts)]
        return to_bars(frame)

    # -- option chains -------------------------------------------------------------------------------
    def option_chain(
        self, symbol: str, now: datetime, rate: float, spot_hint: float,
    ) -> tuple[float, int | None, list[RealQuote]]:
        """(spot, lot size, quotes) for the nearest expiries and strikes within ±7% of spot. The implied
        volatility is solved from each option's price (mid when two-sided, else last)."""
        today = cal.local_date("IN", now)
        opts = [r for r in self.dump("NFO", today)
                if r.get("name") == symbol and r.get("instrument_type") in ("CE", "PE") and r.get("expiry")]
        if not opts:
            return spot_hint, None, []
        und = f"NSE:{INDEX_SYMBOLS.get(symbol, symbol)}"
        spot = float((self.client.quote([und]).get(und) or {}).get("last_price") or spot_hint)
        picks = set(select_expiries(sorted({date.fromisoformat(r["expiry"]) for r in opts}), today))
        chosen = [r for r in opts if date.fromisoformat(r["expiry"]) in picks
                  and abs(float(r["strike"]) / spot - 1) <= STRIKE_BAND + 1e-9]
        nearest = min(picks) if picks else None
        lot = next((int(float(r["lot_size"])) for r in opts if nearest and date.fromisoformat(r["expiry"]) == nearest), None)
        keys = [f"NFO:{r['tradingsymbol']}" for r in chosen]
        data: dict[str, Any] = {}
        for i in range(0, len(keys), QUOTE_CHUNK):
            data.update(self.client.quote(keys[i:i + QUOTE_CHUNK]))
        quotes = []
        for r, key in zip(chosen, keys, strict=True):
            q = data.get(key)
            if not q:
                continue
            depth = q.get("depth") or {}
            bid = float(((depth.get("buy") or [{}])[0]).get("price") or 0)
            ask = float(((depth.get("sell") or [{}])[0]).get("price") or 0)
            exp, strike, typ = date.fromisoformat(r["expiry"]), float(r["strike"]), r["instrument_type"]
            rq = RealQuote(exp, strike, typ, float(q.get("last_price") or 0), bid, ask, int(q.get("volume") or 0),
                           int(q.get("oi") or 0), 0.0)
            if rq.price <= 0:
                continue
            iv = implied_vol(rq.price, spot, strike, time_to_expiry(now, exp, "IN"), rate, typ == "CE")
            if iv is None:
                continue
            quotes.append(RealQuote(exp, strike, typ, rq.last, bid, ask, rq.volume, rq.open_interest, iv))
        return spot, lot, quotes
