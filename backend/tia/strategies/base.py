"""Strategy interface.

A strategy is a pure, deterministic function of the analysed bars up to the current bar. It returns
at most one candidate per bar. It never reads future rows: the caller passes a frame that ends at the
current bar, and the backtester relies on that contract to avoid look-ahead.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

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
    target: float
    facts: dict[str, Any] = field(default_factory=dict)  # numbers the explanation and score use
    reasons: list[str] = field(default_factory=list)

    @property
    def risk_per_unit(self) -> float:
        return abs(self.entry - self.stop)


def finite(*vals: Any) -> bool:
    return all(v is not None and isinstance(v, (int, float)) and math.isfinite(v) for v in vals)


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

    @abstractmethod
    def evaluate(self, ctx: StrategyContext) -> SignalCandidate | None: ...

    def params(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        p = dict(self.default_params)
        if overrides:
            p.update({k: v for k, v in overrides.items() if k in p})
        return p
