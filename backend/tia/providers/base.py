"""Market data provider interface.

A provider supplies instruments, OHLCV bars and (optionally) option-chain quotes. The ingestion
service owns persistence, de-duplication and retries, so providers only fetch and normalize. Live
providers (Zerodha Kite, IBKR, Alpaca) plug in here later without touching the analysis code.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime

from tia.catalog import InstrumentSpec
from tia.enums import DataSource


@dataclass(frozen=True)
class Bar:
    ts: datetime  # bar open time, UTC, timezone-aware
    open: float
    high: float
    low: float
    close: float
    volume: int


class ProviderError(RuntimeError):
    """A recoverable fetch failure (network, rate limit, upstream outage). The caller retries with backoff."""


class RateLimiter:
    """Minimum spacing between calls, shared by all threads using one provider."""

    def __init__(self, min_interval_s: float) -> None:
        self.min_interval_s = min_interval_s
        self._last = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        if self.min_interval_s <= 0:
            return
        with self._lock:
            delay = self._last + self.min_interval_s - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


class MarketDataProvider(ABC):
    name: str = "base"
    source: DataSource = DataSource.SIMULATED
    min_interval_s: float = 0.0

    def __init__(self) -> None:
        self.limiter = RateLimiter(self.min_interval_s)

    @abstractmethod
    def instruments(self) -> list[InstrumentSpec]:
        """Instruments this provider can serve."""

    @abstractmethod
    def history(self, spec: InstrumentSpec, start: date, end: date) -> list[Bar]:
        """Base-timeframe (5m) bars for the trading days in [start, end], oldest first."""

    @abstractmethod
    def bars_since(self, spec: InstrumentSpec, last_bar: Bar | None, until_utc: datetime) -> list[Bar]:
        """New bars after `last_bar` whose period has completed by `until_utc` (live polling)."""
