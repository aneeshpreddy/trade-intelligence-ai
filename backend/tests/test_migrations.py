"""Migrations must work on databases that already hold data (foreign keys enforced), not only on empty ones."""

from __future__ import annotations

from alembic.config import Config
from sqlalchemy import text

from alembic import command
from tia.config import BACKEND_DIR
from tia.db import make_engine
from tia.migrate import upgrade_head

V1 = "de2ad6f26141"


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


def test_upgrade_and_downgrade_with_existing_rows(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    command.upgrade(_cfg(url), V1)
    engine = make_engine(url)
    with engine.begin() as c:
        c.execute(text(
            "INSERT INTO instruments (id, symbol, name, exchange, market, instrument_type, currency, timezone, lot_size,"
            " tick_size, has_derivatives, data_feed, is_active, created_at) VALUES (1, 'NIFTY', 'NIFTY 50', 'NSE', 'IN',"
            " 'INDEX', 'INR', 'Asia/Kolkata', 75, 500, 1, 'SIMULATED', 1, '2026-12-01 00:00:00')"))
        c.execute(text(
            "INSERT INTO market_prices (instrument_id, timeframe, ts, open, high, low, close, volume, source)"
            " VALUES (1, '5m', '2026-12-01 03:45:00', 1, 2, 1, 2, 10, 'SIMULATED')"))
    engine.dispose()

    upgrade_head(url)
    engine = make_engine(url)
    with engine.connect() as c:
        assert c.execute(text("SELECT has_intraday_volume FROM instruments WHERE id = 1")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM research_runs")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM market_prices")).scalar() == 1
        assert c.execute(text("PRAGMA foreign_key_check")).fetchall() == []
        assert c.execute(text("SELECT count(*) FROM sqlite_master WHERE name LIKE '_alembic_tmp%'")).scalar() == 0
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1  # the app's connections still enforce them
    engine.dispose()

    command.downgrade(_cfg(url), V1)  # rebuilds `instruments` in batch mode while rows reference it
    command.upgrade(_cfg(url), "head")
    engine = make_engine(url)
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM market_prices")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM instruments")).scalar() == 1
    engine.dispose()
