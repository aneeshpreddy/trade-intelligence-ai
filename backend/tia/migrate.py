"""Apply Alembic migrations programmatically (the app does this at startup)."""

from __future__ import annotations

from alembic.config import Config

from alembic import command
from tia.config import BACKEND_DIR, database_url


def upgrade_head(url: str | None = None) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["url"] = url or database_url()
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
