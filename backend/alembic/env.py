"""Alembic environment. The database URL comes from tia.config, so migrations target the same file
the app uses (override with TIA_DATABASE_URL). SQLite needs batch mode for most ALTER TABLE changes.

Batch mode rebuilds a table (create copy, drop original, rename). With foreign keys enforced, dropping a
table that other rows reference fails, so migrations run with foreign keys off, and the result is
checked with PRAGMA foreign_key_check before the app continues."""

from logging.config import fileConfig

from sqlalchemy.engine import Connection

from alembic import context
from tia.config import database_url
from tia.db import make_engine
from tia.models import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    return config.attributes.get("url") or database_url()


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      dialect_opts={"paramstyle": "named"}, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = config.attributes.get("connection")
    if connectable is not None:
        context.configure(connection=connectable, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine(_url())
    try:
        with engine.connect() as connection:
            sqlite = connection.dialect.name == "sqlite"
            if sqlite:
                _foreign_keys(connection, False)  # must be set outside a transaction
            context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
            if sqlite:
                problems = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                connection.commit()
                if problems:
                    raise RuntimeError(f"migration left {len(problems)} broken foreign keys, e.g. {problems[:3]}")
                _foreign_keys(connection, True)
    finally:
        engine.dispose()


def _foreign_keys(connection: Connection, on: bool) -> None:
    connection.exec_driver_sql(f"PRAGMA foreign_keys={'ON' if on else 'OFF'}")
    connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
