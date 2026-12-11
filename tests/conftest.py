"""Test setup: a real Postgres test database, rebuilt from migrations each run.

Requires the dev database container: `docker compose up -d`.
"""

import os

# Must be set before `app` is imported, because settings are read at import.
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://clinic:clinic@localhost:5434/clinic_test"
)

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
from alembic.config import Config
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

import app.models  # noqa: F401  (registers tables)
from alembic import command
from app.db import create_engine, create_session_factory

ROOT = Path(__file__).resolve().parent.parent
DB_URL = make_url(os.environ["DATABASE_URL"])
# asyncpg wants a plain postgresql:// URL (no "+asyncpg").
_ADMIN_DSN = DB_URL.set(drivername="postgresql", database="postgres").render_as_string(
    hide_password=False
)
_TEST_DSN = DB_URL.set(drivername="postgresql").render_as_string(hide_password=False)


async def _recreate_test_database() -> None:
    conn = await asyncpg.connect(_ADMIN_DSN)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{DB_URL.database}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{DB_URL.database}"')
    finally:
        await conn.close()


async def _truncate_all_tables() -> None:
    tables = ", ".join(table.name for table in SQLModel.metadata.sorted_tables)
    conn = await asyncpg.connect(_TEST_DSN)
    try:
        await conn.execute(f"TRUNCATE {tables} CASCADE")
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def database() -> None:
    """Once per test run: fresh database, schema built by the real migrations."""
    asyncio.run(_recreate_test_database())
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")


@pytest.fixture
async def session_factory(database: None) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory over an empty database (every test starts clean)."""
    await _truncate_all_tables()
    engine = create_engine(os.environ["DATABASE_URL"])
    yield create_session_factory(engine)
    await engine.dispose()


@pytest.fixture
async def session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as s:
        yield s
