"""Database schema (SQLAlchemy 2.x). Migrations are generated from these models with Alembic.

Conventions
* Every timestamp is UTC (`UTCDateTime`). Exchange-local time is derived from `Instrument.timezone`.
* Prices and money use `Money` (exact, scaled integer). Indicators and Greeks are analytic values: floats.
* Every market-data row carries `source` (SIMULATED / HISTORICAL / LIVE). An instrument also has a
  `data_feed`, so simulated and imported historical bars for the same symbol never mix.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import false as sa_false
from sqlalchemy import true as sa_true
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from tia.types import Money, UTCDateTime, utcnow


class Base(DeclarativeBase):
    pass


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (UniqueConstraint("symbol", "exchange", "data_feed", name="uq_instrument_symbol_feed"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    exchange: Mapped[str] = mapped_column(String(16))  # NSE, NYSE, NASDAQ
    market: Mapped[str] = mapped_column(String(4))  # IN, US
    instrument_type: Mapped[str] = mapped_column(String(10))
    currency: Mapped[str] = mapped_column(String(3))
    timezone: Mapped[str] = mapped_column(String(40))
    lot_size: Mapped[int] = mapped_column(Integer, default=1)  # contract multiplier for F&O
    tick_size: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.05"))
    has_derivatives: Mapped[bool] = mapped_column(Boolean, default=True)
    # False when the provider reports no intraday volume (NSE indices on Yahoo): volume rules must adapt
    has_intraday_volume: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    data_feed: Mapped[str] = mapped_column(String(12), default="SIMULATED")
    underlying_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id"), nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    underlying: Mapped[Instrument | None] = relationship(remote_side="Instrument.id")

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.symbol}"


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(40))
    source: Mapped[str] = mapped_column(String(12))
    kind: Mapped[str] = mapped_column(String(20))  # HISTORY, LIVE_BARS, OPTIONS, CSV, YAHOO
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id"), nullable=True)
    timeframe: Mapped[str | None] = mapped_column(String(4), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="RUNNING")  # RUNNING, OK, FAILED
    rows_received: Mapped[int] = mapped_column(Integer, default=0)
    rows_inserted: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class MarketPrice(Base):
    __tablename__ = "market_prices"
    __table_args__ = (
        UniqueConstraint("instrument_id", "timeframe", "ts", name="uq_price_bar"),
        Index("ix_price_lookup", "instrument_id", "timeframe", "ts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    timeframe: Mapped[str] = mapped_column(String(4))
    ts: Mapped[datetime] = mapped_column(UTCDateTime)  # bar open time, UTC
    open: Mapped[Decimal] = mapped_column(Money)
    high: Mapped[Decimal] = mapped_column(Money)
    low: Mapped[Decimal] = mapped_column(Money)
    close: Mapped[Decimal] = mapped_column(Money)
    volume: Mapped[int] = mapped_column(BigInteger, default=0)
    source: Mapped[str] = mapped_column(String(12))
    ingestion_run_id: Mapped[int | None] = mapped_column(ForeignKey("ingestion_runs.id"), nullable=True)


class TechnicalIndicator(Base):
    __tablename__ = "technical_indicators"
    __table_args__ = (
        UniqueConstraint("instrument_id", "timeframe", "ts", name="uq_indicator_bar"),
        Index("ix_indicator_lookup", "instrument_id", "timeframe", "ts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    timeframe: Mapped[str] = mapped_column(String(4))
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    rsi14: Mapped[float | None] = mapped_column(Float)
    ema9: Mapped[float | None] = mapped_column(Float)
    ema20: Mapped[float | None] = mapped_column(Float)
    ema50: Mapped[float | None] = mapped_column(Float)
    ema200: Mapped[float | None] = mapped_column(Float)
    macd: Mapped[float | None] = mapped_column(Float)
    macd_signal: Mapped[float | None] = mapped_column(Float)
    macd_hist: Mapped[float | None] = mapped_column(Float)
    vwap: Mapped[float | None] = mapped_column(Float)
    atr14: Mapped[float | None] = mapped_column(Float)
    adx14: Mapped[float | None] = mapped_column(Float)
    plus_di: Mapped[float | None] = mapped_column(Float)
    minus_di: Mapped[float | None] = mapped_column(Float)
    bb_upper: Mapped[float | None] = mapped_column(Float)
    bb_middle: Mapped[float | None] = mapped_column(Float)
    bb_lower: Mapped[float | None] = mapped_column(Float)
    volume_sma20: Mapped[float | None] = mapped_column(Float)
    calc_version: Mapped[str] = mapped_column(String(16))
    calculated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class CandlestickPattern(Base):
    __tablename__ = "candlestick_patterns"
    __table_args__ = (
        UniqueConstraint("instrument_id", "timeframe", "ts", "pattern_name", name="uq_pattern"),
        Index("ix_pattern_lookup", "instrument_id", "timeframe", "ts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    timeframe: Mapped[str] = mapped_column(String(4))
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    pattern_name: Mapped[str] = mapped_column(String(40))
    direction: Mapped[str] = mapped_column(String(8))
    strength_score: Mapped[float] = mapped_column(Float)
    confirmed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = awaiting next bar
    calc_version: Mapped[str] = mapped_column(String(16))


class MarketState(Base):
    __tablename__ = "market_state"
    __table_args__ = (
        UniqueConstraint("instrument_id", "timeframe", "ts", name="uq_market_state"),
        Index("ix_state_lookup", "instrument_id", "timeframe", "ts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    timeframe: Mapped[str] = mapped_column(String(4))
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    trend_state: Mapped[str] = mapped_column(String(10))
    momentum: Mapped[str] = mapped_column(String(12))
    volatility: Mapped[str] = mapped_column(String(8))
    trend_score: Mapped[float] = mapped_column(Float)
    momentum_score: Mapped[float] = mapped_column(Float)
    volatility_pct: Mapped[float | None] = mapped_column(Float)
    calc_version: Mapped[str] = mapped_column(String(16))


class OptionContract(Base):
    __tablename__ = "option_contracts"
    __table_args__ = (
        UniqueConstraint("underlying_id", "expiry_date", "strike_price", "option_type", name="uq_option_contract"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    underlying_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), index=True)
    expiry_date: Mapped[date] = mapped_column(Date)
    strike_price: Mapped[Decimal] = mapped_column(Money)
    option_type: Mapped[str] = mapped_column(String(2))
    multiplier: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class OptionSnapshot(Base):
    __tablename__ = "options_snapshot"
    __table_args__ = (
        UniqueConstraint("contract_id", "ts", name="uq_option_snapshot"),
        Index("ix_option_snapshot_ts", "ts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("option_contracts.id"), index=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    underlying_price: Mapped[Decimal] = mapped_column(Money)
    option_price: Mapped[Decimal] = mapped_column(Money)
    bid: Mapped[Decimal] = mapped_column(Money)
    ask: Mapped[Decimal] = mapped_column(Money)
    volume: Mapped[int] = mapped_column(BigInteger)
    open_interest: Mapped[int] = mapped_column(BigInteger)
    oi_change: Mapped[int] = mapped_column(BigInteger)
    implied_vol: Mapped[float] = mapped_column(Float)
    delta: Mapped[float] = mapped_column(Float)
    gamma: Mapped[float] = mapped_column(Float)
    theta: Mapped[float] = mapped_column(Float)  # per calendar day
    vega: Mapped[float] = mapped_column(Float)  # per 1 vol point
    source: Mapped[str] = mapped_column(String(12))


class Strategy(Base):
    __tablename__ = "strategies"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text)
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Signal(Base):
    __tablename__ = "signals"
    __table_args__ = (Index("ix_signal_status", "status", "instrument_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.id"))
    strategy_version: Mapped[int] = mapped_column(Integer)
    timeframe: Mapped[str] = mapped_column(String(4))
    ts: Mapped[datetime] = mapped_column(UTCDateTime)  # bar that produced the signal
    direction: Mapped[str] = mapped_column(String(5))
    entry_price: Mapped[Decimal] = mapped_column(Money)
    stop_loss: Mapped[Decimal] = mapped_column(Money)
    target_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)  # None: exits managed by rules
    suggested_qty: Mapped[int] = mapped_column(Integer, default=0)
    risk_amount: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    score: Mapped[float] = mapped_column(Float)
    score_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON)
    explanation: Mapped[str] = mapped_column(Text)
    options_idea: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(10))
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    valid_until: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(12))
    params: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # strategy parameters used
    exit_policy: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    proven: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())  # passed research
    vehicle: Mapped[str | None] = mapped_column(String(16), nullable=True)  # FUTURES / CASH_INTRADAY / ... (sized)
    vehicles: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)  # sizing per vehicle
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    instrument: Mapped[Instrument] = relationship()


class PaperOrder(Base):
    __tablename__ = "paper_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id"), nullable=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    side: Mapped[str] = mapped_column(String(4))
    order_type: Mapped[str] = mapped_column(String(10), default="MARKET")
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10))
    fill_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    filled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # market (sim) time
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    __table_args__ = (Index("ix_trade_status", "status", "instrument_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id"), nullable=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("paper_orders.id"), nullable=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"))
    strategy_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    direction: Mapped[str] = mapped_column(String(5))
    status: Mapped[str] = mapped_column(String(6))
    entry_time: Mapped[datetime] = mapped_column(UTCDateTime)
    exit_time: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    entry_price: Mapped[Decimal] = mapped_column(Money)
    exit_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer)
    stop_loss: Mapped[Decimal] = mapped_column(Money)  # current stop (a trailing stop moves it)
    initial_stop: Mapped[Decimal | None] = mapped_column(Money, nullable=True)  # the planned risk; None: = stop_loss
    target: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    timeframe: Mapped[str | None] = mapped_column(String(4), nullable=True)  # of the signal; 1d trades are held overnight
    exit_policy: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    bars_held: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # closes of `timeframe` since entry
    pending_exit: Mapped[str | None] = mapped_column(String(12), nullable=True)  # exit at the next bar's open
    vehicle: Mapped[str | None] = mapped_column(String(16), nullable=True)  # None: the bundled cost model
    gross_pnl: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    fees: Mapped[Decimal] = mapped_column(Money, default=Decimal(0))
    net_pnl: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(12), nullable=True)
    currency: Mapped[str] = mapped_column(String(3))
    source: Mapped[str] = mapped_column(String(12))

    instrument: Mapped[Instrument] = relationship()


class TradeEvent(Base):
    __tablename__ = "trade_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    trade_id: Mapped[int | None] = mapped_column(ForeignKey("paper_trades.id"), nullable=True, index=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id"), nullable=True, index=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime)  # market time
    event_type: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class StrategyPerformance(Base):
    __tablename__ = "strategy_performance"

    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.id"))
    strategy_version: Mapped[int] = mapped_column(Integer)
    run_type: Mapped[str] = mapped_column(String(10))
    instrument_id: Mapped[int | None] = mapped_column(ForeignKey("instruments.id"), nullable=True)
    timeframe: Mapped[str | None] = mapped_column(String(4), nullable=True)
    currency: Mapped[str] = mapped_column(String(3))  # P&L is never summed across currencies
    period_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    total_trades: Mapped[int] = mapped_column(Integer)
    wins: Mapped[int] = mapped_column(Integer)
    losses: Mapped[int] = mapped_column(Integer)
    win_rate: Mapped[float] = mapped_column(Float)
    net_pnl: Mapped[Decimal] = mapped_column(Money)
    profit_factor: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_drawdown: Mapped[Decimal] = mapped_column(Money)
    max_drawdown_pct: Mapped[float] = mapped_column(Float, default=0.0)
    avg_r: Mapped[float | None] = mapped_column(Float, nullable=True)
    data_source: Mapped[str] = mapped_column(String(12))
    is_tentative: Mapped[bool] = mapped_column(Boolean)  # True when any input data was simulated
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # equity curve, score buckets
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ResearchRun(Base):
    """One strategy study (tia/research/study.py): verdict, headline numbers and the full report."""

    __tablename__ = "research_runs"
    __table_args__ = (Index("ix_research_strategy_created", "strategy_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.id"))
    strategy_version: Mapped[int] = mapped_column(Integer)
    timeframe: Mapped[str] = mapped_column(String(4))
    verdict: Mapped[str] = mapped_column(String(16))  # APPROVED / NOT_APPROVED / INSUFFICIENT
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON)
    report: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    level: Mapped[str] = mapped_column(String(8))
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    ref_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notify: Mapped[bool] = mapped_column(Boolean, default=False)  # desktop notification wanted
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AppState(Base):
    """Small key/value store for runtime state (simulation clock, feed pause flag)."""

    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
