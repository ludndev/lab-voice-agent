import asyncio
import sqlite3
from pathlib import Path

from alembic import command
from sqlalchemy import select, text

from voicelab.core.config import Settings
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.migrations import alembic_config, run_migrations
from voicelab.core.models import AgentProfile, ProviderConfig
from voicelab.core.seed import seed_defaults

EXPECTED_TABLES = {
    "agent_profile",
    "provider_config",
    "call",
    "call_event",
    "transcript_turn",
    "join_key",
}


def make_settings(**kwargs: str) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[call-arg, arg-type]


def sqlite_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path}"


def tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows} - {"alembic_version"}


async def test_sqlite_pragmas_on_every_connection(tmp_path: Path) -> None:
    engine = create_engine(sqlite_url(tmp_path / "p.db"))
    try:
        for _ in range(2):
            async with engine.connect() as conn:
                assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one() == 1
                assert (await conn.execute(text("PRAGMA journal_mode"))).scalar_one() == "wal"
                assert (await conn.execute(text("PRAGMA busy_timeout"))).scalar_one() == 5000
    finally:
        await engine.dispose()


def test_migration_up_then_down(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    run_migrations(sqlite_url(db))
    assert tables(db) == EXPECTED_TABLES
    command.downgrade(alembic_config(sqlite_url(db)), "base")
    assert tables(db) == set()


def test_autogenerate_has_no_diff(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "d.db")
    run_migrations(url)
    command.check(alembic_config(url))  # raises when models and migrations differ


async def test_seed_idempotent_and_not_overwriting(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    url = sqlite_url(db)
    await asyncio.to_thread(run_migrations, url)
    settings = make_settings(
        llm_model="fast-model", tts_voice="alloy", llm_api_key="sk-must-not-be-stored"
    )
    engine = create_engine(url)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            await seed_defaults(session, settings)
            await seed_defaults(session, settings)
            profiles = (await session.scalars(select(AgentProfile))).all()
            providers = {p.kind: p for p in (await session.scalars(select(ProviderConfig))).all()}
            assert [p.id for p in profiles] == ["default"]
            assert profiles[0].language == "fr"
            assert profiles[0].max_duration_s == 600
            assert profiles[0].tools == ["end_call", "get_current_time"]
            assert set(providers) == {"llm", "stt", "tts"}
            assert providers["llm"].preset == "cloud-start"
            assert providers["llm"].model == "fast-model"
            assert providers["llm"].base_url == "https://openrouter.ai/api/v1"
            assert providers["stt"].base_url is None
            assert providers["tts"].voice == "alloy"

            # Admin edits survive a new seed with different environment values.
            profiles[0].name = "Edited"
            providers["llm"].model = "admin-model"
            await session.commit()
            await seed_defaults(session, make_settings(llm_model="other"))

        async with factory() as session:
            profile = await session.get(AgentProfile, "default")
            llm = await session.get(ProviderConfig, "llm")
            assert profile is not None
            assert llm is not None
            assert profile.name == "Edited"
            assert llm.model == "admin-model"
    finally:
        await engine.dispose()
    assert b"sk-must-not-be-stored" not in db.read_bytes()
