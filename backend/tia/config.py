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


class SimulationSettings(BaseModel):
    seconds_per_bar: float = Field(3.0, ge=0.2, le=300, description="Wall-clock seconds per simulated 5m bar")
    seed: int = 42
    history_days: int = Field(120, ge=20, le=500, description="Trading days of 5m history generated on first run")
    options_every_n_bars: int = Field(6, ge=1, le=100, description="Options chain snapshot frequency")


class FeeSettings(BaseModel):
    """Approximate costs per market. Real brokerage/taxes vary; these are deliberately simple."""

    in_flat_per_order: float = 20.0  # INR brokerage per executed order
    in_bps_turnover: float = 2.0  # STT, exchange, GST, stamp duty bundled (approx. for index futures), bps
    us_flat_per_order: float = 0.0
    us_bps_turnover: float = 0.5
    slippage_bps: float = 2.0


class Settings(BaseModel):
    watchlist: list[str] = Field(
        default_factory=lambda: ["NSE:NIFTY", "NSE:BANKNIFTY", "NSE:RELIANCE", "NYSE:SPY", "NASDAQ:QQQ", "NASDAQ:AAPL"]
    )
    auto_paper_trade: bool = Field(False, description="Automatically paper-trade new ACTIVE signals")
    square_off_intraday: bool = Field(True, description="Close intraday paper trades at session end")
    signal_valid_bars: int = Field(6, ge=1, le=100, description="Bars an ACTIVE signal stays valid")
    risk: RiskSettings = Field(default_factory=RiskSettings)
    alerts: AlertSettings = Field(default_factory=AlertSettings)
    simulation: SimulationSettings = Field(default_factory=SimulationSettings)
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
