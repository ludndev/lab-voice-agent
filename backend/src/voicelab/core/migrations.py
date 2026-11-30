"""Run Alembic migrations from code. Only the api calls this at startup, never the agent."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

BACKEND_DIR = Path(__file__).resolve().parents[3]


def check_migration_files() -> None:
    """Fail with a clear message when `alembic.ini` or `alembic/` is not next to `src/`.

    The API image (deploy/Dockerfile.api) must copy both next to `src/`; without them the
    startup would otherwise die with an obscure Alembic error.
    """
    missing = [
        name for name in ("alembic.ini", "alembic/env.py") if not (BACKEND_DIR / name).is_file()
    ]
    if missing:
        raise FileNotFoundError(
            f"migration files not found in {BACKEND_DIR}: {', '.join(missing)} "
            "(alembic.ini and alembic/ must be copied next to src/)"
        )


def alembic_config(database_url: str | None = None) -> Config:
    """Alembic config; requires `alembic.ini` and `alembic/` next to `src/` (in the api image)."""
    check_migration_files()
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
