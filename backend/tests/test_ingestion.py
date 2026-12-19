from datetime import UTC, datetime

import pandas as pd
import pytest
from sqlalchemy import func, select

from tia.config import load_settings
from tia.models import IngestionRun, Instrument, MarketPrice
from tia.providers.base import Bar
from tia.services import ingestion
from tia.services.common import load_bars


def test_upsert_is_idempotent_and_exact(db):
    with db(write=True) as s:
        ingestion.ensure_instruments(s, load_settings())
        inst = s.scalars(select(Instrument).where(Instrument.symbol == "NIFTY")).one()
        bars = [Bar(datetime(2026, 12, 21, 3, 45, tzinfo=UTC), 100.05, 101.1, 99.95, 100.15, 10)]
        assert ingestion.upsert_bars(s, inst.id, "5m", bars, "SIMULATED") == 1
        assert ingestion.upsert_bars(s, inst.id, "5m", bars, "SIMULATED") == 0
        row = s.scalars(select(MarketPrice)).one()
        assert str(row.close) == "100.1500"  # Decimal, exact
        assert row.ts.tzinfo is not None


def test_aggregation_to_15m_and_daily():
    ts = pd.date_range(datetime(2026, 12, 21, 3, 45, tzinfo=UTC), periods=6, freq="5min")
    base = pd.DataFrame({"ts": ts, "open": [1, 2, 3, 4, 5, 6.0], "high": [2, 3, 4, 5, 6, 7.0],
                         "low": [0.5, 1, 2, 3, 4, 5.0], "close": [2, 3, 4, 5, 6, 7.0], "volume": [1.0] * 6})
    m15 = ingestion.aggregate_bars(base, "IN", "15m")
    assert [(b.open, b.high, b.low, b.close, b.volume) for b in m15] == [(1, 4, 0.5, 4, 3), (4, 7, 3, 7, 3)]
    d = ingestion.aggregate_bars(base, "IN", "1d")
    assert len(d) == 1 and d[0].ts == datetime(2026, 12, 21, 3, 45, tzinfo=UTC) and d[0].close == 7


def test_csv_import_creates_historical_instrument(db):
    csv = b"Date,Open,High,Low,Close,Volume\n2026-12-14,100,102,99,101,1000\n2026-12-15,101,103,100,102,1200\n"
    frame = ingestion.parse_ohlcv_csv(csv, "Asia/Kolkata")
    with db(write=True) as s:
        inst = ingestion.historical_instrument(s, "RELIANCE", "NSE")
        run = ingestion.import_frame(s, inst, frame, "1d", "csv", "CSV")
        assert run.rows_inserted == 2 and inst.data_feed == "HISTORICAL"
        again = ingestion.import_frame(s, inst, frame, "1d", "csv", "CSV")
        assert again.rows_inserted == 0
        assert s.scalar(select(func.count()).select_from(IngestionRun)) == 2
        bars = load_bars(s, inst.id, "1d")
        assert list(bars.close) == [101, 102]


def test_csv_rejects_bad_rows():
    with pytest.raises(ValueError):
        ingestion.parse_ohlcv_csv(b"date,open,high,low,close\n2026-12-14,100,99,98,101\n", "UTC")
    with pytest.raises(ValueError):
        ingestion.parse_ohlcv_csv(b"date,open,close\n2026-12-14,100,101\n", "UTC")
