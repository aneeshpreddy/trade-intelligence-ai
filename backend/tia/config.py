"""Paths and user settings.

User settings (watchlist, risk limits, alerts, simulation speed, fees) live in a JSON file next to the
database so they survive restarts and can be edited by hand. The API reads and writes them through
`load_settings` / `save_settings`.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

BACKEND_DIR = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    d = Path(os.environ.get("TIA_DATA_DIR", BACKEND_DIR / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def database_url() -> str:
    return os.environ.get("TIA_DATABASE_URL", f"sqlite:///{data_dir() / 'tia.db'}")


class RiskSettings(BaseModel):
    equity_inr: float = Field(1_000_000, gt=0, description="Paper account equity for Indian instruments (INR)")
    equity_usd: float = Field(25_000, gt=0, description="Paper account equity for US instruments (USD)")
    risk_per_trade_pct: float = Field(1.0, gt=0, le=5, description="Target risk per trade, % of equity")
    max_risk_per_trade_pct: float = Field(2.0, gt=0, le=5, description="Hard cap: a trade risking more is rejected")
    daily_loss_limit_pct: float = Field(3.0, gt=0, le=20, description="No new paper trades after this daily loss")
    max_open_positions: int = Field(5, ge=1, le=50)


class AlertSettings(BaseModel):
    notify_new_signals: bool = True
    notify_trades: bool = True
    sound: bool = True
    min_score: float = Field(55, ge=0, le=100, description="Only notify for signals at or above this score")
    notify_unproven: bool = Field(
        False, description="On real data, also notify for strategies that have not passed research (labelled unproven)")


class SimulationSettings(BaseModel):
    seconds_per_bar: float = Field(3.0, ge=0.2, le=300, description="Wall-clock seconds per simulated 5m bar")
    seed: int = 42
    history_days: int = Field(120, ge=20, le=500, description="Trading days of 5m history generated on first run")
    options_every_n_bars: int = Field(6, ge=1, le=100, description="Options chain snapshot frequency")


class LiveSettings(BaseModel):
    """Real-data mode: polling Yahoo on the wall clock."""

    poll_seconds: float = Field(60, ge=15, le=600, description="Seconds between polls while a market is open")
    idle_poll_seconds: float = Field(600, ge=60, le=3600, description="Seconds between polls while markets are closed")
    stale_bars: int = Field(2, ge=1, le=12, description="A bar this many bars late is stale: no alerts for its signals")
    daily_delay_min: float = Field(10, ge=1, le=120, description="Minutes after the close before daily bars are read")
    catchup_max_bars: int = Field(100, ge=10, le=2000, description="Longer gaps are filled in bulk, without signals")


class BrokerSettings(BaseModel):
    """Where real NSE data comes from. ZERODHA needs a Kite Connect API key (paid Connect plan) and a daily
    login; credentials live in the macOS Keychain, never here. Without a valid session, Yahoo is used."""

    india_data: Literal["YAHOO", "ZERODHA"] = Field("YAHOO", description="Real-data source for NSE instruments")


class IndiaCharges(BaseModel):
    """Statutory charges on NSE trades, in % of traded value. Checked 2026-12-20: the 2026 budget raised STT
    on futures sales from 0.02% to 0.05% (from April 2026). Verify against your broker's contract note."""

    futures_stt_sell_pct: float = 0.05
    intraday_stt_sell_pct: float = 0.025
    delivery_stt_pct: float = 0.1  # on both the buy and the sell
    futures_txn_pct: float = 0.00173  # NSE transaction charge
    cash_txn_pct: float = 0.00297
    sebi_pct: float = 0.0001  # ₹10 per crore
    futures_stamp_buy_pct: float = 0.002
    intraday_stamp_buy_pct: float = 0.003
    delivery_stamp_buy_pct: float = 0.015
    gst_pct: float = 18.0  # on brokerage + transaction + SEBI charges


class FeeSettings(BaseModel):
    """Costs per market. India: flat brokerage per order plus the itemised charges by vehicle (futures, intraday
    or delivery shares). `in_bps_turnover` is the older bundled rate, used for research, backtests and trades
    recorded before vehicles existed. US: commission-free brokers; regulatory fees are a fraction of a bp."""

    in_flat_per_order: float = 20.0  # INR brokerage per executed order
    in_bps_turnover: float = 2.0  # STT, exchange, GST, stamp duty bundled (approx. for index futures), bps
    us_flat_per_order: float = 0.0
    us_bps_turnover: float = 0.5
    slippage_bps: float = 2.0
    india: IndiaCharges = Field(default_factory=IndiaCharges)


class Settings(BaseModel):
    data_mode: Literal["SIMULATED", "LIVE"] = Field(
        "SIMULATED", description="SIMULATED: practice market on a fast clock. LIVE: real delayed data from Yahoo")
    watchlist: list[str] = Field(
        default_factory=lambda: ["NSE:NIFTY", "NSE:BANKNIFTY", "NSE:RELIANCE", "NYSE:SPY", "NASDAQ:QQQ", "NASDAQ:AAPL"]
    )
    auto_paper_trade: bool = Field(False, description="Automatically paper-trade new ACTIVE signals")
    square_off_intraday: bool = Field(True, description="Close intraday paper trades at session end")
    signal_valid_bars: int = Field(6, ge=1, le=100, description="Bars an ACTIVE signal stays valid")
    risk: RiskSettings = Field(default_factory=RiskSettings)
    alerts: AlertSettings = Field(default_factory=AlertSettings)
    simulation: SimulationSettings = Field(default_factory=SimulationSettings)
    live: LiveSettings = Field(default_factory=LiveSettings)
    broker: BrokerSettings = Field(default_factory=BrokerSettings)
    fees: FeeSettings = Field(default_factory=FeeSettings)
    risk_free_rate_in: float = 0.065
    risk_free_rate_us: float = 0.045


_lock = threading.Lock()
_cached: Settings | None = None


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> Settings:
    global _cached
    with _lock:
        if _cached is None:
            p = settings_path()
            _cached = Settings.model_validate_json(p.read_text()) if p.exists() else Settings()
        return _cached.model_copy(deep=True)


def save_settings(s: Settings) -> Settings:
    global _cached
    with _lock:
        p = settings_path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(s.model_dump(), indent=2))
        tmp.replace(p)
        _cached = s.model_copy(deep=True)
        return s


def reset_settings_cache() -> None:
    global _cached
    with _lock:
        _cached = None
