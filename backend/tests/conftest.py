from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from tia import config


@pytest.fixture(autouse=True)
def memory_secrets(monkeypatch) -> Iterator[object]:
    """Every test gets an in-memory secret store: tests never read or write the real Keychain."""
    from tia import secrets
    from tia.services import broker

    store = secrets.MemoryStore()
    monkeypatch.setattr(secrets, "_store", store)
    broker.set_transport(None)
    monkeypatch.setattr(broker, "_pending", None)
    monkeypatch.setattr(broker, "last_error", None)
    yield store
    broker.set_transport(None)


@pytest.fixture()
def data_dir(tmp_path, monkeypatch) -> Iterator[str]:
    from tia import market_calendar

    monkeypatch.setenv("TIA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TIA_DATABASE_URL", raising=False)
    config.reset_settings_cache()
    market_calendar.reload_holidays()
    s = config.Settings(watchlist=["NSE:NIFTY", "NASDAQ:AAPL"])
    s.simulation.history_days = 25
    config.save_settings(s)
    yield str(tmp_path)
    config.reset_settings_cache()
    market_calendar.reload_holidays()


@pytest.fixture()
def db(data_dir):
    from tia.db import init_engine, session_scope
    from tia.migrate import upgrade_head

    upgrade_head()
    init_engine()
    return session_scope


def make_bars(closes, start=datetime(2026, 1, 5, 3, 45, tzinfo=UTC), spread=0.5, volume=1000.0) -> pd.DataFrame:
    closes = np.asarray(closes, dtype=float)
    opens = np.concatenate([[closes[0]], closes[:-1]])
    return pd.DataFrame({
        "ts": pd.date_range(start, periods=len(closes), freq="5min"),
        "open": opens,
        "high": np.maximum(opens, closes) + spread,
        "low": np.minimum(opens, closes) - spread,
        "close": closes,
        "volume": np.full(len(closes), volume),
    })


def ohlc(rows, start=datetime(2026, 1, 5, 3, 45, tzinfo=UTC), volume=1000.0) -> pd.DataFrame:
    """rows: list of (open, high, low, close)."""
    a = np.asarray(rows, dtype=float)
    return pd.DataFrame({
        "ts": [start + timedelta(minutes=5 * i) for i in range(len(a))],
        "open": a[:, 0], "high": a[:, 1], "low": a[:, 2], "close": a[:, 3], "volume": np.full(len(a), volume),
    })
