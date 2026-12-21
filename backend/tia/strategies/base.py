"""Strategy interface.

A strategy is a pure, deterministic function of the analysed bars up to the current bar. It returns
at most one candidate per bar. It never reads future rows: the caller passes a frame that ends at the
current bar, and the backtester relies on that contract to avoid look-ahead.

Two ways to write one:
* `Strategy.evaluate(ctx)` per bar (V1 strategies). Research and backtests call it on a frame truncated
  at each bar, so look-ahead is impossible by construction.
* `VectorStrategy.signals(frame, params)`: whole-series arrays where element i depends only on rows <= i.
  `evaluate` is derived from the same arrays (last row), so live signals and research use one rule.

`exit_policy` says how a position is managed after entry (fixed target, ATR trailing stop, exit on a
strategy condition, maximum holding time); the simulation engine applies it identically in research,
backtests and paper trading.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd


@dataclass
class InstrumentInfo:
    id: int
    symbol: str
    market: str
    currency: str
    lot_size: int
    tick_size: float
    data_feed: str


@dataclass
class StrategyContext:
    frame: pd.DataFrame  # analysed frame; the LAST row is the current (just-closed) bar
    patterns_by_pos: dict[int, list[dict[str, Any]]]  # detections keyed by frame position
    instrument: InstrumentInfo
    timeframe: str
    params: dict[str, Any]
    htf_trend: str | None = None  # last *completed* daily trend_state
    htf_trend_score: float | None = None
    bars_left_in_session: int | None = None

    @property
    def i(self) -> int:
        return len(self.frame) - 1

    def row(self, offset: int = 0) -> pd.Series:
        return self.frame.iloc[self.i + offset]

    def patterns_at(self, pos: int) -> list[dict[str, Any]]:
        return self.patterns_by_pos.get(pos, [])


@dataclass
class SignalCandidate:
    direction: str  # LONG / SHORT
    entry: float
    stop: float
    target: float | None  # None: no fixed target, the exit policy manages the exit (e.g. a trailing stop)
    facts: dict[str, Any] = field(default_factory=dict)  # numbers the explanation and score use
    reasons: list[str] = field(default_factory=list)

    @property
    def risk_per_unit(self) -> float:
        return abs(self.entry - self.stop)


def finite(*vals: Any) -> bool:
    return all(v is not None and isinstance(v, (int, float)) and math.isfinite(v) for v in vals)


@dataclass(frozen=True)
class ExitPolicy:
    """How an open position is closed, in this order on every bar: a pending exit at the open, the stop
    (and target if used) during the bar, the session end for intraday square-off; then, at the close,
    the trailing stop is tightened and the exit condition / holding time may schedule an exit at the
    next open."""

    use_target: bool = True
    trail_atr: float | None = None  # stop follows the close at this many ATRs, never loosening
    exit_on_signal: bool = False  # strategy's exit condition at a close -> exit at the next open
    max_bars: int | None = None  # exit at the next open after this many bars in the trade

    def describe(self) -> str:
        parts = ["initial stop"]
        if self.use_target:
            parts.append("fixed target")
        if self.trail_atr:
            parts.append(f"trailing stop {self.trail_atr:g} ATR")
        if self.exit_on_signal:
            parts.append("exit condition")
        if self.max_bars:
            parts.append(f"max {self.max_bars} bars")
        return ", ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {"use_target": self.use_target, "trail_atr": self.trail_atr, "exit_on_signal": self.exit_on_signal,
                "max_bars": self.max_bars}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> ExitPolicy:
        """None (signals and trades from before exit policies existed): fixed stop and target."""
        if not d:
            return cls()
        return cls(bool(d.get("use_target", True)), d.get("trail_atr"), bool(d.get("exit_on_signal", False)),
                   d.get("max_bars"))


@dataclass(frozen=True)
class EntrySignal:
    """An entry decided at the close of bar `pos`, to be filled at the next bar's open."""

    pos: int
    direction: str
    ref_price: float  # the close the stop and risk are measured from
    stop: float
    target: float | None
    atr: float = math.nan
    score: float | None = None


