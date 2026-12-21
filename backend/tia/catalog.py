"""Built-in instrument universe for the simulated feed.

Lot sizes, strike steps and starting prices are approximations chosen to look realistic. They are not
reference data: NSE revises lot sizes periodically. Check them against the exchange before relying on
them, and update them here (or in the `instruments` table) when real providers are added.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class InstrumentSpec:
    symbol: str
    name: str
    exchange: str
    market: str  # IN / US
    instrument_type: str  # INDEX / STOCK / ETF
    currency: str
    timezone: str
    lot_size: int  # F&O contract multiplier (futures lot for India, 100 for US options)
    tick_size: float
    # Simulation parameters (not stored in the DB)
    start_price: float
    annual_vol: float
    strike_step: float
    weekly_options: bool
    base_volume: int

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"


IST = "Asia/Kolkata"
NY = "America/New_York"

CATALOG: list[InstrumentSpec] = [
    InstrumentSpec("NIFTY", "NIFTY 50 Index", "NSE", "IN", "INDEX", "INR", IST, 75, 0.05, 26000, 0.13, 50, True, 180_000),
    InstrumentSpec("BANKNIFTY", "NIFTY Bank Index", "NSE", "IN", "INDEX", "INR", IST, 35, 0.05, 59000, 0.16, 100, False, 90_000),
    InstrumentSpec("NIFTYNXT50", "NIFTY Next 50 Index", "NSE", "IN", "INDEX", "INR", IST, 25, 0.05, 68000, 0.17, 100, False, 20_000),
    InstrumentSpec("FINNIFTY", "NIFTY Financial Services Index", "NSE", "IN", "INDEX", "INR", IST, 65, 0.05, 27000, 0.16, 100, False, 40_000),
    InstrumentSpec("RELIANCE", "Reliance Industries", "NSE", "IN", "STOCK", "INR", IST, 500, 0.05, 1550, 0.24, 10, False, 400_000),
    InstrumentSpec("HDFCBANK", "HDFC Bank", "NSE", "IN", "STOCK", "INR", IST, 550, 0.05, 1000, 0.21, 10, False, 600_000),
    InstrumentSpec("INFY", "Infosys", "NSE", "IN", "STOCK", "INR", IST, 400, 0.05, 1600, 0.26, 20, False, 350_000),
    InstrumentSpec("TCS", "Tata Consultancy Services", "NSE", "IN", "STOCK", "INR", IST, 175, 0.05, 3200, 0.22, 20, False, 150_000),
    InstrumentSpec("SPY", "SPDR S&P 500 ETF", "NYSE", "US", "ETF", "USD", NY, 100, 0.01, 680, 0.15, 1, True, 900_000),
    InstrumentSpec("QQQ", "Invesco QQQ Trust", "NASDAQ", "US", "ETF", "USD", NY, 100, 0.01, 610, 0.20, 1, True, 500_000),
    InstrumentSpec("IWM", "iShares Russell 2000 ETF", "NYSE", "US", "ETF", "USD", NY, 100, 0.01, 245, 0.22, 1, True, 400_000),
    InstrumentSpec("DIA", "SPDR Dow Jones Industrial Average ETF", "NYSE", "US", "ETF", "USD", NY, 100, 0.01, 470, 0.15, 1, True, 60_000),
    InstrumentSpec("AAPL", "Apple Inc.", "NASDAQ", "US", "STOCK", "USD", NY, 100, 0.01, 270, 0.27, 2.5, True, 700_000),
    InstrumentSpec("NVDA", "NVIDIA Corp.", "NASDAQ", "US", "STOCK", "USD", NY, 100, 0.01, 180, 0.45, 2.5, True, 2_000_000),
    InstrumentSpec("MSFT", "Microsoft Corp.", "NASDAQ", "US", "STOCK", "USD", NY, 100, 0.01, 500, 0.24, 5, True, 300_000),
    InstrumentSpec("TSLA", "Tesla Inc.", "NASDAQ", "US", "STOCK", "USD", NY, 100, 0.01, 420, 0.55, 5, True, 1_000_000),
]

BY_KEY = {s.key: s for s in CATALOG}


def spec_for(key: str) -> InstrumentSpec | None:
    return BY_KEY.get(key)
