"""Async Alembic environment. The URL comes from Settings unless a caller provides one."""

import asyncio
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import event
from sqlalchemy.engine import Connection

from voicelab.core.config import get_settings
from voicelab.core.db import create_engine
from voicelab.core.models import Base, UTCDateTime

config = context.config
# Skipped when called from the app (run_migrations) so the app logging is left untouched.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def get_url() -> str:
    return config.attributes.get("database_url") or get_settings().get_database_url()


def render_item(type_: str, obj: Any, autogen_context: Any) -> str | bool:
    """Let generated migrations reference the custom UTCDateTime type."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        autogen_context.imports.add("import voicelab.core.models")
        return "voicelab.core.models.UTCDateTime()"
    return False


def _configure(**kwargs: Any) -> None:
    # render_as_batch: SQLite cannot ALTER most constraints, batch mode recreates the table.
    context.configure(
        target_metadata=target_metadata,
        render_item=render_item,
        render_as_batch=True,
        compare_type=True,
        **kwargs,
    )


def run_migrations_offline() -> None:
    _configure(url=get_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    is_sqlite = connection.dialect.name == "sqlite"
    # SQLite DDL is transactional once the driver stops auto-committing (see the engine setup).
    _configure(connection=connection, **({"transactional_ddl": True} if is_sqlite else {}))
    with context.begin_transaction():
        context.run_migrations()
        if is_sqlite:
            # Inside the transaction: a violation rolls back schema, data and alembic_version.
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"foreign key violations after migration: {len(violations)}")


async def run_async_migrations() -> None:
    # SQLite batch mode drops and recreates tables: with foreign keys enforced, ON DELETE CASCADE
    # would silently delete child rows. Foreign keys are checked afterwards instead.
    # https://alembic.sqlalchemy.org/en/latest/batch.html#dealing-with-referencing-foreign-keys
    engine = create_engine(get_url(), foreign_keys=False)
    if engine.dialect.name == "sqlite":
        # Documented recipe for transactional DDL with pysqlite/aiosqlite (migration engine only):
        # https://docs.sqlalchemy.org/en/21/dialects/sqlite.html
        @event.listens_for(engine.sync_engine, "connect")
        def _no_driver_autobegin(dbapi_connection: Any, _record: Any) -> None:
            dbapi_connection.isolation_level = None

        @event.listens_for(engine.sync_engine, "begin")
        def _emit_begin(conn: Connection) -> None:
            conn.exec_driver_sql("BEGIN")

    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
            await connection.commit()
    finally:
        # Also on failure: an open connection would outlive the loop of asyncio.run.
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())
