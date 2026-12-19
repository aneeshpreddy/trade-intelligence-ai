"""Technical indicators (NumPy). Every function is causal: the value at bar i uses bars <= i only.

Conventions follow Wilder / TA-Lib so values can be checked against common charting tools:
* EMA is seeded with the simple average of the first n values.
* RSI, ATR and ADX use Wilder smoothing (alpha = 1/n) seeded with a simple average.
* VWAP is anchored to each trading session.
Bump CALC_VERSION when a formula changes; the value is stored with every row.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

CALC_VERSION = "ind-1.0"


def _first_valid_run(x: np.ndarray, n: int) -> int | None:
    """Index of the first position where n consecutive finite values end, or None."""
    run = 0
    for i, v in enumerate(x):
        run = run + 1 if np.isfinite(v) else 0
        if run == n:
            return i
    return None


def ema(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(x.shape, np.nan)
    end = _first_valid_run(x, n)
    if end is None:
        return out
    alpha = 2.0 / (n + 1)
    out[end] = x[end - n + 1 : end + 1].mean()
    for i in range(end + 1, len(x)):
        out[i] = out[i - 1] + alpha * (x[i] - out[i - 1])
    return out


def wilder(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(x.shape, np.nan)
    end = _first_valid_run(x, n)
    if end is None:
        return out
    out[end] = x[end - n + 1 : end + 1].mean()
    for i in range(end + 1, len(x)):
        out[i] = out[i - 1] + (x[i] - out[i - 1]) / n
    return out


def sma(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(np.asarray(x, dtype=float)).rolling(n, min_periods=n).mean().to_numpy()


def rsi(close: np.ndarray, n: int = 14) -> np.ndarray:
    close = np.asarray(close, dtype=float)
    delta = np.full(close.shape, np.nan)
    delta[1:] = np.diff(close)
    gain = np.where(np.isfinite(delta), np.clip(delta, 0, None), np.nan)
    loss = np.where(np.isfinite(delta), np.clip(-delta, 0, None), np.nan)
    ag, al = wilder(gain, n), wilder(loss, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = ag / al
        out = 100.0 - 100.0 / (1.0 + rs)
    out = np.where((al == 0) & (ag > 0), 100.0, out)
    out = np.where((al == 0) & (ag == 0), 50.0, out)
    return out


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev = np.roll(close, 1)
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev), np.abs(low - prev)))
    tr[0] = np.nan  # needs a previous close (TA-Lib convention)
    return tr


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14) -> np.ndarray:
    return wilder(true_range(high, low, close), n)


def adx(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Returns (adx, +DI, -DI)."""
    up = np.full(high.shape, np.nan)
    dn = np.full(high.shape, np.nan)
    up[1:] = high[1:] - high[:-1]
    dn[1:] = low[:-1] - low[1:]
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    plus_dm[0] = minus_dm[0] = np.nan
    tr = true_range(high, low, close)
    s_tr, s_p, s_m = wilder(tr, n), wilder(plus_dm, n), wilder(minus_dm, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * s_p / s_tr
        mdi = 100 * s_m / s_tr
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.where((pdi + mdi) == 0, 0.0, dx)
    return wilder(dx, n), pdi, mdi


def macd(close: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def bollinger(close: np.ndarray, n: int = 20, k: float = 2.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    s = pd.Series(np.asarray(close, dtype=float))
    mid = s.rolling(n, min_periods=n).mean()
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return (mid + k * sd).to_numpy(), mid.to_numpy(), (mid - k * sd).to_numpy()


def session_vwap(high: np.ndarray, low: np.ndarray, close: np.ndarray, volume: np.ndarray, session_key: np.ndarray) -> np.ndarray:
    tp = (high + low + close) / 3.0
    df = pd.DataFrame({"pv": tp * volume, "v": volume.astype(float), "k": session_key})
    g = df.groupby("k", sort=False)
    cum_pv = g["pv"].cumsum()
    cum_v = g["v"].cumsum()
    return (cum_pv / cum_v.replace(0, np.nan)).to_numpy()


INDICATOR_COLUMNS = [
    "rsi14", "ema9", "ema20", "ema50", "ema200", "macd", "macd_signal", "macd_hist", "vwap", "atr14",
    "adx14", "plus_di", "minus_di", "bb_upper", "bb_middle", "bb_lower", "volume_sma20",
]


def compute_indicators(bars: pd.DataFrame, session_key: np.ndarray | None = None) -> pd.DataFrame:
    """`bars` has float columns open/high/low/close/volume. Returns a frame of INDICATOR_COLUMNS."""
    h = bars["high"].to_numpy(float)
    lo = bars["low"].to_numpy(float)
    c = bars["close"].to_numpy(float)
    v = bars["volume"].to_numpy(float)
    out = pd.DataFrame(index=bars.index)
    out["rsi14"] = rsi(c, 14)
    for n in (9, 20, 50, 200):
        out[f"ema{n}"] = ema(c, n)
    out["macd"], out["macd_signal"], out["macd_hist"] = macd(c)
    out["vwap"] = session_vwap(h, lo, c, v, session_key) if session_key is not None else np.nan
    out["atr14"] = atr(h, lo, c, 14)
    out["adx14"], out["plus_di"], out["minus_di"] = adx(h, lo, c, 14)
    out["bb_upper"], out["bb_middle"], out["bb_lower"] = bollinger(c)
    out["volume_sma20"] = sma(v, 20)
    return out
