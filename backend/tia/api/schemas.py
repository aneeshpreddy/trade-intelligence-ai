"""Request bodies (responses are plain JSON built in the routes)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class WatchlistUpdate(BaseModel):
    symbols: list[str] = Field(description="Instrument keys like NSE:NIFTY or NASDAQ:AAPL")


class StrategyUpdate(BaseModel):
    enabled: bool | None = None
    parameters: dict[str, Any] | None = None


class BacktestRequest(BaseModel):
    strategy_id: str
    instrument_id: int
    timeframe: str = "5m"
    params: dict[str, Any] | None = None


class YahooImport(BaseModel):
    symbol: str
    exchange: str = "NSE"
    period: str = Field("2y", description="yfinance period, e.g. 60d, 1y, 2y, max")
    interval: str = Field("1d", description="1d or 5m (Yahoo keeps 5m data for ~60 days)")


class SignalAction(BaseModel):
    reason: str | None = None
