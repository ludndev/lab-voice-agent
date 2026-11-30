import asyncio
import logging
import shutil
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import select, text

from voicelab.core import migrations
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.migrations import BACKEND_DIR, alembic_config, run_migrations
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

BATCH_MIGRATION = """from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("call", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("extra", sa.String(8), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("call", recreate="always") as batch_op:
        batch_op.drop_column("extra")
"""


FAILING_MIGRATION = """from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("call", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("extra", sa.String(8), nullable=True))
    op.execute(
        "INSERT INTO call_event (id, call_id, type, payload, at)"
        " VALUES ('orphan', 'missing', 't', '{}', '2026-01-01 00:00:00')"
    )


def downgrade() -> None:
    pass
"""


def sqlite_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path}"


def tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows} - {"alembic_version"}


async def test_sqlite_pragmas_on_every_connection(tmp_path: Path) -> None:
    engine = create_engine(sqlite_url(tmp_path / "p.db"))
    try:
        # Two connections held at once: both are new, so the listener ran for each.
        async with engine.connect() as first, engine.connect() as second:
            for conn in (first, second):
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


def test_batch_recreate_keeps_child_rows(tmp_path: Path) -> None:
    """SQLite batch mode drops and recreates tables: ON DELETE CASCADE must not wipe children."""
    scripts = tmp_path / "alembic"
    shutil.copytree(BACKEND_DIR / "alembic", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "versions" / "0002_batch.py").write_text(BATCH_MIGRATION)
    db = tmp_path / "b.db"
    config = alembic_config(sqlite_url(db))
    config.set_main_option("script_location", str(scripts))
    command.upgrade(config, "0001")
    inserts = [
        "INSERT INTO call (id, status, channel, channel_user_id, room_name, created_at)"
        " VALUES ('c1', 'active', 'slack', 'U1', 'r', '2026-01-01 00:00:00')",
        "INSERT INTO call_event (id, call_id, type, payload, at)"
        " VALUES ('e1', 'c1', 't', '{}', '2026-01-01 00:00:00')",
        "INSERT INTO transcript_turn (id, call_id, role, text, at_ms)"
        " VALUES ('t1', 'c1', 'user', 'x', 0)",
        "INSERT INTO join_key (id, call_id, key_hash, expires_at)"
        " VALUES ('j1', 'c1', 'h', '2026-01-01 00:00:00')",
    ]
    with sqlite3.connect(db) as conn:
        for statement in inserts:
            conn.execute(statement)

    def counts() -> list[int]:
        with sqlite3.connect(db) as conn:
            return [
                conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: S608
                for t in ("call", "call_event", "transcript_turn", "join_key")
            ]

    command.upgrade(config, "0002")
    assert counts() == [1, 1, 1, 1]
    command.downgrade(config, "0001")
    assert counts() == [1, 1, 1, 1]


def test_failed_foreign_key_check_rolls_everything_back(tmp_path: Path) -> None:
    scripts = tmp_path / "alembic"
    shutil.copytree(BACKEND_DIR / "alembic", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "versions" / "0002_bad.py").write_text(FAILING_MIGRATION)
    db = tmp_path / "f.db"
    config = alembic_config(sqlite_url(db))
    config.set_main_option("script_location", str(scripts))
    command.upgrade(config, "0001")
    with pytest.raises(RuntimeError, match="foreign key violations"):
        command.upgrade(config, "0002")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [("0001",)]
        columns = [r[1] for r in conn.execute("PRAGMA table_info(call)")]
        assert "extra" not in columns
        assert conn.execute("SELECT count(*) FROM call_event").fetchone()[0] == 0
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert not any(n.startswith("_alembic_tmp") for n in names)


def test_run_migrations_leaves_app_logging_untouched(tmp_path: Path) -> None:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    run_migrations(sqlite_url(tmp_path / "l.db"))
    assert list(root.handlers) == handlers
    assert root.level == level


async def test_seed_idempotent_and_not_overwriting(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "s.db")
    await asyncio.to_thread(run_migrations, url)
    engine = create_engine(url)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            await seed_defaults(session)
            await seed_defaults(session)
            profiles = (await session.scalars(select(AgentProfile))).all()
            providers = {p.kind: p for p in (await session.scalars(select(ProviderConfig))).all()}
            assert [p.id for p in profiles] == ["default"]
            assert profiles[0].language == "fr"
            assert profiles[0].max_duration_s == 600
            assert profiles[0].tools == ["end_call", "get_current_time"]
            assert "toujours en français" not in profiles[0].system_prompt
            assert set(providers) == {"llm", "stt", "tts"}
            for row in providers.values():
                assert row.preset == "cloud-start"
                assert (row.base_url, row.model, row.voice) == (None, None, None)

            # Admin edits survive a new seed.
            profiles[0].name = "Edited"
            providers["llm"].model = "admin-model"
            await session.commit()
            await seed_defaults(session)

        async with factory() as session:
            profile = await session.get(AgentProfile, "default")
            llm = await session.get(ProviderConfig, "llm")
            assert profile is not None
            assert llm is not None
            assert profile.name == "Edited"
            assert llm.model == "admin-model"
    finally:
        await engine.dispose()


def test_migration_files_sit_next_to_src() -> None:
    """The API image copies alembic.ini and alembic/ next to src/ (deploy/Dockerfile.api)."""
    assert (BACKEND_DIR / "src" / "voicelab").is_dir()
    assert (BACKEND_DIR / "alembic.ini").is_file()
    assert (BACKEND_DIR / "alembic" / "env.py").is_file()


def test_missing_migration_files_fail_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(migrations, "BACKEND_DIR", tmp_path)
    with pytest.raises(FileNotFoundError, match="next to src"):
        migrations.run_migrations()
