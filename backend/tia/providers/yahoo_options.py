"""Real US option chains from Yahoo Finance (delayed; Yahoo has no Indian option chains).

Only a few expiries are kept (the two nearest, the first at least a week out, the first at least four
weeks out) and strikes within ±15% of spot, which covers what the app uses: the chain view and the
defined-risk spread idea on signals. Greeks are computed with the app's Black-Scholes code from Yahoo's
implied volatility.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd

from tia.providers.base import ProviderError

log = logging.getLogger(__name__)

STRIKE_BAND = 0.15


@dataclass(frozen=True)
class RealQuote:
    expiry: date
    strike: float
    option_type: str  # CE (call) / PE (put), as in the rest of the app
    last: float
    bid: float
    ask: float
    volume: int
    open_interest: int
    iv: float  # Yahoo's implied volatility (may be unreliable deep in the money)

    @property
    def price(self) -> float:
        """Mid when there is a two-sided quote, else the last trade."""
        if self.bid > 0 and self.ask >= self.bid:
            return (self.bid + self.ask) / 2
        return self.last


# A ticker object like yfinance.Ticker: `.options` (expiry strings) and `.option_chain(expiry)`.
TickerFactory = Callable[[str], Any]


def _default_ticker(symbol: str) -> Any:
    import yfinance as yf

    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    return yf.Ticker(symbol)


def select_expiries(expiries: list[date], today: date) -> list[date]:
    future = sorted(e for e in expiries if e >= today)
    picks = future[:2]
    for days in (7, 28):
        e = next((x for x in future if (x - today).days >= days), None)
        if e is not None:
            picks.append(e)
    return sorted(set(picks))


def _num(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f == f else default  # NaN -> default


def fetch_us_chain(symbol: str, today: date, ticker_factory: TickerFactory | None = None) -> tuple[float | None, list[RealQuote]]:
    """(spot, quotes) for the selected expiries. Raises ProviderError when Yahoo fails."""
    try:
        tk = (ticker_factory or _default_ticker)(symbol)
        expiries = [date.fromisoformat(e) for e in tk.options]
        quotes: list[RealQuote] = []
        spot: float | None = None
        for exp in select_expiries(expiries, today):
            oc = tk.option_chain(exp.isoformat())
            und = getattr(oc, "underlying", None) or {}
            spot = spot or _num(und.get("regularMarketPrice"), 0.0) or None
            for frame, typ in ((oc.calls, "CE"), (oc.puts, "PE")):
                if frame is None or len(frame) == 0:
                    continue
                for r in pd.DataFrame(frame).to_dict("records"):
                    strike = _num(r.get("strike"))
                    if strike <= 0:
                        continue
                    quotes.append(RealQuote(
                        exp, strike, typ, _num(r.get("lastPrice")), _num(r.get("bid")), _num(r.get("ask")),
                        int(_num(r.get("volume"))), int(_num(r.get("openInterest"))), _num(r.get("impliedVolatility")),
                    ))
    except ProviderError:
        raise
    except Exception as e:  # network, JSON, rate limit
        raise ProviderError(f"Yahoo option chain failed for {symbol}: {e!r}"[:300]) from e
    if spot:
        quotes = [q for q in quotes if abs(q.strike / spot - 1) <= STRIKE_BAND + 1e-9]
    return spot, quotes