@dataclass
class VectorSignals:
    """Causal whole-series signals: element i uses rows <= i only."""

    long: np.ndarray  # bool: enter long at the next open
    short: np.ndarray  # bool: enter short at the next open
    stop_dist: np.ndarray  # price distance from the close to the initial stop
    target_dist: np.ndarray | None = None  # distance to the target (None: no fixed target)
    exit_long: np.ndarray | None = None  # bool: close a long at the next open
    exit_short: np.ndarray | None = None


def has_volume(row: Any) -> bool:
    """False when the data has no volume (NSE indices intraday on Yahoo): volume rules must be skipped."""
    v = getattr(row, "volume_sma20", None)
    return v is not None and finite(v) and float(v) > 0


class Strategy(ABC):
    id: str
    name: str
    description: str
    version: int = 1
    style: str = "trend"  # "trend" or "reversal"; used by scoring
    default_params: dict[str, Any] = {}
    timeframes: tuple[str, ...] = ("5m", "15m", "1h")  # where the live loop may run it
    research_timeframes: tuple[str, ...] = ("1h", "1d")  # where research has enough real history
    research_grid: dict[str, list[Any]] = {}  # parameter values tried in research (cartesian product)
    enabled_by_default: bool = True
    # Instrument keys the strategy is meant for (researched on and run live on); None: every instrument.
    universe: tuple[str, ...] | None = None
    # False: the paper engine cannot yet manage this strategy's exits (trailing stop, exit condition,
    # time limit: V2 Stage C), so it is research-only and cannot be enabled for live signals.
    paper_ready: bool = True

    @abstractmethod
    def evaluate(self, ctx: StrategyContext) -> SignalCandidate | None: ...

    def params(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        p = dict(self.default_params)
        if overrides:
            p.update({k: v for k, v in overrides.items() if k in p})
        return p

    def exit_policy(self, params: dict[str, Any]) -> ExitPolicy:
        return ExitPolicy()

    def exit_flags(self, frame: pd.DataFrame, params: dict[str, Any]) -> tuple[np.ndarray | None, np.ndarray | None]:
        """Bool arrays (exit long, exit short) evaluated at each close; None when the strategy has none."""
        return None, None

    def grid(self) -> list[dict[str, Any]]:
        """Parameter variants for research: the defaults first, then every combination of research_grid."""
        variants: list[dict[str, Any]] = [dict(self.default_params)]
        keys = list(self.research_grid)
        combos: list[dict[str, Any]] = [{}]
        for k in keys:
            combos = [{**c, k: v} for c in combos for v in self.research_grid[k]]
        for c in combos:
            v = {**self.default_params, **c}
            if v not in variants:
                variants.append(v)
        return variants


class VectorStrategy(Strategy):
    """A strategy defined by causal whole-series arrays; `evaluate` reads their last row."""

    @abstractmethod
    def signals(self, frame: pd.DataFrame, params: dict[str, Any]) -> VectorSignals: ...

    def reasons(self, frame: pd.DataFrame, i: int, direction: str, params: dict[str, Any]) -> list[str]:
        return []

    def exit_flags(self, frame: pd.DataFrame, params: dict[str, Any]) -> tuple[np.ndarray | None, np.ndarray | None]:
        sig = self.signals(frame, params)
        return sig.exit_long, sig.exit_short

    def evaluate(self, ctx: StrategyContext) -> SignalCandidate | None:
        f, i, p = ctx.frame, ctx.i, ctx.params
        if i < 1:
            return None
        sig = self.signals(f, p)
        direction = "LONG" if sig.long[i] else "SHORT" if sig.short[i] else None
        if direction is None or not math.isfinite(sig.stop_dist[i]) or sig.stop_dist[i] <= 0:
            return None
        close = float(f["close"].iat[i])
        sign = 1 if direction == "LONG" else -1
        target = None
        if sig.target_dist is not None and math.isfinite(sig.target_dist[i]):
            target = close + sign * float(sig.target_dist[i])
        facts = {"atr": float(f["atr14"].iat[i]), "trend_state": f["trend_state"].iat[i],
                 "trend_score": float(f["trend_score"].iat[i])}
        return SignalCandidate(direction, close, close - sign * float(sig.stop_dist[i]), target, facts,
                               self.reasons(f, i, direction, p))
