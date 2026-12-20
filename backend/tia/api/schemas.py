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


class DataSyncRequest(BaseModel):
    keys: list[str] | None = Field(None, description="instrument keys such as NSE:NIFTY; default: the watchlist")
    timeframes: list[str] = Field(default_factory=lambda: ["1d", "1h", "5m"])
    full: bool = Field(False, description="re-fetch the whole window Yahoo serves (repairs gaps); slower")


class ResearchRequest(BaseModel):
    strategy_id: str
    timeframe: str = "1d"


class SignalAction(BaseModel):
    reason: str | None = None


class ZerodhaCredentials(BaseModel):
    api_key: str = Field(min_length=6, max_length=64)
    api_secret: str = Field(min_length=6, max_length=64)


class ZerodhaLogin(BaseModel):
    open_browser: bool = True  # open Zerodha's login page in the default browser
