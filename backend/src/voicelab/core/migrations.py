"""Run Alembic migrations from code. Only the api calls this at startup, never the agent."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

BACKEND_DIR = Path(__file__).resolve().parents[3]


def alembic_config(database_url: str | None = None) -> Config:
    """Alembic config; requires `alembic.ini` and `alembic/` next to `src/` (in the api image)."""
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.attributes["configure_logger"] = False  # keep the application logging
    if database_url is not None:
        config.attributes["database_url"] = database_url
    return config


def run_migrations(database_url: str | None = None) -> None:
    """Upgrade to head. Synchronous: Alembic's async env.py starts its own event loop,
    so from async code call `await asyncio.to_thread(run_migrations)`.
    """
    command.upgrade(alembic_config(database_url), "head")
