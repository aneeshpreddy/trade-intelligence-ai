"""Simulated market: regime-switching geometric Brownian motion on 5-minute bars.

Each instrument alternates between trending-up, trending-down and range-bound regimes with
different volatility levels, so breakouts, reversals and quiet periods all occur. Bars follow the
real exchange sessions and holidays. Generation is deterministic for a given seed, instrument and
bar time, so a rebuilt database reproduces the same history.
"""

from __future__ import annotations

import math
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from tia import market_calendar as cal
from tia.catalog import CATALOG, InstrumentSpec
from tia.enums import DataSource
from tia.providers.base import Bar, MarketDataProvider

SUBSTEPS = 5  # 1-minute steps inside each 5-minute bar


@dataclass
class _Regime:
    drift: float  # per bar, in units of the bar's sigma
    vol_mult: float
    bars_left: int


def _round_tick(x: float, tick: float) -> float:
    return round(round(x / tick) * tick, 4)


def bars_per_session(market: str) -> int:
    return 75 if market == "IN" else 78


class SimulatedProvider(MarketDataProvider):
    name = "simulated"
    source = DataSource.SIMULATED

    def __init__(self, seed: int = 42) -> None:
        super().__init__()
        self.seed = seed
        self._regimes: dict[str, _Regime] = {}

    # -- helpers ---------------------------------------------------------------------------------
    def _rng(self, spec: InstrumentSpec, salt: int) -> np.random.Generator:
        return np.random.default_rng([self.seed, zlib.crc32(spec.key.encode()), salt & 0xFFFFFFFF])

    def _new_regime(self, rng: np.random.Generator) -> _Regime:
        kind = rng.choice(["up", "down", "range", "strong_up", "strong_down"], p=[0.25, 0.25, 0.34, 0.08, 0.08])
        drift = {"up": 0.03, "down": -0.03, "range": 0.0, "strong_up": 0.08, "strong_down": -0.08}[str(kind)]
        vol_mult = float(rng.choice([0.7, 1.0, 1.5], p=[0.3, 0.5, 0.2]))
        return _Regime(drift, vol_mult, int(rng.geometric(1 / 140)) + 20)

    def _bar_sigma(self, spec: InstrumentSpec) -> float:
        # Divide out the average intraday U-shape (1.3) and the vol-regime mix (E[m^2] ~ 1.1) so realized
        # volatility lands near the instrument's annual_vol.
        return spec.annual_vol / math.sqrt(252 * bars_per_session(spec.market)) / math.sqrt(1.3 * 1.1)

    def _make_bar(
        self, spec: InstrumentSpec, ts: datetime, prev_close: float, idx_in_session: int, rng: np.random.Generator,
        gap: float = 0.0,
    ) -> Bar:
        regime = self._regimes.get(spec.key)
        if regime is None or regime.bars_left <= 0:
            regime = self._new_regime(rng)
            self._regimes[spec.key] = regime
        regime.bars_left -= 1

        n = bars_per_session(spec.market)
        sigma = self._bar_sigma(spec) * regime.vol_mult
        # Intraday U-shape: more volatility and volume near the open and close
        pos = idx_in_session / max(n - 1, 1)
        ushape = 1.0 + 0.9 * (2 * pos - 1) ** 2
        sub_sigma = sigma * math.sqrt(ushape) / math.sqrt(SUBSTEPS)
        steps = regime.drift * sigma / SUBSTEPS + sub_sigma * rng.standard_normal(SUBSTEPS)
        if rng.random() < 0.004:  # rare news shock
            steps[rng.integers(SUBSTEPS)] += rng.normal(0, 6 * sigma)

        open_ = prev_close * math.exp(gap)
        path = open_ * np.exp(np.cumsum(steps))
        high = max(open_, float(path.max()))
        low = min(open_, float(path.min()))
        close = float(path[-1])
        # Wicks extend a little beyond the 1-minute path
        high *= 1 + abs(rng.normal(0, sub_sigma * 0.3))
        low *= 1 - abs(rng.normal(0, sub_sigma * 0.3))

        move = abs(math.log(close / open_)) / max(sigma, 1e-9)
        vol = spec.base_volume / n * ushape * (0.6 + 0.5 * move) * math.exp(rng.normal(0, 0.35))
        t = spec.tick_size
        o, h, lo, c = (_round_tick(v, t) for v in (open_, high, low, close))
        return Bar(ts, o, max(o, h, c), min(o, lo, c), c, max(1, int(vol)))

    def _session_bars(self, spec: InstrumentSpec, session: cal.Session, prev_close: float) -> list[Bar]:
        out: list[Bar] = []
        starts = cal.bar_starts(session)
        for i, ts in enumerate(starts):
            rng = self._rng(spec, int(ts.timestamp()))
            gap = rng.normal(0, self._bar_sigma(spec) * 1.5) if i == 0 else 0.0
            bar = self._make_bar(spec, ts, prev_close, i, rng, gap)
            out.append(bar)
            prev_close = bar.close
        return out

    # -- provider API ----------------------------------------------------------------------------
    def instruments(self) -> list[InstrumentSpec]:
        return list(CATALOG)

    def history(self, spec: InstrumentSpec, start: date, end: date) -> list[Bar]:
        price = spec.start_price
        bars: list[Bar] = []
        self._regimes.pop(spec.key, None)
        for d in cal.trading_days(spec.market, start, end):
            s = cal.session_for(spec.market, d)
            assert s is not None
            day = self._session_bars(spec, s, price)
            bars.extend(day)
            price = day[-1].close
        return bars

    def bars_since(self, spec: InstrumentSpec, last_bar: Bar | None, until_utc: datetime) -> list[Bar]:
        prev_close = last_bar.close if last_bar else spec.start_price
        cursor = last_bar.ts + timedelta(minutes=cal.BAR_MINUTES) if last_bar else until_utc - timedelta(days=1)
        out: list[Bar] = []
        while True:
            s = cal.next_session(spec.market, cursor)
            ts = max(cursor, s.open_utc)
            # Align to the session's 5-minute grid
            offset = (ts - s.open_utc) % timedelta(minutes=cal.BAR_MINUTES)
            if offset:
                ts += timedelta(minutes=cal.BAR_MINUTES) - offset
            if ts >= s.close_utc:
                cursor = s.close_utc
                continue
            if ts + timedelta(minutes=cal.BAR_MINUTES) > until_utc:
                return out
            idx = int((ts - s.open_utc) / timedelta(minutes=cal.BAR_MINUTES))
            rng = self._rng(spec, int(ts.timestamp()))
            gap = rng.normal(0, self._bar_sigma(spec) * 1.5) if idx == 0 else 0.0
            bar = self._make_bar(spec, ts, prev_close, idx, rng, gap)
            out.append(bar)
            prev_close = bar.close
            cursor = ts + timedelta(minutes=cal.BAR_MINUTES)
