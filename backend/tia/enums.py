"""Enumerations shared by the models, services and API. Stored in the DB as their string values."""

from __future__ import annotations

from enum import StrEnum


class Market(StrEnum):
    IN = "IN"
    US = "US"


class InstrumentType(StrEnum):
    INDEX = "INDEX"
    STOCK = "STOCK"
    ETF = "ETF"
    FUTURE = "FUTURE"
    OPTION = "OPTION"


class DataSource(StrEnum):
    SIMULATED = "SIMULATED"
    HISTORICAL = "HISTORICAL"  # imported from a CSV file
    LIVE = "LIVE"  # real market data from a provider (Yahoo today, a broker later)


REAL_FEEDS = frozenset({DataSource.HISTORICAL, DataSource.LIVE})


def is_real(feed: str | None) -> bool:
    """True for real market data (imported or fetched), False for the simulated market."""
    return feed in REAL_FEEDS


class Timeframe(StrEnum):
    M5 = "5m"
    M15 = "15m"
    H1 = "1h"
    D1 = "1d"


# Timeframes whose analytics (indicators, patterns, market state) are stored by the pipeline.
ANALYZED_TIMEFRAMES = (Timeframe.M5, Timeframe.D1)
BASE_TIMEFRAME = Timeframe.M5


class Direction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class PatternDirection(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


class TrendState(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    SIDEWAYS = "SIDEWAYS"


class Momentum(StrEnum):
    STRONG_UP = "STRONG_UP"
    UP = "UP"
    NEUTRAL = "NEUTRAL"
    DOWN = "DOWN"
    STRONG_DOWN = "STRONG_DOWN"


class Volatility(StrEnum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"


class OptionType(StrEnum):
    CE = "CE"  # call
    PE = "PE"  # put


class SignalStatus(StrEnum):
    ACTIVE = "ACTIVE"  # waiting for user approval / paper entry
    FILLED = "FILLED"  # a paper order was filled from it
    CANCELED = "CANCELED"  # invalidated before entry, or canceled by the user
    EXPIRED = "EXPIRED"  # validity window passed without entry
    REJECTED = "REJECTED"  # failed a risk check; kept for transparency, never tradable


class OrderStatus(StrEnum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class TradeStatus(StrEnum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


class ExitReason(StrEnum):
    TARGET = "TARGET"
    STOP = "STOP"
    SESSION_END = "SESSION_END"
    MANUAL = "MANUAL"
    END_OF_DATA = "END_OF_DATA"


class RunType(StrEnum):
    BACKTEST = "BACKTEST"
    PAPER = "PAPER"


class AlertLevel(StrEnum):
    INFO = "INFO"
    SIGNAL = "SIGNAL"
    TRADE = "TRADE"
    WARNING = "WARNING"
    ERROR = "ERROR"
